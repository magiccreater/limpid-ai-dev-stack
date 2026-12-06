"""Single-owner local project board."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
from contextlib import closing
from uuid import UUID, uuid4

from flask import Flask, abort, g, redirect, render_template, request, url_for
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
    with closing(runs.connect(database)) as conn:
        conn.executescript(SCHEMA)
        runs.initialize(conn)

    def db():
        if "db" not in g:
            g.db = runs.connect(database)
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
        conn = db()
        with conn:
            runs.expire(conn)
        tasks = conn.execute("""
            SELECT t.*, b.approved_at, r.status AS run_status, r.version AS run_version, r.created_at, r.started_at
            FROM tasks t JOIN briefs b ON t.id=b.task_id
            LEFT JOIN research_runs r ON r.id=(
                SELECT id FROM research_runs WHERE task_id=b.task_id ORDER BY id DESC LIMIT 1
            )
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
        conn = db()
        with conn:
            runs.expire(conn)
        attempts = conn.execute("SELECT * FROM research_runs WHERE task_id=? ORDER BY id DESC",
                                (task_id,)).fetchall()
        can_run = (task["agent"] == runs.AGENT and versions[0]["approved_at"]
                   and not any(run["version"] == versions[0]["version"]
                               or run["status"] in ("queued", "running") for run in attempts))
        retry = attempts[0] if (attempts and attempts[0]["status"] == "failed"
                                and attempts[0]["version"] == versions[0]["version"]
                                and versions[0]["approved_at"]) else None
        return render_template("detail.html", task=task, versions=versions, attempts=attempts,
                               can_run=can_run, retry=retry, model=runs.MODEL, csrf=csrf)

    @app.post("/tasks/<int:task_id>/runs")
    def enqueue(task_id):
        if request.form.get("public") != "yes":
            abort(400, description="Confirm the brief is suitable for public web search.")
        conn = db()
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            runs.expire(conn)
            current = conn.execute("""
                SELECT b.version, b.approved_at, t.agent FROM briefs b
                JOIN tasks t ON t.id=b.task_id WHERE b.task_id=? ORDER BY b.version DESC LIMIT 1
            """, (task_id,)).fetchone()
            if current is None:
                abort(404)
            if (current["agent"] != runs.AGENT or not current["approved_at"]
                    or request.form.get("version", type=int) != current["version"]):
                abort(409, description="Run the current approved deep-researcher brief.")
            retry_of = request.form.get("retry_of", type=int)
            if "retry_of" in request.form and retry_of is None:
                abort(400, description="Invalid retry request.")
            attempts = conn.execute("""
                SELECT id, version, status, retry_of FROM research_runs
                WHERE task_id=? ORDER BY id DESC
            """, (task_id,)).fetchall()
            version = current["version"]
            if retry_of is None:
                handled = any(run["version"] == version for run in attempts)
            else:
                handled = any(run["version"] == version and run["retry_of"] == retry_of for run in attempts)
                if not handled and (not attempts or attempts[0]["id"] != retry_of
                                    or attempts[0]["version"] != version
                                    or attempts[0]["status"] != "failed"):
                    abort(409, description="Only the latest failed attempt for this brief can be retried.")
            if not handled:
                if any(run["status"] in ("queued", "running") for run in attempts):
                    abort(409, description="Wait for the active research run to finish.")
                conn.execute("""
                    INSERT INTO research_runs(task_id, version, retry_of, status) VALUES (?,?,?,'queued')
                """, (task_id, version, retry_of))
        return redirect(url_for("detail", task_id=task_id), code=303)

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
