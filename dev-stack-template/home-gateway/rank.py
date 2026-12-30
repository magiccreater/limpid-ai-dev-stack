"""Benchmark the gateway's models, rank them, and write the LiteLLM config.

  rank.py config            write the config from saved results
  rank.py bench [--full] [--paid]
                            test models through the gateway and update the ranking
  rank.py show              print the current ranking

A normal run sends one or two rotating tests to each free model. --full sends every
test. Only --paid tests the Bedrock models, which costs a few cents. Provider caps
always apply.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request

import yaml

HERE = Path(__file__).resolve().parent
WINDOW_DAYS = 14
UNKNOWN_QUOTA = 0.5
MIN_ACCURACY = 0.5

SCHEMA = """CREATE TABLE IF NOT EXISTS results (
  at REAL NOT NULL, model TEXT NOT NULL, provider TEXT NOT NULL, test TEXT NOT NULL,
  outcome TEXT NOT NULL CHECK(outcome IN ('pass','fail','limited','error')),
  seconds REAL, detail TEXT)"""

# --- Tests: each has one checkable answer, so no model judges another. ---

MERGE = """Write a Python function merge_intervals(intervals) that merges overlapping or touching
[start, end] integer intervals and returns them sorted. Do not modify the input.
Reply with one Python code block only."""
MERGE_CHECK = """
x=[[5,8],[1,3],[2,4],[4,5],[10,12]]; c=[list(i) for i in x]
assert [list(i) for i in merge_intervals(x)]==[[1,8],[10,12]]
assert x==c and list(merge_intervals([]))==[]
assert [list(i) for i in merge_intervals([[1,10],[2,3]])]==[[1,10]]
"""
BUG = """This function should return the length of the longest substring without repeated characters,
but it is wrong for some inputs. Fix it and reply with one Python code block only.

def longest(s):
    seen, start, best = {}, 0, 0
    for i, ch in enumerate(s):
        if ch in seen:
            start = seen[ch] + 1
        seen[ch] = i
        best = max(best, i - start + 1)
    return best"""
BUG_CHECK = """
for s,n in [("abba",2),("",0),("abcabcbb",3),("tmmzuxt",5),("pwwkew",3),("dvdf",3)]: assert longest(s)==n,s
"""
REASON = """A tank holds 240 litres. Pipe A fills it in 6 hours, pipe B in 8 hours, and a leak empties a
full tank in 12 hours. Pipe A and the leak run alone for 2 hours from empty, then pipe B also opens.
How many minutes after the start is the tank full? End with a line: ANSWER: <number>"""
EXTRACT = """Return only a JSON object with keys invoice (string), total (number), currency (ISO code)
and overdue (boolean). Today is 2026-03-10.
"Hi, following up on INV-0047 from Kauri Ltd. Subtotal was $1,200.00 plus 15% GST, all NZD.
It was due on 28 February 2026 and has not been paid." """
FOLLOW = """List exactly four fruits, one per line, lowercase, alphabetical order, no numbering, no other text.
None may contain the letter "e"."""
TOOL = {"type": "function", "function": {
    "name": "create_ticket", "description": "Create a support ticket.",
    "parameters": {"type": "object", "properties": {
        "title": {"type": "string"}, "priority": {"type": "string", "enum": ["low", "normal", "high"]}},
        "required": ["title", "priority"]}}}


def run_code(text, check):
    """Run model-written code in a container with no network, files or privileges."""
    blocks = re.findall(r"```(?:python|py)?\s*\n(.*?)```", text, re.S)
    code = (blocks[-1] if blocks else text) + "\n" + check + "\nprint('CHECKS-PASSED')\n"
    image = yaml.safe_load((HERE / "docker-compose.yml").read_text())["services"]["gateway"]["image"]
    result = subprocess.run(
        ["docker", "run", "--rm", "-i", "--network", "none", "--read-only", "--cap-drop", "ALL",
         "--security-opt", "no-new-privileges", "--memory", "256m", "--pids-limit", "64", "--cpus", "1",
         "--entrypoint", "timeout", image, "10", "/app/.venv/bin/python", "-I", "-"],
        input=code, capture_output=True, text=True, timeout=60)
    if result.returncode in (125, 126, 127):          # Docker could not run it: not the model's fault
        raise subprocess.SubprocessError(f"docker run: {result.stderr[-200:]}")
    return result.returncode == 0 and "CHECKS-PASSED" in result.stdout


def check_extract(text):
    found = re.search(r"\{.*\}", text, re.S)
    data = json.loads(found.group()) if found else {}
    return (data.get("invoice") == "INV-0047" and abs(float(data.get("total", 0)) - 1380) < 0.01
            and data.get("currency") == "NZD" and data.get("overdue") is True)


def check_follow(text):
    lines = text.strip().splitlines()
    return (len(lines) == 4 and lines == sorted(lines) and len(set(lines)) == 4
            and all(re.fullmatch(r"[a-z ]+", line) and "e" not in line for line in lines))


def check_tool(message):
    for call in message.get("tool_calls") or []:
        args = json.loads(call["function"]["arguments"])
        if call["function"]["name"] == "create_ticket" and args.get("priority") == "high" and args.get("title"):
            return True
    return False


# 2h of A and the leak fills 1/6. All three then fill 5/24 an hour, so 5/6 takes 4h: 360 minutes.
TESTS = {
    "code": (MERGE, lambda m: run_code(m.get("content") or "", MERGE_CHECK)),
    "debug": (BUG, lambda m: run_code(m.get("content") or "", BUG_CHECK)),
    "reason": (REASON, lambda m: re.findall(r"ANSWER:\W*(\d+)", m.get("content") or "")[-1:] == ["360"]),
    "extract": (EXTRACT, lambda m: check_extract(m.get("content") or "")),
    "follow": (FOLLOW, lambda m: check_follow(m.get("content") or "")),
    "tool": ("Checkout is down for all customers. Open a high priority ticket with the tool.", check_tool),
}
CODING = {"code", "debug", "tool"}


# --- Models ---

def read_env(path):
    values = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        match = re.match(r"\s*(?:export\s+)?([A-Za-z_]\w*)\s*=\s*(.*?)\s*$", line)
        if match:
            values[match[1]] = match[2].strip("\"'")
    return values


def fetch_ids(url):
    with urllib.request.urlopen(url, timeout=20) as response:
        return {item["id"] for item in json.load(response)["data"]}


def alias(provider, model):
    name = model.removesuffix(":free").split("/")[-1]
    return f"free-{provider}-{name}"


def free_models(catalog, env, listed):
    """Models we hold a key for and whose provider still lists them."""
    models = {}
    for provider, spec in catalog["providers"].items():
        if not env.get(spec["key"]):
            continue
        for model in spec["models"]:
            if listed.get(provider) is not None and model not in listed[provider]:
                continue
            params = {"model": spec["prefix"] + model, "api_key": f"os.environ/{spec['key']}", "timeout": 120}
            if spec.get("extra_body"):
                params["extra_body"] = spec["extra_body"]
            models[alias(provider, model)] = {"provider": provider, "params": params}
    return models


def current_listing(catalog, env, state):
    """Provider catalogs, falling back to the last good copy when a provider is unreachable."""
    cache = state / "listed.json"
    listed = json.loads(cache.read_text()) if cache.exists() else {}
    for provider, spec in catalog["providers"].items():
        if spec.get("list_url") and env.get(spec["key"]):
            try:
                listed[provider] = sorted(fetch_ids(spec["list_url"]))
            except (OSError, ValueError, KeyError) as error:
                print(f"{provider}: could not refresh its model list ({error})", file=sys.stderr)
    cache.write_text(json.dumps(listed))
    return listed


# --- Ranking ---

def quota_score(spec):
    limit = spec.get("daily_requests")
    if limit is None:
        return UNKNOWN_QUOTA
    if spec.get("shared_quota"):
        limit /= max(1, len(spec["models"]))
    return min(1.0, math.log10(1 + limit) / 3)       # 1,000 a day or more scores 1


def score_models(rows, quotas, weights):
    """rows: (model, test, outcome, seconds). Returns {model: measurements}."""
    grouped = {}
    for model, test, outcome, seconds in rows:
        grouped.setdefault(model, []).append((test, outcome, seconds))
    scores = {}
    for model, results in grouped.items():
        answered = [r for r in results if r[1] in ("pass", "fail")]
        by_test = {}
        for test, outcome, _ in answered:
            by_test.setdefault(test, []).append(outcome == "pass")
        rate = {test: statistics.mean(values) for test, values in by_test.items()}
        coding = [value for test, value in rate.items() if test in CODING]
        item = {
            "accuracy": statistics.mean(rate.values()) if rate else 0.0,
            "coding": statistics.mean(coding) if coding else None,
            "availability": len(answered) / len(results),
            "seconds": statistics.median(r[2] for r in answered) if answered else None,
            "quota": quotas.get(model, 1.0),
            "tests": len(results), "answered": len(answered),
        }
        item["speed"] = 1 / (1 + item["seconds"] / 10) if answered else 0.0
        item["score"] = sum(weights[key] * item[key] for key in weights)
        # Without a coding result yet, accuracy on the other tests is the best estimate.
        coded = item["accuracy"] if item["coding"] is None else item["coding"]
        item["code_score"] = item["score"] + weights["accuracy"] * (coded - item["accuracy"])
        scores[model] = item
    return scores


def order(names, scores, key="score"):
    """Proven models best first, then untested, then never answering, then inaccurate ones."""
    def rank(name):
        item = scores.get(name)
        if item is None:
            return (1, 0, name)
        if not item["answered"]:
            return (2, 0, name)
        good = item["accuracy"] >= MIN_ACCURACY
        return (0 if good else 3, -item[key], name)
    return sorted(names, key=rank)


def group_limits(names, limits):
    """A request may land on any model in the chain, so clients must fit the smallest."""
    known = [limits[name] for name in names if name in limits]
    return {key: min(item[key] for item in known if item.get(key))
            for key in ("max_input_tokens", "max_output_tokens") if any(item.get(key) for item in known)}


def model_limits(key, state):
    """Limits the running gateway knows, else the last copy."""
    cache = state / "limits.json"
    request = urllib.request.Request("http://127.0.0.1:4000/v1/model/info", headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            found = {item["model_name"]: {name: item["model_info"].get(name)
                                          for name in ("max_input_tokens", "max_output_tokens")}
                     for item in json.load(response)["data"]}
        cache.write_text(json.dumps(found))
    except (OSError, ValueError, KeyError):
        found = json.loads(cache.read_text()) if cache.exists() else {}
    return found


def build_config(base, free, scores, limits=None):
    paid = [item for item in base["model_list"] if not item["model_name"].startswith("free-")]
    private = [item["model_name"] for item in paid if item["model_name"].startswith("private-")]
    entries = list(paid)
    for name, model in free.items():
        entries.append({"model_name": name, "litellm_params": model["params"],
                        "model_info": {"input_cost_per_token": 0, "output_cost_per_token": 0,
                                       "supports_function_calling": True, "mode": "chat"}})
    params = {item["model_name"]: item for item in entries}
    old = base["router_settings"]
    fallbacks = [item for item in old["fallbacks"] if not next(iter(item)).startswith("free")]
    aliases = {name: target for name, target in old["model_group_alias"].items() if not name.startswith("free")}

    groups = {}
    if free:
        groups = {"free-auto": order(free, scores), "free-coder": order(free, scores, "code_score"),
                  "free-fast": order(free, scores, "speed")}
        groups["auto"] = groups["free-auto"]        # never paid: a paid model runs only when asked for by name
    groups["private-auto"] = order(private, scores)
    for group, names in groups.items():
        entries.append({**params[names[0]], "model_name": group,
                        "model_info": {**params[names[0]].get("model_info", {}), **group_limits(names, limits or {})}})
        if names[1:]:
            fallbacks.append({group: names[1:]})
    config = {
        "model_list": entries,
        "router_settings": {
            **old, "model_group_alias": aliases, "fallbacks": fallbacks,
            "max_fallbacks": max(len(names) for names in groups.values()),
            "num_retries": 0, "allowed_fails": 1, "cooldown_time": 300,
        },
        "litellm_settings": base["litellm_settings"],
        "general_settings": {**base["general_settings"], "database_url": "os.environ/DATABASE_URL"},
    }
    return config, groups


# --- Benchmark ---

def ask(key, model, test):
    prompt, check = TESTS[test]
    body = {"model": model, "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 6000, "temperature": 0, "disable_fallbacks": True, "num_retries": 0}
    if test == "tool":
        body["tools"] = [TOOL]
    request = urllib.request.Request("http://127.0.0.1:4000/v1/chat/completions", json.dumps(body).encode(),
                                     {"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=130) as response:
            message = json.load(response)["choices"][0]["message"]
    except urllib.error.HTTPError as error:
        detail = error.read().decode(errors="replace")[:300]
        return "limited" if error.code == 429 else "error", None, f"HTTP {error.code}: {detail}"
    except (OSError, ValueError, LookupError) as error:
        return "error", None, repr(error)[:300]
    seconds = time.monotonic() - started
    try:
        passed = check(message)
    except subprocess.SubprocessError as error:
        return "error", None, repr(error)[:300]
    except (ValueError, TypeError, LookupError, AttributeError):
        passed = False
    return "pass" if passed else "fail", seconds, (message.get("content") or "")[:300]


def pick_tests(conn, model, count):
    """The tests this model has gone longest without."""
    last = dict(conn.execute("SELECT test, MAX(at) FROM results WHERE model=? GROUP BY test", (model,)))
    return sorted(TESTS, key=lambda test: last.get(test, 0))[:count]


def plan(conn, targets, catalog, full, now):
    jobs = []
    for provider in dict.fromkeys(targets.values()):
        seen = dict(conn.execute("SELECT model, MAX(at) FROM results WHERE provider=? GROUP BY model", (provider,)))
        models = sorted((name for name, owner in targets.items() if owner == provider),
                        key=lambda name: seen.get(name, 0))
        wanted = [[(name, test) for test in pick_tests(conn, name, len(TESTS) if full else 2)] for name in models]
        # Round-robin from the longest untested, so a cap spreads over models.
        queue = [row[i] for i in range(max(map(len, wanted))) for row in wanted if i < len(row)]
        cap = catalog["providers"].get(provider, {}).get("benchmark_daily_cap")
        if cap is not None:
            midnight = now - now % 86400
            used = conn.execute("SELECT COUNT(*) FROM results WHERE provider=? AND at>=?",
                                (provider, midnight)).fetchone()[0]
            queue = queue[:max(0, cap - used)]
        jobs.append((provider, queue))
    return jobs


def bench(conn, key, targets, catalog, full):
    def run_model(provider, model, tests):
        done = []
        for test in tests:
            outcome, seconds, detail = ask(key, model, test)
            print(f"{outcome:8}{model:48}{test:9}{f'{seconds:.1f}s' if seconds else detail[:90]}", flush=True)
            shared = catalog["providers"].get(provider, {}).get("shared_quota")
            if outcome == "limited" and shared and "per-day" in detail:
                break                         # the account's allowance is spent; not this model's fault
            done.append((time.time(), model, provider, test, outcome, seconds, detail))
            if outcome in ("limited", "error"):
                break                         # do not spend quota on a model that is down
        return done

    work = []
    for provider, queue in plan(conn, targets, catalog, full, time.time()):
        for model in dict.fromkeys(name for name, _ in queue):
            work.append((provider, model, [test for name, test in queue if name == model]))
    with ThreadPoolExecutor(max_workers=5) as pool:
        for rows in pool.map(lambda item: run_model(*item), work):
            with conn:
                conn.executemany("INSERT INTO results VALUES (?,?,?,?,?,?,?)", rows)


def report(groups, scores):
    lines = ["# Model ranking", "", f"Updated {time.strftime('%Y-%m-%d %H:%M %Z')}. Measured over {WINDOW_DAYS} days.", ""]
    names = [name for name in dict.fromkeys(groups.get("free-auto", []) + groups["private-auto"])]
    lines += ["| Model | Score | Accuracy | Coding | Availability | Median time | Quota | Tests |",
              "|---|---|---|---|---|---|---|---|"]
    for name in names:
        item = scores.get(name)
        if not item:
            lines.append(f"| {name} | not tested | | | | | | 0 |")
            continue
        seconds = f"{item['seconds']:.1f}s" if item["seconds"] else "-"
        coding = "-" if item["coding"] is None else f"{item['coding']:.0%}"
        lines.append(f"| {name} | {item['score']:.2f} | {item['accuracy']:.0%} | {coding} | "
                     f"{item['availability']:.0%} | {seconds} | {item['quota']:.2f} | {item['tests']} |")
    lines += ["", *(f"- **{group}**: {' → '.join(chain)}" for group, chain in groups.items())]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("config", "bench", "show"))
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--paid", action="store_true")
    args = parser.parse_args()
    state, env = Path(os.environ["GATEWAY_STATE"]), read_env(os.environ["GATEWAY_ENV"])
    if args.command == "show":
        print((state / "RANKING.md").read_text())
        return
    catalog = yaml.safe_load((HERE / "catalog.yaml").read_text())
    base = yaml.safe_load((HERE.parent / "litellm_config.yaml").read_text())
    free = free_models(catalog, env, current_listing(catalog, env, state))
    quotas = {name: quota_score(catalog["providers"][model["provider"]]) for name, model in free.items()}
    with closing(sqlite3.connect(state / "results.sqlite")) as conn:
        conn.execute(SCHEMA)
        if args.command == "bench":
            targets = {name: model["provider"] for name, model in free.items()}
            if args.paid:
                targets.update({item["model_name"]: "bedrock" for item in base["model_list"]
                                if item["model_name"].startswith("private-")})
            bench(conn, env["LITELLM_MASTER_KEY"], targets, catalog, args.full)
        rows = conn.execute("SELECT model, test, outcome, seconds FROM results WHERE at>?",
                            (time.time() - WINDOW_DAYS * 86400,)).fetchall()
    scores = score_models(rows, quotas, catalog["weights"])
    config, groups = build_config(base, free, scores, model_limits(env["LITELLM_MASTER_KEY"], state))
    (state / "RANKING.md").write_text(report(groups, scores))
    if args.command == "bench":
        return
    target = state / "config" / "config.yaml"
    target.parent.mkdir(exist_ok=True)
    text = "# Generated by rank.py. Edit litellm_config.yaml or catalog.yaml instead.\n" + yaml.safe_dump(config, sort_keys=False)
    if not target.exists() or target.read_text() != text:
        target.write_text(text)
        print("config changed")


if __name__ == "__main__":
    main()
