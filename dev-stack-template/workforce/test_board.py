import re
import tempfile
import unittest
from pathlib import Path

from board import create_app


class BoardTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        agents = self.root / "agents/research"
        agents.mkdir(parents=True)
        (agents / "researcher.md").write_text("---\nname: researcher\narea: Research\n---\nRole")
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
