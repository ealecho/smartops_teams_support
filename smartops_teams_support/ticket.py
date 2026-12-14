import html
import inspect

import frappe
from frappe import _
from helpdesk.helpdesk.doctype.hd_ticket.hd_ticket import HDTicket
from helpdesk.utils import is_agent

from smartops_teams_support import graph
from smartops_teams_support.sync import LINK_DOCTYPE, ticket_link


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
        """Every answer goes the Helpdesk way: in the portal and by email. A ticket that came from Teams also gets
        a short line in its Teams thread pointing to the ticket, so the conversation moves to SmartOps."""
        if not is_agent():
            frappe.throw(_("You are not permitted to reply as an agent"), frappe.PermissionError)
        # Helpdesk versions differ in this signature (0.10 has no from_email/to),
        # so pass by name and only what the installed Helpdesk accepts.
        parent = super().reply_via_agent
        args = dict(message=message, from_email=from_email, to=to, cc=cc, bcc=bcc, attachments=attachments or [])
        accepted = inspect.signature(parent).parameters
        result = parent(**{k: v for k, v in args.items() if k in accepted})
        if self.is_teams_ticket and self.teams_root_message_id and frappe.db.get_single_value(
            "SmartOps Teams Support Settings", "enabled"
        ):
            communication = frappe.get_all(
                "Communication",
                filters={"reference_doctype": "HD Ticket", "reference_name": self.name, "sent_or_received": "Sent"},
                order_by="creation desc",
                limit=1,
                pluck="name",
            )[0]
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


def send_to_teams(link_name: str):
    """Tell the Teams thread that support answered, with a link to the ticket. The answer itself is in SmartOps
    and in the person's email; a failed post never touches the answer, only leaves a note for the agent."""
    link = frappe.get_doc(LINK_DOCTYPE, link_name)
    if link.status == "Sent":
        return
    sender = frappe.db.get_value("Communication", link.communication, "sender")
    agent_name = frappe.db.get_value("User", sender, "full_name") or sender
    content = (
        f"<p><strong>Support – {html.escape(agent_name)}</strong> answered ticket {ticket_link(link.ticket)}. "
        "Read the answer and reply in SmartOps (it was also sent to you by email).</p>"
    )
    try:
        response = graph.reply(link.team_id, link.channel_id, link.root_message_id, content)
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
