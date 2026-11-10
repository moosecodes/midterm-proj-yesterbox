"""Account-scoped, on-demand, plain-text Gmail message reader.

Never exposes raw MIME, attachment contents, or rendered message HTML.
"""
import base64
import binascii
import re
from html.parser import HTMLParser

from fastapi import APIRouter, Depends, HTTPException
from googleapiclient.errors import HttpError

from api.tenant import current_user, user_gmail_service

router = APIRouter(prefix="/api/v2", tags=["account-api"])
_ID = re.compile(r"^[a-fA-F0-9]{8,32}$")
_MAX_PART_BYTES = 512_000
_MAX_BODY_CHARS = 25_000


class _TextFromHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.ignore = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head", "svg"):
            self.ignore += 1
        elif tag in ("br", "p", "div", "li", "tr") and not self.ignore:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head", "svg") and self.ignore:
            self.ignore -= 1
        elif tag in ("p", "div", "li", "tr") and not self.ignore:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.ignore:
            self.parts.append(data)


def _decode(body):
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, str) or len(data) > _MAX_PART_BYTES * 2:
        return ""
    try:
        raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
        if len(raw) > _MAX_PART_BYTES:
            return ""
        return raw.decode("utf-8", errors="replace")
    except (ValueError, binascii.Error):
        return ""


def _body_text_with_status(payload):
    """Return (displayable body, is_incomplete) without hiding omitted text.

    Preview generation must reject truncated content rather than silently
    drop questions in the omitted tail of a long email.
    """
    plain, html = [], []
    incomplete = False

    def walk(part):
        nonlocal incomplete
        if not isinstance(part, dict):
            return
        # A filename or attachmentId signals an attachment; never fetch it.
        if part.get("filename") or part.get("body", {}).get("attachmentId"):
            return
        mime = str(part.get("mimeType", "")).lower()
        if mime in ("text/plain", "text/html"):
            part_body = part.get("body", {})
            content = _decode(part_body)
            if content:
                (plain if mime == "text/plain" else html).append(content)
            elif isinstance(part_body, dict) and part_body.get("data"):
                # Oversized/invalid encoded text must not silently disappear
                # from the reply context and cause a partial AI answer.
                incomplete = True
        for child in part.get("parts", []) or []:
            walk(child)

    walk(payload)
    if plain:
        full_text = "\n\n".join(plain)
    elif html:
        parser = _TextFromHTML()
        parser.feed("\n".join(html))
        full_text = "".join(parser.parts).strip()
    else:
        full_text = ""
    return full_text[:_MAX_BODY_CHARS], incomplete or len(full_text) > _MAX_BODY_CHARS


def _body_text(payload):
    """Compatibility helper for callers that need only display text."""
    return _body_text_with_status(payload)[0]


@router.get("/messages/{message_id}")
def message_detail(message_id: str, user_id: str = Depends(current_user)):
    if not _ID.fullmatch(message_id):
        raise HTTPException(status_code=404, detail="Message not found")
    service = user_gmail_service(user_id)
    try:
        msg = service.users().messages().get(userId="me", id=message_id, format="full").execute(num_retries=2)
    except HttpError as exc:
        if int(exc.resp.status) in (404, 410):
            raise HTTPException(status_code=404, detail="Message not found") from exc
        raise HTTPException(status_code=502, detail="Unable to retrieve message") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Unable to retrieve message") from exc

    # Only display messages currently in this account's inbox.
    if "INBOX" not in msg.get("labelIds", []):
        raise HTTPException(status_code=404, detail="Message not found")
    payload = msg.get("payload") or {}
    headers = {str(h.get("name", "")).lower(): str(h.get("value", ""))
               for h in payload.get("headers", []) if isinstance(h, dict)}
    body_text, incomplete = _body_text_with_status(payload)
    return {
        "message_id": message_id,
        "sender": headers.get("from", ""),
        "recipient": headers.get("to", ""),
        "subject": headers.get("subject", ""),
        "date": headers.get("date", ""),
        "body_text": body_text,
        "truncated": incomplete,
        "has_attachments": _has_attachments(payload),
    }


def _has_attachments(payload):
    if not isinstance(payload, dict):
        return False
    if payload.get("filename") or payload.get("body", {}).get("attachmentId"):
        return True
    return any(_has_attachments(p) for p in payload.get("parts", []) or [])


def install_message_detail(app):
    app.include_router(router)
