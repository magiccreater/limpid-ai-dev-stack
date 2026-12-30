"""Ranking and routing rules of the home gateway (no network, no Docker)."""
import importlib.util
from pathlib import Path
import shlex
import sqlite3
import subprocess
import tempfile
import unittest
from unittest import mock

import yaml

STACK = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("rank", STACK / "home-gateway" / "rank.py")
rank = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rank)

CATALOG = yaml.safe_load((STACK / "home-gateway" / "catalog.yaml").read_text())
BASE = yaml.safe_load((STACK / "litellm_config.yaml").read_text())
KEYS = {item["key"]: "x" for item in CATALOG["providers"].values()}


class RankingTests(unittest.TestCase):
    def scores(self, rows, quotas=None):
        return rank.score_models(rows, quotas or {}, CATALOG["weights"])

    def test_accuracy_availability_speed_and_quota_each_raise_the_score(self):
        good = [("m", "code", "pass", 2.0), ("m", "reason", "pass", 2.0)]
        best = self.scores(good)["m"]["score"]
        worse = [
            self.scores([good[0], ("m", "reason", "fail", 2.0)])["m"]["score"],
            self.scores(good + [("m", "code", "limited", None)])["m"]["score"],
            self.scores([(m, t, o, 40.0) for m, t, o, _ in good])["m"]["score"],
            self.scores(good, {"m": 0.2})["m"]["score"],
        ]
        for score in worse:
            self.assertLess(score, best)
        self.assertAlmostEqual(sum(CATALOG["weights"].values()), 1)

    def test_untested_models_follow_proven_ones_and_inaccurate_ones_go_last(self):
        scores = self.scores([("ok", "code", "pass", 60.0), ("bad", "code", "fail", 0.1), ("down", "code", "error", None)])
        self.assertEqual(rank.order(["bad", "new", "down", "ok"], scores), ["ok", "new", "down", "bad"])

    def test_a_model_without_a_coding_test_is_not_marked_down_for_it(self):
        scores = self.scores([("new", "reason", "pass", 2.0), ("half", "code", "pass", 2.0), ("half", "debug", "fail", 2.0)])
        self.assertEqual(rank.order(["half", "new"], scores, "code_score"), ["new", "half"])
        self.assertIn("| - |", rank.report({"free-auto": ["new"], "private-auto": []}, scores))

    def test_docker_failure_is_an_error_not_a_wrong_answer(self):
        failed = subprocess.CompletedProcess([], 125, "", "Cannot connect to the Docker daemon")
        with mock.patch.object(rank.subprocess, "run", return_value=failed):
            with self.assertRaises(subprocess.SubprocessError):
                rank.run_code("x = 1", "")

    def test_checks_accept_right_answers_and_reject_wrong_ones(self):
        good = '{"invoice":"INV-0047","total":1380.0,"currency":"NZD","overdue":true}'
        self.assertTrue(rank.check_extract(f"```json\n{good}\n```"))
        self.assertFalse(rank.check_extract(good.replace("1380.0", "1200")))
        self.assertTrue(rank.check_follow("banana\nfig\nkiwi\nmango\n"))
        self.assertFalse(rank.check_follow("apple\nbanana\nfig\nkiwi"))
        call = {"function": {"name": "create_ticket", "arguments": '{"title":"Down","priority":"high"}'}}
        self.assertTrue(rank.check_tool({"tool_calls": [call]}))
        self.assertFalse(rank.check_tool({"content": "Done"}))
        for text, expected in (("so 6 hours\nANSWER: 360", True), ("ANSWER: 240", False)):
            self.assertEqual(rank.TESTS["reason"][1]({"content": text}), expected)


class RoutingTests(unittest.TestCase):
    def config(self, env=KEYS, listed=None):
        return rank.build_config(BASE, rank.free_models(CATALOG, env, listed or {}), {})

    def test_paid_models_are_served_but_never_reached_from_a_free_name(self):
        config, groups = self.config()
        targets = {item["model_name"]: item["litellm_params"]["model"] for item in config["model_list"]}
        self.assertTrue(targets["private-coder"].startswith("bedrock/"))
        fallbacks = {name: chain for item in config["router_settings"]["fallbacks"] for name, chain in item.items()}
        free = [name for name in targets if name.startswith("free-") or name == "auto"]
        self.assertIn("auto", free)
        for name in free:
            for hop in (name, *fallbacks.get(name, [])):
                self.assertFalse(targets[hop].startswith("bedrock/"), (name, hop))
                if targets[hop].startswith("openrouter/"):
                    self.assertTrue(targets[hop].endswith(":free"), (name, hop))
        self.assertFalse([name for name in config["router_settings"]["model_group_alias"] if name in free])

    def test_private_requests_never_reach_a_free_or_open_model(self):
        config, groups = self.config()
        self.assertTrue(all(name.startswith("private-") for name in groups["private-auto"]))
        targets = {item["model_name"]: item["litellm_params"]["model"] for item in config["model_list"]}
        fallbacks = {name: chain for item in config["router_settings"]["fallbacks"] for name, chain in item.items()}
        for name, model in targets.items():
            if name.startswith("private-"):
                for hop in (model, *(targets[item] for item in fallbacks.get(name, []))):
                    self.assertTrue(hop.startswith("bedrock/"), (name, hop))

    def test_free_groups_only_use_free_models(self):
        config, groups = self.config()
        for group in ("free-auto", "free-coder", "free-fast"):
            self.assertTrue(all(name.startswith("free-") for name in groups[group]))
        for item in config["model_list"]:
            if item["litellm_params"]["model"].startswith("openrouter/") and item["model_name"].startswith("free-"):
                self.assertEqual(item["litellm_params"]["extra_body"]["provider"]["max_price"],
                                 {"prompt": 0, "completion": 0})
        self.assertGreaterEqual(config["router_settings"]["max_fallbacks"], len(groups["auto"]) - 1)

    def test_providers_need_a_key_and_delisted_models_are_dropped(self):
        only = {"OPENROUTER_API_KEY": "x"}
        listed = {"openrouter": ["z-ai/glm-5.3:free"]}
        self.assertEqual(list(rank.free_models(CATALOG, only, listed)), ["free-openrouter-glm-5.3"])
        config, groups = self.config(env={})
        self.assertNotIn("free-auto", groups)
        self.assertNotIn("auto", groups)
        self.assertNotIn("x", [item["litellm_params"].get("api_key") for item in config["model_list"]])

    def test_group_limits_fit_the_smallest_model_in_the_chain(self):
        limits = {"a": {"max_input_tokens": 100, "max_output_tokens": 9}, "b": {"max_input_tokens": 50}}
        self.assertEqual(rank.group_limits(["a", "b", "unknown"], limits),
                         {"max_input_tokens": 50, "max_output_tokens": 9})
        self.assertEqual(rank.group_limits(["unknown"], limits), {})


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.execute(rank.SCHEMA)

    def test_provider_cap_is_shared_between_models_and_runs(self):
        targets = {f"m{i}": "openrouter" for i in range(9)}
        now = 1_800_000_000.0
        [(_, queue)] = rank.plan(self.conn, targets, CATALOG, True, now)
        self.assertEqual(len(queue), 12)
        self.assertEqual({name for name, _ in queue}, set(targets))
        self.conn.executemany("INSERT INTO results VALUES (?,?,?,?,?,?,?)",
                              [(now, "m0", "openrouter", "code", "pass", 1, "")] * 12)
        self.assertEqual(rank.plan(self.conn, targets, CATALOG, True, now), [("openrouter", [])])

    def test_a_cap_still_covers_every_model_after_earlier_runs(self):
        targets = {f"m{i}": "openrouter" for i in range(9)}
        now = 1_800_000_000.0
        self.conn.executemany("INSERT INTO results VALUES (?,?,?,?,?,?,?)",
                              [(now - 90_000 - i, f"m{i}", "openrouter", "code", "pass", 1, "") for i in range(9)])
        for full in (True, False):
            [(_, queue)] = rank.plan(self.conn, targets, CATALOG, full, now)
            self.assertEqual(len(queue), 12)
            self.assertEqual([name for name, _ in queue[:9]], [f"m{i}" for i in range(8, -1, -1)])

    def test_spent_shared_allowance_is_not_held_against_a_model(self):
        for detail, recorded in (("free-models-per-day", 0), ("busy upstream", 1)):
            with mock.patch.object(rank, "ask", return_value=("limited", None, detail)), mock.patch("builtins.print"):
                rank.bench(self.conn, "k", {"m": "openrouter"}, CATALOG, False)
            self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM results").fetchone()[0], recorded)


class ScheduleTests(unittest.TestCase):
    def test_cron_lines_keep_custom_folders_with_spaces(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "bin").mkdir()
            for name, body in (("uv", ""), ("docker", ""),
                               ("crontab", f'[ "$1" = - ] && cat > "{root}/cron" || echo "5 5 * * * mine"')):
                (root / "bin" / name).write_text(f"#!/bin/sh\n{body}\n")
                (root / "bin" / name).chmod(0o755)
            env_file = root / "my env"
            env_file.write_text("")
            state = root / "my state"
            subprocess.run(["bash", STACK / "home-gateway" / "gateway.sh", "schedule"], check=True, capture_output=True,
                           env={"HOME": folder, "PATH": f"{root}/bin:/usr/bin:/bin",
                                "GATEWAY_ENV": str(env_file), "GATEWAY_STATE": str(state)})
            lines = (root / "cron").read_text().splitlines()
        self.assertEqual(lines[0], "5 5 * * * mine")
        self.assertEqual(len(lines), 3)
        words = shlex.split(lines[1], comments=True)
        self.assertIn(f"GATEWAY_ENV={env_file}", words)
        self.assertIn(f"GATEWAY_STATE={state}", words)
        self.assertIn(f"{state}/bench.log", words)


if __name__ == "__main__":
    unittest.main()
