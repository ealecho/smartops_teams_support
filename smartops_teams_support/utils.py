import html
import re
from datetime import timedelta
from html.parser import HTMLParser

RESOURCE_RE = re.compile(
    r"teams(?:\('([^']+)'\)|/([^/]+))/channels(?:\('([^']+)'\)|/([^/]+))/messages(?:\('([^']+)'\)|/([^/]+))"
)


def subscription_expiration(now):
    return (now + timedelta(minutes=55)).isoformat().replace("+00:00", "Z")


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def text_content(value: str) -> str:
    parser = _Text()
    parser.feed(value or "")
    return " ".join(" ".join(parser.parts).split())


def safe_html(value: str) -> str:
    return html.escape(text_content(value))


TEAMS_TAGS = {
    "p", "br", "div", "strong", "b", "em", "i", "u", "s", "strike", "ul", "ol", "li", "a", "blockquote",
    "code", "pre", "h1", "h2", "h3", "table", "thead", "tbody", "tr", "th", "td",
}


def teams_html(value: str) -> str:
    """An agent's Helpdesk reply as Teams message HTML: paragraphs, line breaks, bold, lists, links and quotes
    kept; everything else (images, styles, scripts) dropped. Plain text keeps its line breaks."""
    import bleach

    value = value or ""
    if "<" not in value:
        return html.escape(value).replace("\n", "<br>")
    return bleach.clean(
        value, tags=TEAMS_TAGS, attributes={"a": ["href"]}, protocols=["http", "https", "mailto"], strip=True
    ).strip()


def parse_resource(resource: str):
    match = RESOURCE_RE.search(resource or "")
    if not match:
        raise ValueError("Unsupported Graph notification resource")
    team_id, team_alt, channel_id, channel_alt, message_id, message_alt = match.groups()
    return team_id or team_alt, channel_id or channel_alt, message_id or message_alt


def ticket_subject(message: dict) -> str:
    """The post's Subject line if the sender filled it in, otherwise its first sentence, at most 80 characters."""
    value = text_content(message.get("subject") or "")
    if not value:
        body = text_content(message.get("body", {}).get("content", ""))
        value = re.split(r"(?<=[.!?])\s", body, maxsplit=1)[0]
    return (value[:77].rstrip() + "...") if len(value) > 80 else (value or "Teams support request")


def response_time_text(seconds: float, day_seconds: float = 0) -> str:
    """Helpdesk target as people say it: whole support days as working days, otherwise working hours or minutes."""
    if day_seconds and seconds >= day_seconds and seconds % day_seconds == 0:
        days = int(seconds // day_seconds)
        return f"{days} working day" + ("" if days == 1 else "s")
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} minutes"
    hours = minutes / 60
    return f"{hours:g} working hour" + ("" if hours == 1 else "s")
