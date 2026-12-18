"""Helpdesk 0.10's screens read a server time such as "2026-12-10 14:00:00" as the viewer's own clock time.
The site runs on UK time, so an agent in Uganda saw a reply made a minute ago as "3 hours ago", and SLA due
times 3 hours early. The ticket page and the ticket list now get each date-time with its offset
("2026-12-10T14:00:00+00:00"), which the screens convert to the viewer's clock.
Switch off with site config smartops_disable_hd_time_fix = 1."""

import re
from datetime import datetime
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import get_system_timezone
from helpdesk.extends import client
from helpdesk.helpdesk.doctype.hd_ticket import api as ticket_api
from helpdesk.utils import is_agent

AGENT_PANEL_HIDES = ("ticket_type", "priority", "custom_raised_for")
NAIVE_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(\.\d+)?$")


def with_offset(value):
    if frappe.conf.get("smartops_disable_hd_time_fix"):
        return value
    tz = ZoneInfo(get_system_timezone())

    def walk(v):
        if isinstance(v, str) and NAIVE_RE.match(v):
            v = datetime.fromisoformat(v)
        if isinstance(v, datetime):
            return (v if v.tzinfo else v.replace(tzinfo=tz)).isoformat(timespec="seconds")
        if isinstance(v, dict):
            return {k: walk(x) for k, x in v.items()}
        if isinstance(v, list):
            return [walk(x) for x in v]
        return v

    return walk(value)


@frappe.whitelist()
def get_one(name):
    data = ticket_api.get_one(name)
    if is_agent():  # Helpdesk's own panel already shows type and priority; "for" is only read when the request is made
        template = data["template"]
        template["fields"] = [f for f in template["fields"] if f.fieldname not in AGENT_PANEL_HIDES]
    return with_offset(data)


@frappe.whitelist()
def get_list(
    doctype=None,
    fields=None,
    filters=None,
    order_by=None,
    start=0,
    limit=None,
    group_by=None,
    parent=None,
    debug=False,
):
    res = client.get_list(
        doctype=doctype,
        fields=fields,
        filters=filters,
        order_by=order_by,
        start=start,
        limit=limit,
        group_by=group_by,
        parent=parent,
        debug=debug,
    )
    # only the ticket list: other doctypes' lists may feed values back into forms
    return with_offset(res) if doctype == "HD Ticket" else res
