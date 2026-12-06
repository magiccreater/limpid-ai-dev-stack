"""Queue coding jobs and apply explicitly approved, commit-bound patches."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import subprocess
import time

import runs

AGENT = "feature-implementer"
TIMEOUT = 900
MAX_PATCH = 256 * 1024
MAX_REPORT = 64 * 1024

SCHEMA = """
CREATE TABLE IF NOT EXISTS coding_runs (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL,
    version INTEGER NOT NULL,
    repository TEXT NOT NULL,
    base_sha TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('queued','running','succeeded','failed','applied')),
    deadline REAL,
    report TEXT,
    patch BLOB,
    error TEXT,
    applied_at TEXT,
    UNIQUE(task_id, version),
    FOREIGN KEY(task_id, version) REFERENCES briefs(task_id, version)
);
"""


class CodingError(Exception):
    pass


def git(repo, *args, data=None):
    try:
        return subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "-C", str(repo), *args],
            input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=15,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise CodingError(f"Git {args[0]} failed. Check the configured repository and its working tree.") from exc


def clean_head(repo):
    root = Path(git(repo, "rev-parse", "--show-toplevel").decode().rstrip("\n")).resolve()
    if root != repo:
        raise CodingError("Configure the root of a Git repository.")
    if git(repo, "status", "--porcelain=v1", "--untracked-files=all"):
        raise CodingError("The coding repository has uncommitted changes. Use a clean checkout.")
    return git(repo, "rev-parse", "--verify", "HEAD").decode().strip()


def expire(conn):
    conn.execute("""
        UPDATE coding_runs SET status='failed', error='Coding worker exceeded its deadline.', deadline=NULL
        WHERE status='running' AND deadline<=?
    """, (time.time(),))


def claim(database, repository):
    with closing(runs.connect(database)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        expire(conn)
        job = conn.execute("""
            SELECT r.*, b.body FROM coding_runs r JOIN briefs b
            ON b.task_id=r.task_id AND b.version=r.version
            WHERE r.status='queued' AND r.repository=? ORDER BY r.id LIMIT 1
        """, (str(repository),)).fetchone()
        if job is not None:
            conn.execute("UPDATE coding_runs SET status='running', deadline=? WHERE id=?",
                         (time.time() + TIMEOUT + 30, job["id"]))
        return job


def finish(database, run_id, *, report=None, patch=None, error=None):
    with closing(runs.connect(database)) as conn, conn:
        expire(conn)
        conn.execute("""
            UPDATE coding_runs SET status=?, report=?, patch=?, error=?, deadline=NULL
            WHERE id=? AND status='running'
        """, ("failed" if error else "succeeded", report, patch, error, run_id))


def digest(patch):
    return sha256(patch).hexdigest()


def apply_patch(repo, job, approved_digest):
    patch = job["patch"]
    if not patch or digest(patch) != approved_digest:
        raise CodingError("The approval does not match the displayed patch.")
    if str(repo) != job["repository"]:
        raise CodingError("This patch belongs to a different repository.")
    if clean_head(repo) != job["base_sha"]:
        raise CodingError("The repository moved since this run. Create a new approved brief version and rerun.")
    # --index checks both the working tree and index against the reviewed base. A second
    # application after an interrupted database update cannot pass the clean check.
    git(repo, "apply", "--check", "--index", "-", data=patch)
    git(repo, "apply", "--index", "-", data=patch)
