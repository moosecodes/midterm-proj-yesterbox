"""Explicit worker: python -m api.worker --once

Processes queued jobs only when invoked; no in-process HTTP background tasks.
"""
import argparse
from api.jobs import claim_next, finish_job


def execute_assessment_job():
    # Uses the *same* validated read-only pipeline as the synchronous endpoint.
    # Import lazily so queue-only commands do not access Google at import time.
    from api.main import gmail_client, inbox_assessments
    from fastapi import HTTPException

    service = gmail_client()  # interactive=False in the existing implementation
    try:
        response = inbox_assessments(service=service)
    except HTTPException:
        raise
    return response.model_dump(mode='json')


def run_once(processor=None):
    ident = claim_next()
    if ident is None:
        return None
    try:
        # Supplied processor supports isolated tests without Google/OpenAI.
        result = (processor or execute_assessment_job)()
        finish_job(ident, result=result)
    except Exception:
        # Never store exception text: it could contain private message data.
        finish_job(ident, error_code='assessment_failed')
    return ident


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--once', action='store_true', required=True,
                        help='Process one queued assessment job, then exit')
    parser.parse_args()
    ident = run_once()
    print('No queued jobs' if ident is None else f'Processed job {ident}')
