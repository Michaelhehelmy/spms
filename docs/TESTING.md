# Testing Guide

## Running

```bash
# Fast unit/web tests (no browser)
.venv/bin/python -m pytest tests -q --import-mode=importlib -m "not e2e and not perf"

# Everything (includes Playwright e2e)
.venv/bin/python -m pytest tests -q --import-mode=importlib

# Only security/invariant contracts
.venv/bin/python -m pytest tests -q -m "authz or invariant"
```

`--import-mode=importlib` is required (test module names repeat across
`tests/` and `tests/e2e/`).

## Layout & conventions

| Path | Content |
| --- | --- |
| `tests/conftest.py` | Core fixtures: `clean_db`, `unlocked`, `tenant_switch`, `two_tenants` |
| `tests/factories.py` | Thin factories over real services (`make_room`, `make_reservation`, `make_product`, `make_order`, …) |
| `tests/web/conftest.py` | `client`, `web_env`, `route_inventory` (drives authz/CSRF matrices) |
| `tests/e2e/` | Playwright browser stories (needs browsers installed) |
| `tests/property/` | Hypothesis property-based tests |
| `tests/perf/` | Budget tests (marked `perf`, not in the PR gate) |

Rules:

- Prefer real services over hand-written SQL fixtures.
- Every new web route must be classified in `tests/web/test_route_authz_matrix.py`
  and `tests/web/test_csrf_matrix.py`; the matrices fail on unclassified routes.
- Every mutating test must supply CSRF (`set_session(client)` returns a token).
- Use `clean_db` (it owns an isolated `MonkeyPatch`) and never call
  `monkeypatch.undo()` in tests that also use it.
- No behavioral test weakening: fix code or add a distinct regression test.

## Markers

`authz`, `invariant`, `postgres`, `storage`, `smtp`, `assistant_ml`, `perf`,
`e2e`, `slow`. Marker-gated tests skip (never silently pass) when the optional
dependency/service is unavailable.

## Flake policy

- A flaky test may be quarantined with `@pytest.mark.skip(reason=...)` for at
  most 14 days, and a tracking issue must be filed.
- Teardown must never fail a run (browser/server cleanup swallows close errors).
- Never retry inside the test; CI may retry the whole e2e job once.

## Coverage

CI enforces `--cov-fail-under=95` over `src/app_core` + `ui`. New modules must
ship with tests in the same change; raising the gate (97/branch) is tracked in
the test/CI plan.
