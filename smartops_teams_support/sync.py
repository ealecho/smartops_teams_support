import html
import re

import frappe
import requests

from smartops_teams_support import graph
from smartops_teams_support.utils import parse_resource, response_time_text, safe_html, ticket_subject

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
            "direction": "Inbound",
        },
    )
    return frappe.get_doc(LINK_DOCTYPE, name) if name else None


def author(message: dict, fallback: str):
    sender = (message.get("from") or {}).get("user") or {}
    profile = {}
    if sender.get("id"):
        try:
            profile = graph.user(sender["id"])
        except requests.RequestException:
            frappe.log_error(title="Teams user profile lookup failed")
    return {
        "name": profile.get("displayName") or sender.get("displayName") or "Teams user",
        "email": profile.get("mail") or profile.get("userPrincipalName") or fallback,
    }


IMAGE_SRC_RE = re.compile(r"<img\b[^>]*\bsrc=\"([^\"]+)\"", re.IGNORECASE)
FILES_BLOCK_RE = re.compile(r'<div class="teams-files">.*?</div>', re.DOTALL)


def rendered_message(message: dict, message_author: dict, files_block: str = ""):
    content = safe_html(message.get("body", {}).get("content", ""))
    result = f"<p><strong>{html.escape(message_author['name'])}</strong> via Microsoft Teams</p><p>{content}</p>"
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


def acknowledge(ticket_name: str, user_id: str | None, user_name: str):
    """Confirm in the Teams thread that the post is now a ticket, so the person adds follow-ups in the thread.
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
        f"<p>{who}, thanks. Your request is now support ticket <strong>#{ticket.name}</strong>: {html.escape(ticket.subject)}</p>"
        + (f"<p>We aim to reply within {response_time_text(seconds, day_seconds)}.</p>" if seconds else "")
        + "<p>To add details or screenshots, <strong>reply in this thread</strong>. A new post starts a new ticket.</p>"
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
            user_id=sender.get("id"),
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
    old = frappe.db.get_value("Communication", link.communication, "content") if link.communication else ""
    kept = FILES_BLOCK_RE.search(old or "")
    content = rendered_message(message, author(message, settings_doc.fallback_requester), kept.group(0) if kept else "")
    if link.communication:
        frappe.db.set_value("Communication", link.communication, "content", content)
    if link.message_id == link.root_message_id:
        frappe.db.set_value(
            "HD Ticket",
            link.ticket,
            {"subject": ticket_subject(message), "description": content},
        )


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
                process_notification(item, settings_doc)
                frappe.db.commit()
            except Exception:
                frappe.db.rollback()
                frappe.log_error(title="Teams notification processing failed")
    finally:
        frappe.set_user(previous_user)
