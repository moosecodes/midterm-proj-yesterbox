"""Step 10E: account-owned, approved Gmail drafts with durable duplicate guards.

Never calls Gmail messages.send or drafts.send. Does not import the CLI global service.
"""
import base64
import re
import threading
import time
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import getaddresses, parseaddr
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from googleapiclient.errors import HttpError

from api.tenant import current_user, user_gmail_service
from api.web_auth import require_csrf
from api.message_detail import _body_text_with_status, _MAX_BODY_CHARS
from api import draft_ledger, local_drafts

router = APIRouter(prefix="/api/v2", tags=["draft-review"])
_ID = re.compile(r"^[a-fA-F0-9]{8,32}$")
# Same-process lock reduces redundant Gmail reads; persistent ledger provides the
# cross-process reservation. All API instances must use the same ledger DB.
_locks_guard = threading.Lock()
_locks = {}
_preview_guard = threading.Lock()
_last_preview = {}

class PreviewRequest(BaseModel):
    message_id: str
    # The browser's IANA time zone. Without it, a reply never states availability.
    time_zone: str | None = Field(default=None, max_length=64)

    @field_validator("time_zone")
    @classmethod
    def known_time_zone(cls, value):
        try:
            if value is not None:
                ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
            raise ValueError("Unknown time zone") from exc
        return value

class SaveRequest(BaseModel):
    message_id: str
    body: str = Field(min_length=1, max_length=8000)
    approved: bool = False
    revision: int | None = Field(default=None, ge=1)


class ResolveRequest(BaseModel):
    thread_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")
    checked_gmail: bool = False


class LocalEditRequest(BaseModel):
    body: str = Field(max_length=8000)
    expected_revision: int = Field(ge=1)


def _header(message, name):
    for h in (message.get("payload") or {}).get("headers", []):
        if str(h.get("name", "")).lower() == name.lower():
            return str(h.get("value", ""))
    return ""


def _gmail(service, operation):
    try:
        return operation.execute(num_retries=2)
    except HttpError as exc:
        if int(exc.resp.status) in (404, 410):
            raise HTTPException(404, "Message not found") from exc
        raise HTTPException(502, "Gmail request failed") from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, "Gmail request failed") from exc


class _DraftRejected(Exception):
    """Gmail answered with a definite refusal: nothing was written."""


# Statuses where Gmail has told us it did not perform the write. Timeouts,
# 5xx and anything unrecognised stay "uncertain": the draft may exist.
_DEFINITE_REJECTIONS = frozenset({400, 401, 403, 404, 413, 429})


def _definitely_rejected(exc) -> bool:
    try:
        return int(exc.resp.status) in _DEFINITE_REJECTIONS
    except (AttributeError, TypeError, ValueError):
        return False


def _create_draft_without_retry(operation):
    """Make exactly one Gmail drafts.create attempt.

    Gmail may persist the draft even when the response is lost. Automatically
    retrying a non-idempotent create can therefore produce two drafts.
    Callers must keep the ledger reservation when the outcome is uncertain,
    and release it only for _DraftRejected.
    """
    try:
        return operation.execute(num_retries=0)
    except HttpError as exc:
        if _definitely_rejected(exc):
            raise _DraftRejected() from exc
        # Do not leak provider responses, and do not reinterpret 404/410 as
        # message-not-found after a write that might have succeeded.
        raise HTTPException(502, "Gmail draft creation outcome uncertain") from exc
    except Exception as exc:
        raise HTTPException(502, "Gmail draft creation outcome uncertain") from exc


def _reply_context(service, message_id):
    if not _ID.fullmatch(message_id):
        raise HTTPException(404, "Message not found")
    original = _gmail(service, service.users().messages().get(userId="me", id=message_id, format="full"))
    if "INBOX" not in original.get("labelIds", []):
        raise HTTPException(404, "Message not found")
    thread_id = original.get("threadId")
    if not thread_id:
        raise HTTPException(409, "Message has no conversation thread")
    thread = _gmail(service, service.users().threads().get(userId="me", id=thread_id, format="metadata"))
    messages = thread.get("messages", [])
    # Gmail includes unsent draft messages in thread history. A newer draft
    # must not make the incoming message stale for read-only reply previews.
    # Still reject replies to genuinely older (non-draft) messages, including
    # when validating a save. Missing chronology fails closed.
    non_drafts = [
        message for message in messages
        if "DRAFT" not in (message.get("labelIds") or [])
    ]
    if not non_drafts or not any(
        message.get("id") == message_id for message in non_drafts
    ):
        raise HTTPException(409, "Unable to verify conversation chronology")
    try:
        newest = max(non_drafts, key=lambda message: int(message["internalDate"]))
    except (KeyError, TypeError, ValueError):
        raise HTTPException(409, "Unable to verify conversation chronology") from None
    if newest.get("id") != message_id:
        raise HTTPException(409, "A newer message exists in this conversation")
    from_address = parseaddr(_header(original, "From"))[1].lower()
    recipient = parseaddr(_header(original, "Reply-To") or _header(original, "From"))[1].lower()
    account = _gmail(service, service.users().getProfile(userId="me")).get("emailAddress", "").lower()
    to_addresses = [a.lower() for _, a in getaddresses([_header(original, "To")])]
    # Avoid alias/BCC, forwards, own mail, automated senders, and missing RFC IDs.
    subject = _header(original, "Subject")
    rfc_id = _header(original, "Message-ID")
    if (not recipient or not from_address or not account or account not in to_addresses
            or recipient == account or from_address == account
            or subject.lower().startswith(("fw:", "fwd:"))
            or not rfc_id or "\r" in rfc_id or "\n" in rfc_id
            or any(w in recipient for w in ("noreply", "no-reply", "mailer-daemon"))):
        raise HTTPException(409, "This message is not eligible for a safe reply draft")
    # Avoid reflecting attacker-controlled raw headers into outgoing MIME.
    if any("\r" in x or "\n" in x for x in (subject, recipient, account)):
        raise HTTPException(409, "Invalid email headers")
    body, body_truncated = _body_text_with_status(original.get("payload") or {})
    return {
        "message_id": message_id, "thread_id": thread_id, "to": recipient,
        "sender_name": parseaddr(_header(original, "From"))[0] or from_address,
        "account": account, "subject": subject, "rfc_id": rfc_id,
        "references": _header(original, "References"), "thread_messages": messages,
        "stale_conversation": False,
        "body": body, "body_truncated": body_truncated,
        "received": datetime.fromtimestamp(int(newest["internalDate"]) / 1000, timezone.utc),
    }


def _no_draft_in_thread(service, thread_id):
    token = None
    while True:
        params = {"userId": "me", "maxResults": 100}
        if token:
            params["pageToken"] = token
        page = _gmail(service, service.users().drafts().list(**params))
        if any(d.get("message", {}).get("threadId") == thread_id for d in page.get("drafts", [])):
            raise HTTPException(409, "A Gmail draft already exists in this conversation")
        token = page.get("nextPageToken")
        if not token:
            return


def _allow_new_message_approval(user_id, context):
    """Saved prior messages are allowed only when provably older in this thread.

    Pending/uncertain approvals always block; a saved approval never permits
    a repeat for its original message, even if its Gmail draft disappeared.
    """
    previous = draft_ledger.approvals_in_thread(user_id, context["thread_id"])
    if not previous:
        return

    # A repeated approval for the same message must always be rejected.
    if any(
        entry["message_id"] == context["message_id"]
        for entry in previous
    ):
        raise HTTPException(
            status_code=409,
            detail="A draft approval already exists for this message",
        )

    # Never permit another draft without verified thread history.
    if not isinstance(context.get("thread_messages"), list):
        raise HTTPException(
            status_code=409,
            detail="Unable to verify Gmail conversation history",
        )
    messages = {m.get("id"): m for m in context["thread_messages"]}
    current = messages.get(context["message_id"])
    try:
        current_time = int(current["internalDate"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(409, "Unable to verify conversation chronology") from None
    for approval in previous:
        if approval["status"] != "saved":
            raise HTTPException(409, "Previous draft outcome must be reviewed before another reply")
        old = messages.get(approval["message_id"])
        try:
            old_time = int(old["internalDate"])
        except (KeyError, TypeError, ValueError):
            raise HTTPException(409, "Unable to verify previous conversation message") from None
        if approval["message_id"] == context["message_id"] or old_time >= current_time:
            raise HTTPException(409, "A draft approval already exists for this message")


def _throttle_preview(user_id):
    now = time.monotonic()
    with _preview_guard:
        if now - _last_preview.get(user_id, -999999) < 5:
            raise HTTPException(429, "Please wait before generating another reply")
        _last_preview[user_id] = now


def _hold_title(context):
    subject = re.sub(r"^(?:\s*re:)+\s*", "", context["subject"], flags=re.IGNORECASE).strip()
    name = " ".join(context.get("sender_name", context["to"]).split())
    return f"Hold: {subject[:120] or 'Meeting'} with {name[:60]}"


def _stored_hold(user_id, message_id):
    try:
        draft = local_drafts.load(user_id, message_id)
    except Exception:
        return None  # An unreadable old draft must not block a new one.
    return draft and draft["hold"]


@router.post("/drafts/preview")
def preview_draft(payload: PreviewRequest, request: Request, user_id: str = Depends(current_user)):
    require_csrf(request)
    _throttle_preview(user_id)
    service = user_gmail_service(user_id)
    context = _reply_context(service, payload.message_id)
    # Never generate a seemingly complete reply from silently clipped email
    # text. Gmail messages up to _MAX_BODY_CHARS are passed in full; longer
    # messages need a separately designed, verified long-context pipeline.
    if context.get("body_truncated"):
        raise HTTPException(
            422,
            "Email text is incomplete or exceeds the "
            f"{_MAX_BODY_CHARS:,}-character limit. "
            "Reply generation is unavailable because part of the message "
            "would be omitted; no working reply was changed.",
        )
    # A preview is read-only: no Gmail draft or approval ledger entry is created.
    # Prior saved/pending/uncertain approvals and existing Gmail drafts must not
    # prevent regenerating text. Keep those checks in save_draft(), where they
    # protect the non-idempotent Gmail drafts.create operation.
    # Do not import the legacy CLI Gmail singleton. Only the AI helper is used.
    try:
        from api.reply_request_extractor import extract_reply_requests, format_email_for_reply
        from api.reply_composer import compose_structured_reply
        from api.reply_availability import availability_answers
        from api.usage import usage_scope

        email_text = format_email_for_reply(context['subject'], context['to'], context['body'])

        # Every AI call must share the account's draft-preview usage scope.
        # This endpoint generates a preview only; it never writes to Gmail.
        with usage_scope(user_id, operation="draft_preview"):
            plan = extract_reply_requests(email_text)
            # Scheduling requests are answered from Google Calendar when possible;
            # otherwise the reply keeps a placeholder for the owner to fill in.
            availability, calendar_status, hold = availability_answers(
                user_id, email_text, plan,
                received=context.get("received"), time_zone=payload.time_zone,
                message_id=payload.message_id, title=_hold_title(context),
                previous_hold=_stored_hold(user_id, payload.message_id),
            )
            text = compose_structured_reply(
                email_text, plan, **({"availability": availability} if availability else {}))

        if not text.strip() or len(text) > 8000:
            raise ValueError("Invalid draft text")
    except Exception as exc:
        import logging
        logger = logging.getLogger("yesterbox.draft_preview")

        # Log only approved error categories, never exception messages,
        # email content, message IDs, or generated draft text.
        error_type = type(exc).__name__
        category = "other"

        if isinstance(exc, ValueError):
            category = (
                "semantic_validation"
                if str(exc).startswith("SEMANTIC_MISMATCH:")
                else "invalid_ai_output"
            )

        logger.error(
            "draft_preview_failed category=%s error_type=%s",
            category,
            error_type,
        )

        # Log only predefined request IDs and validation categories.
        # Never log original email text, AI responses, or raw exceptions.
        if category == "semantic_validation":
            import re

            safe_failures = re.findall(
                r"R[1-9][0-9]*: (?:relevance|completeness|grounding)"
                r"(?:, (?:relevance|completeness|grounding))*",
                str(exc),
            )

            if safe_failures:
                logger.error(
                    "draft_preview_semantic_checks=%s",
                    safe_failures[:20],
                )

        # Pydantic field locations and error codes only.
        # Never log input values, exception messages, or AI output.
        from pydantic import ValidationError

        if isinstance(exc, ValidationError):
            safe_errors = [
                {
                    "field": ".".join(
                        str(part)
                        for part in error["loc"]
                        if isinstance(part, int)
                        or (
                            isinstance(part, str)
                            and part in {
                                "requests",
                                "request",
                                "kind",
                                "status",
                                "supporting_evidence",
                                "owner_input_needed",
                            }
                        )
                    ),
                    "type": error["type"],
                    "reason": next(
                        (
                            code
                            for code in (
                                "PLAN_SUPPORTED_MISSING_EVIDENCE",
                                "PLAN_SUPPORTED_HAS_OWNER_INPUT",
                                "PLAN_OWNER_INPUT_MISSING",
                                "PLAN_OWNER_INPUT_HAS_EVIDENCE",
                            )
                            if code in str(error.get("msg", ""))
                        ),
                        "unknown",
                    ),
                }
                for error in exc.errors(
                    include_input=False,
                    include_context=False,
                    include_url=False,
                )[:10]
            ]

            logger.error(
                "draft_preview_schema_errors=%s",
                safe_errors,
            )

        from api.quota import BudgetExceeded, BudgetConfigurationError
        if isinstance(exc, BudgetExceeded):
            raise HTTPException(429, "AI spending limit reached") from exc
        if isinstance(exc, BudgetConfigurationError):
            raise HTTPException(503, "AI spending limits unavailable") from exc
        raise HTTPException(502, "Unable to generate reply preview") from exc
    # One encrypted working copy per account+message, replaced by successful
    # regeneration. A failed generation preserves the previous working copy.
    try:
        revision = local_drafts.replace_generated(
            user_id, payload.message_id, context["to"],
            _reply_subject(context["subject"]), text.strip(),
            context["stale_conversation"], hold,
        )
    except Exception as exc:
        raise HTTPException(503, "Unable to persist working reply; no Gmail draft created") from exc
    return {
        "message_id": payload.message_id,
        "to": context["to"],
        "subject": _reply_subject(context["subject"]),
        "body": text.strip(),
        "saved": False,
        "synced": False,
        "revision": revision,
        "stale_conversation": context["stale_conversation"],
        "calendar_status": calendar_status,
        "hold": hold,
    }


@router.get("/drafts/local/{message_id}")
def get_working_draft(message_id: str, user_id: str = Depends(current_user)):
    if not _ID.fullmatch(message_id):
        raise HTTPException(404, "Working reply not found")
    try:
        record = local_drafts.load(user_id, message_id)
    except Exception as exc:
        raise HTTPException(503, "Unable to read working reply") from exc
    if record is None:
        raise HTTPException(404, "Working reply not found")
    return record


@router.put("/drafts/local/{message_id}")
def edit_working_draft(message_id: str, payload: LocalEditRequest,
                       request: Request, user_id: str = Depends(current_user)):
    require_csrf(request)
    if not _ID.fullmatch(message_id):
        raise HTTPException(404, "Working reply not found")
    try:
        revision = local_drafts.update_body(
            user_id, message_id, payload.body, payload.expected_revision
        )
    except local_drafts.RevisionConflict as exc:
        raise HTTPException(409, "Working reply changed; reopen the message") from exc
    except Exception as exc:
        raise HTTPException(503, "Unable to save working reply") from exc
    return {"message_id": message_id, "revision": revision, "saved_locally": True}


def _reply_subject(subject):
    return subject if subject.lower().startswith("re:") else "Re: " + (subject or "(No subject)")


@router.post("/drafts/save", status_code=201)
def save_draft(payload: SaveRequest, request: Request, user_id: str = Depends(current_user)):
    require_csrf(request)
    if payload.approved is not True:
        raise HTTPException(400, "Explicit approval is required")
    if not payload.body.strip():
        raise HTTPException(422, "Draft body must not be empty")
    if payload.revision is not None:
        try:
            local = local_drafts.load(user_id, payload.message_id)
        except Exception as exc:
            raise HTTPException(503, "Unable to verify working reply") from exc
        if local is None or local['revision'] != payload.revision or local['body'] != payload.body:
            raise HTTPException(409, "Working reply changed; reload before saving")
    service = user_gmail_service(user_id)
    # Lock is account+message scoped, and only held around Gmail recheck+write.
    lock_id = (user_id, payload.message_id)
    with _locks_guard:
        lock = _locks.setdefault(lock_id, threading.Lock())
    with lock:
        context = _reply_context(service, payload.message_id)
        _allow_new_message_approval(user_id, context)
        _no_draft_in_thread(service, context["thread_id"])
        operation = draft_ledger.reserve(user_id, context["thread_id"], payload.message_id)
        if operation is None:
            raise HTTPException(409, "A draft approval already exists for this conversation; check Gmail Drafts")
        email = EmailMessage()
        email["From"] = context["account"]
        email["To"] = context["to"]
        email["Subject"] = _reply_subject(context["subject"])
        email["In-Reply-To"] = context["rfc_id"]
        ref = context["references"].strip()
        email["References"] = f"{ref} {context['rfc_id']}".strip() if ref and "\n" not in ref and "\r" not in ref else context["rfc_id"]
        email.set_content(payload.body.strip())
        raw = base64.urlsafe_b64encode(email.as_bytes()).decode("ascii")
        try:
            # Non-idempotent Gmail create must never be automatically retried.
            draft = _create_draft_without_retry(service.users().drafts().create(userId="me", body={
                "message": {"raw": raw, "threadId": context["thread_id"]}
            }))
            draft_id = draft.get("id")
            if not draft_id:
                raise HTTPException(502, "Gmail did not confirm draft creation; check Gmail Drafts")
            draft_ledger.mark_saved(user_id, context["thread_id"], operation, draft_id)
        except _DraftRejected as exc:
            # Gmail refused the request outright, so no draft exists and the
            # conversation must not stay locked.
            draft_ledger.release(user_id, context["thread_id"], operation)
            raise HTTPException(502, "Gmail rejected the draft, so nothing was saved. You can try again.") from exc
        except Exception as exc:
            # Gmail may have saved the draft even if the response was interrupted.
            # Preserve reservation instead of risking a duplicate on retry.
            draft_ledger.mark_uncertain(user_id, context["thread_id"], operation)
            raise HTTPException(502, "Draft outcome uncertain; check Gmail Drafts before taking further action") from exc
    if payload.revision is not None:
        try:
            local_drafts.mark_synced(user_id, payload.message_id, payload.revision)
        except Exception:
            # Gmail succeeded; never convert local metadata failure into a
            # misleading Gmail-write error or attempt another Gmail write.
            pass
    return {"saved": True, "draft_id": draft_id, "thread_id": context["thread_id"], "sent": False}


@router.post("/drafts/update")
def update_saved_draft(payload: SaveRequest, request: Request,
                       user_id: str = Depends(current_user)):
    """Replace the ONE existing Yesterbox-approved Gmail draft, never create/send.

    No automatic retries. If Google acknowledges the update ambiguously,
    preserve a locked uncertain status for manual reconciliation.
    """
    require_csrf(request)
    if payload.approved is not True or not payload.body.strip():
        raise HTTPException(400, "Explicit approval and nonempty draft body required")
    if payload.revision is None:
        raise HTTPException(422, "A current working-reply revision is required")
    # Reject old edits and stale browser tabs before touching Gmail.
    try:
        local = local_drafts.load(user_id, payload.message_id)
    except Exception as exc:
        raise HTTPException(503, "Unable to verify working reply") from exc
    if (local is None or local['revision'] != payload.revision
            or local['body'] != payload.body):
        raise HTTPException(409, "Working reply changed; reload before saving")

    service = user_gmail_service(user_id)
    context = _reply_context(service, payload.message_id)
    # Lock by conversation across API threads; persistent ledger protects
    # across processes. Same-message updates cannot bypass that ledger.
    key = (user_id, context['thread_id'])
    with _locks_guard:
        lock = _locks.setdefault(key, threading.Lock())
    with lock:
        records = draft_ledger.approvals_in_thread(user_id, context['thread_id'])
        matches = [a for a in records if a['message_id'] == payload.message_id]
        if (len(matches) != 1 or len(records) != 1
                or matches[0]['status'] != 'saved'
                or not matches[0]['draft_id']):
            raise HTTPException(409, "Existing Gmail draft is not eligible for replacement")
        draft_id = matches[0]['draft_id']
        # Verify the exact Gmail draft and prohibit overwriting any unrelated
        # draft in the same thread. Never infer ownership from the thread alone.
        existing = _gmail(service, service.users().drafts().get(userId='me', id=draft_id, format='full'))
        if (existing.get('id') != draft_id
                or (existing.get('message') or {}).get('threadId') != context['thread_id']):
            raise HTTPException(409, "Recorded Gmail draft no longer matches this conversation")
        token = None
        seen_tokens = set()
        found = set()
        for _ in range(100):
            params = {'userId': 'me', 'maxResults': 100}
            if token: params['pageToken'] = token
            page = _gmail(service, service.users().drafts().list(**params))
            for draft in page.get('drafts', []):
                if (draft.get('message') or {}).get('threadId') == context['thread_id']:
                    found.add(draft.get('id'))
            token = page.get('nextPageToken')
            if not token: break
            if token in seen_tokens or not isinstance(token, str):
                raise HTTPException(503, "Unable to verify Gmail draft list")
            seen_tokens.add(token)
        else:
            raise HTTPException(503, "Unable to verify Gmail draft list")
        if found != {draft_id}:
            raise HTTPException(409, "Unexpected Gmail drafts exist in this conversation")

        email = EmailMessage()
        email['From'] = context['account']
        email['To'] = context['to']
        email['Subject'] = _reply_subject(context['subject'])
        email['In-Reply-To'] = context['rfc_id']
        ref = context['references'].strip()
        email['References'] = (
            f"{ref} {context['rfc_id']}".strip()
            if ref and '\r' not in ref and '\n' not in ref else context['rfc_id']
        )
        email.set_content(payload.body.strip())
        raw = base64.urlsafe_b64encode(email.as_bytes()).decode('ascii')

        operation = draft_ledger.reserve_update(
            user_id, context['thread_id'], payload.message_id, draft_id
        )
        if operation is None:
            raise HTTPException(409, "Gmail draft update is already pending or blocked")
        try:
            # Exactly one update attempt. Do not auto-retry unknown writes.
            updated = service.users().drafts().update(
                userId='me', id=draft_id,
                body={'message': {'raw': raw, 'threadId': context['thread_id']}}
            ).execute(num_retries=0)
            if updated.get('id') != draft_id:
                raise RuntimeError('Gmail did not confirm the recorded draft ID')
            draft_ledger.mark_saved(user_id, context['thread_id'], operation, draft_id)
        except HttpError as exc:
            if _definitely_rejected(exc):
                # The existing Gmail draft was not touched: restore its record.
                draft_ledger.mark_saved(user_id, context['thread_id'], operation, draft_id)
                raise HTTPException(
                    502, "Gmail rejected the update; the existing Gmail draft is unchanged."
                ) from exc
            draft_ledger.mark_uncertain(user_id, context['thread_id'], operation)
            raise HTTPException(
                502, "Gmail draft update outcome uncertain; inspect Gmail Drafts"
            ) from exc
        except Exception as exc:
            draft_ledger.mark_uncertain(user_id, context['thread_id'], operation)
            raise HTTPException(
                502, "Gmail draft update outcome uncertain; inspect Gmail Drafts"
            ) from exc

    try:
        local_drafts.mark_synced(user_id, payload.message_id, payload.revision)
    except Exception:
        pass
    return {'saved': True, 'updated': True, 'draft_id': draft_id,
            'thread_id': context['thread_id'], 'sent': False}


@router.get("/drafts")
def list_gmail_drafts(limit: int = 25, user_id: str = Depends(current_user)):
    """Read-only, account-owned Gmail drafts (no message bodies)."""
    if not 1 <= limit <= 50:
        raise HTTPException(422, "Invalid limit")
    service = user_gmail_service(user_id)
    page = _gmail(service, service.users().drafts().list(userId="me", maxResults=limit))
    items = []
    for draft in page.get("drafts", []):
        entry = draft.get("message") or {}
        items.append({"draft_id": draft.get("id"), "thread_id": entry.get("threadId"),
                      "message_id": entry.get("id")})
    return {"drafts": items, "next_page_available": bool(page.get("nextPageToken"))}


@router.get("/drafts/history")
def draft_approval_history(limit: int = 25, user_id: str = Depends(current_user)):
    if not 1 <= limit <= 50:
        raise HTTPException(422, "Invalid limit")
    return {"approvals": draft_ledger.recent(user_id, limit)}


@router.get("/drafts/reconcile")
def reconcile_draft(thread_id: str, user_id: str = Depends(current_user)):
    """Read-only inspection of a previously approved conversation.

    A matching draft is only a *candidate*: Gmail draft metadata alone cannot
    establish that it came from this particular approval operation.
    Never changes ledger status or permits another create request.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", thread_id):
        raise HTTPException(422, "Invalid thread id")
    approval = draft_ledger.get(user_id, thread_id)
    if approval is None:
        raise HTTPException(404, "No approval record for this conversation")

    service = user_gmail_service(user_id)
    # Never claim absence based on an incomplete listing.
    matches = _draft_ids_in_thread(service, thread_id)

    return {
        "thread_id": thread_id,
        "approval_status": approval["status"],
        "approval_message_id": approval["message_id"],
        "recorded_draft_id": approval["draft_id"],
        "matching_draft_ids": matches,
        "classification": "possible_match" if matches else "not_found_in_current_drafts",
        "manual_review_required": True,
        "approval_lock_preserved": True,
    }


def _draft_ids_in_thread(service, thread_id):
    """Complete, bounded scan of Gmail drafts in one conversation."""
    found, seen_tokens, token = [], set(), None
    for _ in range(100):
        params = {"userId": "me", "maxResults": 100}
        if token:
            params["pageToken"] = token
        page = _gmail(service, service.users().drafts().list(**params))
        for item in page.get("drafts", []):
            draft_id = item.get("id")
            if ((item.get("message") or {}).get("threadId") == thread_id
                    and isinstance(draft_id, str) and draft_id not in found):
                found.append(draft_id)
        token = page.get("nextPageToken")
        if not token:
            return found
        if not isinstance(token, str) or token in seen_tokens:
            break
        seen_tokens.add(token)
    # Never act on an incomplete listing.
    raise HTTPException(503, "Unable to complete Gmail draft inspection")


@router.post("/drafts/resolve")
def resolve_blocked_draft(payload: ResolveRequest, request: Request,
                          user_id: str = Depends(current_user)):
    """Unlock a conversation whose last Gmail draft write had an unknown outcome.

    Reads Gmail, never writes to it. With exactly one draft in the
    conversation that draft becomes the recorded one (later saves update it);
    with none the blocked record is removed so a new draft can be saved; with
    several the owner must tidy Gmail first.
    """
    require_csrf(request)
    if payload.checked_gmail is not True:
        raise HTTPException(400, "Confirm that you have checked Gmail Drafts")
    approvals = draft_ledger.approvals_in_thread(user_id, payload.thread_id)
    if not approvals:
        raise HTTPException(404, "No approval record for this conversation")
    if all(entry["status"] == "saved" for entry in approvals):
        raise HTTPException(409, "This conversation is not blocked")
    service = user_gmail_service(user_id)
    key = (user_id, payload.thread_id)
    with _locks_guard:
        lock = _locks.setdefault(key, threading.Lock())
    with lock:
        found = _draft_ids_in_thread(service, payload.thread_id)
        if len(found) > 1:
            raise HTTPException(
                409, "More than one Gmail draft exists in this conversation. "
                     "Delete the extras in Gmail, then check again.")
        outcome = draft_ledger.resolve_blocked(
            user_id, payload.thread_id, found[0] if found else None)
        if outcome is None:
            raise HTTPException(409, "A Gmail draft write is still in progress; try again in a few minutes")
    return {"thread_id": payload.thread_id, "resolution": outcome,
            "draft_id": found[0] if found else None, "sent": False}


def install_draft_review(app):
    app.include_router(router)
