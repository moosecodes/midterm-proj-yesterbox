"""Session-authenticated, read-only tenant API. Never accepts identity from headers."""
import json
import os
from typing import Literal
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from api.account_store import load_credentials, CredentialStoreError, CredentialDecryptionError
from api import session_store
from api.web_auth import require_csrf
from api.jobs import create_job, get_owned_job, list_owned_jobs

router = APIRouter(prefix="/api/v2", tags=["account-api"])


class DisconnectGoogleRequest(BaseModel):
    confirm: Literal['DISCONNECT']


class DeleteAccountRequest(BaseModel):
    confirm: Literal['DELETE MY ACCOUNT']


def current_user(request: Request):
    try:
        record = session_store.resolve(request.session.get("sid"))
        user_id = record["user_id"] if record else None
    except AssertionError:
        user_id = None
    if not user_id:
        raise HTTPException(401, "Not authenticated")
    return user_id

def user_gmail_service(user_id: str):
    try:
        payload = load_credentials(user_id)
        if not payload:
            raise HTTPException(403, "Google account not connected")
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build
        info = json.loads(payload)
        credentials = Credentials.from_authorized_user_info(info)
        # Google client will use only this user's credentials. No desktop fallback.
        return build("gmail", "v1", credentials=credentials, cache_discovery=False)
    except HTTPException:
        raise
    except CredentialDecryptionError as exc:
        raise HTTPException(503, "Stored Google credentials cannot be decrypted; restore the encryption key or reconnect Google") from exc
    except CredentialStoreError as exc:
        raise HTTPException(503, "Google credential storage unavailable") from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(409, "Stored Google connection is invalid; reconnect Google") from exc

@router.post("/account/disconnect-google")
def disconnect_google_connection(
    payload: DisconnectGoogleRequest,
    request: Request,
    user_id: str = Depends(current_user),
):
    """Explicit disconnect, preserving existing Gmail content and local drafts."""
    require_csrf(request)
    from api.google_disconnect import disconnect_account
    from api.account_store import CredentialStoreError
    try:
        result = disconnect_account(user_id)
    except CredentialStoreError as exc:
        raise HTTPException(503, "Google credential storage unavailable") from exc
    session_store.revoke_user(user_id)
    request.session.clear()
    return result


@router.post('/account/delete')
def delete_my_account(
    payload: DeleteAccountRequest,
    request: Request,
    user_id: str = Depends(current_user),
):
    """Destructive deletion remains feature-flagged until backup policy is ready."""
    require_csrf(request)
    if os.getenv('YESTERBOX_ENABLE_ACCOUNT_DELETION') != '1':
        raise HTTPException(503, 'Account deletion is not yet enabled')
    from api.account_delete import delete_account, AccountCleanupFailed
    try:
        result = delete_account(user_id)
    except AccountCleanupFailed as exc:
        # An account in deleting state stays inaccessible until repaired.
        raise HTTPException(503, 'Deletion could not be completed; contact support') from exc
    request.session.clear()
    return JSONResponse(result, status_code=202, headers={"Cache-Control": "no-store"})


@router.post("/account/export")
def export_account_data(request: Request, user_id: str = Depends(current_user)):
    """Download only this account's stored data, never OAuth secrets."""
    require_csrf(request)
    from api.data_export import build_account_export, ExportTooLarge, ExportUnavailable
    try:
        data = build_account_export(user_id)
    except ExportTooLarge as exc:
        raise HTTPException(413, "Account export is too large; contact support") from exc
    except ExportUnavailable as exc:
        raise HTTPException(503, "Account export is temporarily unavailable") from exc
    filename = datetime.now(timezone.utc).strftime("yesterbox-data-%Y%m%dT%H%M%SZ.json")
    return Response(
        content=data,
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store, private",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/inbox")
def inbox(user_id: str = Depends(current_user)):
    from gmail_fetch import fetch_emails
    try:
        service = user_gmail_service(user_id)
        account = service.users().getProfile(userId="me").execute()["emailAddress"]
        frame = fetch_emails(gmail_service=service)
        return {"account": account, "count": len(frame), "messages": [
            {"message_id": str(i), "date_received": str(r["date_received"]),
             "sender": str(r["sender"]), "subject": str(r["subject"])}
            for i, r in frame.iterrows()]}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, "Unable to retrieve inbox") from exc

@router.post("/jobs/assessments", status_code=202)
def queue_assessment(request: Request, user_id: str = Depends(current_user)):
    require_csrf(request)
    # Fail before queueing if account connection has been removed.
    user_gmail_service(user_id)
    return create_job(owner_id=user_id)

@router.get("/jobs/{job_id}")
def job_status(job_id: str, user_id: str = Depends(current_user)):
    job = get_owned_job(job_id, user_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    return job

@router.get("/jobs")
def history(limit: int = 25, offset: int = 0, user_id: str = Depends(current_user)):
    if not 1 <= limit <= 100 or not 0 <= offset <= 10000:
        raise HTTPException(422, "Invalid pagination")
    return {"jobs": list_owned_jobs(user_id, limit=limit, offset=offset)}

def install_tenant_api(app):
    app.include_router(router)
