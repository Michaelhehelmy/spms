"""CSRF matrix: every mutating web route must reject a request without a token.

The centralized middleware in ``ui/web/server.py`` verifies CSRF for all
POST/PUT/PATCH/DELETE requests (except /health and /healthz, which are GET),
so with an *unlocked* session and no token every mutating route must answer
``400 Invalid CSRF token``.  The unlocked session is important: it removes the
unlock gate so it cannot mask a missing CSRF check.

Routes that cannot be exercised are classified explicitly in
``CSRF_EXEMPT`` with a reason -- nothing is skipped silently.
"""

from __future__ import annotations

import re

from tests.web.conftest import set_session


# (method, path) -> reason it is not exercised by the tokenless matrix.
# Empty today: every mutating route goes through the CSRF middleware.
CSRF_EXEMPT: dict[tuple[str, str], str] = {
    ("POST", "/api/paymob/webhook"): "Paymob unauthenticated webhook callback (HMAC-verified).",
    ("POST", "/api/paymob/webhook/payout"): "Paymob payout callback (HMAC-verified when a signature is supplied).",
}

# Routes allowed to answer something other than 400 for a tokenless request.
# Empty today: the CSRF middleware runs before auth/routing for every mutation.
CSRF_ALLOWED_NON_400: dict[tuple[str, str], tuple[int, str]] = {}

_MUTATING = ("POST", "PUT", "PATCH", "DELETE")

# Guard against a silently collapsed inventory (see the authz matrix).
_INVENTORY_SENTINELS = [
    ("GET", "/"),
    ("GET", "/files/{kind}/{name:path}"),
    ("POST", "/reservations/create"),
    ("POST", "/pos/cart/add"),
    ("POST", "/settings/save"),
]


def _iter_routes(routes):
    """Yield (route, path_format), unwrapping lazy included routers."""
    for route in routes:
        contexts = getattr(route, "effective_route_contexts", None)
        if callable(contexts):
            for ctx in contexts():
                yield getattr(ctx, "original_route", None), getattr(ctx, "path_format", None)
        else:
            yield route, None


def _full_inventory(route_inventory, web_app) -> list[tuple[str, str]]:
    found = set(route_inventory)
    for route, path_format in _iter_routes(web_app.routes):
        path = str(getattr(route, "path", "") or path_format or "")
        if not path.startswith("/"):
            continue
        for method in sorted(getattr(route, "methods", None) or []):
            if method in ("HEAD", "OPTIONS"):
                continue
            found.add((method, path))
    missing = [key for key in _INVENTORY_SENTINELS if key not in found]
    assert not missing, f"route inventory is incomplete (included routers not expanded): {missing}"
    return sorted(found)


def _concrete(path: str) -> str:
    return re.sub(r"\{([^}:]+)(?::[^}]+)?\}", "1", path)


def test_exemptions_are_documented_and_real(route_inventory, web_app):
    inventory = set(_full_inventory(route_inventory, web_app))
    for key, reason in CSRF_EXEMPT.items():
        assert key in inventory, f"CSRF_EXEMPT lists unknown route {key}"
        assert reason.strip(), f"CSRF_EXEMPT[{key}] needs a reason"
    for key in CSRF_ALLOWED_NON_400:
        assert key in inventory, f"CSRF_ALLOWED_NON_400 lists unknown route {key}"


def test_tokenless_mutations_are_rejected(client, route_inventory, web_app):
    # Unlocked session: the CSRF gate is the only thing left to reject us.
    set_session(client, unlocked=True)
    mutating = [(m, p) for m, p in _full_inventory(route_inventory, web_app) if m in _MUTATING]

    failures: list[str] = []
    for method, path in mutating:
        if (method, path) in CSRF_EXEMPT:
            continue
        response = client.request(method, _concrete(path))
        status = response.status_code
        detail = ""
        try:
            detail = str((response.json() or {}).get("detail") or "")
        except ValueError:  # non-JSON body
            detail = response.text[:120]
        allowed = CSRF_ALLOWED_NON_400.get((method, path))
        if allowed is not None:
            if status != allowed[0]:
                failures.append(f"{method} {path}: expected documented {allowed[0]}, got {status} ({detail})")
            continue
        if status != 400 or "csrf" not in detail.lower():
            failures.append(f"{method} {path}: expected 400 Invalid CSRF, got {status} ({detail})")
    assert not failures, "Tokenless mutating requests were not CSRF-rejected:\n  " + "\n  ".join(failures)


def test_valid_csrf_token_passes_middleware(client):
    token = set_session(client, unlocked=True)
    rejected = client.post("/pos/cart/clear", data={"csrf": "wrong-token"})
    assert rejected.status_code == 400
    assert "csrf" in rejected.text.lower()

    accepted = client.post("/pos/cart/clear", data={"csrf": token})
    assert accepted.status_code != 400, accepted.text
