"""Ranking and routing rules of the home gateway (no network, no Docker)."""
import importlib.util
from pathlib import Path
import sqlite3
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
        self.assertEqual(rank.order(["bad", "new", "down", "ok"], scores), ["ok", "down", "new", "bad"])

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
    def config(self, env=KEYS, listed=None, allow_paid=True):
        return rank.build_config(BASE, rank.free_models(CATALOG, env, listed or {}), {}, allow_paid=allow_paid)

    def test_paid_models_are_absent_unless_switched_on(self):
        config, groups = rank.build_config(BASE, rank.free_models(CATALOG, KEYS, {}), {})
        names = {item["model_name"] for item in config["model_list"]}
        self.assertEqual({name for name in names if not name.startswith("free-")}, {"auto"})
        for item in config["model_list"]:
            model = item["litellm_params"]["model"]
            self.assertFalse(model.startswith("bedrock/"), model)
            if model.startswith("openrouter/"):
                self.assertTrue(model.endswith(":free"), model)
        router = config["router_settings"]
        targets = [name for item in router["fallbacks"] for chain in item.values() for name in chain]
        self.assertLessEqual({*targets, *router["model_group_alias"].values()}, names)
        self.assertNotIn("private-auto", groups)
        with self.assertRaises(SystemExit):
            self.config(env={}, allow_paid=False)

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
        self.assertTrue(groups["auto"][0].startswith("private-"))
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

    def test_spent_shared_allowance_is_not_held_against_a_model(self):
        for detail, recorded in (("free-models-per-day", 0), ("busy upstream", 1)):
            with mock.patch.object(rank, "ask", return_value=("limited", None, detail)), mock.patch("builtins.print"):
                rank.bench(self.conn, "k", {"m": "openrouter"}, CATALOG, False)
            self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM results").fetchone()[0], recorded)


if __name__ == "__main__":
    unittest.main()
