app_name = "smartops_teams_support"
app_title = "SmartOps Teams Support"
app_publisher = "ERP Champions"
app_description = "Microsoft Teams channel integration for Frappe Helpdesk"
app_email = ""
app_license = "MIT"

required_apps = ["helpdesk"]

after_install = "smartops_teams_support.setup.install"
after_migrate = "smartops_teams_support.setup.install"

# Help menu hidden: ERPNext's page links (docs.erpnext.com) confused staff; SmartOps Support is in the user menu
app_include_css = "/assets/smartops_teams_support/css/desk.css"

doc_events = {
    "HD Ticket": {
        "before_insert": "smartops_teams_support.helpdesk_form.fill_country",
        "after_insert": "smartops_teams_support.sync.on_ticket_insert",
    },
}

override_doctype_class = {
    "HD Ticket": "smartops_teams_support.ticket.TeamsHDTicket",
    "HD Service Level Agreement": "smartops_teams_support.reply_times.SupportHoursSLA",
}

# Helpdesk on the desk's Apps screen (user menu > Apps); Helpdesk 0.10 does not add itself. /helpdesk opens the
# agent list for agents and the person's own requests for everyone else.
add_to_apps_screen = [
    {"name": "helpdesk", "logo": "/assets/helpdesk/desk/favicon.svg", "title": "Helpdesk", "route": "/helpdesk"},
]

# requester's ticket list: extra columns (helpdesk_list.py)
page_renderer = ["smartops_teams_support.helpdesk_list.HelpdeskListColumns"]

# Helpdesk screens get date-times with their time zone (see helpdesk_times.py)
override_whitelisted_methods = {
    "helpdesk.helpdesk.doctype.hd_ticket.api.get_one": "smartops_teams_support.helpdesk_times.get_one",
    "helpdesk.extends.client.get_list": "smartops_teams_support.helpdesk_times.get_list",
    # new-request form: Country defaults to the person's own (helpdesk_form.py)
    "helpdesk.helpdesk.doctype.hd_ticket_template.api.get_one": "smartops_teams_support.helpdesk_form.get_one",
}

scheduler_events = {
    "cron": {
        "*/30 * * * *": [
            "smartops_teams_support.graph.ensure_subscriptions",
            "smartops_teams_support.sync.catch_up",
        ],
        "*/10 * * * *": ["smartops_teams_support.late.warn_late"],
    },
}
