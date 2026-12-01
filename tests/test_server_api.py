import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from server import create_app

PEOPLE = [{"name": "Alice", "role": "Leader"}, {"name": "Bo", "role": "Builder"}, {"name": "Cy", "role": "QA"}]


class ServerAPI(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        app = create_app(self.folder)
        self.client = self.enterContext(TestClient(app))
        self.state = self.client.get("/api/state")
        self.addCleanup(app.state.room.db.close)
        self.model = self.enterContext(patch("room.run_turn"))

    def test_state_and_group(self):
        self.assertEqual(self.state.status_code, 200)
        self.assertEqual(self.state.json(), {"brand": "OpenBot", "people": [], "messages": [], "active": "",
                                           "tasks": [], "workspace_projects": [], "workspace_files": []})
        invalid = self.client.post("/api/group", json={"people": PEOPLE[:1]})
        self.assertEqual((invalid.status_code, invalid.json()),
                         (400, {"detail": "Enter a name and role for each of 2 to 5 members."}))
        created = self.client.post("/api/group", json={"people": PEOPLE})
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json()["people"], [dict(p, is_leader=i == 0) for i, p in enumerate(PEOPLE)])
        self.assertEqual(created.json(), self.client.get("/api/state").json())
        duplicate = self.client.post("/api/group", json={"people": PEOPLE})
        self.assertEqual((duplicate.status_code, duplicate.json()),
                         (400, {"detail": "A group already exists. Reload the page to open it."}))

    def test_chat_dispatch_and_wake(self):
        invalid = self.client.post("/api/chat", json={"text": "Go"})
        self.assertEqual((invalid.status_code, invalid.json()),
                         (400, {"detail": "Create a group, then send a message when the conversation is idle."}))
        self.client.post("/api/group", json={"people": PEOPLE})
        dispatch = '```task\n{"assignee":"Bo","goal":"Build site"}\n```'
        self.model.side_effect = [dispatch, "Built", "Finished"]
        accepted = self.client.post("/api/chat", json={"text": "Go"})
        self.assertEqual((accepted.status_code, accepted.json()), (202, {"ok": True}))
        deadline = time.monotonic() + 5
        while True:
            state = self.client.get("/api/state").json()
            if state["active"] == "" and state["messages"][-1]["body"] == "Finished":
                break
            if time.monotonic() >= deadline:
                self.fail(f"Wake did not finish: {state}")
            time.sleep(0.01)
        messages = [("You", "Chat", "Go"), ("Alice", "Chat reply", dispatch),
                    ("Group", "TaskDispatch", "Dispatched Task #1 to Bo"), ("Group", "TaskResult", "[Task #1 | DONE] Built"),
                    ("Group", "TaskWake", "Waking Alice for Task #1"), ("Alice", "Chat reply", "Finished")]
        self.assertEqual(state["messages"], [dict(id=i, name=n, kind=k, body=b) for i, (n, k, b) in enumerate(messages, 1)])
        self.assertEqual(state["tasks"], [dict(id=1, assignee="Bo", assigner="Alice", goal="Build site", status="DONE",
                                              result="Built", depth=0, parent_id=None, failure_kind=None)])

    def test_workspace_listing_and_preview(self):
        work = self.folder / "work"
        for name in ("grokbot-site/index.html", "grokbot-site/a/style.css", "grokbot-site/.hidden", ".tmp/secret.txt",
                     "opencode.jsonl", "grokbot-site/node_modules/pkg.js", "__pycache__/cache"):
            path = work / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"<p>OpenBot</p>")
        state = self.client.get("/api/state").json()
        self.assertEqual(state["workspace_projects"], ["grokbot-site/"])
        self.assertEqual(state["workspace_files"], [dict(path="grokbot-site/" + p, project="grokbot-site", size=14)
                                                   for p in ("a/style.css", "index.html")])
        response = self.client.get("/workspace/grokbot-site/index.html")
        self.assertEqual((response.status_code, response.content), (200, b"<p>OpenBot</p>"))
        self.assertIn("text/html", response.headers["content-type"])
        for path, code in [("%2E%2E/group.db", 403), (".tmp/secret.txt", 403), ("opencode.jsonl", 403),
                           ("grokbot-site/.hidden", 403), ("missing", 404), ("grokbot-site", 404)]:
            with self.subTest(path=path):
                self.assertEqual(self.client.get("/workspace/" + path).status_code, code)

    def test_workspace_limit_after_sorting(self):
        for i in reversed(range(502)):
            (self.folder / "work" / f"{i:03}.txt").touch()
        files = self.client.get("/api/state").json()["workspace_files"]
        self.assertEqual([f["path"] for f in files], [f"{i:03}.txt" for i in range(500)])
