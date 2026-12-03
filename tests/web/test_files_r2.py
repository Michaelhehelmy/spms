from __future__ import annotations

from app_core import storage
from tests.web.conftest import set_session
from ui.web.routes import files


def test_safe_download_name_rejects_traversal_and_bad_kind():
    assert files._safe_download_name("export", "ok-1.txt") == "ok-1.txt"
    for kind, name in [("export", "../x"), ("export", "a/b"), ("export", "a\\b"), ("bad", "ok.txt"), ("export", "")]:
        try:
            files._safe_download_name(kind, name)
        except Exception:
            pass
        else:  # pragma: no cover
            raise AssertionError(f"expected rejection: {kind!r} {name!r}")


def test_r2_download_reads_object_with_safe_headers(client, monkeypatch, tmp_path):
    csrf = set_session(client, unlocked=True)
    monkeypatch.setattr(storage, "_selected_storage_backend", lambda: "r2")
    monkeypatch.setattr(storage, "storage_key_for_artifact", lambda kind, name, tenant_prefix=True: f"{kind}s/{name}")
    class FakeStorage:
        def get_bytes(self, key):
            assert key == "exports/report.txt"
            return b"r2-data"
    monkeypatch.setattr(storage, "get_storage", lambda: FakeStorage())
    r = client.get("/files/export/report.txt", headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200
    assert r.content == b"r2-data"
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert "attachment" in r.headers["Content-Disposition"]
    assert r.headers["Content-Type"].startswith("text/plain")
