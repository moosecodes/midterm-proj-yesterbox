"""Local assessment worker. No sending or automatic draft creation.

Run once: python -m api.worker --once
Poll:     python -m api.worker --poll --interval 5
"""
import argparse
import json
import threading
from api.jobs import claim_next, finish_job, renew_lease, retry_job, LEASE_SECONDS
import logging

logger = logging.getLogger(__name__)

# Must remain comfortably shorter than the lease duration.
HEARTBEAT_SECONDS = 60


def execute_assessment_job(user_id=None):
    from api.main import gmail_client, inbox_assessments
    if user_id is None:
        service = gmail_client()
    else:
        from api.tenant import user_gmail_service
        service = user_gmail_service(user_id)
    if user_id is None:
        return inbox_assessments(service=service).model_dump(mode='json')
    # Existing validation path, but with credentials owned by the queued user.
    from api.main import assessment_reader, build_assessment_item, AssessmentError
    account, frame, raw_results = assessment_reader(service, owner_id=user_id)
    success, failures = [], []
    for message_id in frame.index:
        value = raw_results.get(message_id)
        try:
            if value is None:
                raise ValueError('No assessment')
            success.append(build_assessment_item(frame, message_id, value).model_dump(mode='json'))
        except (ValueError, TypeError):
            failures.append(AssessmentError(message_id=str(message_id)).model_dump(mode='json'))
    return {'account': account, 'count': len(frame), 'assessed': len(success), 'failed': len(failures), 'assessments': success, 'errors': failures}


def _transient(exc):
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    status = getattr(getattr(exc, 'resp', None), 'status', None)
    try:
        return int(status) in (408, 429, 500, 502, 503, 504)
    except (ValueError, TypeError):
        return False


# Google's documented and commonly returned reasons for a 403. Only these
# fixed words are ever logged; anything else is reported as "other".
_RATE_LIMITED = frozenset({'rateLimitExceeded', 'userRateLimitExceeded', 'RATE_LIMIT_EXCEEDED'})
_SCOPE_MISSING = frozenset({'insufficientPermissions', 'ACCESS_TOKEN_SCOPE_INSUFFICIENT'})
_OTHER_REASONS = ('dailyLimitExceeded', 'domainPolicy', 'accessNotConfigured', 'SERVICE_DISABLED', 'forbidden')


def _forbidden_reason(exc):
    """Why Google returned 403, from a fixed vocabulary."""
    try:
        error = json.loads(exc.content)['error']
        found = {item.get('reason') for key in ('details', 'errors') for item in error.get(key) or []}
    except (AttributeError, KeyError, TypeError, ValueError):
        return 'other'
    return next((reason for reason in (*sorted(_RATE_LIMITED), *sorted(_SCOPE_MISSING), *_OTHER_REASONS)
                 if reason in found), 'other')


def _failure_policy(exc):
    """Return a fixed, privacy-safe failure code and whether retry is appropriate."""
    from fastapi import HTTPException
    from api.quota import BudgetConfigurationError, BudgetExceeded

    # Not retryable: the limit will not have moved by the next attempt, and
    # retrying would only spend more of it.
    if isinstance(exc, (BudgetExceeded, BudgetConfigurationError)):
        return exc.code, False

    if isinstance(exc, HTTPException):
        if exc.status_code == 403:
            return 'google_not_connected', False
        if exc.status_code == 409:
            return 'google_connection_invalid', False
        if exc.status_code == 503:
            return 'google_credentials_unavailable', False
        if exc.status_code in (408, 429, 500, 502, 504):
            return 'temporary_failure', True
        return 'assessment_failed', False

    status = getattr(getattr(exc, 'resp', None), 'status', None)
    try:
        status = int(status)
    except (TypeError, ValueError):
        status = None
    if status == 401:
        return 'google_authorization_expired', False
    if status == 403:
        # Google also uses 403 for rate limits, which pass within a minute.
        reason = _forbidden_reason(exc)
        logger.warning("Google returned 403 (reason=%s)", reason)
        if reason in _RATE_LIMITED:
            return 'temporary_failure', True
        if reason in _SCOPE_MISSING:
            return 'google_permissions_missing', False
        return 'google_access_denied', False
    if _transient(exc):
        return 'temporary_failure', True
    return 'assessment_failed', False


def _heartbeat(ident, token, stop, lease_lost, *, interval):
    """Renew while processing; never print credential or exception details."""
    while not stop.wait(interval):
        try:
            if not renew_lease(ident, claim_token=token):
                lease_lost.set()
                return
        except Exception:
            # Database hiccups are not an excuse to assume the claim is ours.
            # Allow the next heartbeat to retry; fencing still protects writes.
            pass


def run_once(processor=None, *, heartbeat_interval=HEARTBEAT_SECONDS, owner_mode="legacy"):
    if not (0 < heartbeat_interval < LEASE_SECONDS):
        raise ValueError('Heartbeat interval must be shorter than the lease')
    claimed = claim_next(with_token=True, owner_mode=owner_mode)
    if claimed is None:
        return None
    if owner_mode == "tenant":
        ident, token, user_id = claimed
    else:
        ident, token = claimed
        user_id = None
    stop = threading.Event()
    lost = threading.Event()
    thread = threading.Thread(
        target=_heartbeat, args=(ident, token, stop, lost),
        kwargs={'interval': heartbeat_interval}, daemon=True,
        name='yesterbox-lease-heartbeat',
    )
    thread.start()
    try:
        try:
            from api.usage import usage_scope
            with usage_scope(user_id, operation="assessment", job_id=ident):
                result = processor() if processor else execute_assessment_job(user_id)
        except Exception as exc:
            error_code, retryable = _failure_policy(exc)
            # Do not log raw exception text: it can contain email or token data.
            logger.error("Assessment job %s failed (code=%s)", ident, error_code)
            if not lost.is_set():
                try:
                    if retryable:
                        retry_job(ident, claim_token=token)
                    else:
                        finish_job(ident, error_code=error_code, claim_token=token)
                except ValueError:
                    pass  # Worker was superseded; do not overwrite its result.
        else:
            if not lost.is_set():
                try:
                    finish_job(ident, result=result, claim_token=token)
                except ValueError:
                    pass  # Lease was lost/reclaimed.
    finally:
        stop.set()
        thread.join(timeout=min(heartbeat_interval, 2))
    return ident


def run_forever(*, processor=None, interval=5, stop_event=None, owner_mode="legacy"):
    """Poll until interrupted; each job is isolated from the next."""
    if interval <= 0:
        raise ValueError('Polling interval must be positive')
    stop = stop_event or threading.Event()
    while not stop.is_set():
        ident = run_once(processor, owner_mode=owner_mode)
        if ident is None:
            stop.wait(interval)


def main(argv=None):
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--once', action='store_true')
    mode.add_argument('--poll', action='store_true')
    parser.add_argument('--interval', type=float, default=5)
    parser.add_argument('--tenant', action='store_true', help='Process account-owned jobs only')
    args = parser.parse_args(argv)
    if args.once:
        ident = run_once(owner_mode='tenant' if args.tenant else 'legacy')
        print('No runnable jobs' if ident is None else f'Processed job {ident}')
    else:
        print('Worker polling; press Ctrl+C to stop', flush=True)
        try:
            run_forever(interval=args.interval, owner_mode='tenant' if args.tenant else 'legacy')
        except KeyboardInterrupt:
            print('Worker stopped', flush=True)


if __name__ == '__main__':
    main()
