"""Helpdesk 0.10 keeps the time of day when it moves a request from a closed day to the next working day: one sent on
Saturday at 09:00 started its clock on Monday at 09:00, not when support opens. Here the clock starts at opening time.
Switch off with site config smartops_disable_reply_time_fix = 1."""

from datetime import datetime, time

import frappe
from frappe.utils import get_datetime, get_weekdays
from helpdesk.helpdesk.doctype.hd_service_level_agreement.hd_service_level_agreement import HDServiceLevelAgreement


class SupportHoursSLA(HDServiceLevelAgreement):
    def calc_time(self, start_at, priority, target):
        start = get_datetime(start_at)
        closed = get_weekdays()[start.weekday()] not in self.get_workdays() or start.date() in self.get_holidays()
        if closed and not frappe.conf.get("smartops_disable_reply_time_fix"):
            start = datetime.combine(start, time.min)
        return super().calc_time(start, priority, target)
