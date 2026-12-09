"""Shared task creation and folder placement for Workforce."""
from contextlib import closing
import hashlib
import json

import yaml

import runs


def read_agent(path):
    header, metadata, body = path.read_text(encoding="utf-8").split("---\n", 2)
    if header:
        raise ValueError(f"Expected YAML front matter in {path}")
    return yaml.safe_load(metadata), body


def catalog(root):
    agents = {}
    for path in sorted((root / "agents").glob("**/*.md")):
        spec, _ = read_agent(path)
        name = spec["name"]
        if name in agents:
            raise ValueError(f"Duplicate agent {name} in {path}")
        agents[name] = spec["area"]
    if not agents:
        raise ValueError(f"No agent definitions found under {root / 'agents'}")
    return agents


STAGES = ("todo", "in-progress", "review", "done")
SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY,
    submission TEXT NOT NULL UNIQUE,
    fingerprint TEXT NOT NULL,
    title TEXT NOT NULL,
    agent TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS briefs (
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    version INTEGER NOT NULL,
    body TEXT NOT NULL,
    approved_at TEXT,
    PRIMARY KEY(task_id, version)
);
CREATE TABLE IF NOT EXISTS folder_tasks (
    task_id INTEGER PRIMARY KEY REFERENCES tasks(id),
    owner_id TEXT NOT NULL,
    folder_id TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT 'todo' CHECK(stage IN ('todo','in-progress','review','done'))
);
CREATE INDEX IF NOT EXISTS folder_tasks_board ON folder_tasks(owner_id, folder_id, task_id);
"""


class TaskConflict(ValueError):
    pass


def create(conn, submission, title, brief, agent, *, project=None):
    fields = [title, brief, agent]
    if project is not None:
        fields.append(project)
    fingerprint = hashlib.sha256(json.dumps(fields).encode()).hexdigest()
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute("SELECT id, fingerprint FROM tasks WHERE submission=?", (submission,)).fetchone()
        if existing:
            if existing["fingerprint"] != fingerprint:
                raise TaskConflict("Submission already used for another task.")
            return existing["id"]
        task_id = conn.execute(
            "INSERT INTO tasks(submission,fingerprint,title,agent) VALUES (?,?,?,?)",
            (submission, fingerprint, title, agent),
        ).lastrowid
        conn.execute("INSERT INTO briefs VALUES (?,1,?,NULL)", (task_id, brief))
        if project is not None:
            conn.execute("INSERT INTO folder_tasks(task_id,owner_id,folder_id) VALUES (?,?,?)",
                         (task_id, *project))
        return task_id


def project_board(database, owner_id, folder_id):
    with closing(runs.connect(database)) as conn, conn:
        conn.execute("BEGIN")
        cards = conn.execute("""
            SELECT t.id, t.title, t.agent, b.body AS brief, f.stage
            FROM folder_tasks f JOIN tasks t ON f.task_id=t.id
            JOIN briefs b ON b.task_id=t.id AND b.version=(
                SELECT MAX(version) FROM briefs WHERE task_id=t.id
            )
            WHERE f.owner_id=? AND f.folder_id=? ORDER BY t.id DESC
        """, (owner_id, folder_id))
        unfiled = conn.execute("""
            SELECT t.id, t.title FROM tasks t
            WHERE NOT EXISTS (SELECT 1 FROM folder_tasks f WHERE f.task_id=t.id)
            ORDER BY t.id DESC
        """)
        return {"cards": [dict(row) for row in cards], "unfiled": [dict(row) for row in unfiled]}


def file_existing(database, owner_id, folder_id, task_id):
    with closing(runs.connect(database)) as conn, conn:
        conn.execute("""
            INSERT INTO folder_tasks(task_id,owner_id,folder_id)
            SELECT id, ?, ? FROM tasks WHERE id=?
            ON CONFLICT(task_id) DO NOTHING
        """, (owner_id, folder_id, task_id))
        return conn.execute("""
            SELECT 1 FROM folder_tasks WHERE task_id=? AND owner_id=? AND folder_id=?
        """, (task_id, owner_id, folder_id)).fetchone() is not None


def move(database, owner_id, folder_id, task_id, stage):
    if stage not in STAGES:
        raise ValueError("Unknown task stage.")
    with closing(runs.connect(database)) as conn, conn:
        return conn.execute("""
            UPDATE folder_tasks SET stage=? WHERE owner_id=? AND folder_id=? AND task_id=?
        """, (stage, owner_id, folder_id, task_id)).rowcount == 1
