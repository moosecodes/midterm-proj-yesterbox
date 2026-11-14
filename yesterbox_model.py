"""The one place that decides which OpenAI model Yesterbox uses and how to call it.

Set YESTERBOX_MODEL to change the model. Nothing else in the codebase names a
model, so a migration is a configuration change plus an evaluation run.

This module has no third-party imports and makes no network calls.
"""
import os
import re

DEFAULT_MODEL = "gpt-6-luna"

# Chat Completions models that still take `max_tokens` and always accept
# `temperature`. Everything newer is treated as a reasoning-capable model.
_LEGACY_CHAT = re.compile(r"(gpt-3\.5|gpt-4)(?!\d)")
_EFFORT = re.compile(r"[a-z]{1,16}")


def configured_model(env=None) -> str:
    """Model name from YESTERBOX_MODEL, or the project default."""
    source = os.environ if env is None else env
    return (source.get("YESTERBOX_MODEL") or "").strip() or DEFAULT_MODEL


def reasoning_effort(env=None) -> str:
    """Reasoning effort for models that support it. 'none' keeps output deterministic."""
    source = os.environ if env is None else env
    value = (source.get("YESTERBOX_REASONING_EFFORT") or "").strip().lower() or "none"
    if not _EFFORT.fullmatch(value):
        raise ValueError("YESTERBOX_REASONING_EFFORT must be a single lowercase word")
    return value


def is_legacy_chat_model(model: str) -> bool:
    return _LEGACY_CHAT.match(str(model)) is not None


def request_options(model: str, *, max_output_tokens=None, temperature=0) -> dict:
    """Model-specific keyword arguments for chat.completions.create().

    Legacy models:  max_tokens + temperature.
    Newer models:   max_completion_tokens + reasoning_effort. They reject
                    `max_tokens`, and accept `temperature` only when reasoning
                    is switched off, so temperature is sent only in that case.
    """
    options = {}
    if is_legacy_chat_model(model):
        if max_output_tokens is not None:
            options["max_tokens"] = max_output_tokens
        if temperature is not None:
            options["temperature"] = temperature
        return options
    effort = reasoning_effort()
    if max_output_tokens is not None:
        options["max_completion_tokens"] = max_output_tokens
    options["reasoning_effort"] = effort
    if effort == "none" and temperature is not None:
        options["temperature"] = temperature
    return options


def matches_model(configured: str, reported: str) -> bool:
    """True when `reported` is `configured` or one of its dated snapshots.

    Deliberately strict: a different model family may be priced differently
    even when its name starts with the same text.
    """
    if not configured or not reported:
        return False
    if configured == reported:
        return True
    return re.fullmatch(re.escape(configured) + r"-\d{4}-\d{2}-\d{2}", reported) is not None
