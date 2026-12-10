app_name = "smartops_teams_support"
app_title = "SmartOps Teams Support"
app_publisher = "ERP Champions"
app_description = "Microsoft Teams channel integration for Frappe Helpdesk"
app_email = ""
app_license = "MIT"

required_apps = ["helpdesk"]

after_install = "smartops_teams_support.setup.install"
after_migrate = "smartops_teams_support.setup.install"

override_doctype_class = {
    "HD Ticket": "smartops_teams_support.ticket.TeamsHDTicket",
}

# Helpdesk screens get date-times with their time zone (see helpdesk_times.py)
override_whitelisted_methods = {
    "helpdesk.helpdesk.doctype.hd_ticket.api.get_one": "smartops_teams_support.helpdesk_times.get_one",
    "helpdesk.extends.client.get_list": "smartops_teams_support.helpdesk_times.get_list",
}

scheduler_events = {
    "cron": {"*/30 * * * *": ["smartops_teams_support.graph.ensure_subscriptions"]},
}
