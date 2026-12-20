"""P0 security-gate regression tests (unit level).

Covers the fail-open findings from issue #152:
- unlock proofs cannot be satisfied by caller-supplied confirmation or an
  unverified password value,
- policy Deny always wins over Allow regardless of rule order.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from app_core import commands
from app_core.assistant import policy


def _ctx(**kwargs):
    return commands.ActionContext(**kwargs)


def test_unlock_not_satisfied_by_confirmation_alone():
    assert commands._unlock_satisfied(_ctx(confirmed=True, unlocked=False), {}) is False


def test_unlock_not_satisfied_by_unverified_password_value():
    # No service provider verifier => the password value must not count.
    assert commands._unlock_satisfied(_ctx(), {"password": "not-verified"}) is False
    assert commands._unlock_satisfied(_ctx(), {"service_password": "not-verified"}) is False


def test_unlock_satisfied_by_explicit_unlock_proof():
    assert commands._unlock_satisfied(_ctx(), {"unlock_proof": True}) is True


def test_unlock_satisfied_by_verified_password(monkeypatch):
    class Provider:
        @staticmethod
        def verify_password(value):
            return value == "pw"

    token = commands._SERVICE_PROVIDER.set(Provider())
    try:
        assert commands._unlock_satisfied(_ctx(), {"password": "pw"}) is True
        assert commands._unlock_satisfied(_ctx(), {"password": "wrong"}) is False
    finally:
        commands._SERVICE_PROVIDER.reset(token)


def test_policy_deny_wins_regardless_of_rule_order(monkeypatch):
    allow = {"id": "allow-all", "effect": "allow", "intent_patterns": ["*"], "action_types": ["*"]}
    deny = {"id": "deny-all", "effect": "deny", "intent_patterns": ["*"], "action_types": ["*"]}
    for rules in ([allow, deny], [deny, allow]):
        monkeypatch.setattr(policy, "load_policy_rules", lambda rules=rules: list(rules))
        decision = policy.evaluate(message="anything", intent="stats", action_type="read")
        assert decision["effect"] == "deny", (rules, decision)


def test_policy_allow_rule_still_allows(monkeypatch):
    # Regression: an uninitialized deny flag used to turn every Allow into Deny.
    allow = {"id": "allow-all", "effect": "allow", "intent_patterns": ["*"], "action_types": ["*"]}
    monkeypatch.setattr(policy, "load_policy_rules", lambda: [allow])
    decision = policy.evaluate(message="hello", intent="stats", action_type="read")
    assert decision["effect"] == "allow", decision
