import html
import re
from datetime import timedelta

import frappe
from frappe import _
import requests

from smartops_teams_support import graph
from smartops_teams_support.utils import (
    parse_resource,
    request_fields,
    response_time_text,
    safe_html,
    text_content,
    text_lines,
    ticket_subject,
)

LINK_DOCTYPE = "SmartOps Teams Message Link"
SETTINGS_DOCTYPE = "SmartOps Teams Support Settings"


def channel_mapping(team_id: str, channel_id: str):
    return frappe.db.get_value(
        "SmartOps Teams Channel",
        {
            "parent": SETTINGS_DOCTYPE,
            "parenttype": SETTINGS_DOCTYPE,
            "enabled": 1,
            "team_id": team_id,
            "channel_id": channel_id,
        },
        ["name", "team_id", "channel_id", "helpdesk_team"],
        as_dict=True,
    )


def message_link(team_id: str, channel_id: str, message_id: str):
    name = frappe.db.get_value(
        LINK_DOCTYPE,
        {"team_id": team_id, "channel_id": channel_id, "message_id": message_id},
    )
    return frappe.get_doc(LINK_DOCTYPE, name) if name else None


def root_link(team_id: str, channel_id: str, root_message_id: str):
    name = frappe.db.get_value(
        LINK_DOCTYPE,
        {
            "team_id": team_id,
            "channel_id": channel_id,
            "message_id": root_message_id,
            "root_message_id": root_message_id,
        },
    )
    return frappe.get_doc(LINK_DOCTYPE, name) if name else None


# the person's email, or their Microsoft account id (what the Teams workflow gives)
REQUESTED_BY_RE = re.compile(r"Requested by:\s*([^\s<>]+@[^\s<>]+|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.IGNORECASE)


def author(message: dict, fallback: str):
    sender = (message.get("from") or {}).get("user") or {}
    profile = {}
    if not sender and (message.get("from") or {}).get("application"):
        # Posted by a Teams workflow (the support request form): the person is named in the form, and only a
        # workflow post is trusted for this, never a person's own post.
        match = REQUESTED_BY_RE.search(text_content(message.get("body", {}).get("content", "")))
        if match:
            sender = {"id": match.group(1)}
    if sender.get("id"):
        try:
            profile = graph.user(sender["id"])
        except requests.RequestException:
            frappe.log_error(title="Teams user profile lookup failed")
    return {
        "name": profile.get("displayName") or sender.get("displayName") or "Teams user",
        "email": profile.get("mail") or profile.get("userPrincipalName") or fallback,
        "id": profile.get("id"),
    }


def form_options():
    """Ticket types and the Area / Country choices of the new-request form; empty where this site has none."""
    meta = frappe.get_meta("HD Ticket")
    def options(fieldname):
        field = meta.get_field(fieldname)
        return [o for o in (field.options or "").split("\n") if o] if field else []
    return frappe.get_all("HD Ticket Type", pluck="name"), options("custom_area"), options("custom_country")


def employee_country(email: str, countries: list[str]):
    """The form's Country for a person, from their Employee record's company."""
    if not countries or not frappe.db.exists("DocType", "Employee"):
        return None  # no country list on this site, or no HR app
    company = frappe.db.get_value("Employee", {"user_id": email, "status": "Active"}, "company") or frappe.db.get_value(
        "Employee", {"company_email": email, "status": "Active"}, "company"
    )
    country = company and frappe.db.get_value("Company", company, "country")
    if country in countries:
        return country
    global_option = [c for c in countries if c.lower().startswith("uk")]
    return global_option[0] if company and global_option else None


def ticket_fields(message: dict, email: str) -> dict:
    types, areas, countries = form_options()
    fields = request_fields("\n".join(text_lines(message.get("body", {}).get("content", ""))), types, areas, countries)
    if "custom_country" not in fields:
        country = employee_country(email, countries)
        if country:
            fields["custom_country"] = country
    meta = frappe.get_meta("HD Ticket")
    return {k: v for k, v in fields.items() if meta.has_field(k)}


IMAGE_SRC_RE = re.compile(r"<img\b[^>]*\bsrc=\"([^\"]+)\"", re.IGNORECASE)
FILES_BLOCK_RE = re.compile(r'<div class="teams-files">.*?</div>', re.DOTALL)


def rendered_message(message: dict, message_author: dict, files_block: str = ""):
    content = safe_html(message.get("body", {}).get("content", ""))
    result = f"<p><strong>{html.escape(message_author['name'])}</strong> via Microsoft Teams</p>{content}"
    result += files_block
    if message.get("webUrl"):
        result += f'<p><a href="{html.escape(message["webUrl"], quote=True)}">Open thread in Teams</a></p>'
    return result


def image_extension(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:4] == b"GIF8":
        return "gif"
    return "png"


def save_file(file_name: str, content: bytes, ticket: str):
    # On the ticket, not the message: every agent can open a ticket's files.
    return frappe.get_doc(
        {
            "doctype": "File",
            "file_name": file_name,
            "content": content,
            "is_private": 1,
            "attached_to_doctype": "HD Ticket",
            "attached_to_name": ticket,
        }
    ).insert(ignore_permissions=True)


def copy_files(message: dict, ticket: str) -> str:
    """Copy screenshots pasted in a Teams message, and files attached to it, onto the ticket.
    Returns the part of the message that shows them (screenshots inline, files as links,
    and what could not be copied)."""
    shown, failed = [], []
    body = message.get("body", {}).get("content", "") or ""
    images = [html.unescape(src) for src in IMAGE_SRC_RE.findall(body) if "/hostedContents/" in src]
    for number, url in enumerate(images, start=1):
        try:
            data = graph.hosted_content(url)
            f = save_file(f"screenshot-{number}.{image_extension(data)}", data, ticket)
            shown.append(f'<p><img src="{html.escape(f.file_url, quote=True)}" style="max-width:100%"></p>')
        except Exception as exc:
            graph.log_microsoft_error("Teams screenshot could not be copied", exc)
            failed.append(f"screenshot {number}")
    for attachment in message.get("attachments") or []:
        if attachment.get("contentType") != "reference" or not attachment.get("contentUrl"):
            continue  # quoted messages, cards: nothing to copy
        try:
            name, data = graph.shared_file(attachment["contentUrl"])
            f = save_file(name or attachment.get("name") or "file", data, ticket)
            shown.append(
                f'<p>Attached: <a href="{html.escape(f.file_url, quote=True)}" target="_blank">'
                f"{html.escape(f.file_name)}</a></p>"
            )
        except Exception as exc:
            graph.log_microsoft_error("Teams file could not be copied", exc)
            failed.append(attachment.get("name") or "a file")
    if failed:
        shown.append(
            "<p><em>Could not be copied from Teams: "
            + html.escape(", ".join(failed))
            + ". Ask the sender to email it to the support desk.</em></p>"
        )
    return f'<div class="teams-files">{"".join(shown)}</div>' if shown else ""


def received_communication(ticket: str, message: dict, message_author: dict, subject: str) -> str:
    """The Teams message as a received message on the ticket, with its screenshots and files."""
    return frappe.get_doc(
        {
            "doctype": "Communication",
            "communication_type": "Communication",
            "communication_medium": "Chat",
            "sent_or_received": "Received",
            "subject": subject,
            "sender": message_author["email"],
            "content": rendered_message(message, message_author, copy_files(message, ticket)),
            "status": "Linked",
            "reference_doctype": "HD Ticket",
            "reference_name": ticket,
        }
    ).insert(ignore_permissions=True).name


def ticket_link(name) -> str:
    url = frappe.utils.get_url(f"/helpdesk/my-tickets/{name}")
    return f'<a href="{html.escape(url, quote=True)}"><strong>#{name}</strong></a>'


def logged_as(ticket) -> str:
    parts = [ticket.ticket_type if ticket.ticket_type and ticket.ticket_type != "Unspecified" else None,
             None if ticket.ticket_type and "(P" in ticket.ticket_type else ticket.priority,
             ticket.get("custom_area"), ticket.get("custom_country")]
    parts = [html.escape(p) for p in parts if p]
    return f"<p>Logged as: {' · '.join(parts)}. If this is wrong, say so on the ticket.</p>" if parts else ""


def acknowledge(ticket_name: str, user_id: str | None, user_name: str):
    """Confirm in the Teams thread that the post is now a ticket and point the person to it in SmartOps.
    Posted as the connected account, whose posts the sync ignores. It is not a Helpdesk message: the ticket stays
    Open and the first-response clock keeps running until an agent replies."""
    if frappe.conf.get("smartops_teams_no_ticket_confirmation"):
        return
    ticket = frappe.get_doc("HD Ticket", ticket_name)
    seconds = ticket.sla and frappe.db.get_value(
        "HD Service Level Priority", {"parent": ticket.sla, "priority": ticket.priority}, "response_time"
    )
    day = ticket.sla and frappe.db.get_value(
        "HD Service Day", {"parent": ticket.sla, "parenttype": "HD Service Level Agreement"}, ["start_time", "end_time"]
    )
    day_seconds = (frappe.utils.to_timedelta(day[1]) - frappe.utils.to_timedelta(day[0])).total_seconds() if day else 0
    who = f'<at id="0">{html.escape(user_name)}</at>' if user_id else html.escape(user_name)
    content = (
        f"<p>{who}, thanks. Your request is now support ticket {ticket_link(ticket.name)}: {html.escape(ticket.subject)}</p>"
        + logged_as(ticket)
        + (f"<p>We aim to reply within {response_time_text(seconds, day_seconds)}.</p>" if seconds else "")
        + f"<p>Follow it, add details or screenshots and read our answer in SmartOps: {ticket_link(ticket.name)}. "
        "Away from your desk? You can reply in this thread.</p>"
    )
    mentions = None
    if user_id:
        mentions = [
            {
                "id": 0,
                "mentionText": user_name,
                "mentioned": {"user": {"id": user_id, "displayName": user_name, "userIdentityType": "aadUser"}},
            }
        ]
    try:
        graph.reply(ticket.teams_team_id, ticket.teams_channel_id, ticket.teams_root_message_id, content, mentions=mentions)
    except requests.RequestException as exc:
        graph.log_microsoft_error(f"Teams ticket confirmation failed: ticket {ticket.name}", exc)


def create_root(mapping, message: dict, settings_doc, confirm: bool = True):
    existing = message_link(mapping.team_id, mapping.channel_id, message["id"])
    if existing:
        return existing
    message_author = author(message, settings_doc.fallback_requester)
    description = rendered_message(message, message_author)
    ticket = frappe.get_doc(
        {
            **ticket_fields(message, message_author["email"]),
            "doctype": "HD Ticket",
            "subject": ticket_subject(message),
            "description": description,
            "raised_by": message_author["email"],
            "agent_group": mapping.helpdesk_team or None,
            "is_teams_ticket": 1,
            "teams_team_id": mapping.team_id,
            "teams_channel_id": mapping.channel_id,
            "teams_root_message_id": message["id"],
            "teams_thread_url": message.get("webUrl"),
        }
    ).insert(ignore_permissions=True)
    # The person owns their ticket, as when they raise it in the portal: sites where Helpdesk's "All" rule is
    # owner-only otherwise refuse their portal replies (the sync inserts as Administrator).
    if frappe.db.exists("User", message_author["email"]):
        ticket.db_set("owner", message_author["email"], update_modified=False)
    # Helpdesk shows a ticket's messages, not its description: the post is the ticket's first message.
    communication = received_communication(ticket.name, message, message_author, ticket.subject)
    link = frappe.get_doc(
        {
            "doctype": LINK_DOCTYPE,
            "team_id": mapping.team_id,
            "channel_id": mapping.channel_id,
            "message_id": message["id"],
            "root_message_id": message["id"],
            "ticket": ticket.name,
            "communication": communication,
            "direction": "Inbound",
            "status": "Sent",
        }
    ).insert(ignore_permissions=True)
    if confirm:
        sender = (message.get("from") or {}).get("user") or {}
        frappe.enqueue(
            "smartops_teams_support.sync.acknowledge",
            queue="short",
            enqueue_after_commit=True,
            ticket_name=ticket.name,
            user_id=sender.get("id") or message_author.get("id"),
            user_name=message_author["name"],
        )
    return link


def create_reply(mapping, message: dict, root_message_id: str, settings_doc):
    root = root_link(mapping.team_id, mapping.channel_id, root_message_id)
    if not root:
        # an older thread the sync never saw: make its ticket, but do not post a confirmation into old history
        create_root(mapping, graph.message(mapping.team_id, mapping.channel_id, root_message_id), settings_doc, confirm=False)
        root = root_link(mapping.team_id, mapping.channel_id, root_message_id)
    message_author = author(message, settings_doc.fallback_requester)
    communication = received_communication(root.ticket, message, message_author, "Teams reply")
    frappe.get_doc(
        {
            "doctype": LINK_DOCTYPE,
            "team_id": mapping.team_id,
            "channel_id": mapping.channel_id,
            "message_id": message["id"],
            "root_message_id": root_message_id,
            "ticket": root.ticket,
            "communication": communication,
            "direction": "Inbound",
            "status": "Sent",
        }
    ).insert(ignore_permissions=True)


def update_message(link, message: dict, settings_doc):
    # An edit changes the text; screenshots and files already copied stay.
    # Teams sends "created" before a pasted picture is stored and "updated" once it is: pictures that were not
    # there before are copied now. Once a message has copied files, later edits keep them as they are.
    old = frappe.db.get_value("Communication", link.communication, "content") if link.communication else ""
    kept = FILES_BLOCK_RE.search(old or "")
    message_author = author(message, settings_doc.fallback_requester)
    files_block = kept.group(0) if kept else copy_files(message, link.ticket)
    content = rendered_message(message, message_author, files_block)
    if link.communication:
        frappe.db.set_value("Communication", link.communication, "content", content)
    if link.message_id == link.root_message_id and link.direction == "Inbound":
        values = {"subject": ticket_subject(message), "description": content}
        for key, value in ticket_fields(message, message_author["email"]).items():
            if key in ("ticket_type", "priority"):
                continue  # set at creation; an agent may have changed them since
            if not frappe.db.get_value("HD Ticket", link.ticket, key):
                values[key] = value
        frappe.db.set_value("HD Ticket", link.ticket, values)


def handle_lifecycle(item: dict):
    channel = frappe.db.get_value(
        "SmartOps Teams Channel",
        {"subscription_id": item.get("subscriptionId")},
        ["name", "team_id", "channel_id"],
        as_dict=True,
    )
    if not channel:
        return
    subscription_id, expiry = graph.subscribe(channel.team_id, channel.channel_id)
    frappe.db.set_value(
        "SmartOps Teams Channel",
        channel.name,
        {"subscription_id": subscription_id, "expires_at": expiry},
        update_modified=False,
    )


def process_notification(item: dict, settings_doc):
    if item.get("lifecycleEvent") in {"subscriptionRemoved", "reauthorizationRequired"}:
        handle_lifecycle(item)
        return
    team_id, channel_id, resource_message_id = parse_resource(item.get("resource", ""))
    mapping = channel_mapping(team_id, channel_id)
    if not mapping:
        return
    message = graph.notification_resource(item["resource"])
    if message.get("messageType") not in (None, "message"):
        return
    sender = (message.get("from") or {}).get("user") or {}
    if sender.get("id") == settings_doc.connected_user_id:
        return
    message_id = (item.get("resourceData") or {}).get("id") or message.get("id") or resource_message_id
    message["id"] = message_id
    existing = message_link(team_id, channel_id, message_id)
    if existing:
        update_message(existing, message, settings_doc)
    elif message.get("replyToId"):
        create_reply(mapping, message, message["replyToId"], settings_doc)
    else:
        create_root(mapping, message, settings_doc)


def process_notifications(items: list[dict]):
    previous_user = frappe.session.user or "Guest"
    frappe.set_user("Administrator")
    try:
        settings_doc = frappe.get_single(SETTINGS_DOCTYPE)
        if not settings_doc.enabled:
            return
        for item in items:
            try:
                try:
                    process_notification(item, settings_doc)
                except frappe.DuplicateEntryError:
                    # another worker stored this message a moment ago; handle this notice as an update of it
                    frappe.db.rollback()
                    process_notification(item, settings_doc)
                frappe.db.commit()
            except Exception:
                frappe.db.rollback()
                frappe.log_error(title="Teams notification processing failed")
    finally:
        frappe.set_user(previous_user)


def catch_up():
    """Every 30 minutes: tickets for posts Microsoft's notices missed (site update, outage, a failed job). Looks back
    three days, never past the channel's first handled post, so a channel's old history does not become tickets."""
    settings_doc = frappe.get_single(SETTINGS_DOCTYPE)
    if not settings_doc.enabled or not settings_doc.get_password("refresh_token", raise_exception=False):
        return
    now = frappe.utils.now_datetime()
    for channel in settings_doc.channels:
        if not channel.enabled:
            continue
        where = {"team_id": channel.team_id, "channel_id": channel.channel_id}
        first = frappe.db.get_value(LINK_DOCTYPE, where, "creation", order_by="creation asc")
        if not first:
            continue
        try:
            messages = graph.recent_messages(channel.team_id, channel.channel_id, max(first, now - timedelta(days=3)))
        except Exception as exc:
            graph.log_microsoft_error(f"Teams catch-up failed: {channel.channel_id}", exc)
            continue
        known = set(frappe.get_all(LINK_DOCTYPE, {**where, "message_id": ["in", [m["id"] for m in messages] or [""]]}, pluck="message_id"))
        items = []
        for m in messages:
            sender = (m.get("from") or {}).get("user") or {}
            if (
                m["id"] in known
                or m.get("messageType") != "message"
                or m.get("deletedDateTime")
                or sender.get("id") == settings_doc.connected_user_id
                or graph.local_time(m["createdDateTime"]) > now - timedelta(minutes=10)  # its notice may still be on its way
            ):
                continue
            resource = f"teams('{channel.team_id}')/channels('{channel.channel_id}')/messages('{m.get('replyToId') or m['id']}')"
            if m.get("replyToId"):
                resource += f"/replies('{m['id']}')"
            items.append({"resource": resource, "resourceData": {"id": m["id"]}})
        process_notifications(items)


def on_ticket_insert(doc, method=None):
    """A ticket made in Helpdesk (portal form or an agent) also starts a thread in the support channel, so the
    person and the team carry on there as with a Teams post. Off switch: site_config smartops_teams_no_helpdesk_threads."""
    if doc.get("is_teams_ticket") or frappe.conf.get("smartops_teams_no_helpdesk_threads"):
        return
    if not frappe.db.get_single_value(SETTINGS_DOCTYPE, "enabled"):
        return
    frappe.enqueue("smartops_teams_support.sync.post_ticket_thread", queue="short", enqueue_after_commit=True, ticket_name=doc.name)


def ticket_channel(agent_group: str | None):
    channels = frappe.get_all(
        "SmartOps Teams Channel",
        filters={"parent": SETTINGS_DOCTYPE, "parenttype": SETTINGS_DOCTYPE, "enabled": 1},
        fields=["team_id", "channel_id", "helpdesk_team"],
        order_by="idx asc",
    )
    same_team = [c for c in channels if agent_group and c.helpdesk_team == agent_group]
    return (same_team or channels or [None])[0]


def mention(email: str, full_name: str | None = None):
    """The person's name for a Teams post, with the mention that rings their Teams bell."""
    try:
        profile = graph.user(email)
    except requests.RequestException:
        profile = {}  # not a Teams user (outside PEAS): named without a mention
    name = profile.get("displayName") or full_name or email
    if not profile.get("id"):
        return html.escape(name), None
    user = {"id": profile["id"], "displayName": name, "userIdentityType": "aadUser"}
    return f'<at id="0">{html.escape(name)}</at>', [{"id": 0, "mentionText": name, "mentioned": {"user": user}}]


def post_ticket_thread(ticket_name: str):
    ticket = frappe.get_doc("HD Ticket", ticket_name)
    if ticket.is_teams_ticket:
        return
    channel = ticket_channel(ticket.agent_group)
    if not channel:
        return
    try:
        who, mentions = mention(ticket.raised_by, frappe.db.get_value("Contact", ticket.contact, "full_name"))
        details = text_content(ticket.description or "")
        details = details[:1500] + ("..." if len(details) > 1500 else "")
        content = (
            f"<p>{who} raised support ticket {ticket_link(ticket.name)} in Helpdesk: <strong>{html.escape(ticket.subject or '')}</strong></p>"
            + (f"<p>{html.escape(details)}</p>" if details else "")
            + logged_as(ticket)
            + "<p>To add details or screenshots, <strong>reply in this thread</strong>. The support team answers here.</p>"
        )
        response = graph.post_message(channel.team_id, channel.channel_id, content, mentions=mentions)
        frappe.db.set_value(
            "HD Ticket",
            ticket.name,
            {
                "is_teams_ticket": 1,
                "teams_team_id": channel.team_id,
                "teams_channel_id": channel.channel_id,
                "teams_root_message_id": response["id"],
                "teams_thread_url": response.get("webUrl"),
            },
            update_modified=False,
        )
        frappe.get_doc(
            {
                "doctype": LINK_DOCTYPE,
                "team_id": channel.team_id,
                "channel_id": channel.channel_id,
                "message_id": response["id"],
                "root_message_id": response["id"],
                "ticket": ticket.name,
                "direction": "Outbound",
                "status": "Sent",
            }
        ).insert(ignore_permissions=True)
        frappe.db.commit()
    except Exception as exc:
        frappe.db.rollback()
        graph.log_microsoft_error(f"Teams thread for Helpdesk ticket failed: ticket {ticket.name}", exc)
        frappe.get_doc(
            {
                "doctype": "HD Ticket Comment",
                "reference_ticket": ticket.name,
                "commented_by": "Administrator",
                "content": _("This ticket could not be posted to the Teams support channel. Answer it in Helpdesk."),
            }
        ).insert(ignore_permissions=True)
        frappe.db.commit()
