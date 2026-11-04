"""Apply a narrow, fail-closed patch for public OAuth post-login redirect.

Does not overwrite other auth logic. Never reads or prints secrets.
"""
from pathlib import Path
import argparse
import re

HELPER = '''def _frontend_redirect_url():
    """Only allow a server-configured same-origin landing page."""
    from urllib.parse import urlsplit

    destination = os.getenv("YESTERBOX_FRONTEND_URL", "http://127.0.0.1:5173/")
    if os.getenv("YESTERBOX_ENV") == "production":
        callback = urlsplit(os.getenv("YESTERBOX_GOOGLE_REDIRECT_URI", ""))
        target = urlsplit(destination)
        if (callback.scheme != "https" or target.scheme != "https"
                or not callback.hostname or target.netloc != callback.netloc
                or callback.path != "/auth/callback" or target.path != "/"
                or target.query or target.fragment or target.username or target.password):
            raise HTTPException(503, "Production frontend redirect is not configured safely")
    return destination


'''

# Exact current Step 10A/10D callback form; never modify unrelated redirects.
PATTERN = re.compile(
    r'(?P<indent>^[ \t]*)return RedirectResponse\(\s*'
    r'url\s*=\s*[\'\"]http://127\.0\.0\.1:5173/[\'\"]\s*,\s*'
    r'status_code\s*=\s*303\s*,?\s*\)',
    re.MULTILINE,
)


def patch(source: str) -> str:
    if 'def _frontend_redirect_url():' in source:
        if 'url=_frontend_redirect_url()' not in source:
            raise ValueError('Redirect helper exists but callback is not using it; review manually')
        return source
    matches = list(PATTERN.finditer(source))
    if len(matches) != 1:
        raise ValueError('Could not uniquely find the expected localhost OAuth success redirect; review api/web_auth.py manually')
    match = matches[0]
    indent = match.group('indent')
    source = source[:match.start()] + f'{indent}return RedirectResponse(url=_frontend_redirect_url(), status_code=303)' + source[match.end():]
    anchor = 'router = APIRouter(prefix="/auth", tags=["web-auth"])'
    if source.count(anchor) != 1:
        raise ValueError('Expected auth router declaration missing or ambiguous; no changes saved')
    return source.replace(anchor, HELPER + anchor, 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--file', type=Path, default=Path('api/web_auth.py'))
    args = parser.parse_args()
    original = args.file.read_text()
    updated = patch(original)
    if updated == original:
        print('OAuth redirect patch already present; no changes')
    else:
        args.file.write_text(updated)
        print('Patched OAuth post-login redirect; review git diff -- api/web_auth.py')


if __name__ == '__main__':
    main()
