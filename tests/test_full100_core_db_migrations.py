from __future__ import annotations

import sqlite3

import pytest

from app_core import db


class _FakeConn:
    def __init__(self, boom_on=None):
        self.boom_on = boom_on or (lambda sql: False)
    def execute(self, sql, params=()):
        if self.boom_on(sql):
            raise RuntimeError("boom")
        class _R:
            def fetchall(self_inner):
                return []
            def fetchone(self_inner):
                return None
        return _R()
    def executescript(self, sql):
        if self.boom_on(sql):
            raise RuntimeError("boom")
        return None


def test_migrate_17_exception_swallowed():
    # 1512-1513: exception during default role seeding is swallowed
    conn = _FakeConn(boom_on=lambda sql: "INSERT OR IGNORE INTO roles" in sql)
    # should not raise
    db._migrate_to_17(conn)


def test_migrate_26_and_27_exception_branches():
    # 1833-1834: PRAGMA table_info fails -> continue
    conn26 = _FakeConn(boom_on=lambda sql: "PRAGMA table_info" in sql)
    db._migrate_to_26(conn26)

    # 1855-1856: PRAGMA table_info fails -> cols=set(), then alter fails also maybe; should not raise
    conn27 = _FakeConn(boom_on=lambda sql: "PRAGMA table_info" in sql or "ALTER TABLE audit_log" in sql or "CREATE INDEX" in sql)
    db._migrate_to_27(conn27)


def test_init_fresh_db_migration_exception_path(monkeypatch, tmp_path):
    # 1926-1927: exception in additive scaffold migrations is swallowed on fresh db init
    test_db = tmp_path / "fresh.db"
    monkeypatch.setattr(db, "DB_PATH", test_db)
    try:
        db.close()
    except sqlite3.Error:  # closing a test DB must not mask the test result
        pass
    monkeypatch.setattr(db, "_conn", None)

    def boom(conn):
        raise RuntimeError("boom")
    monkeypatch.setattr(db, "_migrate_to_24", boom)

    # initialize fresh db - should still succeed (exception swallowed)
    conn = db.connect()
    row = conn.execute("PRAGMA user_version").fetchone()
    assert row is not None
    db.close()
