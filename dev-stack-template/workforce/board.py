"""Single-owner local project board."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
from uuid import UUID, uuid4

from flask import Flask, abort, g, redirect, render_template, request, url_for
import yaml


def catalog(root):
    agents = {}
    for path in sorted((root / "agents").glob("**/*.md")):
        header, metadata, _ = path.read_text(encoding="utf-8").split("---\n", 2)
        if header:
            raise ValueError(f"Expected YAML front matter in {path}")
        spec = yaml.safe_load(metadata)
        name = spec["name"]
        if name in agents:
            raise ValueError(f"Duplicate agent {name} in {path}")
        agents[name] = spec["area"]
    if not agents:
        raise ValueError(f"No agent definitions found under {root / 'agents'}")
    return agents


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
"""


def create_app(database, army):
    agents = catalog(army)
    app = Flask(__name__)
    # URL encoding can expand each Unicode character to 12 bytes, plus other fields.
    app.config.update(MAX_CONTENT_LENGTH=128 * 1024, TRUSTED_HOSTS=["localhost", "127.0.0.1"])
    csrf = secrets.token_urlsafe(32)
    with sqlite3.connect(database) as conn:
        conn.executescript(SCHEMA)
    conn.close()

    def db():
        if "db" not in g:
            g.db = sqlite3.connect(database)
            g.db.row_factory = sqlite3.Row
            g.db.execute("PRAGMA foreign_keys = ON")
        return g.db

    @app.teardown_appcontext
    def close_db(error):
        if "db" in g:
            g.db.close()

    @app.before_request
    def check_form():
        if request.method == "POST" and not secrets.compare_digest(
            request.form.get("csrf", "").encode(), csrf.encode()
        ):
            abort(403)

    @app.after_request
    def headers(response):
        response.headers.update({
            "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
            "X-Content-Type-Options": "nosniff",
        })
        return response

    def field(key, limit):
        value = request.form.get(key, "").replace("\r\n", "\n").strip()
        if not 0 < len(value) <= limit:
            abort(400, description=f"Invalid {key}.")
        return value

    @app.get("/")
    def board():
        tasks = db().execute("""
            SELECT t.*, b.approved_at FROM tasks t JOIN briefs b ON t.id=b.task_id
            WHERE b.version=(SELECT MAX(version) FROM briefs WHERE task_id=t.id)
            ORDER BY t.id DESC
        """).fetchall()
        return render_template("board.html", tasks=tasks, agents=agents,
                               submission=str(uuid4()), csrf=csrf)

    @app.post("/tasks")
    def create_task():
        title, brief, agent = field("title", 180), field("brief", 8000), field("agent", 120)
        if agent not in agents:
            abort(400, description="Unknown agent.")
        try:
            submission = str(UUID(request.form.get("submission", "")))
        except ValueError:
            abort(400, description="Invalid submission ID.")
        fingerprint = hashlib.sha256(json.dumps([title, brief, agent]).encode()).hexdigest()
        conn = db()
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            old = conn.execute("SELECT * FROM tasks WHERE submission=?", (submission,)).fetchone()
            if old:
                if old["fingerprint"] != fingerprint:
                    abort(409, description="Submission already used for another task.")
                task_id = old["id"]
            else:
                task_id = conn.execute(
                    "INSERT INTO tasks(submission,fingerprint,title,agent) VALUES (?,?,?,?)",
                    (submission, fingerprint, title, agent),
                ).lastrowid
                conn.execute("INSERT INTO briefs VALUES (?,1,?,NULL)", (task_id, brief))
        return redirect(url_for("detail", task_id=task_id), code=303)

    @app.get("/tasks/<int:task_id>")
    def detail(task_id):
        task = db().execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if task is None:
            abort(404)
        versions = db().execute("SELECT * FROM briefs WHERE task_id=? ORDER BY version DESC",
                                (task_id,)).fetchall()
        return render_template("detail.html", task=task, versions=versions, csrf=csrf)

    @app.post("/tasks/<int:task_id>/brief")
    def update(task_id):
        conn = db()
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            current = conn.execute(
                "SELECT * FROM briefs WHERE task_id=? ORDER BY version DESC LIMIT 1", (task_id,)
            ).fetchone()
            if current is None:
                abort(404)
            if request.form.get("version", type=int) != current["version"]:
                abort(409, description="The brief changed. Reload the task before continuing.")
            action = request.form.get("action")
            if action == "approve":
                conn.execute("""UPDATE briefs SET approved_at=CURRENT_TIMESTAMP
                                WHERE task_id=? AND version=? AND approved_at IS NULL""",
                             (task_id, current["version"]))
            elif action == "revise":
                body = field("brief", 8000)
                if body != current["body"]:
                    conn.execute("INSERT INTO briefs VALUES (?,?,?,NULL)",
                                 (task_id, current["version"] + 1, body))
            else:
                abort(400)
        return redirect(url_for("detail", task_id=task_id), code=303)

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--army", required=True, type=Path, help="my-army checkout")
    parser.add_argument("--database", type=Path, required=True, help="SQLite file for this project")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    os.umask(0o077)
    create_app(args.database, args.army).run(host="127.0.0.1", port=args.port)
