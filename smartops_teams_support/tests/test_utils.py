from datetime import datetime, timezone
from unittest import TestCase

from smartops_teams_support.utils import (
    parse_resource,
    response_time_text,
    safe_html,
    subscription_expiration,
    ticket_subject,
)


class TestUtils(TestCase):
    def test_subscription_expires_within_teams_limit(self):
        now = datetime(2026, 8, 20, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(subscription_expiration(now), "2026-08-20T12:55:00Z")

    def test_graph_resource_variants(self):
        self.assertEqual(
            parse_resource("teams('team')/channels('channel')/messages('message')"),
            ("team", "channel", "message"),
        )
        self.assertEqual(
            parse_resource("teams/team/channels/channel/messages/message"),
            ("team", "channel", "message"),
        )

    def test_message_html_is_plain_and_escaped(self):
        self.assertEqual(safe_html("<p>Hello <b>& welcome</b></p>"), "Hello &amp; welcome")

    def test_subject_is_bounded(self):
        self.assertEqual(len(ticket_subject({"body": {"content": "x" * 200}})), 80)

    def test_subject_is_first_sentence_or_teams_subject(self):
        karly = ("<p>Just looking at the expense management LMS and the videos in 8.4 are aimed at the finance team. "
                 "There is no note about when end users can stop watching.</p>")
        self.assertEqual(ticket_subject({"body": {"content": "<p>Cannot submit my claim. It says budget code.</p>"}}), "Cannot submit my claim.")
        self.assertTrue(ticket_subject({"body": {"content": karly}}).endswith("..."))
        self.assertLessEqual(len(ticket_subject({"body": {"content": karly}})), 80)
        self.assertEqual(ticket_subject({"subject": "LMS 8.6 video broken", "body": {"content": karly}}), "LMS 8.6 video broken")
        self.assertEqual(ticket_subject({"body": {"content": ""}}), "Teams support request")
        form = "<p>Requested by: a@b.org</p><p>Type: Question</p><p>Cannot approve the claim. It is stuck.</p><p>Area: Expenses</p>"
        self.assertEqual(ticket_subject({"body": {"content": form}}), "Cannot approve the claim.")


class TestTeamsHtml(TestCase):
    def test_reply_keeps_formatting_and_quote(self):
        from smartops_teams_support.utils import teams_html

        quoted = ('<blockquote><p>Hi again Karly,</p><p>See <a href="https://x.org/8-2">8-2</a></p></blockquote>'
                  '<p>Please <strong>confirm</strong>.</p><ul><li>one</li></ul>')
        self.assertEqual(teams_html(quoted), quoted)

    def test_reply_drops_unsafe_parts(self):
        from smartops_teams_support.utils import teams_html

        out = teams_html('<p style="color:red" onclick="x()">Hi<img src="/files/a.png"><script>alert(1)</script></p>'
                         '<a href="javascript:x()">bad</a>')
        self.assertNotIn("style", out)
        self.assertNotIn("onclick", out)
        self.assertNotIn("<img", out)
        self.assertNotIn("<script", out)
        self.assertNotIn("javascript", out)

    def test_plain_text_keeps_lines(self):
        from smartops_teams_support.utils import teams_html

        self.assertEqual(teams_html("a & b\nnext"), "a &amp; b<br>next")

    def test_response_target_in_working_days_or_hours(self):
        day = 10 * 3600
        self.assertEqual(response_time_text(3600, day), "1 working hour")
        self.assertEqual(response_time_text(4 * 3600, day), "4 working hours")
        self.assertEqual(response_time_text(day, day), "1 working day")
        self.assertEqual(response_time_text(2 * day, day), "2 working days")
        self.assertEqual(response_time_text(1800, day), "30 minutes")
        self.assertEqual(response_time_text(12 * 3600, day), "12 working hours")
        self.assertEqual(response_time_text(8 * 3600), "8 working hours")


class TestRequestFields(TestCase):
    TYPES = ["Access or login (P2)", "Critical - work stopped (P1)", "Question - how do I (P4)", "Unspecified"]
    AREAS = ["Leave and HR", "Expenses and advances", "Payroll", "Login and access", "Other"]
    COUNTRIES = ["Uganda", "Zambia", "Ghana", "UK / Global"]

    def fields(self, text):
        from smartops_teams_support.utils import request_fields

        return request_fields(text, self.TYPES, self.AREAS, self.COUNTRIES)

    def test_form_lines_win(self):
        text = "Type: Access or login (P2)\nArea: Payroll\nCountry: zambia\nDocument: HR-LAP-2026-00123\nI cannot open my payslip"
        self.assertEqual(
            self.fields(text),
            {"ticket_type": "Access or login (P2)", "custom_area": "Payroll", "custom_country": "Zambia", "custom_document_link": "HR-LAP-2026-00123"},
        )

    def test_short_type_and_priority_token(self):
        self.assertEqual(self.fields("Type: critical\nall down")["ticket_type"], "Critical - work stopped (P1)")
        self.assertEqual(self.fields("P1 nobody can log in"), {"priority": "P1", "custom_area": "Login and access"})

    def test_no_priority_from_words(self):
        self.assertNotIn("priority", self.fields("URGENT!!! my leave balance is wrong"))

    def test_area_guess_only_when_one_area(self):
        self.assertEqual(self.fields("my leave balance is wrong")["custom_area"], "Leave and HR")
        self.assertNotIn("custom_area", self.fields("my payslip and my expense claim"))

    def test_document_in_text(self):
        self.assertEqual(self.fields("see ACC-PAY-2026-05440 please")["custom_document_link"], "ACC-PAY-2026-05440")

    def test_nothing(self):
        self.assertEqual(self.fields("Drill 12 Dec Test"), {})
