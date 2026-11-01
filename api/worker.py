"""Local assessment worker. No sending or automatic draft creation.

Run once: python -m api.worker --once
Poll:     python -m api.worker --poll --interval 5
"""
import argparse
import threading
from api.jobs import claim_next, finish_job, renew_lease, retry_job, LEASE_SECONDS


# Must remain comfortably shorter than the lease duration.
HEARTBEAT_SECONDS = 60


def execute_assessment_job():
    from api.main import gmail_client, inbox_assessments
    service = gmail_client()
    return inbox_assessments(service=service).model_dump(mode='json')


def _transient(exc):
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    status = getattr(getattr(exc, 'resp', None), 'status', None)
    try:
        return int(status) in (408, 429, 500, 502, 503, 504)
    except (ValueError, TypeError):
        return False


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


def run_once(processor=None, *, heartbeat_interval=HEARTBEAT_SECONDS):
    if not (0 < heartbeat_interval < LEASE_SECONDS):
        raise ValueError('Heartbeat interval must be shorter than the lease')
    claimed = claim_next(with_token=True)
    if claimed is None:
        return None
    ident, token = claimed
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
            result = (processor or execute_assessment_job)()
        except Exception as exc:
            if not lost.is_set():
                try:
                    if _transient(exc):
                        retry_job(ident, claim_token=token)
                    else:
                        finish_job(ident, error_code='assessment_failed', claim_token=token)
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


def run_forever(*, processor=None, interval=5, stop_event=None):
    """Poll until interrupted; each job is isolated from the next."""
    if interval <= 0:
        raise ValueError('Polling interval must be positive')
    stop = stop_event or threading.Event()
    while not stop.is_set():
        ident = run_once(processor)
        if ident is None:
            stop.wait(interval)


def main(argv=None):
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--once', action='store_true')
    mode.add_argument('--poll', action='store_true')
    parser.add_argument('--interval', type=float, default=5)
    args = parser.parse_args(argv)
    if args.once:
        ident = run_once()
        print('No runnable jobs' if ident is None else f'Processed job {ident}')
    else:
        print('Worker polling; press Ctrl+C to stop', flush=True)
        try:
            run_forever(interval=args.interval)
        except KeyboardInterrupt:
            print('Worker stopped', flush=True)


if __name__ == '__main__':
    main()
