# Test implementation plan — full 100% line coverage

## Goal

Add **real tests**, not coverage padding, to cover **every executable line** in `src/app_core` + `ui`, reaching **100%** total coverage, while preserving all existing tests and app behavior. This plan exceeds current `G1` `--cov-fail-under=95`, but targets the user's **100%**.

No coverage-suppression pragmas, no `coverage.omit`, no exclusion rules, no security-lint suppression markers, no test removal, no test weakening, no CI failure bypass, no shell fallback shortcuts.
Python **3.12**. Full verification must run **`tests` + `tests/e2e`** with **`--cov=src/app_core --cov=ui --cov-report=term-missing --cov-report=xml:coverage.xml --cov-fail-under=100`**, `-W error`, `--import-mode=importlib`, `PM_WEB_SECRET_KEY=test-secret`, `PYTHONPATH=src`, no `E2E_DEMO` for normal testing. `CI_COVERAGE_95_OK` is current repo gate; a separate `CI_COVERAGE_100_OK` is not implemented. `G1` currently requires only 95; **this document is a full-coverage plan, not proof.**

## Measured baseline

- Source: `/tmp/opencode/coverage-combined5.xml`, generated after full `tests` + E2E on `main @ 124506c`; local `main @ 5151d14` has E2E setup change only afterward.
- `lines-covered=22258`, `lines-valid=24551`, `missed=2293`, total `90.6603%`.
- **For current repo `G1` 95%:** `+1066` lines.
- **For requested full 100%:** `+2293` lines.
- Current `pyproject.toml` has `[tool.coverage.run] omit = ["src/app_core/assistant/intent_training/*"]`. **Remove `omit`** and add real tests; `omit` would conflict with full 100. If 100 only means currently measured lines, note explicitly that `intent_training` was omitted; no silent exclusions.
- Source files in `src/app_core.assistant.intent_training` are currently unmeasured because of `coverage.omit`; include them after removing `omit`.
- E2E-only process-server coverage instrumentation must be checked: current E2E `page` server subprocesses may not write coverage unless `COVERAGE_PROCESS_START` + `coverage run`/sitecustomize; unit-only coverage alone can't prove app lines exercised only in E2E. Current combined run uses pytest-cov on test process + app in-process tests + E2E separate servers not proven instrumented.

## Test strategy per module type

1. **Pure helpers:** success + failure + boundary + invalid type + empty + max + min + unicode + `None`; assert exact result.
2. **Validation:** invalid + valid + missing + malformed + `bool`/`int`/`float`/`str` confusion + whitespace + `NaN` + inf + negative + zero + too long + NUL + traversal + injection + unknown keys + conflicting aliases.
3. **Exceptions:** monkeypatch called function to raise `RuntimeError`, `ValueError`, `sqlite3.OperationalError`, `OSError`, `TypeError`, `json.JSONDecodeError`, `HTTPException`; assert fallback + no leak + no mutation + log sanitization.
4. **SQLite:** `clean_db`; insert real minimal rows + FK parents; inspect `SELECT`, rowcount, inserted fields, `audit_log`, ledger, inventory, payments, reservations, POS, housekeeping; test rollback on exception; test `UNIQUE`; test `NULL`; test `WHERE`; test ordering + pagination + `LIMIT`.
5. **Safe transactions:** `_post`, `_reverse`, `_record_payment_tx`, `_record_refund_tx`, `_add_pos_item_tx`, `_void_pos_item_inner`, reservation, POS, walk-in; assert balanced ledger + `VOID_` + `reverses_id` + inventory restoration + no double restore + payment types + refunds + voids + invoices + shift + idempotency + rollback.
6. **Web routes:** FastAPI `TestClient`; `clean_db`; CSRF; unlock; RBAC; permissions; flash; redirect `safe_local_path`; query/form/json; `GET`/`POST`; invalid `Content-Type`; `HTTPException`; demo mode; cloudflare access; tenant; canonical `execute_action` called once with canonical args; assert response + session + side effects + safe error + no silent write.
7. **Assistant:** Smart OFF default; read-only; explicit confirm; `policy`; `prechecks`; `required_proofs`; `payload_hash`; `idempotency`; `pending_action`; `created_at`; `expires_at`; `actor`; `session_id`; `source`; `resolved`; `preview`; `audit`; canonical action; invalid/denied/write actions; no invented data; no silent writes; no duplicate; no retry `TypeError`; no external provider.
8. **Model ops:** catalog; eval; checksum; verified; `allowed hosts`; safe filenames; safe URLs; no invented SRI; explicit operator action; no silent downloads; no raw PII; temporary download cleanup; `os.replace`; `os.chmod`; catalog persistence.
9. **Printing:** safe `_validate_print_target`, `_validate_print_filepath`, `_safe_export_filename`, `_print_text_label`, `_print_raw_socket`, `_print_raw`, `print_to_printer`, `_select_batches_for_sale`; in-memory/fake socket/print; no real printing; no unsafe printer; no file escape; no `file:`; no credentials; no `nosec` shortcuts.
10. **Reports:** P&L, cash flow, VAT, payments, occupancy, daily, housekeeping, reservation groups, packages, shifts, night audit, front desk, `_range_where`, `_net_types`, `_ledger_scalar`, `_reservation_charge*`; empty + seeded + voided + reversed + refund + POS + service + discount + payment type + date range + ordering.
11. **Seeds:** `_seed_defaults`, `import_seed_config`, `_parse_inventory_seed_csv`, `_collect_seed_config_data`, `export_seed_config`, `export_inventory_seed_csv`, `apply_demo_data_preset`, `list_demo_data_presets`, `export_analytics_preset`, `apply_package...`; minimal valid CSV/JSON; invalid row; empty; `None` key; extra fields; duplicate; FK; `UNIQUE`; real seeded inventory; no user data touched.

## Execution order

1. Re-measure `main`, restore generated `data/assistant_nlu/feedback.jsonl`, remove coverage `omit`, run `ruff`, `git diff --check`, `verify-no-skipping`, `verify-no-payment-gateway`, `node verify-cloud-hardening`.
2. Add tests per file starting `_monolith`, `web/routes/assistant`, `assistant/actions`, `commands`, `assistant/runtime`, `web/routes/settings_branding`, `action_registry`, `assistant/formatting`, `web/server`, `mcp_server`, `assistant/model_ops`, `assistant/engine`, `assistant/training`, `web/deps`, `storage`, `demo`, `cloudflare`, etc.
3. Batch per function; run focused test; append coverage; inspect `term-missing`; iterate. 
4. Run full combined `tests` + E2E with coverage `--cov-fail-under=100`.
5. Check `git status`, no generated data, no secrets (`oracle.key`, `.unlazy`, `.agents`, `skills-lock` untracked if required; `oracle.key` local only chmod 600). `G1`, `G6`, `G7`, `CI`, `E2E` separate scans. `G6 open_total=0`, `CI_COVERAGE_95_OK`, full-100 token if implemented; `oracle` readiness; only `main` after merge + scan-zero; don't delete unmerged backup/dependabot; don't print `oracle.key`.

---

# Missed lines per measured file

Each `Ln` entry lists an uncovered executable source line, source, recommended real test. Grouped by enclosing function. `100%` requires every line in each `0`/partial file; fully covered files are in appendix. Uncovered lines are from baseline `hits="0"`. No invented claims.


## `src/app_core/action_registry.py`

- Covered `385/482`; missed **97**; `79.88%`.

### `resolve_callable` — missed `3`
- Function/source range: `132-141`.
- Uncovered lines: `134`, `136`, `139`.
- What to test:
  - Branch matrix for `if ref is None:`; `if callable(ref):`; `if not module_name or not attr:`.
  - Return value/shape for `return None`; `return ref`; `return None`; `return getattr(module, attr, None)`.
  - Missed-line implementation checklist:
    - `L134` `return None` → Reach this return; assert exact value/fields + boundary.
    - `L136` `return ref` → Reach this return; assert exact value/fields + boundary.
    - `L139` `return None` → Reach this return; assert exact value/fields + boundary.

### `executor_keys` — missed `1`
- Function/source range: `841-842`.
- Uncovered lines: `842`.
- What to test:
  - Return value/shape for `return [s.execute_type for s in CANONICAL_WRITES.values() if s.execute_type]`.
  - Missed-line implementation checklist:
    - `L842` `return [s.execute_type for s in CANONICAL_WRITES.values() if s.execute_type]` → Reach this return; assert exact value/fields + boundary.

### `workflow_phase` — missed `1`
- Function/source range: `882-887`.
- Uncovered lines: `887`.
- What to test:
  - Branch matrix for `for prefix in _WORKFLOW_PHASES:`; `if at.startswith(prefix + "_"):`.
  - Return value/shape for `return prefix`; `return ""`.
  - Missed-line implementation checklist:
    - `L887` `return ""` → Reach this return; assert exact value/fields + boundary.

### `normalize_aliases` — missed `1`
- Function/source range: `925-929`.
- Uncovered lines: `928`.
- What to test:
  - Branch matrix for `if inp is None or inp.normalize_aliases is None:`.
  - Return value/shape for `return ()`; `return tuple(inp.normalize_aliases)`.
  - Missed-line implementation checklist:
    - `L928` `return ()` → Reach this return; assert exact value/fields + boundary.

### `input_default` — missed `1`
- Function/source range: `932-936`.
- Uncovered lines: `936`.
- What to test:
  - Branch matrix for `if inp is not None and inp.has_default:`.
  - Return value/shape for `return inp.default`; `return default`.
  - Missed-line implementation checklist:
    - `L936` `return default` → Reach this return; assert exact value/fields + boundary.

### `_float_checked` — missed `1`
- Function/source range: `944-947`.
- Uncovered lines: `947`.
- What to test:
  - Branch matrix for `if isinstance(value, (str, Buffer, SupportsFloat, SupportsIndex)):`.
  - Return value/shape for `return float(value)`.
  - Missed-line implementation checklist:
    - `L947` `raise TypeError(f"Unsupported float conversion source: {type(value).__name__}")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `_is_integer_input` — missed `11`
- Function/source range: `950-964`.
- Uncovered lines: `952`, `955-964`.
- What to test:
  - Branch matrix for `if isinstance(value, bool):`; `if isinstance(value, int):`; `if isinstance(value, float):`; `if isinstance(value, str):`.
  - Exception fallback for `except (ValueError, OverflowError):`.
  - Return value/shape for `return False`; `return True`; `return value.is_integer()`; `return False`; `return bool(digits) and digits.isdigit()`.
  - Missed-line implementation checklist:
    - `L952` `return False` → Reach this return; assert exact value/fields + boundary.
    - `L955` `if isinstance(value, float):` → Test condition true + false; assert branch output/side effect.
    - `L956` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L957` `return value.is_integer()` → Reach this return; assert exact value/fields + boundary.
    - `L958` `except (ValueError, OverflowError):` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L959` `return False` → Reach this return; assert exact value/fields + boundary.
    - `L960` `if isinstance(value, str):` → Test condition true + false; assert branch output/side effect.
    - `L961` `s = value.strip()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L962` `digits = s[1:] if s.startswith(("+", "-")) and len(s) > 1 else s` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L963` `return bool(digits) and digits.isdigit()` → Reach this return; assert exact value/fields + boundary.
    - `L964` `return False` → Reach this return; assert exact value/fields + boundary.

### `_input_applies` — missed `3`
- Function/source range: `967-980`.
- Uncovered lines: `970`, `972`, `978`.
- What to test:
  - Branch matrix for `if restriction is None:`; `if not restriction:`; `if not at or at == canonical:`.
  - Return value/shape for `return True`; `return True`; `return at in restriction or phase in restriction or canonical in restriction`.
  - Missed-line implementation checklist:
    - `L970` `restriction = inp.applies_to` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L972` `return True` → Reach this return; assert exact value/fields + boundary.
    - `L978` `return True` → Reach this return; assert exact value/fields + boundary.

### `_json_schema_for_input` — missed `7`
- Function/source range: `983-1047`.
- Uncovered lines: `1006`, `1010`, `1012`, `1014`, `1016`, `1018`, `1026`.
- What to test:
  - Branch matrix for `if inp.schema_type:`; `if inp.description:`; `if inp.has_default:`; `if validation:`; `if "minimum" in validation:`; `if "maximum" in validation:`; `if "exclusive_minimum" in validation:`; `if "exclusiveMinimum" in validation:`.
  - Return value/shape for `return schema`.
  - Missed-line implementation checklist:
    - `L1006` `schema["maximum"] = validation["maximum"]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1010` `schema["exclusiveMinimum"] = validation["exclusiveMinimum"]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1012` `schema["minLength"] = validation["minLength"]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1014` `schema["maxLength"] = validation["maxLength"]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1016` `schema["minItems"] = validation["minItems"]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1018` `schema["maxItems"] = validation["maxItems"]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1026` `schema[passthrough] = validation[passthrough]` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `assistant_schema` — missed `1`
- Function/source range: `1050-1076`.
- Uncovered lines: `1061`.
- What to test:
  - Branch matrix for `if spec is None:`; `if isinstance(phase, Mapping) and phase.get("required_slots"):`.
  - Return value/shape for `return None`; `return {`.
  - Missed-line implementation checklist:
    - `L1061` `return None` → Reach this return; assert exact value/fields + boundary.

### `_workflow_for_phase` — missed `4`
- Function/source range: `1089-1103`.
- Uncovered lines: `1094`, `1101-1103`.
- What to test:
  - Branch matrix for `if spec is None:`; `if workflow_phase(at) == phase:`; `if phase == "preview":`; `if phase == "execute":`; `if phase == "propose":`.
  - Return value/shape for `return ""`; `return at`; `return spec.preview_type`; `return spec.execute_type`; `return spec.proposal_type`.
  - Missed-line implementation checklist:
    - `L1094` `return ""` → Reach this return; assert exact value/fields + boundary.
    - `L1101` `if phase == "propose":` → Test condition true + false; assert branch output/side effect.
    - `L1102` `return spec.proposal_type` → Reach this return; assert exact value/fields + boundary.
    - `L1103` `return ""` → Reach this return; assert exact value/fields + boundary.

### `proposal_schema` — missed `2`
- Function/source range: `1118-1121`.
- Uncovered lines: `1120-1121`.
- What to test:
  - Return value/shape for `return assistant_schema(workflow) if workflow else None`.
  - Missed-line implementation checklist:
    - `L1120` `workflow = _workflow_for_phase(action_type, "propose")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1121` `return assistant_schema(workflow) if workflow else None` → Reach this return; assert exact value/fields + boundary.

### `preview_schemas` — missed `1`
- Function/source range: `1124-1133`.
- Uncovered lines: `1129`.
- What to test:
  - Branch matrix for `for spec in CANONICAL_WRITES.values():`; `if not spec.preview_type:`; `if schema is not None:`.
  - Return value/shape for `return out`.
  - Missed-line implementation checklist:
    - `L1129` `continue` → Include item that triggers skip + valid item; assert only valid side effect.

### `execution_schemas` — missed `1`
- Function/source range: `1136-1145`.
- Uncovered lines: `1141`.
- What to test:
  - Branch matrix for `for spec in CANONICAL_WRITES.values():`; `if not spec.execute_type:`; `if schema is not None:`.
  - Return value/shape for `return out`.
  - Missed-line implementation checklist:
    - `L1141` `continue` → Include item that triggers skip + valid item; assert only valid side effect.

### `proposal_schemas` — missed `1`
- Function/source range: `1148-1157`.
- Uncovered lines: `1153`.
- What to test:
  - Branch matrix for `for spec in CANONICAL_WRITES.values():`; `if not spec.proposal_type:`; `if schema is not None:`.
  - Return value/shape for `return out`.
  - Missed-line implementation checklist:
    - `L1153` `continue` → Include item that triggers skip + valid item; assert only valid side effect.

### `resolve_resolved_path` — missed `1`
- Function/source range: `1186-1196`.
- Uncovered lines: `1189`.
- What to test:
  - Branch matrix for `if not isinstance(resolved, Mapping):`; `for part in str(dotted).split("."):`; `if isinstance(cur, Mapping) and part in cur:`.
  - Return value/shape for `return None`; `return None`; `return cur`.
  - Missed-line implementation checklist:
    - `L1189` `return None` → Reach this return; assert exact value/fields + boundary.

### `pick_input` — missed `1`
- Function/source range: `1199-1206`.
- Uncovered lines: `1202`.
- What to test:
  - Branch matrix for `if not isinstance(raw, Mapping):`; `for key in source_keys(action_type, name):`; `if key in raw and raw[key] is not None:`.
  - Return value/shape for `return default`; `return raw[key]`; `return default`.
  - Missed-line implementation checklist:
    - `L1202` `return default` → Reach this return; assert exact value/fields + boundary.

### `validate_action_inputs` — missed `46`
- Function/source range: `1209-1312`.
- Uncovered lines: `1224`, `1241-1242`, `1244-1246`, `1248-1250`, `1252-1254`, `1257-1258`, `1261-1265`, `1268-1269`, `1272-1277`, `1281-1282`, `1285-1287`, `1289-1291`, `1293-1294`, `1296-1299`, `1304-1305`, `1307`, `1309`, `1311`.
- What to test:
  - Branch matrix for `if spec is None or not spec.inputs:`; `for inp in spec.inputs:`; `if not _input_applies(inp, at, "applies_to"):`; `if value is None or value == "":`; `elif inp.schema_type == "string":`; `if inp.required and not present:`; `if not present:`; `if st == "string":`.
  - Exception fallback for `except OverflowError:`; `except (TypeError, ValueError):`; `except OverflowError:`; `except (TypeError, ValueError):`; `except (TypeError, ValueError, OverflowError):`.
  - Return value/shape for `return []`; `return errors`.
  - Missed-line implementation checklist:
    - `L1224` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L1241` `errors.append(f"{inp.name} must be a string")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1242` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L1244` `if not isinstance(value, bool):` → Test condition true + false; assert branch output/side effect.
    - `L1245` `errors.append(f"{inp.name} must be a boolean")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1246` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L1248` `if not isinstance(value, (list, tuple)):` → Test condition true + false; assert branch output/side effect.
    - `L1249` `errors.append(f"{inp.name} must be an array")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1250` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L1252` `if not isinstance(value, Mapping):` → Test condition true + false; assert branch output/side effect.
    - `L1253` `errors.append(f"{inp.name} must be an object")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1254` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L1257` `errors.append(f"{inp.name} must be an integer")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1258` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L1261` `except OverflowError:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1262` `errors.append(f"{inp.name} must be finite")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1263` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L1264` `except (TypeError, ValueError):` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1265` `numeric = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1268` `errors.append(f"{inp.name} must be numeric")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1269` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L1272` `except OverflowError:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1273` `errors.append(f"{inp.name} must be finite")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1274` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L1275` `except (TypeError, ValueError):` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1276` `errors.append(f"{inp.name} must be numeric")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1277` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L1281` `errors.append(f"{inp.name} must be finite")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1282` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L1285` `if not isinstance(value, (list, tuple)) or len(value) == 0:` → Test condition true + false; assert branch output/side effect.
    - `L1286` `errors.append(f"{inp.name} is required")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1287` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L1289` `if not isinstance(value, Mapping) or len(value) == 0:` → Test condition true + false; assert branch output/side effect.
    - `L1290` `errors.append(f"{inp.name} is required")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1291` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L1293` `errors.append(f"{inp.name} is required")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1294` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L1296` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1297` `numeric = _float_checked(value)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1298` `except (TypeError, ValueError, OverflowError):` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1299` `numeric = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1304` `errors.append(f"{inp.name} must be finite")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1305` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L1307` `errors.append(f"{inp.name} must be >= {inp.validation['minimum']}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1309` `errors.append(f"{inp.name} must be > {inp.validation['exclusive_minimum']}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1311` `errors.append(f"{inp.name} must be <= {inp.validation['maximum']}")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `has` — missed `1`
- Function/source range: `1456-1457`.
- Uncovered lines: `1457`.
- What to test:
  - Return value/shape for `return str(name or "").strip() in self._specs`.
  - Missed-line implementation checklist:
    - `L1457` `return str(name or "").strip() in self._specs` → Reach this return; assert exact value/fields + boundary.

### `names` — missed `1`
- Function/source range: `1459-1460`.
- Uncovered lines: `1460`.
- What to test:
  - Return value/shape for `return sorted(self._specs)`.
  - Missed-line implementation checklist:
    - `L1460` `return sorted(self._specs)` → Reach this return; assert exact value/fields + boundary.

### `where` — missed `8`
- Function/source range: `1465-1475`.
- Uncovered lines: `1468-1475`.
- What to test:
  - Branch matrix for `if kind is not None:`; `if read_only is not None:`; `if mcp_exposed is not None:`.
  - Return value/shape for `return out`.
  - Missed-line implementation checklist:
    - `L1468` `out = self.all()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1469` `if kind is not None:` → Test condition true + false; assert branch output/side effect.
    - `L1470` `out = [s for s in out if s.kind == kind]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1471` `if read_only is not None:` → Test condition true + false; assert branch output/side effect.
    - `L1472` `out = [s for s in out if s.read_only == read_only]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1473` `if mcp_exposed is not None:` → Test condition true + false; assert branch output/side effect.
    - `L1474` `out = [s for s in out if s.mcp_exposed == mcp_exposed]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1475` `return out` → Reach this return; assert exact value/fields + boundary.
## `src/app_core/assistant/action_validation.py`

- Covered `810/846`; missed **36**; `95.74%`.

### `_row_to_dict` — missed `1`
- Function/source range: `76-86`.
- Uncovered lines: `85`.
- What to test:
  - Branch matrix for `if row is None:`; `if hasattr(row, "keys"):`; `if isinstance(row, dict):`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return None`; `return {k: row[k] for k in row.keys()}`; `return dict(row)`; `return row`.
  - Missed-line implementation checklist:
    - `L85` `return dict(row)` → Reach this return; assert exact value/fields + boundary.

### `_int_or_none` — missed `2`
- Function/source range: `98-110`.
- Uncovered lines: `105`, `110`.
- What to test:
  - Branch matrix for `if v is None or v == "" or isinstance(v, bool):`; `if isinstance(v, int):`; `if isinstance(v, float):`; `if isinstance(v, str):`.
  - Return value/shape for `return None`; `return v`; `return int(v) if v.is_integer() else None`; `return int(s) if digits.isdigit() else None`; `return None`.
  - Missed-line implementation checklist:
    - `L105` `return int(v) if v.is_integer() else None` → Reach this return; assert exact value/fields + boundary.
    - `L110` `return None` → Reach this return; assert exact value/fields + boundary.

### `_keys` — missed `2`
- Function/source range: `136-142`.
- Uncovered lines: `140-141`.
- What to test:
  - Branch matrix for `for k in extra:`; `if k not in keys:`.
  - Return value/shape for `return tuple(keys)`.
  - Missed-line implementation checklist:
    - `L140` `if k not in keys:` → Test condition true + false; assert branch output/side effect.
    - `L141` `keys.append(k)` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_match_inventory_candidate` — missed `3`
- Function/source range: `270-284`.
- Uncovered lines: `273`, `282-283`.
- What to test:
  - Branch matrix for `if not k:`; `for field in ("item_name", "name", "sku", "barcode"):`; `if v and v == k:`; `if iid is not None and str(iid) == key.strip():`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return False`; `return True`; `return True`; `return False`.
  - Missed-line implementation checklist:
    - `L273` `return False` → Reach this return; assert exact value/fields + boundary.
    - `L282` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L283` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `resolve_inventory_item` — missed `3`
- Function/source range: `287-350`.
- Uncovered lines: `320-321`, `328`.
- What to test:
  - Branch matrix for `if item_id:`; `if not item:`; `elif code:`; `if resolved.get("type") == "item" and resolved.get("item"):`; `elif resolved.get("type") == "batch" and resolved.get("item"):`; `if resolved.get("batch"):`; `if not item:`; `elif name:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception as e:`.
  - Return value/shape for `return out`.
  - Missed-line implementation checklist:
    - `L320` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L321` `candidates = []` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L328` `item = normed[0]` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_merge_child` — missed `1`
- Function/source range: `550-572`.
- Uncovered lines: `552`.
- What to test:
  - Branch matrix for `if not isinstance(child, Mapping):`; `if namespace:`; `for c in checks:`; `if cc.get("name"):`; `if namespace:`; `if isinstance(out["resolved"][namespace], dict):`; `if child.get("ok") is False:`.
  - Return value/shape for `return`.
  - Missed-line implementation checklist:
    - `L552` `return` → Reach this return; assert exact value/fields + boundary.

### `preview_add_pos_item` — missed `5`
- Function/source range: `584-685`.
- Uncovered lines: `630`, `638-639`, `646-647`.
- What to test:
  - Branch matrix for `if qty is None or qty <= 0 or not float(qty).is_integer():`; `if isinstance(item, dict):`; `if desc == "":`; `if price_arg is None:`; `if not desc:`; `if isinstance(item, dict) and qty is not None and qty > 0:`; `if batch and _float_or_none(batch.get("quantity_remaining")) is not None:`; `elif stock_qty is not None and qty > stock_qty + 1e-9 and not allow_negative:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return out`.
  - Missed-line implementation checklist:
    - `L630` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L638` `_add_error(out, "price cannot be negative")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L639` `_check(out, "price_nonnegative", False)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L646` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L647` `subtotal = None` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `preview_complete_walkin_sale` — missed `2`
- Function/source range: `688-794`.
- Uncovered lines: `742`, `744`.
- What to test:
  - Branch matrix for `if not isinstance(items, list) or not items:`; `if not method:`; `if method not in ALLOWED_PAYMENT_METHODS:`; `for idx, it in enumerate(items):`; `if isinstance(item, dict):`; `if not desc:`; `if price is None:`; `if qty is None or qty <= 0 or not float(qty).is_integer():`.
  - Return value/shape for `return out`.
  - Missed-line implementation checklist:
    - `L742` `_add_error(child, f"Item {idx + 1}: desc is required")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L744` `_add_error(child, f"Item {idx + 1}: price is required")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `preview_create_reservation` — missed `1`
- Function/source range: `896-970`.
- Uncovered lines: `949`.
- What to test:
  - Branch matrix for `if not guest_name and not guest_id:`; `if resolved_room and not room_id:`; `if rate is None or rate < 0:`; `if isinstance(resolved_room, dict):`; `if base is not None:`; `if rate is None:`; `if ci and not _parse_iso(ci):`; `if co and not _parse_iso(co):`.
  - Return value/shape for `return out`.
  - Missed-line implementation checklist:
    - `L949` `_add_error(out, "check_in and check_out are required")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_build_preview_builders` — missed `1`
- Function/source range: `977-988`.
- Uncovered lines: `984`.
- What to test:
  - Branch matrix for `for _spec in action_registry.CANONICAL_WRITES.values():`; `if _builder is None:`; `for _key in (_spec.preview_type, _spec.proposal_type, _spec.execute_type):`; `if _key and _key in action_registry.preview_builder_keys():`.
  - Return value/shape for `return out`.
  - Missed-line implementation checklist:
    - `L984` `raise RuntimeError(f"canonical preview builder for '{_spec.name}' is missing")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `build_prechecks` — missed `13`
- Function/source range: `994-1131`.
- Uncovered lines: `1053`, `1055`, `1057`, `1059`, `1061`, `1063`, `1065`, `1085-1086`, `1112`, `1117`, `1129-1130`.
- What to test:
  - Branch matrix for `if not builder:`; `if isinstance(preview, dict):`; `if ui_context:`; `for canonical in _action_registry.canonical_inputs(action_type):`; `if _action_registry.pick_input(schema_args, action_type, canonical.name, default=None) is not None:`; `for dotted in canonical.resolved_fallbacks:`; `if canonical.name == "desc":`; `if canonical.name == "item_id":`.
  - Exception fallback for `except Exception as e:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return {`; `return out`.
  - Missed-line implementation checklist:
    - `L1053` `candidates.extend([preview_map.get("room_id"), resolved_map.get("room_id")])` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1055` `candidates.extend([preview_map.get("guest_name")])` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1057` `candidates.extend([preview_map.get("guest_id")])` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1059` `candidates.extend([preview_map.get("rate")])` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1061` `candidates.extend([preview_map.get("check_in")])` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1063` `candidates.extend([preview_map.get("check_out")])` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1065` `candidates.extend([preview_map.get("source")])` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1085` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1086` `logger.debug("build_prechecks: generated schema validation failed", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1112` `_add_error(out, f"Policy denied: {pol.get('reason') or 'denied by assistant policy'}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1117` `policy_engine.log_decision(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1129` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1130` `logger.debug("build_prechecks: policy evaluation failed", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_fill_from_aliases` — missed `1`
- Function/source range: `1162-1176`.
- Uncovered lines: `1168`.
- What to test:
  - Branch matrix for `if canonical_key in a:`; `if not aliases and inp is not None:`; `for k in aliases:`; `if ok:`; `if inp is not None and inp.normalize_int:`.
  - Return value/shape for `return`.
  - Missed-line implementation checklist:
    - `L1168` `aliases = tuple(inp.aliases or ())` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_apply_canonical_default` — missed `1`
- Function/source range: `1184-1194`.
- Uncovered lines: `1192`.
- What to test:
  - Branch matrix for `if inp is None or not inp.has_default:`; `if restriction:`; `if not (at in restriction or phase in restriction or canonical in restriction):`; `if name not in a or not a.get(name):  # current contract: fill when missing OR falsy`.
  - Return value/shape for `return`; `return`.
  - Missed-line implementation checklist:
    - `L1192` `return` → Reach this return; assert exact value/fields + boundary.
## `src/app_core/assistant/actions.py`

- Covered `846/1004`; missed **158**; `84.26%`.

### `_action_source` — missed `1`
- Function/source range: `196-209`.
- Uncovered lines: `208`.
- What to test:
  - Branch matrix for `if isinstance(pending_action, Mapping):`; `if isinstance(pending_action.get("ui_context"), Mapping)`; `if src:`; `if isinstance(ui_context, Mapping):`; `if src:`.
  - Return value/shape for `return src`; `return src`; `return ""`.
  - Missed-line implementation checklist:
    - `L208` `return src` → Reach this return; assert exact value/fields + boundary.

### `_idempotency_key_from` — missed `2`
- Function/source range: `212-233`.
- Uncovered lines: `227`, `232`.
- What to test:
  - Branch matrix for `if explicit is not None and str(explicit).strip():`; `if isinstance(pending_action, Mapping):`; `for k in ("idempotency_key", "idempotencyKey"):`; `if v is not None and str(v).strip():`; `if isinstance(args, Mapping):`; `for k in ("idempotency_key", "idempotencyKey"):`; `if v is not None and str(v).strip():`; `if isinstance(ui_context, Mapping):`.
  - Return value/shape for `return str(explicit).strip()`; `return str(v).strip()`; `return str(v).strip()`; `return str(v).strip()`; `return ""`.
  - Missed-line implementation checklist:
    - `L227` `return str(v).strip()` → Reach this return; assert exact value/fields + boundary.
    - `L232` `return str(v).strip()` → Reach this return; assert exact value/fields + boundary.

### `_payload_hash` — missed `2`
- Function/source range: `236-242`.
- Uncovered lines: `239-240`.
- What to test:
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return hashlib.sha256(raw.encode("utf-8")).hexdigest()`.
  - Missed-line implementation checklist:
    - `L239` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L240` `norm = dict(args or {})` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_pending_row_to_dict` — missed `2`
- Function/source range: `245-309`.
- Uncovered lines: `253-254`.
- What to test:
  - Branch matrix for `if row is None:`; `if isinstance(row, dict):`; `if isinstance(payload, Mapping) and isinstance(payload.get("args"), Mapping)`; `if isinstance(payload, Mapping) and isinstance(payload.get("ui_context"), Mapping)`; `if isinstance(payload, Mapping):`; `if payload.get("required_proofs") is not None:`; `if payload.get("warnings") is not None:`; `if payload.get("checks") is not None:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return None`; `return None`; `return action`.
  - Missed-line implementation checklist:
    - `L253` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L254` `return None` → Reach this return; assert exact value/fields + boundary.

### `reserve_idempotency` — missed `3`
- Function/source range: `480-546`.
- Uncovered lines: `544-546`.
- What to test:
  - Branch matrix for `if not key:`.
  - Exception fallback for `except sqlite3.IntegrityError:`; `except Exception as e:`.
  - Return value/shape for `return {`; `return {"ok": True, "reserved": True, "existing": None, "record": existing}`; `return {"ok": True, "reserved": False, "existing": existing, "record": existing}`; `return {"ok": False, "reserved": False, "existing": None, "record": None, "error": str(e)}`.
  - Missed-line implementation checklist:
    - `L544` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L545` `logger.exception("reserve_idempotency failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L546` `return {"ok": False, "reserved": False, "existing": None, "record": None, "error": str(e)}` → Reach this return; assert exact value/fields + boundary.

### `mark_action_executed` — missed `1`
- Function/source range: `549-615`.
- Uncovered lines: `569`.
- What to test:
  - Branch matrix for `if not isinstance(result_obj, (dict, list)):`; `if aid:`; `if key and at:`.
  - Return value/shape for `return _pending_row_to_dict(row)`.
  - Missed-line implementation checklist:
    - `L569` `result_obj = {"value": result_obj} if result_obj is not None else {}` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `create_proposal` — missed `5`
- Function/source range: `618-777`.
- Uncovered lines: `700`, `712-713`, `775-776`.
- What to test:
  - Branch matrix for `if action_type not in PROPOSAL_ACTION_TYPES:`; `if not prechecks.get("ok", False):`; `if isinstance(prechecks.get("resolved"), dict)`; `if isinstance(pol, dict):`; `if pol.get("effect") == "deny":`; `if should_persist and proposal.get("action_id"):`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return {`; `return out`; `return {`; `return saved`; `return proposal`.
  - Missed-line implementation checklist:
    - `L700` `return {` → Reach this return; assert exact value/fields + boundary.
    - `L712` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L713` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L775` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L776` `logger.exception("Failed to persist pending action proposal; returning in-memory proposal")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_ar_keys` — missed `6`
- Function/source range: `818-834`.
- Uncovered lines: `826-827`, `829-832`.
- What to test:
  - Branch matrix for `for inp in _action_registry.executor_argument_map(action_type):`; `if inp.get("name") == name or inp.get("command_key") == name:`; `if not generated:`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return keys`.
  - Missed-line implementation checklist:
    - `L826` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L827` `generated = []` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L829` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L830` `generated = list(_action_registry.source_keys(action_type, name))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L831` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L832` `generated = [name]` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_resolve_fallback` — missed `2`
- Function/source range: `862-876`.
- Uncovered lines: `870-871`.
- What to test:
  - Branch matrix for `for inp in _action_registry.executor_argument_map(action_type):`; `if inp.get("name") == name or inp.get("command_key") == name:`; `if not generated:`; `for dotted in generated:`; `if v:`.
  - Return value/shape for `return v`; `return None`.
  - Missed-line implementation checklist:
    - `L870` `inp = _action_registry.input_spec(action_type, name)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L871` `generated = list(inp.resolved_fallbacks if inp else ())` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_build_executors` — missed `2`
- Function/source range: `1024-1033`.
- Uncovered lines: `1028`, `1031`.
- What to test:
  - Branch matrix for `for _spec in _action_registry.CANONICAL_WRITES.values():`; `if not _spec.execute_type or not _spec.executor_ref:`; `if _fn is None:`.
  - Return value/shape for `return out`.
  - Missed-line implementation checklist:
    - `L1028` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L1031` `raise RuntimeError(f"canonical executor for '{_spec.execute_type}' is missing")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `_row_to_dict` — missed `7`
- Function/source range: `1039-1064`.
- Uncovered lines: `1049-1053`, `1059-1060`.
- What to test:
  - Branch matrix for `if row is None:`; `if isinstance(row, Mapping):`; `if isinstance(row, sqlite3.Row):`; `if callable(keys):`; `if callable(as_dict):`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return {}`; `return dict(row)`; `return {k: row[k] for k in row.keys()}`; `return {k: row[k] for k in key_names}`; `return dict(as_dict_result)`.
  - Missed-line implementation checklist:
    - `L1049` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1050` `key_names: Any = keys()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1051` `return {k: row[k] for k in key_names}` → Reach this return; assert exact value/fields + boundary.
    - `L1052` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1053` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1059` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1060` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `_money_eq` — missed `1`
- Function/source range: `1081-1086`.
- Uncovered lines: `1085`.
- What to test:
  - Branch matrix for `if fa is None or fb is None:`.
  - Return value/shape for `return False`; `return abs(fa - fb) <= tolerance`.
  - Missed-line implementation checklist:
    - `L1085` `return False` → Reach this return; assert exact value/fields + boundary.

### `_ledger_matches` — missed `1`
- Function/source range: `1106-1122`.
- Uncovered lines: `1110`.
- What to test:
  - Branch matrix for `if ref_id_int is None:`; `for row in rows:`; `if _norm_str(data.get("ref_type")).upper() != ref_type.upper():`; `if _safe_int(data.get("ref_id")) != ref_id_int:`; `if _norm_str(data.get("entry_type")).upper() != entry_type.upper():`.
  - Return value/shape for `return []`; `return matches`.
  - Missed-line implementation checklist:
    - `L1110` `return []` → Reach this return; assert exact value/fields + boundary.

### `_pos_charge_rows` — missed `2`
- Function/source range: `1132-1146`.
- Uncovered lines: `1135`, `1144`.
- What to test:
  - Branch matrix for `if not pos_ids:`; `if walkin:`; `elif rid:`.
  - Return value/shape for `return []`; `return [r for r in rows if _int(r.get("id"), default=None) in wanted]`.
  - Missed-line implementation checklist:
    - `L1135` `return []` → Reach this return; assert exact value/fields + boundary.
    - `L1144` `rows = []` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_best_effort_verification` — missed `67`
- Function/source range: `1149-1616`.
- Uncovered lines: `1179`, `1207`, `1210`, `1219`, `1221-1226`, `1230`, `1237-1241`, `1258`, `1282-1288`, `1290-1291`, `1320`, `1322-1323`, `1331`, `1333-1337`, `1341`, `1344`, `1351-1353`, `1366`, `1379`, `1405`, `1425-1427`, `1498`, `1514`, `1516-1519`, `1530`, `1555`, `1561`, `1572`, `1593-1595`, `1597-1599`, `1611-1615`.
- What to test:
  - Branch matrix for `if not ok:`; `if execute_type == "execute_add_pos_item":`; `if raw_rid is None:`; `if pos_ids:`; `if requested_qty:`; `if requested_price_value is None:`; `if requested_price is not None:`; `if rid is None:`.
  - Exception fallback for `except Exception as e:`.
  - Return value/shape for `return out`.
  - Missed-line implementation checklist:
    - `L1179` `raw_rid = raw_args.get("reservation_id")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1207` `_unverified("pos_quantity", "No quantity argument available for comparison.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1210` `requested_price_value = raw_args.get("unit_price")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1219` `_unverified("pos_unit_price", "No explicit/inferred unit price available for comparison.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1221` `_unverified("pos_charge_present", "No pos_id/pos_ids returned for verification.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1222` `_unverified("pos_ledger_charge", "No pos_id/pos_ids returned for ledger verification.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1223` `_unverified("pos_quantity", "No pos_id/pos_ids returned for quantity verification.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1224` `_unverified("pos_unit_price", "No pos_id/pos_ids returned for unit-price verification.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1225` `if rid is None:` → Test condition true + false; assert branch output/side effect.
    - `L1226` `out["message"] = "No reservation_id or pos ids available for verification"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1230` `pay_id = _int(result_map.get("payment_id"), default=None)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1237` `recent = services.get_recent_payments(limit=50) or []` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1238` `for row in recent:` → Test empty + one + many iterations; assert skipped and processed items.
    - `L1239` `if _int(_row_get(row, "id"), default=None) == pay_id:` → Test condition true + false; assert branch output/side effect.
    - `L1240` `payment = _row_to_dict(row)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1241` `break` → Create termination + extra input; assert extra not processed.
    - `L1258` `_unverified("payment_amount", "No total_gross returned; payment amount cannot be compared.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1282` `_check("payment_not_voided", False, "payment row not found")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1283` `_check("payment_walkin", False, "payment row not found")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1284` `_check("payment_ledger", False, "payment row not found")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1285` `_check("payment_ledger_gross", False, "payment row not found")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1286` `_unverified("payment_amount", "Payment row not found; total cannot be compared.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1287` `_unverified("payment_method", "Payment row not found; method cannot be compared.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1288` `_unverified("payment_type", "Payment row not found; payment type cannot be compared.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1290` `_unverified("payment_present", "No payment_id returned for verification.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1291` `_unverified("payment_ledger", "No payment_id returned for ledger verification.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1320` `_unverified("walkin_pos_quantity", "No requested item quantities available for comparison.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1322` `_unverified("walkin_pos_present", "No pos_ids returned for verification.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1323` `_unverified("walkin_pos_ledger", "No pos_ids returned for ledger verification.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1331` `_unverified("receipt_file", "No receipt_path returned; receipt saving cannot be verified.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1333` `out["message"] = "No payment/pos IDs returned for verification"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1334` `_unverified("payment_present", "No payment_id returned for verification.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1335` `_unverified("walkin_pos_present", "No pos_ids returned for verification.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1336` `_unverified("payment_ledger", "No payment_id returned for ledger verification.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1337` `_unverified("walkin_pos_ledger", "No pos_ids returned for ledger verification.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1341` `pay_id = _int(result_map.get("payment_id"), default=None)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1344` `raw_rid = raw_args.get("reservation_id")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1351` `if _int(_row_get(row, "id"), default=None) == pay_id:` → Test condition true + false; assert branch output/side effect.
    - `L1352` `payment = _row_to_dict(row)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1353` `break` → Create termination + extra input; assert extra not processed.
    - `L1366` `_check(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1379` `_unverified("payment_amount", "No amount argument available for comparison.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1405` `_check("payment_shift", _safe_int(payment.get("shift_id")) == shift_id, f"shift_id={shift_id}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1425` `out["message"] = "No payment verification source available"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1426` `_unverified("payment_present", "No payment_id returned for verification.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1427` `_unverified("payment_ledger", "No payment_id returned for ledger verification.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1498` `_unverified(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1514` `_unverified("activity_link", "No activity_id available for verification.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1516` `_unverified("activity_charge_present", "No pos_id/pos_ids returned for verification.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1517` `_unverified("activity_pos_ledger", "No pos_id/pos_ids returned for ledger verification.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1518` `_unverified("activity_link", "No pos_id/pos_ids returned for activity-link verification.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1519` `_unverified("activity_quantity", "No pos_id/pos_ids returned for quantity verification.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1530` `rid = _int(result, default=None)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1555` `rate_value = raw_args.get("agreed_nightly_rate")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1561` `_check(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1572` `deposit_value = raw_args.get("deposit_amount")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1593` `_check("reservation_status_present", False, "reservation row not found")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1594` `_check("reservation_ledger_charge", False, "reservation row not found")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1595` `_unverified("reservation_fields", "Reservation row not found; committed fields cannot be compared.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1597` `out["message"] = "No reservation_id returned for verification"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1598` `_unverified("reservation_exists", "No reservation_id returned for verification.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1599` `_unverified("reservation_ledger_charge", "No reservation_id returned for ledger verification.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1611` `out["message"] = "Verification skipped (no suitable read-only check)"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1612` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1613` `logger.debug("best-effort verification failed for %s", execute_type, exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1614` `out.update({"ok": False, "checked": False, "message": f"Verification error: {e}"})` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1615` `out.setdefault("unverified", []).append({"name": "verification", "detail": str(e)})` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `execute_pending_action` — missed `54`
- Function/source range: `1619-2002`.
- Uncovered lines: `1631`, `1633`, `1635-1637`, `1693`, `1716-1717`, `1737`, `1739`, `1807-1808`, `1820-1822`, `1834-1836`, `1852-1872`, `1885`, `1887-1888`, `1892-1895`, `1936-1937`, `1952-1953`, `1971-1972`, `2000-2001`.
- What to test:
  - Branch matrix for `if form_proofs is None and isinstance(kwargs.get("proof"), Mapping):`; `elif form_proofs is None and kwargs.get("proof") is not None:`; `if isinstance(kwargs.get("password"), str) and kwargs.get("password"):`; `if not isinstance(pending_action, Mapping):`; `if status in {"executed", "cancelled", "expired"}:`; `if status == "executed" and prior_result is not None:`; `if expires_at and av._is_expired(expires_at):`; `if not execute_type or execute_type not in _EXECUTORS:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return {`; `return {`; `return {`; `return {`; `return {`.
  - Missed-line implementation checklist:
    - `L1631` `form_proofs = kwargs.get("proof")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1633` `form_proofs = {"confirmed": True, "proof": kwargs.get("proof")}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1635` `fp = dict(form_proofs or {})` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1636` `fp.setdefault("password", kwargs.get("password"))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1637` `form_proofs = fp` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1693` `return {` → Reach this return; assert exact value/fields + boundary.
    - `L1716` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1717` `existing_exec = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1737` `if ex_status in {"reserved", "in_progress", "pending"}:` → Test condition true + false; assert branch output/side effect.
    - `L1739` `return {` → Reach this return; assert exact value/fields + boundary.
    - `L1807` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1808` `policy_engine.log_decision(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1820` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1821` `logger.debug("policy log failed on deny", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1822` `return {` → Reach this return; assert exact value/fields + boundary.
    - `L1834` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1835` `logger.debug("policy evaluation failed at execute", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1836` `pol = pol or {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1852` `existing = resv.get("existing") or {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1853` `ex_status = _norm_str(existing.get("status"))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1854` `ex_result = existing.get("result_json") if isinstance(existing.get("result_json"), dict) else {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1855` `if ex_status in {"executed", "succeeded", "ok"}:` → Test condition true + false; assert branch output/side effect.
    - `L1856` `replay = dict(ex_result) if isinstance(ex_result, dict) else {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1857` `replay.setdefault("ok", True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1858` `replay.setdefault("status", "executed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1859` `replay.setdefault("result", replay.get("result"))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1860` `replay.setdefault("affected_ids", replay.get("affected_ids") or {})` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1861` `replay.setdefault("message", replay.get("message") or "Idempotent replay: prior result returned")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1862` `replay.setdefault("prechecks", prechecks)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1863` `replay["replayed"] = True` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1864` `replay["idempotent_replay"] = True` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1865` `replay["action_id"] = action_id or replay.get("action_id")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1866` `replay["action_type"] = action_type` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1867` `replay["execute_action_type"] = execute_type` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1868` `replay["idempotency_key"] = idem_key` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1869` `replay["source"] = source` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1870` `return replay` → Reach this return; assert exact value/fields + boundary.
    - `L1871` `if ex_status in {"reserved", "in_progress", "pending"}:` → Test condition true + false; assert branch output/side effect.
    - `L1872` `return {` → Reach this return; assert exact value/fields + boundary.
    - `L1885` `if ex_status in {"failed", "error"}:` → Test condition true + false; assert branch output/side effect.
    - `L1887` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1888` `db.execute(` → Temporary SQLite; inspect rows + params + rollback + constraints.
    - `L1892` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1893` `logger.debug("Failed to reset failed idempotency record; continuing", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1894` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1895` `logger.debug("idempotency reservation failed; continuing without durable reservation", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1936` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1937` `logger.debug("policy log failed on execute", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1952` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1953` `logger.debug("Failed to persist executed action state", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1971` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1972` `logger.debug("policy log failed on execute failure", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2000` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2001` `logger.debug("Failed to persist failed action state", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
## `src/app_core/assistant/brain.py`

- Covered `230/242`; missed **12**; `95.04%`.

### `validate_brain` — missed `1`
- Function/source range: `155-216`.
- Uncovered lines: `171`.
- What to test:
  - Branch matrix for `if not isinstance(data, dict):`; `if data.get("version") != BRAIN_VERSION:`; `if not isinstance(agent, dict):`; `if not str(agent.get("name") or "").strip():`; `for key in ("skills", "tools", "knowledge"):`; `if not isinstance(data.get(key), list):`; `if "playbooks" in data and not isinstance(data.get("playbooks"), list):`; `if not isinstance(data.get("workflows"), dict):`.
  - Return value/shape for `return ["manifest must be a JSON object"]`; `return errors`.
  - Missed-line implementation checklist:
    - `L171` `errors.append("playbooks must be a list")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `normalize_brain` — missed `1`
- Function/source range: `219-264`.
- Uncovered lines: `260`.
- What to test:
  - Branch matrix for `if not isinstance(data, dict):`; `for key in ("version", "generated_at"):`; `if key in data:`; `if isinstance(data.get("agent"), dict):`; `if isinstance(data.get("boundaries"), list):`; `if isinstance(data.get("workflows"), dict):`; `if isinstance(data.get("skills"), list):`; `if isinstance(data.get("tools"), list):`.
  - Return value/shape for `return base`; `return out`.
  - Missed-line implementation checklist:
    - `L260` `out["playbooks"] = []` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_default_tools` — missed `2`
- Function/source range: `323-329`.
- Uncovered lines: `328-329`.
- What to test:
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return TOOLS`; `return {}`.
  - Missed-line implementation checklist:
    - `L328` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L329` `return {}` → Reach this return; assert exact value/fields + boundary.

### `_resolve_default_brain_path` — missed `3`
- Function/source range: `332-343`.
- Uncovered lines: `341-343`.
- What to test:
  - Branch matrix for `if b.brain_path:`; `if bp.exists():`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return bp`; `return BRAIN_PATH`.
  - Missed-line implementation checklist:
    - `L341` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L342` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L343` `return BRAIN_PATH` → Reach this return; assert exact value/fields + boundary.

### `load_brain` — missed `3`
- Function/source range: `346-372`.
- Uncovered lines: `352-353`, `368`.
- What to test:
  - Branch matrix for `if not force and _BRAIN_CACHE is not None and p == _BRAIN_CACHE.path and mtime == _BRAIN_MTIME:`; `if p.exists():`; `if errs:`.
  - Exception fallback for `except OSError:`; `except Exception:`.
  - Return value/shape for `return _BRAIN_CACHE`; `return _BRAIN_CACHE`.
  - Missed-line implementation checklist:
    - `L352` `except OSError:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L353` `mtime = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L368` `data = build_default_brain(tools)` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `save_brain` — missed `2`
- Function/source range: `375-388`.
- Uncovered lines: `385-386`.
- What to test:
  - Branch matrix for `if errs:`.
  - Exception fallback for `except OSError:`.
  - Return value/shape for `return p`.
  - Missed-line implementation checklist:
    - `L385` `except OSError:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L386` `_BRAIN_MTIME = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
## `src/app_core/assistant/bundles.py`

- Covered `178/180`; missed **2**; `98.89%`.

### `_builtin_default_bundle` — missed `1`
- Function/source range: `163-185`.
- Uncovered lines: `173`.
- What to test:
  - Branch matrix for `if manifest_path.exists():`; `if isinstance(manifest, dict):`; `if b.brain_path is None or not b.brain_path.exists():`.
  - Return value/shape for `return b`; `return Bundle(`.
  - Missed-line implementation checklist:
    - `L173` `b.brain_path = BRAIN_PATH` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_candidate_manifest_paths` — missed `1`
- Function/source range: `188-211`.
- Uncovered lines: `196`.
- What to test:
  - Branch matrix for `if repo_bundles.exists():`; `for p in sorted(repo_bundles.glob("*/bundle.json")):`; `for p in sorted(repo_bundles.glob("*/manifest.json")):`; `if PULLED_MODELS_DIR.exists():`; `for p in PULLED_MODELS_DIR.glob("*/manifest.json"):`; `if legacy.exists():`; `if BUNDLES_DIR.exists():`; `for p in BUNDLES_DIR.glob("*/manifest.json"):`.
  - Return value/shape for `return candidates`.
  - Missed-line implementation checklist:
    - `L196` `candidates.append((p, "builtin"))` → Exercise real call path; assert output + side effects + boundary; no test padding.
## `src/app_core/assistant/common.py`

- Covered `273/289`; missed **16**; `94.46%`.

### `_parse_date_range` — missed `10`
- Function/source range: `191-259`.
- Uncovered lines: `207`, `237-239`, `241-246`.
- What to test:
  - Branch matrix for `if m:`; `if d1 and d2:`; `if d2 < d1:`; `if len(dates) >= 2:`; `if d1 and d2 and d2 < d1:`; `if m:`; `if d:`; `if len(dates) == 1 and any(k in tl for k in ["on ", "for ", "dated "]):`.
  - Return value/shape for `return _iso(d1), _iso(d2)`; `return a, b`; `return _iso(d), _iso(today)`; `return dates[0], dates[0]`; `return _iso(today), _iso(today)`.
  - Missed-line implementation checklist:
    - `L207` `a, b = b, a` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L237` `q = (today.month - 1) // 3` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L238` `start = today.replace(month=q * 3 + 1, day=1)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L239` `return _iso(start), _iso(today)` → Reach this return; assert exact value/fields + boundary.
    - `L241` `q = (today.month - 1) // 3` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L242` `this_q_start = today.replace(month=q * 3 + 1, day=1)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L243` `last_q_end = this_q_start - timedelta(days=1)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L244` `last_q = (last_q_end.month - 1) // 3` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L245` `last_q_start = last_q_end.replace(month=last_q * 3 + 1, day=1)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L246` `return _iso(last_q_start), _iso(last_q_end)` → Reach this return; assert exact value/fields + boundary.

### `_context_from_history` — missed `1`
- Function/source range: `265-284`.
- Uncovered lines: `278`.
- What to test:
  - Branch matrix for `if not isinstance(history, list):`; `for h in reversed(history):`; `if h.get("role") == "assistant":`; `for k in ("guest_id", "reservation_id", "group_id", "date_start", "date_end"):`; `if slots.get(k) and k not in ctx:`; `if h.get("intent") and "last_intent" not in ctx:`; `if h.get("resolved_guest_id") and "guest_id" not in ctx:`; `elif h.get("role") == "user":`.
  - Return value/shape for `return ctx`; `return ctx`.
  - Missed-line implementation checklist:
    - `L278` `ctx["guest_id"] = h.get("resolved_guest_id")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `extract_slots` — missed `4`
- Function/source range: `287-521`.
- Uncovered lines: `330-332`, `519`.
- What to test:
  - Branch matrix for `if m:`; `if m:`; `if m:`; `if m:`; `if m:`; `if m:`; `if m:`; `if m:`.
  - Return value/shape for `return slots`.
  - Missed-line implementation checklist:
    - `L330` `val = m.group(1)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L331` `if val.lower() not in {"barcode", "lot", "sku", "code", "batch", "item"}:` → Test condition true + false; assert branch output/side effect.
    - `L332` `slots["code"] = val` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L519` `slots[k] = ctx[k]` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `resolve_guest` — missed `1`
- Function/source range: `524-541`.
- Uncovered lines: `539`.
- What to test:
  - Branch matrix for `if gid:`; `if q:`; `if len(q2) < 2:`.
  - Return value/shape for `return ([g] if g else []), gid, None`; `return services.assistant_find_guests(q2, limit=8), None, q2`; `return [], None, None`.
  - Missed-line implementation checklist:
    - `L539` `q2 = q` → Exercise real call path; assert output + side effects + boundary; no test padding.
## `src/app_core/assistant/engine.py`

- Covered `504/565`; missed **61**; `89.20%`.

### `_extract_write_args` — missed `2`
- Function/source range: `21-120`.
- Uncovered lines: `43-44`.
- What to test:
  - Branch matrix for `if rid:`; `if m:`; `if m:`; `for meth in ["cash", "card", "bank", "transfer", "mobile money", "momo", "credit"]:`; `if re.search(rf"\b{re.escape(meth)}\b", tl):`; `if meth == "cash"`; `if meth == "card"`; `if meth in ("bank", "transfer")`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return args`.
  - Missed-line implementation checklist:
    - `L43` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L44` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `_maybe_propose_action` — missed `15`
- Function/source range: `123-382`.
- Uncovered lines: `257-264`, `267-268`, `288`, `308`, `319-320`, `355`.
- What to test:
  - Branch matrix for `if (`; `if not args.get("reservation_id"):`; `elif (`; `if not args.get("items"):`; `if args.get("item_id") or args.get("item_name") or args.get("sku") or args.get("barcode"):`; `if not args.get("items"):`; `if not args.get("method"):`; `elif (re.search(r"\b(record|receive|take|add)\b", tl) and re.search(r"\bpayment\b", tl)) or intent in {`.
  - Exception fallback for `except Exception:`; `except Exception as e:`.
  - Return value/shape for `return {`; `return {`; `return {`; `return {`; `return {`.
  - Missed-line implementation checklist:
    - `L257` `reason = str(policy.get("reason") or ((proposal.get("errors") or ["Denied by policy"])[0]))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L258` `rule_id = str(policy.get("matched_rule_id") or "").strip()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L259` `parts = [f"**Action blocked by policy:** {summary}"]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L260` `parts.append(f"**Decision:** deny")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L261` `if rule_id:` → Test condition true + false; assert branch output/side effect.
    - `L262` `parts.append(f"**Matched rule:** {rule_id}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L263` `parts.append(f"**Reason:** {reason}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L264` `parts.append(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L267` `ans = "\n\n".join(parts)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L268` `return {` → Reach this return; assert exact value/fields + boundary.
    - `L288` `ans += (` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L308` `errs = list(proposal.get("errors") or [])` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L319` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L320` `missing_slots = []` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L355` `parts.append(` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_execute_single` — missed `15`
- Function/source range: `435-1005`.
- Uncovered lines: `480-481`, `486`, `556-557`, `658-659`, `693-694`, `817`, `876-878`, `926`, `990`.
- What to test:
  - Branch matrix for `if not start or not end:`; `if intent == "greeting_smalltalk":`; `if any(k in tl for k in ["thank", "thx"]):`; `if any(`; `for k in [`; `if any(k in tl for k in ["expir", "expire soon", "expiring", "expired batch", "what expires", "expiry"]):`; `if m:`; `if any(`.
  - Exception fallback for `except (TypeError, ValueError):`; `except Exception:`; `except Exception:`; `except Exception:`; `except (TypeError, ValueError):`.
  - Return value/shape for `return {"ok": True, "intent": intent, "tools_used": [], "data": {}, "answer": ans}`; `return _answer("health_diagnostics", tools_used, data)`; `return _answer("expiring_batches", tools_used, data)`; `return _answer("trace_barcode", tools_used, data)`; `return _answer("inventory_batches", tools_used, data)`.
  - Missed-line implementation checklist:
    - `L480` `except (TypeError, ValueError):` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L481` `logger.debug(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L486` `days = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L556` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L557` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L658` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L659` `ridq = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L693` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L694` `aid = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L817` `return _answer(intent, tools_used, data)` → Reach this return; assert exact value/fields + boundary.
    - `L876` `toks = re.findall(r"[A-Za-z0-9][A-Za-z0-9._\-]{2,}", text or "")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L877` `if toks:` → Test condition true + false; assert branch output/side effect.
    - `L878` `code = toks[-1]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L926` `return _execute_single("ambiguous_needs_clarification", text, slots, ui_context=ui_context)` → Reach this return; assert exact value/fields + boundary.
    - `L990` `return _guest_disambiguation(guests, q or slots.get("guest_query"))` → Reach this return; assert exact value/fields + boundary.

### `_execute_compound` — missed `29`
- Function/source range: `1008-1215`.
- Uncovered lines: `1012`, `1014`, `1026`, `1028`, `1046`, `1048`, `1052`, `1054`, `1056`, `1062`, `1064`, `1080`, `1082`, `1084`, `1098`, `1111`, `1113`, `1115`, `1127`, `1129`, `1138`, `1153`, `1155`, `1157`, `1169`, `1180`, `1182`, `1190`, `1196`.
- What to test:
  - Branch matrix for `if slots.get("reservation_id") and _has_any(tl, ["balance", "owe", "outstanding", "due"]):`; `if slots.get("reservation_id") and _has_any(tl, ["summary", "details", "folio", "overview"]):`; `if _has_any(`; `if _has_any(tl, ["decision support", "kpi", "how are we doing", "signals"]):`; `for intent, rk in [`; `if _has_any(tl, cues[rk]):`; `if _has_any(tl, ["compare", "vs last", "versus last", "previous period"]):`; `if _has_any(tl, ["who owes", "outstanding", "unpaid", "receivables"]):`.
  - Return value/shape for `return _guest_disambiguation(guests, q)`; `return _execute_single("ambiguous_needs_clarification", text, slots, ui_context=ui_context)`; `return _execute_single(uniq[0][0], text, uniq[0][1], ui_context=ui_context)`; `return {`.
  - Missed-line implementation checklist:
    - `L1012` `subs.append(("reservation_balance", slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1014` `subs.append(("reservation_summary", slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1026` `subs.append(("business_partner_briefing", slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1028` `subs.append(("decision_support", slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1046` `subs.append((intent, slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1048` `subs.append(("compare_periods", slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1052` `subs.append(("walkin_sales_summary", slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1054` `subs.append(("payments_summary", slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1056` `subs.append(("inventory_search", slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1062` `subs.append(("expenses_summary", slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1064` `subs.append(("rate_plans", slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1080` `subs.append(("health_diagnostics", slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1082` `subs.append(("expiring_batches", slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1084` `subs.append(("inventory_batches", slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1098` `subs.append(("trace_barcode", slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1111` `subs.append(("app_update_status", slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1113` `subs.append(("housekeeping_summary", slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1115` `subs.append(("reservation_pipeline", slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1127` `subs.append(("list_activities", slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1129` `subs.append(("activity_stats", slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1138` `g_slots["guest_id"] = guests[0]["id"]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1153` `subs.append(("guest_portfolio", g_slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1155` `subs.append(("guest_profile", g_slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1157` `subs.append(("guest_last_visit", g_slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1169` `subs.append(("guest_top_items_last_visit", g_slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1180` `subs.append(("guest_activity_bookings", g_slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1182` `subs.append(("guest_last_visit_spend", g_slots))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1190` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L1196` `return _execute_single(uniq[0][0], text, uniq[0][1], ui_context=ui_context)` → Reach this return; assert exact value/fields + boundary.
## `src/app_core/assistant/executor.py`

- Covered `194/214`; missed **20**; `90.65%`.

### `_ensure_registry` — missed `7`
- Function/source range: `22-39`.
- Uncovered lines: `32-35`, `37-39`.
- What to test:
  - Branch matrix for `if REGISTRY.handler_ids():`; `if tool_registry.sync_from_unified():`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return`; `return`.
  - Missed-line implementation checklist:
    - `L32` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L33` `logger.debug("executor: failed to sync unified registry", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L34` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L35` `from .tools import TOOLS` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L37` `register_tools_dict(TOOLS, source="tools.TOOLS")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L38` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L39` `logger.debug("executor: failed to auto-register TOOLS", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_score_text` — missed `1`
- Function/source range: `42-65`.
- Uncovered lines: `56`.
- What to test:
  - Branch matrix for `if not qn:`; `for field in fields:`; `if not tn:`; `if qn == tn:`; `elif qn in tn:`; `if inter:`.
  - Return value/shape for `return 0.0`; `return best`.
  - Missed-line implementation checklist:
    - `L56` `score = 0.85` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_validate_args_basic` — missed `2`
- Function/source range: `88-113`.
- Uncovered lines: `104`, `112`.
- What to test:
  - Branch matrix for `for key in required:`; `if key not in args or args.get(key) in (None, ""):`; `for key, val in args.items():`; `if not isinstance(p, dict):`; `if not isinstance(expected, str):`; `if py_t and val is not None:`; `if expected in {"integer", "number"} and isinstance(val, bool):`; `elif not isinstance(val, py_t):`.
  - Return value/shape for `return errors`.
  - Missed-line implementation checklist:
    - `L104` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L112` `errors.append(f"arg {key} must be integer")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_resolve_tool_def` — missed `2`
- Function/source range: `116-152`.
- Uncovered lines: `139-140`.
- What to test:
  - Branch matrix for `if t is not None:`; `if reg is None:`; `if callable(fn):`; `if reg is None:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return t`; `return None`; `return {`.
  - Missed-line implementation checklist:
    - `L139` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L140` `reg = None` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_call_registered_tool` — missed `6`
- Function/source range: `200-228`.
- Uncovered lines: `206-208`, `222`, `224`, `226`.
- What to test:
  - Branch matrix for `for param in params.values()`; `if param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)`; `if len(positional) >= 2:`; `if keyword_only_ctx:`; `if has_var_keyword:`; `if has_var_positional:`.
  - Exception fallback for `except (TypeError, ValueError) as exc:`.
  - Return value/shape for `return fn(args, ctx)  # canonical (args, ctx)`; `return fn(args, ctx=ctx)  # explicit keyword-only ctx adapter`; `return fn(args, ctx=ctx)  # arbitrary keyword ctx adapter`; `return fn(args, ctx)  # variadic positional ctx adapter`; `return fn(args)`.
  - Missed-line implementation checklist:
    - `L206` `except (TypeError, ValueError) as exc:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L207` `name = getattr(fn, "__name__", type(fn).__name__)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L208` `raise TypeError(f"{name} requires an inspectable canonical signature") from exc` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L222` `return fn(args, ctx=ctx)  # explicit keyword-only ctx adapter` → Reach this return; assert exact value/fields + boundary.
    - `L224` `return fn(args, ctx=ctx)  # arbitrary keyword ctx adapter` → Reach this return; assert exact value/fields + boundary.
    - `L226` `return fn(args, ctx)  # variadic positional ctx adapter` → Reach this return; assert exact value/fields + boundary.

### `__missing__` — missed `1`
- Function/source range: `264-265`.
- Uncovered lines: `265`.
- What to test:
  - Return value/shape for `return "{" + key + "}"`.
  - Missed-line implementation checklist:
    - `L265` `return "{" + key + "}"` → Reach this return; assert exact value/fields + boundary.

### `_execute_composite` — missed `1`
- Function/source range: `268-290`.
- Uncovered lines: `289`.
- What to test:
  - Branch matrix for `if not isinstance(steps_def, list) or not steps_def:`; `for i, step in enumerate(steps_def):`; `if not isinstance(step, dict):`; `if not tool_id:`; `if not isinstance(step_args, dict):`; `if step.get("stop_on_error") and isinstance(res, dict) and res.get("error"):`.
  - Return value/shape for `return {"ok": False, "error": "composite tool has no steps", "tool": defn.get("id")}`; `return {"ok": True, "tool": defn.get("id"), "steps": trace, "outputs": outputs}`.
  - Missed-line implementation checklist:
    - `L289` `break` → Create termination + extra input; assert extra not processed.
## `src/app_core/assistant/feedback.py`

- Covered `211/227`; missed **16**; `92.95%`.

### `_jaccard` — missed `1`
- Function/source range: `164-169`.
- Uncovered lines: `166`.
- What to test:
  - Branch matrix for `if not a or not b:`.
  - Return value/shape for `return 0.0`; `return inter / union if union else 0.0`.
  - Missed-line implementation checklist:
    - `L166` `return 0.0` → Reach this return; assert exact value/fields + boundary.

### `exemplar_match` — missed `1`
- Function/source range: `172-207`.
- Uncovered lines: `185`.
- What to test:
  - Branch matrix for `if _EXEMPLAR_CACHE is None:`; `if not _EXEMPLAR_CACHE:`; `for ex in _EXEMPLAR_CACHE:`; `if not tn:`; `if tn == qn:`; `if len(qn) >= 8 and (qn in tn or tn in qn):`; `if score > best_score:`; `if best and best_score >= threshold:`.
  - Return value/shape for `return None`; `return {`; `return {`; `return None`.
  - Missed-line implementation checklist:
    - `L185` `continue` → Include item that triggers skip + valid item; assert only valid side effect.

### `_first_prediction` — missed `7`
- Function/source range: `286-313`.
- Uncovered lines: `301`, `304-309`.
- What to test:
  - Branch matrix for `if isinstance(labels, str):`; `if isinstance(labels, (list, tuple)):`; `if callable(tolist):`; `if isinstance(values, str):`; `if isinstance(values, (list, tuple)):`; `if values is None:`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return a list/tuple, some paths a plain string). Returns the label string`; `return labels or None`; `return labels[0] if labels else None`; `return values or None`; `return values[0] if values else None`.
  - Missed-line implementation checklist:
    - `L301` `return values or None` → Reach this return; assert exact value/fields + boundary.
    - `L304` `if values is None:` → Test condition true + false; assert branch output/side effect.
    - `L305` `return None` → Reach this return; assert exact value/fields + boundary.
    - `L306` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L307` `return _first_prediction(values)` → Reach this return; assert exact value/fields + boundary.
    - `L308` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L309` `return None` → Reach this return; assert exact value/fields + boundary.

### `_predict_intent_ml` — missed `7`
- Function/source range: `316-372`.
- Uncovered lines: `325`, `338-339`, `363-364`, `370-371`.
- What to test:
  - Branch matrix for `if mode in ("auto", "setfit"):`; `if model is not None:`; `if not label:`; `if mode == "setfit":`; `if mode in ("auto", "sklearn"):`; `if obj is not None:`; `if vec is not None and clf is not None:`; `if hasattr(clf, "predict_proba"):`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return None`; `return {"intent": str(label), "confidence": float(conf), "router": "setfit"}`; `return None`; `return {"intent": str(pred), "confidence": float(conf), "router": "sklearn"}`; `return None`.
  - Missed-line implementation checklist:
    - `L325` `return None` → Reach this return; assert exact value/fields + boundary.
    - `L338` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L339` `logger.debug("assistant._predict_intent_ml: setfit prediction failed", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L363` `s = sum(exps) or 1.0` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L364` `conf = float(max(exps) / s)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L370` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L371` `logger.debug("assistant._predict_intent_ml: sklearn prediction failed", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
## `src/app_core/assistant/formatting.py`

- Covered `1226/1318`; missed **92**; `93.02%`.

### `_friendly_open` — missed `1`
- Function/source range: `25-29`.
- Uncovered lines: `29`.
- What to test:
  - Branch matrix for `if not text:`.
  - Return value/shape for `return "Sure — here's what I found based on real app data."`; `return text`.
  - Missed-line implementation checklist:
    - `L29` `return text` → Reach this return; assert exact value/fields + boundary.

### `_fmt_capabilities` — missed `1`
- Function/source range: `32-117`.
- Uncovered lines: `53`.
- What to test:
  - Branch matrix for `for c in raw_caps:`; `if isinstance(c, dict):`; `if cat and cat.lower() not in {"note", "notes"}:`; `elif isinstance(c, str):`; `if cat and len(cat) <= 60 and "agent_brain" not in cat.lower() and "json" not in cat.lower():`; `for a in extra_areas:`; `if k in seen:`; `if mcp.get("available"):`.
  - Return value/shape for `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L53` `continue` → Include item that triggers skip + valid item; assert only valid side effect.

### `_fmt_today_ops` — missed `1`
- Function/source range: `145-204`.
- Uncovered lines: `194`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if ops_obj and not fd:`; `if fd:`; `if counts:`; `if ops_obj:`; `for key, label in (("arrivals", "Arrivals"), ("in_house", "In-house"), ("departures", "Departures")):`; `if rows:`; `for r in rows[:5]`.
  - Return value/shape for `return f"I couldn’t load today’s ops right now ({data.get('error')}). Want to try property stats instead?"`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L194` `lines.append(f"- {k.replace('_', ' ').title()}: **{len(v)}**")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_fmt_report` — missed `1`
- Function/source range: `229-296`.
- Uncovered lines: `278`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if isinstance(report, dict):`; `for k in keys_order:`; `if k in report and isinstance(report[k], (int, float, str)) and not isinstance(report[k], bool):`; `if metrics:`; `for k, v in metrics[:12]:`; `if isinstance(v, (int, float)) and any(`; `for x in ["revenue", "expense", "profit", "income", "net", "cash", "vat", "adr", "revpar", "total"]`.
  - Return value/shape for `return f"I couldn’t generate that report ({data.get('error')}). Want to try a different report or date range?"`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L278` `lines.append(f"- {name}: **{v}**")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_fmt_outstanding` — missed `1`
- Function/source range: `401-418`.
- Uncovered lines: `403`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if count == 0:`; `for r in items[:15]:`; `if count > 15:`.
  - Return value/shape for `return f"I couldn’t load outstanding balances ({data.get('error')})."`; `return "Good news — there are **no outstanding balances** on active/checked-out reservations right now (based on real re`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L403` `return f"I couldn’t load outstanding balances ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_inventory_alerts` — missed `1`
- Function/source range: `421-456`.
- Uncovered lines: `423`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not neg and not low and not over:`; `if neg:`; `if low:`; `for i in low[:8]`; `if over:`; `for i in over[:8]`.
  - Return value/shape for `return f"I couldn’t load inventory alerts ({data.get('error')})."`; `return "Inventory looks healthy — **no low, negative, or overstock alerts** right now (real data)."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L423` `return f"I couldn’t load inventory alerts ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_top_sellers` — missed `1`
- Function/source range: `459-471`.
- Uncovered lines: `461`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not items:`; `for i, it in enumerate(items[:10], 1):`.
  - Return value/shape for `return f"I couldn’t load top sellers ({data.get('error')})."`; `return f"No non-voided POS sales found for **{start} → {end}**. Want to try a different period?"`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L461` `return f"I couldn’t load top sellers ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_expenses` — missed `2`
- Function/source range: `474-489`.
- Uncovered lines: `476`, `488`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not cats:`; `for c in cats[:12]:`; `if len(cats) > 12:`.
  - Return value/shape for `return f"I couldn’t load expenses ({data.get('error')})."`; `return f"No expenses recorded for **{start} → {end}**."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L476` `return f"I couldn’t load expenses ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.
    - `L488` `lines.append(f"- …and {len(cats) - 12} more categories.")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_fmt_sales_breakdown` — missed `1`
- Function/source range: `492-514`.
- Uncovered lines: `494`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if pos:`; `for i in pos[:10]:`; `if pays:`; `for p in pays:`; `if src:`; `if len(lines) == 1:`.
  - Return value/shape for `return f"I couldn’t load sales breakdown ({data.get('error')})."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L494` `return f"I couldn’t load sales breakdown ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_pipeline` — missed `2`
- Function/source range: `517-535`.
- Uncovered lines: `519`, `532`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if by:`; `if upcoming:`; `for r in upcoming[:10]:`; `if len(upcoming) > 10:`.
  - Return value/shape for `return f"I couldn’t load the reservation pipeline ({data.get('error')})."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L519` `return f"I couldn’t load the reservation pipeline ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.
    - `L532` `lines.append(f"
  - …and {len(upcoming) - 10} more.")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_fmt_housekeeping` — missed `1`
- Function/source range: `538-547`.
- Uncovered lines: `540`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not by:`.
  - Return value/shape for `return f"I couldn’t load housekeeping summary ({data.get('error')})."`; `return "No housekeeping data available right now."`; `return f"Housekeeping status (real data, {total} rooms): " + ", ".join(parts) + "."`.
  - Missed-line implementation checklist:
    - `L540` `return f"I couldn’t load housekeeping summary ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_availability` — missed `2`
- Function/source range: `550-567`.
- Uncovered lines: `552`, `566`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if count == 0:`; `for r in rooms[:15]:`; `if count > 15:`.
  - Return value/shape for `return f"I couldn’t check availability ({data.get('error')})."`; `return (`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L552` `return f"I couldn’t check availability ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.
    - `L566` `lines.append(f"- …and {count - 15} more.")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_fmt_menu` — missed `3`
- Function/source range: `570-588`.
- Uncovered lines: `572`, `583`, `587`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not meals:`; `for m in meals[:20]:`; `if active is not None:`; `if len(meals) > 20:`.
  - Return value/shape for `return f"I couldn’t load the menu ({data.get('error')})."`; `return "No meals/menu items are registered yet."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L572` `return f"I couldn’t load the menu ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.
    - `L583` `extra += f" ({'active' if active else 'inactive'})"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L587` `lines.append(f"- …and {len(meals) - 20} more.")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_fmt_rate_plans` — missed `1`
- Function/source range: `591-604`.
- Uncovered lines: `593`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not plans:`; `for p in plans[:30]:`.
  - Return value/shape for `return f"I couldn’t load rate plans ({data.get('error')})."`; `return "No rate plans found."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L593` `return f"I couldn’t load rate plans ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_integrity` — missed `1`
- Function/source range: `671-697`.
- Uncovered lines: `673`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if "backup_restore" in data or "consistency" in data or "readiness" in data:`; `if ok:`; `if isinstance(issues, list) and issues:`; `for it in issues[:12]:`; `elif issues:`; `for k, v in data.items():`; `if k == "ok":`.
  - Return value/shape for `return f"I couldn’t run the integrity/health check ({data.get('error')})."`; `return _fmt_health_diagnostics(data)`; `return "Ledger/data integrity check: **OK** — no issues reported by the current read-only checks (real data)."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L673` `return f"I couldn’t run the integrity/health check ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_recent_activity` — missed `2`
- Function/source range: `700-718`.
- Uncovered lines: `702`, `717`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not rows:`; `for r in rows[:20]:`; `if len(rows) > 20:`.
  - Return value/shape for `return f"I couldn’t load recent activity ({data.get('error')})."`; `return "No recent audit/activity entries found."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L702` `return f"I couldn’t load recent activity ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.
    - `L717` `lines.append(f"- …and {len(rows) - 20} more.")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_fmt_activities_catalog` — missed `3`
- Function/source range: `721-739`.
- Uncovered lines: `723`, `726`, `737`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not items:`; `for a in items[:25]:`; `if len(items) > 25:`.
  - Return value/shape for `return f"I couldn’t load activities ({data.get('error')})."`; `return (`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L723` `return f"I couldn’t load activities ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.
    - `L726` `return (` → Reach this return; assert exact value/fields + boundary.
    - `L737` `lines.append(f"- …and {len(items) - 25} more.")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_fmt_activity_stats` — missed `3`
- Function/source range: `742-756`.
- Uncovered lines: `744`, `747`, `755`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not stats:`; `for s in stats[:20]:`; `if len(stats) > 20:`.
  - Return value/shape for `return f"I couldn’t load activity stats ({data.get('error')})."`; `return "No activity/trip statistics available yet."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L744` `return f"I couldn’t load activity stats ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.
    - `L747` `return "No activity/trip statistics available yet."` → Reach this return; assert exact value/fields + boundary.
    - `L755` `lines.append(f"- …and {len(stats) - 20} more.")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_fmt_activity_bookings` — missed `3`
- Function/source range: `759-773`.
- Uncovered lines: `761`, `764`, `772`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not bookings:`; `for b in bookings[:20]:`; `if len(bookings) > 20:`.
  - Return value/shape for `return f"I couldn’t load activity bookings ({data.get('error')})."`; `return "No booked activities/trips found for the selected filter (real data)."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L761` `return f"I couldn’t load activity bookings ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.
    - `L764` `return "No booked activities/trips found for the selected filter (real data)."` → Reach this return; assert exact value/fields + boundary.
    - `L772` `lines.append(f"- …and {len(bookings) - 20} more.")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_fmt_reservation` — missed `5`
- Function/source range: `776-822`.
- Uncovered lines: `778`, `811`, `814`, `819`, `821`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if "breakdown" in data or ("balance" in data and "reservation_id" in data):`; `if bd:`; `for k, label in [`; `if bd.get(k) is not None:`; `for k, label in [`; `if data.get(k) is not None:`; `for k, label in [("agreed_nightly_rate", "Nightly rate"), ("tax_amount", "Tax")]:`.
  - Return value/shape for `return f"I couldn’t load the reservation ({data.get('error')})."`; `return "\n".join(lines)`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L778` `return f"I couldn’t load the reservation ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.
    - `L811` `lines.append(f"- {label}: {data.get(k)}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L814` `lines.append(f"- {label}: {_fmt_money(data.get(k))}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L819` `lines.append(f"- POS/activity items: {data.get('pos_count')}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L821` `lines.append(f"- Notes: {_short(data.get('notes'), 140)}")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_fmt_guest_search` — missed `2`
- Function/source range: `825-841`.
- Uncovered lines: `827`, `839`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not guests:`; `for g in guests[:10]:`; `if len(guests) > 10:`.
  - Return value/shape for `return f"I couldn’t search guests ({data.get('error')})."`; `return f"I couldn’t find any guests matching “{q}” in the real records. Try a different name/phone/email fragment or a g`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L827` `return f"I couldn’t search guests ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.
    - `L839` `lines.append(f"- …and {len(guests) - 10} more.")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_fmt_guest_profile` — missed `3`
- Function/source range: `844-865`.
- Uncovered lines: `846`, `849`, `855`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not g and data.get("id"):`; `if g.get("notes"):`; `if recents:`; `for r in recents[:5]:`.
  - Return value/shape for `return f"I couldn’t load that guest profile ({data.get('error')})."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L846` `return f"I couldn’t load that guest profile ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.
    - `L849` `g = data` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L855` `lines.append(f"- Notes: {_short(g.get('notes'), 160)}")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_fmt_guest_last_visit` — missed `2`
- Function/source range: `868-896`.
- Uncovered lines: `870`, `895`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not data.get("found") and not data.get("last_visit"):`; `if rid:`; `if lv.get("room_number") or lv.get("room_id"):`; `if lv.get("check_in_date") or lv.get("check_out_date"):`; `if lv.get("agreed_nightly_rate") is not None:`; `if lv.get("source"):`.
  - Return value/shape for `return f"I couldn’t load the last visit ({data.get('error')})."`; `return f"I couldn’t find a last visit for guest #{gid} in the real records (no eligible reservations)."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L870` `return f"I couldn’t load the last visit ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.
    - `L895` `lines.append(f"- Source: {lv.get('source')}")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_fmt_guest_top_items` — missed `1`
- Function/source range: `899-924`.
- Uncovered lines: `901`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not data.get("found") and not data.get("items"):`; `if rid:`; `if not items:`; `for i, it in enumerate(items[:10], 1):`; `if it.get("gross_spend") is not None or it.get("gross") is not None`.
  - Return value/shape for `return f"I couldn’t load top ordered items ({data.get('error')})."`; `return f"Guest #{gid}’s last visit (Res #{rid}) has no non-voided POS/activity orders recorded."`; `return f"I couldn’t determine last-visit orders for guest #{gid} (no eligible last visit found)."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L901` `return f"I couldn’t load top ordered items ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_guest_last_visit_spend` — missed `1`
- Function/source range: `927-963`.
- Uncovered lines: `929`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if rid:`; `if bd:`; `for k, label in [`; `if bd.get(k) is not None:`; `elif data.get("spend") is not None:`; `if items:`; `for it in items[:5]`.
  - Return value/shape for `return f"I couldn’t load last-visit spend ({data.get('error')})."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L929` `return f"I couldn’t load last-visit spend ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_guest_portfolio` — missed `1`
- Function/source range: `966-1008`.
- Uncovered lines: `992`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if trips:`; `for t in trips[:8]:`; `if len(trips) > 8:`; `if top:`.
  - Return value/shape for `return f"I couldn’t load the guest portfolio ({data.get('error')})."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L992` `lines.append(` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_fmt_decision_support` — missed `1`
- Function/source range: `1011-1055`.
- Uncovered lines: `1013`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if isinstance(ds, dict):`; `for k in ("kpis", "signals", "strengths", "risks", "recommendations", "summary"):`; `if v is None:`; `if isinstance(v, list) and v:`; `for it in v[:8]:`; `elif isinstance(v, dict) and v:`; `for kk, vv in list(v.items())[:8]:`.
  - Return value/shape for `return f"I couldn’t load decision support ({data.get('error')})."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L1013` `return f"I couldn’t load decision support ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_proactive_suggestions` — missed `16`
- Function/source range: `1058-1190`.
- Uncovered lines: `1091`, `1111-1116`, `1118`, `1120-1121`, `1132`, `1145-1146`, `1177-1178`, `1187`.
- What to test:
  - Branch matrix for `if intent == "outstanding_balances":`; `if count > 0:`; `elif intent in ("reservation_balance", "guest_balance"):`; `if rid and bal is not None and float(bal or 0) > 0:`; `elif intent in (`; `elif intent == "inventory_alerts":`; `if a.get("low") or a.get("negative"):`; `elif intent == "property_stats":`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return out[:2]`.
  - Missed-line implementation checklist:
    - `L1091` `sug.append("Want to check batches expiring soon or top-selling items?")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1111` `gid = ((d.get("guest") or {}).get("id")) or d.get("guest_id")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1112` `outst = ((d.get("stats") or {}).get("total_outstanding")) or 0` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1113` `if outst and float(outst) > 0:` → Test condition true + false; assert branch output/side effect.
    - `L1114` `sug.append("This guest has an outstanding balance — want details on which reservation is due?")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1115` `elif gid:` → Test preceding conditions false + this condition true + this false.
    - `L1116` `sug.append(f"Want to see booked activities/trips for guest #{gid}?")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1118` `sug.append("Want to see this guest’s booked activities or last visit details?")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1120` `if d.get("guests"):` → Test condition true + false; assert branch output/side effect.
    - `L1121` `sug.append("Tell me the guest ID to open their full portfolio or last visit.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1132` `sug.append("Want the guest portfolio or related reservation group details?")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1145` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1146` `logger.debug(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1177` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1178` `logger.debug(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1187` `continue` → Include item that triggers skip + valid item; assert only valid side effect.

### `_apply_proactive` — missed `2`
- Function/source range: `1304-1324`.
- Uncovered lines: `1308`, `1323`.
- What to test:
  - Branch matrix for `if not ans:`; `if low.startswith(("i couldn’t", "i couldn't", "error:", "failed")):`; `if not sugg:`; `if any(k in tail for k in ("want ", "would you like", "can i ", "shall i ", "if you need", "ask me")):`; `if not pick:`.
  - Return value/shape for `return answer`; `return answer`; `return answer`; `return answer`; `return answer`.
  - Missed-line implementation checklist:
    - `L1308` `return answer` → Reach this return; assert exact value/fields + boundary.
    - `L1323` `return answer` → Reach this return; assert exact value/fields + boundary.

### `_fmt_reservation_search` — missed `1`
- Function/source range: `1327-1355`.
- Uncovered lines: `1329`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not rows:`; `for r in rows[:20]:`; `if src:`; `if seg:`; `if len(rows) > 20:`.
  - Return value/shape for `return f"I couldn’t search reservations ({data.get('error')})."`; `return "I didn’t find reservations matching that (real records). Try a different guest name, reservation ID, status, sou`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L1329` `return f"I couldn’t search reservations ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_inventory_search` — missed `1`
- Function/source range: `1358-1384`.
- Uncovered lines: `1360`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not items:`; `for it in items[:25]:`; `if sku:`; `if code:`; `if len(items) > 25:`.
  - Return value/shape for `return f"I couldn’t search inventory ({data.get('error')})."`; `return "I didn’t find matching inventory items/products (real records). Try a different name/category/SKU/barcode or sto`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L1360` `return f"I couldn’t search inventory ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_inventory_item_details` — missed `3`
- Function/source range: `1387-1422`.
- Uncovered lines: `1389`, `1416-1417`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not it:`; `for k, label in [`; `if k in it and it.get(k) not in (None, ""):`; `if k in ("selling_price", "unit_cost") and isinstance(v, (int, float, str)):`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return f"I couldn’t load that inventory item ({data.get('error')})."`; `return "No inventory item details found."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L1389` `return f"I couldn’t load that inventory item ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.
    - `L1416` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1417` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `_fmt_walkin_sales_summary` — missed `1`
- Function/source range: `1425-1462`.
- Uncovered lines: `1427`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if pos:`; `for p in pos[:12]:`; `if len(pos) > 12:`; `if pays:`; `for p in pays[:10]:`; `if len(pays) > 10:`; `if note:`.
  - Return value/shape for `return f"I couldn’t load walk-in sales ({data.get('error')})."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L1427` `return f"I couldn’t load walk-in sales ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_payments_summary` — missed `1`
- Function/source range: `1465-1484`.
- Uncovered lines: `1467`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if walkin:`; `if by:`; `for m in by:`.
  - Return value/shape for `return f"I couldn’t load payments summary ({data.get('error')})."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L1467` `return f"I couldn’t load payments summary ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_reservation_groups` — missed `1`
- Function/source range: `1487-1507`.
- Uncovered lines: `1489`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not groups:`; `for g in groups[:15]:`; `for m in (g.get("members") or [])[:5]:`; `if len(g.get("members") or []) > 5:`; `if len(groups) > 15:`.
  - Return value/shape for `return f"I couldn’t load reservation groups ({data.get('error')})."`; `return "No reservation groups found (real records). You can create/manage groups from Reservations → Groups."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L1489` `return f"I couldn’t load reservation groups ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_packages_list` — missed `1`
- Function/source range: `1510-1526`.
- Uncovered lines: `1512`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not pkgs:`; `for p in pkgs[:20]:`; `if p.get("description"):`; `if len(pkgs) > 20:`.
  - Return value/shape for `return f"I couldn’t load packages ({data.get('error')})."`; `return "No packages/bundles found. You can manage them in Settings → Packages & Bundles."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L1512` `return f"I couldn’t load packages ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_cash_shifts` — missed `1`
- Function/source range: `1529-1559`.
- Uncovered lines: `1531`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if open_shift:`; `if movs:`; `for m in movs[:8]:`; `if shifts:`; `for s in shifts[:10]:`; `if s.get("counted_cash") is not None`.
  - Return value/shape for `return f"I couldn’t load cash shifts ({data.get('error')})."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L1531` `return f"I couldn’t load cash shifts ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_night_audit_runs` — missed `3`
- Function/source range: `1562-1578`.
- Uncovered lines: `1564`, `1573-1574`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not runs:`; `for r in runs[:10]:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return f"I couldn’t load night audit runs ({data.get('error')})."`; `return "No night audit runs recorded yet (advisory snapshots). You can run one from Accounting → Night Audit."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L1564` `return f"I couldn’t load night audit runs ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.
    - `L1573` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1574` `exc_n = 0` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_fmt_room_blocks` — missed `1`
- Function/source range: `1581-1594`.
- Uncovered lines: `1583`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not blocks:`; `for b in blocks[:25]:`; `if len(blocks) > 25:`.
  - Return value/shape for `return f"I couldn’t load room blocks ({data.get('error')})."`; `return "No room blocks (OOO/OOS) found for the selected scope."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L1583` `return f"I couldn’t load room blocks ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_housekeeping_tasks` — missed `1`
- Function/source range: `1597-1627`.
- Uncovered lines: `1599`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not tasks:`; `for t in tasks[:25]:`; `if t.get("priority"):`; `if t.get("assignee"):`; `if t.get("due_at"):`; `if t.get("reservation_id"):`; `if t.get("room_housekeeping_status"):`.
  - Return value/shape for `return f"I couldn’t load housekeeping tasks ({data.get('error')})."`; `return "No housekeeping tasks found. Tasks and room blocks can be managed from Housekeeping."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L1599` `return f"I couldn’t load housekeeping tasks ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_reservation_packages_applied` — missed `1`
- Function/source range: `1630-1647`.
- Uncovered lines: `1632`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not rows:`; `for p in rows[:20]:`; `if p.get("item_count"):`; `if len(rows) > 20:`.
  - Return value/shape for `return f"I couldn’t load reservation packages ({data.get('error')})."`; `return f"No packages applied to reservation #{rid} (grounded)." if rid else "No applied packages found."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L1632` `return f"I couldn’t load reservation packages ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_reservation_group_detail` — missed `1`
- Function/source range: `1650-1674`.
- Uncovered lines: `1652`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not g:`; `if contact:`; `if g.get("notes"):`; `for m in (g.get("members") or [])[:20]:`; `if len(g.get("members") or []) > 20:`.
  - Return value/shape for `return f"I couldn’t load reservation group ({data.get('error')})."`; `return "Reservation group not found."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L1652` `return f"I couldn’t load reservation group ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_housekeeping_ops_report` — missed `1`
- Function/source range: `1677-1683`.
- Uncovered lines: `1679`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if isinstance(rep, str) and rep.strip():`.
  - Return value/shape for `return f"I couldn’t load housekeeping ops report ({data.get('error')})."`; `return rep if len(rep) <= 4000 else rep[:4000] + "\n…"`; `return "No housekeeping operations report available."`.
  - Missed-line implementation checklist:
    - `L1679` `return f"I couldn’t load housekeeping ops report ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_rate_rules_list` — missed `1`
- Function/source range: `1686-1719`.
- Uncovered lines: `1688`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not rules:`; `for r in rules[:25]:`; `if r.get("room_type"):`; `if r.get("source"):`; `if r.get("market_segment"):`; `if r.get("rate_plan_id") or r.get("rate_plan_name"):`; `if r.get("start_date") or r.get("end_date"):`.
  - Return value/shape for `return f"I couldn’t load rate rules ({data.get('error')})."`; `return "No rate rules found. Pricing rules can be managed in Settings → Rate Plans & Pricing Rules."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L1688` `return f"I couldn’t load rate rules ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_service_catalog_list` — missed `1`
- Function/source range: `1722-1737`.
- Uncovered lines: `1724`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not items:`; `for it in items[:30]:`; `if len(items) > 30:`.
  - Return value/shape for `return f"I couldn’t load service catalog ({data.get('error')})."`; `return "No service catalog items found. Manage extras in Settings → Service Catalog."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L1724` `return f"I couldn’t load service catalog ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_discount_vouchers_list` — missed `1`
- Function/source range: `1740-1757`.
- Uncovered lines: `1742`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not items:`; `for v in items[:30]:`; `if len(items) > 30:`.
  - Return value/shape for `return f"I couldn’t load discount vouchers ({data.get('error')})."`; `return "No discount vouchers found. Manage vouchers in Settings → Discount Vouchers."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L1742` `return f"I couldn’t load discount vouchers ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_approvals_list` — missed `2`
- Function/source range: `1760-1788`.
- Uncovered lines: `1762`, `1784`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not items:`; `for a in items[:30]:`; `if a.get("action_key"):`; `if a.get("entity_type") or a.get("entity_id"):`; `if a.get("requested_by"):`; `if a.get("created_at"):`; `if a.get("executed_at"):`.
  - Return value/shape for `return f"I couldn’t load approvals ({data.get('error')})."`; `return "No approval requests found" + (`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L1762` `return f"I couldn’t load approvals ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.
    - `L1784` `bits.append("executed")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_fmt_approval_detail` — missed `1`
- Function/source range: `1791-1820`.
- Uncovered lines: `1793`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if not a:`; `for k, label in [`; `if a.get(k) not in (None, ""):`; `if a.get("reason"):`; `if a.get("decision_notes"):`; `if a.get("execution_notes"):`; `if a.get("request_json"):`.
  - Return value/shape for `return f"I couldn’t load approval details ({data.get('error')})."`; `return "No approval details available."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L1793` `return f"I couldn’t load approval details ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.

### `_fmt_reservation_financial_integrity` — missed `2`
- Function/source range: `1823-1863`.
- Uncovered lines: `1825`, `1862`.
- What to test:
  - Branch matrix for `if data.get("error"):`; `if bd:`; `if bd.get("allocation_summary") and bd["allocation_summary"].get("payments_with_allocation"):`; `if issues:`; `for it in issues[:10]:`; `if isinstance(it, dict):`; `if len(issues) > 10:`; `if warnings:`.
  - Return value/shape for `return f"I couldn’t verify reservation financial integrity ({data.get('error')})."`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L1825` `return f"I couldn’t verify reservation financial integrity ({data.get('error')})."` → Reach this return; assert exact value/fields + boundary.
    - `L1862` `lines.append(f"
  - …and {len(warnings) - 10} more")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_local_talking_rephrase` — missed `1`
- Function/source range: `2030-2057`.
- Uncovered lines: `2056`.
- What to test:
  - Branch matrix for `if cr.get("needs_clarification") or intent == "ambiguous_needs_clarification":`; `if core_answer:`; `if not ans.lower().startswith(("sure", "of course", "i can help", "happy to")):`; `if core_answer:`; `if not formatted:`.
  - Return value/shape for `return ans`; `return "Sure — I can help with that. Could you share a bit more detail so I can answer from real app data?"`; `return core_answer`; `return "I can help with that using real app data. What would you like to know?"`; `return _apply_proactive(intent, data if isinstance(data, dict) else {}, formatted)`.
  - Missed-line implementation checklist:
    - `L2056` `return "I can help with that using real app data. What would you like to know?"` → Reach this return; assert exact value/fields + boundary.
## `src/app_core/assistant/memory.py`

- Covered `114/145`; missed **31**; `78.62%`.

### `_enabled` — missed `2`
- Function/source range: `31-35`.
- Uncovered lines: `34-35`.
- What to test:
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return str(services.get_setting("assistant_session_memory_enabled", "true")).lower() == "true"`; `return True`.
  - Missed-line implementation checklist:
    - `L34` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L35` `return True` → Reach this return; assert exact value/fields + boundary.

### `_ttl_minutes` — missed `2`
- Function/source range: `38-42`.
- Uncovered lines: `41-42`.
- What to test:
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return max(5, min(int(services.get_setting("assistant_session_memory_ttl_minutes", "120") or 120), 24 * 60))`; `return 120`.
  - Missed-line implementation checklist:
    - `L41` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L42` `return 120` → Reach this return; assert exact value/fields + boundary.

### `_redact_pii` — missed `1`
- Function/source range: `45-51`.
- Uncovered lines: `47`.
- What to test:
  - Branch matrix for `if not text:`.
  - Return value/shape for `return text`; `return v`.
  - Missed-line implementation checklist:
    - `L47` `return text` → Reach this return; assert exact value/fields + boundary.

### `_sanitize` — missed `5`
- Function/source range: `54-76`.
- Uncovered lines: `56`, `58`, `65`, `69`, `76`.
- What to test:
  - Branch matrix for `if depth > 4:`; `if _SENSITIVE_RE.search(str(key or "")):`; `if isinstance(value, dict):`; `for k, v in list(value.items())[:40]:`; `if isinstance(value, list):`; `if isinstance(value, str):`; `if len(v) > 300:`; `if _SENSITIVE_RE.search(v):`.
  - Return value/shape for `return "<max_depth>"`; `return "<redacted>"`; `return out`; `return [_sanitize(v, key, depth + 1) for v in value[:30]]`; `return "<redacted>"`.
  - Missed-line implementation checklist:
    - `L56` `return "<max_depth>"` → Reach this return; assert exact value/fields + boundary.
    - `L58` `return "<redacted>"` → Reach this return; assert exact value/fields + boundary.
    - `L65` `return [_sanitize(v, key, depth + 1) for v in value[:30]]` → Reach this return; assert exact value/fields + boundary.
    - `L69` `v = v[:297] + "..."` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L76` `return _sanitize(str(value)[:300], key, depth + 1)` → Reach this return; assert exact value/fields + boundary.

### `load_for_chat` — missed `7`
- Function/source range: `85-131`.
- Uncovered lines: `104`, `108`, `110-111`, `114`, `130-131`.
- What to test:
  - Branch matrix for `if not _enabled():`; `if not sid:`; `if not row:`; `if exp:`; `if exp_dt.tzinfo is None:`; `if exp_dt < _now():`; `if not isinstance(mem, dict):`; `for k in ("reservation_id", "guest_id", "room_id", "activity_id", "date_start", "date_end"):`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return {}`; `return {}`; `return {}`; `return {}`; `return {}`.
  - Missed-line implementation checklist:
    - `L104` `exp_dt = exp_dt.replace(tzinfo=timezone.utc)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L108` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L110` `clear_session(sid)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L111` `return {}` → Reach this return; assert exact value/fields + boundary.
    - `L114` `return {}` → Reach this return; assert exact value/fields + boundary.
    - `L130` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L131` `return {}` → Reach this return; assert exact value/fields + boundary.

### `update_after_chat` — missed `11`
- Function/source range: `134-198`.
- Uncovered lines: `136`, `147-149`, `159`, `172-175`, `197-198`.
- What to test:
  - Branch matrix for `if not _enabled():`; `if not sid:`; `if row:`; `if not isinstance(existing, dict):`; `for k in ("reservation_id", "guest_id", "room_id", "activity_id", "date_start", "date_end"):`; `if v is not None and v != "":`; `if res.get("resolved_guest_id") is not None and res.get("resolved_guest_id") != "":`; `if isinstance(res.get("proposed_action"), dict):`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return`; `return`; `return`.
  - Missed-line implementation checklist:
    - `L136` `return` → Reach this return; assert exact value/fields + boundary.
    - `L147` `existing = json.loads(row["memory_json"] or "{}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L148` `if not isinstance(existing, dict):` → Test condition true + false; assert branch output/side effect.
    - `L149` `existing = {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L159` `mem["last_guest_id"] = _sanitize(res.get("resolved_guest_id"), "guest_id")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L172` `for k in ["last_message_preview", "last_proposed_action"]:` → Test empty + one + many iterations; assert skipped and processed items.
    - `L173` `mem.pop(k, None)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L174` `raw = json.dumps(mem, ensure_ascii=False, default=str)[:12000]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L175` `mem = json.loads(raw) if raw.startswith("{") else {"trimmed": True}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L197` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L198` `return` → Reach this return; assert exact value/fields + boundary.

### `clear_session` — missed `3`
- Function/source range: `201-210`.
- Uncovered lines: `204`, `209-210`.
- What to test:
  - Branch matrix for `if not sid:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return`.
  - Missed-line implementation checklist:
    - `L204` `return` → Reach this return; assert exact value/fields + boundary.
    - `L209` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L210` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
## `src/app_core/assistant/model_ops.py`

- Covered `695/758`; missed **63**; `91.69%`.

### `is_approved_model_path` — missed `6`
- Function/source range: `130-162`.
- Uncovered lines: `143-144`, `148-149`, `160-161`.
- What to test:
  - Branch matrix for `for a in roots:`; `if sp == ap or sp.startswith(ap + os.sep):`; `if allow_existing_anywhere:`; `if os.environ.get("PYTEST_CURRENT_TEST"):`; `if sp == tps or sp.startswith(tps + os.sep):`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return False`; `return True`; `return p.exists() and p.is_file()`; `return False`; `return True`.
  - Missed-line implementation checklist:
    - `L143` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L144` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L148` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L149` `return False` → Reach this return; assert exact value/fields + boundary.
    - `L160` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L161` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `start_bundle_pull_job` — missed `6`
- Function/source range: `722-770`.
- Uncovered lines: `743-744`, `747`, `768-770`.
- What to test:
  - Branch matrix for `if test_env:`.
  - Exception fallback for `except Exception as e:`; `except Exception:`; `except Exception:`; `except Exception as e:`; `except Exception:`.
  - Return value/shape for `return {"ok": True, "job_id": jid, "bundle_id": bid, "status": "skipped", "reason": "test_env"}`; `return {"ok": True, "job_id": jid, "bundle_id": bid, "status": "running"}`.
  - Missed-line implementation checklist:
    - `L743` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L744` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L747` `update_job(jid, status="running")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L768` `t = threading.Thread(target=_run, daemon=True, name=f"assistant-model-pull-{jid}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L769` `t.start()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L770` `return {"ok": True, "job_id": jid, "bundle_id": bid, "status": "running"}` → Reach this return; assert exact value/fields + boundary.

### `_run` — missed `27`
- Function/source range: `749-766`.
- Uncovered lines: `749-751`, `753-756`, `759-766`, `1045-1046`, `1059-1060`, `1066-1067`, `1101-1102`, `1107-1108`, `1114-1115`.
- What to test:
  - Exception fallback for `except Exception:`; `except Exception as e:`; `except Exception:`.
  - Missed-line implementation checklist:
    - `L749` `def _run():` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L750` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L751` `from . import model_pull` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L753` `res = model_pull.pull_bundle_on_startup(bundle_id=bid)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L754` `ok = not res.get("failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L755` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L756` `update_job(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L759` `_audit("assistant_model_pull_job", bid, {"job_id": jid, "ok": ok, "actor": actor})` → Assert audit/ledger row + exact amounts + void/idempotency + rollback.
    - `L760` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L761` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L762` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L763` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L764` `update_job(jid, status="failed", error=str(e))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L765` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L766` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1045` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1046` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1059` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1060` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1066` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1067` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1101` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1102` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1107` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1108` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1114` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1115` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `create_job` — missed `1`
- Function/source range: `776-811`.
- Uncovered lines: `809`.
- What to test:
  - Branch matrix for `if lastrowid is None:`.
  - Return value/shape for `return get_job(jid) or {"id": jid}`.
  - Missed-line implementation checklist:
    - `L809` `raise TypeError("int() argument must be a string, a bytes-like object or a real number, not 'NoneType'")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `_job_with_lineage` — missed `1`
- Function/source range: `857-878`.
- Uncovered lines: `860`.
- What to test:
  - Branch matrix for `if isinstance(raw_cfg, dict):`; `if not lineage:`.
  - Return value/shape for `return d`.
  - Missed-line implementation checklist:
    - `L860` `cfg: dict[str, Any] = raw_cfg` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `mark_job_failed` — missed `1`
- Function/source range: `907-917`.
- Uncovered lines: `910`.
- What to test:
  - Branch matrix for `if not job:`; `if status in {"success", "failed", "cancelled", "canceled"}:`.
  - Return value/shape for `return {"ok": False, "error": "job_not_found", "job_id": int(job_id)}`; `return {"ok": False, "error": "job_not_mutable", "job_id": int(job_id), "status": status}`; `return {"ok": True, "job": updated}`.
  - Missed-line implementation checklist:
    - `L910` `return {"ok": False, "error": "job_not_found", "job_id": int(job_id)}` → Reach this return; assert exact value/fields + boundary.

### `redirect_request` — missed `1`
- Function/source range: `925-929`.
- Uncovered lines: `929`.
- What to test:
  - Branch matrix for `if not ok:`.
  - Return value/shape for `return super().redirect_request(req, fp, code, msg, headers, newurl)`.
  - Missed-line implementation checklist:
    - `L929` `return super().redirect_request(req, fp, code, msg, headers, newurl)` → Reach this return; assert exact value/fields + boundary.

### `_safe_download` — missed `1`
- Function/source range: `920-962`.
- Uncovered lines: `933`.
- What to test:
  - Branch matrix for `if not ok:`; `if not ok:`; `while True:`; `if not chunk:`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return super().redirect_request(req, fp, code, msg, headers, newurl)`; `return {"downloaded_bytes": downloaded, "total_bytes": total, "sha256": h.hexdigest()}`.
  - Missed-line implementation checklist:
    - `L933` `raise ValueError(f"url_not_allowed:{why}")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `start_model_download_job` — missed `4`
- Function/source range: `965-1143`.
- Uncovered lines: `997`, `1134-1136`.
- What to test:
  - Branch matrix for `if not mid:`; `if not ok:`; `if not expected or len(expected) < 32:`; `if not is_approved_model_path(final_path):`; `if got != expected:`; `if tmp_path and tmp_path.exists():`; `if test_env:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`; `except Exception as e:`.
  - Return value/shape for `return {"ok": False, "error": "model_id_required", "message": "Model ID is required."}`; `return {"ok": False, "error": "url_not_allowed", "reason": why, "message": f"Download URL not allowed: {why}"}`; `return {`; `return {`; `return`.
  - Missed-line implementation checklist:
    - `L997` `return {` → Reach this return; assert exact value/fields + boundary.
    - `L1134` `t = threading.Thread(target=_run, daemon=True, name=f"assistant-model-download-{jid}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1135` `t.start()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1136` `return {` → Reach this return; assert exact value/fields + boundary.

### `run_eval` — missed `15`
- Function/source range: `1162-1271`.
- Uncovered lines: `1176-1177`, `1185-1186`, `1198-1199`, `1212-1213`, `1221-1222`, `1230-1231`, `1239-1240`, `1268`.
- What to test:
  - Branch matrix for `if lastrowid is None:`.
  - Exception fallback for `except Exception as e:`; `except Exception as e:`; `except Exception as e:`; `except Exception as e:`; `except Exception as e:`.
  - Return value/shape for `return {"id": eid, "model_id": model_id, "passed": passed, "metrics": metrics, "checks": checks}`.
  - Missed-line implementation checklist:
    - `L1176` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1177` `add("safety_secret_deny", False, e)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1185` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1186` `add("grounded_intent_routing", False, e)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1198` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1199` `add("sensitive_requires_confirmation", False, e)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1212` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1213` `add("write_proposal_not_executed", False, e)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1221` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1222` `add("business_map_ranked", False, e)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1230` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1231` `add("playbook_relevance", False, e)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1239` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1240` `add("policy_config_valid", False, e)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1268` `raise TypeError("int() argument must be a string, a bytes-like object or a real number, not 'NoneType'")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
## `src/app_core/assistant/model_pull.py`

- Covered `222/252`; missed **30**; `88.10%`.

### `_apply` — missed `2`
- Function/source range: `114-127`.
- Uncovered lines: `122-123`.
- What to test:
  - Branch matrix for `if not rel:`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return`.
  - Missed-line implementation checklist:
    - `L122` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L123` `logger.debug("assistant models: could not set env %s", env_key, exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `pull_bundle_on_startup` — missed `25`
- Function/source range: `142-249`.
- Uncovered lines: `176-178`, `188-189`, `193-195`, `197-198`, `208`, `212-215`, `220-221`, `225-227`, `232-234`, `239-240`.
- What to test:
  - Branch matrix for `if _is_test_env():`; `if _is_disabled():`; `if b is None:`; `if not isinstance(manifest, dict):`; `if not files:`; `if targets:`; `if bid == "cocamp":`; `for entry in files:`.
  - Exception fallback for `except Exception:`; `except Exception as exc:`; `except ValueError as exc:`; `except Exception as exc:`; `except Exception:`.
  - Return value/shape for `return {`; `return summary`; `return summary`; `return summary`; `return summary`.
  - Missed-line implementation checklist:
    - `L176` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L177` `bid = bundle_id or "cocamp"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L178` `repo = (repo_url or _setting("assistant_models_repo", DEFAULT_REPO_URL)).rstrip("/")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L188` `logger.warning("assistant models: manifest from %s is not a JSON object", manifest_url)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L189` `return summary` → Reach this return; assert exact value/fields + boundary.
    - `L193` `targets = _model_targets(manifest)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L194` `if targets:` → Test condition true + false; assert branch output/side effect.
    - `L195` `files = [{"path": p} for p in targets.values()]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L197` `logger.info("assistant models: manifest from %s lists no files", manifest_url)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L198` `return summary` → Reach this return; assert exact value/fields + boundary.
    - `L208` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L212` `except ValueError as exc:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L213` `summary["failed"].append(rel)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L214` `logger.warning("assistant models: %s", exc)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L215` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L220` `summary["skipped"].append(rel)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L221` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L225` `digest = hashlib.sha256(data).hexdigest()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L226` `if digest != expected:` → Test condition true + false; assert branch output/side effect.
    - `L227` `raise ValueError(` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L232` `except Exception as exc:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L233` `summary["failed"].append(rel)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L234` `logger.warning("assistant models: download failed for %s: %s", rel, exc)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L239` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L240` `logger.exception("assistant models: failed to apply pulled model paths")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `pull_models_on_startup` — missed `1`
- Function/source range: `252-328`.
- Uncovered lines: `288`.
- What to test:
  - Branch matrix for `if _is_test_env():`; `if _is_disabled():`; `if not isinstance(manifest, dict):`; `if not files:`; `for entry in files:`; `if not rel:`; `if dest.exists() and expected and _sha256(dest).lower() == expected:`; `if expected:`.
  - Exception fallback for `except Exception as exc:`; `except ValueError as exc:`; `except Exception as exc:`; `except Exception:`.
  - Return value/shape for `return {`; `return summary`; `return summary`; `return summary`; `return summary`.
  - Missed-line implementation checklist:
    - `L288` `continue` → Include item that triggers skip + valid item; assert only valid side effect.

### `_run` — missed `2`
- Function/source range: `337-350`.
- Uncovered lines: `347-348`.
- What to test:
  - Branch matrix for `if get_active_bundle_id() != COCAMP_BUNDLE_ID:`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Missed-line implementation checklist:
    - `L347` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L348` `logger.debug("assistant models: active bundle pull failed", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
## `src/app_core/assistant/nlu.py`

- Covered `223/245`; missed **22**; `91.02%`.

### `rule_classify` — missed `6`
- Function/source range: `870-1183`.
- Uncovered lines: `995`, `1008`, `1046`, `1054`, `1149`, `1169`.
- What to test:
  - Branch matrix for `if re.fullmatch(r"(hi|hello|hey|good morning|good afternoon|good evening|thanks|thank you|thx|yo)[!.\s]*", tl) or (`; `if not (rid or gid or gq or slots.get("report_kind")):`; `if _has_any(`; `if re.fullmatch(r"[a-z0-9&/\-']{1,5}", c) or c in ("hi", "hey", "pl", "vat", "adr", "kpi", "occ", "pnl"):`; `for intent, (w, cues) in _INTENT_CUES.items():`; `for c in cues:`; `if _cue_match(c, tl):`; `for c in cues[:8]:`.
  - Return value/shape for `return {"intent": "greeting_smalltalk", "confidence": 0.95, "slots": slots, "router": "rules"}`; `return {"intent": "unsupported_or_unsafe", "confidence": 0.97, "slots": slots, "router": "rules"}`; `return re.search(r"(?<![a-z0-9])" + re.escape(c) + r"(?![a-z0-9])", tl) is not None`; `return c in tl`; `return {"intent": "report_pl", "confidence": 0.5, "slots": slots, "router": "rules"}`.
  - Missed-line implementation checklist:
    - `L995` `scores["guest_last_visit"] += 0.5` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1008` `scores["reservation_packages_applied"] += max(scores.get("packages_list", 0), 1.0) + 0.5` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1046` `scores["ambiguous_needs_clarification"] += 1.1` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1054` `scores["ambiguous_needs_clarification"] += 1.0` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1149` `return {"intent": "guest_search", "confidence": 0.5, "slots": slots, "router": "rules"}` → Reach this return; assert exact value/fields + boundary.
    - `L1169` `low = True` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_semantic_available` — missed `2`
- Function/source range: `1191-1198`.
- Uncovered lines: `1197-1198`.
- What to test:
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return True`; `return False`.
  - Missed-line implementation checklist:
    - `L1197` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1198` `return False` → Reach this return; assert exact value/fields + boundary.

### `_get_semantic_index` — missed `2`
- Function/source range: `1201-1227`.
- Uncovered lines: `1206`, `1221`.
- What to test:
  - Branch matrix for `if _SEMANTIC_INDEX is not None:`; `if not _semantic_available():`; `for intent, (_w, cues) in _INTENT_CUES.items():`; `for cue in cues:`; `if c:`; `if not texts:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return _SEMANTIC_INDEX`; `return None`; `return None`; `return _SEMANTIC_INDEX`; `return None`.
  - Missed-line implementation checklist:
    - `L1206` `return None` → Reach this return; assert exact value/fields + boundary.
    - `L1221` `return None` → Reach this return; assert exact value/fields + boundary.

### `semantic_classify` — missed `3`
- Function/source range: `1230-1260`.
- Uncovered lines: `1258-1260`.
- What to test:
  - Branch matrix for `if idx is None or _SEMANTIC_MODEL is None:`; `for i in ranked_idx:`; `if margin < 0.05:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return None`; `return {`; `return None`.
  - Missed-line implementation checklist:
    - `L1258` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1259` `logger.debug("semantic classify failed", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1260` `return None` → Reach this return; assert exact value/fields + boundary.

### `_fuse_rule_semantic` — missed `1`
- Function/source range: `1263-1290`.
- Uncovered lines: `1272`.
- What to test:
  - Branch matrix for `if r_intent == s_intent:`; `if rl.get("sub_intents"):`; `if r_conf >= 0.72 and not rl.get("low_confidence"):`; `if s_conf >= 0.72 and s_conf > r_conf + 0.10:`.
  - Return value/shape for `return out`; `return rl`; `return {**sem, "slots": slots, "router": "semantic", "rule": rl}`; `return {`.
  - Missed-line implementation checklist:
    - `L1272` `out["sub_intents"] = rl["sub_intents"]` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `classify_intent` — missed `8`
- Function/source range: `1293-1367`.
- Uncovered lines: `1324-1325`, `1348`, `1354`, `1358-1360`, `1367`.
- What to test:
  - Branch matrix for `if unsafe.get("intent") == "unsupported_or_unsafe":`; `if ex:`; `if (`; `if ml and ml.get("intent") in INTENT_LABELS and float(ml.get("confidence") or 0) > r_conf + 0.15:`; `if rl.get("intent") != "unsupported_or_unsafe":`; `if sem and sem.get("intent") in INTENT_LABELS:`; `if ml and ml.get("intent") in INTENT_LABELS:`; `if ml.get("intent") == fused.get("intent") and m_conf >= 0.6:`.
  - Return value/shape for `return unsafe`; `return {`; `return {`; `return rl`; `return fused`.
  - Missed-line implementation checklist:
    - `L1324` `if rl.get("intent") != "unsupported_or_unsafe":` → Test condition true + false; assert branch output/side effect.
    - `L1325` `return {` → Reach this return; assert exact value/fields + boundary.
    - `L1348` `fused = {"intent": ml["intent"], "confidence": m_conf, "slots": slots, "router": ml.get("router", "ml")}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1354` `return rl` → Reach this return; assert exact value/fields + boundary.
    - `L1358` `if m_conf > r_conf + 0.15:` → Test condition true + false; assert branch output/side effect.
    - `L1359` `return {"intent": ml["intent"], "confidence": m_conf, "slots": slots, "router": ml.get("router", "ml")}` → Reach this return; assert exact value/fields + boundary.
    - `L1360` `return rl` → Reach this return; assert exact value/fields + boundary.
    - `L1367` `return rl` → Reach this return; assert exact value/fields + boundary.
## `src/app_core/assistant/playbooks.py`

- Covered `123/152`; missed **29**; `80.92%`.

### `_as_str_list` — missed `2`
- Function/source range: `76-86`.
- Uncovered lines: `78`, `80`.
- What to test:
  - Branch matrix for `if isinstance(v, str):`; `if not isinstance(v, list):`; `for x in v:`; `if s:`.
  - Return value/shape for `return []`; `return out`.
  - Missed-line implementation checklist:
    - `L78` `v = [v]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L80` `return []` → Reach this return; assert exact value/fields + boundary.

### `normalize_playbook` — missed `7`
- Function/source range: `89-119`.
- Uncovered lines: `91`, `95`, `97`, `100-102`, `118`.
- What to test:
  - Branch matrix for `if not isinstance(raw, dict):`; `if not pid and not title:`; `if not pid:`; `if not steps:`; `if desc:`; `for k in ("intent", "module", "version"):`; `if raw.get(k) is not None:`.
  - Return value/shape for `return None`; `return None`; `return pb`.
  - Missed-line implementation checklist:
    - `L91` `return None` → Reach this return; assert exact value/fields + boundary.
    - `L95` `return None` → Reach this return; assert exact value/fields + boundary.
    - `L97` `pid = _norm_text(title).replace(" ", "_")[:64] or "playbook"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L100` `desc = str(raw.get("description") or "").strip()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L101` `if desc:` → Test condition true + false; assert branch output/side effect.
    - `L102` `steps = [desc]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L118` `pb[k] = str(raw.get(k))` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `validate_playbook` — missed `5`
- Function/source range: `122-135`.
- Uncovered lines: `125`, `127`, `129`, `132`, `134`.
- What to test:
  - Branch matrix for `if not isinstance(pb, dict):`; `if not str(pb.get("id") or "").strip():`; `if not str(pb.get("title") or pb.get("name") or "").strip():`; `for k in ("keywords", "steps", "routes", "actions", "tags"):`; `if k in pb and not isinstance(pb.get(k), list):`; `if "enabled" in pb and not isinstance(pb.get("enabled"), bool):`.
  - Return value/shape for `return ["playbook must be an object"]`; `return errs`.
  - Missed-line implementation checklist:
    - `L125` `return ["playbook must be an object"]` → Reach this return; assert exact value/fields + boundary.
    - `L127` `errs.append("id is required")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L129` `errs.append("title/name is required")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L132` `errs.append(f"{k} must be a list")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L134` `errs.append("enabled must be boolean")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_load_json_file` — missed `3`
- Function/source range: `138-145`.
- Uncovered lines: `143-145`.
- What to test:
  - Branch matrix for `if not path.exists() or not path.is_file():`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return None`; `return json.loads(path.read_text(encoding="utf-8", errors="ignore"))`; `return None`.
  - Missed-line implementation checklist:
    - `L143` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L144` `logger.debug("playbooks: failed to load %s", path, exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L145` `return None` → Reach this return; assert exact value/fields + boundary.

### `_playbooks_from_brain` — missed `3`
- Function/source range: `148-181`.
- Uncovered lines: `163`, `179-180`.
- What to test:
  - Branch matrix for `for raw in (data.get("playbooks") or []):`; `if pb and pb.get("enabled", True):`; `for s in (data.get("skills") or []):`; `if not isinstance(s, dict):`; `if pb and pb.get("enabled", True):`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return out`.
  - Missed-line implementation checklist:
    - `L163` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L179` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L180` `logger.debug("playbooks: brain load failed", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `load_playbooks_file` — missed `3`
- Function/source range: `184-203`.
- Uncovered lines: `192`, `200-201`.
- What to test:
  - Branch matrix for `if obj is None:`; `if not isinstance(items, list):`; `for raw in items:`; `if not pb or not pb.get("enabled", True):`; `if errs:`.
  - Return value/shape for `return []`; `return []`; `return out`.
  - Missed-line implementation checklist:
    - `L192` `return []` → Reach this return; assert exact value/fields + boundary.
    - `L200` `logger.debug("playbooks: skipping invalid playbook %s: %s", pb.get("id"), errs)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L201` `continue` → Include item that triggers skip + valid item; assert only valid side effect.

### `list_playbooks` — missed `3`
- Function/source range: `206-223`.
- Uncovered lines: `215`, `217`, `220`.
- What to test:
  - Branch matrix for `for p in items:`; `if not isinstance(p, dict):`; `if not include_disabled and not p.get("enabled", True):`; `if not pid or pid in seen:`.
  - Return value/shape for `return out`.
  - Missed-line implementation checklist:
    - `L215` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L217` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L220` `continue` → Include item that triggers skip + valid item; assert only valid side effect.

### `find_relevant` — missed `1`
- Function/source range: `226-252`.
- Uncovered lines: `248`.
- What to test:
  - Branch matrix for `for p in list_playbooks():`; `for kw in p.get("keywords", []):`; `if k and k in t:`; `for kw in [p.get("title"), p.get("id"), p.get("module"), p.get("intent")]:`; `if k and k in t:`; `for tag in p.get("tags", []):`; `if k and k in t:`; `if it:`.
  - Return value/shape for `return scored[: max(1, min(int(limit or 3), 10))]`.
  - Missed-line implementation checklist:
    - `L248` `score += 2.0` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `get_playbook` — missed `2`
- Function/source range: `255-262`.
- Uncovered lines: `258`, `262`.
- What to test:
  - Branch matrix for `if not pid:`; `for p in list_playbooks(include_disabled=True):`; `if str(p.get("id")) == pid:`.
  - Return value/shape for `return None`; `return p`; `return None`.
  - Missed-line implementation checklist:
    - `L258` `return None` → Reach this return; assert exact value/fields + boundary.
    - `L262` `return None` → Reach this return; assert exact value/fields + boundary.
## `src/app_core/assistant/policy.py`

- Covered `178/220`; missed **42**; `80.91%`.

### `_json_loads` — missed `2`
- Function/source range: `52-60`.
- Uncovered lines: `54`, `56`.
- What to test:
  - Branch matrix for `if raw is None:`; `if isinstance(raw, (dict, list)):`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return default`; `return raw`; `return json.loads(raw)`; `return default`.
  - Missed-line implementation checklist:
    - `L54` `return default` → Reach this return; assert exact value/fields + boundary.
    - `L56` `return raw` → Reach this return; assert exact value/fields + boundary.

### `_patterns_match` — missed `9`
- Function/source range: `67-93`.
- Uncovered lines: `69`, `74`, `83`, `86-87`, `89-92`.
- What to test:
  - Branch matrix for `if not patterns:`; `for p in patterns:`; `if not ps:`; `if ps == "*":`; `if ps.lower() == v.lower():`; `if ps.endswith("*") and v.lower().startswith(ps[:-1].lower()):`; `if ps.startswith("*") and v.lower().endswith(ps[1:].lower()):`; `if ps.startswith("(?") or ("\\" in ps and len(ps) > 2):`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return True`; `return True`; `return True`; `return True`; `return True`.
  - Missed-line implementation checklist:
    - `L69` `return True` → Reach this return; assert exact value/fields + boundary.
    - `L74` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L83` `return True` → Reach this return; assert exact value/fields + boundary.
    - `L86` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L87` `import re` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L89` `if re.search(ps, v):` → Test condition true + false; assert branch output/side effect.
    - `L90` `return True` → Reach this return; assert exact value/fields + boundary.
    - `L91` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L92` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `load_property_rules` — missed `4`
- Function/source range: `96-136`.
- Uncovered lines: `103-104`, `110`, `115`.
- What to test:
  - Branch matrix for `if not raw:`; `if isinstance(parsed, list):`; `for i, line in enumerate(raw.splitlines(), start=1):`; `if not ln or ln.startswith("#"):`; `if ":" in ln:`; `if eff not in _EFFECTS:`; `for part in rest.split(";"):`; `if "=" in part:`.
  - Return value/shape for `return []`; `return rules`; `return rules`.
  - Missed-line implementation checklist:
    - `L103` `rules = [r for r in parsed if isinstance(r, dict)]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L104` `return rules` → Reach this return; assert exact value/fields + boundary.
    - `L110` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L115` `eff = "ask"` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `evaluate` — missed `16`
- Function/source range: `147-258`.
- Uncovered lines: `167`, `189`, `209-210`, `214-216`, `219`, `222`, `247-248`, `250-253`, `257`.
- What to test:
  - Branch matrix for `if not tier:`; `if tier not in {"", "read", "safe_write", "critical_write"}:`; `for rule in rules:`; `if effect not in _EFFECTS:`; `if rule.get("intent_patterns") and not _patterns_match(list(rule.get("intent_patterns") or []), it):`; `if "*" not in pats:`; `if rule.get("action_types") and not _patterns_match(list(rule.get("action_types") or []), at):`; `if "*" not in pats:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return decision`.
  - Missed-line implementation checklist:
    - `L167` `tier = ""` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L189` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L209` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L210` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L214` `roles = [str(r).lower() for r in (rule.get("roles") or [])]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L215` `if "*" not in roles and role.lower() not in roles:` → Test condition true + false; assert branch output/side effect.
    - `L216` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L219` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L222` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L247` `decision["effect"] = "ask"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L248` `decision["reason"] = (decision["reason"] + " (confirmation required by action metadata).").strip()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L250` `decision["requires_unlock"] = True` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L251` `if not unlocked and decision["effect"] == "allow":` → Test condition true + false; assert branch output/side effect.
    - `L252` `decision["effect"] = "ask"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L253` `decision["reason"] = (decision["reason"] + " (unlock required by action metadata).").strip()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L257` `decision["effect"] = "ask"` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `log_decision` — missed `4`
- Function/source range: `261-314`.
- Uncovered lines: `276`, `286`, `313-314`.
- What to test:
  - Branch matrix for `if not enabled:`; `for k, v in dict(args or {}).items():`; `if any(s in lk for s in ["password", "secret", "token", "key", "csrf"]):`; `if isinstance(sv, str) and len(sv) > 120:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return`.
  - Missed-line implementation checklist:
    - `L276` `return` → Reach this return; assert exact value/fields + boundary.
    - `L286` `sv = sv[:117] + "..."` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L313` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L314` `logger.exception("assistant policy audit log failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `list_policy_audit` — missed `2`
- Function/source range: `317-332`.
- Uncovered lines: `331-332`.
- What to test:
  - Branch matrix for `for r in rows:`; `for k in ("args_summary_json", "details_json"):`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return out`; `return []`.
  - Missed-line implementation checklist:
    - `L331` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L332` `return []` → Reach this return; assert exact value/fields + boundary.

### `validate_policy_config` — missed `5`
- Function/source range: `335-382`.
- Uncovered lines: `350-351`, `354`, `373-374`.
- What to test:
  - Branch matrix for `if action_policy_json is not None`; `if parsed is None or not isinstance(parsed, list):`; `for i, r in enumerate(parsed):`; `if not isinstance(r, dict):`; `if eff not in _EFFECTS:`; `if property_rules is not None:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return {`.
  - Missed-line implementation checklist:
    - `L350` `errors.append(f"Rule {i} must be an object.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L351` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L354` `errors.append(f"Rule {i} has invalid effect '{r.get('effect')}'. Use allow/ask/deny.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L373` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L374` `prop = []` → Exercise real call path; assert output + side effects + boundary; no test padding.
## `src/app_core/assistant/runtime.py`

- Covered `399/506`; missed **107**; `78.85%`.

### `_assistant_grounding_context` — missed `26`
- Function/source range: `35-123`.
- Uncovered lines: `43-44`, `67-68`, `78-85`, `87-89`, `104`, `106`, `110-114`, `116-118`, `122`.
- What to test:
  - Branch matrix for `if character:`; `if boundaries:`; `for t in tools[:40]:`; `if tid:`; `if tool_lines:`; `if intent:`; `for item in (kres.get("results") or []):`; `if body:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return ""`; `return ctx`.
  - Missed-line implementation checklist:
    - `L43` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L44` `return ""` → Reach this return; assert exact value/fields + boundary.
    - `L67` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L68` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L78` `e = item.get("entry") or {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L79` `title = str(e.get("title") or e.get("id") or "")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L80` `section = str(e.get("section") or "")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L81` `body = str(e.get("content") or e.get("body") or "").strip()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L82` `src = str(e.get("source_path") or "")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L83` `if body:` → Test condition true + false; assert branch output/side effect.
    - `L84` `body = body[:450]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L85` `hits.append(f"- {title}" + (f" ({section})" if section else "") + (f" [{src}]" if src else "") + f": {body}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L87` `parts.append("Relevant assistant knowledge:\n" + "\n".join(hits))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L88` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L89` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L104` `score += 2` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L106` `scored.append((score, pb))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L110` `title = str(pb.get("title") or pb.get("id") or "")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L111` `steps = pb.get("steps") or []` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L112` `step_txt = "; ".join(str(s)[:120] for s in steps[:4])` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L113` `if title:` → Test condition true + false; assert branch output/side effect.
    - `L114` `pb_lines.append(f"- {title}: {step_txt}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L116` `parts.append("Relevant playbooks:\n" + "\n".join(pb_lines))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L117` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L118` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L122` `ctx = ctx[:max_chars] + "\n...[context trimmed]"` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_llm_config` — missed `8`
- Function/source range: `124-190`.
- Uncovered lines: `145`, `152`, `154`, `159-161`, `175-176`.
- What to test:
  - Branch matrix for `if not smart_enabled:`; `if response_mode == "full_llm":`; `if not model_path and b is not None and b.gguf_path and Path(b.gguf_path).exists():`; `if not model_path:`; `for candidate in [`; `if candidate.exists():`; `if provider in ("openai", "openai_compatible", "external"):`; `if model_path and Path(model_path).expanduser().exists():`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return {`.
  - Missed-line implementation checklist:
    - `L145` `response_mode = "talking"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L152` `model_path = str(b.gguf_path)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L154` `for candidate in [` → Test empty + one + many iterations; assert skipped and processed items.
    - `L159` `if candidate.exists():` → Test condition true + false; assert branch output/side effect.
    - `L160` `model_path = str(candidate)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L161` `break` → Create termination + extra input; assert extra not processed.
    - `L175` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L176` `local_available = False` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_get_local_llm` — missed `1`
- Function/source range: `198-213`.
- Uncovered lines: `202`.
- What to test:
  - Branch matrix for `if not cfg.get("local_available"):`; `if _LOCAL_LLM_CACHE is not None:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return None`; `return _LOCAL_LLM_CACHE or None`; `return _LOCAL_LLM_CACHE`; `return None`.
  - Missed-line implementation checklist:
    - `L202` `return None` → Reach this return; assert exact value/fields + boundary.

### `_local_llm_generate` — missed `1`
- Function/source range: `216-227`.
- Uncovered lines: `219`.
- What to test:
  - Branch matrix for `if llm is None:`; `if isinstance(out, dict):`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return None`; `return txt or None`; `return str(out).strip() or None`; `return None`.
  - Missed-line implementation checklist:
    - `L219` `return None` → Reach this return; assert exact value/fields + boundary.

### `_knowledge_grounded_llm_answer` — missed `27`
- Function/source range: `232-288`.
- Uncovered lines: `239`, `250-268`, `282-288`.
- What to test:
  - Branch matrix for `if not config.get("enabled"):`; `if intent:`; `if not hits:`; `if has_tool_data and not weak and intent not in {"capabilities_help"}:`; `for item in hits[:4]:`; `if txt:`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return None`; `return None`; `return None`; `return txt.strip()`; `return None`.
  - Missed-line implementation checklist:
    - `L239` `return None` → Reach this return; assert exact value/fields + boundary.
    - `L250` `core_answer = str((core_result or {}).get("answer") or "")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L251` `weak = (not (core_result or {}).get("ok")) or (core_result or {}).get("needs_clarification") or intent in {"capabilities_help", "greeting_smalltalk"} or len(core_answer.strip()) < ` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L252` `has_tool_data = bool((core_result or {}).get("tools_used")) and isinstance((core_result or {}).get("data"), dict) and len(str((core_result or {}).get("data"))) > 80` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L253` `if has_tool_data and not weak and intent not in {"capabilities_help"}:` → Test condition true + false; assert branch output/side effect.
    - `L254` `return None` → Reach this return; assert exact value/fields + boundary.
    - `L255` `grounding = _assistant_grounding_context(message, intent=intent, core_result=core_result)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L256` `knowledge_lines = []` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L257` `for item in hits[:4]:` → Test empty + one + many iterations; assert skipped and processed items.
    - `L258` `e = item.get("entry") or {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L259` `title = str(e.get("title") or e.get("id") or "")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L260` `section = str(e.get("section") or "")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L261` `src = str(e.get("source_path") or "")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L262` `body = str(e.get("content") or e.get("body") or "").strip()[:700]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L263` `knowledge_lines.append(f"- {title}" + (f" ({section})" if section else "") + (f" [{src}]" if src else "") + f": {body}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L264` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L265` `data_str = json.dumps((core_result or {}).get("data"), ensure_ascii=False, default=str)[:1800]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L266` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L267` `data_str = str((core_result or {}).get("data"))[:1800]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L268` `prompt = (` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L282` `gen = getattr(_pkg(), "_local_llm_generate", _local_llm_generate)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L283` `txt = gen(prompt, max_tokens=450, temperature=0.1)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L284` `if txt:` → Test condition true + false; assert branch output/side effect.
    - `L285` `return txt.strip()` → Reach this return; assert exact value/fields + boundary.
    - `L286` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L287` `return None` → Reach this return; assert exact value/fields + boundary.
    - `L288` `return None` → Reach this return; assert exact value/fields + boundary.

### `llm_route` — missed `6`
- Function/source range: `341-376`.
- Uncovered lines: `350`, `362-366`.
- What to test:
  - Branch matrix for `if intent == "compound_multi_intent":`; `if config.get("enabled"):`; `if kg:`; `if config.get("enabled") and core.get("ok") and not core.get("needs_clarification"):`; `if polished:`.
  - Return value/shape for `return core`; `return core`.
  - Missed-line implementation checklist:
    - `L350` `core = _execute_compound(message, slots, ui_context=None)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L362` `core["answer"] = kg` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L363` `core["source"] = "local_llm+knowledge+" + core.get("core_source", core.get("source", "core"))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L364` `core["talking_model"] = "local_gguf"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L365` `core["knowledge_grounded"] = True` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L366` `return core` → Reach this return; assert exact value/fields + boundary.

### `_ui_guidance` — missed `1`
- Function/source range: `456-681`.
- Uncovered lines: `607`.
- What to test:
  - Branch matrix for `if pending and isinstance(pending, dict):`; `if tl in {"confirm", "confirm action", "yes confirm", "proceed", "approve"} or tl.startswith("confirm "):`; `if tl in {"cancel", "cancel action", "abort", "never mind", "nevermind"} or tl.startswith("cancel "):`; `if any(k in tl for k in ["where am i", "where am i?", "which page", "what page", "current page", "what tab"]):`; `if recent:`; `for a in last`; `for k in ["how to", "how do i", "how can i", "guide me", "show me how", "help me", "steps to", "explain how"]`; `for k in [`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return {`; `return {`; `return {`; `return {`; `return {`.
  - Missed-line implementation checklist:
    - `L607` `continue` → Include item that triggers skip + valid item; assert only valid side effect.

### `chat` — missed `37`
- Function/source range: `684-917`.
- Uncovered lines: `718-719`, `730-731`, `779-782`, `801-802`, `805`, `826-827`, `850-851`, `855-860`, `863`, `869-870`, `872-874`, `876-878`, `893`, `901-902`, `909-910`, `915-916`.
- What to test:
  - Branch matrix for `if not message:`; `if not _mode.is_local():`; `if not _ent.get("allowed", True):`; `if ui_res:`; `if (`; `if mode == "full_llm":`; `if res:`; `if mem_ctx.get("slots"):`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return {`; `return {`; `return ui_res`; `return res`; `return core`.
  - Missed-line implementation checklist:
    - `L718` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L719` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L730` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L731` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L779` `for k, v in mem_ctx["slots"].items():` → Test empty + one + many iterations; assert skipped and processed items.
    - `L780` `slots.setdefault(k, v)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L781` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L782` `mem_ctx = {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L801` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L802` `policy_decision = {"effect": "allow", "reason": "", "matched_rule_id": "", "sensitive": False, "requires_confirmation": False}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L805` `core = {` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L826` `core = _execute_single("ambiguous_needs_clarification", message, slots, ui_context=ui_context)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L827` `core["intent"] = "ambiguous_needs_clarification"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L850` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L851` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L855` `kg = _knowledge_grounded_llm_answer(message, core, config, intent=intent)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L856` `if kg:` → Test condition true + false; assert branch output/side effect.
    - `L857` `core["answer"] = kg` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L858` `core["source"] = f"knowledge_local+{core.get('core_source', core.get('source', 'core'))}"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L859` `core["talking_model"] = "local_gguf"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L860` `core["knowledge_grounded"] = True` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L863` `if (` → Test condition true + false; assert branch output/side effect.
    - `L869` `polished = _pkg().talking_rephrase(message, core, config)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L870` `if polished and polished.strip():` → Test condition true + false; assert branch output/side effect.
    - `L872` `core["answer"] = polished` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L873` `core["source"] = f"talking_local+{core.get('core_source', 'core')}"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L874` `core["talking_model"] = "local_gguf"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L876` `core["source"] = core.get("core_source") or core.get("source")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L877` `elif mode == "core":` → Test preceding conditions false + this condition true + this false.
    - `L878` `core["source"] = core.get("core_source") or core.get("source")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L893` `core["source"] = core.get("core_source") or core.get("source")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L901` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L902` `logger.debug("assistant.chat: failed to propagate resolved_guest_id", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L909` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L910` `core.setdefault("relevant_playbooks", [])` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L915` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L916` `core.setdefault("business_map", [])` → Exercise real call path; assert output + side effects + boundary; no test padding.
## `src/app_core/assistant/tool_registry.py`

- Covered `109/118`; missed **9**; `92.37%`.

### `_normalize_tool_metadata` — missed `1`
- Function/source range: `19-55`.
- Uncovered lines: `26`.
- What to test:
  - Branch matrix for `if tier not in TOOL_TIERS:`; `if not val:`; `if isinstance(val, (list, tuple, set)):`; `if "mcp_exposed" in raw and raw.get("mcp_exposed") is not None:`.
  - Return value/shape for `return []`; `return [str(x).strip() for x in val if str(x).strip()]`; `return [str(val).strip()]`; `return {`.
  - Missed-line implementation checklist:
    - `L26` `tier = "read"` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_str_list` — missed `1`
- Function/source range: `28-33`.
- Uncovered lines: `33`.
- What to test:
  - Branch matrix for `if not val:`; `if isinstance(val, (list, tuple, set)):`.
  - Return value/shape for `return []`; `return [str(x).strip() for x in val if str(x).strip()]`; `return [str(val).strip()]`.
  - Missed-line implementation checklist:
    - `L33` `return [str(val).strip()]` → Reach this return; assert exact value/fields + boundary.

### `sync_from_unified` — missed `5`
- Function/source range: `194-228`.
- Uncovered lines: `202-203`, `211`, `213`, `215`.
- What to test:
  - Branch matrix for `for spec in action_registry.UNIFIED.all():`; `if not spec.read_only:`; `if fn is None and spec.fn_ref:`; `if not callable(fn):`; `if spec.kind == "mcp_action":`; `if spec.kind == "read_tool" or (spec.kind == "command" and spec.parameters is not None):`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return len(REGISTRY.handler_ids())`; `return count`.
  - Missed-line implementation checklist:
    - `L202` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L203` `return len(REGISTRY.handler_ids())` → Reach this return; assert exact value/fields + boundary.
    - `L211` `fn = action_registry.resolve_callable(spec.fn_ref)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L213` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L215` `continue` → Include item that triggers skip + valid item; assert only valid side effect.

### `register_tools_dict` — missed `2`
- Function/source range: `231-255`.
- Uncovered lines: `235`, `239`.
- What to test:
  - Branch matrix for `if replace:`; `for tool_id, spec in (tools or {}).items():`; `if not callable(fn):`.
  - Return value/shape for `return count`.
  - Missed-line implementation checklist:
    - `L235` `REGISTRY.clear()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L239` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
## `src/app_core/assistant/tools.py`

- Covered `749/775`; missed **26**; `96.65%`.

### `tool_list_capabilities` — missed `11`
- Function/source range: `38-102`.
- Uncovered lines: `58-64`, `85-86`, `98-99`.
- What to test:
  - Branch matrix for `for t in b.tools(enabled_only=True)`; `for s in b.skills(enabled_only=True)`; `if not all_tools:`; `if _tools:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return {`; `return {`.
  - Missed-line implementation checklist:
    - `L58` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L59` `_tools = TOOLS if isinstance(TOOLS, dict) else {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L60` `if _tools:` → Test condition true + false; assert branch output/side effect.
    - `L61` `tool_registry.register_tools_dict(_tools, replace=False)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L62` `all_tools = tool_registry.REGISTRY.list_enabled()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L63` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L64` `all_tools = []` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L85` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L86` `mcp_status = {"available": False}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L98` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L99` `return {` → Reach this return; assert exact value/fields + boundary.

### `tool_get_guest_last_visit_spend` — missed `1`
- Function/source range: `136-150`.
- Uncovered lines: `139`.
- What to test:
  - Branch matrix for `if not gid:`; `if not rid:`.
  - Exception fallback for `except Exception as e:`.
  - Return value/shape for `return {"error": "guest_id is required"}`; `return {**visit, "spend": None}`; `return {**visit, "balance_breakdown": bd, "top_items": items}`; `return {**visit, "spend_error": str(e)}`.
  - Missed-line implementation checklist:
    - `L139` `return {"error": "guest_id is required"}` → Reach this return; assert exact value/fields + boundary.

### `tool_get_guest_portfolio` — missed `1`
- Function/source range: `153-163`.
- Uncovered lines: `156`.
- What to test:
  - Branch matrix for `if not gid:`; `if not p:`.
  - Exception fallback for `except Exception as e:`.
  - Return value/shape for `return {"error": "guest_id is required"}`; `return {"error": f"Guest #{gid} not found"}`; `return p`; `return {"error": str(e)}`.
  - Missed-line implementation checklist:
    - `L156` `return {"error": "guest_id is required"}` → Reach this return; assert exact value/fields + boundary.

### `tool_business_partner_briefing` — missed `5`
- Function/source range: `519-647`.
- Uncovered lines: `542`, `556`, `560`, `605`, `637`.
- What to test:
  - Branch matrix for `if not start or not end:`; `if fd.get("dirty", 0) > 0:`; `if fd.get("maint", 0) > 0:`; `if isinstance(pl, dict):`; `if net < 0:`; `elif rev > 0 and net / rev >= 0.2:`; `if exp > rev and rev > 0:`; `elif isinstance(pl, str):`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return data`.
  - Missed-line implementation checklist:
    - `L542` `insights["watchouts"].append(f"{fd['maint']} room(s) in Maintenance — impacts sellable inventory.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L556` `insights["watchouts"].append("Net result is negative for the period — review costs and pricing/mix.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L560` `insights["watchouts"].append("Expenses exceed revenue in the period.")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L605` `insights["good"].append("Inventory levels within thresholds (no low/negative/overstock alerts).")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L637` `insights["actions"].append("Review expense drivers and revenue/pricing mix for the period.")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `tool_search_reservations` — missed `1`
- Function/source range: `757-792`.
- Uncovered lines: `770`.
- What to test:
  - Branch matrix for `if limit < 1:`; `if limit > 100:`.
  - Exception fallback for `except Exception as e:`.
  - Return value/shape for `return execute_action(`; `return {"error": str(e)}`.
  - Missed-line implementation checklist:
    - `L770` `limit = 30` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `tool_search_inventory` — missed `2`
- Function/source range: `795-833`.
- Uncovered lines: `804`, `806`.
- What to test:
  - Branch matrix for `if limit < 1:`; `if limit > 150:`; `for r in rows or []:`.
  - Exception fallback for `except Exception as e:`.
  - Return value/shape for `return {"items": items, "count": len(items), "query": q, "category": category, "stock_filter": stock_filter}`; `return {"error": str(e)}`.
  - Missed-line implementation checklist:
    - `L804` `limit = 40` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L806` `limit = 150` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `tool_list_reservation_groups` — missed `1`
- Function/source range: `885-921`.
- Uncovered lines: `895`.
- What to test:
  - Branch matrix for `for g in (groups or [])[:50]:`; `for m in (g.get("members") or [])[:20]:`.
  - Exception fallback for `except Exception as e:`.
  - Return value/shape for `return {"groups": out, "count": len(out), "status_filter": status}`; `return {"error": str(e)}`.
  - Missed-line implementation checklist:
    - `L895` `members.append(` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `tool_list_packages` — missed `1`
- Function/source range: `924-956`.
- Uncovered lines: `932`.
- What to test:
  - Branch matrix for `for p in (pkgs or [])[:50]:`; `for it in (p.get("items") or [])[:30]:`; `if it.get("unit_price") is not None`.
  - Exception fallback for `except Exception as e:`.
  - Return value/shape for `return {"packages": out, "count": len(out), "active_only": active_only}`; `return {"error": str(e)}`.
  - Missed-line implementation checklist:
    - `L932` `items.append(` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `tool_get_approval` — missed `1`
- Function/source range: `1130-1141`.
- Uncovered lines: `1135`.
- What to test:
  - Branch matrix for `if not aid:`; `if not item:`.
  - Exception fallback for `except Exception as e:`.
  - Return value/shape for `return {"error": "approval_id is required"}`; `return {"error": f"Approval #{aid} not found"}`; `return {"approval": item}`; `return {"error": str(e)}`.
  - Missed-line implementation checklist:
    - `L1135` `return {"error": "approval_id is required"}` → Reach this return; assert exact value/fields + boundary.

### `tool_verify_reservation_financials` — missed `1`
- Function/source range: `1144-1156`.
- Uncovered lines: `1149`.
- What to test:
  - Branch matrix for `if not rid:`.
  - Exception fallback for `except Exception as e:`.
  - Return value/shape for `return {"error": "reservation_id is required"}`; `return execute_action(`; `return {"error": str(e)}`.
  - Missed-line implementation checklist:
    - `L1149` `return {"error": "reservation_id is required"}` → Reach this return; assert exact value/fields + boundary.

### `_build_tools` — missed `1`
- Function/source range: `1712-1738`.
- Uncovered lines: `1716`.
- What to test:
  - Branch matrix for `for tool_name, tool_spec in specs.items():`; `if not isinstance(tool_spec, dict):`; `for mk, mv in _READ_TOOL_METADATA_DEFAULTS.items():`; `if not str(spec.get("audit_action") or "").strip():`.
  - Return value/shape for `return out`.
  - Missed-line implementation checklist:
    - `L1716` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
## `src/app_core/assistant/training.py`

- Covered `361/443`; missed **82**; `81.49%`.

### `dataset_fingerprint` — missed `3`
- Function/source range: `186-214`.
- Uncovered lines: `204-206`.
- What to test:
  - Branch matrix for `for sid in sorted(set(source_ids)):`; `if not s:`; `if payload["dataset_id"]:`; `if isinstance(dm, dict):`.
  - Return value/shape for `return hashlib.sha256(raw).hexdigest()`.
  - Missed-line implementation checklist:
    - `L204` `dm = get_sanitized_dataset(payload["dataset_id"])` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L205` `if isinstance(dm, dict):` → Test condition true + false; assert branch output/side effect.
    - `L206` `payload["dataset"] = {` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `estimate_training` — missed `2`
- Function/source range: `252-313`.
- Uncovered lines: `261-262`.
- What to test:
  - Branch matrix for `if isinstance(dataset_manifest, dict):`; `if backend == "sklearn":`; `elif backend == "setfit":`; `if ram < 8:`; `if cpu < 8:`.
  - Return value/shape for `return {`.
  - Missed-line implementation checklist:
    - `L261` `total_rows = int(dataset_manifest.get("record_count") or total_rows)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L262` `total_bytes = int(dataset_manifest.get("bytes") or dataset_manifest.get("size_bytes") or total_bytes)` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `start_training` — missed `7`
- Function/source range: `316-444`.
- Uncovered lines: `326`, `384-385`, `394`, `410`, `442-443`.
- What to test:
  - Branch matrix for `if dataset_manifest:`; `if est.get("already_trained"):`; `if not source_ids and not dataset_path:`; `if backend in {"sklearn", "setfit"}:`; `if backend == "setfit":`; `if dataset_path:`; `if dataset_path:`; `if job_id:`.
  - Exception fallback for `except Exception:`; `except Exception as e:`; `except Exception:`.
  - Return value/shape for `return {`; `return {`; `return {**est, "ok": run.get("status") in {"success", "prepared"}, "run": run}`.
  - Missed-line implementation checklist:
    - `L326` `dataset_path = str(dataset_manifest.get("jsonl_path") or dataset_manifest.get("path") or "")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L384` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L385` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L394` `cmd += ["--dataset", dataset_path]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L410` `prep_cmd += ["--dataset", dataset_path]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L442` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L443` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `_dataset_manifest_path` — missed `4`
- Function/source range: `467-471`.
- Uncovered lines: `468-471`.
- What to test:
  - Branch matrix for `if name.endswith(".jsonl"):`.
  - Return value/shape for `return jsonl_path.with_name(name + ".manifest.json")`.
  - Missed-line implementation checklist:
    - `L468` `name = jsonl_path.name` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L469` `if name.endswith(".jsonl"):` → Test condition true + false; assert branch output/side effect.
    - `L470` `name = name[:-6]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L471` `return jsonl_path.with_name(name + ".manifest.json")` → Reach this return; assert exact value/fields + boundary.

### `_iter_sanitized_dataset_records` — missed `20`
- Function/source range: `474-528`.
- Uncovered lines: `499-500`, `502-503`, `505-506`, `508-509`, `511-512`, `514-515`, `517-518`, `520-521`, `523-524`, `526-527`.
- What to test:
  - Branch matrix for `for i, r in enumerate(data.get("feedback") or []):`; `if isinstance(r, dict):`; `for i, r in enumerate(data.get("intent_seed") or []):`; `if isinstance(r, dict):`; `for i, r in enumerate(data.get("persona_examples") or []):`; `if isinstance(r, dict):`; `for i, r in enumerate(data.get("business_history") or []):`; `if isinstance(r, dict):`.
  - Return value/shape for `return rows`.
  - Missed-line implementation checklist:
    - `L499` `if isinstance(r, dict):` → Test condition true + false; assert branch output/side effect.
    - `L500` `add("intent_seed", "assistant_nlu.intents_seed", r, i)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L502` `if isinstance(r, dict):` → Test condition true + false; assert branch output/side effect.
    - `L503` `add("persona", "co_camp.persona_examples", r, i)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L505` `if isinstance(r, dict):` → Test condition true + false; assert branch output/side effect.
    - `L506` `add("business_history", "datasets.curated.business_history", r, i)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L508` `if isinstance(r, dict):` → Test condition true + false; assert branch output/side effect.
    - `L509` `add("ops_knowledge", "datasets.curated.app_operations_knowledge", r, i)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L511` `if isinstance(r, dict):` → Test condition true + false; assert branch output/side effect.
    - `L512` `add("grounded_chat", "datasets.processed.grounded_chat", r, i)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L514` `if isinstance(r, dict):` → Test condition true + false; assert branch output/side effect.
    - `L515` `add("intent_examples", "datasets.processed.intent_examples", r, i)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L517` `if isinstance(r, dict):` → Test condition true + false; assert branch output/side effect.
    - `L518` `add("eval_case", "datasets.processed.eval", r, i)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L520` `if isinstance(r, dict):` → Test condition true + false; assert branch output/side effect.
    - `L521` `add("policy_audit", "assistant.policy_audit", r, i)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L523` `if isinstance(r, dict):` → Test condition true + false; assert branch output/side effect.
    - `L524` `add("assistant_interaction", "assistant_nlu.interactions", r, i)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L526` `if isinstance(r, dict):` → Test condition true + false; assert branch output/side effect.
    - `L527` `add("training_run_meta", "datasets.training_runs", r, i)` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `build_sanitized_dataset` — missed `11`
- Function/source range: `531-695`.
- Uncovered lines: `548`, `553-554`, `556`, `559`, `561`, `576`, `626-627`, `692-693`.
- What to test:
  - Branch matrix for `if not isinstance(pkg, dict) or str(pkg.get("package_type") or "") != "spms_training_data_share":`; `if len(records) < DATASET_MIN_RECORDS:`; `if len(records) > DATASET_MAX_RECORDS:`; `for r in records[:2000]:`; `if not isinstance(r, dict):`; `if not r.get("_sanitized"):`; `if not isinstance(prov, dict) or not str(prov.get("source") or "").strip():`; `if bad_records:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return str(p.relative_to(PROJECT_ROOT))`; `return str(p)`; `return {`; `return {"ok": True, "dataset": manifest}`.
  - Missed-line implementation checklist:
    - `L548` `quality_issues.append(f"too_many_records:{len(records)}>{DATASET_MAX_RECORDS}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L553` `bad_records += 1` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L554` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L556` `bad_records += 1` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L559` `bad_records += 1` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L561` `quality_issues.append(f"record_quality_markers_missing:{bad_records}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L576` `quality_issues.append(f"dataset_too_large:{total_bytes}>{DATASET_MAX_BYTES}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L626` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L627` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L692` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L693` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `list_sanitized_datasets` — missed `5`
- Function/source range: `698-719`.
- Uncovered lines: `704-705`, `707`, `714-715`.
- What to test:
  - Branch matrix for `for mp in sorted(PROCESSED_DIR.glob("sanitized-dataset-*.manifest.json"), reverse=True):`; `if not isinstance(m, dict):`; `if p.exists():`; `if len(items) >= max(1, min(int(limit or 50), 200)):`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return items`.
  - Missed-line implementation checklist:
    - `L704` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L705` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L707` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L714` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L715` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `get_sanitized_dataset` — missed `5`
- Function/source range: `722-737`.
- Uncovered lines: `725`, `728`, `732`, `736-737`.
- What to test:
  - Branch matrix for `if not did:`; `if "/" in did or "\\" in did or ".." in did:`; `if not mp.exists():`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return None`; `return None`; `return None`; `return m if isinstance(m, dict) else None`; `return None`.
  - Missed-line implementation checklist:
    - `L725` `return None` → Reach this return; assert exact value/fields + boundary.
    - `L728` `return None` → Reach this return; assert exact value/fields + boundary.
    - `L732` `return None` → Reach this return; assert exact value/fields + boundary.
    - `L736` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L737` `return None` → Reach this return; assert exact value/fields + boundary.

### `start_finetune_job` — missed `13`
- Function/source range: `776-948`.
- Uncovered lines: `792`, `797-798`, `801`, `803`, `811`, `835`, `843`, `855`, `908`, `937-939`.
- What to test:
  - Branch matrix for `if not mid:`; `if not model:`; `if not bool(model.get("enabled", True)):`; `if not backend_info:`; `if not backend_info.get("supported"):`; `if did:`; `if not dataset_manifest:`; `if str(dataset_manifest.get("status") or "ready") not in {"ready", "success"}:`.
  - Exception fallback for `except Exception:`; `except Exception as e:`; `except Exception:`.
  - Return value/shape for `return {"ok": False, "error": "model_id_required", "message": "Model ID is required."}`; `return {"ok": False, "error": "model_not_found", "model_id": mid, "message": "Model not found in catalog."}`; `return {"ok": False, "error": "model_disabled", "model_id": mid, "message": "Model is disabled."}`; `return {`; `return {`.
  - Missed-line implementation checklist:
    - `L792` `return {"ok": False, "error": "model_id_required", "message": "Model ID is required."}` → Reach this return; assert exact value/fields + boundary.
    - `L797` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L798` `catalog = []` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L801` `return {"ok": False, "error": "model_not_found", "model_id": mid, "message": "Model not found in catalog."}` → Reach this return; assert exact value/fields + boundary.
    - `L803` `return {"ok": False, "error": "model_disabled", "model_id": mid, "message": "Model is disabled."}` → Reach this return; assert exact value/fields + boundary.
    - `L811` `return {` → Reach this return; assert exact value/fields + boundary.
    - `L835` `return {` → Reach this return; assert exact value/fields + boundary.
    - `L843` `return {` → Reach this return; assert exact value/fields + boundary.
    - `L855` `dataset_ref = "controlled_sources"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L908` `model_ops.update_job(jid, status="running", metrics_json={"backend": requested_backend, "stage": "starting"})` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L937` `t = threading.Thread(target=_run, daemon=True, name=f"assistant-finetune-{jid}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L938` `t.start()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L939` `return {` → Reach this return; assert exact value/fields + boundary.

### `_run` — missed `12`
- Function/source range: `910-935`.
- Uncovered lines: `910-911`, `913-917`, `931-935`.
- What to test:
  - Exception fallback for `except Exception as e:`; `except Exception:`.
  - Missed-line implementation checklist:
    - `L910` `def _run():` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L911` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L913` `src_ids = [s["id"] for s in list_sources() if s.get("default")]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L914` `res = start_training(src_ids, backend=requested_backend, model=mid, dataset_id=did)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L915` `run = res.get("run") or {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L916` `status = str(run.get("status") or ("success" if res.get("ok") else "failed"))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L917` `model_ops.update_job(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L931` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L932` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L933` `model_ops.update_job(jid, status="failed", error=str(e)[:500])` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L934` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L935` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
## `src/app_core/assistant/training_data_share.py`

- Covered `273/288`; missed **15**; `94.79%`.

### `_load_policy_audit` — missed `2`
- Function/source range: `178-185`.
- Uncovered lines: `184-185`.
- What to test:
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return rows if isinstance(rows, list) else []`; `return []`.
  - Missed-line implementation checklist:
    - `L184` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L185` `return []` → Reach this return; assert exact value/fields + boundary.

### `build_training_share_package` — missed `5`
- Function/source range: `188-281`.
- Uncovered lines: `221-223`, `234-235`.
- What to test:
  - Branch matrix for `if mp.exists():`; `for r in _load_jsonl(runs_path)[-100:]:`; `if not isinstance(r, dict):`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return package`.
  - Missed-line implementation checklist:
    - `L221` `if not isinstance(r, dict):` → Test condition true + false; assert branch output/side effect.
    - `L222` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L223` `training_runs.append({` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L234` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L235` `training_runs = []` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `get_share_status` — missed `2`
- Function/source range: `383-408`.
- Uncovered lines: `388-389`.
- What to test:
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return {`.
  - Missed-line implementation checklist:
    - `L388` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L389` `pkg_size = 0` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `record_sanitized_interaction` — missed `6`
- Function/source range: `411-450`.
- Uncovered lines: `445-450`.
- What to test:
  - Branch matrix for `if INTERACTIONS_PATH.stat().st_size > 5 * 1024 * 1024:`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Missed-line implementation checklist:
    - `L445` `lines = INTERACTIONS_PATH.read_text(encoding="utf-8", errors="ignore").splitlines()[-5000:]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L446` `INTERACTIONS_PATH.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L447` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L448` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L449` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L450` `logger.debug("failed to record sanitized assistant interaction", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
## `src/app_core/cloudflare.py`

- Covered `241/247`; missed **6**; `97.57%`.

### `_env_bool` — missed `1`
- Function/source range: `33-42`.
- Uncovered lines: `42`.
- What to test:
  - Branch matrix for `if raw is None:`; `if v in {"1", "true", "yes", "on"}:`; `if v in {"0", "false", "no", "off"}:`.
  - Return value/shape for `return bool(default)`; `return True`; `return False`; `return bool(default)`.
  - Missed-line implementation checklist:
    - `L42` `return bool(default)` → Reach this return; assert exact value/fields + boundary.

### `verify_turnstile_token` — missed `1`
- Function/source range: `249-304`.
- Uncovered lines: `295`.
- What to test:
  - Branch matrix for `if not turnstile_enabled():`; `if not tok:`; `if rip and rip.lower() != "unknown":`; `if not isinstance(parsed, dict):`; `if ok:`; `if isinstance(codes, list) and codes:`.
  - Exception fallback for `except ValueError:`; `except Exception as e:`; `except Exception:`.
  - Return value/shape for `returns ok=True with reason 'disabled' so local/self-hosted flows are unchanged.`; `return True, "disabled", {"disabled": True}`; `return False, "missing_token", {"error": "missing_token"}`; `return False, "invalid_verify_url", {"error": "invalid_verify_url"}`; `return False, "verify_request_failed", {"error": "verify_request_failed", "detail": str(e)}`.
  - Missed-line implementation checklist:
    - `L295` `return False, "invalid_verify_response", {"error": "invalid_verify_response"}` → Reach this return; assert exact value/fields + boundary.

### `cloudflare_access_authenticated_email` — missed `2`
- Function/source range: `307-313`.
- Uncovered lines: `311-312`.
- What to test:
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return val or None`.
  - Missed-line implementation checklist:
    - `L311` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L312` `val = ""` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `verify_cloudflare_access_request` — missed `2`
- Function/source range: `333-374`.
- Uncovered lines: `347-348`.
- What to test:
  - Branch matrix for `if not cloudflare_access_enabled():`; `if wants_jwt_verify and jwt_assertion and aud and jwks_url:`; `if email or jwt_assertion:`.
  - Exception fallback for `except Exception:`; `except Exception as e:`.
  - Return value/shape for `return True, "disabled", {"disabled": True}`; `return True, "jwt_verified", {"email": claim_email, "mode": "jwt"}`; `return False, "jwt_verification_failed", {"error": "jwt_verification_failed", "detail": str(e)}`; `return True, "header_present", {"email": email, "mode": "header_presence"}`; `return False, "missing_access_identity", {"error": "missing_access_identity"}`.
  - Missed-line implementation checklist:
    - `L347` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L348` `jwt_assertion = ""` → Exercise real call path; assert output + side effects + boundary; no test padding.
## `src/app_core/commands.py`

- Covered `595/711`; missed **116**; `83.68%`.

### `_float` — missed `1`
- Function/source range: `208-221`.
- Uncovered lines: `211`.
- What to test:
  - Branch matrix for `if value is None or value == "":`; `if required:`; `if isinstance(value, bool):`; `if not math.isfinite(result):`.
  - Exception fallback for `except (TypeError, ValueError, OverflowError) as exc:`.
  - Return value/shape for `return default`; `return result`.
  - Missed-line implementation checklist:
    - `L211` `raise ActionError(f"{field_name} is required")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `_bool` — missed `3`
- Function/source range: `224-235`.
- Uncovered lines: `228`, `232`, `234`.
- What to test:
  - Branch matrix for `if isinstance(value, bool):`; `if isinstance(value, int) and value in (0, 1):`; `if isinstance(value, str):`; `if normalized in {"1", "true", "yes", "on"}:`; `if normalized in {"0", "false", "no", "off", ""}:`.
  - Return value/shape for `return value`; `return bool(value)`; `return True`; `return False`.
  - Missed-line implementation checklist:
    - `L228` `return bool(value)` → Reach this return; assert exact value/fields + boundary.
    - `L232` `return True` → Reach this return; assert exact value/fields + boundary.
    - `L234` `return False` → Reach this return; assert exact value/fields + boundary.

### `_mapping` — missed `1`
- Function/source range: `238-241`.
- Uncovered lines: `240`.
- What to test:
  - Branch matrix for `if not isinstance(value, Mapping):`.
  - Return value/shape for `return dict(value)`.
  - Missed-line implementation checklist:
    - `L240` `raise ActionError(f"{field_name} must be an object")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `_inventory_for` — missed `5`
- Function/source range: `244-256`.
- Uncovered lines: `249-252`, `256`.
- What to test:
  - Branch matrix for `if inv_id is None:`; `if isinstance(row, Mapping):`; `if row is not None and hasattr(row, "keys"):`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return {}`; `return row`; `return {k: row[k] for k in row.keys()}`; `return {}`; `return {}`.
  - Missed-line implementation checklist:
    - `L249` `if isinstance(row, Mapping):` → Test condition true + false; assert branch output/side effect.
    - `L250` `return row` → Reach this return; assert exact value/fields + boundary.
    - `L251` `if row is not None and hasattr(row, "keys"):` → Test condition true + false; assert branch output/side effect.
    - `L252` `return {k: row[k] for k in row.keys()}` → Reach this return; assert exact value/fields + boundary.
    - `L256` `return {}` → Reach this return; assert exact value/fields + boundary.

### `_infer_price` — missed `2`
- Function/source range: `259-261`.
- Uncovered lines: `260-261`.
- What to test:
  - Return value/shape for `return _float(item.get("selling_price"), field_name="selling_price", default=None)`.
  - Missed-line implementation checklist:
    - `L260` `item = _inventory_for(inv_id)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L261` `return _float(item.get("selling_price"), field_name="selling_price", default=None)` → Reach this return; assert exact value/fields + boundary.

### `_infer_desc` — missed `2`
- Function/source range: `264-266`.
- Uncovered lines: `265-266`.
- What to test:
  - Return value/shape for `return _text(item.get("item_name") or item.get("name"), field_name="desc", default="")`.
  - Missed-line implementation checklist:
    - `L265` `item = _inventory_for(inv_id)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L266` `return _text(item.get("item_name") or item.get("name"), field_name="desc", default="")` → Reach this return; assert exact value/fields + boundary.

### `_resolve_barcode` — missed `13`
- Function/source range: `269-287`.
- Uncovered lines: `272-277`, `279-282`, `285-287`.
- What to test:
  - Branch matrix for `if not value:`; `if isinstance(resolved, Mapping):`; `if isinstance(item, Mapping):`; `if resolved.get("type") == "batch":`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return None`; `return _int(raw_id, field_name="barcode", default=None)`; `return _int(`; `return None`; `return None`.
  - Missed-line implementation checklist:
    - `L272` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L273` `resolved = services.resolve_barcode(value)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L274` `if isinstance(resolved, Mapping):` → Test condition true + false; assert branch output/side effect.
    - `L275` `item = resolved.get("item") or resolved.get("inventory") or resolved.get("batch")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L276` `if isinstance(item, Mapping):` → Test condition true + false; assert branch output/side effect.
    - `L277` `raw_id = item.get("inventory_item_id") or item.get("item_id") or item.get("id")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L279` `if resolved.get("type") == "batch":` → Test condition true + false; assert branch output/side effect.
    - `L280` `raw_id = item.get("item_id") or raw_id` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L281` `return _int(raw_id, field_name="barcode", default=None)` → Reach this return; assert exact value/fields + boundary.
    - `L282` `return _int(` → Reach this return; assert exact value/fields + boundary.
    - `L285` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L286` `return None` → Reach this return; assert exact value/fields + boundary.
    - `L287` `return None` → Reach this return; assert exact value/fields + boundary.

### `_reservation_id` — missed `1`
- Function/source range: `290-296`.
- Uncovered lines: `294`.
- What to test:
  - Branch matrix for `if value is None or value == "":`; `if required:`.
  - Return value/shape for `return None`; `return _int(value, field_name="reservation_id", required=required)`.
  - Missed-line implementation checklist:
    - `L294` `raise ActionError("reservation_id is required")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `_add_pos_item` — missed `6`
- Function/source range: `299-356`.
- Uncovered lines: `314`, `320`, `322`, `332`, `334`, `346`.
- What to test:
  - Branch matrix for `if inv_id is None:`; `if quantity < _minimum(action, "qty", 1):`; `if not desc:`; `if not desc:`; `if price is None:`; `if price < _minimum(action, "price", 0):`; `if activity_id is not None:`; `if batch_id is not None:`.
  - Return value/shape for `return {"result": result, "effects": effects}`.
  - Missed-line implementation checklist:
    - `L314` `raise ActionError("qty must be a positive integer")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L320` `desc = _infer_desc(inv_id)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L322` `raise ActionError("desc is required")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L332` `raise ActionError("price is required when inventory selling_price cannot be inferred")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L334` `raise ActionError("price cannot be negative")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L346` `kwargs["activity_id"] = activity_id` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_walkin_keys` — missed `3`
- Function/source range: `359-379`.
- Uncovered lines: `369`, `373-374`.
- What to test:
  - Branch matrix for `for nested in items.nested if items else ():`; `if nested.name != name:`; `if nested.command_key:`; `for key in extra:`; `if key not in keys:`; `for key in keys:`; `if key and key not in out:`.
  - Return value/shape for `return tuple(out)`.
  - Missed-line implementation checklist:
    - `L369` `keys.append(nested.command_key)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L373` `if key not in keys:` → Test condition true + false; assert branch output/side effect.
    - `L374` `keys.append(key)` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_walkin_item` — missed `5`
- Function/source range: `382-419`.
- Uncovered lines: `395`, `398`, `400`, `404`, `406`.
- What to test:
  - Branch matrix for `if inv_id is None:`; `if quantity <= 0:`; `if not desc:`; `if not desc:`; `if price is None:`; `if price < 0:`.
  - Return value/shape for `return {`.
  - Missed-line implementation checklist:
    - `L395` `raise ActionError(f"items[{idx}].qty must be a positive integer")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L398` `desc = _infer_desc(inv_id)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L400` `raise ActionError(f"items[{idx}].desc is required")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L404` `raise ActionError(f"items[{idx}].price is required when inventory selling_price cannot be inferred")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L406` `raise ActionError(f"items[{idx}].price cannot be negative")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `_record_payment` — missed `1`
- Function/source range: `448-486`.
- Uncovered lines: `454`.
- What to test:
  - Branch matrix for `if amount <= _validation(action, "amount").get("exclusive_minimum", 0):`; `if isinstance(payment_result, Mapping):`.
  - Return value/shape for `return {"result": pid, "effects": effects}`.
  - Missed-line implementation checklist:
    - `L454` `raise ActionError("amount must be positive")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `_book_activity` — missed `2`
- Function/source range: `489-521`.
- Uncovered lines: `509`, `512`.
- What to test:
  - Branch matrix for `if quantity < _minimum(action, "quantity", 1):`; `if scheduled_at is not None and not isinstance(scheduled_at, str):`; `if isinstance(result, Mapping):`; `if result.get("pos_id") is not None:`; `if result.get("pos_ids") is not None:`.
  - Return value/shape for `return {"result": result, "effects": effects}`.
  - Missed-line implementation checklist:
    - `L509` `raise ActionError("quantity must be a positive integer")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L512` `scheduled_at = str(scheduled_at)` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_create_reservation` — missed `12`
- Function/source range: `524-621`.
- Uncovered lines: `533-534`, `545-549`, `555-556`, `566`, `568`, `588`.
- What to test:
  - Branch matrix for `if not guest_name and guest_id is not None:`; `if not guest_name and not guest_id:`; `if room_id is None:`; `if room_number:`; `for candidate in services.get_all_rooms() or []:`; `if str(candidate.get("room_number", "")).strip() == room_number:`; `if room_id is None:`; `if not room:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return {"result": rid, "effects": effects}`.
  - Missed-line implementation checklist:
    - `L533` `guest = services.get_guest_by_id(guest_id) or {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L534` `guest_name = _text(guest.get("name") or guest.get("canonical_name"), field_name="guest_name")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L545` `for candidate in services.get_all_rooms() or []:` → Test empty + one + many iterations; assert skipped and processed items.
    - `L546` `if str(candidate.get("room_number", "")).strip() == room_number:` → Test condition true + false; assert branch output/side effect.
    - `L547` `room = candidate` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L548` `room_id = _int(candidate.get("id"), field_name="room_id", default=None)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L549` `break` → Create termination + extra input; assert extra not processed.
    - `L555` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L556` `room = {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L566` `raise ActionError("rate is required when room base_price cannot be inferred")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L568` `raise ActionError("rate cannot be negative")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L588` `raise ActionError("deposit cannot be negative")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `_check_for_updates` — missed `2`
- Function/source range: `631-641`.
- Uncovered lines: `637`, `640`.
- What to test:
  - Branch matrix for `if limit is None:`; `if timeout is None:`.
  - Return value/shape for `return {"result": updater.check_for_updates(branch=branch, limit=limit, timeout=timeout), "effects": {}}`.
  - Missed-line implementation checklist:
    - `L637` `limit = 20` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L640` `timeout = 12` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_apply_update` — missed `1`
- Function/source range: `644-651`.
- Uncovered lines: `648`.
- What to test:
  - Branch matrix for `if _text(raw.get("confirm"), field_name="confirm").upper() != "UPDATE APP":`.
  - Return value/shape for `return {"result": result, "effects": {}}`.
  - Missed-line implementation checklist:
    - `L648` `raise ActionError("Confirmation text must be exactly: UPDATE APP")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `_restore_precheck` — missed `3`
- Function/source range: `687-696`.
- Uncovered lines: `689`, `691`, `696`.
- What to test:
  - Return value/shape for `return {"result": doctor.restore_precheck(path), "effects": {}}`.
  - Missed-line implementation checklist:
    - `L689` `from . import doctor` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L691` `path = _text(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L696` `return {"result": doctor.restore_precheck(path), "effects": {}}` → Reach this return; assert exact value/fields + boundary.

### `_read_limit` — missed `1`
- Function/source range: `712-719`.
- Uncovered lines: `715`.
- What to test:
  - Branch matrix for `if result is None:`; `if maximum is not None:`.
  - Return value/shape for `return result`.
  - Missed-line implementation checklist:
    - `L715` `result = default` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_read_service` — missed `3`
- Function/source range: `873-897`.
- Uncovered lines: `882`, `894`, `896`.
- What to test:
  - Branch matrix for `if name.startswith("_"):`; `if not callable(fn):`; `if args is None:`; `if kwargs is None:`; `if not isinstance(args, (list, tuple)):`; `if not isinstance(kwargs, Mapping):`.
  - Return value/shape for `return {"result": fn(*list(args), **dict(kwargs)), "effects": {}}`.
  - Missed-line implementation checklist:
    - `L882` `raise ActionError(f"unknown read service '{name}'", code="unknown_action")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L894` `raise ActionError("args must be a list")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L896` `raise ActionError("kwargs must be an object")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `_build_actions` — missed `4`
- Function/source range: `949-982`.
- Uncovered lines: `957-960`.
- What to test:
  - Branch matrix for `for name, write in action_registry.CANONICAL_WRITES.items():`; `if handler is None:`; `if resolved is None:`; `for name, handler, read_only, permission, requires_confirmation, requires_unlock in _CANONICAL_COMMAND_SPECS:`.
  - Return value/shape for `return out`.
  - Missed-line implementation checklist:
    - `L957` `resolved = action_registry.resolve_callable(write.handler_ref)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L958` `if resolved is None:` → Test condition true + false; assert branch output/side effect.
    - `L959` `raise ActionError(f"canonical write '{name}' has no handler", code="failed")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L960` `handler = resolved` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `generated_schemas` — missed `2`
- Function/source range: `1024-1028`.
- Uncovered lines: `1026`, `1028`.
- What to test:
  - Return value/shape for `return action_registry.assistant_schemas()`.
  - Missed-line implementation checklist:
    - `L1026` `from . import action_registry` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1028` `return action_registry.assistant_schemas()` → Reach this return; assert exact value/fields + boundary.

### `preview_schemas` — missed `2`
- Function/source range: `1031-1035`.
- Uncovered lines: `1033`, `1035`.
- What to test:
  - Return value/shape for `return action_registry.preview_schemas()`.
  - Missed-line implementation checklist:
    - `L1033` `from . import action_registry` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1035` `return action_registry.preview_schemas()` → Reach this return; assert exact value/fields + boundary.

### `execution_schemas` — missed `2`
- Function/source range: `1038-1042`.
- Uncovered lines: `1040`, `1042`.
- What to test:
  - Return value/shape for `return action_registry.execution_schemas()`.
  - Missed-line implementation checklist:
    - `L1040` `from . import action_registry` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1042` `return action_registry.execution_schemas()` → Reach this return; assert exact value/fields + boundary.

### `action_names` — missed `1`
- Function/source range: `1045-1046`.
- Uncovered lines: `1046`.
- What to test:
  - Return value/shape for `return sorted(_ACTIONS)`.
  - Missed-line implementation checklist:
    - `L1046` `return sorted(_ACTIONS)` → Reach this return; assert exact value/fields + boundary.

### `_check_policy` — missed `2`
- Function/source range: `1049-1086`.
- Uncovered lines: `1070`, `1077`.
- What to test:
  - Branch matrix for `for proof in canonical.proofs:`; `if not _proof_satisfied(proof, ctx, proofs):`; `if requires_confirmation and not _confirmation_satisfied(ctx, proofs):`; `if requires_unlock and not _unlock_satisfied(ctx, proofs):`; `if permission and not _permission_granted(ctx, permission):`; `if (ctx.demo_mode or _demo_mode_active()) and not canonical.read_only:`.
  - Missed-line implementation checklist:
    - `L1070` `raise ActionError("confirmation is required", code="proof_required", details={"proof": PROOF_UI_CONFIRMATION})` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L1077` `raise ActionError("unlock is required", code="proof_required", details={"proof": PROOF_UNLOCK})` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `_norm_proofs` — missed `1`
- Function/source range: `1089-1095`.
- Uncovered lines: `1095`.
- What to test:
  - Branch matrix for `if isinstance(raw, Mapping):`; `for key, value in raw.items():`.
  - Return value/shape for `return out`; `return {}`.
  - Missed-line implementation checklist:
    - `L1095` `return {}` → Reach this return; assert exact value/fields + boundary.

### `_truthy` — missed `2`
- Function/source range: `1098-1105`.
- Uncovered lines: `1102`, `1104`.
- What to test:
  - Branch matrix for `if isinstance(value, bool):`; `if isinstance(value, str):`; `if isinstance(value, (int, float)):`.
  - Return value/shape for `return value`; `return value.strip().lower() in {"1", "true", "yes", "on", "confirmed", "approved"}`; `return value != 0`; `return bool(value)`.
  - Missed-line implementation checklist:
    - `L1102` `return value.strip().lower() in {"1", "true", "yes", "on", "confirmed", "approved"}` → Reach this return; assert exact value/fields + boundary.
    - `L1104` `return value != 0` → Reach this return; assert exact value/fields + boundary.

### `_session_unlocked` — missed `3`
- Function/source range: `1121-1129`.
- Uncovered lines: `1127-1129`.
- What to test:
  - Branch matrix for `if callable(fn):`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return bool(fn())`; `return False`; `return False`.
  - Missed-line implementation checklist:
    - `L1127` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1128` `return False` → Reach this return; assert exact value/fields + boundary.
    - `L1129` `return False` → Reach this return; assert exact value/fields + boundary.

### `_service_password_verified` — missed `4`
- Function/source range: `1132-1153`.
- Uncovered lines: `1140`, `1146`, `1151-1152`.
- What to test:
  - Branch matrix for `for name in _PROOF_ALIASES[PROOF_SERVICE_PASSWORD]:`; `if isinstance(value, str) and value:`; `elif value is not None and not isinstance(value, (bool, Mapping, list, tuple)):`; `if not candidates:`; `if not callable(verifier):`; `for candidate in candidates:`; `if verifier(candidate):`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return False`; `return False`; `return True`; `return False`.
  - Missed-line implementation checklist:
    - `L1140` `candidates.append(str(value))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1146` `return False` → Reach this return; assert exact value/fields + boundary.
    - `L1151` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1152` `continue` → Include item that triggers skip + valid item; assert only valid side effect.

### `_unlock_satisfied` — missed `5`
- Function/source range: `1156-1167`.
- Uncovered lines: `1163-1167`.
- What to test:
  - Branch matrix for `if ctx.unlocked:`; `if ctx.confirmed:`; `if _session_unlocked():`; `if _service_password_verified(ctx, proofs):`.
  - Return value/shape for `return True`; `return True`; `return True`; `return True`; `return _proof_key(proofs, _PROOF_ALIASES[PROOF_UNLOCK])`.
  - Missed-line implementation checklist:
    - `L1163` `if _session_unlocked():` → Test condition true + false; assert branch output/side effect.
    - `L1164` `return True` → Reach this return; assert exact value/fields + boundary.
    - `L1165` `if _service_password_verified(ctx, proofs):` → Test condition true + false; assert branch output/side effect.
    - `L1166` `return True` → Reach this return; assert exact value/fields + boundary.
    - `L1167` `return _proof_key(proofs, _PROOF_ALIASES[PROOF_UNLOCK])` → Reach this return; assert exact value/fields + boundary.

### `_permission_granted` — missed `4`
- Function/source range: `1170-1185`.
- Uncovered lines: `1179-1181`, `1183`.
- What to test:
  - Branch matrix for `if perms is None:`; `if role in ("admin", "owner", "manager"):`; `if ctx.unlocked or ctx.confirmed:`; `if isinstance(perms, str):`.
  - Return value/shape for `return True`; `return True`; `return False`; `return "*" in perms or permission in perms or "*" in {p.lower() for p in perms}`.
  - Missed-line implementation checklist:
    - `L1179` `if ctx.unlocked or ctx.confirmed:` → Test condition true + false; assert branch output/side effect.
    - `L1180` `return True` → Reach this return; assert exact value/fields + boundary.
    - `L1181` `return False` → Reach this return; assert exact value/fields + boundary.
    - `L1183` `perms = frozenset({perms})` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_proof_satisfied` — missed `5`
- Function/source range: `1188-1203`.
- Uncovered lines: `1196-1197`, `1200-1201`, `1203`.
- What to test:
  - Branch matrix for `if kind == PROOF_UI_CONFIRMATION:`; `if kind == PROOF_PAYMENT_CONFIRMATION:`; `if kind == PROOF_SESSION_OR_AUTH_CONTEXT:`; `if kind == PROOF_SERVICE_PASSWORD:`; `if kind == PROOF_UNLOCK:`.
  - Return value/shape for `return _confirmation_satisfied(ctx, proofs)`; `return _proof_key(proofs, _PROOF_ALIASES[PROOF_PAYMENT_CONFIRMATION]) or ctx.confirmed`; `return _session_or_auth_satisfied(ctx, proofs)`; `return _service_password_verified(ctx, proofs) or _proof_key(`; `return _unlock_satisfied(ctx, proofs)`.
  - Missed-line implementation checklist:
    - `L1196` `if kind == PROOF_SERVICE_PASSWORD:` → Test condition true + false; assert branch output/side effect.
    - `L1197` `return _service_password_verified(ctx, proofs) or _proof_key(` → Reach this return; assert exact value/fields + boundary.
    - `L1200` `if kind == PROOF_UNLOCK:` → Test condition true + false; assert branch output/side effect.
    - `L1201` `return _unlock_satisfied(ctx, proofs)` → Reach this return; assert exact value/fields + boundary.
    - `L1203` `return _proof_key(proofs, (kind,))` → Reach this return; assert exact value/fields + boundary.

### `_session_or_auth_satisfied` — missed `2`
- Function/source range: `1206-1218`.
- Uncovered lines: `1210`, `1217`.
- What to test:
  - Branch matrix for `if ctx.session_id and ctx.session_id.strip():`; `if ctx.actor_user_id is not None:`; `if ctx.unlocked:`; `if actor and actor not in _ANONYMOUS_ACTORS:`; `if _proof_key(proofs, _PROOF_ALIASES[PROOF_SESSION_OR_AUTH_CONTEXT]):`.
  - Return value/shape for `return True`; `return True`; `return True`; `return True`; `return True`.
  - Missed-line implementation checklist:
    - `L1210` `return True` → Reach this return; assert exact value/fields + boundary.
    - `L1217` `return True` → Reach this return; assert exact value/fields + boundary.

### `_canonical_spec` — missed `2`
- Function/source range: `1221-1227`.
- Uncovered lines: `1226-1227`.
- What to test:
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return action_registry.UNIFIED.get(name)`; `return None`.
  - Missed-line implementation checklist:
    - `L1226` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1227` `return None` → Reach this return; assert exact value/fields + boundary.

### `_demo_mode_active` — missed `2`
- Function/source range: `1230-1236`.
- Uncovered lines: `1235-1236`.
- What to test:
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return bool(mode.is_demo())`; `return False`.
  - Missed-line implementation checklist:
    - `L1235` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1236` `return False` → Reach this return; assert exact value/fields + boundary.

### `execute_action` — missed `6`
- Function/source range: `1239-1285`.
- Uncovered lines: `1255`, `1261`, `1267-1268`, `1278-1279`.
- What to test:
  - Branch matrix for `if spec is None:`; `if ctx.demo_mode and not spec.read_only:`; `if isinstance(output, Mapping) and "result" in output:`; `if provider_token is not None:`.
  - Exception fallback for `except ActionError as exc:`; `except (ValueError, TypeError, OverflowError) as exc:`; `except PermissionError as exc:`; `except Exception as exc:`.
  - Return value/shape for `return ActionResult(False, "invalid", key, error=ActionError(f"Unknown action '{key}'", code="unknown_action"))`; `return ActionResult(True, "executed", key, data=data, effects=effects, idempotency_key=idem)`; `return ActionResult(False, status, key, error=exc, idempotency_key=ctx.idempotency_key)`; `return ActionResult(False, "failed", key, error=error, idempotency_key=ctx.idempotency_key)`; `return ActionResult(False, "denied", key, error=error, idempotency_key=ctx.idempotency_key)`.
  - Missed-line implementation checklist:
    - `L1255` `return ActionResult(False, "invalid", key, error=ActionError(f"Unknown action '{key}'", code="unknown_action"))` → Reach this return; assert exact value/fields + boundary.
    - `L1261` `raise ActionError("destructive actions are disabled in demo mode", code="denied")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L1267` `data = output` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1268` `effects = {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1278` `error = ActionError(str(exc), code="denied")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1279` `return ActionResult(False, "denied", key, error=error, idempotency_key=ctx.idempotency_key)` → Reach this return; assert exact value/fields + boundary.
## `src/app_core/db.py`

- Covered `441/449`; missed **8**; `98.22%`.

### `_migrate_to_17` — missed `2`
- Function/source range: `1456-1513`.
- Uncovered lines: `1512-1513`.
- What to test:
  - Branch matrix for `if _table_exists(conn, "audit_log"):`; `if not _table_exists(conn, "users"):`; `if not _table_exists(conn, "roles"):`; `for name, desc, perms in defaults:`.
  - Exception fallback for `except Exception:`.
  - Missed-line implementation checklist:
    - `L1512` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1513` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `_migrate_to_26` — missed `2`
- Function/source range: `1822-1848`.
- Uncovered lines: `1833-1834`.
- What to test:
  - Branch matrix for `for table in tables:`; `if "tenant_id" not in cols:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`.
  - Missed-line implementation checklist:
    - `L1833` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1834` `continue` → Include item that triggers skip + valid item; assert only valid side effect.

### `_migrate_to_27` — missed `2`
- Function/source range: `1851-1865`.
- Uncovered lines: `1855-1856`.
- What to test:
  - Branch matrix for `if "tenant_id" not in cols:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`.
  - Missed-line implementation checklist:
    - `L1855` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1856` `cols = set()` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `migrate` — missed `2`
- Function/source range: `1895-2009`.
- Uncovered lines: `1926-1927`.
- What to test:
  - Branch matrix for `if getattr(conn, "in_transaction", False):`; `if version > SCHEMA_VERSION:`; `if version == 0:`; `if version < SCHEMA_VERSION:`; `if version < 5:`; `if version < 6:`; `if version < 7:`; `if version < 8:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return "created"`; `return "upgraded"`; `return "current"`.
  - Missed-line implementation checklist:
    - `L1926` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1927` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
## `src/app_core/demo.py`

- Covered `89/99`; missed **10**; `89.90%`.

### `reset_demo_db` — missed `10`
- Function/source range: `107-176`.
- Uncovered lines: `140`, `148-149`, `152-154`, `156`, `167-169`.
- What to test:
  - Branch matrix for `if not is_demo_mode():`; `if not _is_within(db_path, data_dir):`; `if db_path == data_dir:`; `if seed is None:`; `if not seed.exists() or not seed.is_file():`; `if seed == db_path:`; `if seed.parent == seed:`; `if tmp_path.exists():`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return {`.
  - Missed-line implementation checklist:
    - `L140` `raise ValueError(f"Unsafe demo seed path: {seed}")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L148` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L149` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L152` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L153` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L154` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L156` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L167` `tmp_path.unlink()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L168` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L169` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
## `src/app_core/doctor.py`

- Covered `496/500`; missed **4**; `99.20%`.

### `collect_health` — missed `3`
- Function/source range: `535-674`.
- Uncovered lines: `565-567`.
- What to test:
  - Branch matrix for `for key, p in [`; `for key, p in [("db_wal", Path(str(dbp) + "-wal")), ("db_shm", Path(str(dbp) + "-shm"))]:`; `if p.exists():`; `if db_path.exists():`; `if db_path.exists() and getattr(db, "_conn", None) is not None:`; `if hasattr(services, "verify_ledger_integrity"):`; `elif db_path.exists():`; `if check_updates:`.
  - Exception fallback for `except Exception as e:`; `except Exception as e:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return report`.
  - Missed-line implementation checklist:
    - `L565` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L566` `report["mode"] = {"error": str(e)}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L567` `report["notes"].append(f"Could not collect mode diagnostics: {e}")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `<module>` — missed `1`
- Function/source range: `0-0`.
- Uncovered lines: `914`.
- What to test:
  - Missed-line implementation checklist:
    - `L914` `raise SystemExit(main())` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
## `src/app_core/entitlements.py`

- Covered `69/79`; missed **10**; `87.34%`.

### `_safe_count` — missed `7`
- Function/source range: `128-143`.
- Uncovered lines: `134`, `138-143`.
- What to test:
  - Branch matrix for `if row is None:`; `if isinstance(row, (int, float, str)):`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return 0`; `return int(row[0])`; `return int(row)`; `return None`; `return None`.
  - Missed-line implementation checklist:
    - `L134` `return 0` → Reach this return; assert exact value/fields + boundary.
    - `L138` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L139` `if isinstance(row, (int, float, str)):` → Test condition true + false; assert branch output/side effect.
    - `L140` `return int(row)` → Reach this return; assert exact value/fields + boundary.
    - `L141` `return None` → Reach this return; assert exact value/fields + boundary.
    - `L142` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L143` `return None` → Reach this return; assert exact value/fields + boundary.

### `usage_snapshot` — missed `3`
- Function/source range: `146-183`.
- Uncovered lines: `170-171`, `177`.
- What to test:
  - Branch matrix for `for resource, sql in queries.items():`; `if counts.get("users") is None and counts.get("guests") is not None:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return {`.
  - Missed-line implementation checklist:
    - `L170` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L171` `counts["assistant_requests"] = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L177` `counts["users_proxy_guests"] = counts["guests"]` → Exercise real call path; assert output + side effects + boundary; no test padding.
## `src/app_core/jobs.py`

- Covered `278/288`; missed **10**; `96.53%`.

### `_lock` — missed `2`
- Function/source range: `260-266`.
- Uncovered lines: `265-266`.
- What to test:
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return db._lock`; `return threading.RLock()`.
  - Missed-line implementation checklist:
    - `L265` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L266` `return threading.RLock()` → Reach this return; assert exact value/fields + boundary.

### `_row_to_job` — missed `2`
- Function/source range: `268-297`.
- Uncovered lines: `276`, `279`.
- What to test:
  - Branch matrix for `if hasattr(row, "keys"):`; `if not isinstance(payload, dict):`; `if not isinstance(result, dict):`.
  - Return value/shape for `return Job(`.
  - Missed-line implementation checklist:
    - `L276` `payload = {"value": payload}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L279` `result = {"value": result}` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `enqueue` — missed `5`
- Function/source range: `313-375`.
- Uncovered lines: `369`, `371-374`.
- What to test:
  - Branch matrix for `if existing is not None:`; `if not getattr(conn, "in_transaction", False):`; `if existing is not None:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return existing`; `return existing`; `return job`.
  - Missed-line implementation checklist:
    - `L369` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L371` `existing = self._get_by_idempotency(conn, tenant, idem)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L372` `if existing is not None:` → Test condition true + false; assert branch output/side effect.
    - `L373` `return existing` → Reach this return; assert exact value/fields + boundary.
    - `L374` `raise` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `dequeue` — missed `1`
- Function/source range: `377-403`.
- Uncovered lines: `382`.
- What to test:
  - Branch matrix for `if tenant_id is None:`; `if not row:`; `if not getattr(conn, "in_transaction", False):`.
  - Return value/shape for `return None`; `return updated`.
  - Missed-line implementation checklist:
    - `L382` `row = conn.execute(` → Exercise real call path; assert output + side effects + boundary; no test padding.
## `src/app_core/mcp_server.py`

- Covered `202/273`; missed **71**; `73.99%`.

### `_call_action_tool` — missed `16`
- Function/source range: `136-273`.
- Uncovered lines: `140-141`, `147`, `150`, `175`, `189`, `198`, `216-217`, `238-239`, `241-242`, `249-250`, `273`.
- What to test:
  - Branch matrix for `if name == "propose_action":`; `if not action_type:`; `if str(meta.get("tier", "read")) == "read" and not action_type.startswith("preview_"):`; `if name == "get_action_status":`; `if not action_id:`; `if not row:`; `if name == "cancel_action":`; `if not action_id:`.
  - Exception fallback for `except Exception as e:`; `except Exception:`; `except Exception as e:`.
  - Return value/shape for `return {"ok": False, "error": "action_module_unavailable", "message": str(e), "tool": name}`; `return {"ok": False, "error": "missing_action_type", "message": "action_type is required"}`; `return {`; `return {`; `return {"ok": False, "error": "missing_action_id", "message": "action_id is required"}`.
  - Missed-line implementation checklist:
    - `L140` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L141` `return {"ok": False, "error": "action_module_unavailable", "message": str(e), "tool": name}` → Reach this return; assert exact value/fields + boundary.
    - `L147` `return {"ok": False, "error": "missing_action_type", "message": "action_type is required"}` → Reach this return; assert exact value/fields + boundary.
    - `L150` `return {` → Reach this return; assert exact value/fields + boundary.
    - `L175` `return {"ok": False, "error": "missing_action_id", "message": "action_id is required"}` → Reach this return; assert exact value/fields + boundary.
    - `L189` `return {"ok": False, "error": "missing_action_id", "message": "action_id is required"}` → Reach this return; assert exact value/fields + boundary.
    - `L198` `return {"ok": False, "error": "missing_action_id", "message": "action_id is required"}` → Reach this return; assert exact value/fields + boundary.
    - `L216` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L217` `meta = {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L238` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L239` `from app_core import services` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L241` `if not services.verify_password(str(pw)):` → Test condition true + false; assert branch output/side effect.
    - `L242` `return {` → Reach this return; assert exact value/fields + boundary.
    - `L249` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L250` `return {"ok": False, "error": "proof_check_failed", "message": str(e), "action_id": action_id}` → Reach this return; assert exact value/fields + boundary.
    - `L273` `return {"ok": False, "error": "unknown_action_tool", "message": f"Unknown action tool '{name}'", "tool": name}` → Reach this return; assert exact value/fields + boundary.

### `call_tool` — missed `2`
- Function/source range: `275-331`.
- Uncovered lines: `331`, `344`.
- What to test:
  - Branch matrix for `if name == "mcp_status":`; `if tool is None:`; `if not _is_read_tool(tool) and not allow_writes:`; `if name in ACTION_PLACEHOLDER_TOOLS:`; `if isinstance(result, dict):`.
  - Return value/shape for `return {`; `return {`; `return {`; `return self._call_action_tool(name, args, ctx=dict(ctx or {}))`; `return result`.
  - Missed-line implementation checklist:
    - `L331` `return {"ok": True, "tool": name, "result": result}` → Reach this return; assert exact value/fields + boundary.
    - `L344` `return _DEFAULT_SERVER.call_tool(name, arguments, ctx=ctx)` → Reach this return; assert exact value/fields + boundary.

### `list_tools` — missed `1`
- Function/source range: `337-338`.
- Uncovered lines: `338`.
- What to test:
  - Return value/shape for `return _DEFAULT_SERVER.list_tools()`.
  - Missed-line implementation checklist:
    - `L338` `return _DEFAULT_SERVER.list_tools()` → Reach this return; assert exact value/fields + boundary.

### `_register_mcp_tool` — missed `4`
- Function/source range: `347-375`.
- Uncovered lines: `371-373`, `375`.
- What to test:
  - Branch matrix for `if callable(tool_factory):`; `if accepts_keyword(tool_factory, "name") and accepts_keyword(tool_factory, "description"):`; `if callable(add_tool):`; `if accepts_keyword(add_tool, "name"):`; `if accepts_keyword(add_tool, "description"):`; `if callable(tool_factory):`.
  - Return value/shape for `return True`; `return True`; `return True`; `return False`.
  - Missed-line implementation checklist:
    - `L371` `if callable(tool_factory):` → Test condition true + false; assert branch output/side effect.
    - `L372` `tool_factory()(handler)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L373` `return True` → Reach this return; assert exact value/fields + boundary.
    - `L375` `return False` → Reach this return; assert exact value/fields + boundary.

### `create_fastmcp_server` — missed `12`
- Function/source range: `378-406`.
- Uncovered lines: `384-388`, `390-391`, `393-395`, `405-406`.
- What to test:
  - Branch matrix for `for tool in server.list_tools():`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return None`; `return server.call_tool(tool_name, arguments or {})`; `return _call`; `return mcp`.
  - Missed-line implementation checklist:
    - `L384` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L385` `fastmcp_module = importlib.import_module("fastmcp")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L386` `FastMCP = getattr(fastmcp_module, "FastMCP")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L387` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L388` `return None` → Reach this return; assert exact value/fields + boundary.
    - `L390` `mcp = FastMCP(server_name)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L391` `server = MCPServer()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L393` `for tool in server.list_tools():` → Test empty + one + many iterations; assert skipped and processed items.
    - `L394` `tool_name = tool["name"]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L395` `description = str(tool.get("description", "") or "")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L405` `_register_mcp_tool(mcp, tool_name, description, _make())` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L406` `return mcp` → Reach this return; assert exact value/fields + boundary.

### `_make` — missed `4`
- Function/source range: `397-403`.
- Uncovered lines: `397`, `401-403`.
- What to test:
  - Return value/shape for `return server.call_tool(tool_name, arguments or {})`; `return _call`.
  - Missed-line implementation checklist:
    - `L397` `def _make(tool_name: str = tool_name, description: str = description):` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L401` `_call.__name__ = tool_name` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L402` `_call.__doc__ = description` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L403` `return _call` → Reach this return; assert exact value/fields + boundary.

### `_call` — missed `2`
- Function/source range: `398-399`.
- Uncovered lines: `398-399`.
- What to test:
  - Return value/shape for `return server.call_tool(tool_name, arguments or {})`.
  - Missed-line implementation checklist:
    - `L398` `def _call(arguments: dict[str, Any] \| None = None) -> dict[str, Any]:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L399` `return server.call_tool(tool_name, arguments or {})` → Reach this return; assert exact value/fields + boundary.

### `create_fastapi_router` — missed `2`
- Function/source range: `409-467`.
- Uncovered lines: `420-421`.
- What to test:
  - Branch matrix for `if expected:`; `if authorization and authorization.lower().startswith("bearer "):`; `if not provided and x_mcp_token:`; `if provided != expected:`; `if isinstance(body, dict) and isinstance(body.get("arguments"), dict)`; `if result.get("error") == "unknown_tool":`.
  - Exception fallback for `except Exception as e:`; `except Exception:`.
  - Return value/shape for `return {"client": request.client.host if request.client else "", "transport": "http"}`; `return srv.call_tool("mcp_status", {})`; `return {"ok": True, "tools": srv.list_tools()}`; `return result`; `return router`.
  - Missed-line implementation checklist:
    - `L420` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L421` `raise RuntimeError("FastAPI is required for create_fastapi_router") from e` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `mcp_http_call_tool` — missed `3`
- Function/source range: `451-465`.
- Uncovered lines: `454-455`, `464`.
- What to test:
  - Branch matrix for `if isinstance(body, dict) and isinstance(body.get("arguments"), dict)`; `if result.get("error") == "unknown_tool":`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return result`.
  - Missed-line implementation checklist:
    - `L454` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L455` `body = {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L464` `raise HTTPException(status_code=404, detail=result)` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `main` — missed `24`
- Function/source range: `482-537`.
- Uncovered lines: `492-500`, `506`, `510`, `514-516`, `521`, `524-527`, `529-531`, `536-537`.
- What to test:
  - Branch matrix for `if ns.list_tools:`; `if ns.call:`; `if not isinstance(args, dict):`; `if ns.stdio:`; `for line in sys.stdin:`; `if not line:`; `if not isinstance(req, dict):`; `if method in {"list_tools", "tools/list"}:`.
  - Exception fallback for `except Exception as e:`; `except Exception as e:`.
  - Return value/shape for `return 0`; `return 2`; `return 0`; `return 0`; `return 0`.
  - Missed-line implementation checklist:
    - `L492` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L493` `args = json.loads(ns.args) if ns.args else {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L494` `if not isinstance(args, dict):` → Test condition true + false; assert branch output/side effect.
    - `L495` `raise ValueError("--args must be a JSON object")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L496` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L497` `print(json.dumps({"ok": False, "error": "invalid_args", "message": str(e)}))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L498` `return 2` → Reach this return; assert exact value/fields + boundary.
    - `L499` `print(json.dumps(server.call_tool(ns.call, args), indent=2, sort_keys=True, default=str))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L500` `return 0` → Reach this return; assert exact value/fields + boundary.
    - `L506` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L510` `raise ValueError("request must be a JSON object")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L514` `elif method in {"call_tool", "tools/call"}:` → Test preceding conditions false + this condition true + this false.
    - `L515` `name = str(req.get("name") or req.get("tool") or "").strip()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L516` `arguments = (` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L521` `resp = {"ok": True, "result": server.call_tool(name, arguments)}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L524` `name = str(req.get("name") or "").strip()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L525` `if name:` → Test condition true + false; assert branch output/side effect.
    - `L526` `arguments = req.get("arguments") if isinstance(req.get("arguments"), dict) else {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L527` `resp = {"ok": True, "result": server.call_tool(name, arguments)}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L529` `resp = {"ok": False, "error": "unknown_method", "message": "Use method list_tools or call_tool"}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L530` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L531` `resp = {"ok": False, "error": "invalid_request", "message": str(e)}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L536` `parser.print_help()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L537` `return 0` → Reach this return; assert exact value/fields + boundary.

### `<module>` — missed `1`
- Function/source range: `0-0`.
- Uncovered lines: `541`.
- What to test:
  - Missed-line implementation checklist:
    - `L541` `raise SystemExit(main())` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
## `src/app_core/services/__init__.py`

- Covered `19/23`; missed **4**; `82.61%`.

### `<module>` — missed `4`
- Function/source range: `0-0`.
- Uncovered lines: `56`, `60`, `63-64`.
- What to test:
  - Missed-line implementation checklist:
    - `L56` `globals()["net_types"] = getattr(_m, "net_types")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L60` `globals()["_print_raw"] = getattr(_m, "_print_raw")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L63` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L64` `logger.debug("services facade: failed to set compatibility aliases", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
## `src/app_core/services/_monolith.py`

- Covered `4930/5468`; missed **538**; `90.16%`.

### `_seed_defaults` — missed `8`
- Function/source range: `294-443`.
- Uncovered lines: `364-365`, `391`, `411`, `440-443`.
- What to test:
  - Branch matrix for `for key, spec in SETTINGS_CATALOG.items():`; `for r in _SEED.get("rooms", []):`; `for p in _SEED.get("rate_plans", []):`; `for i in _SEED.get("inventory", []):`; `for c in _SEED.get("expense_categories", []):`; `for a in _SEED.get("activities", []):`; `for r in conn.execute("SELECT id, item_name FROM inventory").fetchall()`; `for m in _SEED.get("meals", []):`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`.
  - Missed-line implementation checklist:
    - `L364` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L365` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L391` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L411` `conn.execute(` → Temporary SQLite; inspect rows + params + rollback + constraints.
    - `L440` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L441` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L442` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L443` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `is_session_unlocked` — missed `1`
- Function/source range: `857-869`.
- Uncovered lines: `865`.
- What to test:
  - Branch matrix for `if not _session["unlocked"]:`; `if timeout < 0:`; `if _session["last_activity"] and (datetime.now() - _session["last_activity"]).total_seconds() > timeout * 60:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return False`; `return False`; `return True`.
  - Missed-line implementation checklist:
    - `L865` `timeout = 0` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `get_all_guests` — missed `4`
- Function/source range: `1129-1176`.
- Uncovered lines: `1170-1171`, `1173-1174`.
- What to test:
  - Branch matrix for `if q:`; `for r in rows:`; `for rr in res_ids:`; `if b and b > 0:`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return out`.
  - Missed-line implementation checklist:
    - `L1170` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1171` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1173` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1174` `d["outstanding"] = 0.0` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `get_guest_portfolio` — missed `10`
- Function/source range: `1436-1585`.
- Uncovered lines: `1472-1473`, `1502`, `1533`, `1537-1538`, `1545-1548`.
- What to test:
  - Branch matrix for `if not guest:`; `for r in rows:`; `for x in conn.execute(`; `for x in conn.execute(`; `if status not in ("Cancelled", "No-Show", "Deleted"):`; `if due > 0:`; `if status == "Checked Out":`; `if rn:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return None`; `return {`.
  - Missed-line implementation checklist:
    - `L1472` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1473` `nights = 0` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1502` `completed_stays += 1` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1533` `all_pos.append(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1537` `if not x.get("voided_at"):` → Test condition true + false; assert branch output/side effect.
    - `L1538` `all_payments.append(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1545` `name = (x.get("item_description") or "Item").strip()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1546` `qty = float(x.get("quantity") or 0)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1547` `gross = qty * float(x.get("unit_price") or 0) + float(x.get("tax_amount") or 0)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1548` `pos_totals[name] = pos_totals.get(name, 0.0) + gross` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `update_housekeeping_status` — missed `10`
- Function/source range: `1635-1653`.
- Uncovered lines: `1643-1647`, `1649-1653`.
- What to test:
  - Branch matrix for `if status not in allowed:`; `if status in ("Clean", "Inspected"):`; `if task_status == "done":`.
  - Missed-line implementation checklist:
    - `L1643` `task_status = "done" if status == "Clean" else "inspected"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1644` `ts_parts = ["status=?"]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1645` `params: list[str \| int] = [task_status]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1646` `if task_status == "done":` → Test condition true + false; assert branch output/side effect.
    - `L1647` `ts_parts.append("completed_at=COALESCE(completed_at, datetime('now','localtime'))")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1649` `ts_parts.append("completed_at=COALESCE(completed_at, datetime('now','localtime'))")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1650` `ts_parts.append("inspected_at=COALESCE(inspected_at, datetime('now','localtime'))")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1651` `params.append(int(room_id))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1652` `_hk_upd_sql = f"UPDATE housekeeping_tasks SET {', '.join(ts_parts)} WHERE room_id=? AND status IN ('pending','in_progress')"  # nosec B608` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1653` `conn.execute(_hk_upd_sql, params)` → Temporary SQLite; inspect rows + params + rollback + constraints.

### `update_rate_rule` — missed `1`
- Function/source range: `1780-1828`.
- Uncovered lines: `1805`.
- What to test:
  - Branch matrix for `if not row:`; `for k, v in fields.items():`; `if k in allowed:`; `if vals.get("adjustment_type") not in ("amount", "percent", "fixed_night"):`.
  - Return value/shape for `return rid`.
  - Missed-line implementation checklist:
    - `L1805` `vals["adjustment_type"] = "amount"` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `resolve_reservation_pricing` — missed `11`
- Function/source range: `1869-1963`.
- Uncovered lines: `1875-1876`, `1895-1896`, `1899-1900`, `1903-1904`, `1922`, `1927`, `1931`.
- What to test:
  - Branch matrix for `if rate_plan_id not in (None, "", 0, "0"):`; `if plan:`; `if apply_rules:`; `for rr in rules:`; `if not _rate_rule_applies(`; `if at == "percent":`; `elif at == "fixed_night":`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return snapshot`.
  - Missed-line implementation checklist:
    - `L1875` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1876` `room_id = 0` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1895` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1896` `plan = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1899` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1900` `nights = 1` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1903` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1904` `agreed = 0.0` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1922` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L1927` `resolved = round(resolved * (1.0 + av / 100.0), 2)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1931` `resolved = round(resolved + av, 2)` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `quote_reservation_pricing` — missed `4`
- Function/source range: `1966-2017`.
- Uncovered lines: `1970-1971`, `1981-1982`.
- What to test:
  - Branch matrix for `if not check_in or not check_out:`; `if rate_val is None:`.
  - Exception fallback for `except Exception:`; `except Exception as e:`; `except Exception:`.
  - Return value/shape for `return snap`.
  - Missed-line implementation checklist:
    - `L1970` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1971` `raise ValueError("Room is required for pricing quote.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L1981` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1982` `rate_val = None` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `create_room_block` — missed `1`
- Function/source range: `2059-2082`.
- Uncovered lines: `2070`.
- What to test:
  - Branch matrix for `if d2 <= d1:`; `if block_type not in ("OOO", "OOS"):`; `if not room:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return bid`.
  - Missed-line implementation checklist:
    - `L2070` `block_type = "OOO"` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_room_has_active_block` — missed `2`
- Function/source range: `2098-2111`.
- Uncovered lines: `2109`, `2111`.
- What to test:
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return bool(row)`; `return False`.
  - Missed-line implementation checklist:
    - `L2109` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2111` `return False` → Reach this return; assert exact value/fields + boundary.

### `create_housekeeping_task` — missed `2`
- Function/source range: `2158-2189`.
- Uncovered lines: `2186-2187`.
- What to test:
  - Branch matrix for `if not room:`; `if room["housekeeping_status"] not in ("Out of Order",):`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return tid`.
  - Missed-line implementation checklist:
    - `L2186` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2187` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `update_housekeeping_task` — missed `5`
- Function/source range: `2231-2272`.
- Uncovered lines: `2260`, `2262-2264`, `2268`.
- What to test:
  - Branch matrix for `if not row:`; `if task_type is not None:`; `if priority is not None:`; `if assignee is not None:`; `if due_at is not None:`; `if notes is not None:`; `if reservation_id is not None:`; `if reservation_id in ("", 0, "0"):`.
  - Return value/shape for `return tid`; `return tid`.
  - Missed-line implementation checklist:
    - `L2260` `rid = int(reservation_id)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2262` `r = conn.execute("SELECT id FROM reservations WHERE id=?", (rid,)).fetchone()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2263` `if not r:` → Test condition true + false; assert branch output/side effect.
    - `L2264` `raise ValueError("Reservation not found.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L2268` `return tid` → Reach this return; assert exact value/fields + boundary.

### `create_reservation` — missed `2`
- Function/source range: `2302-2413`.
- Uncovered lines: `2360-2361`.
- What to test:
  - Branch matrix for `if not guest_name or not guest_name.strip():`; `if not isinstance(room_id, int) or room_id <= 0:`; `if agreed_nightly_rate < 0:`; `if d2 <= d1:`; `if nights < int(get_setting("min_nights", "1")):`; `if nights > int(get_setting("max_nights", "365")):`; `if rate_plan_id is not None and not isinstance(rate_plan_id, int):`; `if not allow_over and not check_room_availability(room_id, ci, co):`.
  - Exception fallback for `except ValueError:`; `except Exception:`.
  - Return value/shape for `return rid`.
  - Missed-line implementation checklist:
    - `L2360` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2361` `pricing_snapshot_json = "{}"` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_ensure_checkout_housekeeping_task` — missed `2`
- Function/source range: `2416-2446`.
- Uncovered lines: `2445-2446`.
- What to test:
  - Branch matrix for `if not room_id:`; `if row:`; `if reservation_id`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return None`; `return row["id"]`; `return create_housekeeping_task(`; `return None`.
  - Missed-line implementation checklist:
    - `L2445` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2446` `return None` → Reach this return; assert exact value/fields + boundary.

### `update_reservation_status` — missed `2`
- Function/source range: `2449-2466`.
- Uncovered lines: `2465-2466`.
- What to test:
  - Branch matrix for `if not row:`; `if new_status not in STATUS_TRANSITIONS.get(current, []):`; `if new_status in ("Checked Out", "Cancelled", "No-Show"):`; `if new_status == "Checked Out":`.
  - Exception fallback for `except Exception:`.
  - Missed-line implementation checklist:
    - `L2465` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2466` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `_void_pos_item_inner` — missed `14`
- Function/source range: `2634-2710`.
- Uncovered lines: `2641-2642`, `2652-2653`, `2659-2660`, `2662`, `2665-2666`, `2668`, `2690-2691`, `2695-2696`.
- What to test:
  - Branch matrix for `if recipe_logs:`; `for lg in recipe_logs:`; `if abs(lqty) <= 1e-12:`; `if bid:`; `elif inv_id:`; `if bid:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Missed-line implementation checklist:
    - `L2641` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2642` `inv_id = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2652` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2653` `recipe_logs = []` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2659` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2660` `lqty = 0.0` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2662` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L2665` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2666` `bid = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2668` `cur.execute(` → Temporary SQLite; inspect rows + params + rollback + constraints.
    - `L2690` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2691` `bid = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2695` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2696` `lot = None` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `get_reservation_edit_policy` — missed `2`
- Function/source range: `2734-2775`.
- Uncovered lines: `2762-2763`.
- What to test:
  - Branch matrix for `if not row:`; `if not pol.get("editable"):`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return {"found": False, "editable": False, "reason": "Reservation not found.", "reservation": None}`; `return {`.
  - Missed-line implementation checklist:
    - `L2762` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2763` `bal = 0.0` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `preview_reservation_modification` — missed `6`
- Function/source range: `2778-2848`.
- Uncovered lines: `2803`, `2805`, `2817-2818`, `2832`, `2836`.
- What to test:
  - Branch matrix for `if d2 <= d1:`; `if new_rate < 0:`; `if nights < int(get_setting("min_nights", "1")):`; `if nights > int(get_setting("max_nights", "365")):`; `if not policy.get("found"):`; `if not policy.get("editable"):`; `if not available:`; `if int(row.get("room_id") or 0) != int(new_room_id):`.
  - Exception fallback for `except Exception:`; `except ValueError:`; `except Exception:`.
  - Return value/shape for `return {"ok": False, "error": "Invalid rate or room."}`; `return {"ok": False, "error": "Dates must be YYYY-MM-DD."}`; `return {"ok": False, "error": "Check-out must be after check-in."}`; `return {"ok": False, "error": "Rate cannot be negative."}`; `return {"ok": False, "error": f"Below min nights ({get_setting('min_nights', '1')})."}`.
  - Missed-line implementation checklist:
    - `L2803` `return {"ok": False, "error": "Reservation not found."}` → Reach this return; assert exact value/fields + boundary.
    - `L2805` `return {"ok": False, "error": (policy.get("reasons") or ["Reservation is not editable."])[0], "policy": policy}` → Reach this return; assert exact value/fields + boundary.
    - `L2817` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2818` `old_nights = 0` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2832` `changes.append("source_detail")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2836` `changes.append("booking_notes")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `modify_reservation` — missed `14`
- Function/source range: `2851-2973`.
- Uncovered lines: `2869`, `2874`, `2876`, `2909-2915`, `2917-2918`, `2928`, `2930`.
- What to test:
  - Branch matrix for `if d2 <= d1:`; `if new_rate < 0:`; `if nights < int(get_setting("min_nights", "1")):`; `if nights > int(get_setting("max_nights", "365")):`; `if not allow_over and not check_room_availability(new_room_id, new_ci, new_co, exclude_res_id=rid):`; `if not row:`; `if row["status"] not in ("Reserved", "Checked In"):`; `if booking_notes is None:`.
  - Exception fallback for `except ValueError:`; `except Exception:`; `except Exception:`.
  - Missed-line implementation checklist:
    - `L2869` `raise ValueError("Check-out must be after check-in.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L2874` `raise ValueError("Below min nights.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L2876` `raise ValueError("Above max nights.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L2909` `inp = pricing_snapshot.setdefault("inputs", {})` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2910` `inp["group_id"] = gm.get("id")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2911` `inp["group_name"] = gm.get("name")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2912` `inp["group_type"] = gm.get("group_type")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2913` `inp["group_role"] = gm.get("role")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2914` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2915` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2917` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2918` `pricing_snapshot_json = "{}"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2928` `raise ValueError("Reservation not found.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L2930` `raise ValueError(f"Cannot modify a '{cur_row['status']}' reservation.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `delete_reservation` — missed `2`
- Function/source range: `2976-3003`.
- Uncovered lines: `2992`, `2997`.
- What to test:
  - Branch matrix for `if not row:`; `if row["status"] != "Reserved":`; `if conn.execute("SELECT 1 FROM payments WHERE reservation_id=? AND voided_at IS NULL", (rid,)).fetchone():`; `if conn.execute("SELECT 1 FROM pos_tabs WHERE reservation_id=? AND voided_at IS NULL", (rid,)).fetchone():`; `if conn.execute(`; `if conn.execute(`.
  - Missed-line implementation checklist:
    - `L2992` `raise ValueError("Cannot delete a reservation with extra services. Cancel/void instead.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L2997` `raise ValueError("Cannot delete a reservation with discounts/adjustments. Cancel/void instead.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `create_service_catalog_item` — missed `1`
- Function/source range: `3069-3099`.
- Uncovered lines: `3097`.
- What to test:
  - Branch matrix for `if not name:`; `if unit_price < 0:`; `if "UNIQUE" in str(e).upper():`.
  - Exception fallback for `except Exception:`; `except Exception as e:`.
  - Return value/shape for `return sid`.
  - Missed-line implementation checklist:
    - `L3097` `raise` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `update_service_catalog_item` — missed `1`
- Function/source range: `3102-3146`.
- Uncovered lines: `3144`.
- What to test:
  - Branch matrix for `if not row:`; `if not vals["name"]:`; `if vals["unit_price"] < 0:`; `if "UNIQUE" in str(e).upper():`.
  - Exception fallback for `except Exception:`; `except Exception as e:`.
  - Return value/shape for `return sid`.
  - Missed-line implementation checklist:
    - `L3144` `raise` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `add_reservation_service` — missed `2`
- Function/source range: `3166-3243`.
- Uncovered lines: `3182`, `3187`.
- What to test:
  - Branch matrix for `if qty <= 0:`; `if not res:`; `if res["status"] in ("Cancelled", "No-Show", "Deleted", "Checked Out"):`; `if service_id not in (None, "", 0, "0"):`; `if not svc:`; `if not svc["active"]:`; `if not desc:`; `if unit_price is None:`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return rsid`.
  - Missed-line implementation checklist:
    - `L3182` `raise ValueError("Quantity must be greater than 0.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L3187` `raise ValueError(f"Cannot add services to a '{res['status']}' reservation.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `void_reservation_service` — missed `3`
- Function/source range: `3246-3278`.
- Uncovered lines: `3265-3266`, `3268`.
- What to test:
  - Branch matrix for `if not row:`; `if row["voided_at"] or row["status"] == "voided":`; `if pkg_link and not pkg_link["voided_at"] and (pkg_link["status"] or "").lower() != "voided":`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return rsid`; `return rsid`.
  - Missed-line implementation checklist:
    - `L3265` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L3266` `pkg_link = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L3268` `raise ValueError(` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `_reverse_reservation_services` — missed `2`
- Function/source range: `3281-3292`.
- Uncovered lines: `3287-3288`.
- What to test:
  - Branch matrix for `for r in rows:`.
  - Return value/shape for `return len(rows)`.
  - Missed-line implementation checklist:
    - `L3287` `_reverse(cur, "RSVC", r["id"], entry_type_filter=("CHARGE",))` → Assert audit/ledger row + exact amounts + void/idempotency + rollback.
    - `L3288` `cur.execute(` → Temporary SQLite; inspect rows + params + rollback + constraints.

### `_reverse_reservation_discounts` — missed `5`
- Function/source range: `3295-3311`.
- Uncovered lines: `3301-3302`, `3306-3308`.
- What to test:
  - Branch matrix for `for r in rows:`; `if vid and vid["voucher_id"]:`.
  - Return value/shape for `return len(rows)`.
  - Missed-line implementation checklist:
    - `L3301` `_reverse(cur, "DISC", r["id"], entry_type_filter=("CHARGE",))` → Assert audit/ledger row + exact amounts + void/idempotency + rollback.
    - `L3302` `cur.execute(` → Temporary SQLite; inspect rows + params + rollback + constraints.
    - `L3306` `vid = cur.execute("SELECT voucher_id FROM reservation_discounts WHERE id=?", (r["id"],)).fetchone()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L3307` `if vid and vid["voucher_id"]:` → Test condition true + false; assert branch output/side effect.
    - `L3308` `cur.execute(` → Temporary SQLite; inspect rows + params + rollback + constraints.

### `create_discount_voucher` — missed `2`
- Function/source range: `3327-3375`.
- Uncovered lines: `3343`, `3373`.
- What to test:
  - Branch matrix for `if not code:`; `if discount_type not in ("amount", "percent"):`; `if value <= 0:`; `if discount_type == "percent" and value > 100:`; `if "UNIQUE" in str(e).upper():`.
  - Exception fallback for `except Exception:`; `except Exception as e:`.
  - Return value/shape for `return vid`.
  - Missed-line implementation checklist:
    - `L3343` `discount_type = "amount"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L3373` `raise` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `update_discount_voucher` — missed `7`
- Function/source range: `3378-3452`.
- Uncovered lines: `3410`, `3413-3414`, `3447-3450`.
- What to test:
  - Branch matrix for `if not row:`; `if not vals["code"]:`; `if vals["discount_type"] not in ("amount", "percent"):`; `if vals["value"] <= 0:`; `if vals["discount_type"] == "percent" and vals["value"] > 100:`; `if vals["max_uses"] in ("", None):`; `if vals["max_uses"] < 0:`; `if "UNIQUE" in str(e).upper():`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception as e:`.
  - Return value/shape for `return vid`.
  - Missed-line implementation checklist:
    - `L3410` `vals["discount_type"] = "amount"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L3413` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L3414` `raise ValueError("Invalid discount value.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L3447` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L3448` `if "UNIQUE" in str(e).upper():` → Test condition true + false; assert branch output/side effect.
    - `L3449` `raise ValueError("A voucher with this code already exists.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L3450` `raise` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `apply_reservation_discount` — missed `2`
- Function/source range: `3472-3552`.
- Uncovered lines: `3512`, `3534`.
- What to test:
  - Branch matrix for `if not res:`; `if res["status"] in ("Cancelled", "No-Show", "Deleted", "Checked Out"):`; `if code:`; `if not voucher:`; `if not voucher["active"]:`; `if mu not in (None, "") and int(voucher["used_count"] or 0) >= int(mu):`; `if vf and today < vf:`; `if vt and today > vt:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return did`.
  - Missed-line implementation checklist:
    - `L3512` `discount_type = "amount"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L3534` `raise ValueError("Discount amount resolves to 0.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `void_reservation_discount` — missed `5`
- Function/source range: `3555-3574`.
- Uncovered lines: `3561`, `3563`, `3570`, `3573-3574`.
- What to test:
  - Branch matrix for `if not row:`; `if row["voided_at"] or row["status"] == "voided":`; `if row.get("voucher_id"):`.
  - Return value/shape for `return did`; `return did`.
  - Missed-line implementation checklist:
    - `L3561` `raise ValueError("Discount not found.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L3563` `return did` → Reach this return; assert exact value/fields + boundary.
    - `L3570` `conn.execute(` → Temporary SQLite; inspect rows + params + rollback + constraints.
    - `L3573` `_audit("reservation_discount_void", "reservation_discount", did, f"res={row['reservation_id']}")` → Assert audit/ledger row + exact amounts + void/idempotency + rollback.
    - `L3574` `return did` → Reach this return; assert exact value/fields + boundary.

### `get_expiring_batches` — missed `5`
- Function/source range: `3718-3741`.
- Uncovered lines: `3735-3739`.
- What to test:
  - Branch matrix for `if include_expired:`; `for r in rows:`; `if r["id"] in have:`.
  - Return value/shape for `return [b for b in batches if float(b.get("quantity_remaining") or 0) > 0]`.
  - Missed-line implementation checklist:
    - `L3735` `d = dict(r)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L3736` `st, days = barcodes.expiry_status(d.get("expiry_date"), warn)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L3737` `d["expiry_state"] = st` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L3738` `d["days_to_expiry"] = days` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L3739` `batches.append(d)` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_create_opening_stock_batch` — missed `2`
- Function/source range: `3759-3835`.
- Uncovered lines: `3828-3829`.
- What to test:
  - Branch matrix for `if abs(qty) <= 1e-9:`; `if sld and sld > 0:`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return None`; `return bid`.
  - Missed-line implementation checklist:
    - `L3828` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L3829` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `create_inventory_batch` — missed `4`
- Function/source range: `3838-3951`.
- Uncovered lines: `3866-3867`, `3917-3918`.
- What to test:
  - Branch matrix for `if password == "__session__":`; `if not is_session_unlocked():`; `elif password is not None and password != "":`; `if not verify_password(password):`; `if qty <= 0:`; `if ucost < 0:`; `if not item:`; `if not item["active"]:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return dict(batch) if batch else {"id": bid, "lot_code": lot}`.
  - Missed-line implementation checklist:
    - `L3866` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L3867` `ucost = 0.0` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L3917` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L3918` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `_print_text_label` — missed `1`
- Function/source range: `3995-4030`.
- Uncovered lines: `3999`.
- What to test:
  - Branch matrix for `if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,200}", str(filename)):`; `if dir_fd is not None:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return ok, msg, str(out_path)`.
  - Missed-line implementation checklist:
    - `L3999` `raise ValueError("Invalid label filename.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `_select_batches_for_sale` — missed `4`
- Function/source range: `4089-4145`.
- Uncovered lines: `4103`, `4109`, `4114`, `4131`.
- What to test:
  - Branch matrix for `if specific_batch_id is not None:`; `if not b:`; `if state == "expired" and block_expired:`; `if avail + 1e-9 < qty_needed_f and not allow_negative:`; `if overflow > 1e-9 and not allow_negative:`; `for b in rows:`; `if state == "expired" and block_expired:`; `if avail <= 1e-9:`.
  - Return value/shape for `return allocs, overflow`; `return allocs, overflow`.
  - Missed-line implementation checklist:
    - `L4103` `raise ValueError("Selected batch not found for item.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L4109` `raise ValueError(f"Insufficient quantity in batch {b['lot_code']}.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L4114` `raise ValueError(f"Insufficient quantity in batch {b['lot_code']}.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L4131` `continue` → Include item that triggers skip + valid item; assert only valid side effect.

### `_add_pos_item_tx` — missed `25`
- Function/source range: `4170-4695`.
- Uncovered lines: `4234-4235`, `4274`, `4278`, `4389-4390`, `4400`, `4413`, `4416`, `4545`, `4556-4561`, `4578-4579`, `4592-4596`, `4601`, `4612`.
- What to test:
  - Branch matrix for `if not isinstance(qty, int) or qty <= 0:`; `if price < 0:`; `if not desc or not desc.strip():`; `if inv_id is not None:`; `if not is_walkin:`; `if not isinstance(reservation_id, int):`; `if not r:`; `if r["status"] not in ("Reserved", "Checked In"):`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception as e:`; `except Exception:`.
  - Return value/shape for `return {`; `return {`; `return {`; `return {`; `return {`.
  - Missed-line implementation checklist:
    - `L4234` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L4235` `tracked = False` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L4274` `raise ValueError(` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L4278` `missing.append(f"{c['item_name']} (need {need:g})")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L4389` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L4390` `spec = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L4400` `raise ValueError("Insufficient batch stock available for the requested quantity.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L4413` `break` → Create termination + extra input; assert extra not processed.
    - `L4416` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L4545` `raise ValueError("Batch allocation mismatch for requested quantity.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L4556` `if not allow_neg and float(inv["stock_qty"] or 0) < qty:` → Test condition true + false; assert branch output/side effect.
    - `L4557` `raise ValueError(f"Insufficient stock: {inv['stock_qty']} available, {qty} requested.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L4558` `cost_at_sale = float(inv["unit_cost"] or 0)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L4559` `net = price * qty` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L4560` `tax = calculate_charge_tax("pos", net, nights=0, taxable=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L4561` `cur.execute(` → Temporary SQLite; inspect rows + params + rollback + constraints.
    - `L4578` `pid = cur.lastrowid` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L4579` `_post(` → Assert audit/ledger row + exact amounts + void/idempotency + rollback.
    - `L4592` `if cost_at_sale > 0:` → Test condition true + false; assert branch output/side effect.
    - `L4593` `cogs = round(cost_at_sale * qty, 2)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L4594` `_post(cur, "POS", pid, "COGS", "COGS", cogs, 0, 0, 0, "", f"COGS POS #{pid}: {desc.strip()} x{qty}")` → Assert audit/ledger row + exact amounts + void/idempotency + rollback.
    - `L4595` `conn.execute("UPDATE inventory SET stock_qty = stock_qty - ? WHERE id=?", (qty, inv_id))` → Temporary SQLite; inspect rows + params + rollback + constraints.
    - `L4596` `conn.execute(` → Temporary SQLite; inspect rows + params + rollback + constraints.
    - `L4601` `return {` → Reach this return; assert exact value/fields + boundary.
    - `L4612` `raise ValueError(f"Insufficient stock: {inv['stock_qty']} available, {qty} requested.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `add_inventory_item` — missed `17`
- Function/source range: `4892-5022`.
- Uncovered lines: `4915-4916`, `4920-4921`, `4923`, `4930-4931`, `4934-4935`, `4941-4942`, `4969-4970`, `5016-5017`, `5021-5022`.
- What to test:
  - Branch matrix for `if not name or not name.strip():`; `if check_limit is not None:`; `if not _ent.get("allowed"):`; `if abs(float(stock)) > 1e-9:`; `if not exists:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return item_id`; `return None`.
  - Missed-line implementation checklist:
    - `L4915` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L4916` `check_limit = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L4920` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L4921` `_ent = {"allowed": True}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L4923` `raise ValueError(` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L4930` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L4931` `track_batches = 0` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L4934` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L4935` `shelf_life_days = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L4941` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L4942` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L4969` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L4970` `cur.execute(` → Temporary SQLite; inspect rows + params + rollback + constraints.
    - `L5016` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L5017` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L5021` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L5022` `return None` → Reach this return; assert exact value/fields + boundary.

### `update_inventory_item` — missed `20`
- Function/source range: `5025-5083`.
- Uncovered lines: `5056-5057`, `5059-5060`, `5062-5063`, `5065-5070`, `5072-5077`, `5079-5080`.
- What to test:
  - Branch matrix for `if not name or not name.strip():`; `if sku is not None:`; `if barcode is not None:`; `if barcode_type is not None:`; `if track_batches is not None:`; `if shelf_life_days is not None:`; `if default_supplier is not None:`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Missed-line implementation checklist:
    - `L5056` `sets.append("sku=?")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L5057` `params.append((sku or "").strip() or None)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L5059` `sets.append("barcode=?")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L5060` `params.append((barcode or "").strip() or None)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L5062` `sets.append("barcode_type=?")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L5063` `params.append((barcode_type or "code128"))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L5065` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L5066` `tb = int(track_batches or 0)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L5067` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L5068` `tb = 0` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L5069` `sets.append("track_batches=?")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L5070` `params.append(tb)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L5072` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L5073` `sld = int(shelf_life_days) if shelf_life_days not in ("", "None") else None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L5074` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L5075` `sld = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L5076` `sets.append("shelf_life_days=?")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L5077` `params.append(sld)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L5079` `sets.append("default_supplier=?")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L5080` `params.append((default_supplier or "").strip())` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_sync_meal_to_inventory` — missed `6`
- Function/source range: `5201-5247`.
- Uncovered lines: `5208`, `5213-5217`.
- What to test:
  - Branch matrix for `if linked_id:`; `if not exists:`; `if not linked_id:`; `if conflict:`; `if used and int(used["id"]) != int(meal_id):`; `for ing in ingredients:`.
  - Return value/shape for `return linked_id`.
  - Missed-line implementation checklist:
    - `L5208` `linked_id = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L5213` `used = conn.execute("SELECT id FROM meals WHERE linked_inventory_id=?", (conflict["id"],)).fetchone()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L5214` `if used and int(used["id"]) != int(meal_id):` → Test condition true + false; assert branch output/side effect.
    - `L5215` `raise ValueError(f"Inventory item name '{name}' is already used by another meal.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L5216` `linked_id = conflict["id"]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L5217` `conn.execute(` → Temporary SQLite; inspect rows + params + rollback + constraints.

### `create_meal` — missed `1`
- Function/source range: `5250-5289`.
- Uncovered lines: `5280`.
- What to test:
  - Branch matrix for `if not name or not str(name).strip():`; `if price < 0:`; `if "UNIQUE" in str(e).upper():`; `for ing in norm:`.
  - Exception fallback for `except Exception:`; `except Exception as e:`.
  - Return value/shape for `return {"id": meal_id, "linked_inventory_id": linked_id}`.
  - Missed-line implementation checklist:
    - `L5280` `raise` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `update_meal` — missed `7`
- Function/source range: `5292-5338`.
- Uncovered lines: `5297`, `5300-5301`, `5322-5325`.
- What to test:
  - Branch matrix for `if not name or not str(name).strip():`; `if not row:`; `if "UNIQUE" in str(e).upper():`; `for ing in norm:`; `if not active and linked_id:`.
  - Exception fallback for `except Exception:`; `except Exception as e:`.
  - Return value/shape for `return {"id": meal_id, "linked_inventory_id": linked_id}`.
  - Missed-line implementation checklist:
    - `L5297` `raise ValueError("Meal name is required.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L5300` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L5301` `raise ValueError("Selling price must be a number.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L5322` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L5323` `if "UNIQUE" in str(e).upper():` → Test condition true + false; assert branch output/side effect.
    - `L5324` `raise ValueError("A meal with this name already exists.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L5325` `raise` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `delete_meal` — missed `1`
- Function/source range: `5372-5384`.
- Uncovered lines: `5376`.
- What to test:
  - Branch matrix for `if not m:`; `if m["linked_inventory_id"]:`.
  - Return value/shape for `return True`.
  - Missed-line implementation checklist:
    - `L5376` `raise ValueError("Meal not found.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `restock_inventory` — missed `4`
- Function/source range: `5387-5424`.
- Uncovered lines: `5398-5399`, `5404-5405`.
- What to test:
  - Branch matrix for `if password == "__session__":`; `if not is_session_unlocked():`; `elif not verify_password(password):`; `if not isinstance(item_id, int) or item_id <= 0:`; `if qty <= 0:`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return batch`.
  - Missed-line implementation checklist:
    - `L5398` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L5399` `raise ValueError("Quantity must be positive.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L5404` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L5405` `unit_cost = 0.0` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_payment_shift_id` — missed `3`
- Function/source range: `5566-5577`.
- Uncovered lines: `5568`, `5575-5576`.
- What to test:
  - Branch matrix for `if shift_id in ("", 0):`; `if shift_id is None and auto_link_cash_shift:`; `if str(method or "").strip().lower() == "cash":`; `if shift:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return shift_id`.
  - Missed-line implementation checklist:
    - `L5568` `shift_id = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L5575` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L5576` `shift_id = None` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_record_refund_tx` — missed `2`
- Function/source range: `5637-5697`.
- Uncovered lines: `5667`, `5670`.
- What to test:
  - Branch matrix for `if amount <= 0:`; `if normalize_allocation:`; `if shift_id in ("", 0):`; `if replay_id is not None:`; `if check_paid:`; `if amount > paid:`.
  - Return value/shape for `return replay_id, False`; `return pid, True`.
  - Missed-line implementation checklist:
    - `L5667` `shift_id = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L5670` `return replay_id, False` → Reach this return; assert exact value/fields + boundary.

### `_summarize_payment_allocations` — missed `2`
- Function/source range: `5777-5823`.
- Uncovered lines: `5819-5820`.
- What to test:
  - Branch matrix for `for r in rows:`; `if not raw or raw in ("{}", "null", "None"):`; `if not isinstance(obj, dict):`; `if not lines and not obj.get("unallocated"):`; `if not lines and not obj.get("unallocated"):`; `for k, v in (lines or {}).items():`; `if val <= 0:`; `if ua > 0:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return out`; `return out`.
  - Missed-line implementation checklist:
    - `L5819` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L5820` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `create_activity` — missed `1`
- Function/source range: `6029-6057`.
- Uncovered lines: `6055`.
- What to test:
  - Branch matrix for `if not name or not str(name).strip():`; `if price < 0:`; `if "UNIQUE" in str(e).upper():`.
  - Exception fallback for `except Exception:`; `except Exception as e:`.
  - Return value/shape for `return aid`.
  - Missed-line implementation checklist:
    - `L6055` `raise` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `update_activity` — missed `1`
- Function/source range: `6060-6093`.
- Uncovered lines: `6091`.
- What to test:
  - Branch matrix for `if password is not None and password != "" and not verify_password(password):`; `if not name or not str(name).strip():`; `if price < 0:`; `if not row:`; `if "UNIQUE" in str(e).upper():`.
  - Exception fallback for `except Exception:`; `except Exception as e:`.
  - Return value/shape for `return True`.
  - Missed-line implementation checklist:
    - `L6091` `raise` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `set_activity_active` — missed `1`
- Function/source range: `6096-6107`.
- Uncovered lines: `6101`.
- What to test:
  - Branch matrix for `if not row:`.
  - Return value/shape for `return True`.
  - Missed-line implementation checklist:
    - `L6101` `raise ValueError("Activity not found.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `book_activity` — missed `4`
- Function/source range: `6110-6147`.
- Uncovered lines: `6115`, `6118-6119`, `6121`.
- What to test:
  - Branch matrix for `if not act:`; `if qty <= 0:`; `if scheduled_at:`; `if notes:`; `if n:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return {`.
  - Missed-line implementation checklist:
    - `L6115` `raise ValueError("Activity/trip not found or inactive.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L6118` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L6119` `qty = 1` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L6121` `raise ValueError("Quantity must be a positive integer.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `get_activity_stats` — missed `2`
- Function/source range: `6180-6220`.
- Uncovered lines: `6185-6186`.
- What to test:
  - Branch matrix for `if activity_id is not None:`; `if activity_id is None:`; `for a in (`; `if a["id"] not in seen:`.
  - Return value/shape for `return stats`.
  - Missed-line implementation checklist:
    - `L6185` `filt += " AND p.activity_id=?"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L6186` `params.append(int(activity_id))` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `get_balance_breakdown` — missed `2`
- Function/source range: `6260-6318`.
- Uncovered lines: `6291-6292`.
- What to test:
  - Branch matrix for `if not r:`; `if r["status"] in ("Cancelled", "No-Show", "Deleted"):`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return None`; `return {`; `return {`.
  - Missed-line implementation checklist:
    - `L6291` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L6292` `alloc_summary = {` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_print_raw_socket` — missed `1`
- Function/source range: `6566-6582`.
- Uncovered lines: `6571`.
- What to test:
  - Branch matrix for `if size > 5 * 1024 * 1024:`; `if not data:`; `if b"\x1b" not in data and b"\x1d" not in data and b"^XA" not in data:`.
  - Return value/shape for `return`.
  - Missed-line implementation checklist:
    - `L6571` `raise ValueError("Refusing to send oversized print payload (>5MB).")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `_validate_print_filepath` — missed `2`
- Function/source range: `6624-6654`.
- Uncovered lines: `6650-6651`.
- What to test:
  - Branch matrix for `if "\x00" in raw or not raw.strip() or raw.startswith("~"):`; `if not candidate.is_absolute():`; `for root in _allowed_print_roots():`; `if rp == candidate and rp.is_file():`; `if safe_candidate is None:`; `if size > 5 * 1024 * 1024:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return safe_candidate`.
  - Missed-line implementation checklist:
    - `L6650` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L6651` `size = 0` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `print_to_printer` — missed `1`
- Function/source range: `6661-6704`.
- Uncovered lines: `6696`.
- What to test:
  - Branch matrix for `if print_target[0] == "":`; `if platform.system() == "Windows":`; `if r.returncode != 0:`; `if print_target[0] == "cups":`; `if r.returncode == 0:`; `if print_target[0] == "win":`; `if print_target[0] == "raw":`.
  - Exception fallback for `except subprocess.TimeoutExpired:`; `except FileNotFoundError as e:`; `except ValueError as e:`; `except Exception as e:`.
  - Return value/shape for `return False, f"Print failed: {paths.redact_sensitive(err, 300)}"`; `return True, f"Sent to default printer: {p.name}"`; `return True, f"Sent to CUPS printer {print_target[1]}"`; `return False, f"CUPS error: {paths.redact_sensitive(err, 300)}"`; `return True, f"Sent to Windows printer {print_target[1]}"`.
  - Missed-line implementation checklist:
    - `L6696` `return False, f"Unsupported target: {paths.redact_sensitive(target, 120)}"` → Reach this return; assert exact value/fields + boundary.

### `get_front_desk_in_house` — missed `3`
- Function/source range: `6847-6868`.
- Uncovered lines: `6865-6867`.
- What to test:
  - Branch matrix for `for r in rows[: max(1, int(limit or 200))]:`.
  - Return value/shape for `return out`.
  - Missed-line implementation checklist:
    - `L6865` `row = _front_desk_row(r, day, "in_house")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L6866` `row["stayover"] = (row.get("check_out_date") or row.get("check_out")) != day` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L6867` `out.append(row)` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `get_front_desk_ops` — missed `1`
- Function/source range: `6890-6923`.
- Uncovered lines: `6903`.
- What to test:
  - Branch matrix for `for r in exceptions:`; `if rid in seen:`.
  - Exception fallback for `exceptions = [r for r in (arrivals + in_house + departures) if r.get("exceptions")]`.
  - Return value/shape for `return {`.
  - Missed-line implementation checklist:
    - `L6903` `continue` → Include item that triggers skip + valid item; assert only valid side effect.

### `get_rooms_available_between` — missed `2`
- Function/source range: `6926-6962`.
- Uncovered lines: `6949`, `6951`.
- What to test:
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return (`; `return (`.
  - Missed-line implementation checklist:
    - `L6949` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L6951` `return (` → Reach this return; assert exact value/fields + boundary.

### `report_daily_ops` — missed `6`
- Function/source range: `7252-7316`.
- Uncovered lines: `7266-7268`, `7271-7273`.
- What to test:
  - Branch matrix for `for r in arr:`; `for r in dep:`; `for r in inh:`; `for r in arr:`; `for r in dep:`; `for r in inh:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return "\n".join(lines)`; `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L7266` `room = f"  Room {r.get('room_number')}" if r.get("room_number") else ""` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7267` `ex = f"  [{' \| '.join(r.get('exceptions') or [])}]" if r.get("exceptions") else ""` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7268` `lines.append(f"  #{r.get('id')}  {r.get('guest_name', '')}{room}{ex}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7271` `room = f"  Room {r.get('room_number')}" if r.get("room_number") else ""` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7272` `ex = f"  [{' \| '.join(r.get('exceptions') or [])}]" if r.get("exceptions") else ""` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7273` `lines.append(` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `report_housekeeping_ops` — missed `20`
- Function/source range: `7319-7380`.
- Uncovered lines: `7329-7330`, `7335`, `7342-7343`, `7354-7360`, `7363-7364`, `7368-7369`, `7372`, `7375`, `7378-7379`.
- What to test:
  - Branch matrix for `for r in rows:`; `for r in trows:`; `for t in open_tasks:`; `if t["assignee"]:`; `if t["reservation_id"]:`; `for b in blocks[:30]:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return "\n".join(lines)`.
  - Missed-line implementation checklist:
    - `L7329` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7330` `lines.append("Rooms by status: unavailable")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7335` `lines.append(f"
  - {r['status']}: {r['n']}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7342` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7343` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7354` `extra = []` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7355` `if t["assignee"]:` → Test condition true + false; assert branch output/side effect.
    - `L7356` `extra.append(f"assignee={t['assignee']}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7357` `if t["reservation_id"]:` → Test condition true + false; assert branch output/side effect.
    - `L7358` `extra.append(f"res=#{t['reservation_id']}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7359` `suffix = ("  " + ", ".join(extra)) if extra else ""` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7360` `lines.append(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7363` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7364` `lines.append("\nTasks: unavailable")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7368` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7369` `rows = conn.execute(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7372` `blocks = [dict(r) for r in rows]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7375` `lines.append(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7378` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7379` `lines.append("\nRoom blocks: unavailable")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `report_reservation_groups` — missed `16`
- Function/source range: `7383-7412`.
- Uncovered lines: `7389-7392`, `7395-7399`, `7402-7404`, `7407-7408`, `7411-7412`.
- What to test:
  - Branch matrix for `if not groups:`; `for g in groups:`; `if contact:`; `for m in g.get("members") or []:`.
  - Return value/shape for `return "\n".join(lines)`; `return "\n".join(lines).rstrip()`.
  - Missed-line implementation checklist:
    - `L7389` `total_charges = sum(float((g.get("totals") or {}).get("total_charges") or 0) for g in groups)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7390` `total_paid = sum(float((g.get("totals") or {}).get("total_paid") or 0) for g in groups)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7391` `total_due = sum(float((g.get("totals") or {}).get("balance_due") or 0) for g in groups)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7392` `lines.append(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7395` `lines.append("")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7396` `for g in groups:` → Test empty + one + many iterations; assert skipped and processed items.
    - `L7397` `t = g.get("totals") or {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7398` `contact = " / ".join([x for x in [g.get("contact_name"), g.get("contact_phone"), g.get("contact_email")] if x])` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7399` `lines.append(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7402` `if contact:` → Test condition true + false; assert branch output/side effect.
    - `L7403` `lines.append(f"  Contact: {contact}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7404` `lines.append(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7407` `for m in g.get("members") or []:` → Test empty + one + many iterations; assert skipped and processed items.
    - `L7408` `lines.append(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7411` `lines.append("")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7412` `return "\n".join(lines).rstrip()` → Reach this return; assert exact value/fields + boundary.

### `report_cash_shifts_summary` — missed `4`
- Function/source range: `7480-7503`.
- Uncovered lines: `7489-7492`.
- What to test:
  - Branch matrix for `if not shifts:`; `for s in shifts:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return "\n".join(lines)`; `return "\n".join(lines).rstrip()`.
  - Missed-line implementation checklist:
    - `L7489` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7490` `rec = dict(s)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7491` `rec["linked_net"] = 0.0` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7492` `rec["reconciled_expected_cash"] = rec.get("expected_cash") or 0.0` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `report_night_audit_summary` — missed `6`
- Function/source range: `7506-7556`.
- Uncovered lines: `7520-7521`, `7524-7525`, `7536`, `7552`.
- What to test:
  - Branch matrix for `if not runs:`; `for r in runs:`; `if checks:`; `if hk:`; `if checks.get("open_cash_shift"):`; `if checks.get("active_room_blocks"):`; `if checks.get("housekeeping_tasks"):`; `if isinstance(exc_obj, list) and exc_obj:`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return "\n".join(lines)`; `return "\n".join(lines).rstrip()`.
  - Missed-line implementation checklist:
    - `L7520` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7521` `summ_obj = {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7524` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7525` `exc_obj = []` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7536` `lines.append(f"  Open cash shift: #{(checks.get('open_cash_shift') or {}).get('id')} (warning)")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7552` `lines.append(f" 
  - ... and {len(exc_obj) - 8} more")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `backup_now` — missed `2`
- Function/source range: `7590-7607`.
- Uncovered lines: `7604-7605`.
- What to test:
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return str(dst_path)`.
  - Missed-line implementation checklist:
    - `L7604` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7605` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `_integrity_check_inventory_batches` — missed `12`
- Function/source range: `7709-7773`.
- Uncovered lines: `7716-7718`, `7726-7727`, `7735`, `7743-7745`, `7771-7773`.
- What to test:
  - Branch matrix for `if rows:`; `if rows:`; `if rows:`; `if rows:`; `if rows:`; `for r in rows`; `if rows:`.
  - Exception fallback for `except Exception as e:`; `except Exception as e:`; `except Exception as e:`; `except Exception as e:`.
  - Missed-line implementation checklist:
    - `L7716` `_integrity_append_issue(issues, "orphan_batch_item", [(r[0], r[1], r[2]) for r in rows])` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7717` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7718` `warnings.append(f"batch item check: {e}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7726` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7727` `warnings.append(f"batch remaining check: {e}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7735` `_integrity_append_issue(issues, "orphan_pos_batch", [(r[0], r[1], r[2]) for r in rows])` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7743` `_integrity_append_issue(issues, "pos_batch_item_mismatch", [(r[0], r[1], r[2], r[3]) for r in rows])` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7744` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7745` `warnings.append(f"pos batch ref check: {e}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7771` `warnings.append({"type": "stock_without_batches", "detail": [(r[0], r[1], r[2]) for r in rows]})` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7772` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7773` `warnings.append(f"stock/batch drift check: {e}")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `verify_ledger_integrity` — missed `6`
- Function/source range: `7776-7853`.
- Uncovered lines: `7813-7814`, `7831`, `7838-7839`, `7842`.
- What to test:
  - Branch matrix for `for r in conn.execute(`; `if bal < -100000 or bal > 10000000:`; `if bad:`; `for r in conn.execute(`; `for sid in sample_ids:`; `if not chk.get("ok"):`; `if res_issues:`.
  - Exception fallback for `except Exception as e:`; `except Exception as e:`; `except Exception as e:`; `except Exception:`; `except Exception as e:`.
  - Return value/shape for `return {`.
  - Missed-line implementation checklist:
    - `L7813` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7814` `warnings.append(f"inventory stats: {e}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7831` `res_issues.append(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7838` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7839` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7842` `_integrity_append_issue(issues, "reservation_financial_invariant_sample", res_issues[:20])` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `verify_reservation_financials` — missed `25`
- Function/source range: `7856-7969`.
- Uncovered lines: `7882-7884`, `7894-7896`, `7906`, `7908-7909`, `7927-7929`, `7931-7933`, `7946-7949`, `7951-7953`, `7957-7959`.
- What to test:
  - Branch matrix for `if not res:`; `if abs(float(bd.get("balance_due") or 0) - float(bal or 0)) > 0.01:`; `if abs(comp_total - float(bd.get("total_charges") or 0)) > 0.01:`; `if abs(round(float(pay_sum), 2) - float(bd.get("total_paid") or 0)) > 0.01:`; `for r in rows:`; `if r["voided_at"]:`; `if not raw or raw in ("{}", "null", "None"):`; `if total - abs(float(r["amount"] or 0)) > 0.01:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception as e:`; `except Exception:`; `except Exception as e:`.
  - Return value/shape for `return {`; `return {`; `return {"ok": False, "reservation_id": rid, "issues": [f"check_error:{e}"], "warnings": warnings, "details": {}}`.
  - Missed-line implementation checklist:
    - `L7882` `issues.append("balance_due_mismatch")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7883` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7884` `warnings.append("balance_due_compare_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7894` `issues.append("component_total_mismatch")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7895` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7896` `warnings.append("component_total_compare_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7906` `issues.append("payments_total_mismatch")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7908` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7909` `warnings.append(f"payments_check:{e}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7927` `bad_alloc.append(r["id"])` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7928` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7929` `bad_alloc.append(r["id"])` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7931` `issues.append({"type": "allocation_invalid_or_exceeds_amount", "payment_ids": bad_alloc[:20]})` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7932` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7933` `warnings.append(f"allocation_check:{e}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7946` `pkg_active = (not r["pkg_voided_at"]) and str(r["pkg_status"] or "").lower() != "voided"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7947` `svc_voided = bool(r["voided_at"]) or str(r["status"] or "").lower() == "voided"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7948` `if pkg_active and svc_voided:` → Test condition true + false; assert branch output/side effect.
    - `L7949` `bad_links.append(r["id"])` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7951` `issues.append({"type": "package_linked_service_void_mismatch", "service_ids": bad_links[:20]})` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7952` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7953` `warnings.append(f"package_link_check:{e}")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7957` `warnings.append("non_active_reservation_nonzero_balance")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L7958` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L7959` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `export_analytics_preset` — missed `2`
- Function/source range: `8209-8280`.
- Uncovered lines: `8277-8278`.
- What to test:
  - Branch matrix for `if not spec:`; `for name in spec.get("datasets", []):`; `if isinstance(data, str):`; `if "json" in formats:`; `if "txt" in formats:`; `if "csv" in formats:`; `for name, data in datasets.items():`; `if isinstance(data, list) and data and isinstance(data[0], dict):`.
  - Exception fallback for `except ValueError:`; `except Exception:`.
  - Return value/shape for `return {"metadata": metadata, "outputs": outputs, "datasets": list(datasets.keys())}`.
  - Missed-line implementation checklist:
    - `L8277` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8278` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `apply_demo_data_preset` — missed `34`
- Function/source range: `8345-8563`.
- Uncovered lines: `8370-8371`, `8441`, `8443-8452`, `8470-8471`, `8479-8480`, `8497-8501`, `8509-8510`, `8513-8514`, `8518-8521`, `8553-8554`, `8559-8560`.
- What to test:
  - Branch matrix for `if name not in DEMO_DATA_PRESETS:`; `if str(confirm_text).strip().upper() != "APPLY DEMO DATA":`; `if has_operational_data() and not allow_existing:`; `if not rooms:`; `for i in range(n_res):`; `for r2 in rooms:`; `if not placed:`; `if inv and pos_per > 0:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return row[k]`; `return d`; `return {"preset": name, "label": preset.get("label", name), "created": created}`.
  - Missed-line implementation checklist:
    - `L8370` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8371` `activities = []` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L8441` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8443` `placed = False` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L8444` `for r2 in rooms:` → Test empty + one + many iterations; assert skipped and processed items.
    - `L8445` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L8446` `rid = create_reservation(guest, source, _get(r2, "id"), plan, rate, ci, co, 0.0)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L8447` `placed = True` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L8448` `break` → Create termination + extra input; assert extra not processed.
    - `L8449` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8450` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L8451` `if not placed:` → Test condition true + false; assert branch output/side effect.
    - `L8452` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L8470` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8471` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8479` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8480` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8497` `amt = round(max(20.0, total_est * 0.25), 2)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L8498` `record_payment(rid, amt, "Bank Transfer", "Demo advance deposit")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L8499` `created["payments"] += 1` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L8500` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8501` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8509` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8510` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8513` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8514` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8518` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8519` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8520` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8521` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8553` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8554` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8559` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8560` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `_get` — missed `2`
- Function/source range: `8373-8377`.
- Uncovered lines: `8376-8377`.
- What to test:
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return row[k]`; `return d`.
  - Missed-line implementation checklist:
    - `L8376` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8377` `return d` → Reach this return; assert exact value/fields + boundary.

### `_collect_seed_config_data` — missed `2`
- Function/source range: `8592-8659`.
- Uncovered lines: `8647-8648`.
- What to test:
  - Branch matrix for `for r in conn.execute(`; `for r in conn.execute(`; `for m in conn.execute(`; `for r in conn.execute(`; `for r in conn.execute(`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return {`.
  - Missed-line implementation checklist:
    - `L8647` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8648` `activities = []` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `export_seed_config` — missed `3`
- Function/source range: `8662-8678`.
- Uncovered lines: `8669`, `8675-8676`.
- What to test:
  - Branch matrix for `if EXPORT_DIR.resolve() not in path.parents:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return str(path)`.
  - Missed-line implementation checklist:
    - `L8669` `raise ValueError("Refusing to write seed config outside export directory.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L8675` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8676` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `export_inventory_seed_csv` — missed `1`
- Function/source range: `8681-8747`.
- Uncovered lines: `8739`.
- What to test:
  - Branch matrix for `if template:`; `for r in conn.execute(`; `if EXPORT_DIR.resolve() not in path.parents:`; `for row in rows:`.
  - Return value/shape for `return str(path)`.
  - Missed-line implementation checklist:
    - `L8739` `raise ValueError("Refusing to write inventory CSV outside export directory.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `_parse_inventory_seed_csv` — missed `4`
- Function/source range: `8750-8835`.
- Uncovered lines: `8782`, `8786`, `8792`, `8834`.
- What to test:
  - Branch matrix for `if not p.exists():`; `if not reader.fieldnames:`; `for idx, raw in enumerate(reader, start=2):`; `if raw is None:`; `for k, v in raw.items():`; `if k is None:`; `if not any(str(v or "").strip() for v in row.values()):`; `if not name:`.
  - Return value/shape for `return default`; `return float(s)`; `return default`; `return int(float(s))`; `return norm_inv`.
  - Missed-line implementation checklist:
    - `L8782` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L8786` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L8792` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L8834` `raise ValueError("Inventory CSV has no valid item rows.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `import_seed_config` — missed `38`
- Function/source range: `8838-9163`.
- Uncovered lines: `8856`, `8862`, `8872-8874`, `8876-8878`, `8880-8881`, `8885-8886`, `8888`, `8903`, `8910`, `8912`, `8928`, `8930`, `8939`, `8942`, `8947-8948`, `8974`, `8976`, `8985`, `8987`, `8993`, `9018`, `9020`, `9044-9045`, `9111-9112`, `9128`, `9135-9136`, `9151-9152`.
- What to test:
  - Branch matrix for `if str(confirm_text).strip().upper() != "APPLY SEED CONFIG":`; `if has_operational_data():`; `if not p.exists():`; `if suffix == ".csv":`; `if (`; `if csv_inventory_mode:`; `if not isinstance(data, dict):`; `if (`.
  - Exception fallback for `except Exception:`; `except Exception as e:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return {"ok": True, "summary": summary}`.
  - Missed-line implementation checklist:
    - `L8856` `raise ValueError(f"File not found: {filepath}")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L8862` `csv_inventory_mode = True` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L8872` `csv_inventory_mode = True` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L8873` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8874` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8876` `inv_rows = _parse_inventory_seed_csv(p)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L8877` `data = _collect_seed_config_data()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L8878` `data["inventory"] = inv_rows` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L8880` `data["meals"] = []` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L8881` `data["activities"] = data.get("activities") or []` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L8885` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8886` `raise ValueError(f"Invalid JSON: {e}")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L8888` `raise ValueError("Seed config must be a JSON object.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L8903` `raise ValueError("rooms/rate_plans/inventory/expense_categories/meals/activities must be lists.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L8910` `raise ValueError("Each room requires room_number.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L8912` `raise ValueError(f"Duplicate room_number: {rn}")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L8928` `raise ValueError("Each rate plan requires name.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L8930` `raise ValueError(f"Duplicate rate plan: {name}")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L8939` `raise ValueError("Each inventory item requires item_name.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L8942` `raise ValueError(f"Duplicate inventory item_name: {name}")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L8947` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L8948` `sld = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L8974` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L8976` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L8985` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L8987` `raise ValueError(f"Duplicate meal name: {name}")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L8993` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L9018` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L9020` `raise ValueError(f"Duplicate activity name: {name}")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L9044` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9045` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9111` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9112` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9128` `raise ValueError(` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L9135` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9136` `raise` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L9151` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9152` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `add_room` — missed `7`
- Function/source range: `9171-9222`.
- Uncovered lines: `9187-9188`, `9192-9193`, `9195`, `9204-9205`.
- What to test:
  - Branch matrix for `if not rn:`; `if not rt:`; `if price < 0:`; `if check_limit is not None:`; `if not _ent.get("allowed"):`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return rid`.
  - Missed-line implementation checklist:
    - `L9187` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9188` `check_limit = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L9192` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9193` `_ent = {"allowed": True}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L9195` `raise ValueError(` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L9204` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9205` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `delete_room` — missed `2`
- Function/source range: `9225-9239`.
- Uncovered lines: `9236-9237`.
- What to test:
  - Branch matrix for `if not row:`; `if ref:`.
  - Exception fallback for `except sqlite3.IntegrityError:`.
  - Return value/shape for `return True`.
  - Missed-line implementation checklist:
    - `L9236` `except sqlite3.IntegrityError:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9237` `raise ValueError("Cannot delete room: it is referenced by other records.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `get_open_cash_shift` — missed `2`
- Function/source range: `9280-9285`.
- Uncovered lines: `9284-9285`.
- What to test:
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return dict(row) if row else None`; `return None`.
  - Missed-line implementation checklist:
    - `L9284` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9285` `return None` → Reach this return; assert exact value/fields + boundary.

### `close_cash_shift` — missed `3`
- Function/source range: `9364-9399`.
- Uncovered lines: `9368`, `9381-9382`.
- What to test:
  - Branch matrix for `if not shift:`; `if shift["status"] != "open":`; `if counted_cash not in (None, ""):`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return sid`; `return sid`.
  - Missed-line implementation checklist:
    - `L9368` `raise ValueError("Cash shift not found.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L9381` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9382` `expected = round(float(shift["expected_cash"] or 0), 2)` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `get_cash_shift_reconciliation` — missed `7`
- Function/source range: `9402-9442`.
- Uncovered lines: `9415-9416`, `9434-9438`.
- What to test:
  - Branch matrix for `if not shift:`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return d`.
  - Missed-line implementation checklist:
    - `L9415` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9416` `d["movements_total"] = 0.0` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L9434` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9435` `d["linked_payments"] = []` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L9436` `d["linked_cash_in"] = 0.0` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L9437` `d["linked_cash_out"] = 0.0` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L9438` `d["linked_net"] = 0.0` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `list_night_audit_runs` — missed `2`
- Function/source range: `9445-9454`.
- Uncovered lines: `9453-9454`.
- What to test:
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return [dict(r) for r in rows]`; `return []`.
  - Missed-line implementation checklist:
    - `L9453` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9454` `return []` → Reach this return; assert exact value/fields + boundary.

### `run_night_audit` — missed `11`
- Function/source range: `9457-9610`.
- Uncovered lines: `9476-9477`, `9514-9515`, `9563-9564`, `9569-9570`, `9579`, `9586-9587`.
- What to test:
  - Branch matrix for `if not business_date:`; `for e in ops.get("exceptions") or []:`; `if open_shift:`; `if dirty_maint:`; `if open_tasks:`; `if blocks:`; `for r in ops.get("in_house") or []:`; `if float(r.get("balance_due") or 0) > 0.005:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `exceptions = []`; `exceptions.append({"type": "front_desk", **(e if isinstance(e, dict) else {"detail": str(e)})})`; `except Exception:`.
  - Return value/shape for `return rid`.
  - Missed-line implementation checklist:
    - `L9476` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9477` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9514` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9515` `checks["housekeeping_status"] = {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L9563` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9564` `checks["unpaid_in_house_count"] = 0` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L9569` `if (r.get("status") == "Checked Out") and float(r.get("balance_due") or 0) > 0.005:` → Test condition true + false; assert branch output/side effect.
    - `L9570` `co_unpaid.append(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L9579` `exceptions.append(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L9586` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9587` `checks["checked_out_unpaid_today_count"] = 0` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `list_roles` — missed `2`
- Function/source range: `9618-9635`.
- Uncovered lines: `9634-9635`.
- What to test:
  - Branch matrix for `for r in rows:`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return out`; `return []`.
  - Missed-line implementation checklist:
    - `L9634` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9635` `return []` → Reach this return; assert exact value/fields + boundary.

### `list_users` — missed `2`
- Function/source range: `9638-9646`.
- Uncovered lines: `9645-9646`.
- What to test:
  - Branch matrix for `if active_only:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return [dict(r) for r in db.connect().execute(q).fetchall()]`; `return []`.
  - Missed-line implementation checklist:
    - `L9645` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9646` `return []` → Reach this return; assert exact value/fields + boundary.

### `create_user` — missed `8`
- Function/source range: `9649-9698`.
- Uncovered lines: `9656-9657`, `9661-9662`, `9664`, `9676-9677`, `9696`.
- What to test:
  - Branch matrix for `if not username:`; `if check_limit is not None:`; `if not _ent.get("allowed"):`; `if "UNIQUE" in str(e).upper():`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`; `except Exception as e:`.
  - Return value/shape for `return uid`.
  - Missed-line implementation checklist:
    - `L9656` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9657` `check_limit = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L9661` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9662` `_ent = {"allowed": True}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L9664` `raise ValueError(` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L9676` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9677` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9696` `raise` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `verify_user_password` — missed `2`
- Function/source range: `9734-9757`.
- Uncovered lines: `9755-9756`.
- What to test:
  - Branch matrix for `if not row or not password:`; `if not salt or not stored:`; `if secrets.compare_digest(actual, stored):`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return None`; `return None`; `return {`; `return None`; `return None`.
  - Missed-line implementation checklist:
    - `L9755` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9756` `return None` → Reach this return; assert exact value/fields + boundary.

### `list_reservation_groups` — missed `6`
- Function/source range: `9765-9816`.
- Uncovered lines: `9810-9813`, `9815-9816`.
- What to test:
  - Branch matrix for `if status:`; `for g in groups:`; `for x in rows:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return groups`; `return []`.
  - Missed-line implementation checklist:
    - `L9810` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9811` `g["members"] = []` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L9812` `g["member_count"] = 0` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L9813` `g["totals"] = {"total_charges": 0.0, "total_paid": 0.0, "balance_due": 0.0}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L9815` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9816` `return []` → Reach this return; assert exact value/fields + boundary.

### `add_reservation_to_group` — missed `3`
- Function/source range: `9841-9860`.
- Uncovered lines: `9846`, `9848`, `9858`.
- What to test:
  - Branch matrix for `if not conn.execute("SELECT 1 FROM reservation_groups WHERE id=?", (gid,)).fetchone():`; `if not conn.execute("SELECT 1 FROM reservations WHERE id=?", (rid,)).fetchone():`; `if "UNIQUE" in str(e).upper():`.
  - Exception fallback for `except Exception as e:`.
  - Return value/shape for `return gid`.
  - Missed-line implementation checklist:
    - `L9846` `raise ValueError("Reservation group not found.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L9848` `raise ValueError("Reservation not found.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L9858` `raise` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `get_reservation_group` — missed `2`
- Function/source range: `9873-9883`.
- Uncovered lines: `9882-9883`.
- What to test:
  - Branch matrix for `for g in groups:`; `if int(g.get("id") or 0) == gid:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return g`; `return dict(row) if row else None`; `return None`.
  - Missed-line implementation checklist:
    - `L9882` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L9883` `return None` → Reach this return; assert exact value/fields + boundary.

### `report_reservation_group_folio` — missed `3`
- Function/source range: `9933-9986`.
- Uncovered lines: `9966`, `9978`, `9985`.
- What to test:
  - Branch matrix for `if not g:`; `if contact:`; `if g.get("notes"):`; `for m in g.get("members") or []:`; `if dep or ref:`; `if applied:`; `if not (g.get("members") or []):`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return "\n".join(lines).rstrip()`.
  - Missed-line implementation checklist:
    - `L9966` `pay_bits += f" (deposits {dep:.2f}, refunds {ref:.2f})"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L9978` `lines.append(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L9985` `lines.append("(No members)")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `get_reservation_group_membership` — missed `2`
- Function/source range: `9989-10004`.
- Uncovered lines: `10003-10004`.
- What to test:
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return dict(row) if row else None`; `return None`.
  - Missed-line implementation checklist:
    - `L10003` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L10004` `return None` → Reach this return; assert exact value/fields + boundary.

### `list_packages` — missed `9`
- Function/source range: `10012-10050`.
- Uncovered lines: `10037-10038`, `10041-10042`, `10045-10047`, `10049-10050`.
- What to test:
  - Branch matrix for `if active_only:`; `for pkg in pkgs:`; `for i in pkg["items"]:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return pkgs`; `return []`.
  - Missed-line implementation checklist:
    - `L10037` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L10038` `price = 0.0` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L10041` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L10042` `qty = 1.0` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L10045` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L10046` `pkg["items"] = []` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L10047` `pkg["estimated_total"] = 0.0` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L10049` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L10050` `return []` → Reach this return; assert exact value/fields + boundary.

### `get_package` — missed `2`
- Function/source range: `10053-10072`.
- Uncovered lines: `10071-10072`.
- What to test:
  - Branch matrix for `if not row:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return None`; `return pkg`; `return None`.
  - Missed-line implementation checklist:
    - `L10071` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L10072` `return None` → Reach this return; assert exact value/fields + boundary.

### `create_package` — missed `1`
- Function/source range: `10075-10091`.
- Uncovered lines: `10089`.
- What to test:
  - Branch matrix for `if not name:`; `if "UNIQUE" in str(e).upper():`.
  - Exception fallback for `except Exception as e:`.
  - Return value/shape for `return pid`.
  - Missed-line implementation checklist:
    - `L10089` `raise` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `update_package` — missed `1`
- Function/source range: `10094-10118`.
- Uncovered lines: `10116`.
- What to test:
  - Branch matrix for `if not row:`; `if not vals["name"]:`; `if "UNIQUE" in str(e).upper():`.
  - Exception fallback for `except Exception as e:`.
  - Return value/shape for `return pid`.
  - Missed-line implementation checklist:
    - `L10116` `raise` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `apply_package_to_reservation` — missed `10`
- Function/source range: `10172-10294`.
- Uncovered lines: `10179`, `10182`, `10187`, `10196`, `10199-10200`, `10202`, `10208`, `10211`, `10217`.
- What to test:
  - Branch matrix for `if not res:`; `if res["status"] in ("Cancelled", "No-Show", "Deleted", "Checked Out"):`; `if not pkg:`; `if not pkg.get("active"):`; `if not items:`; `for it in items:`; `if it.get("service_id"):`; `if not desc:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return rpid`.
  - Missed-line implementation checklist:
    - `L10179` `raise ValueError(f"Cannot apply packages to a '{res['status']}' reservation.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L10182` `raise ValueError("Package not found.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L10187` `raise ValueError("Package has no items to apply.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L10196` `raise ValueError("Package item description is required.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L10199` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L10200` `qty = 1.0` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L10202` `raise ValueError("Package item quantity must be greater than 0.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L10208` `price = float(it.get("service_unit_price") or 0)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L10211` `raise ValueError("Package item unit price cannot be negative.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L10217` `taxable = bool(it.get("service_taxable", 1))` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `list_reservation_packages` — missed `6`
- Function/source range: `10297-10330`.
- Uncovered lines: `10318-10319`, `10325-10326`, `10329-10330`.
- What to test:
  - Branch matrix for `for r in rows:`; `for k in ("snapshot_json",):`; `if isinstance(d.get(k), str):`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return out`; `return []`.
  - Missed-line implementation checklist:
    - `L10318` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L10319` `d["lines"] = []` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L10325` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L10326` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L10329` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L10330` `return []` → Reach this return; assert exact value/fields + boundary.

### `create_approval_request` — missed `2`
- Function/source range: `10379-10426`.
- Uncovered lines: `10398-10399`.
- What to test:
  - Branch matrix for `if not action_type:`; `if requested_by_user_id is None:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return aid`.
  - Missed-line implementation checklist:
    - `L10398` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L10399` `payload_json = "{}"` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `mark_approval_executed` — missed `2`
- Function/source range: `10498-10515`.
- Uncovered lines: `10502-10503`.
- What to test:
  - Branch matrix for `if not row:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return aid`.
  - Missed-line implementation checklist:
    - `L10502` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L10503` `result_json = "{}"` → Exercise real call path; assert output + side effects + boundary; no test padding.
## `src/app_core/services/billing_docs.py`

- Covered `165/167`; missed **2**; `98.80%`.

### `_write_confined_invoice_file` — missed `2`
- Function/source range: `28-75`.
- Uncovered lines: `73-74`.
- What to test:
  - Branch matrix for `if (`; `if dir_fd is not None:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return out_path`.
  - Missed-line implementation checklist:
    - `L73` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L74` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
## `src/app_core/storage.py`

- Covered `244/261`; missed **17**; `93.49%`.

### `_resolve` — missed `1`
- Function/source range: `87-94`.
- Uncovered lines: `93`.
- What to test:
  - Branch matrix for `if target != base and base not in target.parents:`.
  - Return value/shape for `return target`.
  - Missed-line implementation checklist:
    - `L93` `raise ValueError(f"Storage key escapes base dir: {key!r}")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `list` — missed `2`
- Function/source range: `129-145`.
- Uncovered lines: `143-144`.
- What to test:
  - Branch matrix for `if not root.exists():`; `if root.is_file():`; `for p in sorted(root.rglob("*")):`; `if p.is_file():`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return []`; `return [rel]`; `return out`.
  - Missed-line implementation checklist:
    - `L143` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L144` `continue` → Include item that triggers skip + valid item; assert only valid side effect.

### `_s3` — missed `2`
- Function/source range: `199-216`.
- Uncovered lines: `209`, `216`.
- What to test:
  - Branch matrix for `if self._client is not None:`.
  - Exception fallback for `except Exception as e:`.
  - Return value/shape for `return self._client`; `return self._client`.
  - Missed-line implementation checklist:
    - `L209` `self._client = boto3.client(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L216` `return self._client` → Reach this return; assert exact value/fields + boundary.

### `get_bytes` — missed `2`
- Function/source range: `229-244`.
- Uncovered lines: `238-239`.
- What to test:
  - Branch matrix for `if code in ("NoSuchKey", "404", "NotFound") or "NoSuchKey" in str(e):`.
  - Exception fallback for `except Exception as e:`; `except Exception:`.
  - Return value/shape for `return body.read() if body is not None else b""`.
  - Missed-line implementation checklist:
    - `L238` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L239` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `exists` — missed `2`
- Function/source range: `246-259`.
- Uncovered lines: `255-256`.
- What to test:
  - Branch matrix for `if code in ("404", "NoSuchKey", "NotFound") or "Not Found" in str(e):`.
  - Exception fallback for `except Exception as e:`; `except Exception:`.
  - Return value/shape for `return True`; `return False`; `return False`.
  - Missed-line implementation checklist:
    - `L255` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L256` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `storage_key_for_local_path` — missed `3`
- Function/source range: `339-365`.
- Uncovered lines: `350`, `357-358`.
- What to test:
  - Branch matrix for `if not rel:`; `if use_prefix is None:`; `if use_prefix:`; `if tid and not rel.startswith(f"tenants/{tid}/"):`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return None`; `return _normalize_key(f"tenants/{tid}/{rel}")`; `return rel`; `return None`.
  - Missed-line implementation checklist:
    - `L350` `return None` → Reach this return; assert exact value/fields + boundary.
    - `L357` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L358` `use_prefix = False` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `storage_key_for_artifact` — missed `5`
- Function/source range: `368-386`.
- Uncovered lines: `377-378`, `380-382`.
- What to test:
  - Branch matrix for `if use_prefix is None:`; `if use_prefix:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return _normalize_key(f"tenants/{tid}/{base}")`; `return base`.
  - Missed-line implementation checklist:
    - `L377` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L378` `from . import mode as _mode` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L380` `use_prefix = _mode.get_mode() in ("demo", "cloud")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L381` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L382` `use_prefix = False` → Exercise real call path; assert output + side effects + boundary; no test padding.
## `src/app_core/support.py`

- Covered `313/319`; missed **6**; `98.12%`.

### `sanitize_for_report` — missed `1`
- Function/source range: `62-101`.
- Uncovered lines: `71`.
- What to test:
  - Branch matrix for `if _is_sensitive_key(key_hint):`; `if obj is None:`; `if isinstance(obj, bool):`; `if key_hint.lower().endswith(("_set", "_enabled", "_configured")):`; `if obj is None or isinstance(obj, (bool, int, float)):`; `if isinstance(obj, str):`; `if isinstance(obj, Path):`; `if isinstance(obj, dict):`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return None`; `return obj`; `return bool(obj)`; `return "<redacted>"`; `return obj`.
  - Missed-line implementation checklist:
    - `L71` `return bool(obj)` → Reach this return; assert exact value/fields + boundary.

### `_safe_readiness_summary` — missed `2`
- Function/source range: `104-141`.
- Uncovered lines: `139-140`.
- What to test:
  - Branch matrix for `if not isinstance(info, dict):`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return {}`; `return {`; `return out`.
  - Missed-line implementation checklist:
    - `L139` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L140` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `record_support_report` — missed `2`
- Function/source range: `401-416`.
- Uncovered lines: `414-415`.
- What to test:
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return path`.
  - Missed-line implementation checklist:
    - `L414` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L415` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `<module>` — missed `1`
- Function/source range: `0-0`.
- Uncovered lines: `536`.
- What to test:
  - Missed-line implementation checklist:
    - `L536` `raise SystemExit(_cli_main())` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
## `ui/web/deps.py`

- Covered `411/449`; missed **38**; `91.54%`.

### `<module>` — missed `4`
- Function/source range: `0-0`.
- Uncovered lines: `22-23`, `26-27`.
- What to test:
  - Missed-line implementation checklist:
    - `L22` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L23` `_app_mode = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L26` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L27` `_cloudflare = None` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `rate_limit_config` — missed `5`
- Function/source range: `83-107`.
- Uncovered lines: `89-90`, `95`, `101`, `106`.
- What to test:
  - Branch matrix for `if s == "recovery":`; `if demo_mode:`; `if s == "sensitive":`; `if demo_mode:`; `if demo_mode:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return (lim, win)`; `return (lim, win)`; `return (lim, win)`.
  - Missed-line implementation checklist:
    - `L89` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L90` `demo_mode = False` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L95` `lim = min(lim, 3)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L101` `lim = min(lim, 10)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L106` `lim = min(lim, 5)` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_session_timeout_minutes` — missed `2`
- Function/source range: `404-416`.
- Uncovered lines: `414-415`.
- What to test:
  - Branch matrix for `if _app_mode and _app_mode.is_demo():`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return timeout`.
  - Missed-line implementation checklist:
    - `L414` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L415` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `_client_ip` — missed `3`
- Function/source range: `451-463`.
- Uncovered lines: `461-463`.
- What to test:
  - Branch matrix for `if request.client and request.client.host:`; `if _cloudflare is not None:`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return str(_cloudflare.resolve_client_ip(peer, request.headers))`; `return peer`.
  - Missed-line implementation checklist:
    - `L461` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L462` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L463` `return peer` → Reach this return; assert exact value/fields + boundary.

### `turnstile_enabled` — missed `2`
- Function/source range: `524-528`.
- Uncovered lines: `527-528`.
- What to test:
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return bool(_cloudflare and _cloudflare.turnstile_enabled())`; `return False`.
  - Missed-line implementation checklist:
    - `L527` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L528` `return False` → Reach this return; assert exact value/fields + boundary.

### `turnstile_site_key` — missed `4`
- Function/source range: `531-535`.
- Uncovered lines: `532-535`.
- What to test:
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return str(_cloudflare.turnstile_site_key()) if _cloudflare else ""`; `return ""`.
  - Missed-line implementation checklist:
    - `L532` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L533` `return str(_cloudflare.turnstile_site_key()) if _cloudflare else ""` → Reach this return; assert exact value/fields + boundary.
    - `L534` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L535` `return ""` → Reach this return; assert exact value/fields + boundary.

### `enforce_turnstile` — missed `14`
- Function/source range: `538-563`.
- Uncovered lines: `545-557`, `563`.
- What to test:
  - Branch matrix for `if not _cloudflare or not turnstile_enabled():`; `if form is not None:`; `if not token:`; `if ok:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return`; `return`.
  - Missed-line implementation checklist:
    - `L545` `token = ""` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L546` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L547` `if form is not None:` → Test condition true + false; assert branch output/side effect.
    - `L548` `raw_token = form.get("cf-turnstile-response", "")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L549` `token = raw_token if isinstance(raw_token, str) else ""` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L550` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L551` `token = ""` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L552` `if not token:` → Test condition true + false; assert branch output/side effect.
    - `L553` `token = str(request.headers.get("CF-Turnstile-Response", "") or "").strip()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L554` `ok, reason, _raw = _cloudflare.verify_turnstile_token(token, remote_ip=_client_ip(request))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L555` `if ok:` → Test condition true + false; assert branch output/side effect.
    - `L556` `return` → Reach this return; assert exact value/fields + boundary.
    - `L557` `logger.warning(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L563` `raise HTTPException(status_code=400, detail="Bot verification failed. Please try again.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `safe_download_path` — missed `3`
- Function/source range: `650-679`.
- Uncovered lines: `659`, `667-668`.
- What to test:
  - Branch matrix for `if not raw_name or raw_name in {".", ".."} or "/" in raw_name or "\\" in raw_name or "\x00" in raw_name:`; `if safe_name != raw_name or not _re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,200}", safe_name):`; `if kind not in ("export", "invoice"):`; `if selected is None:`; `if os.path.commonpath([str(base_r), str(candidate)]) != str(base_r):`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return candidate`.
  - Missed-line implementation checklist:
    - `L659` `raise HTTPException(status_code=400, detail="Invalid file")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L667` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L668` `raise HTTPException(status_code=404, detail="File not found")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `redirect` — missed `1`
- Function/source range: `682-714`.
- Uncovered lines: `701`.
- What to test:
  - Branch matrix for `if (`; `if not path.startswith("/"):`; `if ".." not in segments and all(ch >= " " and ch != "\x7f" for ch in ref):`; `if parts.query:`; `if parts.fragment:`; `if _re.fullmatch(r"/[A-Za-z0-9._~\-/%?=&#,+@:;!]*", candidate):`.
  - Return value/shape for `return RedirectResponse(`.
  - Missed-line implementation checklist:
    - `L701` `path = "/" + path` → Exercise real call path; assert output + side effects + boundary; no test padding.
## `ui/web/rendering.py`

- Covered `76/84`; missed **8**; `90.48%`.

### `<module>` — missed `2`
- Function/source range: `0-0`.
- Uncovered lines: `14-15`.
- What to test:
  - Missed-line implementation checklist:
    - `L14` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L15` `_cloudflare = None` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `render` — missed `6`
- Function/source range: `53-126`.
- Uncovered lines: `87-89`, `93-95`.
- What to test:
  - Branch matrix for `if ctx:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return response`.
  - Missed-line implementation checklist:
    - `L87` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L88` `spms_mode = "local"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L89` `demo_mode = False` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L93` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L94` `turnstile_enabled = False` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L95` `turnstile_site_key = ""` → Exercise real call path; assert output + side effects + boundary; no test padding.
## `ui/web/routes/assistant.py`

- Covered `869/1125`; missed **256**; `77.24%`.

### `_call_execute_pending_action` — missed `1`
- Function/source range: `47-81`.
- Uncovered lines: `79`.
- What to test:
  - Branch matrix for `if accepts_keyword(execute_fn, "request"):`; `if accepts_keyword(execute_fn, "password"):`; `if accepts_keyword(execute_fn, "proof"):`; `if accepts_keyword(execute_fn, "ui_context"):`; `if accepts_keyword(execute_fn, "persist"):`; `if accepts_keyword(execute_fn, "source"):`; `if (`.
  - Return value/shape for `return execute_fn(pending, **kwargs)`.
  - Missed-line implementation checklist:
    - `L79` `kwargs["form_proofs"] = {"confirmed": True, "password": proof, "proof": proof}` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_json_safe_value` — missed `2`
- Function/source range: `84-116`.
- Uncovered lines: `114-115`.
- What to test:
  - Branch matrix for `if _depth > 8:`; `if value is None or isinstance(value, (bool, int, float, str)):`; `if isinstance(value, BaseException):`; `if isinstance(value, dict):`; `for k, v in value.items():`; `if key in {"__traceback__", "tb", "traceback", "exception", "exc_info"}:`; `if isinstance(value, (list, tuple, set)):`; `if value.__class__.__module__ in ("traceback", "types") and value.__class__.__name__ in (`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return str(value)`; `return value`; `return "internal_error"`; `return out`; `return [_json_safe_value(v, _depth + 1) for v in list(value)[:200]]`.
  - Missed-line implementation checklist:
    - `L114` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L115` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `_normalize_pending_action` — missed `3`
- Function/source range: `170-215`.
- Uncovered lines: `184-186`.
- What to test:
  - Branch matrix for `if not isinstance(proposed, dict):`; `if str(action.get("status") or "").lower() == "denied" or str(pol.get("effect") or "").lower() == "deny":`; `if not action.get("id") or not action.get("type"):`; `if action.get("action_type") and action.get("prechecks"):`; `if exp <= 0:`; `if pol2.get("effect") == "deny":`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return None`; `return None`; `return None`; `return action`.
  - Missed-line implementation checklist:
    - `L184` `action = dict(action)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L185` `action.setdefault("type", action.get("action_type"))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L186` `action.setdefault("id", action.get("action_id") or "")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `set_pending_action` — missed `8`
- Function/source range: `218-265`.
- Uncovered lines: `251-252`, `257-261`, `264`.
- What to test:
  - Branch matrix for `if action:`; `if aid:`; `if aid:`; `if not action.get("expires_at_ts") and action.get("expires_at"):`; `if not action.get("expires_at_ts") and action.get("expires_at"):`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return action`.
  - Missed-line implementation checklist:
    - `L251` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L252` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L257` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L258` `dt = datetime.fromisoformat(str(action.get("expires_at")).replace("Z", "+00:00"))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L259` `action["expires_at_ts"] = int(dt.timestamp())` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L260` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L261` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L264` `sess.pop(PENDING_ACTION_SESSION_KEY, None)` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `get_pending_action` — missed `7`
- Function/source range: `268-310`.
- Uncovered lines: `286-290`, `304-305`.
- What to test:
  - Branch matrix for `if not isinstance(action, dict):`; `if aid:`; `if isinstance(durable, dict):`; `if str(durable.get("status") or "").lower() in {"executed", "cancelled", "expired"}:`; `if clear_if_expired:`; `if not exp:`; `if exp_iso:`; `if exp and _now_ts() > exp:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return None`; `return None`; `return None`; `return action`.
  - Missed-line implementation checklist:
    - `L286` `if clear_if_expired:` → Test condition true + false; assert branch output/side effect.
    - `L287` `sess.pop(PENDING_ACTION_SESSION_KEY, None)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L288` `return None` → Reach this return; assert exact value/fields + boundary.
    - `L289` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L290` `logger.debug("Failed to refresh pending action from durable store", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L304` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L305` `exp = 0` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `set_pending_write_draft` — missed `4`
- Function/source range: `323-328`.
- Uncovered lines: `324-326`, `328`.
- What to test:
  - Branch matrix for `if isinstance(draft, dict) and draft.get("action_type"):`.
  - Missed-line implementation checklist:
    - `L324` `sess = deps.get_session(request)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L325` `if isinstance(draft, dict) and draft.get("action_type"):` → Test condition true + false; assert branch output/side effect.
    - `L326` `sess[PENDING_WRITE_DRAFT_SESSION_KEY] = draft` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L328` `sess.pop(PENDING_WRITE_DRAFT_SESSION_KEY, None)` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_messages_ctx` — missed `5`
- Function/source range: `353-366`.
- Uncovered lines: `354-356`, `365-366`.
- What to test:
  - Return value/shape for `return ctx`.
  - Missed-line implementation checklist:
    - `L354` `hist = _history(request)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L355` `shown = hist[-20:]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L356` `ctx = {` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L365` `ctx.update(extra)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L366` `return ctx` → Reach this return; assert exact value/fields + boundary.

### `assistant_page` — missed `2`
- Function/source range: `378-399`.
- Uncovered lines: `385-386`.
- What to test:
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return render(request, "assistant/index.html", ctx)`.
  - Missed-line implementation checklist:
    - `L385` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L386` `playbooks_ctx = []` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `assistant_state` — missed `2`
- Function/source range: `403-458`.
- Uncovered lines: `425`, `428`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`; `for i, m in enumerate(window):`; `if not isinstance(m, dict):`; `if role not in ("user", "assistant"):`; `if m.get("proposed_action") and isinstance(m.get("proposed_action"), dict):`; `if m.get("feedback") and isinstance(m.get("feedback"), dict):`; `if isinstance(pol, dict):`; `if isinstance(ar, dict):`.
  - Return value/shape for `return Response(`; `return Response(content=json.dumps(payload, default=str, separators=(",", ":")), media_type="application/json")`.
  - Missed-line implementation checklist:
    - `L425` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L428` `continue` → Include item that triggers skip + valid item; assert only valid side effect.

### `assistant_ask` — missed `51`
- Function/source range: `462-837`.
- Uncovered lines: `494-495`, `530-533`, `538-541`, `553`, `555-567`, `570`, `573-576`, `591-592`, `594-600`, `624-625`, `647`, `675`, `678-679`, `736-737`, `744`, `782`, `792-794`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`; `if want_json:`; `if raw_ctx:`; `if message:`; `if pending_action and "pending_action" not in chat_ctx:`; `if sess.get("assistant_session_id"):`; `if draft and not pending_action:`; `if msg_l in {"cancel", "never mind", "nevermind", "stop", "reset"}:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return Response(`; `return guarded_unlock_redirect(`; `return Response(`; `return Response(`; `return Response(`.
  - Missed-line implementation checklist:
    - `L494` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L495` `ui_context = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L530` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L531` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L532` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L533` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L538` `msg_l = (message or "").strip().lower()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L539` `if msg_l in {"cancel", "never mind", "nevermind", "stop", "reset"}:` → Test condition true + false; assert branch output/side effect.
    - `L540` `clear_pending_write_draft(request)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L541` `result = {` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L553` `from app_core.assistant.engine import _extract_write_args` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L555` `merged_args = dict(draft.get("args") or {})` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L556` `extracted = _extract_write_args(message, {}, ui_context=chat_ctx) or {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L557` `if isinstance(extracted, dict):` → Test condition true + false; assert branch output/side effect.
    - `L558` `for k, v in extracted.items():` → Test empty + one + many iterations; assert skipped and processed items.
    - `L559` `if v not in (None, "", [], {}):` → Test condition true + false; assert branch output/side effect.
    - `L560` `merged_args[k] = v` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L561` `for kv in re.finditer(r"\b([a-z_]+)\s*[:=]\s*([^\s,]+)", message or "", re.I):` → Test empty + one + many iterations; assert skipped and processed items.
    - `L562` `merged_args[kv.group(1).lower()] = kv.group(2)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L563` `draft["args"] = merged_args` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L564` `proposal = create_proposal(cast(str, draft.get("action_type")), merged_args, ui_context=chat_ctx)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L565` `pre = (proposal.get("prechecks") or {}) if isinstance(proposal, dict) else {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L566` `pol = (proposal.get("policy") or {}) if isinstance(proposal, dict) else {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L567` `denied = (` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L570` `ok_prop = (` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L573` `if ok_prop:` → Test condition true + false; assert branch output/side effect.
    - `L574` `clear_pending_write_draft(request)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L575` `summary = (proposal or {}).get("summary") or "Proposed action"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L576` `result = {` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L591` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L592` `from app_core.assistant.actions import get_action_metadata as _gam` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L594` `req = _gam(draft.get("action_type") or "").get("required_slots") or []` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L595` `missing = [s for s in req if s not in merged_args or merged_args.get(s) in (None, "", [])]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L596` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L597` `missing = []` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L598` `if missing:` → Test condition true + false; assert branch output/side effect.
    - `L599` `set_pending_write_draft(request, draft)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L600` `result = {` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L624` `clear_pending_write_draft(request)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L625` `result = _call_assistant_chat(message, history_for_chat, chat_ctx)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L647` `result = {` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L675` `set_pending_write_draft(request, draft_data)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L678` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L679` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L736` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L737` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L744` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L782` `payload["needs_confirmation"] = bool(result.get("needs_confirmation"))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L792` `safe_cur = _json_safe_value(cur)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L793` `if isinstance(safe_cur, dict):` → Test condition true + false; assert branch output/side effect.
    - `L794` `payload["pending_action"] = safe_cur` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `assistant_action_confirm` — missed `13`
- Function/source range: `939-1176`.
- Uncovered lines: `1013-1014`, `1027-1028`, `1038-1039`, `1048`, `1069-1070`, `1104`, `1141`, `1143`, `1155`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`; `if want_json:`; `if not pending:`; `if want_json:`; `if not action_id or pending_id != action_id:`; `if want_json:`; `if str(pol.get("effect") or "").lower() == "deny":`; `if want_json:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return {`; `return guarded_unlock_redirect(`; `return {"ok": False, "error": "No pending assistant action (it may have expired).", "pending_action": None}`; `return htmx_partial_or_redirect(`; `return {`.
  - Missed-line implementation checklist:
    - `L1013` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1014` `actor = {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1027` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1028` `logger.debug("assistant confirm deny policy log failed", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1038` `deps.add_flash(request, msg, "error")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1039` `ctx = {` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1048` `return htmx_partial_or_redirect(` → Reach this return; assert exact value/fields + boundary.
    - `L1069` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1070` `actor = {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1104` `pending_after = get_pending_action(request)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1141` `safe_exec["verification"] = _json_safe_value((exec_result or {}).get("verification"))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1143` `safe_exec["policy"] = _json_safe_value(exec_policy)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1155` `resp["policy"] = _json_safe_value(exec_policy)` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `assistant_action_cancel` — missed `7`
- Function/source range: `1180-1302`.
- Uncovered lines: `1236-1237`, `1251-1252`, `1257-1258`, `1284`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`; `if want_json:`; `if pending and action_id and pending_id != action_id:`; `if want_json:`; `if pending:`; `if pending_id:`; `if want_json:`; `if cancelled_policy:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return {`; `return guarded_unlock_redirect(`; `return {`; `return htmx_partial_or_redirect(`; `return resp`.
  - Missed-line implementation checklist:
    - `L1236` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1237` `actor = {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1251` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1252` `logger.debug("assistant cancel policy log failed", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1257` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1258` `logger.debug("durable cancel failed for web pending action", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1284` `resp["policy"] = _json_safe_value(cancelled_policy)` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `assistant_clear` — missed `2`
- Function/source range: `1306-1340`.
- Uncovered lines: `1322-1323`.
- What to test:
  - Branch matrix for `if sid:`; `if want_json:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return Response(`; `return htmx_partial_or_redirect(`.
  - Missed-line implementation checklist:
    - `L1322` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1323` `logger.debug("assistant_clear: failed to clear session memory", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_training_context` — missed `2`
- Function/source range: `1346-1387`.
- Uncovered lines: `1374-1375`.
- What to test:
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return {`.
  - Missed-line implementation checklist:
    - `L1374` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1375` `training_datasets = []` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `assistant_training_estimate` — missed `3`
- Function/source range: `1402-1431`.
- Uncovered lines: `1425`, `1428-1429`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`; `if isinstance(raw_sources, str):`; `elif isinstance(raw_sources, list):`; `if form is not None and hasattr(form, "getlist"):`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return Response(`; `return est`.
  - Missed-line implementation checklist:
    - `L1425` `source_ids = [str(s) for s in form.getlist("sources")]` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1428` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1429` `source_ids = []` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `assistant_training_start` — missed `6`
- Function/source range: `1435-1482`.
- Uncovered lines: `1452-1454`, `1457`, `1473-1474`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`; `if want_json:`; `if isinstance(raw_sources, str):`; `elif isinstance(raw_sources, list):`; `if want_json:`; `if res.get("ok"):`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return Response(`; `return Response(`; `return flash_redirect(request, "/assistant")`; `return res`; `return flash_redirect(request, "/assistant")`.
  - Missed-line implementation checklist:
    - `L1452` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1453` `if want_json:` → Test condition true + false; assert branch output/side effect.
    - `L1454` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1457` `return flash_redirect(request, "/assistant")` → Reach this return; assert exact value/fields + boundary.
    - `L1473` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1474` `source_ids = []` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `assistant_smart_status` — missed `4`
- Function/source range: `1489-1524`.
- Uncovered lines: `1491`, `1520-1522`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`.
  - Exception fallback for `except Exception as e:`.
  - Return value/shape for `return Response(`; `return _json_safe_value(`; `return Response(`.
  - Missed-line implementation checklist:
    - `L1491` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1520` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1521` `logger.exception("assistant_smart_status_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1522` `return Response(` → Reach this return; assert exact value/fields + boundary.

### `assistant_playbooks` — missed `4`
- Function/source range: `1528-1550`.
- Uncovered lines: `1530`, `1544-1546`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`; `if relevant or (q or intent):`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return Response(`; `return _json_safe_value({"ok": True, "playbooks": items, "count": len(items)})`; `return Response(`.
  - Missed-line implementation checklist:
    - `L1530` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1544` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1545` `logger.exception("assistant_playbooks_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1546` `return Response(` → Reach this return; assert exact value/fields + boundary.

### `assistant_policy_audit` — missed `4`
- Function/source range: `1554-1569`.
- Uncovered lines: `1556`, `1565-1567`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return Response(`; `return _json_safe_value({"ok": True, "items": policy.list_policy_audit(limit=limit)})`; `return Response(`.
  - Missed-line implementation checklist:
    - `L1556` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1565` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1566` `logger.exception("assistant_policy_audit_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1567` `return Response(` → Reach this return; assert exact value/fields + boundary.

### `assistant_models_catalog` — missed `4`
- Function/source range: `1573-1588`.
- Uncovered lines: `1575`, `1584-1586`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return Response(`; `return _json_safe_value({"ok": True, "catalog": model_ops.get_catalog(), "jobs": model_ops.list_jobs(limit=20)})`; `return Response(`.
  - Missed-line implementation checklist:
    - `L1575` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1584` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1585` `logger.exception("assistant_models_catalog_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1586` `return Response(` → Reach this return; assert exact value/fields + boundary.

### `assistant_models_select` — missed `6`
- Function/source range: `1592-1616`.
- Uncovered lines: `1594`, `1602-1603`, `1612-1614`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return Response(`; `return Response(`; `return _json_safe_value(res)`; `return Response(`.
  - Missed-line implementation checklist:
    - `L1594` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1602` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1603` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1612` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1613` `logger.exception("assistant_models_select_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1614` `return Response(` → Reach this return; assert exact value/fields + boundary.

### `assistant_models_eval` — missed `6`
- Function/source range: `1620-1648`.
- Uncovered lines: `1622`, `1630-1631`, `1644-1646`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return Response(`; `return Response(`; `return _json_safe_value({"ok": True, "eval": res})`; `return Response(`.
  - Missed-line implementation checklist:
    - `L1622` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1630` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1631` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1644` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1645` `logger.exception("assistant_models_eval_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1646` `return Response(` → Reach this return; assert exact value/fields + boundary.

### `assistant_models_rollback` — missed `6`
- Function/source range: `1652-1677`.
- Uncovered lines: `1654`, `1662-1663`, `1671-1673`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return Response(`; `return Response(`; `return _json_safe_value(model_ops.rollback_model(actor=str(actor or "manager")))`; `return Response(`.
  - Missed-line implementation checklist:
    - `L1654` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1662` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1663` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1671` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1672` `logger.exception("assistant_models_rollback_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1673` `return Response(` → Reach this return; assert exact value/fields + boundary.

### `assistant_policy_effective` — missed `4`
- Function/source range: `1681-1696`.
- Uncovered lines: `1683`, `1692-1694`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return Response(`; `return _json_safe_value(policy.effective_policy_summary())`; `return Response(`.
  - Missed-line implementation checklist:
    - `L1683` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1692` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1693` `logger.exception("assistant_policy_effective_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1694` `return Response(` → Reach this return; assert exact value/fields + boundary.

### `assistant_policy_validate` — missed `6`
- Function/source range: `1700-1736`.
- Uncovered lines: `1702`, `1710-1711`, `1730-1732`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`; `if form.get("assistant_action_policy_json") is not None`; `if form.get("assistant_property_rules") is not None`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return Response(`; `return Response(`; `return _json_safe_value(res)`; `return Response(`.
  - Missed-line implementation checklist:
    - `L1702` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1710` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1711` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1730` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1731` `logger.exception("assistant_policy_validate_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1732` `return Response(` → Reach this return; assert exact value/fields + boundary.

### `assistant_models_upsert` — missed `6`
- Function/source range: `1740-1773`.
- Uncovered lines: `1742`, `1750-1751`, `1769-1771`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return Response(`; `return Response(`; `return _json_safe_value(model_ops.upsert_catalog_model(model, actor=str(actor or "manager")))`; `return Response(`.
  - Missed-line implementation checklist:
    - `L1742` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1750` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1751` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1769` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1770` `logger.exception("assistant_models_upsert_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1771` `return Response(` → Reach this return; assert exact value/fields + boundary.

### `assistant_models_delete` — missed `6`
- Function/source range: `1777-1806`.
- Uncovered lines: `1779`, `1787-1788`, `1802-1804`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return Response(`; `return Response(`; `return _json_safe_value(`; `return Response(`.
  - Missed-line implementation checklist:
    - `L1779` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1787` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1788` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1802` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1803` `logger.exception("assistant_models_delete_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1804` `return Response(` → Reach this return; assert exact value/fields + boundary.

### `assistant_models_verify` — missed `6`
- Function/source range: `1810-1835`.
- Uncovered lines: `1812`, `1820-1821`, `1831-1833`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return Response(`; `return Response(`; `return _json_safe_value(`; `return Response(`.
  - Missed-line implementation checklist:
    - `L1812` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1820` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1821` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1831` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1832` `logger.exception("assistant_models_verify_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1833` `return Response(` → Reach this return; assert exact value/fields + boundary.

### `assistant_models_install` — missed `8`
- Function/source range: `1839-1906`.
- Uncovered lines: `1841`, `1849-1850`, `1899-1900`, `1902-1904`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`; `if url:`; `if res.get("ok") and path:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return Response(`; `return Response(`; `return _json_safe_value(res)`; `return _json_safe_value(res)`; `return Response(`.
  - Missed-line implementation checklist:
    - `L1841` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1849` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1850` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1899` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1900` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1902` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1903` `logger.exception("assistant_models_install_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1904` `return Response(` → Reach this return; assert exact value/fields + boundary.

### `assistant_models_pull_bundle` — missed `6`
- Function/source range: `1910-1934`.
- Uncovered lines: `1912`, `1920-1921`, `1930-1932`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return Response(`; `return Response(`; `return _json_safe_value({"ok": True, "bundle_id": bid, "result": res})`; `return Response(`.
  - Missed-line implementation checklist:
    - `L1912` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1920` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1921` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1930` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1931` `logger.exception("assistant_models_pull_bundle_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1932` `return Response(` → Reach this return; assert exact value/fields + boundary.

### `assistant_training_build_dataset` — missed `8`
- Function/source range: `1938-1972`.
- Uncovered lines: `1940`, `1948-1949`, `1962-1963`, `1966-1968`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`; `if hasattr(deps, "current_actor")`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return Response(`; `return Response(`; `return _json_safe_value(res)`; `return Response(`.
  - Missed-line implementation checklist:
    - `L1940` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1948` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1949` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1962` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1963` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1966` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1967` `logger.exception("assistant_training_build_dataset_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1968` `return Response(` → Reach this return; assert exact value/fields + boundary.

### `assistant_training_datasets` — missed `4`
- Function/source range: `1976-1994`.
- Uncovered lines: `1978`, `1988-1990`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return Response(`; `return _json_safe_value({"ok": True, "datasets": items, "count": len(items)})`; `return Response(`.
  - Missed-line implementation checklist:
    - `L1978` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L1988` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L1989` `logger.exception("assistant_training_datasets_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1990` `return Response(` → Reach this return; assert exact value/fields + boundary.

### `assistant_training_dataset_get` — missed `11`
- Function/source range: `1998-2020`.
- Uncovered lines: `1999-2000`, `2005-2006`, `2008-2010`, `2013-2016`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`; `if not ds:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return Response(`; `return Response(`; `return _json_safe_value({"ok": True, "dataset": ds})`; `return Response(`.
  - Missed-line implementation checklist:
    - `L1999` `if not _assistant_allowed(request):` → Test condition true + false; assert branch output/side effect.
    - `L2000` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L2005` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2006` `from app_core.assistant import training as at` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2008` `ds = at.get_sanitized_dataset(dataset_id)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2009` `if not ds:` → Test condition true + false; assert branch output/side effect.
    - `L2010` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L2013` `return _json_safe_value({"ok": True, "dataset": ds})` → Reach this return; assert exact value/fields + boundary.
    - `L2014` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2015` `logger.exception("assistant_training_dataset_get_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2016` `return Response(` → Reach this return; assert exact value/fields + boundary.

### `assistant_models_jobs` — missed `4`
- Function/source range: `2024-2039`.
- Uncovered lines: `2026`, `2035-2037`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return Response(`; `return _json_safe_value({"ok": True, "jobs": model_ops.list_jobs(limit=limit)})`; `return Response(`.
  - Missed-line implementation checklist:
    - `L2026` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L2035` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2036` `logger.exception("assistant_models_jobs_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2037` `return Response(` → Reach this return; assert exact value/fields + boundary.

### `assistant_models_job_get` — missed `5`
- Function/source range: `2043-2063`.
- Uncovered lines: `2045`, `2055`, `2059-2061`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`; `if not job:`.
  - Exception fallback for `except Exception:`.
  - Return value/shape for `return Response(`; `return Response(`; `return _json_safe_value({"ok": True, "job": job})`; `return Response(`.
  - Missed-line implementation checklist:
    - `L2045` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L2055` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L2059` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2060` `logger.exception("assistant_models_job_get_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2061` `return Response(` → Reach this return; assert exact value/fields + boundary.

### `assistant_models_job_cancel` — missed `8`
- Function/source range: `2067-2101`.
- Uncovered lines: `2069`, `2077-2078`, `2091-2092`, `2095-2097`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`; `if hasattr(deps, "current_actor")`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return Response(`; `return Response(`; `return _json_safe_value(res)`; `return Response(`.
  - Missed-line implementation checklist:
    - `L2069` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L2077` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2078` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L2091` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2092` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2095` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2096` `logger.exception("assistant_models_job_cancel_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2097` `return Response(` → Reach this return; assert exact value/fields + boundary.

### `assistant_models_job_fail` — missed `8`
- Function/source range: `2105-2139`.
- Uncovered lines: `2107`, `2115-2116`, `2129-2130`, `2133-2135`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`; `if hasattr(deps, "current_actor")`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return Response(`; `return Response(`; `return _json_safe_value(res)`; `return Response(`.
  - Missed-line implementation checklist:
    - `L2107` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L2115` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2116` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L2129` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2130` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2133` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2134` `logger.exception("assistant_models_job_fail_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2135` `return Response(` → Reach this return; assert exact value/fields + boundary.

### `assistant_models_finetune` — missed `8`
- Function/source range: `2143-2182`.
- Uncovered lines: `2145`, `2153-2154`, `2167-2168`, `2176-2178`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`; `if hasattr(deps, "current_actor")`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return Response(`; `return Response(`; `return _json_safe_value(res)`; `return Response(`.
  - Missed-line implementation checklist:
    - `L2145` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L2153` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2154` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L2167` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2168` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2176` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2177` `logger.exception("assistant_models_finetune_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2178` `return Response(` → Reach this return; assert exact value/fields + boundary.

### `assistant_models_pull_bundle_job` — missed `6`
- Function/source range: `2186-2211`.
- Uncovered lines: `2188`, `2196-2197`, `2205-2207`.
- What to test:
  - Branch matrix for `if not _assistant_allowed(request):`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return Response(`; `return Response(`; `return _json_safe_value(model_ops.start_bundle_pull_job(actor=str(actor or "manager")))`; `return Response(`.
  - Missed-line implementation checklist:
    - `L2188` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L2196` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2197` `return Response(` → Reach this return; assert exact value/fields + boundary.
    - `L2205` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L2206` `logger.exception("assistant_models_pull_bundle_job_failed")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L2207` `return Response(` → Reach this return; assert exact value/fields + boundary.
## `ui/web/routes/files.py`

- Covered `45/54`; missed **9**; `83.33%`.

### `_safe_download_name` — missed `1`
- Function/source range: `17-26`.
- Uncovered lines: `23`.
- What to test:
  - Branch matrix for `if not raw_name or raw_name in {".", ".."} or "/" in raw_name or "\\" in raw_name or "\x00" in raw_name:`; `if safe_name != raw_name or not _re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,200}", safe_name):`; `if kind not in ("export", "invoice"):`.
  - Return value/shape for `return safe_name`.
  - Missed-line implementation checklist:
    - `L23` `raise HTTPException(status_code=400, detail="Invalid file")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `download` — missed `8`
- Function/source range: `30-74`.
- Uncovered lines: `45-46`, `57-60`, `63-64`.
- What to test:
  - Branch matrix for `if backend == "r2":`; `for key in keys:`; `if data is not None:`; `if data is None:`.
  - Exception fallback for `except Exception:`; `except FileNotFoundError:`; `except Exception as e:`.
  - Return value/shape for `return FileResponse(path=str(safe_file), filename=safe_name, headers=headers)`; `return Response(content=data, media_type=media_type or "application/octet-stream", headers=headers)`; `return FileResponse(`.
  - Missed-line implementation checklist:
    - `L45` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L46` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L57` `except FileNotFoundError:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L58` `continue` → Include item that triggers skip + valid item; assert only valid side effect.
    - `L59` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L60` `raise HTTPException(status_code=502, detail=f"Storage read failed: {e}")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L63` `safe_file = deps.safe_download_path(kind, safe_name)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L64` `return FileResponse(path=str(safe_file), filename=safe_name, headers=headers)` → Reach this return; assert exact value/fields + boundary.
## `ui/web/routes/guests.py`

- Covered `90/91`; missed **1**; `98.90%`.

### `guests` — missed `1`
- Function/source range: `85-90`.
- Uncovered lines: `89`.
- What to test:
  - Branch matrix for `if tab not in {"directory"}:`.
  - Return value/shape for `return render(request, "guests/list.html", {"title": "Guests", "q": q, "rows": rows, "active_tab": tab})`.
  - Missed-line implementation checklist:
    - `L89` `tab = "directory"` → Exercise real call path; assert output + side effects + boundary; no test padding.
## `ui/web/routes/housekeeping.py`

- Covered `122/124`; missed **2**; `98.39%`.

### `housekeeping_page` — missed `2`
- Function/source range: `26-71`.
- Uncovered lines: `49-50`.
- What to test:
  - Branch matrix for `for t in tasks or []:`; `if (d.get("status") in ("pending", "in_progress")) and d.get("due_at"):`; `for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):`; `if due_dt and due_dt < now:`; `if block_status not in ("active", "resolved", "all", ""):`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return render(`.
  - Missed-line implementation checklist:
    - `L49` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L50` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
## `ui/web/routes/pos_inventory.py`

- Covered `413/415`; missed **2**; `99.52%`.

### `walkin` — missed `2`
- Function/source range: `360-405`.
- Uncovered lines: `399-400`.
- What to test:
  - Branch matrix for `if not cart and form.get("price") not in (None, "") and form.get("legacy_single"):`; `if not cart:`; `if name:`.
  - Exception fallback for `except Exception as e:`.
  - Return value/shape for `return r`.
  - Missed-line implementation checklist:
    - `L399` `deps.add_flash(request, f"Walk-in sale completed: {services.fmt(res['total_gross'])}", "success")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L400` `r = deps.redirect("/pos?tab=sell")` → Exercise real call path; assert output + side effects + boundary; no test padding.
## `ui/web/routes/reports_analytics.py`

- Covered `102/107`; missed **5**; `95.33%`.

### `reports` — missed `5`
- Function/source range: `14-73`.
- Uncovered lines: `42-43`, `56-57`, `60`.
- What to test:
  - Branch matrix for `if paths.EXPORT_DIR.exists():`; `for p in sorted(paths.EXPORT_DIR.glob("**/*"), reverse=True):`; `if p.is_file():`; `if paths.INVOICE_DIR.exists():`; `for p in sorted(paths.INVOICE_DIR.glob("*.txt"), reverse=True)[:100]:`; `if storage._selected_storage_backend() == "r2":`; `for prefix in prefixes:`; `for key in st.list(prefix):`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return render(`.
  - Missed-line implementation checklist:
    - `L42` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L43` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L56` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L57` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L60` `tab = "generate"` → Exercise real call path; assert output + side effects + boundary; no test padding.
## `ui/web/routes/saas.py`

- Covered `89/101`; missed **12**; `88.12%`.

### `saas_tenants_provision` — missed `4`
- Function/source range: `59-128`.
- Uncovered lines: `87-90`.
- What to test:
  - Branch matrix for `if "application/json" in ct:`; `if isinstance(raw, dict):`; `if token:`; `if not tenant_key:`; `if metadata is not None and not isinstance(metadata, dict):`; `if isinstance(metadata, str) and metadata.strip():`; `if not isinstance(parsed, dict):`.
  - Exception fallback for `except Exception:`; `except HTTPException:`; `except Exception:`; `except Exception:`; `except ValueError as e:`.
  - Return value/shape for `return {"ok": True, "tenant": row}`.
  - Missed-line implementation checklist:
    - `L87` `except HTTPException:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L88` `raise` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L89` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L90` `payload = {}` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `demo_reset` — missed `8`
- Function/source range: `132-163`.
- Uncovered lines: `147-150`, `157-158`, `161-162`.
- What to test:
  - Branch matrix for `if not mode_mod.is_demo():`.
  - Exception fallback for `except HTTPException:`; `except Exception:`; `except Exception:`; `except Exception as e:`.
  - Return value/shape for `return {"ok": True, "result": result}`.
  - Missed-line implementation checklist:
    - `L147` `except HTTPException:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L148` `raise` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L149` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L150` `raise HTTPException(status_code=400, detail="Invalid request")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L157` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L158` `seed = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L161` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L162` `raise HTTPException(status_code=400, detail=str(e))` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
## `ui/web/routes/settings_branding.py`

- Covered `833/930`; missed **97**; `89.57%`.

### `unlock_post` — missed `13`
- Function/source range: `42-78`.
- Uncovered lines: `55-56`, `59-69`.
- What to test:
  - Branch matrix for `if not services.has_super_password():`; `if password != confirm:`; `if deps.unlock(request, password):`; `if deps.unlock(request, form_str(form, "password")):`.
  - Exception fallback for `except Exception as e:`; `except Exception as e:`; `except Exception as e:`.
  - Return value/shape for `return flash_redirect(request, "/unlock?next=" + quote(nxt, safe="/"), str(getattr(e, "detail", e)), "error")`; `return flash_redirect(request, "/unlock?next=" + quote(nxt, safe="/"), str(getattr(e, "detail", e)), "error")`; `return flash_redirect(request, "/unlock?next=" + quote(nxt, safe="/"), "Passwords do not match", "error")`; `return flash_redirect(request, "/unlock?next=" + quote(nxt, safe="/"), str(e), "error")`; `return flash_redirect(request, nxt, "Super password created. Unlocked", "success")`.
  - Missed-line implementation checklist:
    - `L55` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L56` `return flash_redirect(request, "/unlock?next=" + quote(nxt, safe="/"), str(getattr(e, "detail", e)), "error")` → Reach this return; assert exact value/fields + boundary.
    - `L59` `password = form_str(form, "password")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L60` `confirm = form_str(form, "confirm_password")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L61` `if password != confirm:` → Test condition true + false; assert branch output/side effect.
    - `L62` `return flash_redirect(request, "/unlock?next=" + quote(nxt, safe="/"), "Passwords do not match", "error")` → Reach this return; assert exact value/fields + boundary.
    - `L63` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L64` `services.set_super_password(password)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L65` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L66` `return flash_redirect(request, "/unlock?next=" + quote(nxt, safe="/"), str(e), "error")` → Reach this return; assert exact value/fields + boundary.
    - `L67` `if deps.unlock(request, password):` → Test condition true + false; assert branch output/side effect.
    - `L68` `return flash_redirect(request, nxt, "Super password created. Unlocked", "success")` → Reach this return; assert exact value/fields + boundary.
    - `L69` `return flash_redirect(` → Reach this return; assert exact value/fields + boundary.

### `settings` — missed `13`
- Function/source range: `145-270`.
- Uncovered lines: `175-176`, `196-197`, `200`, `203-207`, `221`, `227-228`.
- What to test:
  - Branch matrix for `if tab not in allowed:`; `for m in cat:`; `if ev:`; `if str(m.get("id")) == "deterministic-core":`; `if eval_gate_enabled and str(m.get("id")) != "deterministic-core" and not m.get("eval_passed"):`; `if m.get("installed"):`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return render(`.
  - Missed-line implementation checklist:
    - `L175` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L176` `logger.debug("web.settings: failed to compute training share status", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L196` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L197` `ev = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L200` `metrics = (` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L203` `pass_rate = float((metrics or {}).get("pass_rate", 0.0) or 0.0)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L204` `passed = bool(ev.get("passed")) and pass_rate >= eval_threshold` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L205` `m["eval_passed"] = passed` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L206` `m["eval_pass_rate"] = pass_rate` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L207` `m["eval_block_reason"] = (` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L221` `m["status"] = "blocked_by_eval_gate"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L227` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L228` `training_datasets = []` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `assistant_bundle_select` — missed `7`
- Function/source range: `383-407`.
- Uncovered lines: `392`, `396-397`, `400-401`, `403-404`.
- What to test:
  - Branch matrix for `if bundle_id not in bundles:`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception as e:`.
  - Return value/shape for `return r`.
  - Missed-line implementation checklist:
    - `L392` `raise ValueError(f"Unknown assistant bundle: {bundle_id}")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L396` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L397` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L400` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L401` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L403` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L404` `deps.add_flash(request, str(e), "error")` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `training_share_consent` — missed `25`
- Function/source range: `422-453`.
- Uncovered lines: `423-428`, `430-441`, `447-453`.
- What to test:
  - Branch matrix for `if enabled and not consent_checked:`; `if enabled and not consent_text:`; `if enabled:`.
  - Exception fallback for `except Exception:`; `except Exception as e:`.
  - Return value/shape for `return r`.
  - Missed-line implementation checklist:
    - `L423` `form = await deps.require_unlocked_form(request, permission="settings.manage")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L424` `enabled = str(form.get("enabled") or "").strip().lower() in {"1", "true", "yes", "on"}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L425` `consent_checked = str(form.get("consent") or "").strip().lower() in {"1", "true", "yes", "on"}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L426` `consent_text = str(form.get("consent_text") or "").strip()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L427` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L428` `from app_core.assistant import training_data_share as tds` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L430` `if enabled and not consent_checked:` → Test condition true + false; assert branch output/side effect.
    - `L431` `raise ValueError("Please check the explicit consent box before enabling training-data sharing.")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L432` `if enabled and not consent_text:` → Test condition true + false; assert branch output/side effect.
    - `L433` `consent_text = "I explicitly consent to share sanitized SPMS training data for model improvement."` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L434` `actor = ""` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L435` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L436` `actor = str((deps.get_current_user(request) or {}).get("username") or "")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L437` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L438` `actor = ""` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L439` `status = tds.set_share_consent(enabled, actor=actor, consent_text=consent_text if enabled else "")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L440` `if enabled:` → Test condition true + false; assert branch output/side effect.
    - `L441` `deps.add_flash(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L447` `deps.add_flash(request, "Training-data sharing disabled. No further uploads will be sent.", "success")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L448` `_ = status` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L449` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L450` `deps.add_flash(request, str(e), "error")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L451` `r = deps.redirect("/settings?tab=general")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L452` `deps.save_session(r, deps.get_session(request))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L453` `return r` → Reach this return; assert exact value/fields + boundary.

### `training_share_upload_now` — missed `19`
- Function/source range: `457-483`.
- Uncovered lines: `458-460`, `462-464`, `469-472`, `474-476`, `478-483`.
- What to test:
  - Branch matrix for `if not _ent.get("allowed", True):`; `if res.get("ok"):`.
  - Exception fallback for `except Exception as e:`.
  - Return value/shape for `return r`; `return r`.
  - Missed-line implementation checklist:
    - `L458` `form = await deps.require_unlocked_form(request, permission="settings.manage")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L459` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L460` `from app_core import entitlements as _entitlements` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L462` `_ent = _entitlements.check_limit("uploads", requested=1)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L463` `if not _ent.get("allowed", True):` → Test condition true + false; assert branch output/side effect.
    - `L464` `deps.add_flash(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L469` `r = deps.redirect("/settings?tab=general")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L470` `deps.save_session(r, deps.get_session(request))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L471` `return r` → Reach this return; assert exact value/fields + boundary.
    - `L472` `from app_core.assistant import training_data_share as tds` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L474` `res = tds.upload_training_package()` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L475` `if res.get("ok"):` → Test condition true + false; assert branch output/side effect.
    - `L476` `deps.add_flash(request, f"Training data uploaded ({res.get('size_bytes', 0)} bytes).", "success")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L478` `deps.add_flash(request, f"Training data upload failed: {res.get('error') or res.get('response')}", "error")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L479` `except Exception as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L480` `deps.add_flash(request, str(e), "error")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L481` `r = deps.redirect("/settings?tab=general")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L482` `deps.save_session(r, deps.get_session(request))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L483` `return r` → Reach this return; assert exact value/fields + boundary.

### `settings_users_login` — missed `2`
- Function/source range: `650-684`.
- Uncovered lines: `673-674`.
- What to test:
  - Branch matrix for `if not user:`.
  - Exception fallback for `except Exception:`; `except Exception as e:`.
  - Return value/shape for `return r`.
  - Missed-line implementation checklist:
    - `L673` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L674` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `settings_users_logout` — missed `2`
- Function/source range: `688-715`.
- Uncovered lines: `708-709`.
- What to test:
  - Branch matrix for `if u:`.
  - Exception fallback for `except Exception:`; `except Exception as e:`.
  - Return value/shape for `return r`.
  - Missed-line implementation checklist:
    - `L708` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L709` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `seed_import` — missed `1`
- Function/source range: `800-856`.
- Uncovered lines: `809`.
- What to test:
  - Branch matrix for `if not _ent.get("allowed", True):`; `if upload is None or isinstance(upload, str) or not getattr(upload, "filename", ""):`; `if not (lower.endswith(".json") or lower.endswith(".csv")):`; `if ctype and ctype not in allowed:`; `if data is None:`; `if len(data) > 5 * 1024 * 1024:`.
  - Exception fallback for `except Exception:`; `except Exception as e:`.
  - Return value/shape for `return r`.
  - Missed-line implementation checklist:
    - `L809` `raise ValueError(f"Upload limit reached for current plan ({_ent.get('current')}/{_ent.get('limit')}).")` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `updates_check` — missed `5`
- Function/source range: `924-955`.
- Uncovered lines: `932-933`, `935-936`, `943`.
- What to test:
  - Branch matrix for `if result.get("error"):`; `elif result.get("update_available"):`; `if n is not None`.
  - Exception fallback for `except Exception as e:`.
  - Return value/shape for `return r`.
  - Missed-line implementation checklist:
    - `L932` `deps.add_flash(request, result["error"], "error")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L933` `logger.warning("web_update_event event=check_error error=%s", str(result.get("error"))[:240])` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L935` `n = result.get("commits_behind")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L936` `deps.add_flash(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L943` `logger.info("web_update_event event=check_available commits_behind=%s", n)` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `updates_apply` — missed `5`
- Function/source range: `959-1009`.
- Uncovered lines: `964-967`, `985`.
- What to test:
  - Branch matrix for `if not allowed:`; `if str(form.get("confirm", "")).strip().upper() != "UPDATE APP":`; `if not outcome.ok:`; `if result.get("ok"):`.
  - Exception fallback for `except Exception as e:`.
  - Return value/shape for `return r`; `return r`.
  - Missed-line implementation checklist:
    - `L964` `deps.add_flash(request, "App updates are disabled in demo mode.", "error")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L965` `r = deps.redirect("/settings?tab=updates")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L966` `deps.save_session(r, deps.get_session(request))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L967` `return r` → Reach this return; assert exact value/fields + boundary.
    - `L985` `raise ValueError(str(outcome.error))` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.

### `updates_apply_now` — missed `5`
- Function/source range: `1325-1437`.
- Uncovered lines: `1347-1350`, `1385`.
- What to test:
  - Branch matrix for `if not allowed:`; `if local.get("is_git_repo"):`; `if local.get("dirty"):`; `if not outcome.ok:`; `if result.get("ok"):`; `if isinstance(notice, dict)`.
  - Exception fallback for `except Exception:`; `except Exception as e:`; `except Exception:`; `except Exception as e:`.
  - Return value/shape for `return r`; `return r`; `return r`; `return r`; `return r`.
  - Missed-line implementation checklist:
    - `L1347` `deps.add_flash(request, "App updates are disabled in demo mode.", "error")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1348` `r = deps.redirect("/settings?tab=updates")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1349` `deps.save_session(r, deps.get_session(request))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L1350` `return r` → Reach this return; assert exact value/fields + boundary.
    - `L1385` `raise ValueError(str(outcome.error))` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
## `ui/web/routes/support.py`

- Covered `98/107`; missed **9**; `91.59%`.

### `_report_dict` — missed `1`
- Function/source range: `28-32`.
- Uncovered lines: `31`.
- What to test:
  - Branch matrix for `if not isinstance(value, dict):`.
  - Return value/shape for `return {}`; `return {str(k): v for k, v in value.items()}`.
  - Missed-line implementation checklist:
    - `L31` `return {}` → Reach this return; assert exact value/fields + boundary.

### `support_report_send` — missed `8`
- Function/source range: `108-171`.
- Uncovered lines: `128-129`, `160-165`.
- What to test:
  - Branch matrix for `if not isinstance(body, dict):`; `if share and not global_opt_in:`; `if share:`; `if not _ent.get("allowed", True):`.
  - Exception fallback for `except Exception:`; `except HTTPException as e:`; `except Exception as e:`; `except Exception:`.
  - Return value/shape for `return JSONResponse({"ok": False, "error": "Invalid JSON body."}, status_code=400)`; `return JSONResponse({"ok": False, "error": "Invalid report payload."}, status_code=400)`; `return JSONResponse(`; `return JSONResponse(result, status_code=403)`; `return JSONResponse(result)`.
  - Missed-line implementation checklist:
    - `L128` `except HTTPException as e:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L129` `return JSONResponse(` → Reach this return; assert exact value/fields + boundary.
    - `L160` `result["ok"] = bool(result["recorded"])` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L161` `result["uploaded"] = False` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L162` `result["upload"] = {"ok": False, "error": "upload_limit_reached", "entitlement": _ent}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L163` `return JSONResponse(result, status_code=403)` → Reach this return; assert exact value/fields + boundary.
    - `L164` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L165` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
## `ui/web/server.py`

- Covered `299/385`; missed **86**; `77.66%`.

### `_demo_blocked_action_for_request` — missed `9`
- Function/source range: `81-140`.
- Uncovered lines: `86-87`, `108`, `117`, `119`, `126`, `132`, `138-139`.
- What to test:
  - Branch matrix for `if not demo.is_demo_mode():`; `if p in ("/api/demo/reset", "/settings/demo/reset"):`; `if method in ("POST", "PUT", "PATCH", "DELETE"):`; `if path in ("/settings/updates/apply", "/updates/apply-now"):`; `elif "restore" in p and "backup" in p:`; `elif "factory" in p and "reset" in p:`; `elif "secret" in p and ("rotat" in p or "rotation" in p):`; `elif "update" in p and ("apply" in p or "git" in p):`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return None`; `return None`; `return None`; `return None`; `return None if allowed else action`.
  - Missed-line implementation checklist:
    - `L86` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L87` `return None` → Reach this return; assert exact value/fields + boundary.
    - `L108` `action = "update_apply"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L117` `action = "restore_backup" if "restore" in p else "destructive_action"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L119` `action = "destructive_action"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L126` `action = "destructive_action"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L132` `action = "export_data"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L138` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L139` `allowed = False` → Exercise real call path; assert output + side effects + boundary; no test padding.

### `_demo_guard_response` — missed `11`
- Function/source range: `143-170`.
- Uncovered lines: `151-152`, `154-160`, `168-169`.
- What to test:
  - Branch matrix for `if wants_html:`; `if ref:`; `if parts.scheme in ("", "http", "https") and parts.netloc in ("", str(request.url.netloc)):`; `if cand.startswith("/") and not cand.startswith("//"):`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return resp`; `return resp`.
  - Missed-line implementation checklist:
    - `L151` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L152` `from urllib.parse import urlsplit` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L154` `parts = urlsplit(ref)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L155` `if parts.scheme in ("", "http", "https") and parts.netloc in ("", str(request.url.netloc)):` → Test condition true + false; assert branch output/side effect.
    - `L156` `cand = (parts.path or "/") + (("?" + parts.query) if parts.query else "")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L157` `if cand.startswith("/") and not cand.startswith("//"):` → Test condition true + false; assert branch output/side effect.
    - `L158` `target = cand` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L159` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L160` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L168` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L169` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `_cloudflare_access_guard` — missed `7`
- Function/source range: `182-212`.
- Uncovered lines: `194-195`, `200-202`, `204-205`.
- What to test:
  - Branch matrix for `if _cloudflare_access_exempt(path):`; `if ok:`; `if isinstance(details, dict) and details.get("email"):`.
  - Exception fallback for `except Exception:`; `except Exception:`.
  - Return value/shape for `return None`; `return None`; `return JSONResponse(`.
  - Missed-line implementation checklist:
    - `L194` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L195` `ok, reason, details = False, "access_check_error", {}` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L200` `request.state.cloudflare_access_email = details.get("email")` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L201` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L202` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L204` `logger.warning("web_cloudflare_access_block path=%s reason=%s", path, reason)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L205` `return JSONResponse(` → Reach this return; assert exact value/fields + boundary.

### `create_app` — missed `8`
- Function/source range: `215-567`.
- Uncovered lines: `240-241`, `247-248`, `519-520`, `527-528`.
- What to test:
  - Branch matrix for `if init_db and run_startup:`; `if not local_host and not (os.environ.get("PM_WEB_SECRET_KEY") or "").strip():`; `if perm and not ((perm.get("data_dir") or {}).get("writable")):`; `if static_dir.exists():`; `if hasattr(tenant, "resolve_tenant_from_request"):`; `elif hasattr(tenant, "resolve_tenant_from_headers"):`; `if deps.is_unlocked(request):`; `if hasattr(services, "set_current_actor"):`.
  - Exception fallback for `except Exception as exc:`; `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return _access_resp`; `return resp`; `return resp`; `return resp`; `return response`.
  - Missed-line implementation checklist:
    - `L240` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L241` `logger.debug("assistant model pull startup failed", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L247` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L248` `logger.debug("assistant training share startup failed", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L519` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L520` `logger.warning("Assistant module unavailable; /assistant routes disabled", exc_info=True)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L527` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L528` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

### `session_middleware` — missed `51`
- Function/source range: `259-493`.
- Uncovered lines: `271-274`, `277-278`, `298-299`, `301-319`, `349-350`, `355-356`, `360-361`, `366-367`, `378-379`, `383-384`, `388-389`, `395`, `402`, `449-450`, `456-457`, `466-467`, `477-478`.
- What to test:
  - Branch matrix for `if hasattr(tenant, "resolve_tenant_from_request"):`; `elif hasattr(tenant, "resolve_tenant_from_headers"):`; `if deps.is_unlocked(request):`; `if hasattr(services, "set_current_actor"):`; `if _access_resp is not None:`; `if _actor_token is not None and hasattr(services, "reset_current_actor"):`; `if _tenant_token is not None:`; `if request.method.upper() in ("POST", "PUT", "PATCH", "DELETE"):`.
  - Exception fallback for `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`; `except Exception:`.
  - Return value/shape for `return _access_resp`; `return resp`; `return resp`; `return resp`; `return response`.
  - Missed-line implementation checklist:
    - `L271` `elif hasattr(tenant, "resolve_tenant_from_headers"):` → Test preceding conditions false + this condition true + this false.
    - `L272` `resolved_tenant = tenant.resolve_tenant_from_headers(request.headers)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L273` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L274` `resolved_tenant = "local-default"` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L277` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L278` `_tenant_token = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L298` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L299` `_access_resp = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L301` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L302` `_access_resp.headers["x-request-id"] = request_id` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L303` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L304` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L305` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L306` `deps.save_session(_access_resp, deps.get_session(request))` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L307` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L308` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L309` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L310` `if _actor_token is not None and hasattr(services, "reset_current_actor"):` → Test condition true + false; assert branch output/side effect.
    - `L311` `services.reset_current_actor(_actor_token)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L312` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L313` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L314` `if _tenant_token is not None:` → Test condition true + false; assert branch output/side effect.
    - `L315` `try:` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L316` `tenant.reset_current_tenant_id(_tenant_token)` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L317` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L318` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L319` `return _access_resp` → Reach this return; assert exact value/fields + boundary.
    - `L349` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L350` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L355` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L356` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L360` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L361` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L366` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L367` `_blocked_action = None` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L378` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L379` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L383` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L384` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L388` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L389` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L395` `logger.info(` → Exercise real call path; assert output + side effects + boundary; no test padding.
    - `L402` `raise` → Trigger invalid state; `pytest.raises(...)`; assert message/no side effects.
    - `L449` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L450` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L456` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L457` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L466` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L467` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L477` `except Exception:` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.
    - `L478` `pass` → Force the preceding operation to raise; assert safe fallback / swallowed exception and no leaked error.

# Appendix

## Fully covered measured source files

- `src/app_core/assistant/__init__.py`
- `src/app_core/assistant/business_map.py`
- `src/app_core/assistant/workflow_engine.py`
- `src/app_core/barcodes.py`
- `src/app_core/domain/__init__.py`
- `src/app_core/domain/availability.py`
- `src/app_core/domain/dates.py`
- `src/app_core/domain/metrics.py`
- `src/app_core/domain/money.py`
- `src/app_core/domain/tax.py`
- `src/app_core/mode.py`
- `src/app_core/paths.py`
- `src/app_core/rate_limit.py`
- `src/app_core/services/_seed_data.py`
- `src/app_core/services/read_models.py`
- `src/app_core/services/reports_metrics.py`
- `src/app_core/signature_compat.py`
- `src/app_core/tenant.py`
- `src/app_core/updater.py`
- `ui/web/form_utils.py`
- `ui/web/route_utils.py`
- `ui/web/routes/accounting.py`
- `ui/web/routes/dashboard.py`
- `ui/web/routes/reservations.py`

## Measured source files with no executable lines

- `src/app_core/__init__.py`
- `ui/web/__init__.py`
- `ui/web/routes/__init__.py`

## Source files omitted from baseline coverage

- `src/app_core/assistant/intent_training/*` omitted by current `[tool.coverage.run] omit`; remove `omit`, measure, test.
