"""Regression tests for security hardening: ReDoS bounds, safe identifiers, URL scheme guards."""
from __future__ import annotations

import sqlite3
import time

import pytest

from app_core import cloudflare
from app_core.assistant.engine import _extract_write_args
from app_core.db import _quote_sqlite_ident
from scripts.migrate_sqlite_to_postgres import _quote_ident, _row_count


def test_assistant_write_arg_regexes_still_extract_expected_values():
    args = _extract_write_args(
        "add item SKU-ABC to reservation #12 qty 2 amount 19.99 room 7 activity 9 batch LOT-X cash",
        {},
    )
    assert args["qty"] == 2
    assert args["amount"] == pytest.approx(19.99)
    assert args["sku"] == "SKU-ABC"
    assert args["barcode"] == "SKU-ABC"
    assert args["room_id"] == 7
    assert args["activity_id"] == 9
    assert args["lot_code"] == "LOT-X"
    assert args["method"] == "Cash"


def test_assistant_write_arg_regexes_bounded_on_repetition_attack():
    # Long runs of tabs must not trigger polynomial backtracking on bounded whitespace.
    attack = ("\t" * 1900) + "room 12" + ("\t" * 1900) + "qty" + ("\t" * 1900) + "3"
    start = time.perf_counter()
    args = _extract_write_args(attack, {})
    elapsed = time.perf_counter() - start
    assert args["room_id"] == 12
    assert elapsed < 1.0, f"regex extraction too slow: {elapsed:.3f}s"


def test_sqlite_identifier_quoting():
    assert _quote_sqlite_ident("rooms") == '"rooms"'
    assert _quote_sqlite_ident('a"b') == '"a""b"'
    with pytest.raises(ValueError):
        _quote_sqlite_ident("")
    with pytest.raises(ValueError):
        _quote_sqlite_ident("a\x00b")


def test_migration_identifier_quoting_and_parameterized_counts(tmp_path):
    assert _quote_ident("rooms") == '"rooms"'
    assert _quote_ident('a"b') == '"a""b"'
    db = tmp_path / "t.db"
    conn = sqlite3.connect(db)
    conn.execute('CREATE TABLE "odd""name" (id INTEGER)')
    conn.execute('INSERT INTO "odd""name" (id) VALUES (1)')
    conn.commit()
    assert _row_count(conn, 'odd"name') == 1
    conn.close()


def test_turnstile_url_scheme_guard():
    assert cloudflare._validated_http_url("https://challenges.cloudflare.com/turnstile/v0/siteverify").startswith("https://")
    assert cloudflare._validated_http_url("http://localhost:8080/x", allow_http_localhost=True) == "http://localhost:8080/x"
    for bad in ["file:///etc/passwd", "ftp://example.com/x", "http://example.com/x", "https://user:pass@example.com/x", "not-a-url"]:
        with pytest.raises(ValueError):
            cloudflare._validated_http_url(bad, allow_http_localhost=True)


def test_turnstile_rejects_file_scheme_before_urlopen(monkeypatch):
    monkeypatch.setenv(cloudflare.TURNSTILE_SITE_KEY_ENV, "site")
    monkeypatch.setenv(cloudflare.TURNSTILE_SECRET_KEY_ENV, "secret")
    monkeypatch.setenv(cloudflare.TURNSTILE_VERIFY_URL_ENV, "file:///etc/passwd")

    def _boom(*a, **k):  # pragma: no cover - must not be called
        raise AssertionError("urlopen must not be called for invalid scheme")

    monkeypatch.setattr(cloudflare.urllib.request, "urlopen", _boom)
    ok, reason, _raw = cloudflare.verify_turnstile_token("tok", remote_ip="203.0.113.9")
    assert ok is False
    assert reason == "invalid_verify_url"
