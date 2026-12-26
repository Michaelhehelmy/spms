from __future__ import annotations

from starlette.requests import Request

import pytest

from app_core import mode
from tests.web.conftest import set_session
from ui.web import deps

ROLES = ("admin", "owner", "manager", "staff", "front_desk", "accounting")
EDITIONS = ("local", "hosted")

ROUTES = (
    ("POST", "/spms/accounting/expense", "permission"),
    ("POST", "/spms/settings/save", "permission"),
    ("GET", "/spms/assistant/models/catalog", "capability"),
)

PERMISSIONS = {
    "/spms/accounting/expense": "accounting.manage",
    "/spms/settings/save": "settings.manage",
}


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("edition", EDITIONS)
@pytest.mark.parametrize("method,path,kind", ROUTES)
def test_capability_matrix_disallowed_returns_403_or_404(
    client, web_env, monkeypatch, role, edition, method, path, kind
):
    monkeypatch.setenv(mode.SPMS_EDITION_ENV, edition)
    monkeypatch.setenv("PM_WEB_AUTH_MODE", "strict")
    monkeypatch.delenv("SPMS_REQUIRE_UNLOCK_FOR_APP", raising=False)

    token = set_session(
        client,
        unlocked=True,
        extra={"auth_user": {"id": 1, "username": role, "role": role}},
    )

    disallowed = False
    if kind == "capability":
        if edition == "hosted":
            disallowed = True
    elif kind == "permission":
        cookie = client.cookies.get(deps.SESSION_COOKIE)
        scope = {
            "type": "http",
            "method": method,
            "path": path,
            "headers": [(b"cookie", f"{deps.SESSION_COOKIE}={cookie}".encode())],
            "query_string": b"",
        }
        req = Request(scope)
        perm = PERMISSIONS[path]
        if not deps.has_permission(req, perm):
            disallowed = True

    if not disallowed:
        return

    headers = {"Accept": "application/json", "X-CSRF-Token": token}
    if method == "GET":
        response = client.request(method, path, headers=headers)
    else:
        response = client.request(method, path, data={"csrf": token}, headers=headers)

    assert response.status_code in (403, 404), (
        f"role={role} edition={edition} {method} {path}: "
        f"expected 403/404 for disallowed, got {response.status_code} {response.text[:200]}"
    )
