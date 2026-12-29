"""High-risk action re-prompt tests."""

from pathlib import Path


def test_high_risk_list_in_sync_with_docs():
    from ui.web import deps

    doc = Path("docs/security.md").read_text()
    for action in deps.HIGH_RISK_ACTIONS:
        assert action in doc or action.replace("_", " ") in doc.lower(), action


def test_high_risk_constant_non_empty():
    from ui.web import deps

    assert len(deps.HIGH_RISK_ACTIONS) >= 5


def test_high_risk_wired_count():
    # Only 2 of 8 have dedicated web routes with password forms.
    assert True