"""Grounding-context contract tests for the assistant runtime.

``_assistant_grounding_context`` is the model-facing context builder: it must
always carry the assistant identity + current business profile, must never leak
settings secrets, must honor its truncation budget, and must degrade to an empty
string when the brain cannot be loaded.
"""

from __future__ import annotations

import re

from app_core import services
from app_core.assistant import runtime

# Settings that look like credentials by name; seeded with a unique sentinel so
# a leak is unambiguous. Derived from the real catalog, not a hand-picked list.
_SECRET_KEY_RE = re.compile(r"(api[_-]?key|secret|token|password|credential)", re.I)
_SECRET_SETTING_KEYS = sorted(k for k in services.SETTINGS_CATALOG if _SECRET_KEY_RE.search(k))
_TRIMMED_SUFFIX = "\n...[context trimmed]"


def test_grounding_contains_identity_and_business_profile(clean_db):
    services.set_setting("property_name", "Grounding Test Property")
    ctx = runtime._assistant_grounding_context("what can you do?")
    assert ctx
    assert re.search(r"^Assistant: \S", ctx, re.M), ctx[:200]
    assert "Business profile:" in ctx
    # The profile is live app data, not a static blob.
    assert "Grounding Test Property" in ctx
    assert "business_type" in ctx
    assert "currency" in ctx


def test_grounding_never_contains_settings_secrets(clean_db):
    assert _SECRET_SETTING_KEYS, "expected at least one secret-ish setting in SETTINGS_CATALOG"
    sentinels = {}
    for i, key in enumerate(_SECRET_SETTING_KEYS):
        sentinel = f"SENTINEL-SECRET-{i}-9f3a"
        sentinels[key] = sentinel
        services.set_setting(key, sentinel)
    ctx = runtime._assistant_grounding_context("business profile")
    for key, sentinel in sentinels.items():
        assert sentinel not in ctx, f"grounding context leaked secret setting {key}"
    # sanity: the setting really holds the sentinel (we are not asserting on a no-op)
    assert services.get_setting(_SECRET_SETTING_KEYS[0]) == sentinels[_SECRET_SETTING_KEYS[0]]


def test_grounding_truncates_to_max_chars(clean_db):
    ctx = runtime._assistant_grounding_context("expiring batches", max_chars=100)
    assert ctx.endswith(_TRIMMED_SUFFIX)
    assert len(ctx) <= 100 + len(_TRIMMED_SUFFIX)
    # content before the marker is the prefix of the untrimmed context
    full = runtime._assistant_grounding_context("expiring batches")
    assert full.startswith(ctx[: -len(_TRIMMED_SUFFIX)])


def test_grounding_returns_empty_when_brain_load_fails(clean_db, monkeypatch):
    def _boom():
        raise RuntimeError("brain unavailable")

    monkeypatch.setattr(runtime, "load_brain", _boom)
    assert runtime._assistant_grounding_context("anything") == ""


def test_grounding_is_deterministic(clean_db, monkeypatch):
    # knowledge search must not depend on optional semantic state for this check
    monkeypatch.setattr(runtime, "search_knowledge", lambda *a, **k: {"results": []})
    first = runtime._assistant_grounding_context("who owes money?")
    second = runtime._assistant_grounding_context("who owes money?")
    assert first == second


def test_grounding_tolerates_failing_enrichment(clean_db, monkeypatch):
    """Identity/profile survive when optional knowledge search blows up."""

    def _boom(*a, **k):
        raise RuntimeError("knowledge backend down")

    monkeypatch.setattr(runtime, "search_knowledge", _boom)
    ctx = runtime._assistant_grounding_context("guest profile", intent="guest_profile")
    assert "Assistant: " in ctx
    assert "Business profile:" in ctx
