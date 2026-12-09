from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from board import create_app
import coding
import comparisons
from coding_worker import run_kit, run_once as run_coding_once
from research_worker import ResearchError, research, run_comparison, run_once, write_report
import runs
import task_store


class BoardTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        agents = self.root / "agents/research"
        agents.mkdir(parents=True)
        (agents / "researcher.md").write_text("---\nname: researcher\narea: Research\n---\nRole")
        (agents / "deep-researcher.md").write_text("---\nname: deep-researcher\narea: Research\n---\nRole")
        (agents / "feature-implementer.md").write_text("---\nname: feature-implementer\narea: Coding\n---\nRole")
        self.database = self.root / "board.db"
        self.client = create_app(self.database, self.root).test_client()
        self.form = self.new_form()

    def new_form(self):
        html = self.client.get("/").get_data(as_text=True)
        fields = dict(re.findall(r'name="(csrf|submission)" value="([^"]+)"', html))
        return dict(fields, title="Sources", brief="Find sources", agent="researcher")

    def test_replay_approval_revision_and_restart(self):
        url = self.client.post("/tasks", data=self.form).location
        self.assertEqual(url, "/tasks/1")
        self.assertEqual(self.client.post("/tasks", data=self.form).location, url)
        self.assertEqual(self.client.post("/tasks", data=dict(self.form, title="Other")).status_code, 409)
        fields = dict(csrf=self.form["csrf"], version=1, action="approve")
        self.assertEqual(self.client.post(url + "/brief", data=fields).status_code, 303)
        self.assertIn("· Ready", self.client.get(url).get_data(as_text=True))
        fields.update(action="revise", brief="Find two sources")
        self.assertEqual(self.client.post(url + "/brief", data=fields).status_code, 303)
        self.assertEqual(self.client.post(url + "/brief", data=fields).status_code, 409)
        client = create_app(self.database, self.root).test_client()
        html = client.get(url).get_data(as_text=True)
        for text in ["· Draft", "Approved ·", "Find two sources", "Version 2", "Find sources"]:
            self.assertIn(text, html)
        self.assertEqual(client.get("/").get_data(as_text=True).count('href="/tasks/1"'), 1)

    def test_accepts_full_length_unicode_and_multiline_briefs(self):
        brief = "研" * 8000
        response = self.client.post("/tasks", data=dict(self.form, brief=brief))
        self.assertEqual(response.status_code, 303)
        url = response.location
        self.assertIn(brief, self.client.get(url).get_data(as_text=True))

        multiline = "Research\n" * 888 + "sources."
        self.assertEqual(len(multiline), 8000)
        fields = dict(csrf=self.form["csrf"], version=1, action="revise",
                      brief=multiline.replace("\n", "\r\n"))
        self.assertEqual(self.client.post(url + "/brief", data=fields).status_code, 303)
        self.assertIn(multiline, self.client.get(url).get_data(as_text=True))

        fields.update(version=2, brief="研" * 8001)
        self.assertEqual(self.client.post(url + "/brief", data=fields).status_code, 400)

    def test_folder_boards_share_tasks_and_scope_placement(self):
        legacy = self.client.post("/tasks", data=self.form)
        self.assertEqual(legacy.location, "/tasks/1")
        projects = [("owner", "folder-a"), ("owner", "folder-b")]
        self.assertEqual(task_store.project_board(self.database, *projects[0])["unfiled"],
                         [{"id": 1, "title": "Sources"}])

        def attach(project):
            return task_store.file_existing(self.database, *project, 1)

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(attach, projects))
        self.assertEqual(sum(outcomes), 1)
        assigned, other = projects if outcomes[0] else reversed(projects)
        self.assertTrue(attach(assigned))
        self.assertFalse(task_store.move(self.database, *other, 1, "done"))
        self.assertFalse(task_store.move(self.database, "other-owner", assigned[1], 1, "done"))
        for stage in task_store.STAGES:
            self.assertTrue(task_store.move(self.database, *assigned, 1, stage))
            board = task_store.project_board(self.database, *assigned)
            self.assertEqual(board["cards"][0]["stage"], stage)
            self.assertEqual(board["unfiled"], [])

        with closing(runs.connect(self.database)) as conn:
            form = (str(uuid4()), "New card", "Do the work", "researcher")
            card = task_store.create(conn, *form, project=other)
            self.assertEqual(task_store.create(conn, *form, project=other), card)
            with self.assertRaises(task_store.TaskConflict):
                task_store.create(conn, *form, project=assigned)

        self.assertIn("Do the work", self.client.get(f"/tasks/{card}").get_data(as_text=True))
        self.assertEqual(task_store.project_board(self.database, *other)["cards"],
                         [{"id": card, "title": "New card", "agent": "researcher",
                           "brief": "Do the work", "stage": "todo"}])

    def research_task(self):
        return self.client.post("/tasks", data=dict(self.new_form(), agent=runs.AGENT)).location

    def test_public_research_is_queued_once_and_attaches_a_report(self):
        url = self.research_task()
        fields = dict(csrf=self.form["csrf"], version=1, public="yes")
        self.assertEqual(self.client.post(url + "/runs", data=fields).status_code, 409)
        self.client.post(url + "/brief", data=dict(fields, action="approve"))
        self.assertEqual(self.client.post(url + "/runs", data=dict(fields, public="")).status_code, 400)
        for _ in range(2):
            self.assertEqual(self.client.post(url + "/runs", data=fields).status_code, 303)
        self.assertIn("Brief version 1 · Queued", self.client.get(url).get_data(as_text=True))

        def perform(run):
            self.assertIn("Brief version 1 · Running", self.client.get(url).get_data(as_text=True))
            return research(run, "Research role", "search-key", "http://localhost/completions", "gateway-key")

        with patch("research_worker.post_json", side_effect=[
            {"results": [{"url": "https://example.org/evidence", "title": "Evidence", "excerpts": ["Example"]}]},
            {"choices": [{"finish_reason": "stop", "message": {"content": "Findings [1]."}}]},
        ]) as post:
            self.assertTrue(run_once(self.database, perform))
            self.assertFalse(run_once(self.database, perform))
            payload = post.call_args.args[3]
            self.assertEqual(payload["model"], "private-general")
            self.assertTrue(payload["disable_fallbacks"])

        restarted = create_app(self.database, self.root).test_client()
        html = restarted.get(url).get_data(as_text=True)
        self.assertIn("Brief version 1 · Succeeded", html)
        self.assertIn("Findings [1].", html)
        self.assertIn("https://example.org/evidence", html)

    def test_run_claim_is_exclusive_and_expired_output_is_discarded(self):
        url = self.research_task()
        fields = dict(csrf=self.form["csrf"], version=1, public="yes")
        self.client.post(url + "/brief", data=dict(fields, action="approve"))
        self.client.post(url + "/runs", data=fields)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(runs.claim, [self.database, self.database]))
        claimed = [run for run in results if run is not None]
        self.assertEqual(len(claimed), 1)
        with patch("runs.time.time", return_value=10**10):
            runs.finish(self.database, claimed[0]["id"], report="Late output")
        html = self.client.get(url).get_data(as_text=True)
        self.assertIn("Brief version 1 · Failed", html)
        self.assertIn("run deadline", html)
        self.assertNotIn("Late output", html)

    def test_gateway_error_is_visible_and_never_retried_elsewhere(self):
        url = self.research_task()
        fields = dict(csrf=self.form["csrf"], version=1, public="yes")
        self.client.post(url + "/brief", data=dict(fields, action="approve"))
        self.client.post(url + "/runs", data=fields)
        with patch("research_worker.post_json", side_effect=[
            {"results": [{"url": "https://example.org/evidence", "title": "Evidence", "excerpts": ["Example"]}]},
            ResearchError("LiteLLM private-general returned HTTP 503."),
        ]) as post:
            self.assertTrue(run_once(self.database, lambda run: research(
                run, "Research role", "search-key", "http://localhost/completions", "gateway-key"
            )))
            self.assertEqual(post.call_count, 2)
        self.assertIn("LiteLLM private-general returned HTTP 503.",
                      self.client.get(url).get_data(as_text=True))

    def test_retry_reuses_approved_brief_and_retains_each_attempt(self):
        url = self.research_task()
        fields = dict(csrf=self.form["csrf"], version=1, public="yes")
        self.client.post(url + "/brief", data=dict(fields, action="approve"))
        self.client.post(url + "/runs", data=fields)
        self.assertEqual(self.client.post(url + "/runs", data=dict(fields, retry_of=1)).status_code, 409)
        failed = runs.claim(self.database)
        runs.finish(self.database, failed["id"], error="Gateway unavailable")

        retry = dict(fields, retry_of=failed["id"])
        self.assertEqual(self.client.post(url + "/runs", data=retry).status_code, 303)
        self.assertEqual(self.client.post(url + "/runs", data=retry).status_code, 303)
        attempt = runs.claim(self.database)
        self.assertNotEqual(attempt["id"], failed["id"])
        self.assertEqual(attempt["body"], failed["body"])
        self.assertIsNone(runs.claim(self.database))
        runs.finish(self.database, attempt["id"], report="Recovered [1].")

        detail = self.client.get(url).get_data(as_text=True)
        for fragment in ["Gateway unavailable", "Recovered [1].", "Retry of run 1", "Run 2"]:
            self.assertIn(fragment, detail)
        board = self.client.get("/").get_data(as_text=True)
        self.assertEqual(board.count('href="/tasks/1"'), 1)
        self.assertIn("Succeeded · Brief v1", board)

        self.client.post(url + "/brief", data=dict(fields, action="revise", brief="New brief"))
        self.assertEqual(self.client.post(url + "/runs", data=retry).status_code, 409)

    def test_upgrades_existing_runs_and_preserves_retry_history(self):
        url = self.research_task()
        fields = dict(csrf=self.form["csrf"], version=1, public="yes")
        self.client.post(url + "/brief", data=dict(fields, action="approve"))
        with runs.connect(self.database) as conn:
            conn.executescript("""
                DROP TABLE research_runs;
                CREATE TABLE research_runs (
                    id INTEGER PRIMARY KEY, task_id INTEGER NOT NULL, version INTEGER NOT NULL,
                    status TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    lease_until INTEGER, report TEXT, error TEXT, UNIQUE(task_id, version),
                    FOREIGN KEY(task_id, version) REFERENCES briefs(task_id, version)
                );
                CREATE UNIQUE INDEX active_research_per_task
                ON research_runs(task_id) WHERE status IN ('queued', 'running');
                INSERT INTO research_runs (id, task_id, version, status, error)
                VALUES (17, 1, 1, 'failed', 'Original failure');
            """)
        upgraded = create_app(self.database, self.root).test_client()
        detail = upgraded.get(url).get_data(as_text=True)
        self.assertIn("Original failure", detail)
        csrf = re.search(r'name="csrf" value="([^"]+)"', detail).group(1)
        self.assertEqual(upgraded.post(url + "/runs",
                         data=dict(fields, csrf=csrf, retry_of=17)).status_code, 303)
        self.assertEqual(runs.claim(self.database)["id"], 18)
        runs.finish(self.database, 18, report="Migrated result [1].")
        restarted = create_app(self.database, self.root).test_client()
        detail = restarted.get(url).get_data(as_text=True)
        self.assertIn("Original failure", detail)
        self.assertIn("Migrated result [1].", detail)

    def test_coding_workflow_uses_isolated_checkout_and_explicit_apply(self):
        repo = self.root / "project"
        repo.mkdir()
        coding.git(repo, "init", "-q")
        original = repo / "notes.txt"
        original.write_text("Before\n")
        coding.git(repo, "add", "--", "notes.txt")
        coding.git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.org",
                   "commit", "-qm", "Initial")
        kit = self.root / "kit"
        supervisor = kit / "template/.claude/god/worker/run.py"
        supervisor.parent.mkdir(parents=True)
        supervisor.write_text(
            "import subprocess\n"
            "def require_linux_workspace(root): pass\n"
            "def execute(args, root, record):\n"
            "    assert args.single and args.brief == 'Change the notes.'\n"
            "    (root / 'notes.txt').write_text('After\\n')\n"
            "    patch = subprocess.check_output(['git', 'diff'], cwd=root)\n"
            "    subprocess.check_call(['git', 'checkout', '--', 'notes.txt'], cwd=root)\n"
            "    (record / 'changes.patch').write_bytes(patch)\n"
            "    (record / 'report.txt').write_text('Test: fixture executed.')\n"
        )
        self.client = create_app(self.database, self.root, repo).test_client()
        self.form = self.new_form()
        url = self.client.post("/tasks", data=dict(
            self.form, agent=coding.AGENT, brief="Change the notes."
        )).location
        fields = dict(csrf=self.form["csrf"], version=1)
        self.assertEqual(self.client.post(url + "/coding", data=fields).status_code, 409)
        self.client.post(url + "/brief", data=dict(fields, action="approve"))
        for _ in range(2):
            self.assertEqual(self.client.post(url + "/coding", data=fields).status_code, 303)
        self.assertTrue(run_coding_once(self.database, repo, lambda job: run_kit(kit, repo, job, self.root)))
        self.assertFalse(run_coding_once(self.database, repo, lambda job: run_kit(kit, repo, job, self.root)))
        self.assertEqual(original.read_text(), "Before\n")
        detail = self.client.get(url).get_data(as_text=True)
        self.assertIn("Test: fixture executed.", detail)
        self.assertIn("+After", detail)
        self.assertIn("Apply and stage patch", detail)
        digest = re.search(r'name="patch_digest" value="([^"]+)"', detail).group(1)
        approve = dict(csrf=fields["csrf"], patch_digest=digest)
        apply_url = url + "/coding/1/apply"
        self.assertEqual(self.client.post(apply_url, data=dict(approve, patch_digest="wrong")).status_code, 409)
        original.write_text("Owner edited the file.\n")
        self.assertEqual(self.client.post(apply_url, data=approve).status_code, 409)
        self.assertEqual(original.read_text(), "Owner edited the file.\n")
        original.write_text("Before\n")
        # A different clean HEAD also invalidates the approval.
        coding.git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.org",
                   "commit", "--allow-empty", "-qm", "Moved")
        self.assertEqual(self.client.post(apply_url, data=approve).status_code, 409)
        subprocess.run(["git", "-C", str(repo), "checkout", "-q", "--detach", "HEAD^"], check=True)
        for _ in range(2):
            self.assertEqual(self.client.post(apply_url, data=approve).status_code, 303)
        self.assertEqual(original.read_text(), "After\n")
        self.assertIn(b"+After", coding.git(repo, "diff", "--cached"))
        self.assertIn("· Applied", self.client.get(url).get_data(as_text=True))

    def compare_task(self):
        url = self.research_task()
        form = dict(csrf=self.form["csrf"], version=1, public="yes")
        self.assertEqual(self.client.post(url + "/comparisons", data=form).status_code, 409)
        self.client.post(url + "/brief", data=dict(form, action="approve"))
        self.assertEqual(self.client.post(url + "/comparisons", data=dict(form, public="")).status_code, 400)
        for _ in range(2):
            self.assertEqual(self.client.post(url + "/comparisons", data=form).status_code, 303)
        return url

    def test_comparison_reuses_exact_prompt_and_preserves_partial_result(self):
        url = self.compare_task()
        evidence = [{"id": 1, "url": "https://example.org/source", "title": "Evidence", "excerpt": "One fact."}]
        requests = {}

        def dispatch(service, endpoint, headers, payload, timeout):
            route = payload["model"]
            requests[route] = payload
            if route == "private-reasoner":
                raise ResearchError("LiteLLM private-reasoner returned HTTP 503.")
            return {"model": "observed-general", "choices": [
                {"finish_reason": "stop", "message": {"content": "Findings [1]."}},
            ]}

        def write(brief, role, sources, route):
            return write_report(brief, role, sources, route, "http://localhost/completions", "test-key")

        with patch("research_worker.post_json", side_effect=dispatch), patch(
            "research_worker.collect_sources", return_value=evidence
        ) as search:
            self.assertTrue(run_comparison(self.database, "role", search, write))
            self.assertFalse(run_comparison(self.database, "role", search, write))
            search.assert_called_once_with("Sources", "Find sources")

        general, reasoner = (requests[route] for route in comparisons.MODELS)
        self.assertEqual(general["messages"], reasoner["messages"])
        self.assertTrue(general["disable_fallbacks"] and reasoner["disable_fallbacks"])
        reread = create_app(self.database, self.root, open_webui_key="bridge-key").test_client()
        html = reread.get(url).get_data(as_text=True)
        for fragment in ("· Partial", "HTTP 503", "LIM-1-V1"):
            self.assertIn(fragment, html)
        self.assertEqual(reread.get("/open-webui/v1/models").status_code, 401)
        headers = {"Authorization": "Bearer bridge-key"}
        self.assertEqual(len(reread.get("/open-webui/v1/models", headers=headers).json["data"]), 2)
        body = {"model": "workforce-private-general", "messages": [{"role": "user", "content": "LIM-1-V1"}]}
        self.assertEqual(reread.post("/open-webui/v1/chat/completions", json=body).status_code, 401)
        res = reread.post("/open-webui/v1/chat/completions", headers=headers, json=body)
        answer = res.json["choices"][0]["message"]["content"]
        self.assertIn("observed-general", answer)
        self.assertIn("https://example.org/source", answer)
        body.update(model="workforce-private-reasoner", stream=True)
        res = reread.post("/open-webui/v1/chat/completions", headers=headers, json=body)
        self.assertIn(b"HTTP 503", res.data)
        self.assertIn(b"data: [DONE]", res.data)

    def test_successful_comparison_saves_preference_after_refresh(self):
        url = self.compare_task()
        self.assertTrue(run_comparison(self.database, "role", lambda *_: ["evidence"],
                                       lambda brief, role, sources, route: ("Report [1].", route)))
        response = self.client.post(url + "/comparisons/1/verdict", data={
            "csrf": self.form["csrf"], "verdict": "tie", "reason": "Both answered the brief.",
        })
        self.assertEqual(response.status_code, 303)
        html = create_app(self.database, self.root).test_client().get(url).get_data(as_text=True)
        self.assertIn('value="tie" selected', html)
        self.assertIn("Both answered the brief.", html)

    def test_private_project_and_input_boundaries(self):
        self.assertEqual(self.client.post("/tasks", data=dict(self.form, csrf="bad")).status_code, 403)
        self.assertEqual(self.client.post("/tasks", data=dict(self.form, agent="missing")).status_code, 400)
        self.assertEqual(self.client.get("/", headers={"Host": "untrusted.example"}).status_code, 400)
        self.client.post("/tasks", data=dict(self.form, title="<script>alert(1)</script>"))
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn("&lt;script&gt;", html)
        other = create_app(self.root / "other.db", self.root).test_client()
        self.assertEqual(other.get("/tasks/1").status_code, 404)
        self.assertNotIn("alert(1)", other.get("/").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
