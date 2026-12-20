"""P4 wire-or-delete regression tests (issue #152, P4-1..P4-8).

Every module the P4 audit flagged is either wired into a production entry
point or deleted; these tests pin the decision so dormant code cannot quietly
come back (or disappear) again.
"""

from __future__ import annotations

import importlib.util
import re
import threading
import time
from pathlib import Path

import pytest

# Web fixtures live in tests/web/conftest.py; import them so pytest registers
# them for this module too (this file intentionally sits in tests/).
from tests.web.conftest import web_env  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch):
    """Keep ambient deployment env from leaking into wiring assertions."""
    for name in (
        "SPMS_MCP_HTTP_TOKEN",
        "SPMS_MCP_ALLOW_WRITES",
        "SPMS_JOB_WORKER",
        "SPMS_TENANT_ID",
        "SPMS_MODE",
    ):
        monkeypatch.delenv(name, raising=False)


# ── P4-3: orders service is exported by the services facade ───────────────


def test_orders_service_is_exported_from_services_facade():
    from app_core import services
    from app_core.services import orders

    assert services.orders is orders
    assert orders.order_item_kinds() == ["product", "service", "activity", "package", "reservation"]


# ── P4-4 / P4-5: dead modules are really gone ─────────────────────────────


def test_dead_modules_are_really_gone():
    for module, relative in (
        ("app_core.rate_limit", "src/app_core/rate_limit.py"),
        ("app_core.assistant.workflow_engine", "src/app_core/assistant/workflow_engine.py"),
    ):
        assert importlib.util.find_spec(module) is None, module
        assert not (ROOT / relative).exists(), relative

    # No production import may resurrect them (the web limiter in
    # ui.web.deps is the canonical one and is not a module named rate_limit).
    dead_ref = re.compile(r"(^|[\s.])rate_limit($|[\s,.])|workflow_engine")
    offenders: list[str] = []
    for base in (ROOT / "src", ROOT / "ui"):
        for py in base.rglob("*.py"):
            for lineno, line in enumerate(py.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                stripped = line.strip()
                if stripped.startswith(("import ", "from ")) and dead_ref.search(stripped):
                    offenders.append(f"{py.relative_to(ROOT)}:{lineno}: {stripped}")
    assert offenders == []


# ── P4-1: job worker helper starts once, processes, stops; env-gated in web ─


def test_default_job_worker_starts_once_processes_and_stops():
    from app_core import jobs

    jobs.stop_default_job_worker(timeout=5)
    queue = jobs.InMemoryJobQueue()
    seen = threading.Event()

    def handler(job):
        seen.set()
        return {"ok": True}

    thread = jobs.start_default_job_worker(
        queue=queue, handlers={"ping": handler}, poll_interval=0.01, backoff_base=0
    )
    try:
        assert thread is not None
        assert thread.is_alive() and thread.daemon
        # Process-wide single-instance guard: a second call is a no-op.
        assert jobs.start_default_job_worker(queue=queue, handlers={}) is None

        job = queue.enqueue("ping", {})
        assert seen.wait(5.0), "worker did not execute the queued job"
        deadline = time.time() + 5.0
        while time.time() < deadline and queue.get_status(job.id).status != jobs.JobStatus.DONE:
            time.sleep(0.01)
        assert queue.get_status(job.id).status == jobs.JobStatus.DONE
    finally:
        assert jobs.stop_default_job_worker(timeout=5) is True
    assert not thread.is_alive()
    # Stopping an already-stopped worker is a no-op.
    assert jobs.stop_default_job_worker() is False


def test_web_job_worker_is_env_gated(web_env, monkeypatch):  # noqa: ARG001 - fixture isolates paths/DB
    from app_core import jobs
    from ui.web import server as srv

    calls: list[dict] = []
    fake_queue = object()
    monkeypatch.setattr(jobs, "start_default_job_worker", lambda **kwargs: calls.append(kwargs) or None)
    monkeypatch.setattr(jobs, "default_job_handlers", lambda: {})
    monkeypatch.setattr(jobs, "SQLiteJobQueue", lambda: fake_queue)

    monkeypatch.delenv("SPMS_JOB_WORKER", raising=False)
    srv.create_app(init_db=True, run_startup=True)
    assert calls == []

    monkeypatch.setenv("SPMS_JOB_WORKER", "1")
    srv.create_app(init_db=True, run_startup=True)
    assert len(calls) == 1
    assert calls[0]["queue"] is fake_queue
    assert calls[0]["handlers"] == {}


# ── P4-2: MCP HTTP router requires a token and is only mounted with one ────


def test_mcp_router_rejects_missing_and_wrong_token(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app_core import mcp_server

    monkeypatch.delenv("SPMS_MCP_HTTP_TOKEN", raising=False)
    app = FastAPI()
    app.include_router(mcp_server.create_fastapi_router())
    client = TestClient(app)
    r = client.get("/mcp/status")
    assert r.status_code == 401
    assert "not configured" in r.json()["detail"]

    monkeypatch.setenv("SPMS_MCP_HTTP_TOKEN", "s3cret-token")
    app2 = FastAPI()
    app2.include_router(mcp_server.create_fastapi_router())
    client2 = TestClient(app2)
    assert client2.get("/mcp/status").status_code == 401
    assert client2.get("/mcp/status", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client2.get("/mcp/status", headers={"X-MCP-Token": "wrong"}).status_code == 401
    assert client2.get("/mcp/status", headers={"X-MCP-Token": "s3cret-token"}).status_code == 200
    assert client2.get("/mcp/status", headers={"Authorization": "Bearer s3cret-token"}).status_code == 200
    assert client2.get("/mcp/tools", headers={"X-MCP-Token": "s3cret-token"}).status_code == 200


def _route_paths(app) -> set[str]:
    """All registered paths, including lazily-included routers (newer FastAPI)."""
    out: set[str] = set()
    for route in app.routes:
        path = getattr(route, "path", None)
        if path:
            out.add(path)
        original = getattr(route, "original_router", None)
        if original is not None:
            out.update(getattr(r, "path", "") for r in original.routes)
    return out


def test_mcp_router_is_mounted_only_with_token(web_env, monkeypatch):  # noqa: ARG001 - fixture isolates paths/DB
    from ui.web import server as srv

    monkeypatch.delenv("SPMS_MCP_HTTP_TOKEN", raising=False)
    app = srv.create_app(init_db=False, run_startup=False)
    assert not any(path.startswith("/mcp") for path in _route_paths(app))

    monkeypatch.setenv("SPMS_MCP_HTTP_TOKEN", "s3cret-token")
    app2 = srv.create_app(init_db=False, run_startup=False)
    mcp_paths = {path for path in _route_paths(app2) if path.startswith("/mcp")}
    assert "/mcp/status" in mcp_paths
    assert "/mcp/tools" in mcp_paths


# ── P4-7: safe_child_path is used by the production files route ───────────


def test_files_route_uses_safe_child_path(web_env, monkeypatch):  # noqa: ARG001 - fixture isolates paths
    from fastapi import HTTPException

    from ui.web.routes import files

    calls: list[tuple[str, str]] = []
    real = files.paths.safe_child_path

    def spy(root, filename, **kwargs):
        calls.append((str(root), str(filename)))
        return real(root, filename, **kwargs)

    monkeypatch.setattr(files.paths, "safe_child_path", spy)

    assert files._safe_download_name("export", "report.csv") == "report.csv"
    assert [name for _root, name in calls] == ["report.csv"]

    calls.clear()
    assert files._safe_download_name("export", "analytics/report.csv") == "analytics/report.csv"
    assert [name for _root, name in calls] == ["analytics", "report.csv"]

    with pytest.raises(HTTPException) as excinfo:
        files._safe_download_name("export", "../secret.txt")
    assert excinfo.value.status_code == 400


# ── P4-8: barcode renderers are real or raise, never silent plain text ────


def _label_item() -> dict:
    return {
        "id": 7,
        "item_name": "Widget",
        "sku": "W-1",
        "barcode": "123456",
        "category": "Misc",
        "selling_price": 9.5,
    }


@pytest.mark.parametrize("fmt", ["qr", "datamatrix"])
def test_unimplemented_2d_barcode_formats_raise(fmt):
    from app_core import barcodes

    with pytest.raises(ValueError, match="2D barcode"):
        barcodes.render_label_for_print(fmt, _label_item())


def test_barcode_renderers_emit_native_printer_commands():
    from app_core import barcodes

    item = _label_item()

    escpos, is_binary = barcodes.render_label_for_print("escpos", item)
    assert is_binary is False
    assert "\x1dkI" in escpos  # GS k 73 native Code128 command
    assert "Widget" in escpos

    tspl, _ = barcodes.render_label_for_print("tspl", item)
    assert 'BARCODE' in tspl and '"128"' in tspl

    epl, _ = barcodes.render_label_for_print("epl", item)
    assert 'B8,' in epl

    zpl, _ = barcodes.render_label_for_print("zpl", item)
    assert "^BCN" in zpl

    # Code128 refuses data it cannot encode instead of degrading to text.
    with pytest.raises(ValueError):
        barcodes._escpos_text_barcode("caf\u00e9")
