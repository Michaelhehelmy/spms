# P8 Deep Dive — Documentation Drift (sub-issue of #152)

**Parent issue:** Michaelhehelmy/spms#152
**Priority:** P8 (execute last)
**Status:** Proposed
**Labels:** `enhancement`, `documentation`, `p8`

---

## 1. Summary

P8 covers documentation that no longer matches the code: README/assistant.md claim a read-only assistant while a full write proposal/execute path is wired (and chat writes usage counters, policy audit, memory and interaction logs); `docs/web_authz_matrix.md` omits whole mutating route groups; `jobs.py` comments are stale vs `db.py` (claims no `available_at`/`lease_expires_at` but those columns exist); `CONTRIBUTING.md` references a non-existent `[web]` extra.

**Acceptance criteria (from #152):**
- Documentation matches implemented behavior (assistant write path, authz matrix, jobs schema, contributing extras).

---

## 2. All P8 findings + relevant files

| # | Finding | Severity | Key files (line refs) |
|---|---------|----------|----------------------|
| P8-1 | `assistant.md` / README claim a read-only assistant while a full write proposal/execute path is wired in, and chat writes usage counters, policy audit, memory and interaction logs. | High | `assistant.md`, `README.md`, `src/app_core/assistant/` |
| P8-2 | `docs/web_authz_matrix.md` omits whole mutating route groups (orders, housekeeping, support, saas, approvals, vouchers, users, MFA, reservation groups, discounts/packages/services, `/pos/scan-add`, public checkout). | High | `docs/web_authz_matrix.md` |
| P8-3 | `jobs.py` comments claim the schema has no `available_at`/`lease_expires_at`, but `db.py:2235-2259` adds exactly those columns. | Medium | `src/app_core/jobs.py`, `src/app_core/db.py:2235-2259` |
| P8-4 | `CONTRIBUTING.md` references a non-existent `[web]` extra. | Low | `CONTRIBUTING.md`, `pyproject.toml` |

---

## 3. Implementation plan

### P8-1 — Update README/assistant.md to reflect write-capable assistant
**Files:** `assistant.md`, `README.md`

Changes:
1. Correct the claim: the assistant is **not** read-only — document the write proposal/execute path, confirmation requirements, idempotency keys, and which actions are mutating.
2. Document that chat writes usage counters, policy audit entries, memory, and interaction logs.
3. Add a security model section (proofs, unlock requirement, read vs write classification).

Verification:
- Review: docs match actual assistant capabilities.

Definition of done: assistant docs truthful about write path.

### P8-2 — Expand web authz matrix to all mutating routes
**Files:** `docs/web_authz_matrix.md`

Changes:
1. Add missing route groups: orders, housekeeping, support, saas, approvals, vouchers, users, MFA, reservation groups, discounts/packages/services, `/pos/scan-add`, public checkout.
2. For each: method, path, required auth/unlock level, tenant scope.

Verification:
- Review: matrix covers all mutating routes from `ui/web/routes/`.

Definition of done: complete authz matrix.

### P8-3 — Fix `jobs.py` schema comments
**Files:** `src/app_core/jobs.py`, `src/app_core/db.py:2235-2259`

Changes:
1. Update `jobs.py` comments to reflect that `available_at` and `lease_expires_at` (or equivalent lease columns) exist in `db.py`.
2. Align comments with the actual claim/lease schema.

Verification:
- Review: comments match `db.py` schema.

Definition of done: jobs docs accurate.

### P8-4 — Fix `CONTRIBUTING.md` extras reference
**Files:** `CONTRIBUTING.md`, `pyproject.toml`

Changes:
1. Remove or correct the `[web]` extra reference; point to the real extras defined in `pyproject.toml` (or `[project.optional-dependencies]`).

Verification:
- Review: documented extras exist in `pyproject.toml`.

Definition of done: contributing docs accurate.

---

## 4. Verification / exit criteria for P8

| Criterion | How to verify |
|-----------|---------------|
| Assistant docs truthful | P8-1: write path documented |
| Complete authz matrix | P8-2: all mutating routes listed |
| jobs comments match schema | P8-3: `available_at`/`lease_expires_at` documented |
| Contributing extras correct | P8-4: extras match `pyproject.toml` |

**Suggested test:** docs review (no code test); optionally a CI lint that checks key claims.

---

## 5. How to create this sub-issue on GitHub

1. Go to https://github.com/Michaelhehelmy/spms/issues/152
2. Create a linked/sub-issue (or new issue referencing `#152`)
3. Copy the content above into the body
4. Add labels: `enhancement`, `documentation`, `p8`
5. Reference it back in #152 under the P8 section
