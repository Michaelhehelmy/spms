"""tests/e2e/test_assistant_deep.py — Manager Assistant deep E2E (offline only).

The E2E server has no internet and no LLM keys. Offline behaviour is real and
deterministic: with the seeded default ``assistant_smart_enabled=false``,
``app_core.assistant.runtime._llm_config`` forces ``deterministic_only`` (no
local GGUF is loaded), and ``assistant.chat`` answers from rule-based intent
routing + DB-backed tools with canned/template text (see
``src/app_core/assistant/runtime.py`` and ``engine.py``). These tests therefore
assert structural results (ok/intent/state/JSON shape), never LLM prose.

Choice for the propose -> confirm/cancel tests (items 2-3): a proposal cannot
be triggered reliably through ``/assistant/ask`` offline. The proposal factory
``engine._maybe_propose_action`` has no caller in ``chat``/``_execute_single``
(verified by searching ``src/app_core/assistant``: only tests call it), and the
route's slot-filling draft is only persisted from that dead path's
``data.write_draft``. So confirm/cancel are exercised with a fabricated
``action_id`` via ``page.evaluate`` fetch (CSRF from ``#csrf-global``, the
widget pattern in ``ui/web/static/assistant_widget.js``) and assert the
graceful no-pending-action responses. See the final report for this wiring gap.

UI locations discovered in code (the Assistant page alone is not enough):
- writes toggle, feedback, clear, training sources/estimate: /assistant
- smart status panel, model catalog/select/eval/verify/delete, rollback,
  jobs links, policy audit section, policy validate button: Settings
  (``/settings?tab=general``, "Assistant Smart Agent (V1/V2/V3)" panel in
  ``ui/web/templates/settings/index.html``)
- JSON-only endpoints (playbooks, smart/status, policy audit/effective,
  models catalog/jobs, training datasets detail): fetched via the browser
  session, mirroring the "JSON" links the templates render.
"""

from __future__ import annotations

from playwright.sync_api import expect

_POST_JS = """async ([url, fields]) => {
  const csrfEl = document.getElementById('csrf-global');
  const fd = new FormData();
  fd.append('csrf', csrfEl ? csrfEl.value : '');
  for (const [k, v] of Object.entries(fields || {})) fd.append(k, String(v));
  const r = await fetch(url, {method: 'POST', body: fd, credentials: 'same-origin',
    headers: {'Accept': 'application/json', 'X-Requested-With': 'assistant-widget'}});
  const text = await r.text();
  let parsed = null;
  try { parsed = JSON.parse(text); } catch (e) { parsed = null; }
  return {status: r.status, json: parsed, text: text.slice(0, 2000)};
}"""

_GET_JS = """async (url) => {
  const r = await fetch(url, {credentials: 'same-origin',
    headers: {'Accept': 'application/json', 'X-Requested-With': 'assistant-widget'}});
  const text = await r.text();
  let parsed = null;
  try { parsed = JSON.parse(text); } catch (e) { parsed = null; }
  return {status: r.status, json: parsed, text: text.slice(0, 2000)};
}"""


def _csrf(page) -> str:
    return page.locator("#csrf-global").input_value()


def _open_assistant(page, e2e_server, setup_app, unlock) -> str:
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/assistant")
    expect(page.get_by_role("heading", name="Manager Assistant")).to_be_visible()
    return base


def _open_settings_general(page, e2e_server, setup_app, unlock) -> str:
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/settings?tab=general")
    heading = page.get_by_role("heading", name="Assistant Smart Agent (V1/V2/V3)")
    heading.scroll_into_view_if_needed()
    expect(heading).to_be_visible()
    return base


def _ask_via_session(page, base: str, message: str) -> dict:
    resp = page.request.post(
        base + "/assistant/ask",
        form={"message": message, "csrf": _csrf(page)},
        headers={"Accept": "application/json"},
    )
    assert resp.status == 200, resp.text()
    body = resp.json()
    assert body.get("ok") is True, body
    return body


def _post_fetch(page, url: str, fields: dict | None = None) -> dict:
    result = page.evaluate(_POST_JS, [url, fields or {}])
    assert result["status"] < 500, result
    assert isinstance(result["json"], dict), result
    return result


def _get_fetch(page, url: str) -> dict:
    result = page.evaluate(_GET_JS, url)
    assert isinstance(result["json"], dict), result
    return result


# 1. Writes toggle (default OFF -> ON via the page form, then back OFF) ------


def test_writes_toggle_ui_on_off(e2e_server, page, setup_app, unlock):
    base = _open_assistant(page, e2e_server, setup_app, unlock)
    toggle = page.locator("#assistant-writes-toggle")
    expect(toggle).not_to_be_checked()
    expect(page.get_by_text("off — read-only chat")).to_be_visible()
    # onchange="this.form.submit()" posts /assistant/writes-toggle and redirects.
    page.check("#assistant-writes-toggle")
    expect(toggle).to_be_checked()
    expect(page.get_by_text("on — writes ask for your Allow")).to_be_visible()
    expect(page.get_by_text("Assistant writes enabled")).to_be_visible()
    page.uncheck("#assistant-writes-toggle")
    expect(toggle).not_to_be_checked()
    expect(page.get_by_text("off — read-only chat")).to_be_visible()
    state = _get_fetch(page, base + "/assistant/state")
    assert state["status"] == 200
    assert state["json"]["writes_enabled"] is False


# 2/3. Confirm / cancel with no pending action (fabricated id; see docstring) -


def test_action_confirm_without_pending_graceful(e2e_server, page, setup_app, unlock):
    base = _open_assistant(page, e2e_server, setup_app, unlock)
    result = _post_fetch(
        page,
        "/assistant/action/confirm",
        {"action_id": "e2e-no-such-action", "widget": "1", "password": "unused"},
    )
    assert result["status"] == 200
    body = result["json"]
    assert body["ok"] is False
    assert "No pending assistant action" in body["error"]
    assert body["pending_action"] is None
    expect(page.locator("#assistant-pending-action")).to_have_count(0)
    state = _get_fetch(page, base + "/assistant/state")
    assert state["json"]["pending_action"] is None


def test_action_cancel_without_pending_clears_state(e2e_server, page, setup_app, unlock):
    base = _open_assistant(page, e2e_server, setup_app, unlock)
    _ask_via_session(page, base, "Who owes money?")
    before = _get_fetch(page, base + "/assistant/state")["json"]["history"]
    assert len(before) >= 2
    result = _post_fetch(
        page,
        "/assistant/action/cancel",
        {"action_id": "e2e-no-such-action", "widget": "1"},
    )
    assert result["status"] == 200
    body = result["json"]
    assert body["ok"] is True
    assert body["answer"] == "No pending action to cancel."
    assert body["pending_action"] is None
    expect(page.locator("#assistant-pending-action")).to_have_count(0)
    after = _get_fetch(page, base + "/assistant/state")["json"]
    assert after["pending_action"] is None
    # Nothing pending: cancel appends no history entry and clears nothing else.
    assert len(after["history"]) == len(before)


# 4. Feedback via the thumbs-up UI, persisted in session state ----------------


def test_feedback_thumbs_up_persisted(e2e_server, page, setup_app, unlock):
    base = _open_assistant(page, e2e_server, setup_app, unlock)
    _ask_via_session(page, base, "Who owes money?")
    page.goto(base + "/assistant")
    expect(page.locator("#assistant-messages .msg-row.assistant").last).to_be_visible()
    page.locator('#assistant-messages button[aria-label="Thumbs up"]').first.click()
    expect(page.locator("#assistant-messages").get_by_text("Feedback saved")).to_be_visible()
    state = _get_fetch(page, base + "/assistant/state")["json"]
    rated = [m for m in state["history"] if m.get("role") == "assistant" and m.get("feedback")]
    assert rated, state["history"]
    assert rated[-1]["feedback"]["rating"] == 1


# 5. Clear chat via UI empties the thread -------------------------------------


def test_clear_chat_ui_empties_thread(e2e_server, page, setup_app, unlock):
    base = _open_assistant(page, e2e_server, setup_app, unlock)
    _ask_via_session(page, base, "Who owes money?")
    page.goto(base + "/assistant")
    expect(page.locator("#assistant-messages .msg-row.assistant").last).to_be_visible()
    page.get_by_role("button", name="Clear chat").click()
    expect(page.locator("#assistant-messages").get_by_text("No messages yet")).to_be_visible()
    expect(page.locator("#assistant-messages .msg-row.assistant")).to_have_count(0)
    state = _get_fetch(page, base + "/assistant/state")["json"]
    assert state["history"] == []
    assert state["pending_action"] is None


# 6. Training sources: section on /assistant + JSON endpoint ------------------


def test_training_sources_section_and_json(e2e_server, page, setup_app, unlock):
    base = _open_assistant(page, e2e_server, setup_app, unlock)
    panel = page.locator("#assistant-training")
    panel.scroll_into_view_if_needed()
    expect(panel.get_by_text("Training / Datasets")).to_be_visible()
    expect(panel.get_by_text("Data sources", exact=True)).to_be_visible()
    expect(page.locator("#train-backend")).to_be_visible()
    expect(page.locator("#train-estimate-btn")).to_be_visible()
    result = _get_fetch(page, base + "/assistant/training/sources")
    assert result["status"] == 200
    body = result["json"]
    assert body["ok"] is True
    sources = body["training_sources"]
    assert isinstance(sources, list)
    checkboxes = page.locator('input[name="train-source"]')
    assert checkboxes.count() == len(sources)
    if sources:
        expect(checkboxes.first).to_be_visible()
        assert {"id", "label", "kind", "rows", "bytes", "exists"} <= set(sources[0])
    else:
        expect(panel.get_by_text("No data sources found.")).to_be_visible()
    assert isinstance(body["training_runs"], list)
    assert isinstance(body["training_datasets"], list)


# 7. Training estimate via UI button; start with no sources is graceful -------


def test_training_estimate_ui_and_start_no_sources(e2e_server, page, setup_app, unlock):
    _open_assistant(page, e2e_server, setup_app, unlock)
    page.locator("#train-estimate-btn").scroll_into_view_if_needed()
    page.locator("#train-estimate-btn").click()
    result_box = page.locator("#train-result")
    expect(result_box).to_contain_text("Estimate:")
    expect(result_box).to_contain_text("min")
    # Start with an explicit empty selection: no training subprocess may run.
    started = _post_fetch(
        page,
        "/assistant/training/start",
        {"backend": "sklearn", "model": "SmolLM2-360M-Instruct", "sources": ""},
    )
    assert started["status"] == 200
    assert started["json"]["ok"] is False
    assert started["json"]["error"] == "no_sources"


# 8. Smart status: Settings panel fields + JSON endpoint ----------------------


def test_smart_status_settings_and_json(e2e_server, page, setup_app, unlock):
    base = _open_settings_general(page, e2e_server, setup_app, unlock)
    expect(page.get_by_text("Smart enabled")).to_be_visible()
    expect(page.get_by_text("OFF (default)")).to_be_visible()
    expect(page.get_by_text("Active model")).to_be_visible()
    expect(page.get_by_text("Eval gate").first).to_be_visible()
    result = _get_fetch(page, base + "/assistant/smart/status")
    assert result["status"] == 200
    body = result["json"]
    assert body["ok"] is True
    assert body["smart_enabled"] is False
    assert body["active_model"] == ""  # seeded default: blank = deterministic
    assert body["policy_audit_enabled"] is True
    assert body["memory_enabled"] is True
    assert body["eval_gate_enabled"] is True
    catalog_ids = [m["id"] for m in body["catalog"]]
    assert "deterministic-core" in catalog_ids
    assert isinstance(body["playbooks"], list)
    assert len(body["playbooks"]) >= 4  # built-in deterministic playbooks


# 9. Playbooks: assistant section expands; JSON endpoint lists built-ins ------


def test_playbooks_section_and_json(e2e_server, page, setup_app, unlock):
    base = _open_assistant(page, e2e_server, setup_app, unlock)
    result = _get_fetch(page, base + "/assistant/playbooks")
    assert result["status"] == 200
    body = result["json"]
    assert body["ok"] is True
    playbooks = body["playbooks"]
    assert body["count"] == len(playbooks) >= 4
    assert {p["id"] for p in playbooks} >= {"record_payment", "walkin_sale"}
    summary = page.locator("summary").filter(has_text="Playbooks").first
    summary.scroll_into_view_if_needed()
    expect(summary).to_be_visible()
    summary.click()
    first_title = playbooks[0]["title"]
    expect(page.get_by_text(first_title).first).to_be_visible()


# 10. Policy audit: an ask logs a decision; JSON + Settings section show it ---


def test_policy_audit_json_and_settings_section(e2e_server, page, setup_app, unlock):
    base = _open_assistant(page, e2e_server, setup_app, unlock)
    _ask_via_session(page, base, "Who owes money?")
    result = _get_fetch(page, base + "/assistant/policy/audit?limit=5")
    assert result["status"] == 200
    body = result["json"]
    assert body["ok"] is True
    items = body["items"]
    assert len(items) >= 1  # chat() logs the evaluated policy decision
    assert "effect" in items[0] and "intent" in items[0]
    page.goto(base + "/settings?tab=general")
    entry = page.get_by_text("Recent policy audit").first
    entry.scroll_into_view_if_needed()
    expect(entry).to_be_visible()


# 11. Policy effective (JSON) + validate via Settings UI; invalid via fetch ---


def test_policy_effective_and_validate_ui_and_invalid_fetch(e2e_server, page, setup_app, unlock):
    base = _open_settings_general(page, e2e_server, setup_app, unlock)
    effective = _get_fetch(page, base + "/assistant/policy/effective")
    assert effective["status"] == 200
    eff = effective["json"]
    assert eff["ok"] is True
    assert eff["count"] > 0
    assert eff["rules"]
    assert all(r["effect"] in {"allow", "ask", "deny"} for r in eff["rules"])

    summary = page.locator("summary").filter(has_text="Policy rules editor / preview").first
    summary.scroll_into_view_if_needed()
    summary.click()
    page.locator("#sm-policy-json").fill("[]")
    page.locator("#sm-policy-validate").click()
    expect(page.locator("#sm-policy-preview")).to_contain_text('"ok": true')

    invalid = _post_fetch(
        page,
        "/assistant/policy/validate",
        {"assistant_action_policy_json": '[{"effect": "bogus"}]', "assistant_property_rules": ""},
    )
    assert invalid["status"] == 200
    assert invalid["json"]["ok"] is False
    assert any("invalid effect" in e for e in invalid["json"]["errors"])


# 12. Models catalog: Settings table + JSON (default catalog offline) --------


def test_models_catalog_settings_and_json(e2e_server, page, setup_app, unlock):
    base = _open_settings_general(page, e2e_server, setup_app, unlock)
    expect(page.get_by_text("Deterministic Core").first).to_be_visible()
    expect(page.get_by_text("Model jobs JSON")).to_be_visible()
    result = _get_fetch(page, base + "/assistant/models/catalog")
    assert result["status"] == 200
    body = result["json"]
    assert body["ok"] is True
    ids = {m["id"] for m in body["catalog"]}
    assert {"deterministic-core", "smollm2-360m-instruct-q4_k_m", "functiongemma"} <= ids
    assert isinstance(body["jobs"], list)


# 13. Models select via Settings UI changes the active-model setting ---------


def test_models_select_deterministic_via_settings_ui(e2e_server, page, setup_app, unlock):
    base = _open_settings_general(page, e2e_server, setup_app, unlock)
    select_btn = page.locator(
        'form[action="/assistant/models/select"]:has(input[name="model_id"][value="deterministic-core"]) button'
    ).first
    select_btn.scroll_into_view_if_needed()
    select_btn.click()
    expect(page.locator("#sm-model-status")).to_contain_text("Active model set to deterministic-core")
    status = page.request.get(base + "/assistant/smart/status", headers={"Accept": "application/json"})
    assert status.status == 200
    assert status.json()["active_model"] == "deterministic-core"


# 14a. Models eval via fetch (deterministic offline checks) -------------------


def test_models_eval_fetch(e2e_server, page, setup_app, unlock):
    _open_assistant(page, e2e_server, setup_app, unlock)
    result = _post_fetch(page, "/assistant/models/eval", {"model_id": "deterministic-core"})
    assert result["status"] == 200
    body = result["json"]
    assert body["ok"] is True
    ev = body["eval"]
    assert ev["model_id"] == "deterministic-core"
    assert isinstance(ev["passed"], bool)
    assert ev["metrics"]["checks_total"] == len(ev["checks"]) >= 1
    assert ev["metrics"]["checks_passed"] >= 0


# 14b. Models rollback via fetch ----------------------------------------------


def test_models_rollback_fetch(e2e_server, page, setup_app, unlock):
    base = _open_assistant(page, e2e_server, setup_app, unlock)
    result = _post_fetch(page, "/assistant/models/rollback", {})
    assert result["status"] == 200
    body = result["json"]
    assert body["ok"] is True
    # Fresh DB: previous defaults to deterministic-core, current is blank.
    assert body["model_id"] == "deterministic-core"
    status = _get_fetch(page, base + "/assistant/smart/status")
    assert status["json"]["active_model"] == "deterministic-core"


# 14c. Models upsert via fetch -------------------------------------------------


def test_models_upsert_fetch(e2e_server, page, setup_app, unlock):
    _open_assistant(page, e2e_server, setup_app, unlock)
    result = _post_fetch(
        page,
        "/assistant/models/upsert",
        {"id": "e2e-upsert-model", "name": "E2E Upsert Model", "provider": "local_gguf"},
    )
    assert result["status"] == 200
    body = result["json"]
    assert body["ok"] is True
    assert body["model_id"] == "e2e-upsert-model"
    assert "e2e-upsert-model" in {m["id"] for m in body["catalog"]}
    missing = _post_fetch(page, "/assistant/models/upsert", {"name": "No ID"})
    assert missing["status"] == 200
    assert missing["json"]["ok"] is False
    assert missing["json"]["error"] == "model_id_required"


# 14d. Models verify via fetch -------------------------------------------------


def test_models_verify_fetch(e2e_server, page, setup_app, unlock):
    _open_assistant(page, e2e_server, setup_app, unlock)
    upsert = _post_fetch(page, "/assistant/models/upsert", {"id": "e2e-verify-model", "name": "E2E Verify"})
    assert upsert["json"]["ok"] is True
    result = _post_fetch(page, "/assistant/models/verify", {"model_id": "e2e-verify-model"})
    assert result["status"] == 200
    body = result["json"]
    # Registered with no local path: not installed, so it cannot verify.
    assert body["exists"] is False
    assert body["verified"] is False
    assert "not found" in body["message"]
    bogus = _post_fetch(page, "/assistant/models/verify", {"model_id": "e2e-no-such-model"})
    assert bogus["status"] == 200
    assert bogus["json"]["ok"] is False
    assert bogus["json"]["error"] == "model_not_found"


# 14e. Models delete via fetch -------------------------------------------------


def test_models_delete_fetch(e2e_server, page, setup_app, unlock):
    base = _open_assistant(page, e2e_server, setup_app, unlock)
    upsert = _post_fetch(page, "/assistant/models/upsert", {"id": "e2e-delete-model", "name": "E2E Delete"})
    assert upsert["json"]["ok"] is True
    result = _post_fetch(page, "/assistant/models/delete", {"model_id": "e2e-delete-model"})
    assert result["status"] == 200
    assert result["json"]["ok"] is True
    assert result["json"]["model_id"] == "e2e-delete-model"
    catalog = _get_fetch(page, base + "/assistant/models/catalog")["json"]["catalog"]
    assert "e2e-delete-model" not in {m["id"] for m in catalog}
    builtin = _post_fetch(page, "/assistant/models/delete", {"model_id": "deterministic-core"})
    assert builtin["status"] == 200
    assert builtin["json"]["ok"] is False
    assert builtin["json"]["error"] == "cannot_delete_builtin_model"
    again = _post_fetch(page, "/assistant/models/delete", {"model_id": "e2e-delete-model"})
    assert again["json"]["ok"] is False
    assert again["json"]["error"] == "model_not_found"


# 14f. Models install via fetch: register-only OK; remote errors stay offline -


def test_models_install_fetch_graceful_and_register(e2e_server, page, setup_app, unlock):
    base = _open_assistant(page, e2e_server, setup_app, unlock)
    # No URL/path: registers in the catalog locally (no download attempted).
    registered = _post_fetch(
        page,
        "/assistant/models/install",
        {"id": "e2e-install-register", "name": "E2E Install Register", "provider": "local_gguf"},
    )
    assert registered["status"] == 200
    assert registered["json"]["ok"] is True
    assert registered["json"]["model_id"] == "e2e-install-register"
    # Disallowed host and missing checksum are rejected before any network use.
    disallowed = _post_fetch(
        page,
        "/assistant/models/install",
        {"id": "e2e-install-remote", "url": "https://example.com/model.gguf", "checksum": "a" * 64},
    )
    assert disallowed["status"] == 200
    assert disallowed["json"]["ok"] is False
    assert disallowed["json"]["error"] == "url_not_allowed"
    no_checksum = _post_fetch(
        page,
        "/assistant/models/install",
        {"id": "e2e-install-remote", "url": "https://huggingface.co/org/model.gguf", "checksum": ""},
    )
    assert no_checksum["json"]["ok"] is False
    assert no_checksum["json"]["error"] == "checksum_required"
    catalog = _get_fetch(page, base + "/assistant/models/catalog")["json"]["catalog"]
    ids = {m["id"] for m in catalog}
    assert "e2e-install-register" in ids
    assert "e2e-install-remote" not in ids


# 15. Models jobs: list renders; bogus detail/mutations are graceful ----------


def test_models_jobs_list_bogus_detail_and_mutations(e2e_server, page, setup_app, unlock):
    base = _open_assistant(page, e2e_server, setup_app, unlock)
    result = _get_fetch(page, base + "/assistant/models/jobs?limit=5")
    assert result["status"] == 200
    body = result["json"]
    assert body["ok"] is True
    assert isinstance(body["jobs"], list)
    detail = _get_fetch(page, base + "/assistant/models/jobs/999999")
    assert detail["status"] == 404
    assert detail["json"] == {"ok": False, "error": "not_found"}
    for action in ("cancel", "fail"):
        mutated = _post_fetch(page, f"/assistant/models/jobs/999999/{action}", {"reason": "e2e bogus"})
        assert mutated["status"] == 200
        assert mutated["json"]["ok"] is False
        assert mutated["json"]["error"] == "job_not_found"


# 15b. Finetune: only graceful rejection paths (no background training) -------


def test_models_finetune_graceful_errors_fetch(e2e_server, page, setup_app, unlock):
    _open_assistant(page, e2e_server, setup_app, unlock)
    unknown = _post_fetch(page, "/assistant/models/finetune", {"model_id": "e2e-no-such-model", "backend": "sklearn"})
    assert unknown["status"] == 200
    assert unknown["json"]["ok"] is False
    assert unknown["json"]["error"] == "model_not_found"
    unsupported = _post_fetch(
        page, "/assistant/models/finetune", {"model_id": "deterministic-core", "backend": "llm_lora"}
    )
    assert unsupported["json"]["ok"] is False
    assert unsupported["json"]["error"] == "backend_not_supported_for_model"
    missing = _post_fetch(page, "/assistant/models/finetune", {"backend": "sklearn"})
    assert missing["json"]["ok"] is False
    assert missing["json"]["error"] == "model_id_required"


# 16. Training datasets: list/detail graceful; build-dataset quality gate ----


def test_training_datasets_list_detail_and_build_dataset(e2e_server, page, setup_app, unlock):
    base = _open_assistant(page, e2e_server, setup_app, unlock)
    panel = page.locator("#assistant-training")
    panel.scroll_into_view_if_needed()
    expect(panel.get_by_text("Sanitized datasets (versioned)")).to_be_visible()

    listing = _get_fetch(page, base + "/assistant/training/datasets?limit=5")
    assert listing["status"] == 200
    assert listing["json"]["ok"] is True
    datasets = listing["json"]["datasets"]
    assert listing["json"]["count"] == len(datasets)
    if datasets:
        expect(panel.get_by_text(datasets[0]["id"]).first).to_be_visible()
    else:
        expect(panel.get_by_text("No sanitized datasets built yet.")).to_be_visible()

    bogus = _get_fetch(page, base + "/assistant/training/datasets/e2e-bogus-dataset")
    assert bogus["status"] == 404
    assert bogus["json"] == {"ok": False, "error": "not_found"}

    # Building reads local repo seed JSONL only and writes under the temp data
    # dir; either it passes the quality gate (ready dataset) or is rejected.
    built = _post_fetch(page, "/assistant/training/build-dataset", {})
    assert built["status"] == 200
    if built["json"]["ok"] is True:
        dataset = built["json"]["dataset"]
        assert dataset["pii_secrets_redacted"] is True
        detail = _get_fetch(page, base + f"/assistant/training/datasets/{dataset['id']}")
        assert detail["status"] == 200
        assert detail["json"]["dataset"]["id"] == dataset["id"]
        after = _get_fetch(page, base + "/assistant/training/datasets?limit=5")["json"]
        assert dataset["id"] in {d["id"] for d in after["datasets"]}
    else:
        assert built["json"]["error"] == "dataset_quality_gate_failed"
        assert built["json"]["quality_issues"]
        after = _get_fetch(page, base + "/assistant/training/datasets?limit=5")["json"]
        assert after["count"] == len(datasets)
