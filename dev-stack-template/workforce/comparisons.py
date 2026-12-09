"""Persist a single evidence snapshot and the two outcomes for an approved brief."""
from contextlib import closing
import json
import time

import runs

MODELS = (runs.MODEL, "private-reasoner")
SCHEMA = """
CREATE TABLE IF NOT EXISTS comparisons (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL,
    version INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    lease_until INTEGER,
    evidence TEXT,
    error TEXT,
    verdict TEXT,
    reason TEXT,
    UNIQUE (task_id, version),
    FOREIGN KEY (task_id, version) REFERENCES briefs(task_id, version)
);
CREATE TABLE IF NOT EXISTS comparison_candidates (
    comparison_id INTEGER NOT NULL REFERENCES comparisons(id),
    route TEXT NOT NULL,
    model TEXT,
    report TEXT,
    error TEXT,
    PRIMARY KEY (comparison_id, route)
);
"""


def expire(conn):
    conn.execute("""
        UPDATE comparisons SET lease_until=NULL, error='Comparison worker missed its deadline.',
            status=CASE WHEN EXISTS (
                SELECT 1 FROM comparison_candidates r WHERE r.comparison_id=comparisons.id AND r.report IS NOT NULL
            ) THEN 'partial' ELSE 'failed' END
        WHERE status='running' AND lease_until<=?
    """, (time.time(),))


def claim(database):
    with closing(runs.connect(database)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        expire(conn)
        job = conn.execute("""
            SELECT c.id, b.body, t.title FROM comparisons c
            JOIN briefs b ON b.task_id=c.task_id AND b.version=c.version
            JOIN tasks t ON t.id=c.task_id WHERE c.status='queued' ORDER BY c.id LIMIT 1
        """).fetchone()
        if job:
            conn.execute("UPDATE comparisons SET status='running', lease_until=? WHERE id=?",
                         (time.time() + runs.LEASE_SECONDS, job["id"]))
        return job


def save_evidence(database, job_id, evidence):
    with closing(runs.connect(database)) as conn, conn:
        expire(conn)
        return conn.execute("""
            UPDATE comparisons SET evidence=? WHERE id=? AND status='running'
        """, (json.dumps(evidence, ensure_ascii=False), job_id)).rowcount == 1


def save_candidate(database, job_id, route, *, report=None, model=None, error=None):
    with closing(runs.connect(database)) as conn, conn:
        expire(conn)
        conn.execute("""
            INSERT INTO comparison_candidates(comparison_id, route, model, report, error)
            SELECT id, ?, ?, ?, ? FROM comparisons WHERE id=? AND status='running'
        """, (route, model, report, error, job_id))


def finish(database, job_id, error=None):
    with closing(runs.connect(database)) as conn, conn:
        expire(conn)
        successes = conn.execute("""
            SELECT COUNT(*) FROM comparison_candidates WHERE comparison_id=? AND report IS NOT NULL
        """, (job_id,)).fetchone()[0]
        status = "succeeded" if successes == len(MODELS) else "partial" if successes else "failed"
        conn.execute("""
            UPDATE comparisons SET status=?, error=?, lease_until=NULL WHERE id=? AND status='running'
        """, (status, error, job_id))


def for_task(conn, task_id):
    result = []
    for row in conn.execute("""
        SELECT id, version, status, error, verdict, reason FROM comparisons WHERE task_id=? ORDER BY version DESC
    """, (task_id,)):
        candidates = {candidate["route"]: candidate for candidate in conn.execute(
            "SELECT route, model, error FROM comparison_candidates WHERE comparison_id=?", (row["id"],)
        )}
        result.append({**dict(row), "candidates": candidates})
    return result
