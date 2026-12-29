# Gates: E2E test implementation

OWNS: tests/e2e/**, docs/e2e-test-plan.md

Scope: Implement E2E tests for empty states, field validation, ordering, cross-tenant isolation.

- [ ] G1: Empty-state + ordering E2E test passes
  CHECK: env -u E2E_DEMO PM_WEB_SECRET_KEY=test-secret PYTHONPATH=src:tests .venv/bin/python -m pytest tests/e2e/test_e2e_data_entry_ordering.py -q
  EXPECT: passed

- [ ] G2: Field validation E2E test passes
  CHECK: env -u E2E_DEMO PM_WEB_SECRET_KEY=test-secret PYTHONPATH=src:tests .venv/bin/python -m pytest tests/e2e/test_e2e_field_validation.py -q
  EXPECT: passed

- [ ] G3: Empty states E2E test passes
  CHECK: env -u E2E_DEMO PM_WEB_SECRET_KEY=test-secret PYTHONPATH=src:tests .venv/bin/python -m pytest tests/e2e/test_e2e_empty_states.py -q
  EXPECT: passed

- [ ] G4: Cross-tenant isolation E2E test passes
  CHECK: env -u E2E_DEMO PM_WEB_SECRET_KEY=test-secret PYTHONPATH=src:tests .venv/bin/python -m pytest tests/e2e/test_e2e_cross_tenant.py -q
  EXPECT: passed

- [ ] G5: Form state preservation E2E test passes
  CHECK: env -u E2E_DEMO PM_WEB_SECRET_KEY=test-secret PYTHONPATH=src:tests .venv/bin/python -m pytest tests/e2e/test_e2e_form_preservation.py -q
  EXPECT: passed