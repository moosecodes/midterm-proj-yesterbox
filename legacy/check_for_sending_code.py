"""Fail if any application module calls an email-sending function.

Yesterbox only ever creates or updates Gmail drafts. Every Python file in the
repository root and in api/ is scanned, so a new module is covered without
having to be added to a list.
"""
import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROHIBITED = {"send", "sendmail", "send_message"}


def find_violations(root=ROOT):
    violations = []
    files = [
        path
        for folder in (root, root / "api", root / "legacy")
        for path in sorted(folder.glob("*.py"))
    ]
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in PROHIBITED):
                violations.append(f"{path.relative_to(root)}:{node.lineno} - {node.func.attr}()")
    return violations, len(files)


def main():
    violations, scanned = find_violations()
    if violations:
        print("FAIL: Potential sending operations found:")
        print("\n".join(violations))
        return 1
    print(f"PASS: No direct email-sending calls detected ({scanned} files scanned).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
