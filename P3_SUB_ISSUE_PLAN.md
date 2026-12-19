# P3 Deep Dive — Multi-Tenancy Isolation (sub-issue of #152)

**Parent issue:** Michaelhehelmy/spms#152
**Priority:** P3 (execute after P2)
**Status:** Proposed
**Labels:** `enhancement`, `multi-tenancy`, `isolation`, `p3`

---

## 1. Summary

P3 covers cross-tenant data leakage risks: pricing rules/products/web_orders not filtered by tenant, slug/hostname alias collisions mapping different tenants to the same DB, tenant routing middleware failing open, slug failure falling back to default tenant data, and entitlements ignoring the tenant's actual plan (every tenant gets the mode default, plan restrictions unenforced, count errors treated as current=0).

**Acceptance criteria (from #152):**
- No service-level read/write of tenant-scoped data without a tenant filter.

---

## 2. All P3 findings + relevant files

| # | Finding | Severity | Key files (line refs) |
|---|---------|----------|----------------------|
| P3-1 | Pricing rules tenant-stamped on insert but never filtered on read/update/delete; cross-tenant rules apply in a shared DB. | Critical | `src/app_core/services/pricing.py:121-155,227-257` |
| P3-2 | No tenant filter on product list/read and web_order list/read. | Critical | `src/app_core/services/products.py:847-879`, `src/app_core/services/web_orders.py:342-375` |
| P3-3 | `a:b` and `a-b` map to the same tenant DB directory (`:` preserved vs `.` slugified). | High | `src/app_core/tenant.py:89-98` vs `src/app_core/paths.py:102-117` |
| P3-4 | Custom hostname validation accepts other tenants' hosts and platform domains; aliases win over slug routing. | High | `src/app_core/tenant.py:589-597`, `:277-281` |
| P3-5 | Tenant routing middleware fails open on exception. | Critical | `ui/web/server.py:376-410,415-449` |
| P3-6 | Tenant slug failure falls back to the default tenant's data dir. | High | `src/app_core/paths.py:112-117` |
| P3-7 | `check_limit` always calls `get_plan(mode)` with a mode string, so the tenant's `plan_name` is never used; every tenant gets the mode default plan. `check_feature` only reachable from `mode.feature_enabled` (tests only) → plan restrictions unenforced. Count errors treated as `current=0` ("allowed"). | High | `src/app_core/entitlements.py:113-129,261-262` |

---

## 3. Implementation plan

### P3-1 — Tenant-filtered pricing rules on read/update/delete
**Files:** `src/app_core/services/pricing.py:121-155,227-257`

Changes:
1. Add `tenant_id` (or `tenant_slug`) filter to all pricing rule read, update, and delete operations.
2. Ensure insert stamps the resolved tenant context; never allow a rule created for tenant A to be read/edited by tenant B.
3. Default to "no rules visible" when no tenant context is resolved (fail closed), not "all rules visible".

Verification:
- Test: tenant A cannot list/update/delete tenant B's pricing rules.
- Test: no tenant context → no rules returned.

Definition of done: pricing rules fully isolated by tenant.

### P3-2 — Tenant-filtered products and web orders
**Files:** `src/app_core/services/products.py:847-879`, `src/app_core/services/web_orders.py:342-375`

Changes:
1. Add tenant filter to product list/read (and write if applicable).
2. Add tenant filter to web_order list/read.
3. Fail closed when no tenant context.

Verification:
- Test: tenant A cannot see tenant B's products or web orders.

Definition of done: products and web orders isolated by tenant.

### P3-3 — Deterministic, collision-free tenant slug mapping
**Files:** `src/app_core/tenant.py:89-98`, `src/app_core/paths.py:102-117`

Changes:
1. Normalize slugs consistently (e.g., lowercase, replace `:` and `-` and `.` with a single delimiter, or reject ambiguous input).
2. Ensure `a:b` and `a-b` do not map to the same directory — either reject one or canonicalize both to distinct slugs.
3. Reject slugs that would collide with an existing tenant.

Verification:
- Test: `a:b` and `a-b` resolve to different (or both rejected) tenant dirs.
- Test: collision detection prevents duplicate provisioning.

Definition of done: no slug collisions mapping to the same DB.

### P3-4 — Strict custom hostname validation; aliases don't bypass slug routing
**Files:** `src/app_core/tenant.py:589-597`, `:277-281`

Changes:
1. Validate custom hostnames against the tenant's own registered hosts; reject other tenants' hosts and platform domains.
2. Make slug routing authoritative (or explicit precedence) so an alias cannot silently route to the wrong tenant.

Verification:
- Test: hostname belonging to tenant B rejected when resolving tenant A.
- Test: alias routing precedence explicit and tested.

Definition of done: hostnames and aliases cannot cross tenants.

### P3-5 — Tenant routing middleware fails closed, not open
**Files:** `ui/web/server.py:376-410,415-449`

Changes:
1. Remove exception-swallowing around tenant resolution; on resolution failure, reject the request (400/403/503) rather than falling through.
2. In strict mode (SPMS_STRICT_TENANT), never serve the default tenant's DB to a hosted request.

Verification:
- Test: middleware exception → request rejected, not served with default tenant data.

Definition of done: tenant routing never fails open.

### P3-6 — Slug failure does not fall back to default tenant data dir
**Files:** `src/app_core/paths.py:112-117`

Changes:
1. When tenant slug resolution fails, raise `TenantResolutionError` (or return None) instead of falling back to the default tenant's data dir.
2. Callers must handle the absence of a tenant explicitly.

Verification:
- Test: unresolvable slug → error, not default tenant data.

Definition of done: no silent default-tenant fallback.

### P3-7 — Entitlements use the tenant's actual plan; enforce limits/features
**Files:** `src/app_core/entitlements.py:113-129,261-262`

Changes:
1. `check_limit` should use the tenant's `plan_name` (or resolved plan), not always `get_plan(mode)` with a mode string.
2. Enforce plan restrictions (feature flags, limits) in production code paths, not only tests.
3. `check_feature` reachable beyond `mode.feature_enabled` tests.
4. Count errors must **not** be treated as `current=0` ("allowed"); treat errors as deny or fail closed.

Verification:
- Test: tenant on a limited plan is blocked beyond its limit.
- Test: feature disabled on tenant's plan → `check_feature` returns False.
- Test: entitlement count error → deny, not allow.

Definition of done: plan restrictions enforced per tenant; errors fail closed.

---

## 4. Verification / exit criteria for P3

| Criterion | How to verify |
|-----------|---------------|
| Pricing rules tenant-filtered | P3-1: tenant A can't see tenant B's rules |
| Products/web orders tenant-filtered | P3-2: cross-tenant read blocked |
| No slug collisions | P3-3: `a:b` and `a-b` distinct/rejected |
| Hostname validation strict | P3-4: other tenants' hosts rejected |
| Routing fails closed | P3-5: exception → request rejected |
| No default-tenant fallback | P3-6: unresolvable slug → error |
| Entitlements use tenant plan | P3-7: plan limits/features enforced; errors deny |

**Suggested test file:** `tests/test_p3_tenant_isolation.py` (extend `tests/test_tenant_isolation.py`).

---

## 5. How to create this sub-issue on GitHub

1. Go to https://github.com/Michaelhehelmy/spms/issues/152
2. Create a linked/sub-issue (or new issue referencing `#152`)
3. Copy the content above into the body
4. Add labels: `enhancement`, `multi-tenancy`, `isolation`, `p3`
5. Reference it back in #152 under the P3 section
