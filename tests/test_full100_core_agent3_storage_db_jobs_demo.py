from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from app_core import db, jobs, storage
from app_core.demo import reset_demo_db


def test_storage_s3_get_bytes_error_code_access_exception(monkeypatch):
    monkeypatch.setattr(storage.R2StorageBackend, "_validate_config", lambda self: None)
    store = storage.R2StorageBackend(bucket="b")

    class BadErr(Exception):
        @property
        def response(self):
            raise RuntimeError("boom")

    class FakeS3:
        def get_object(self, Bucket, Key):
            raise BadErr("other")

    monkeypatch.setattr(store, "_s3", lambda: FakeS3())
    with pytest.raises(BadErr):
        store.get_bytes("x.txt")


def test_db_fresh_schema_migration_failure_rolls_back_and_retries(tmp_path, monkeypatch):
    # A scaffold failure on a fresh DB must surface, not commit a partial schema
    # with an advanced user_version; a retry afterwards must succeed.
    db_path = tmp_path / "fresh.db"
    monkeypatch.setattr(db, "DB_PATH", db_path)
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    monkeypatch.setattr(db, "_conn", None)

    real_step = db._migrate_to_28
    monkeypatch.setattr(db, "_migrate_to_28", lambda conn: (_ for _ in ()).throw(RuntimeError("mig fail")))
    with pytest.raises(RuntimeError, match="mig fail"):
        db.migrate()
    with db.connect() as conn:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == 0

    # Retry with the real step succeeds from scratch.
    monkeypatch.setattr(db, "_migrate_to_28", real_step)
    assert db.migrate() == "created"
    with db.connect() as conn:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == db.SCHEMA_VERSION


def test_jobs_enqueue_idempotency_race_returns_existing(tmp_path, monkeypatch):
    # covers 373
    import sqlite3
    db_file = tmp_path / "jobs.sqlite3"
    conn = sqlite3.connect(str(db_file), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS saas_jobs (
        id TEXT PRIMARY KEY,
        job_type TEXT,
        payload_json TEXT,
        tenant_id TEXT,
        idempotency_key TEXT,
        status TEXT,
        attempts INTEGER DEFAULT 0,
        max_attempts INTEGER DEFAULT 3,
        last_error TEXT,
        result_json TEXT,
        created_at TEXT,
        updated_at TEXT,
        started_at TEXT,
        finished_at TEXT
    );
    """)
    conn.commit()
    store = jobs.SQLiteJobQueue(conn_provider=lambda: conn)

    existing = store.enqueue("sync", {"a": 1}, idempotency_key="k1")
    assert existing.idempotency_key == "k1"

    real_get = store._get_by_idempotency
    # force insert to raise but return existing on lookup
    real_execute = conn.execute
    class ProxyConn:
        def execute(self, sql, params=()):
            if isinstance(sql, str) and "INSERT INTO saas_jobs" in sql:
                raise RuntimeError("race")
            return real_execute(sql, params)
        def commit(self):
            return conn.commit()
        @property
        def in_transaction(self):
            return conn.in_transaction
    monkeypatch.setattr(store, "_connect", lambda: ProxyConn())
    monkeypatch.setattr(store, "_lock", lambda: __import__("contextlib").nullcontext())
    got = store.enqueue("sync", {"a": 1}, idempotency_key="k1")
    assert got.id == existing.id


def test_reset_demo_db_close_exceptions(tmp_path, monkeypatch):
    # covers 152-153
    seed = tmp_path / "seed.sqlite3"
    # create a valid sqlite seed
    import sqlite3
    c = sqlite3.connect(str(seed))
    c.execute("create table t(x int)")
    c.commit()
    c.close()

    import app_core.db as dbmod
    from app_core import mode

    monkeypatch.setattr(mode, "is_demo", lambda: True)
    monkeypatch.setattr(dbmod, "close", lambda: (_ for _ in ()).throw(RuntimeError("close boom")))
    out = reset_demo_db(seed_db_path=seed)
    assert out is not None


def test_reset_demo_db_import_block_exception(monkeypatch, tmp_path):
    # covers 154-156 outer except
    import sqlite3
    seed = tmp_path / "seed.sqlite3"
    c = sqlite3.connect(str(seed))
    c.execute("create table t(x int)")
    c.commit()
    c.close()

    import sys
    from app_core import mode
    monkeypatch.setattr(mode, "is_demo", lambda: True)
    # force "from . import db as dbmod" to fail
    monkeypatch.setitem(sys.modules, "app_core.db", None)
    try:
        out = reset_demo_db(seed_db_path=seed)
        assert out is not None
    finally:
        pass
