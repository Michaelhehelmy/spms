#!/usr/bin/env python3
"""Synchronize Cloudflare Access gatekeeping for all active tenants.

Model: ONE wildcard Access application (`*.spmsos.com`) whose policies are
one per tenant (group `tenant-<slug>` containing the owner email from the
registration). The app already enforces Access-tenant == host-slug (403 on
mismatch), so a single wildcard app is safe and needs a single AUD.

What it does (idempotent):
  - ensures group `tenant-<slug>` per active tenant (owner email(s) from
    registry metadata), creating/updating as needed
  - ensures the wildcard app exists with exactly those policies
    (removed tenants lose their policy on the next sync)
  - with --apply: writes SPMS_CF_ACCESS_* (incl. the app AUD) into the
    instance env file; restart spms-web afterwards to take effect

Credentials (env only, never printed/committed): CLOUDFLARE_API_TOKEN
(scoped to the spmsos.com account: Access Apps/Policies + Groups edit,
Zone Access edit), CLOUDFLARE_ACCOUNT_ID, CLOUDFLARE_ZONE_ID (spmsos zone).

Dry-run is the default: GETs only, prints the plan as one JSON line.
Custom domains in other accounts are NOT covered by the wildcard app —
create those Access apps in the tenant's own account (see
docs/SPMSOS_CLOUD_OPS.md §5b) and append their AUDs to SPMS_CF_ACCESS_AUD.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

ApiFn = Callable[[str, str, dict[str, Any] | None], tuple[int, dict[str, Any]]]
WILDCARD_DOMAIN = "*.spmsos.com"


def _group_emails(group: dict) -> set[str]:
    out: set[str] = set()
    for inc in group.get("include") or []:
        if isinstance(inc, dict) and isinstance(inc.get("email"), dict):
            email = str(inc["email"].get("email") or "").strip().lower()
            if email:
                out.add(email)
    return out


def _policy_signature(policies: list[dict]) -> tuple:
    sig = []
    for pol in policies or []:
        groups = tuple(
            sorted(
                str(inc.get("group", {}).get("id") or "")
                for inc in (pol.get("include") or [])
                if isinstance(inc, dict)
            )
        )
        sig.append((str(pol.get("name") or ""), str(pol.get("decision") or ""), groups))
    return tuple(sorted(sig))


def sync_access(
    api: ApiFn,
    *,
    account_id: str,
    zone_id: str,
    tenants: list[dict[str, Any]],
    apply: bool = False,
) -> dict[str, Any]:
    """Ensure Access groups + wildcard app match the active tenant list."""
    plan: dict[str, Any] = {
        "groups_created": [],
        "groups_updated": [],
        "group_ids": {},
        "app_action": "none",
        "aud": None,
        "policies": 0,
    }
    status, resp = api("GET", f"/accounts/{account_id}/access/groups")
    if status != 200:
        raise RuntimeError(f"Cloudflare API GET groups -> {status}")
    existing = {str(g.get("name") or ""): g for g in (resp.get("result") or []) if isinstance(g, dict)}

    policies: list[dict[str, Any]] = []
    for tenant_row in tenants:
        slug = str(tenant_row.get("slug") or "").strip()
        if not slug:
            continue
        email = str(tenant_row.get("owner_email") or "").strip().lower()
        group_name = f"tenant-{slug}"
        want_emails = {email} if email else set()
        current = existing.get(group_name)
        if current is None:
            plan["groups_created"].append(group_name)
            if apply:
                body = {
                    "name": group_name,
                    "include": [{"email": {"email": e}} for e in sorted(want_emails)],
                }
                st, created = api("POST", f"/accounts/{account_id}/access/groups", body)
                if st not in (200, 201):
                    raise RuntimeError(f"Cloudflare API POST group {group_name} -> {st}")
                group_id = str((created.get("result") or {}).get("id") or "")
            else:
                group_id = f"dry-run:{group_name}"
        else:
            group_id = str(current.get("id") or "")
            if _group_emails(current) != want_emails:
                plan["groups_updated"].append(group_name)
                if apply:
                    body = {
                        "name": group_name,
                        "include": [{"email": {"email": e}} for e in sorted(want_emails)],
                    }
                    st, _ = api("PUT", f"/accounts/{account_id}/access/groups/{group_id}", body)
                    if st != 200:
                        raise RuntimeError(f"Cloudflare API PUT group {group_name} -> {st}")
        plan["group_ids"][group_name] = group_id
        policies.append(
            {"name": group_name, "decision": "allow", "include": [{"group": {"id": group_id}}]}
        )

    plan["policies"] = len(policies)
    status, resp = api("GET", f"/zones/{zone_id}/access/apps")
    if status != 200:
        raise RuntimeError(f"Cloudflare API GET apps -> {status}")
    app = next(
        (a for a in (resp.get("result") or []) if str(a.get("domain") or "") == WILDCARD_DOMAIN),
        None,
    )
    app_body = {
        "name": "SPMS OS tenants",
        "domain": WILDCARD_DOMAIN,
        "type": "self_hosted",
        "session_duration": "24h",
        "policies": policies,
    }
    if app is None:
        plan["app_action"] = "create"
        if apply:
            st, created = api("POST", f"/zones/{zone_id}/access/apps", app_body)
            if st not in (200, 201):
                raise RuntimeError(f"Cloudflare API POST app -> {st}")
            plan["aud"] = str((created.get("result") or {}).get("aud") or "") or None
    else:
        plan["aud"] = str(app.get("aud") or "") or None
        if _policy_signature(list(app.get("policies") or [])) != _policy_signature(policies):
            plan["app_action"] = "update"
            if apply:
                st, _ = api("PUT", f"/zones/{zone_id}/access/apps/{app.get('id')}", app_body)
                if st != 200:
                    raise RuntimeError(f"Cloudflare API PUT app -> {st}")
    return plan


def update_env_file(path: Path, updates: dict[str, str]) -> bool:
    """Set/replace KEY=value lines in an env file. Returns True if changed."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
        if key in updates:
            out.append(f"{key}={updates[key]}")
            seen.add(key)
        else:
            out.append(line)
    for key, val in updates.items():
        if key not in seen:
            out.append(f"{key}={val}")
    new_text = "\n".join(out) + "\n"
    if path.exists() and path.read_text(encoding="utf-8") == new_text:
        return False
    path.write_text(new_text, encoding="utf-8")
    return True


def _urllib_api(token: str) -> ApiFn:
    # Sink-side guard: this transport only ever talks to the Cloudflare API
    # host over https; refuse anything else before it reaches urlopen.
    def _call(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        _url = "https://api.cloudflare.com/client/v4" + path
        _parsed = urllib.parse.urlparse(_url)
        if _parsed.scheme != "https" or _parsed.hostname != "api.cloudflare.com" or _parsed.username or _parsed.password:
            raise ValueError(f"Refusing non-Cloudflare API URL: {_parsed.scheme}://{_parsed.hostname}")
        req = urllib.request.Request(_url, method=method)
        req.add_header("Authorization", f"Bearer {token}")
        req.add_header("Content-Type", "application/json")
        data = json.dumps(body).encode() if body is not None else None
        try:
            # Fixed https URL to trusted Cloudflare API endpoint.
            with urllib.request.urlopen(req, data=data, timeout=30) as resp:  # nosec B310
                return resp.status, json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read().decode() or "{}")
            except Exception:
                return e.code, {}

    return _call


def _apply_data_dir(argv: list[str]) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--data-dir" and i + 1 < len(argv):
            os.environ["PM_DATA_DIR"] = argv[i + 1]
            i += 2
            continue
        if arg.startswith("--data-dir="):
            os.environ["PM_DATA_DIR"] = arg.split("=", 1)[1]
            i += 1
            continue
        out.append(arg)
        i += 1
    return out


def active_tenants() -> list[dict[str, Any]]:
    from app_core import tenant

    rows: list[dict[str, Any]] = []
    for row in tenant.list_tenants(status="active"):
        slug = str(row.get("tenant_key") or "")
        if not slug or slug == tenant.DEFAULT_TENANT_ID:
            continue
        meta = row.get("metadata") or {}
        rows.append({"slug": slug, "owner_email": str(meta.get("owner_email") or "")})
    return rows


def main(argv: list[str] | None = None) -> int:
    args = _apply_data_dir(list(sys.argv[1:] if argv is None else argv))
    ap = argparse.ArgumentParser(description="Sync Cloudflare Access gatekeeping for active tenants")
    ap.add_argument("--apply", action="store_true", help="Write API + env changes (default: dry run)")
    ap.add_argument("--env-file", default="/etc/spms/spms.env", help="Instance env file to update on --apply")
    ap.add_argument("--data-dir", default=None, help="DATA_DIR root (default: PM_DATA_DIR / app default)")
    ns = ap.parse_args(args)

    token = str(os.environ.get("CLOUDFLARE_API_TOKEN") or os.environ.get("CF_API_TOKEN") or "").strip()
    account_id = str(os.environ.get("CLOUDFLARE_ACCOUNT_ID") or "").strip()
    zone_id = str(os.environ.get("CLOUDFLARE_ZONE_ID") or "").strip()
    if not token or not account_id or not zone_id:
        print(json.dumps({"ok": False, "error": "CLOUDFLARE_API_TOKEN, CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_ZONE_ID are required"}))
        return 2

    api = _urllib_api(token)
    try:
        plan = sync_access(api, account_id=account_id, zone_id=zone_id, tenants=active_tenants(), apply=ns.apply)
    except RuntimeError as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1

    restart_required = False
    if ns.apply and plan.get("aud"):
        st, org = api("GET", f"/accounts/{account_id}/access/organizations")
        team_domain = ""
        if st == 200 and isinstance(org.get("result"), dict):
            team_domain = str(org["result"].get("auth_domain") or "")
        updates = {
            "SPMS_CF_ACCESS_ENABLED": "1",
            "SPMS_CF_ACCESS_JWT_VERIFY": "1",
            "SPMS_CF_ACCESS_AUD": str(plan["aud"]),
        }
        if team_domain:
            updates["SPMS_CF_ACCESS_TEAM_DOMAIN"] = team_domain
        restart_required = update_env_file(Path(ns.env_file), updates)
    print(json.dumps({"ok": True, "apply": ns.apply, "restart_required": restart_required, **plan}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
