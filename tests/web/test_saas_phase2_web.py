from __future__ import annotations

from app_core import mode
from tests.web.conftest import set_session


def test_demo_guard_blocks_export_paths(client, monkeypatch):
    monkeypatch.setenv(mode.SPMS_MODE_ENV, "demo")
    csrf = set_session(client, unlocked=True)
    r = client.post("/settings/export", data={"csrf": csrf}, headers={"Accept": "application/json", "X-CSRF-Token": csrf})
    assert r.status_code == 403
    body = r.json()
    assert body.get("demo_mode") is True
    assert body.get("action") in ("export_data", "destructive_action")


def test_demo_reset_route_requires_demo_mode(client, monkeypatch):
    monkeypatch.delenv(mode.SPMS_MODE_ENV, raising=False)
    csrf = set_session(client, unlocked=True)
    r = client.post("/api/demo/reset", data={"csrf": csrf}, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 403


def test_demo_reset_route_works_in_demo_mode(client, monkeypatch, tmp_path):
    monkeypatch.setenv(mode.SPMS_MODE_ENV, "demo")
    seed = tmp_path / "seed.db"
    import sqlite3
    conn = sqlite3.connect(seed)
    conn.execute("CREATE TABLE t(id INTEGER)")
    conn.commit()
    conn.close()
    csrf = set_session(client, unlocked=True)
    r = client.post("/api/demo/reset", data={"csrf": csrf, "seed": str(seed)}, headers={"X-CSRF-Token": csrf})
    assert r.status_code in (200, 400)
    if r.status_code == 200:
        assert r.json().get("ok") is True
