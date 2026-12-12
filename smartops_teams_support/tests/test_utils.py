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
