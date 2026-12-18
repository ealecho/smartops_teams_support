"""Warns the agent when an open request passes its reply time without an answer. Helpdesk shows "Due" and tells nobody.
Switch off with site config smartops_disable_late_warning = 1."""

import html
import json

import frappe
from frappe import _
from frappe.utils import add_days, now_datetime

NOTE = "<strong>Late ({0}):</strong>"


def warn_late():
    """Each request once per priority. Only reply times of the last day: the first run leaves old open requests alone."""
    if frappe.conf.get("smartops_disable_late_warning"):
        return
    now = now_datetime()
    for ticket in frappe.get_all(
        "HD Ticket",
        filters={
            "status": "Open",
            "first_responded_on": ["is", "not set"],
            "response_by": ["between", [add_days(now, -1), now]],
        },
        fields=["name", "subject", "priority", "_assign"],
    ):
        note = NOTE.format(ticket.priority)
        if not frappe.db.exists("HD Ticket Comment", {"reference_ticket": ticket.name, "content": ["like", f"{note}%"]}):
            warn(ticket, note)


def warn(ticket, note: str):
    comment = frappe.get_doc(
        {
            "doctype": "HD Ticket Comment",
            "reference_ticket": ticket.name,
            "commented_by": "Administrator",
            "content": f"{note} " + _("the reply time has passed and nobody has answered yet."),
        }
    ).insert(ignore_permissions=True)
    for user in people(ticket):
        frappe.get_doc(
            {
                "doctype": "Notification Log",
                "type": "Alert",  # never emailed
                "for_user": user,
                "from_user": "Administrator",
                "subject": _("Late: ticket #{0} ({1}) has no answer yet: {2}").format(
                    ticket.name, ticket.priority, html.escape(ticket.subject or "")
                ),
                "document_type": "HD Ticket",
                "document_name": ticket.name,
                "link": f"/helpdesk/tickets/{ticket.name}",
            }
        ).insert(ignore_permissions=True)
        # the Helpdesk page has its own list of notifications; db_insert because insert() also sends an email
        frappe.get_doc(
            {
                "doctype": "HD Notification",
                "user_from": "Administrator",
                "user_to": user,
                "notification_type": "Mention",
                "reference_ticket": ticket.name,
                "reference_comment": comment.name,
            }
        ).db_insert()


def people(ticket) -> list[str]:
    """The assigned agents who can log in; if there are none, every active agent."""
    agents = frappe.get_all("HD Agent", filters={"is_active": 1}, pluck="name")
    agents = frappe.get_all("User", filters={"name": ["in", agents], "enabled": 1}, pluck="name")
    assigned = json.loads(ticket._assign or "[]")
    return [a for a in agents if a in assigned] or agents
