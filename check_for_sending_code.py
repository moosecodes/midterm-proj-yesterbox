import ast
from pathlib import Path

files = [
    "gmail_auth.py",
    "gmail_fetch.py",
    "email_assessment.py",
    "yesterbox_ai.py",
    "gmail_drafts.py",
    "draft_grounding.py",
    "yesterbox_batch_review.py",
    "yesterbox_batch_preview.py",
    "yesterbox.py",
]

prohibited = {"send", "sendmail", "send_message"}
violations = []

for filename in files:
    tree = ast.parse(Path(filename).read_text())

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute):
                if func.attr in prohibited:
                    violations.append(
                        f"{filename}:{node.lineno} - {func.attr}()"
                    )

if violations:
    print("FAIL: Potential sending operations found:")
    print("\n".join(violations))
else:
    print("PASS: No direct email-sending calls detected.")
