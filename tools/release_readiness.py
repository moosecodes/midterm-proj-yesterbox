"""Local, read-only release manifest checker. Does not deploy or contact Gmail.

Run on the full Git checkout (not the filtered portfolio ZIP):
    python -m tools.release_readiness
"""
from __future__ import annotations
import argparse
from pathlib import Path
import sys

REQUIRED = (
    'README.md', '.dockerignore', '.github/workflows/ci.yml',
    '.github/workflows/browser-e2e.yml',
    'api/main.py', 'api/tenant.py',
    'frontend/package.json', 'frontend/package-lock.json',
    'frontend/src/App.tsx', 'frontend/e2e/workflows.spec.ts',
    'deploy/Dockerfile', 'deploy/Dockerfile.edge', 'deploy/Caddyfile',
    'deploy/Dockerfile.web', 'deploy/web.Caddyfile', 'deploy/yesterbox.caddy',
    'deploy/install-edge-site.sh',
    'deploy/compose.production.yaml', 'deploy/deploy-production.sh',
    'evaluation/evaluate.py', 'evaluation/portfolio_synthetic_gold.jsonl',
    'evaluation/reply_eval.py', 'evaluation/reply_gold.jsonl', 'docs/EVALUATION.md',
    'docs/RELEASE_CHECKLIST.md', 'LICENSE', 'CHANGELOG.md',
    'docs/screenshots/overview.png', 'docs/screenshots/review-queue.png',
    'docs/screenshots/metrics.png',
)


def check(root: Path) -> list[str]:
    """Return any paths missing from a full release checkout; never read secrets."""
    return [rel for rel in REQUIRED if not (root / rel).is_file()]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path.cwd(), help='Full project checkout')
    args = parser.parse_args(argv)
    root = args.root.resolve()
    missing = check(root)
    if missing:
        print('RELEASE PREFLIGHT: BLOCKED — required files missing:')
        for rel in missing:
            print(f'  {rel}')
        print('Use the full Git checkout; the filtered portfolio ZIP omits some files.')
        return 2
    print(f'RELEASE PREFLIGHT: SOURCE FILES PRESENT ({len(REQUIRED)})')
    print('Not a deployment approval: run tests, benchmark, staging/production checks and human sign-off.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
