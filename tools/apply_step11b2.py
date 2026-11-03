"""Safely insert Step 11B.2 instrumentation into existing project modules.

Run from repo root. Does not overwrite existing source files with old snapshots.
Re-running is idempotent. Raises if a source anchor changed.
"""
from pathlib import Path

CHANGES = {
    'email_assessment.py': (
        ('    raw = response.choices[0].message.content',
         '    from api.usage import record_response\n    record_response(response)\n\n    raw = response.choices[0].message.content'),
    ),
    'yesterbox_ai.py': (
        ('    if not response.choices or not response.choices[0].message.content:',
         '    from api.usage import record_response\n    record_response(response)\n\n    if not response.choices or not response.choices[0].message.content:'),
    ),
    'api/worker.py': (
        ('            result = processor() if processor else execute_assessment_job(user_id)',
         '            from api.usage import usage_scope\n            with usage_scope(user_id, operation="assessment", job_id=ident):\n                result = processor() if processor else execute_assessment_job(user_id)'),
    ),
    'api/draft_review.py': (
        ('        text = ask_ai(prompt, f"Subject: {context[\'subject\'][:300]}\\nFrom: {context[\'to\']}\\nOriginal email:\\n{context[\'body\']}")',
         '        from api.usage import usage_scope\n        with usage_scope(user_id, operation="draft_preview"):\n            text = ask_ai(prompt, f"Subject: {context[\'subject\'][:300]}\\nFrom: {context[\'to\']}\\nOriginal email:\\n{context[\'body\']}")'),
    ),
}


def main():
    root = Path.cwd()
    planned = {}
    for relative, changes in CHANGES.items():
        path = root / relative
        if not path.exists():
            raise SystemExit(f'Missing {relative}; no files changed')
        content = path.read_text()
        for before, after in changes:
            if after in content:
                continue
            if content.count(before) != 1:
                raise SystemExit(f'Could not uniquely find insertion point in {relative}; no files changed')
            content = content.replace(before, after, 1)
        planned[path] = content
    for path, content in planned.items():
        if path.read_text() != content:
            path.write_text(content)
            print('Instrumented', path.relative_to(root))
        else:
            print('Already instrumented', path.relative_to(root))
    print('Done. Review git diff before running tests.')


if __name__ == '__main__':
    main()
