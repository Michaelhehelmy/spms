"""Cloudflare Access sync: groups + wildcard app from registry, env updates."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "cloudflare_access_sync", ROOT / "scripts" / "cloudflare_access_sync.py"
)
assert spec is not None and spec.loader is not None
sync_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync_mod)


class FakeApi:
    def __init__(self, groups=None, apps=None):
        self.groups = {g["name"]: dict(g) for g in (groups or [])}
        self.apps = [dict(a) for a in (apps or [])]
        self.calls: list[tuple[str, str]] = []
        self._seq = 100

    def __call__(self, method, path, body=None):
        self.calls.append((method, path))
        if method == "GET" and path.endswith("/access/groups"):
            return 200, {"result": list(self.groups.values())}
        if method == "POST" and path.endswith("/access/groups"):
            self._seq += 1
            group = {"id": f"g{self._seq}", "name": body["name"], "include": body.get("include") or []}
            self.groups[group["name"]] = group
            return 201, {"result": group}
        if method == "PUT" and "/access/groups/" in path:
            gid = path.rsplit("/", 1)[1]
            for group in self.groups.values():
                if group["id"] == gid:
                    group["include"] = (body or {}).get("include") or []
            return 200, {"result": {}}
        if method == "GET" and path.endswith("/access/apps"):
            return 200, {"result": self.apps}
        if method == "POST" and path.endswith("/access/apps"):
            self._seq += 1
            app = {"id": f"a{self._seq}", "domain": body["domain"], "aud": "aud-wildcard", "policies": body.get("policies") or []}
            self.apps.append(app)
            return 201, {"result": app}
        if method == "PUT" and "/access/apps/" in path:
            app_id = path.rsplit("/", 1)[1]
            for app in self.apps:
                if app["id"] == app_id:
                    app["policies"] = (body or {}).get("policies") or []
            return 200, {"result": {}}
        return 404, {"errors": [{"message": "not found"}]}


TENANTS = [
    {"slug": "sunrise-camp", "owner_email": "owner@sunrise.example"},
    {"slug": "oasis", "owner_email": "owner@oasis.example"},
]


def test_sync_dry_run_plans_without_writes():
    api = FakeApi()
    plan = sync_mod.sync_access(api, account_id="acct", zone_id="zone", tenants=TENANTS, apply=False)
    assert plan["groups_created"] == ["tenant-sunrise-camp", "tenant-oasis"]
    assert plan["app_action"] == "create"
    assert plan["policies"] == 2
    assert all(m == "GET" for m, _ in api.calls)


def test_sync_apply_creates_groups_and_app_then_idempotent():
    api = FakeApi()
    plan = sync_mod.sync_access(api, account_id="acct", zone_id="zone", tenants=TENANTS, apply=True)
    assert plan["aud"] == "aud-wildcard"
    assert plan["group_ids"]["tenant-sunrise-camp"].startswith("g")
    assert api.apps[0]["domain"] == "*.spmsos.com"
    assert len(api.apps[0]["policies"]) == 2

    again = sync_mod.sync_access(api, account_id="acct", zone_id="zone", tenants=TENANTS, apply=True)
    assert again["groups_created"] == []
    assert again["groups_updated"] == []
    assert again["app_action"] == "none"


def test_sync_updates_group_emails_and_drops_removed_tenant():
    api = FakeApi(
        groups=[
            {"id": "g1", "name": "tenant-sunrise-camp", "include": [{"email": {"email": "old@example.com"}}]},
            {"id": "g2", "name": "tenant-gone", "include": [{"email": {"email": "gone@example.com"}}]},
        ],
        apps=[
            {
                "id": "a1",
                "domain": "*.spmsos.com",
                "aud": "aud-wildcard",
                "policies": [
                    {"name": "tenant-sunrise-camp", "decision": "allow", "include": [{"group": {"id": "g1"}}]},
                    {"name": "tenant-gone", "decision": "allow", "include": [{"group": {"id": "g2"}}]},
                ],
            }
        ],
    )
    plan = sync_mod.sync_access(
        api,
        account_id="acct",
        zone_id="zone",
        tenants=[{"slug": "sunrise-camp", "owner_email": "new@sunrise.example"}],
        apply=True,
    )
    assert plan["groups_updated"] == ["tenant-sunrise-camp"]
    assert plan["app_action"] == "update"
    assert api.groups["tenant-sunrise-camp"]["include"] == [{"email": {"email": "new@sunrise.example"}}]
    policies = api.apps[0]["policies"]
    assert len(policies) == 1
    assert policies[0]["name"] == "tenant-sunrise-camp"


def test_update_env_file_preserves_other_lines(tmp_path):
    env = tmp_path / "spms.env"
    env.write_text("PM_WEB_SECRET_KEY=keepme\nSPMS_MODE=local\nSPMS_CF_ACCESS_AUD=old-aud\n", encoding="utf-8")
    changed = sync_mod.update_env_file(
        env, {"SPMS_CF_ACCESS_AUD": "new-aud", "SPMS_CF_ACCESS_ENABLED": "1"}
    )
    assert changed is True
    text = env.read_text(encoding="utf-8")
    assert "PM_WEB_SECRET_KEY=keepme" in text
    assert "SPMS_MODE=local" in text
    assert "SPMS_CF_ACCESS_AUD=new-aud" in text
    assert "old-aud" not in text
    assert "SPMS_CF_ACCESS_ENABLED=1" in text
    again = sync_mod.update_env_file(env, {"SPMS_CF_ACCESS_AUD": "new-aud"})
    assert again is False
