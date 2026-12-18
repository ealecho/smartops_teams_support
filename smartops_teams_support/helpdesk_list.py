"""Helpdesk 0.10 ships its screens (/helpdesk) pre-built, so its page is served with a few additions:
- PEAS colours: a dark green page around the requester's screens, green borders on the form fields, and text that
  wraps between words (Helpdesk breaks words anywhere, which reads badly on a phone).
  Switch off with site config smartops_disable_hd_theme = 1.
- Extra columns on the requester's ticket list (/helpdesk/my-tickets): Priority, Type, First response, Resolution,
  Assigned to, from public/js/portal_list.js, which asks my_ticket_details for the values.
  Switch off with site config smartops_disable_hd_list_columns = 1.
- A "SmartOps Home" link back to the desk (/app), from public/js/desk_link.js, for people who can use the desk.
  Helpdesk 0.10 has no way back. Switch off with site config smartops_disable_hd_desk_link = 1.
Frappe runs only the first page renderer that takes a path, so both live in this one."""

import json

import frappe
from frappe.website.page_renderers.template_page import TemplatePage
from helpdesk.utils import is_agent

from smartops_teams_support.helpdesk_times import with_offset

SCRIPT_VERSION = "20261217a"  # change with portal_list.js, so browsers fetch the new file
with open(frappe.get_app_path("smartops_teams_support", "public", "js", "desk_link.js")) as f:
    DESK_LINK = f"<script>{f.read()}</script>"
THEME = """<style id="smartops-hd-theme">
div.bg-gray-200:has(> div.container.h-screen) { background-color: #14532d; }
#app input.form-input, #app input.border-gray-100, #app textarea, #app select { border-color: #2f855a !important; }
#app .ProseMirror { border: 1px solid #2f855a; border-radius: 6px; padding: 8px 10px; }
#app div.cursor-pointer.rounded.bg-gray-100 { border: 1px solid #2f855a; }
#app .prose-f { word-break: normal; overflow-wrap: anywhere; }
</style>"""


class HelpdeskListColumns(TemplatePage):
    def can_render(self):
        return self.path == "helpdesk" and bool(self.additions()) and super().can_render()

    def additions(self):
        out = ""
        if not frappe.conf.get("smartops_disable_hd_theme"):
            out += THEME
        if not frappe.conf.get("smartops_disable_hd_list_columns"):
            out += f'<script src="/assets/smartops_teams_support/js/portal_list.js?v={SCRIPT_VERSION}" defer></script>'
        if not frappe.conf.get("smartops_disable_hd_desk_link") and frappe.session.data.user_type == "System User":
            out += DESK_LINK
        return out

    def render(self):
        response = super().render()
        response.set_data(response.get_data(as_text=True).replace("</head>", self.additions() + "</head>", 1))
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
