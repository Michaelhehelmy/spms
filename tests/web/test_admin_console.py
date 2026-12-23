"""Platform operator console (admin.spmsos.com): host routing, access, actions.

The admin host is the operator control surface: it serves the console and the
platform-level tools, 404s everything else, and never exposes `/admin` on a
tenant host. Every admin route requires an unlocked session.
"""

from __future__ import annotations

from pathlib import Path

from app_core import mode, paths, services, tenant
from tests.web.conftest import set_session

ADMIN_HOST = {"Host": "admin.spmsos.com"}
TENANT_HOST = {"Host": "sunrise-camp.spmsos.com"}


def _hosted(monkeypatch, value: str = "demo") -> None:
    monkeypatch.setenv(mode.SPMS_MODE_ENV, value)


def _provision(key: str = "sunrise-camp", plan: str = "starter") -> dict:
    return tenant.provision_tenant_data(key, name=key.replace("-", " ").title(), plan_name=plan)


# ── Host routing and access ─────────────────────────────────────────────


def test_admin_host_serves_console_and_root_redirects(client, monkeypatch):
    _hosted(monkeypatch)
    set_session(client, unlocked=True)

    r = client.get("/admin", headers=ADMIN_HOST)
    assert r.status_code == 200
    assert "Platform operator console" in r.text

    root = client.get("/", headers=ADMIN_HOST, follow_redirects=False)
    assert root.status_code == 303
    assert root.headers["location"] == "/admin"


def test_admin_console_requires_unlock(client, monkeypatch):
    _hosted(monkeypatch)
    set_session(client, unlocked=False)

    r = client.get("/admin", headers=ADMIN_HOST, follow_redirects=False)
    assert r.status_code == 303
    assert "/unlock" in (r.headers.get("location") or "")


def test_admin_console_hidden_in_local_edition(client, monkeypatch):
    monkeypatch.delenv(mode.SPMS_MODE_ENV, raising=False)
    monkeypatch.delenv(mode.SPMS_EDITION_ENV, raising=False)
    set_session(client, unlocked=True)

    r = client.get("/admin", headers=ADMIN_HOST)
    assert r.status_code == 404


def test_admin_paths_are_not_served_on_tenant_hosts(client, monkeypatch):
    _hosted(monkeypatch)
    _provision()
    set_session(client, unlocked=True)

    for path in ("/admin", "/admin/tenants", "/admin/tenants/sunrise-camp"):
        r = client.get(path, headers=TENANT_HOST, follow_redirects=False)
        assert r.status_code == 404, path


def test_admin_host_serves_only_console_paths(client, monkeypatch):
    _hosted(monkeypatch)
    set_session(client, unlocked=True)

    assert client.get("/static/app.css", headers=ADMIN_HOST).status_code == 200
    assert client.get("/unlock", headers=ADMIN_HOST).status_code == 200
    assert client.get("/health", headers=ADMIN_HOST).status_code == 200
    assert client.get("/reservations", headers=ADMIN_HOST).status_code == 404


def test_capability_gate_exempts_admin_host_only(client, monkeypatch):
    _hosted(monkeypatch)
    set_session(client, unlocked=True)

    tenant_response = client.get("/assistant/models/catalog", headers=TENANT_HOST)
    assert tenant_response.status_code == 404

    admin_response = client.get("/assistant/models/catalog", headers=ADMIN_HOST)
    assert admin_response.status_code == 200
    assert admin_response.json().get("ok") is True


# ── Pages ───────────────────────────────────────────────────────────────


def test_overview_renders_tenant_counts(client, monkeypatch):
    _hosted(monkeypatch)
    _provision("sunrise-camp", "starter")
    _provision("pine-lodge", "pro")
    tenant.provision_tenant("moon-camp", name="Moon Camp", plan_name="starter", status="pending")
    tenant.provision_tenant("ghost-camp", name="Ghost Camp", plan_name="starter", status="active")
    set_session(client, unlocked=True)

    r = client.get("/admin", headers=ADMIN_HOST)
    assert r.status_code == 200
    # Status/plan counters include the control-plane tenant.
    assert "active: 4" in r.text
    assert "pending: 1" in r.text
    assert "starter: 3" in r.text
    assert "pro: 1" in r.text
    # Pending registration and missing-DB cards.
    assert "moon-camp" in r.text
    assert "ghost-camp" in r.text


def test_tenants_list_renders_and_filters(client, monkeypatch):
    _hosted(monkeypatch)
    _provision("sunrise-camp", "starter")
    _provision("pine-lodge", "pro")
    set_session(client, unlocked=True)

    r = client.get("/admin/tenants", headers=ADMIN_HOST)
    assert r.status_code == 200
    assert "sunrise-camp" in r.text
    assert "pine-lodge" in r.text
    assert "sunrise-camp.spmsos.com" in r.text

    filtered = client.get("/admin/tenants?q=sunrise", headers=ADMIN_HOST)
    assert filtered.status_code == 200
    assert "sunrise-camp" in filtered.text
    assert "pine-lodge" not in filtered.text


def test_tenant_detail_renders_plan_usage_and_history(client, monkeypatch):
    _hosted(monkeypatch)
    _provision("sunrise-camp", "starter")
    tenant.set_tenant_plan("sunrise-camp", "pro", actor="test", reason="upgrade")
    set_session(client, unlocked=True)

    r = client.get("/admin/tenants/sunrise-camp", headers=ADMIN_HOST)
    assert r.status_code == 200
    assert "sunrise-camp" in r.text
    assert "Pro" in r.text
    assert "Usage snapshot" in r.text
    assert "Plan history" in r.text
    assert "upgrade" in r.text

    missing = client.get("/admin/tenants/does-not-exist", headers=ADMIN_HOST)
    assert missing.status_code == 404


# ── Actions ────────────────────────────────────────────────────────────


def test_plan_change_updates_registry_and_audits(client, monkeypatch):
    _hosted(monkeypatch)
    _provision("sunrise-camp", "starter")
    csrf = set_session(client, unlocked=True)

    r = client.post(
        "/admin/tenants/sunrise-camp/plan",
        data={"csrf": csrf, "plan_name": "pro", "reason": "season upgrade"},
        headers=ADMIN_HOST,
        follow_redirects=False,
    )
    assert r.status_code == 303

    info = tenant.get_tenant_plan("sunrise-camp")
    assert info["plan_name"] == "pro"
    assert info["plan_history"][-1]["to"] == "pro"
    assert info["plan_history"][-1]["reason"] == "season upgrade"
    assert info["plan_history"][-1]["actor"] == "platform-admin"

    with tenant.tenant_context(tenant.DEFAULT_TENANT_ID):
        rows = services.get_audit_log(limit=50)
    matching = [row for row in rows if str(row["action"]) == "tenant_plan_change"]
    assert matching, [str(row["action"]) for row in rows]
    assert str(matching[0]["actor"]) == "platform-admin"
    assert str(matching[0]["target_id"]) == "sunrise-camp"

    page = client.get("/admin/tenants/sunrise-camp", headers=ADMIN_HOST)
    assert "Plan for sunrise-camp set to pro." in page.text


def test_subscription_update_posts(client, monkeypatch):
    _hosted(monkeypatch)
    _provision("sunrise-camp", "starter")
    csrf = set_session(client, unlocked=True)

    r = client.post(
        "/admin/tenants/sunrise-camp/subscription",
        data={"csrf": csrf, "status": "trial", "billing_email": "billing@example.com", "reason": "trial started"},
        headers=ADMIN_HOST,
        follow_redirects=False,
    )
    assert r.status_code == 303
    sub = tenant.get_tenant_plan("sunrise-camp")["subscription"]
    assert sub["status"] == "trial"
    assert sub["billing_email"] == "billing@example.com"


def test_suspend_and_resume_roundtrip(client, monkeypatch):
    _hosted(monkeypatch)
    _provision()
    csrf = set_session(client, unlocked=True)

    r = client.post(
        "/admin/tenants/sunrise-camp/suspend",
        data={"csrf": csrf, "reason": "non-payment"},
        headers=ADMIN_HOST,
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert tenant.get_tenant("sunrise-camp")["status"] == "suspended"

    page = client.get("/admin/tenants/sunrise-camp", headers=ADMIN_HOST)
    assert "suspended (data kept)" in page.text
    assert "Resume tenant" in page.text

    r = client.post(
        "/admin/tenants/sunrise-camp/resume",
        data={"csrf": csrf, "reason": "paid"},
        headers=ADMIN_HOST,
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert tenant.get_tenant("sunrise-camp")["status"] == "active"


def test_backup_action_creates_file(client, monkeypatch):
    # Cloud (not demo): the demo guard blocks backup-style POSTs.
    _hosted(monkeypatch, "cloud")
    _provision()
    csrf = set_session(client, unlocked=True)

    r = client.post(
        "/admin/tenants/sunrise-camp/backup",
        data={"csrf": csrf},
        headers=ADMIN_HOST,
        follow_redirects=False,
    )
    assert r.status_code == 303

    backups = sorted((Path(paths.DATA_DIR) / "backups" / "sunrise-camp").glob("backup-*.db"))
    assert backups, "backup file was not created"
    page = client.get("/admin/tenants/sunrise-camp", headers=ADMIN_HOST)
    assert backups[-1].name in page.text


def test_default_tenant_actions_refused_with_backend_error(client, monkeypatch):
    _hosted(monkeypatch)
    csrf = set_session(client, unlocked=True)

    r = client.post(
        "/admin/tenants/local-default/suspend",
        data={"csrf": csrf},
        headers=ADMIN_HOST,
        follow_redirects=False,
    )
    assert r.status_code == 303

    page = client.get("/admin/tenants/local-default", headers=ADMIN_HOST)
    assert page.status_code == 200
    assert "Refusing to suspend the default tenant" in page.text


def test_admin_actions_require_csrf(client, monkeypatch):
    _hosted(monkeypatch)
    _provision()
    set_session(client, unlocked=True)

    r = client.post(
        "/admin/tenants/sunrise-camp/plan",
        data={"plan_name": "pro"},
        headers=ADMIN_HOST,
        follow_redirects=False,
    )
    assert r.status_code == 400
    assert tenant.get_tenant_plan("sunrise-camp")["plan_name"] == "starter"


def test_plan_action_json_response(client, monkeypatch):
    _hosted(monkeypatch)
    _provision()
    csrf = set_session(client, unlocked=True)

    r = client.post(
        "/admin/tenants/sunrise-camp/plan",
        data={"csrf": csrf, "plan_name": "pro"},
        headers={**ADMIN_HOST, "Accept": "application/json"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["plan_name"] == "pro"
