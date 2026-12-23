"""Edition awareness: local installs keep everything, hosted tenants are gated.

Covers the capability model in ``app_core.mode``, hosted route gating in
``ui.web.server``, template/nav hiding and platform-scope settings filtering.
"""

from __future__ import annotations

from app_core import mode, services
from app_core.services._seed_data import PLATFORM_SETTING_KEYS, SETTINGS_CATALOG

# Reuse the isolated web DB/TestClient fixtures from the web test package
# (imported fixtures are registered on this module by pytest).
from tests.web.conftest import (  # noqa: F401
    client,
    get_csrf,
    set_session,
    web_app,
    web_env,
)

# Capabilities a hosted multi-tenant deployment must not expose.
HOSTED_DISABLED = (
    "assistant_training",
    "model_ops",
    "assistant_bundles",
    "training_data_share",
    "app_updates",
    "demo_data",
    "seed_import",
    "backups",
    "platform_settings",
    "saas_admin_local",
)

# Paths the hosted capability gate must answer with 404. All of them are
# gated before a handler runs, so they are safe to call in tests.
GATED_REQUESTS = (
    ("GET", "/assistant/models/catalog"),
    ("GET", "/assistant/models/jobs"),
    ("POST", "/assistant/models/select"),
    ("POST", "/assistant/models/eval"),
    ("POST", "/assistant/models/pull-bundle"),
    ("GET", "/assistant/training/sources"),
    ("POST", "/assistant/training/estimate"),
    ("POST", "/assistant/training/start"),
    ("GET", "/assistant/smart/status"),
    ("POST", "/settings/updates/check"),
    ("POST", "/settings/updates/apply"),
    ("POST", "/updates/apply-now"),
    ("POST", "/settings/demo-preset"),
    ("POST", "/settings/reset"),
    ("POST", "/settings/seed/import"),
    ("POST", "/settings/backup"),
    ("POST", "/settings/training-share/consent"),
    ("POST", "/settings/training-share/upload-now"),
    ("POST", "/settings/assistant-bundle/select"),
)


def _hosted(monkeypatch) -> None:
    monkeypatch.setenv(mode.SPMS_EDITION_ENV, "hosted")


def _local(monkeypatch) -> None:
    monkeypatch.setenv(mode.SPMS_EDITION_ENV, "local")


def _call(client, method: str, path: str, token: str):
    headers = {"Accept": "application/json", "X-CSRF-Token": token}
    if method == "GET":
        return client.get(path, headers=headers)
    return client.post(path, data={"csrf": token}, headers=headers)


# ── mode.get_edition ─────────────────────────────────────────────────────


def test_get_edition_env_override_and_derivation(monkeypatch):
    monkeypatch.delenv(mode.SPMS_EDITION_ENV, raising=False)
    monkeypatch.delenv(mode.SPMS_MODE_ENV, raising=False)
    assert mode.get_edition() == "local"
    assert mode.is_hosted() is False

    for spms_mode, expected in (("demo", "hosted"), ("cloud", "hosted"), ("local", "local")):
        monkeypatch.setenv(mode.SPMS_MODE_ENV, spms_mode)
        assert mode.get_edition() == expected

    # SPMS_EDITION wins over mode derivation.
    monkeypatch.setenv(mode.SPMS_MODE_ENV, "cloud")
    monkeypatch.setenv(mode.SPMS_EDITION_ENV, "local")
    assert mode.get_edition() == "local"
    monkeypatch.setenv(mode.SPMS_EDITION_ENV, "hosted")
    assert mode.get_edition() == "hosted"
    # Unknown override values fall back to mode derivation.
    monkeypatch.setenv(mode.SPMS_EDITION_ENV, "bogus")
    assert mode.get_edition() == "hosted"
    monkeypatch.setenv(mode.SPMS_MODE_ENV, "local")
    assert mode.get_edition() == "local"


# ── capabilities ────────────────────────────────────────────────────────


def test_capabilities_local_keeps_everything(monkeypatch):
    _local(monkeypatch)
    caps = mode.capabilities()
    assert caps == mode.KNOWN_CAPABILITIES
    for name in HOSTED_DISABLED:
        assert name in caps
        assert mode.capability_enabled(name) is True
    # A local install stays permissive for names added in a later release.
    assert mode.capability_enabled("future_surface_not_defined_yet") is True


def test_capabilities_hosted_hides_platform_surfaces(monkeypatch):
    _hosted(monkeypatch)
    caps = mode.capabilities()
    for name in HOSTED_DISABLED:
        assert name not in caps
        assert mode.capability_enabled(name) is False
    # Tenant-facing surfaces stay available.
    for name in ("assistant_chat", "tenant_admin", "property_settings", "seed_export"):
        assert name in caps
        assert mode.capability_enabled(name) is True
    assert mode.capability_enabled("future_surface_not_defined_yet") is False
    assert mode.capability_enabled("") is False


# ── platform-scope settings catalog ────────────────────────────────────


def test_platform_setting_scope_covers_sensitive_catalog_keys():
    for key in (
        "assistant_llm_api_key",
        "assistant_models_repo",
        "assistant_active_bundle",
        "assistant_smart_model",
        "assistant_training_share_upload_url",
        "support_report_upload_url",
        "ga_measurement_id",
    ):
        assert key in PLATFORM_SETTING_KEYS, key
    # Tenant-owned settings are not platform-scope.
    for key in ("property_name", "language", "vat_rate", "assistant_require_unlock", "public_page_enabled"):
        assert key in SETTINGS_CATALOG
        assert key not in PLATFORM_SETTING_KEYS


def test_settings_page_filters_platform_scope_in_hosted(client, monkeypatch):
    services.set_setting("assistant_llm_api_key", "sk-hosted-secret-value")
    _hosted(monkeypatch)
    set_session(client, unlocked=True)
    r = client.get("/settings")
    assert r.status_code == 200
    body = r.text
    for key in sorted(PLATFORM_SETTING_KEYS & set(SETTINGS_CATALOG)):
        assert key not in body, key
    assert "sk-hosted-secret-value" not in body
    # Tenant-scope catalog entries still render.
    assert "property_name" in body
    assert "language" in body


def test_settings_page_shows_platform_scope_in_local(client, monkeypatch):
    services.set_setting("assistant_llm_api_key", "sk-local-secret-value")
    _local(monkeypatch)
    set_session(client, unlocked=True)
    r = client.get("/settings")
    assert r.status_code == 200
    body = r.text
    assert "assistant_llm_api_key" in body
    assert "assistant_smart_enabled" in body
    # Secret values stay redacted even on a local install.
    assert "sk-local-secret-value" not in body


def test_settings_save_ignores_platform_keys_in_hosted(client, monkeypatch):
    import ui.web.routes.settings_branding as sbr

    _hosted(monkeypatch)
    saved: dict = {}

    def fake_save_settings(changes, password):
        saved.update(changes)
        return len(changes), []

    monkeypatch.setattr(sbr.services, "save_settings", fake_save_settings)
    token = set_session(client, unlocked=True)
    r = client.post(
        "/settings/save",
        data={"csrf": token, "property_name": "Tenant Property", "assistant_llm_api_key": "leak", "password": "x"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert saved.get("property_name") == "Tenant Property"
    assert "assistant_llm_api_key" not in saved


# ── hosted route gating ────────────────────────────────────────────────


def test_hosted_edition_gates_platform_endpoints(client, monkeypatch):
    _hosted(monkeypatch)
    token = set_session(client, unlocked=True)
    for method, path in GATED_REQUESTS:
        r = _call(client, method, path, token)
        assert r.status_code == 404, (method, path, r.status_code, r.text[:200])


def test_hosted_gate_leaves_tenant_surfaces_alone(monkeypatch):
    from ui.web import server

    _hosted(monkeypatch)
    for path in ("/assistant", "/assistant/ask", "/settings", "/settings/subscription", "/saas/tenants"):
        assert server._capability_for_path(path) is None, path
    assert server._capability_for_path("/settings/seed/export") is None
    assert server._capability_for_path("/settings/seed/import") == "seed_import"


def test_local_edition_gate_helper_allows_everything(monkeypatch):
    from ui.web import server

    _local(monkeypatch)
    for _method, path in GATED_REQUESTS:
        # Every path is in the hosted map, but local edition never enforces it.
        assert server._capability_for_path(path) is not None, path
        req = server.Request(
            {
                "type": "http",
                "method": "POST",
                "path": path,
                "headers": [],
                "query_string": b"",
                "server": ("testserver", 80),
                "scheme": "http",
                "root_path": "",
                "client": ("testclient", 50000),
            }
        )
        assert server._capability_gated_action_for_request(req) is None, path


def test_local_edition_keeps_assistant_model_reads(client, monkeypatch):
    _local(monkeypatch)
    token = set_session(client, unlocked=True)
    for path in (
        "/assistant/models/catalog",
        "/assistant/models/jobs",
        "/assistant/smart/status",
        "/assistant/training/sources",
    ):
        r = client.get(path, headers={"Accept": "application/json", "X-CSRF-Token": token})
        assert r.status_code != 404, (path, r.status_code)


# ── template hiding ────────────────────────────────────────────────────


def test_hosted_settings_html_hides_platform_controls(client, monkeypatch):
    _hosted(monkeypatch)
    set_session(client, unlocked=True)
    general = client.get("/settings?tab=general").text
    for action in (
        "/settings/backup",
        "/settings/assistant-bundle/select",
        "/assistant/models/select",
        "/settings/training-share/consent",
    ):
        assert action not in general, action
    data = client.get("/settings?tab=data").text
    for action in ("/settings/demo-preset", "/settings/reset", "/settings/seed/import"):
        assert action not in data, action
    # Read-only seed export stays: it is data portability, not platform admin.
    assert "/settings/seed/export" in data
    updates = client.get("/settings?tab=updates").text
    assert "/settings/updates/apply" not in updates
    assert "/settings/updates/check" not in updates


def test_local_settings_html_keeps_platform_controls(client, monkeypatch):
    _local(monkeypatch)
    set_session(client, unlocked=True)
    general = client.get("/settings?tab=general").text
    for action in (
        "/settings/backup",
        "/settings/assistant-bundle/select",
        "/assistant/models/select",
        "/settings/training-share/consent",
    ):
        assert action in general, action
    data = client.get("/settings?tab=data").text
    for action in ("/settings/demo-preset", "/settings/reset", "/settings/seed/import"):
        assert action in data, action
    updates = client.get("/settings?tab=updates").text
    assert "/settings/updates/check" in updates


def test_hosted_assistant_page_hides_training_panel(client, monkeypatch):
    _hosted(monkeypatch)
    set_session(client, unlocked=True)
    r = client.get("/assistant")
    assert r.status_code == 200
    assert 'id="assistant-training"' not in r.text
    # Chat itself stays available.
    assert "/assistant/ask" in r.text


def test_local_assistant_page_keeps_training_panel(client, monkeypatch):
    _local(monkeypatch)
    set_session(client, unlocked=True)
    r = client.get("/assistant")
    assert r.status_code == 200
    assert 'id="assistant-training"' in r.text
