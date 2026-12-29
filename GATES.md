# Gates: test_implementation.md full-coverage implementation

OWNS: src/**, ui/**, tests/**, pyproject.toml, test_implementation.md, GATES.md

Scope: Implement every requirement in test_implementation.md: add real tests for every currently missed executable line in src/app_core + ui, remove coverage omission, preserve existing tests and app behavior, reach 100% combined coverage with full verification.

- [ ] G1: Full combined verification reaches 100% coverage
  CHECK: env -u E2E_DEMO PM_WEB_SECRET_KEY=test-secret PYTHONPATH=src:tests .venv/bin/python -m pytest tests tests/e2e -W error --import-mode=importlib --cov=src/app_core --cov=ui --cov-report=term-missing --cov-report=xml:coverage.xml --cov-fail-under=100 -q && echo FULL100_OK
  EXPECT: FULL100_OK
  EVIDENCE: pending

- [ ] G2: No test skipping, coverage exclusions, weakening, generated data, or secrets
  CHECK: node scripts/verify-no-skipping.mjs && git diff --check && echo NO_SKIPPING_CLEAN
  EXPECT: NO_SKIPPING_CLEAN
  EVIDENCE: pending

- [ ] G3: Ruff lint passes
  CHECK: .venv/bin/python -m ruff check . && echo RUFF_OK
  EXPECT: RUFF_OK
  EVIDENCE: pending

- [ ] G4: No external payment gateway and cloud hardening checks pass
  CHECK: node scripts/verify-no-payment-gateway.mjs && node scripts/verify-cloud-hardening.mjs
  EXPECT: CLOUD_HARDENING_OK
  EVIDENCE: pending

- [ ] G5: Coverage `omit` for intent_training removed; intent_training measured
  CHECK: node -e "const fs=require('fs');const t=fs.readFileSync('pyproject.toml','utf8');if(/omit\s*=/.test(t)){process.exit(1)}if(/pragma[ :]no cover/.test(t)){process.exit(1)}console.log('NO_COVERAGE_OMISSIONS')"
  EXPECT: NO_COVERAGE_OMISSIONS
  EVIDENCE: pending

- [ ] G6: Repository status checked; no generated artifacts, no oracle.key tracked, oracle.key local chmod 600 if present
  CHECK: test "$(git ls-files oracle.key | wc -l)" = "0" && test "$(git status --short | grep -E 'coverage\.xml|\.coverage|data/assistant_nlu/feedback\.jsonl' | wc -l)" = "0" && echo STATUS_CLEAN
  EXPECT: STATUS_CLEAN
  EVIDENCE: pending

- [ ] G7: Final report re-measures coverage; met + unmet + abandoned reconciles; nothing missed
  CHECK: node -e "const fs=require('fs');const t=fs.readFileSync('coverage.xml','utf8');const c=t.match(/lines-covered=\"(\d+)\"/);const v=t.match(/lines-valid=\"(\d+)\"/);if(!c||!v||c[1]!==v[1]){console.error('covered',c&&c[1],'valid',v&&v[1]);process.exit(1)}console.log('FINAL_REMEASURE_FULL100',c[1],v[1])"
  EXPECT: FINAL_REMEASURE_FULL100
  EVIDENCE: pending
