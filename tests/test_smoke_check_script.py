"""Cloudflare smoke-check script behaviour (protected vs open diagnostics)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "cloudflare_smoke_check", ROOT / "scripts" / "cloudflare_smoke_check.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _run(module, monkeypatch, responses, argv=None):
    url_iter = iter(responses)

    def fake_fetch(url, timeout=10):
        return next(url_iter)

    # The /public reachability check goes through fetch_status (raw HTTP).
    monkeypatch.setattr(module, "fetch_status", lambda url, timeout=10: (200, ""))
    monkeypatch.setattr(module, "fetch_json", fake_fetch)
    monkeypatch.setattr(
        sys, "argv", ["cloudflare_smoke_check.py", "--base-url", "https://spms.example.com"] + (argv or [])
    )
    return module.main()


def test_smoke_all_ok(monkeypatch, capsys):
    module = _load_module()
    responses = [
        (200, {"ok": True}, ""),
        (200, {"ok": True}, ""),
        (200, {"ok": True}, ""),
        (200, {"cloudflare": {"mode": "x"}}, ""),
    ]
    assert _run(module, monkeypatch, responses, ["--expect-cloudflare"]) == 0
    out = capsys.readouterr().out
    assert "saas_status: status=200 ok=true" in out


def test_smoke_protected_saas_status_is_ok(monkeypatch):
    module = _load_module()
    # 401/403 from Access or app unlock proves reachability + protection.
    for status in (401, 403):
        responses = [
            (200, {"ok": True}, ""),
            (200, {"ok": True}, ""),
            (200, {"ok": True}, ""),
            (status, None, ""),
        ]
        assert _run(module, monkeypatch, responses, ["--expect-cloudflare"]) == 0


def test_smoke_fails_on_unhealthy_or_missing_cloudflare(monkeypatch):
    module = _load_module()
    responses = [
        (200, {"ok": True}, ""),
        (500, None, "boom"),
        (200, {"ok": True}, ""),
        (200, {}, ""),
    ]
    assert _run(module, monkeypatch, responses, ["--expect-cloudflare"]) == 1

    responses = [
        (200, {"ok": True}, ""),
        (200, {"ok": True}, ""),
        (200, {"ok": True}, ""),
        (200, {"not_cloudflare": True}, ""),
    ]
    assert _run(module, monkeypatch, responses, ["--expect-cloudflare"]) == 1


def test_smoke_rejects_bad_url(monkeypatch):
    module = _load_module()
    monkeypatch.setattr(sys, "argv", ["cloudflare_smoke_check.py", "--base-url", "ftp://example.com"])
    assert module.main() == 1  # URL validation failure is reported, not raised
