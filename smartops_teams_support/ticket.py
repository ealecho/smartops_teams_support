import html
import inspect
import mimetypes

import frappe
from frappe import _
from frappe.core.doctype.file.utils import extract_images_from_html
from helpdesk.helpdesk.doctype.hd_ticket.hd_ticket import HDTicket
from helpdesk.utils import is_agent

from smartops_teams_support import graph
from smartops_teams_support.sync import LINK_DOCTYPE, mention, ticket_link


class TeamsHDTicket(HDTicket):
    def before_insert(self):
        """Support raises a request for somebody who cannot log in: it belongs to that person, who sees and follows it."""
        if self.get("custom_raised_for") and is_agent():
            self.raised_by = self.owner = self.custom_raised_for

    def before_validate(self):
        """A new type brings its own priority (the P1-P4 in its name); Helpdesk then works out the due times again.
        Helpdesk sets the priority from the type only on a new ticket. Off: site config smartops_disable_type_priority."""
        if (
            not self.is_new()
            and self.has_value_changed("ticket_type")
            and not self.has_value_changed("priority")
            and not frappe.conf.get("smartops_disable_type_priority")
        ):
            self.priority = frappe.get_cached_value("HD Ticket Type", self.ticket_type, "priority") or self.priority
        super().before_validate()

    def on_communication_update(self, c):
        """A new message from the person reopens an answered, resolved or closed ticket. Helpdesk refuses messages on
        closed or rated tickets: a Teams reply was lost without a word, a portal reply ended in an error."""
        if c.sent_or_received == "Received" and c.flags.in_insert and self.status != "Open":
            self.status = "Open"
            self.flags.reopened_by_message = True
        super().on_communication_update(c)

    def check_update_perms(self):
        if not self.flags.reopened_by_message:
            super().check_update_perms()

    @frappe.whitelist()
    def create_communication_via_contact(self, message: str, attachments: list[dict] = []):
        return super().create_communication_via_contact(self.with_files(message, [a["name"] for a in attachments or []]))

    def with_files(self, message: str, files: list[str]) -> str:
        """Pasted pictures and attached files go on the ticket, private, and show in the message. Helpdesk makes the
        pictures public (open without login) and hangs the files on the message, where the other side cannot open them."""
        message = extract_images_from_html(self, message, is_private=True) or ""
        for name in files:
            f = frappe.get_doc("File", name)
            if f.owner != frappe.session.user:
                frappe.throw(_("You can only attach your own files"), frappe.PermissionError)
            f.update({"attached_to_doctype": "HD Ticket", "attached_to_name": self.name, "is_private": 1})
            f.save(ignore_permissions=True)
            url, label = html.escape(f.unique_url, quote=True), html.escape(f.file_name)
            if (mimetypes.guess_type(f.file_name)[0] or "").startswith("image/"):
                message += f'<p><img src="{url}" alt="{label}"></p>'
            else:
                message += f'<p>Attached: <a href="{url}" target="_blank">{label}</a></p>'
        return message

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
        """The answer is on the ticket in SmartOps. The person gets a SmartOps bell and, if the ticket has a Teams
        thread, a short line there that mentions them. Email follows Helpdesk's own "Skip email workflow" setting."""
        if not is_agent():
            frappe.throw(_("You are not permitted to reply as an agent"), frappe.PermissionError)
        # Helpdesk versions differ in this signature (0.10 has no from_email/to),
        # so pass by name and only what the installed Helpdesk accepts.
        message = self.with_files(message, attachments or [])
        parent = super().reply_via_agent
        args = dict(message=message, from_email=from_email, to=to, cc=cc, bcc=bcc, attachments=[])
        accepted = inspect.signature(parent).parameters
        result = parent(**{k: v for k, v in args.items() if k in accepted})
        communication = frappe.get_all(
            "Communication",
            filters={"reference_doctype": "HD Ticket", "reference_name": self.name, "sent_or_received": "Sent"},
            order_by="creation desc",
            limit=1,
            pluck="name",
        )[0]
        self.ring_bell()
        if self.is_teams_ticket and self.teams_root_message_id and frappe.db.get_single_value(
            "SmartOps Teams Support Settings", "enabled"
        ):
            link = frappe.get_doc(
                {
                    "doctype": LINK_DOCTYPE,
                    "team_id": self.teams_team_id,
                    "channel_id": self.teams_channel_id,
                    "message_id": f"pending:{communication}",
                    "root_message_id": self.teams_root_message_id,
                    "ticket": self.name,
                    "communication": communication,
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
        return result

    def ring_bell(self):
        if not frappe.db.exists("User", {"name": self.raised_by, "enabled": 1}):
            return
        frappe.get_doc(
            {
                "doctype": "Notification Log",
                "type": "Alert",  # never emailed
                "for_user": self.raised_by,
                "from_user": frappe.session.user,
                "subject": _("Support answered your ticket #{0}: {1}").format(self.name, html.escape(self.subject or "")),
                "document_type": "HD Ticket",
                "document_name": self.name,
                "link": f"/helpdesk/my-tickets/{self.name}",
            }
        ).insert(ignore_permissions=True)


def send_to_teams(link_name: str):
    """Tell the Teams thread that support answered, with a link to the ticket. The answer itself is in SmartOps;
    a failed post never touches the answer, only leaves a note for the agent."""
    link = frappe.get_doc(LINK_DOCTYPE, link_name)
    if link.status == "Sent":
        return
    sender = frappe.db.get_value("Communication", link.communication, "sender")
    agent_name = frappe.db.get_value("User", sender, "full_name") or sender
    person = frappe.db.get_value("HD Ticket", link.ticket, "raised_by")
    who, mentions = mention(person, frappe.db.get_value("User", person, "full_name"))
    content = (
        f"<p>{who}, <strong>Support – {html.escape(agent_name)}</strong> answered your ticket {ticket_link(link.ticket)}. "
        "Read the answer and reply in SmartOps.</p>"
    )
    try:
        response = graph.reply(link.team_id, link.channel_id, link.root_message_id, content, mentions=mentions)
        frappe.db.set_value(LINK_DOCTYPE, link.name, {"message_id": response["id"], "status": "Sent", "error": ""})
    except Exception as exc:
        frappe.db.set_value(LINK_DOCTYPE, link.name, {"status": "Failed", "error": str(exc)[:500]})
        frappe.log_error(title=f"Teams notice failed: ticket {link.ticket}")
        frappe.get_doc(
            {
                "doctype": "HD Ticket Comment",
                "reference_ticket": link.ticket,
                "commented_by": "Administrator",
                "content": _("The answer was sent, but the line in Microsoft Teams could not be posted. Check the Error Log."),
            }
        ).insert(ignore_permissions=True)
        frappe.db.commit()
        raise
