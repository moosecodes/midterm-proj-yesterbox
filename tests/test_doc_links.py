"""Every relative link and image in the README and docs must point at a file."""

import re
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
DOCS = [ROOT / "README.md", ROOT / "CHANGELOG.md", ROOT / "Yesterbox_2.0_Release_Notes.md"]
DOCS += sorted((ROOT / "docs").glob("*.md"))
LINK = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)\)")


def _relative_targets(doc: Path):
    text = re.sub(r"```.*?```", "", doc.read_text(encoding="utf-8"), flags=re.S)
    for target in LINK.findall(text):
        if re.match(r"^([a-z][a-z0-9+.-]*:|#|//)", target):
            continue
        yield target


def test_relative_links_resolve():
    broken = []
    for doc in DOCS:
        for target in _relative_targets(doc):
            path = unquote(target.split("#", 1)[0])
            if path and not (doc.parent / path).exists():
                broken.append(f"{doc.relative_to(ROOT)} -> {target}")
    assert not broken, "broken links:\n" + "\n".join(broken)


def test_licence_is_present():
    assert "MIT License" in (ROOT / "LICENSE").read_text(encoding="utf-8")
