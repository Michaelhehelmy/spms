"""tests/e2e/test_assistant_training_models_e2e.py — training + model-ops E2E.

Extends tests/e2e/test_assistant_deep.py (which covers no-sources estimate/start,
dataset list/detail/bogus-build, catalog/jobs shapes and finetune error paths)
with the positive paths: estimate>0, a bounded training start, dataset built
from real ask interactions, local-only bundle pulls, finetune job creation,
job cancel, and the concurrent-job behaviour. No external network: bundle
pulls only ever fetch from a loopback http.server in this test process.

Findings that shaped these tests (verified in source):
- Training sources are FILE based under PROJECT_ROOT (training.py:25-82,
  _file_info at training.py:110-111), not DB rows. The repo seed files
  (data/assistant_nlu/intents_seed.jsonl etc.) therefore already give rows>0.
  Seeding via assistant feedback would NOT show up here: record_feedback
  writes DATA_DIR/assistant_nlu/feedback.jsonl (assistant/common.py:20-23,
  feedback.py:88) while list_sources reads PROJECT_ROOT/data/... — a path
  mismatch blocker (see test 1). Tests must not append to the tracked repo
  feedback.jsonl either, so no source seeding is attempted.
- sklearn training start (training.py:389-405) runs the trainer
  SYNCHRONOUSLY in the request, the script ignores the selected sources
  (scripts/train_assistant_intent.py:30 loads the fixed DEFAULT_DATA_REL in
  intent_training/train.py:11-17, ~9k rows), writes
  PROJECT_ROOT/models/assistant_intent_sklearn.joblib, and sklearn is not
  even installed in this env (train.py:49 imports it). It also receives a
  --dataset flag the script's argparse does not define (training.py:393-394
  vs train_assistant_intent.py:24-28) whenever a dataset_id is passed.
  There is no SPMS_TRAINER_CMD/trainer override anywhere in src/. Test 2
  therefore uses the llm_lora "prepared" path (prepare script, stdlib only,
  finishes in seconds) and asserts the job/run recording.
- Bundle pull configurability (model_pull.py:142-186): the repo is
  b.repo_url if the active bundle defines one, else the
  `assistant_models_repo` setting. The shipped spms_default bundle.json sets
  repo_url=https://github.com/Michaelhehelmy/spms, so the setting is IGNORED
  for the default bundle (blocker for local mirrors of real bundles). The
  tests use an unknown bundle id (`e2e_local`): discover_bundles() has no
  entry for it, so the setting is consulted. `assistant_models_auto_pull`
  (seeded false by the harness) is flipped true in the same snippet, BEFORE
  any pull call, so no test can ever fetch the GitHub default.
  The e2e server subprocess has neither PYTEST_CURRENT_TEST nor
  SPMS_DISABLE_MODEL_PULL in its env (model_pull.py:134-152), so pulls really
  execute against the loopback server.
- pull-bundle-job has no concurrency guard (model_ops.py:722-770 create_job
  unconditionally), and the background thread overwrites a cancelled job's
  status on completion (model_ops.py:749-767). Tests 8/9 assert the real
  behaviour inside the slow-server window.
- Dataset detail returns only the manifest (ui/web/routes/assistant.py:
  2074-2090); there is no sample-rows endpoint. Test 4 asserts sample rows
  from the generated JSONL file under the server's temp data dir.
- Model-pull manifest-fetch failure returns a summary with failed=[]
  (model_pull.py:182-186), which start_bundle_pull_job maps to "success"
  (model_ops.py:754). Test 6 asserts the deterministic file-404 -> failed
  path instead of a server-down path.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]
FAKE_MODEL_BYTES = b"e2e-fake-gguf-bytes\n"
FAKE_MODEL_SHA256 = hashlib.sha256(FAKE_MODEL_BYTES).hexdigest()
TERMINAL_JOB_STATUSES = {"success", "failed", "cancelled", "canceled", "skipped"}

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


def _open_assistant(page, e2e_server, setup_app, unlock) -> str:
    base = e2e_server.base_url
    setup_app("E2E Property")
    unlock()
    page.goto(base + "/assistant")
    expect(page.get_by_role("heading", name="Manager Assistant")).to_be_visible()
    return base


def _get_fetch(page, url: str) -> dict:
    result = page.evaluate(_GET_JS, url)
    assert isinstance(result["json"], dict), result
    return result


def _post_fetch(page, url: str, fields: dict | None = None) -> dict:
    result = page.evaluate(_POST_JS, [url, fields or {}])
    assert result["status"] < 500, result
    assert isinstance(result["json"], dict), result
    return result


def _ask(page, base: str, message: str) -> dict:
    csrf = page.locator("#csrf-global").input_value()
    resp = page.request.post(
        base + "/assistant/ask",
        form={"message": message, "csrf": csrf},
        headers={"Accept": "application/json"},
    )
    assert resp.status == 200, resp.text()
    body = resp.json()
    assert body.get("ok") is True, body
    return body


def _set_settings(e2e_server, settings: dict[str, str]) -> None:
    """Set settings in the server DB via a services subprocess snippet."""
    lines = ["from app_core import services"]
    for key, value in settings.items():
        lines.append(f"services.set_setting({key!r}, {value!r})")
    env = {
        **os.environ,
        "PM_DATA_DIR": str(e2e_server.data_dir),
        "PYTHONPATH": f"{ROOT / 'src'}{os.pathsep}{ROOT}",
    }
    env.pop("PYTEST_CURRENT_TEST", None)
    subprocess.run(
        [sys.executable, "-c", "\n".join(lines) + "\n"],
        check=True,
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _poll_job(page, base: str, job_id: int, timeout_s: float = 20.0) -> dict:
    """Poll GET /assistant/models/jobs/<id> (250ms steps) until terminal/timeout."""
    deadline = time.monotonic() + timeout_s
    last: dict = {}
    while time.monotonic() < deadline:
        result = _get_fetch(page, f"{base}/assistant/models/jobs/{job_id}")
        assert result["status"] == 200, result
        last = result["json"]["job"]
        if str(last.get("status") or "").lower() in TERMINAL_JOB_STATUSES:
            return last
        page.wait_for_timeout(250)
    return last


class _LocalBundleServer:
    """Loopback-only bundle repo: /raw/main/manifest.json + one model file.

    model_pull builds URLs as f"{repo}/raw/main/{MANIFEST_NAME}" and
    f"{repo}/raw/main/{rel}" (model_pull.py:181,217), so the handler maps
    exactly those paths. `delay_s` sleeps before the manifest response
    (slow path for cancel/concurrency); `file_status` can force file 404s.
    """

    def __init__(self) -> None:
        self.model_name = "e2e-model.gguf"
        self.delay_s = 0.0
        self.file_status = 200
        self.request_paths: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):  # keep test output quiet
                pass

            def do_GET(self):  # noqa: N802 - http.server API name
                outer.request_paths.append(self.path)
                httpd = self.server
                if self.path == "/raw/main/manifest.json":
                    if httpd.delay_s:
                        time.sleep(httpd.delay_s)
                    manifest = {
                        "bundle_id": "e2e_local",
                        "models": {"gguf": {"path": httpd.model_name}},
                        "files": [
                            {"path": httpd.model_name, "sha256": FAKE_MODEL_SHA256},
                        ],
                    }
                    body = json.dumps(manifest).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path == f"/raw/main/{httpd.model_name}":
                    if httpd.file_status != 200:
                        self.send_response(httpd.file_status)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(FAKE_MODEL_BYTES)))
                    self.end_headers()
                    self.wfile.write(FAKE_MODEL_BYTES)
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        # Mutable knobs read by the handler on the server object.
        self.httpd.delay_s = 0.0
        self.httpd.model_name = self.model_name
        self.httpd.file_status = 200
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def repo_url(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def start(self) -> "_LocalBundleServer":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def set_delay(self, seconds: float) -> None:
        self.httpd.delay_s = seconds

    def set_file_mode(self, *, model_name: str | None = None, file_status: int = 200) -> None:
        if model_name:
            self.httpd.model_name = model_name
            self.model_name = model_name
        self.httpd.file_status = file_status


def _configure_local_bundle(e2e_server, repo_url: str) -> None:
    """Point model_pull at the loopback repo BEFORE any pull call (one snippet).

    Unknown bundle id `e2e_local` so assistant_models_repo is consulted
    (model_pull.py:167-178); auto_pull must be true or pull returns early
    (model_pull.py:161-163). Never call a pull endpoint without this first.
    """
    _set_settings(
        e2e_server,
        {
            "assistant_active_bundle": "e2e_local",
            "assistant_models_repo": repo_url,
            "assistant_models_auto_pull": "true",
        },
    )


# 1. Training sources have rows; estimate with sources reports them -----------
def test_training_sources_counts_and_estimate_with_sources(e2e_server, page, setup_app, unlock):
    # No DB seeding: sources are repo files (training.py:25-82,110-111) and the
    # feedback writer targets a different path (assistant/common.py:20-23).
    # Repo seeds guarantee rows>0; appending to tracked feedback.jsonl is avoided.
    base = _open_assistant(page, e2e_server, setup_app, unlock)
    result = _get_fetch(page, base + "/assistant/training/sources")
    assert result["status"] == 200
    body = result["json"]
    assert body["ok"] is True
    sources = {s["id"]: s for s in body["training_sources"]}
    assert sources["spms_intent_seed"]["rows"] > 0, sources["spms_intent_seed"]
    assert sources["spms_feedback"]["rows"] > 0, sources["spms_feedback"]
    assert sources["spms_intent_seed"]["exists"] is True

    est = _post_fetch(
        page,
        "/assistant/training/estimate",
        {"backend": "sklearn", "model": "SmolLM2-360M-Instruct", "sources": "spms_intent_seed,spms_feedback"},
    )
    assert est["status"] == 200
    est_body = est["json"]
    assert est_body["ok"] is True
    expected_rows = sources["spms_intent_seed"]["rows"] + sources["spms_feedback"]["rows"]
    assert est_body["total_rows"] == expected_rows > 0
    assert est_body["total_bytes"] > 0
    assert est_body["estimate_seconds"] > 0
    assert est_body["feasible_on_device"] is True  # sklearn branch, training.py:268-273
    assert len(est_body["fingerprint"]) == 64

    bogus = _post_fetch(
        page,
        "/assistant/training/estimate",
        {"backend": "sklearn", "sources": "e2e-bogus-source"},
    )
    assert bogus["json"]["ok"] is True
    assert bogus["json"]["total_rows"] == 0


# 2. Training start (llm_lora prepared path) registers run + train job ---------
def test_training_start_llm_lora_prepared_registers_job(e2e_server, page, setup_app, unlock):
    # sklearn start cannot complete bounded in E2E: synchronous full-dataset
    # trainer in-request (training.py:389-405), ignores source selection
    # (scripts/train_assistant_intent.py:30), sklearn missing (train.py:49),
    # and --dataset is not a script arg (training.py:393-394). The llm_lora
    # branch only runs prepare_assistant_dataset.py (stdlib, seconds) and
    # records status "prepared" (training.py:406-426).
    base = _open_assistant(page, e2e_server, setup_app, unlock)
    started = _post_fetch(
        page,
        "/assistant/training/start",
        {
            "backend": "llm_lora",
            "model": "SmolLM2-360M-Instruct",
            "sources": "curated_feedback_bootstrap",
        },
    )
    assert started["status"] == 200
    body = started["json"]
    run = body["run"]
    assert run["status"] in {"prepared", "failed"}
    assert body["ok"] is (run["status"] == "prepared")
    job_id = run["job_id"]
    assert isinstance(job_id, int)

    detail = _get_fetch(page, f"{base}/assistant/models/jobs/{job_id}")
    assert detail["status"] == 200
    job = detail["json"]["job"]
    assert job["job_type"] == "train"
    assert job["status"] == run["status"]

    sources = _get_fetch(page, base + "/assistant/training/sources")["json"]
    run_ids = {r.get("id") for r in sources["training_runs"]}
    assert run["id"] in run_ids


# 3. Build dataset from ask interactions: listed with interaction counts -------
def test_build_dataset_from_interactions_listed(e2e_server, page, setup_app, unlock):
    base = _open_assistant(page, e2e_server, setup_app, unlock)
    # Each ask records a sanitized interaction (assistant.py:802-816 ->
    # training_data_share.record_sanitized_interaction), which the dataset
    # builder includes as assistant_interactions (training_data_share.py:208,260).
    _ask(page, base, "Who owes money?")
    _ask(page, base, "show occupancy for last month")

    built = _post_fetch(page, "/assistant/training/build-dataset", {})
    assert built["status"] == 200
    assert built["json"]["ok"] is True, built["json"]
    dataset = built["json"]["dataset"]
    assert dataset["status"] == "ready"
    assert dataset["record_count"] >= 1
    assert dataset["counts"]["assistant_interactions"] >= 2

    listing = _get_fetch(page, base + "/assistant/training/datasets?limit=5")
    assert listing["status"] == 200
    assert listing["json"]["ok"] is True
    assert listing["json"]["count"] == len(listing["json"]["datasets"])
    assert dataset["id"] in {d["id"] for d in listing["json"]["datasets"]}


# 4. Dataset detail manifest + sample rows in the generated JSONL -------------
def test_dataset_detail_manifest_and_sample_rows_file(e2e_server, page, setup_app, unlock):
    # Detail endpoint returns the manifest only (assistant.py:2074-2090) — no
    # sample-rows API. Sample rows are asserted from the JSONL the builder
    # wrote under the server data dir (training.py:635-671).
    base = _open_assistant(page, e2e_server, setup_app, unlock)
    marker = "e2e-dataset-marker-9c41 show occupancy for last month"
    _ask(page, base, marker)

    built = _post_fetch(page, "/assistant/training/build-dataset", {})
    assert built["json"]["ok"] is True, built["json"]
    dataset = built["json"]["dataset"]

    detail = _get_fetch(page, base + f"/assistant/training/datasets/{dataset['id']}")
    assert detail["status"] == 200
    ds = detail["json"]["dataset"]
    assert ds["id"] == dataset["id"]
    assert ds["status"] == "ready"
    assert ds["record_count"] >= 1
    assert len(ds["sha256"]) == 64
    assert ds["counts"]["assistant_interactions"] >= 1

    candidates = [
        Path(ds["path"]),
        e2e_server.data_dir / "datasets" / "processed" / f"{ds['id']}.jsonl",
    ]
    jsonl_path = next((p for p in candidates if p.exists()), candidates[-1])
    assert jsonl_path.exists(), candidates
    text = jsonl_path.read_text(encoding="utf-8", errors="ignore")
    assert marker in text
    assert '"_dataset_kind": "assistant_interaction"' in text


# 5. Pull-bundle (sync) against a loopback repo only ---------------------------
def test_pull_bundle_sync_local_server_downloads(e2e_server, page, setup_app, unlock):
    base = _open_assistant(page, e2e_server, setup_app, unlock)
    bundle = _LocalBundleServer().start()
    try:
        _configure_local_bundle(e2e_server, bundle.repo_url)
        result = _post_fetch(page, "/assistant/models/pull-bundle", {})
        assert result["status"] == 200
        body = result["json"]
        assert body["ok"] is True
        assert body["bundle_id"] == "e2e_local"
        pull = body["result"]
        # Server subprocess env has no PYTEST_CURRENT_TEST (model_pull.py:144),
        # so this is a real fetch — from loopback only.
        assert pull.get("skipped_reason") in (None, "")
        assert pull["repo"] == bundle.repo_url
        assert pull["downloaded"] == ["e2e-model.gguf"]
        assert pull["failed"] == []
        assert pull["applied"] is True
        assert "/raw/main/manifest.json" in bundle.request_paths
        assert "/raw/main/e2e-model.gguf" in bundle.request_paths
        assert all(p.startswith("/raw/main/") for p in bundle.request_paths)

        dest = e2e_server.data_dir / "assistant_models" / "e2e_local" / "e2e-model.gguf"
        assert dest.read_bytes() == FAKE_MODEL_BYTES
    finally:
        bundle.stop()


# 6. Pull-bundle-job: local completion, then graceful file-failure job ---------
def test_pull_bundle_job_local_completion_and_file_failure(e2e_server, page, setup_app, unlock):
    base = _open_assistant(page, e2e_server, setup_app, unlock)
    bundle = _LocalBundleServer().start()
    try:
        _configure_local_bundle(e2e_server, bundle.repo_url)
        started = _post_fetch(page, "/assistant/models/pull-bundle-job", {})
        assert started["status"] == 200
        assert started["json"]["ok"] is True
        job = _poll_job(page, base, int(started["json"]["job_id"]))
        assert job["job_type"] == "model_pull"
        # Manifest-fetch failure would map to "success" with failed=[]
        # (model_pull.py:182-186 + model_ops.py:754); here the fetch succeeds.
        assert job["status"] == "success", job
        assert job["metrics_json"]["downloaded"] == ["e2e-model.gguf"]

        # File 404 under a fresh filename -> failed=[rel] -> job "failed"
        # (model_pull.py:232-234, model_ops.py:755-758). A fresh name avoids
        # the up-to-date skip for the already-downloaded file (model_pull.py:219).
        bundle.set_file_mode(model_name="e2e-model-b.gguf", file_status=404)
        started2 = _post_fetch(page, "/assistant/models/pull-bundle-job", {})
        assert started2["json"]["ok"] is True
        job2 = _poll_job(page, base, int(started2["json"]["job_id"]))
        assert job2["status"] == "failed", job2
        assert "e2e-model-b.gguf" in (job2["metrics_json"].get("failed") or [])
    finally:
        bundle.stop()


# 7. Finetune with a built dataset creates a finetune job ----------------------
def test_finetune_with_built_dataset_creates_job(e2e_server, page, setup_app, unlock):
    # start_finetune_job's background thread calls start_training, which runs
    # scripts/train_assistant_intent.py --dataset <built dataset>. sklearn is
    # an OPTIONAL extra (pyproject `ml`), absent from the runtime/E2E CI
    # venvs, so the trainer exits non-zero there (rc=1 ImportError); with ML
    # deps installed it can succeed. Job creation is synchronous and asserted
    # strictly; the terminal state is asserted per environment.
    base = _open_assistant(page, e2e_server, setup_app, unlock)
    _ask(page, base, "Who owes money?")
    built = _post_fetch(page, "/assistant/training/build-dataset", {})
    assert built["json"]["ok"] is True, built["json"]
    dataset_id = built["json"]["dataset"]["id"]

    started = _post_fetch(
        page,
        "/assistant/models/finetune",
        {"model_id": "deterministic-core", "backend": "sklearn", "dataset_id": dataset_id},
    )
    assert started["status"] == 200
    body = started["json"]
    assert body["ok"] is True, body
    job_id = int(body["job_id"])

    jobs = _get_fetch(page, base + "/assistant/models/jobs?limit=10")["json"]["jobs"]
    created = [j for j in jobs if j["id"] == job_id]
    assert created, jobs
    assert created[0]["job_type"] == "finetune"
    assert created[0]["model_id"] == "deterministic-core"
    assert created[0]["config_json"]["dataset_id"] == dataset_id

    job = _poll_job(page, base, job_id)
    assert job["status"] in TERMINAL_JOB_STATUSES | {"queued", "running"}, job
    if job["status"] == "failed":
        # Trainer failed gracefully (e.g. optional sklearn extra missing):
        # a non-zero returncode must be recorded, never a false success.
        assert job["metrics_json"].get("returncode") not in (0, None), job


# 8. Cancel a slow pull-bundle job inside the delay window ---------------------
def test_job_cancel_slow_pull_bundle_job(e2e_server, page, setup_app, unlock):
    # Slow manifest (6s < model_pull fetch timeout 15) keeps the background
    # thread in-flight; cancel_job accepts running jobs (model_ops.py:892-904).
    # The thread later overwrites status unconditionally (model_ops.py:749-767),
    # so the cancelled assertions run immediately, inside the delay window.
    base = _open_assistant(page, e2e_server, setup_app, unlock)
    bundle = _LocalBundleServer().start()
    try:
        bundle.set_delay(6.0)
        _configure_local_bundle(e2e_server, bundle.repo_url)
        started = _post_fetch(page, "/assistant/models/pull-bundle-job", {})
        assert started["json"]["ok"] is True
        job_id = int(started["json"]["job_id"])

        cancelled = _post_fetch(page, f"/assistant/models/jobs/{job_id}/cancel", {"reason": "e2e cancel"})
        assert cancelled["status"] == 200
        assert cancelled["json"]["ok"] is True, cancelled["json"]
        assert cancelled["json"]["job"]["status"] == "cancelled"

        detail = _get_fetch(page, f"{base}/assistant/models/jobs/{job_id}")
        assert detail["json"]["job"]["status"] == "cancelled"

        again = _post_fetch(page, f"/assistant/models/jobs/{job_id}/cancel", {"reason": "e2e again"})
        assert again["json"]["ok"] is False
        assert again["json"]["error"] == "job_not_cancellable"
    finally:
        bundle.stop()


# 9. Concurrent pull jobs: no guard — both accepted (real behaviour) -----------
def test_concurrent_pull_bundle_jobs_both_accepted(e2e_server, page, setup_app, unlock):
    # start_bundle_pull_job/create_job have no in-flight check
    # (model_ops.py:722-770, 776-811): a second concurrent job is NOT
    # rejected or queued behind the first. Asserted as-is under a slow server.
    base = _open_assistant(page, e2e_server, setup_app, unlock)
    bundle = _LocalBundleServer().start()
    try:
        bundle.set_delay(6.0)
        _configure_local_bundle(e2e_server, bundle.repo_url)
        first = _post_fetch(page, "/assistant/models/pull-bundle-job", {})
        second = _post_fetch(page, "/assistant/models/pull-bundle-job", {})
        assert first["json"]["ok"] is True
        assert second["json"]["ok"] is True
        id1, id2 = int(first["json"]["job_id"]), int(second["json"]["job_id"])
        assert id1 != id2

        jobs = _get_fetch(page, base + "/assistant/models/jobs?limit=10")["json"]["jobs"]
        by_id = {j["id"]: j for j in jobs}
        assert id1 in by_id and id2 in by_id
        for jid in (id1, id2):
            assert by_id[jid]["job_type"] == "model_pull"
            assert by_id[jid]["status"] in {"queued", "running"}
    finally:
        bundle.stop()
