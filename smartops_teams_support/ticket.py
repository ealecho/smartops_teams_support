import html
import inspect

import frappe
import requests
from frappe import _
from helpdesk.helpdesk.doctype.hd_ticket.hd_ticket import HDTicket
from helpdesk.utils import is_agent

from smartops_teams_support import graph
from smartops_teams_support.sync import LINK_DOCTYPE
from smartops_teams_support.utils import teams_html


class TeamsHDTicket(HDTicket):
    @frappe.whitelist()
    def reply_via_agent(
        self,
        message: str,
        from_email: dict | None = None,
        to: str | None = None,
        cc: str | None = None,
        bcc: str | None = None,
        attachments: list[str] = [],
    ):
        if not self.is_teams_ticket:
            # Helpdesk versions differ in this signature (0.10 has no from_email/to),
            # so pass by name and only what the installed Helpdesk accepts.
            parent = super().reply_via_agent
            args = dict(message=message, from_email=from_email, to=to, cc=cc, bcc=bcc, attachments=attachments or [])
            accepted = inspect.signature(parent).parameters
            return parent(**{k: v for k, v in args.items() if k in accepted})
        if not is_agent():
            frappe.throw(_("You are not permitted to reply as an agent"), frappe.PermissionError)
        if not frappe.db.get_single_value("SmartOps Teams Support Settings", "enabled"):
            frappe.throw(_("SmartOps Teams Support is disabled"))
        files = [self.reply_file(name) for name in attachments or []]

        communication = frappe.get_doc(
            {
                "doctype": "Communication",
                "communication_type": "Communication",
                "communication_medium": "Chat",
                "sent_or_received": "Sent",
                "subject": f"Re: {self.subject}",
                "sender": frappe.session.user,
                "recipients": self.raised_by,
                "content": message,
                "status": "Linked",
                "reference_doctype": "HD Ticket",
                "reference_name": self.name,
            }
        ).insert(ignore_permissions=True)
        for file_doc in files:
            file_doc.attached_to_doctype = "Communication"
            file_doc.attached_to_name = communication.name
            file_doc.save(ignore_permissions=True)
        link = frappe.get_doc(
            {
                "doctype": LINK_DOCTYPE,
                "team_id": self.teams_team_id,
                "channel_id": self.teams_channel_id,
                "message_id": f"pending:{communication.name}",
                "root_message_id": self.teams_root_message_id,
                "ticket": self.name,
                "communication": communication.name,
                "direction": "Outbound",
                "status": "Pending",
            }
        ).insert(ignore_permissions=True)
        frappe.enqueue(
            "smartops_teams_support.ticket.send_to_teams",
            queue="short",
            enqueue_after_commit=True,
            link_name=link.name,
        )
        return communication.name

    def reply_file(self, name: str):
        """A file the agent just uploaded in the reply box: theirs, not yet on another record, small enough."""
        file_doc = frappe.get_doc("File", name)
        if file_doc.owner != frappe.session.user or file_doc.attached_to_name not in (None, "", self.name):
            frappe.throw(_("Attach a file you uploaded in this reply"), frappe.PermissionError)
        if (file_doc.file_size or 0) > graph.MAX_FILE_SIZE:
            frappe.throw(_("{0} is larger than {1} MB").format(file_doc.file_name, graph.MAX_FILE_SIZE // (1024 * 1024)))
        return file_doc


INLINE_IMAGE_TYPES = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif"}
INLINE_IMAGE_MAX_SIZE = 3 * 1024 * 1024


def not_attached_note(names: list[str]) -> str:
    return (
        "<p><em>Not attached here: " + html.escape(", ".join(names)) + ". Support will send it another way.</em></p>"
        if names
        else ""
    )


def send_to_teams(link_name: str):
    """Post an agent's reply in the Teams thread. Screenshots go inside the message; other files go to the
    channel's Files. A file that cannot go (no permission, too large) never stops the text: the reply says
    what is missing and the agent gets a note on the ticket."""
    link = frappe.get_doc(LINK_DOCTYPE, link_name)
    if link.status == "Sent":
        return
    communication = frappe.get_doc("Communication", link.communication)
    agent_name = frappe.db.get_value("User", communication.sender, "full_name") or communication.sender
    content = (
        f"<p><strong>Support – {html.escape(agent_name)}</strong></p>"
        + teams_html(communication.content)
    )
    try:
        images, image_names, uploaded, missed = [], [], [], []
        for f in frappe.get_all(
            "File",
            filters={"attached_to_doctype": "Communication", "attached_to_name": communication.name},
            pluck="name",
            order_by="creation asc",
        ):
            file_doc = frappe.get_doc("File", f)
            data = file_doc.get_content()
            data = data.encode() if isinstance(data, str) else data
            image_type = INLINE_IMAGE_TYPES.get((file_doc.file_name or "").rsplit(".", 1)[-1].lower())
            if image_type and len(data) <= INLINE_IMAGE_MAX_SIZE and not frappe.conf.get("smartops_teams_no_inline_images"):
                images.append((data, image_type))
                image_names.append(file_doc.file_name)
                continue
            try:
                uploaded.append(graph.upload_to_channel(link.team_id, link.channel_id, file_doc.file_name, data))
            except Exception as exc:
                graph.log_microsoft_error(f"Teams file could not be attached: ticket {link.ticket}", exc)
                missed.append(file_doc.file_name)
        try:
            response = graph.reply(
                link.team_id, link.channel_id, link.root_message_id, content + not_attached_note(missed), uploaded,
                images=images,
            )
        except requests.HTTPError as exc:
            if not images:
                raise
            graph.log_microsoft_error(f"Teams screenshots could not be shown: ticket {link.ticket}", exc)
            missed += image_names
            response = graph.reply(
                link.team_id, link.channel_id, link.root_message_id, content + not_attached_note(missed), uploaded
            )
        if missed:
            frappe.get_doc(
                {
                    "doctype": "HD Ticket Comment",
                    "reference_ticket": link.ticket,
                    "commented_by": "Administrator",
                    "content": _("Reply sent to Microsoft Teams without: {0}. Send these another way.").format(
                        html.escape(", ".join(missed))
                    ),
                }
            ).insert(ignore_permissions=True)
        frappe.db.set_value(
            LINK_DOCTYPE,
            link.name,
            {"message_id": response["id"], "status": "Sent", "error": ""},
        )
    except Exception as exc:
        frappe.db.set_value(
            LINK_DOCTYPE,
            link.name,
            {"status": "Failed", "error": str(exc)[:500]},
        )
        frappe.log_error(title=f"Teams reply failed: ticket {link.ticket}")
        frappe.get_doc(
            {
                "doctype": "HD Ticket Comment",
                "reference_ticket": link.ticket,
                "commented_by": "Administrator",
                "content": _("The latest reply could not be delivered to Microsoft Teams. Check the Error Log."),
            }
        ).insert(ignore_permissions=True)
        frappe.db.commit()
        raise
