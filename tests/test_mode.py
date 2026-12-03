"""Coverage for runtime mode normalization, diagnostics, and feature flags."""
from __future__ import annotations

from app_core import mode


def test_mode_normalization_and_diagnostics(monkeypatch):
    monkeypatch.delenv(mode.SPMS_MODE_ENV, raising=False)
    assert mode.get_mode() == "local"
    assert mode.is_local() is True
    assert mode.is_demo() is False
    assert mode.is_cloud() is False
    d = mode.mode_diagnostics()
    assert d["mode"] == "local" and d["source"] == "default"

    monkeypatch.setenv(mode.SPMS_MODE_ENV, " DEMO ")
    assert mode.get_mode() == "demo"
    assert mode.is_demo() is True
    assert mode.mode_diagnostics()["source"] == "env"

    monkeypatch.setenv(mode.SPMS_MODE_ENV, "bogus")
    assert mode.get_mode() == "local"
    assert mode.mode_diagnostics()["source"] == "invalid_env"

    monkeypatch.setenv(mode.SPMS_MODE_ENV, "cloud")
    assert mode.is_cloud() is True


def test_feature_flags_parse_bool_env(monkeypatch):
    monkeypatch.delenv(mode.FEATURE_ENV_PREFIX + "MY_FEATURE", raising=False)
    assert mode.feature_enabled("my.feature", default=False) is False
    assert mode.feature_enabled("my.feature", default=True) is True
    assert mode.feature_enabled("", default=True) is True

    for raw in ["1", "true", "yes", "on", "TRUE", " On "]:
        monkeypatch.setenv(mode.FEATURE_ENV_PREFIX + "MY_FEATURE", raw)
        assert mode.feature_enabled("my.feature") is True
    for raw in ["0", "false", "no", "off", "FALSE", " Off "]:
        monkeypatch.setenv(mode.FEATURE_ENV_PREFIX + "MY_FEATURE", raw)
        assert mode.feature_enabled("my.feature", default=True) is False
    monkeypatch.setenv(mode.FEATURE_ENV_PREFIX + "MY_FEATURE", "bogus")
    assert mode.feature_enabled("my.feature", default=True) is True
