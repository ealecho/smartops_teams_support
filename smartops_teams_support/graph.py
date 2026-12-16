import base64
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlencode

import frappe
import requests
from frappe.utils import convert_utc_to_system_timezone, get_datetime, get_url, now_datetime
from frappe.utils.password import set_encrypted_password

from smartops_teams_support.utils import subscription_expiration, with_forwarded

GRAPH = "https://graph.microsoft.com/v1.0"
SCOPES = (
    "offline_access User.Read User.ReadBasic.All Team.ReadBasic.All "
    "Channel.ReadBasic.All ChannelMessage.Read.All ChannelMessage.Send Files.ReadWrite.All"
)
REFRESH_SCOPE = "https://graph.microsoft.com/.default offline_access"
# Files copied between Teams and Helpdesk, in bytes
MAX_FILE_SIZE = 25 * 1024 * 1024
TOKEN_CACHE_KEY = "smartops_teams_support_access_token"
SETTINGS_DOCTYPE = "SmartOps Teams Support Settings"


def settings():
    return frappe.get_single(SETTINGS_DOCTYPE)


def log_microsoft_error(title: str, exc: Exception):
    response = getattr(exc, "response", None)
    details = frappe.get_traceback()
    if response is not None:
        details += f"\n\nMicrosoft HTTP {response.status_code}: {response.text[:2000]}"
    frappe.log_error(message=details, title=title)


def redirect_uri():
    return get_url("/api/method/smartops_teams_support.api.oauth_callback")


def webhook_url():
    return get_url("/api/method/smartops_teams_support.api.graph_webhook")


def token_url(doc=None):
    doc = doc or settings()
    return f"https://login.microsoftonline.com/{doc.tenant_id}/oauth2/v2.0/token"


def authorization_url(state: str, challenge: str):
    doc = settings()
    query = urlencode(
        {
            "client_id": doc.client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri(),
            "response_mode": "query",
            "scope": SCOPES,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    return f"https://login.microsoftonline.com/{doc.tenant_id}/oauth2/v2.0/authorize?{query}"


def exchange_code(code: str, verifier: str):
    doc = settings()
    response = requests.post(
        token_url(doc),
        data={
            "client_id": doc.client_id,
            "client_secret": doc.get_password("client_secret"),
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri(),
            "scope": SCOPES,
            "code_verifier": verifier,
        },
        timeout=20,
    )
    response.raise_for_status()
    save_tokens(doc, response.json())


def save_tokens(doc, payload: dict):
    refresh_token = payload.get("refresh_token")
    if refresh_token:
        set_encrypted_password(doc.doctype, doc.name, refresh_token, "refresh_token")
    elif not doc.get_password("refresh_token", raise_exception=False):
        frappe.throw("Microsoft did not return a refresh token. Reconnect with offline_access consent")
    frappe.cache().set_value(
        TOKEN_CACHE_KEY,
        payload["access_token"],
        expires_in_sec=max(int(payload.get("expires_in", 3600)) - 60, 60),
    )


def access_token(force_refresh=False):
    if not force_refresh and (token := frappe.cache().get_value(TOKEN_CACHE_KEY)):
        return token.decode() if isinstance(token, bytes) else token

    doc = settings()
    refresh_token = doc.get_password("refresh_token", raise_exception=False)
    if not refresh_token:
        frappe.throw("Connect a Microsoft account in SmartOps Teams Support Settings")
    response = requests.post(
        token_url(doc),
        data={
            "client_id": doc.client_id,
            "client_secret": doc.get_password("client_secret"),
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            # Whatever the account has granted: asking for a permission it has not granted yet
            # (e.g. Files after an upgrade, before Connect is clicked again) would break all sync.
            "scope": REFRESH_SCOPE,
        },
        timeout=20,
    )
    response.raise_for_status()
    payload = response.json()
    save_tokens(doc, payload)
    return payload["access_token"]


def request(method: str, path: str, raw: bool = False, timeout: int = 20, **kwargs):
    token = access_token()
    for attempt in range(3):
        response = requests.request(
            method,
            f"{GRAPH}{path}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=timeout,
            **kwargs,
        )
        if response.status_code == 401 and attempt == 0:
            frappe.cache().delete_value(TOKEN_CACHE_KEY)
            token = access_token(force_refresh=True)
            continue
        if response.status_code == 429 and attempt < 2:
            retry_after = response.headers.get("Retry-After", "1")
            time.sleep(min(int(retry_after) if retry_after.isdigit() else 1, 5))
            continue
        response.raise_for_status()
        if raw:
            return response.content
        return response.json() if response.content else {}
    response.raise_for_status()


def me():
    return request("GET", "/me?$select=id,displayName,mail,userPrincipalName")


def joined_teams():
    return request("GET", "/me/joinedTeams?$select=id,displayName").get("value", [])


def team_channels(team_id: str):
    return request(
        "GET",
        f"/teams/{quote(team_id, safe='')}/channels?$select=id,displayName,membershipType",
    ).get("value", [])


def user(user_id: str):
    return request(
        "GET",
        f"/users/{quote(user_id, safe='')}?$select=id,displayName,mail,userPrincipalName",
    )


def original_sender_name(sender: dict):
    """Who wrote a forwarded message. Teams may give only the person's id, so the name is then looked up."""
    for who in sender.values():  # user, application or device
        if isinstance(who, dict) and who.get("displayName"):
            return who["displayName"]
    person = sender.get("user") or {}
    try:
        name = user(person["id"]).get("displayName") if person.get("id") else None
    except requests.RequestException as exc:
        log_microsoft_error("Teams forward: sender's name could not be looked up", exc)
        return None
    if not name:
        frappe.log_error(title="Teams forward: no sender name", message=frappe.as_json(sender))
    return name


def notification_resource(resource: str):
    return with_forwarded(request("GET", "/" + resource.lstrip("/")), original_sender_name)


def message(team_id: str, channel_id: str, message_id: str):
    return with_forwarded(
        request(
            "GET",
            f"/teams/{quote(team_id, safe='')}/channels/{quote(channel_id, safe='')}/messages/"
            f"{quote(message_id, safe='')}",
        ),
        original_sender_name,
    )


def local_time(value: str):
    """A Microsoft date-time (UTC) in the site's time zone."""
    return convert_utc_to_system_timezone(get_datetime(value)).replace(tzinfo=None)


def recent_messages(team_id: str, channel_id: str, since) -> list[dict]:
    """The channel's posts and replies written after `since` (site time), oldest first."""
    path = f"/teams/{quote(team_id, safe='')}/channels/{quote(channel_id, safe='')}/messages?$top=50&$expand=replies"
    found = []
    for _page in range(10):
        data = request("GET", path, timeout=60)
        # Microsoft lists threads by their latest change, so a page without a recent one is the last to read
        page = [m for post in data.get("value", []) for m in [post, *(post.get("replies") or [])]]
        found += [m for m in page if local_time(m["createdDateTime"]) > since]
        following = data.get("@odata.nextLink")
        if not following or not any(local_time(m.get("lastModifiedDateTime") or m["createdDateTime"]) > since for m in page):
            break
        path = following.removeprefix(GRAPH)
    return sorted(found, key=lambda m: get_datetime(m["createdDateTime"]))


def reply(
    team_id: str,
    channel_id: str,
    root_message_id: str,
    content: str,
    files: list | None = None,
    mentions: list | None = None,
    images: list | None = None,
):
    """Post a reply in the thread. `files` are drive items from upload_to_channel, shown as attachments.
    `mentions` match <at id="n"> tags in the content; a mentioned person gets a Teams notification.
    `images` are (bytes, content type) pairs shown inside the message, as a picture pasted in Teams is."""
    hosted = []
    for number, (data, content_type) in enumerate(images or [], start=1):
        content += f'<p><img src="../hostedContents/{number}/$value" style="max-width:100%"></p>'
        hosted.append(
            {
                "@microsoft.graph.temporaryId": str(number),
                "contentBytes": base64.b64encode(data).decode(),
                "contentType": content_type,
            }
        )
    attachments = []
    for item in files or []:
        attachment_id = drive_item_guid(item)
        content += f'<attachment id="{attachment_id}"></attachment>'
        attachments.append(
            {"id": attachment_id, "contentType": "reference", "contentUrl": item["webUrl"], "name": item["name"]}
        )
    body = {"body": {"contentType": "html", "content": content}}
    if attachments:
        body["attachments"] = attachments
    if hosted:
        body["hostedContents"] = hosted
    if mentions:
        body["mentions"] = mentions
    return request(
        "POST",
        f"/teams/{quote(team_id, safe='')}/channels/{quote(channel_id, safe='')}/messages/"
        f"{quote(root_message_id, safe='')}/replies",
        json=body,
    )


def post_message(team_id: str, channel_id: str, content: str, mentions: list | None = None):
    """Start a new thread in the channel, as the connected account (whose posts the sync ignores)."""
    body = {"body": {"contentType": "html", "content": content}}
    if mentions:
        body["mentions"] = mentions
    return request(
        "POST", f"/teams/{quote(team_id, safe='')}/channels/{quote(channel_id, safe='')}/messages", json=body
    )


def drive_item_guid(item: dict) -> str:
    """Teams wants the drive item's GUID, found in its eTag: "{GUID},1"."""
    match = re.search(r"\{([0-9A-Fa-f-]{36})\}", item.get("eTag") or "")
    if not match:
        raise ValueError(f"Unexpected eTag on uploaded file {item.get('name')}")
    return match.group(1).lower()


def hosted_content(url: str) -> bytes:
    """An image pasted into a Teams message (its <img src> is a Graph hostedContents URL)."""
    if not url.startswith(GRAPH + "/") or "/hostedContents/" not in url:
        raise ValueError("Not a Teams hosted content URL")
    return request("GET", url[len(GRAPH):], raw=True, timeout=60)


def shared_file(content_url: str) -> tuple[str, bytes]:
    """A file attached to a Teams message (kept in SharePoint / OneDrive). Returns (name, bytes)."""
    share = "u!" + base64.urlsafe_b64encode(content_url.encode()).decode().rstrip("=")
    item = request("GET", f"/shares/{share}/driveItem?$select=name,size")
    if (item.get("size") or 0) > MAX_FILE_SIZE:
        raise ValueError(f"{item.get('name')} is larger than {MAX_FILE_SIZE // (1024 * 1024)} MB")
    return item.get("name"), request("GET", f"/shares/{share}/driveItem/content", raw=True, timeout=120)


def upload_to_channel(team_id: str, channel_id: str, file_name: str, content: bytes) -> dict:
    """Put a file in the channel's Files folder (renamed if the name is taken). Returns the drive item."""
    folder = request("GET", f"/teams/{quote(team_id, safe='')}/channels/{quote(channel_id, safe='')}/filesFolder")
    drive_id = folder["parentReference"]["driveId"]
    return request(
        "PUT",
        f"/drives/{quote(drive_id, safe='')}/items/{quote(folder['id'], safe='')}:/{quote(file_name, safe='')}:/content"
        "?@microsoft.graph.conflictBehavior=rename",
        data=content,
        timeout=120,
    )


def subscribe(team_id: str, channel_id: str, subscription_id: str | None = None):
    payload = {"expirationDateTime": subscription_expiration(datetime.now(timezone.utc))}
    if subscription_id:
        data = request("PATCH", f"/subscriptions/{subscription_id}", json=payload)
    else:
        doc = settings()
        payload.update(
            {
                "changeType": "created,updated",
                "notificationUrl": webhook_url(),
                "lifecycleNotificationUrl": webhook_url(),
                "resource": f"/teams/{team_id}/channels/{channel_id}/messages",
                "includeResourceData": False,
                "clientState": doc.get_password("webhook_secret"),
            }
        )
        data = request("POST", "/subscriptions", json=payload)
    return data["id"], local_time(data["expirationDateTime"])


def ensure_subscriptions():
    doc = settings()
    if not doc.enabled or not doc.get_password("refresh_token", raise_exception=False):
        return
    renew_before = now_datetime() + timedelta(hours=24)
    for channel in doc.channels:
        if not channel.enabled:
            continue
        expires_at = get_datetime(channel.expires_at) if channel.expires_at else None
        if channel.subscription_id and expires_at and expires_at > renew_before:
            continue
        try:
            subscription_id, expiry = subscribe(
                channel.team_id, channel.channel_id, channel.subscription_id
            )
        except requests.HTTPError as exc:
            if channel.subscription_id and exc.response is not None and exc.response.status_code == 404:
                try:
                    subscription_id, expiry = subscribe(channel.team_id, channel.channel_id)
                except Exception as retry_exc:
                    log_microsoft_error(f"Teams subscription failed: {channel.channel_id}", retry_exc)
                    continue
            else:
                log_microsoft_error(f"Teams subscription failed: {channel.channel_id}", exc)
                continue
        except Exception as exc:
            log_microsoft_error(f"Teams subscription failed: {channel.channel_id}", exc)
            continue
        frappe.db.set_value(
            channel.doctype,
            channel.name,
            {"subscription_id": subscription_id, "expires_at": expiry},
            update_modified=False,
        )
