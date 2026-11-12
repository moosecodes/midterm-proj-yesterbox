#!/usr/bin/env python3
"""Make ONE real, tiny OpenAI call with the configured model and print what happened.

Run this after changing YESTERBOX_MODEL, before deploying:

    python -m tools.model_smoke_test

It uses the same request parameters as the application, sends no email content,
and costs a fraction of a cent. Exit status is non-zero if the call fails or
the answer is not the expected JSON.
"""
import json
import sys


def main() -> int:
    from yesterbox_ai import MODEL, client
    from yesterbox_model import request_options

    options = request_options(MODEL, max_output_tokens=50)
    print(f"Model setting: {MODEL}")
    print(f"Request options: {options}")
    try:
        response = client.chat.completions.create(
            model=MODEL,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": "Reply with JSON only."},
                {"role": "user", "content": 'Return exactly {"ok": true}.'},
            ],
            **options,
        )
    except Exception as exc:  # Show the provider's reason: this is a diagnostic tool.
        print(f"FAILED: {type(exc).__name__}: {exc}")
        return 1
    content = response.choices[0].message.content
    print(f"Model reported by OpenAI: {response.model}")
    print(f"Tokens: {response.usage.prompt_tokens} in, {response.usage.completion_tokens} out")
    print(f"Content: {content}")
    try:
        ok = json.loads(content).get("ok") is True
    except (TypeError, ValueError, AttributeError):
        ok = False
    print("PASS" if ok else "FAILED: unexpected content")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
