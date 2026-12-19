# P7 Deep Dive — Tests, CI, Scripts, Deploy (sub-issue of #152)

**Parent issue:** Michaelhehelmy/spms#152
**Priority:** P7 (execute after P6)
**Status:** Proposed
**Labels:** `enhancement`, `testing`, `ci`, `deploy`, `p7`

---

## 1. Summary

P7 covers test/CI/scripts/deploy hygiene: `pytest -q` collection errors from duplicate module basenames, missing `tests/pytest.ini`, poor test quality (tautological asserts, 382 bare excepts, 3977 monkeypatches, order-dependent reloads, 194 `*cov*/*full100*` files), line-only coverage with no branch coverage and entry points excluded, 973 hard-coded `2026-..` dates (time bombs), E2E tests not skipped without Playwright, CI only Python 3.12 on Ubuntu despite `requires-python >= 3.10`, trivy/semgrep unable to fail the build, release workflows not gated on tests, requirements drift (missing PyJWT/Pillow), unsafe installers (`curl | sh`), the SQLite→Postgres migration script dropping constraints/FKs and mangling NUMERIC, non-atomic JSONL rewrites, Helm regenerating session secrets every upgrade, version drift, insecure cloud compose defaults, Terraform local state with Cloudflare token, placeholder RPM/deb secrets, RPM packaging the whole source tree.

**Acceptance criteria (from #152):**
- `pytest -q` (no import-mode flag) collects cleanly; coverage gate is branch-aware; CI runs at least 3.10/3.12 on Linux and 3.12 on Windows.

---

## 2. All P7 findings + relevant files

| # | Finding | Severity | Key files (line refs) |
|---|---------|----------|----------------------|
| P7-1 | Default `pytest -q` collection: 27 errors from duplicate module basenames (`tests/test_assistant.py` vs `tests/e2e/test_assistant.py`, same for guests/reservations) and 47 `from conftest import ...` imports. CI works only via `--import-mode=importlib`. | High | `ci.yml:68,77,87`, `tests/` layout |
| P7-2 | `RUN_TESTS=1` calls `pytest -c tests/pytest.ini`, which does not exist — option never runs tests. | High | `scripts/setup.sh:274`, `scripts/setup_windows.ps1:317` |
| P7-3 | Test quality: tautological asserts, assertion-free tests, 382 `except Exception: pass` in tests, 3977 monkeypatches, order-dependent `sys.modules` reloads, 194/400 files named `*cov*/*full100*`. | Medium | `tests/test_cov98_void_pos.py:6-17`, `tests/conftest.py`, `tests/` |
| P7-4 | Coverage: line-only 95% gate, empty `[tool.coverage.run]` (`pyproject.toml:134`), no branch coverage; entry points (`launcher.py`, `main.py`, `scripts/`) excluded. | High | `pyproject.toml:134` |
| P7-5 | Time bombs: 973 hard-coded `2026-..` dates; `tests/conftest.py:151` defaults `ci=2026-12-01` (already past) used by 299 call sites. | Medium | `tests/conftest.py:151`, `tests/` |
| P7-6 | E2E tests are not skipped when Playwright is absent, so `pytest tests` fails collection on a dev install. | High | `tests/e2e/`, `requirements/e2e-linux-cp312.txt` |
| P7-7 | CI: only Python 3.12 on Ubuntu despite `requires-python >= 3.10`; trivy/semgrep can never fail build (no `exit-code`/`--error`); release workflows not gated on tests; `authz or invariant` marker gate covers 3 files; full suite runs 3x with `--maxfail=20`. | High | `ci.yml:13-16` |
| P7-8 | Requirements drift: `requirements.txt` lacks `PyJWT` and `Pillow` (needed by `cloudflare.py:361`, `ui/web/routes/public_pages.py:520`). | Medium | `requirements.txt`, `cloudflare.py:361`, `public_pages.py:520` |
| P7-9 | Installers `curl | sh` / `irm | iex` without verification; `install.sh` re-downloads and executes `setup.sh` unverified; silent fallback from hash-pinned to unpinned pip. | High | `scripts/setup.sh`, `scripts/install.sh` |
| P7-10 | `scripts/migrate_sqlite_to_postgres.py:344-377` drops constraints/indexes/FKs and mangles NUMERIC defaults. | High | `scripts/migrate_sqlite_to_postgres.py:344-377` |
| P7-11 | `scripts/build_max_assistant_datasets.py:1313-1315` rewrites tracked JSONL files non-atomically. | Medium | `scripts/build_max_assistant_datasets.py:1313-1315` |
| P7-12 | Helm regenerates session secret on every upgrade (`templates/secret.yaml:10`, no checksum annotation); `serviceAccount` values dead config; version drift (pyproject 1.0.0 vs chart/rpm/deb 1.2.2); cloud compose ships `change-me-in-production` + Secure cookie over plain-HTTP Caddy; Terraform uses local state holding Cloudflare token; deb/rpm postinstall writes placeholder session secret; RPM packages whole source tree. | High | `deploy/` templates, `pyproject.toml` vs chart versions |

---

## 3. Implementation plan

### P7-1 — Fix `pytest -q` collection (no import-mode flag)
**Files:** `tests/` layout, `ci.yml:68,77,87`

Changes:
1. Rename or restructure duplicate module basenames so `test_assistant.py` in `tests/` and `tests/e2e/` don't collide (e.g., `tests/e2e/test_e2e_assistant.py`).
2. Fix `from conftest import ...` imports (47 of them) to use proper package-relative or pytest plugin imports.
3. Make plain `pytest -q` collect cleanly; keep `--import-mode=importlib` as optional.

Verification:
- Test: `pytest -q` collects with 0 errors.

Definition of done: default `pytest -q` works.

### P7-2 — Fix `RUN_TESTS=1` test invocation
**Files:** `scripts/setup.sh:274`, `scripts/setup_windows.ps1:317`

Changes:
1. Point `RUN_TESTS=1` at an existing config (or create `tests/pytest.ini`), e.g., `pytest -q` or `pytest --import-mode=importlib`.
2. Verify setup scripts actually run tests when `RUN_TESTS=1`.

Verification:
- Test: setup script with `RUN_TESTS=1` runs the suite.

Definition of done: `RUN_TESTS=1` runs tests.

### P7-3 — Improve test quality
**Files:** `tests/` broadly

Changes:
1. Remove tautological asserts (`assert True`, `... or True`).
2. Add real assertions to assertion-free tests (e.g., `test_cov98_void_pos.py:6-17`).
3. Reduce 382 bare `except Exception: pass` in tests; assert on expected exceptions.
4. Reduce 3977 monkeypatches; prefer real fixtures/doubles.
5. Eliminate order-dependent `sys.modules` reloads.
6. Consolidate/remove 194 `*cov*/*full100*` files.

Verification:
- Test: test suite has meaningful assertions; fewer monkeypatches/bare excepts.

Definition of done: tests assert real behavior, not tautologies.

### P7-4 — Branch-aware coverage gate
**Files:** `pyproject.toml:134`

Changes:
1. Enable branch coverage in `[tool.coverage.run]`.
2. Raise/keep gate but make it branch-aware.
3. Include entry points (`launcher.py`, `main.py`, `scripts/`) in coverage.

Verification:
- Test: coverage report includes branch %; entry points covered or explicitly excluded with justification.

Definition of done: branch-aware coverage gate.

### P7-5 — Remove time bombs (hard-coded 2026 dates)
**Files:** `tests/conftest.py:151`, `tests/` (973 dates)

Changes:
1. Replace `ci=2026-12-01` default with a dynamic/recent date or a relative offset.
2. Replace or parameterize the 973 hard-coded `2026-..` dates so tests don't expire.

Verification:
- Test: tests pass in 2027+ without date-related failures.

Definition of done: no expired date constants.

### P7-6 — Skip E2E tests without Playwright
**Files:** `tests/e2e/`

Changes:
1. Add `pytest.mark.skipif` for E2E tests when Playwright is not installed.
2. Ensure `pytest tests` (dev install) doesn't fail collection.

Verification:
- Test: `pytest tests` collects cleanly without Playwright.

Definition of done: E2E gracefully skipped.

### P7-7 — CI matrix and gates
**Files:** `ci.yml`

Changes:
1. Add Python 3.10 and 3.12 on Linux, plus 3.12 on Windows (match `requires-python >= 3.10`).
2. Make trivy and semgrep fail the build (`--error` / exit-code).
3. Gate release workflows on tests passing.
4. Expand the `authz or invariant` marker gate beyond 3 files, or justify.
5. Avoid running the full suite 3x with `--maxfail=20` (or justify).

Verification:
- Test: CI matrix builds; security scanners can fail builds.

Definition of done: multi-Python CI with failing security gates.

### P7-8 — Fix requirements drift
**Files:** `requirements.txt`

Changes:
1. Add `PyJWT` and `Pillow` to `requirements.txt` (they're in the hash-pinned lock but missing from the flat file).
2. Keep `requirements.txt` in sync with the lock file.

Verification:
- Test: `pip install -r requirements.txt` installs all imports used by the code.

Definition of done: requirements complete.

### P7-9 — Safe installers (no `curl | sh` without verification)
**Files:** `scripts/setup.sh`, `scripts/install.sh`

Changes:
1. Replace `curl | sh` / `irm | iex` with verified downloads (checksums/signatures).
2. `install.sh` should not re-download and execute `setup.sh` unverified.
3. Remove silent fallback from hash-pinned to unpinned pip.

Verification:
- Test: installer verifies checksums before executing.

Definition of done: installers verify integrity.

### P7-10 — Fix SQLite→Postgres migration script
**Files:** `scripts/migrate_sqlite_to_postgres.py:344-377`

Changes:
1. Preserve constraints, indexes, and FKs during migration.
2. Handle NUMERIC defaults correctly (do not mangle).
3. Test migration round-trip on a sample DB.

Verification:
- Test: migrated Postgres DB retains constraints/FKs/correct defaults.

Definition of done: migration is lossless.

### P7-11 — Atomic JSONL dataset rewrites
**Files:** `scripts/build_max_assistant_datasets.py:1313-1315`

Changes:
1. Write JSONL to a temp file then atomically rename (never rewrite tracked files in place non-atomically).

Verification:
- Test: dataset rewrite is atomic (no partial file on crash).

Definition of done: atomic JSONL writes.

### P7-12 — Deploy hardening
**Files:** `deploy/` templates, version files

Changes:
1. Helm: don't regenerate session secret on every upgrade; use checksum annotation or existing secret.
2. Remove dead `serviceAccount` config or use it.
3. Align versions: pyproject 1.0.0 vs chart/rpm/deb 1.2.2.
4. Cloud compose: replace `change-me-in-production`; don't use Secure cookie over plain-HTTP Caddy.
5. Terraform: remote state, don't store Cloudflare token in local state.
6. deb/rpm postinstall: generate real session secret, not placeholder.
7. RPM: don't package the whole source tree.

Verification:
- Test: Helm upgrade preserves session secret; versions aligned.

Definition of done: deploy artifacts secure and version-consistent.

---

## 4. Verification / exit criteria for P7

| Criterion | How to verify |
|-----------|---------------|
| `pytest -q` collects cleanly | P7-1: 0 collection errors |
| `RUN_TESTS=1` runs tests | P7-2: setup script executes suite |
| Meaningful test assertions | P7-3: fewer tautologies/bare-except/monkeypatches |
| Branch-aware coverage | P7-4: branch % in report; entry points included |
| No time bombs | P7-5: tests pass beyond 2026 |
| E2E skipped without Playwright | P7-6: `pytest tests` works dev install |
| Multi-Python CI | P7-7: 3.10/3.12 Linux + 3.12 Windows; security gates fail build |
| Complete requirements | P7-8: PyJWT, Pillow present |
| Verified installers | P7-9: checksums verified |
| Lossless DB migration | P7-10: constraints/FKs preserved |
| Atomic JSONL writes | P7-11: no partial files |
| Secure deploy | P7-12: secret preserved, versions aligned, no placeholders |

**Suggested test file:** `tests/test_p7_ci_scripts.py` (CI/script checks; plus coverage config).

---

## 5. How to create this sub-issue on GitHub

1. Go to https://github.com/Michaelhehelmy/spms/issues/152
2. Create a linked/sub-issue (or new issue referencing `#152`)
3. Copy the content above into the body
4. Add labels: `enhancement`, `testing`, `ci`, `deploy`, `p7`
5. Reference it back in #152 under the P7 section
