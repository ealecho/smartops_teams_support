"""The portal's new-request form: Country defaults to the person's own (their Employee company), and stays editable.
Helpdesk 0.10's form cannot pre-fill a field, so the label says which country a blank Country means, and a blank
Country is filled on save."""

import frappe
from frappe import _
from helpdesk.helpdesk.doctype.hd_ticket_template import api as template_api
from helpdesk.utils import is_agent

from smartops_teams_support.sync import employee_country, form_options


@frappe.whitelist()
def get_one(name: str):
    data = template_api.get_one(name)
    country = employee_country(frappe.session.user, form_options()[2])
    for field in data["fields"]:
        if field.fieldname == "custom_country":
            field.options = (field.options or "").strip("\n")  # the blank first option only keeps a save from picking Uganda
            if country and not is_agent():  # an agent may be raising it for somebody in another country
                field.label = f"Country (left blank = {country})"
                field.required = 0
    return data


@frappe.whitelist()
def people():
    """Who support can raise a request for: every active SmartOps user (agents only)."""
    if not is_agent():
        frappe.throw(_("Only support can raise a request for somebody else"), frappe.PermissionError)
    return frappe.get_all(
        "User",
        filters={"enabled": 1, "user_type": "System User", "name": ["not in", ["Administrator", "Guest"]]},
        order_by="name",
        pluck="name",
    )


def fill_country(doc, method=None):
    if doc.meta.has_field("custom_country") and not doc.custom_country:
        doc.custom_country = employee_country(doc.raised_by or frappe.session.user, form_options()[2])
