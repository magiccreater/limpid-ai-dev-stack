"""Persistent queue for one research attempt per approved brief."""
from contextlib import closing
import sqlite3
import time

AGENT = "deep-researcher"
MODEL = "private-general"
LEASE_SECONDS = 300

SCHEMA = """
CREATE TABLE IF NOT EXISTS research_runs (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL,
    version INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('queued', 'running', 'succeeded', 'failed')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    lease_until INTEGER,
    report TEXT,
    error TEXT,
    UNIQUE(task_id, version),
    FOREIGN KEY(task_id, version) REFERENCES briefs(task_id, version)
);
CREATE UNIQUE INDEX IF NOT EXISTS active_research_per_task
ON research_runs(task_id) WHERE status IN ('queued', 'running');
"""


def connect(database):
    conn = sqlite3.connect(database)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def expire(conn):
    conn.execute("""
        UPDATE research_runs SET status='failed', lease_until=NULL,
            error='Worker did not finish before the run deadline.'
        WHERE status='running' AND lease_until<=?
    """, (time.time(),))


def claim(database):
    with closing(connect(database)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        expire(conn)
        run = conn.execute("""
            SELECT r.id, b.body, t.title FROM research_runs r
            JOIN briefs b ON b.task_id=r.task_id AND b.version=r.version
            JOIN tasks t ON t.id=r.task_id
            WHERE r.status='queued' ORDER BY r.id LIMIT 1
        """).fetchone()
        if run is not None:
            conn.execute("UPDATE research_runs SET status='running', lease_until=? WHERE id=?",
                         (int(time.time()) + LEASE_SECONDS, run["id"]))
        return run


def finish(database, run_id, *, report=None, error=None):
    with closing(connect(database)) as conn, conn:
        expire(conn)
        conn.execute("""
            UPDATE research_runs SET status=?, report=?, error=?, lease_until=NULL
            WHERE id=? AND status='running'
        """, ("failed" if error else "succeeded", report, error, run_id))
