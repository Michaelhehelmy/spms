"""Single-writer concurrency proof for the hosted SQLite deployment.

W3 verification workstream (``@pytest.mark.perf``): N threads hammer
``app_core.db.transaction`` on one temp database. The process-wide writer lock
plus ``busy_timeout`` must turn contention into waiting - never lost updates
and never ``database is locked`` errors - and the file must stay intact.
"""

from __future__ import annotations

import threading

import pytest

from app_core import db

WRITERS = 4
WRITES_PER_WRITER = 30


@pytest.mark.perf
def test_concurrent_transactions_do_not_lose_updates(clean_db):
    with db.transaction() as conn:
        conn.execute("CREATE TABLE perf_counter (id INTEGER PRIMARY KEY CHECK (id = 1), value INTEGER NOT NULL)")
        conn.execute("INSERT INTO perf_counter (id, value) VALUES (1, 0)")

    pragmas = db.connect()
    assert pragmas.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    # Contention waits instead of raising "database is locked".
    assert pragmas.execute("PRAGMA busy_timeout").fetchone()[0] >= 5000

    errors: list[str] = []
    barrier = threading.Barrier(WRITERS)

    def writer() -> None:
        try:
            barrier.wait(timeout=30)
            for _ in range(WRITES_PER_WRITER):
                with db.transaction() as conn:
                    conn.execute("UPDATE perf_counter SET value = value + 1 WHERE id = 1")
        except Exception as exc:  # noqa: BLE001 - collected and asserted below
            errors.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=writer, name=f"perf-writer-{i}") for i in range(WRITERS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not any(thread.is_alive() for thread in threads), "a writer thread hung"
    assert errors == [], f"concurrent writes raised: {errors}"
    assert not any("locked" in error.lower() for error in errors)

    total = db.query_one("SELECT value FROM perf_counter WHERE id = 1")[0]
    assert total == WRITERS * WRITES_PER_WRITER, f"lost updates: {total} != {WRITERS * WRITES_PER_WRITER}"

    ok, details = db.integrity_check()
    assert ok, details
