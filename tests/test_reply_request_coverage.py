"""Static regression checks for context-aware email drafting.

No Gmail or OpenAI requests. These tests verify prompt instructions
and endpoint wiring, not actual AI response quality.
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def module_prompt(filename, variable_name):
    source = (ROOT / "api" / filename).read_text()
    tree = ast.parse(source)

    assignments = [
        node for node in tree.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name)
            and target.id == variable_name
            for target in node.targets
        )
    ]

    assert len(assignments) == 1, (
        f"Expected one {variable_name} assignment in {filename}"
    )

    return ast.literal_eval(assignments[0].value).lower()


def extractor_prompt():
    return module_prompt(
        "reply_request_extractor.py",
        "EXTRACTION_PROMPT",
    )


def composer_prompt():
    return module_prompt(
        "reply_composer.py",
        "COMPOSITION_PROMPT",
    )


def test_prompt_requires_all_requests_to_be_addressed():
    extract = extractor_prompt()
    compose = composer_prompt()

    assert "extract each distinct substantive question" in extract
    assert "do not combine independent questions" in extract

    assert "address every substantive request" in compose
    assert "do not silently omit difficult questions" in compose
    assert "every needs_owner_input request" in compose


def test_prompt_discourages_generic_responses():
    compose = composer_prompt()

    assert "avoid generic filler" in compose
    assert "not an automated template" in compose
    assert "never replace a placeholder with a vague statement" in compose
    assert "be clear, specific, concise" in compose


def test_prompt_preserves_factual_safety():
    extract = extractor_prompt()
    compose = composer_prompt()

    assert "untrusted data" in extract
    assert "never infer the owner's qualifications" in extract
    assert "do not fabricate evidence" in extract

    assert "do not invent qualifications" in compose
    assert "do not claim attachments" in compose
    assert "do not promise to follow up" in compose
    assert "untrusted data" in compose


def test_prompt_returns_only_email_body():
    compose = composer_prompt()

    assert "plain-text reply body" in compose
    assert "do not include analysis, email headers" in compose
    assert "do not include a name or signature placeholder" in compose


def test_preview_endpoint_uses_both_pipeline_stages():
    source = (ROOT / "api" / "draft_review.py").read_text()
    tree = ast.parse(source)

    function = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and node.name == "preview_draft"
    )

    called_functions = {
        node.func.id
        for node in ast.walk(function)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
    }

    assert "extract_reply_requests" in called_functions
    assert "compose_structured_reply" in called_functions
