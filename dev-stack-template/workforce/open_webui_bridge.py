"""Read-only OpenAI-compatible connection for stock Open WebUI."""
from contextlib import closing
import json
import re
import secrets
import time
from uuid import uuid4

from flask import Blueprint, Response, abort, jsonify, request

import comparisons
import runs

MODELS = {"workforce-" + route: route for route in comparisons.MODELS}


def create_bridge(database, key):
    api = Blueprint("open_webui", __name__, url_prefix="/open-webui/v1")

    @api.before_request
    def authorize():
        header = request.headers.get("Authorization", "").encode()
        if not key or not secrets.compare_digest(header, f"Bearer {key}".encode()):
            abort(401)

    @api.get("/models")
    def models():
        return jsonify(object="list", data=[
            {"id": model, "name": "Workforce · " + route, "object": "model", "owned_by": "workforce"}
            for model, route in MODELS.items()
        ])

    @api.post("/chat/completions")
    def completion():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            abort(400)
        model = payload.get("model")
        if not isinstance(model, str) or model not in MODELS:
            abort(404)
        messages = payload.get("messages")
        if not isinstance(messages, list) or not all(isinstance(message, dict) for message in messages):
            abort(400)
        latest = next((item.get("content") for item in reversed(messages) if item.get("role") == "user"), "")
        if isinstance(latest, list):
            latest = " ".join(block["text"] for block in latest
                               if isinstance(block, dict) and isinstance(block.get("text"), str))
        content = report_text(database, MODELS[model], latest)
        base = {"id": "chatcmpl-" + uuid4().hex, "created": int(time.time()), "model": model}
        if payload.get("stream") is True:
            def events():
                for delta, finish_reason in (({"role": "assistant", "content": content}, None), ({}, "stop")):
                    chunk = {**base, "object": "chat.completion.chunk",
                             "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]}
                    yield "data: " + json.dumps(chunk) + "\n\n"
                yield "data: [DONE]\n\n"
            return Response(events(), mimetype="text/event-stream")
        return jsonify(**base, object="chat.completion", choices=[{
            "index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content},
        }])

    return api


def report_text(database, route, latest):
    match = re.fullmatch(r"LIM-([1-9][0-9]{0,17})-V([1-9][0-9]{0,8})",
                         latest.strip().upper() if isinstance(latest, str) else "")
    if not match:
        return "Send the comparison ID from a Workforce task, for example LIM-12-V1."
    task_id, version = map(int, match.groups())
    with closing(runs.connect(database)) as conn:
        result = conn.execute("""
            SELECT c.status, c.error AS comparison_error, r.report, r.model, r.error
            FROM comparisons c LEFT JOIN comparison_candidates r ON r.comparison_id=c.id AND r.route=?
            WHERE c.task_id=? AND c.version=?
        """, (route, task_id, version)).fetchone()
    if result is None:
        return "No comparison exists for this ID. Queue it on the Workforce task first."
    if result["report"]:
        model_name = result["model"] or "unreported"
        return f"**Route:** {route} · **Model reported by gateway:** {model_name}\n\n{result['report']}"
    error = result["error"] or result["comparison_error"] or result["status"]
    return f"**{route}** · {error}\n\nCheck the Workforce task for status."
