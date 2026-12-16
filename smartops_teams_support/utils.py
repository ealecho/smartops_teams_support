import html
import json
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


def text_content(value: str, between: str = " ") -> str:
    parser = _Text()
    parser.feed(value or "")
    return " ".join(between.join(parser.parts).split())


LINE_BREAK_RE = re.compile(r"(?i)<br\s*/?>|</?(?:p|div|li|ul|ol|tr|table|h[1-6]|blockquote|pre)\b[^>]*>")


def text_lines(value: str) -> list[str]:
    """The text of a Teams post, one entry per paragraph, line break or list item; empty lines left out."""
    value = value or ""
    if "<" in value:
        value = value.replace("\n", " ")  # a line break in the HTML source is only a space on screen
    value = re.sub(r"(?i)</t[dh]>", " ", value)  # table cells
    # nothing between the parts of a line: "<b>two</b>:" is "two:", not "two :"
    lines = [text_content(line, between="") for line in LINE_BREAK_RE.sub("\n", value).split("\n")]
    return [line for line in lines if line]


def safe_html(value: str) -> str:
    """The text of a Teams post as plain paragraphs; nothing else of its HTML is kept."""
    return "".join(f"<p>{html.escape(line)}</p>" for line in text_lines(value))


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


def with_forwarded(message: dict, sender_name) -> dict:
    """The post with any message forwarded in it written out in its text. Teams sends a forward as an attachment
    and leaves the post itself empty, so the question never reached the ticket. A forward that cannot be read, or
    a post with nothing readable in it (a card, a voice note), says so on the ticket instead of arriving blank.
    `sender_name` turns Microsoft's originalMessageSender into a name, or None."""
    body = dict(message.get("body") or {})
    content = body.get("content") or ""
    attachments = message.get("attachments") or []
    for attachment in attachments:
        if attachment.get("contentType") != "forwardedMessageReference":
            continue
        original = attachment.get("content") or {}
        try:
            original = json.loads(original) if isinstance(original, str) else original
            text = original.get("originalMessageContent") or ""
            sender = original.get("originalMessageSender") or {}
        except (ValueError, AttributeError):
            text, sender = "", {}
        content += f"<p>Forwarded message from {html.escape(sender_name(sender) or 'a colleague')}:</p>"
        content += text if text_content(text) or "<img" in text else "<p>The text could not be read. Open the thread in Teams.</p>"
    if not text_content(content) and "<img" not in content and any(a.get("contentType") != "reference" for a in attachments):
        content += "<p>This post has no text SmartOps can read. Open the thread in Teams.</p>"
    return {**message, "body": {**body, "content": content}}


def ticket_subject(message: dict) -> str:
    """The post's Subject line if the sender filled it in, otherwise its first sentence, at most 80 characters."""
    value = text_content(message.get("subject") or "")
    if not value:
        # first line of the post that is not a form line ("Type: ...", "Requested by: ..."), first sentence of it
        lines = [line for line in text_lines(message.get("body", {}).get("content", "")) if not FORM_LINE_RE.match(line)]
        value = re.split(r"(?<=[.!?])\s", lines[0], maxsplit=1)[0] if lines else ""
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


# Words that point a post to an Area of the new-request form. A wrong guess only affects filters and reports
# (never the reply time) and the agent can change it, so a guess is better than an empty field.
AREA_WORDS = {
    "Leave and HR": ["leave", "toil", "holiday", "employee", "contract", "hr"],
    "Expenses and advances": ["expense", "expenses", "advance", "advances", "claim", "claims", "reimbursement", "accountability", "petty"],
    "Procurement": ["purchase", "requisition", "supplier", "suppliers", "procurement", "quotation", "po", "prq", "grn"],
    "Accounting and payments": ["payment", "payments", "invoice", "invoices", "journal", "bank", "wht", "vat", "ledger"],
    "Payroll": ["payroll", "payslip", "payslips", "salary", "salaries", "paye", "nssf"],
    "Assets and IT equipment": ["asset", "assets", "laptop", "laptops", "equipment", "computer", "phone"],
    "Budgeting and grants": ["budget", "budgets", "grant", "grants", "donor", "rgo", "bva"],
    "CRM and fundraising": ["crm", "deal", "deals", "fundraising", "campaign", "lead", "leads"],
    "Learning (LMS)": ["lms", "course", "courses", "lesson", "lessons", "quiz", "video", "videos"],
    "Login and access": ["login", "log", "password", "access", "permission", "locked", "sign"],
}
FORM_LINE_RE = re.compile(r"(?i)^(type|ticket type|area|country|document|link|requested by|forwarded message from [^:]*)\s*:")
DOC_RE = re.compile(r"\b[A-Z]{2,}(?:-[A-Z0-9]+)*-\d{4}-\d{3,}\b|https?://\S+/app/\S+")
PRIORITY_RE = re.compile(r"\bP([1-4])\b")


def _pick(value: str, options: list[str]) -> str | None:
    """The option a typed value means: exact, then starts-with, then contains (ignoring case)."""
    value = (value or "").strip().lower()
    if not value:
        return None
    for test in (lambda o: o.lower() == value, lambda o: o.lower().startswith(value), lambda o: value in o.lower()):
        found = [o for o in options if test(o)]
        if found:
            return found[0]
    return None


def request_fields(text: str, types: list[str], areas: list[str], countries: list[str]) -> dict:
    """Ticket fields a Teams post gives: `Type:`, `Area:`, `Country:` and `Document:` lines win; otherwise a
    P1-P4 sets the priority, Area words pick an area and the first document number or /app/ link is kept.
    The priority is never guessed from words such as "urgent": a wrong P1 starts a one-hour clock."""
    result = {}
    lines = {}
    for line in (text or "").splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            lines.setdefault(key.strip().lower(), value.strip())
    ticket_type = _pick(lines.get("type") or lines.get("ticket type") or "", types)
    if ticket_type:
        result["ticket_type"] = ticket_type
    else:
        match = PRIORITY_RE.search(text or "")
        if match:
            result["priority"] = "P" + match.group(1)
    area = _pick(lines.get("area") or "", areas)
    if not area:
        found = set(re.findall(r"[a-z]+", (text or "").lower()))
        hits = [a for a, words in AREA_WORDS.items() if a in areas and found & set(words)]
        area = hits[0] if len(hits) == 1 else None
    if area:
        result["custom_area"] = area
    country = _pick(lines.get("country") or "", countries)
    if country:
        result["custom_country"] = country
    document = lines.get("document") or lines.get("link") or ""
    match = DOC_RE.search(document or text or "")
    if document or match:
        result["custom_document_link"] = (document or match.group(0))[:140]
    return result
