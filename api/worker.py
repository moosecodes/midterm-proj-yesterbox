"""Explicit worker: python -m api.worker --once. Never sends email."""
import argparse
from api.jobs import claim_next, finish_job, retry_job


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


def run_once(processor=None):
    claimed = claim_next(with_token=True)
    if claimed is None:
        return None
    ident, token = claimed
    try:
        result = (processor or execute_assessment_job)()
        finish_job(ident, result=result, claim_token=token)
    except Exception as exc:
        # No exception messages or email contents are logged or persisted.
        if _transient(exc):
            retry_job(ident, claim_token=token)
        else:
            finish_job(ident, error_code='assessment_failed', claim_token=token)
    return ident


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--once', action='store_true', required=True)
    parser.parse_args()
    ident = run_once()
    print('No runnable jobs' if ident is None else f'Processed job {ident}')
