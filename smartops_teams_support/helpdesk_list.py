"""Extra columns on the requester's ticket list (/helpdesk/my-tickets): Priority, Type, First response, Resolution,
Assigned to. Helpdesk 0.10 ships that list pre-built with four fixed columns, so Helpdesk's page is served with one
script added (public/js/portal_list.js), which asks my_ticket_details for the values.
Switch off with site config smartops_disable_hd_list_columns = 1."""

import json

import frappe
from frappe.website.page_renderers.template_page import TemplatePage
from helpdesk.utils import is_agent

from smartops_teams_support.helpdesk_times import with_offset

SCRIPT_VERSION = "20261214d"  # change with portal_list.js, so browsers fetch the new file


class HelpdeskListColumns(TemplatePage):
    def can_render(self):
        return self.path == "helpdesk" and not frappe.conf.get("smartops_disable_hd_list_columns") and super().can_render()

    def render(self):
        response = super().render()
        tag = f'<script src="/assets/smartops_teams_support/js/portal_list.js?v={SCRIPT_VERSION}" defer></script>'
        response.set_data(response.get_data(as_text=True).replace("</head>", tag + "</head>", 1))
        return response


@frappe.whitelist()
def my_ticket_details(names):
    """The extra column values for the tickets on the person's list page; only tickets they may open."""
    names = [str(n) for n in json.loads(names)][:100]
    rows = frappe.get_all(
        "HD Ticket",
        filters={"name": ["in", names]},
        fields=["name", "raised_by", "owner", "priority", "ticket_type", "first_responded_on",
                "response_by", "resolution_date", "resolution_by", "_assign"],
    )
    user, agent, out = frappe.session.user, is_agent(), {}
    for row in rows:
        # Helpdesk's own has_permission treats two people without a customer as the same customer: own rule here
        if not (agent or user in (row.raised_by, row.owner)):
            continue
        users = json.loads(row._assign or "[]")
        out[str(row.name)] = with_offset(
            {
                "priority": row.priority,
                "ticket_type": row.ticket_type,
                "first_responded_on": row.first_responded_on,
                "response_by": row.response_by,
                "resolution_date": row.resolution_date,
                "resolution_by": row.resolution_by,
                "assigned": ", ".join(frappe.db.get_value("User", u, "full_name") or u for u in users),
            }
        )
    return out
