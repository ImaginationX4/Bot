import json
import os
import sqlite3
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from fastapi.testclient import TestClient

from server import create_app

PEOPLE = [{"name": "Alice", "role": "Leader"}, {"name": "Bo", "role": "Builder"}, {"name": "Cy", "role": "QA"}]


class ServerAPI(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.client, self.app = self.open_client()
        self.model = self.enterContext(patch("room.run_turn"))

    def open_client(self):
        app = create_app(self.folder)
        client = self.enterContext(TestClient(app))

        def close_rooms():
            if hasattr(app.state, "manager"):
                for room in app.state.manager._rooms.values():
                    room.db.close()
        self.addCleanup(close_rooms)
        return client, app

    def create(self, people=PEOPLE, title="", **options):
        response = self.client.post("/api/rooms", json={"people": people, "title": title, **options})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def state(self, room_id):
        response = self.client.get(f"/api/rooms/{room_id}/state")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_registry_persistence_and_failed_creation(self):
        result = self.client.get("/api/rooms")
        self.assertEqual((result.status_code, result.json()), (200, {"brand": "OpenBot", "rooms": []}))
        a, b = self.create(PEOPLE[:2], " 项目甲 "), self.create()
        self.assertEqual(a["title"], "项目甲")
        self.assertEqual(b["title"], "Alice · Bo · Cy")
        ids = [r["room_id"] for r in (b, a)]
        self.assertNotEqual(*ids)
        for room_id in ids:
            self.assertRegex(room_id, r"^[0-9a-f]{8}$")
        self.assertEqual(b, self.state(ids[0]))
        self.assertEqual(b["people"], [dict(p, is_leader=i == 0) for i, p in enumerate(PEOPLE)])
        for body in ({"people": PEOPLE[:1]}, {"people": [PEOPLE[0], PEOPLE[0]]}, {"title": "缺成员"}):
            self.assertEqual(self.client.post("/api/rooms", json=body).status_code, 400)
        with patch("server.os.replace", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.create(title="unsaved")
        self.assertEqual({d.name for d in (self.folder / "rooms").iterdir()}, set(ids))
        self.assertFalse((self.folder / "rooms.json.tmp").exists())
        entries = json.loads((self.folder / "rooms.json").read_text(encoding="utf-8"))
        for e in entries:
            self.assertEqual(e["rel_dir"], "rooms/" + e["id"])
        reopened, app = self.open_client()
        rooms = reopened.get("/api/rooms").json()["rooms"]
        self.assertEqual([r["id"] for r in rooms], ids)
        self.assertGreaterEqual(rooms[0]["created_at"], rooms[1]["created_at"])
        self.assertEqual(rooms[0]["people"], PEOPLE)
        self.assertEqual(set(rooms[0]), {"id", "title", "people", "created_at", "active", "running_tasks",
                                         "workspace_dir", "is_custom_workspace", "workspace_available"})
        self.assertTrue(all(r["active"] == "" and r["running_tasks"] == 0 for r in rooms))
        self.assertEqual(app.state.manager._rooms, {})

    def test_concurrent_creates_and_lazy_load(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(lambda i: self.create(title=str(i))["room_id"], range(4)))
        self.assertEqual(len(set(ids)), 4)
        reopened, app = self.open_client()
        self.assertEqual({r["id"] for r in reopened.get("/api/rooms").json()["rooms"]}, set(ids))
        with ThreadPoolExecutor(max_workers=4) as pool:
            instances = list(pool.map(app.state.manager.get_room, [ids[0]] * 4))
        self.assertTrue(all(room is instances[0] for room in instances))
        self.assertEqual(list(app.state.manager._rooms), [ids[0]])

    def test_chat_dispatch_wake_and_room_isolation(self):
        a, b = self.create(PEOPLE[:2])["room_id"], self.create()["room_id"]
        chat = f"/api/rooms/{a}/chat"
        self.assertEqual(self.client.post(chat, json={"text": " "}).status_code, 400)
        dispatch = '```task\n{"assignee":"Bo","goal":"Build site"}\n```'
        plan, build = Event(), Event()
        def model(folder, agent, prompt, show_tool, *, log_dir):
            if agent == "build":
                self.assertTrue(build.wait(5))
                return "Built"
            if "that you assigned to" in prompt:
                return "Finished"
            self.assertTrue(plan.wait(5))
            return dispatch
        self.model.side_effect = model

        def summary():
            return next(r for r in self.client.get("/api/rooms").json()["rooms"] if r["id"] == a)

        try:
            accepted = self.client.post(chat, json={"text": "Go"})
            self.assertEqual((accepted.status_code, accepted.json()), (202, {"ok": True}))
            self.assertEqual(summary()["active"], "Alice · Chat")
            plan.set()
            deadline = time.monotonic() + 5
            while summary()["running_tasks"] != 1:
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.01)
        finally:
            plan.set()
            build.set()
        deadline = time.monotonic() + 5
        while True:
            state = self.state(a)
            if not state["active"] and state["messages"][-1]["body"] == "Finished":
                break
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        messages = [("You", "Chat", "Go"), ("Alice", "Chat reply", dispatch),
                    ("Group", "TaskDispatch", "Dispatched Task #1 to Bo"), ("Group", "TaskResult", "[Task #1 | DONE] Built"),
                    ("Group", "TaskWake", "Waking Alice for Task #1"), ("Alice", "Chat reply", "Finished")]
        self.assertEqual(state["messages"], [dict(id=i, name=n, kind=k, body=s) for i, (n, k, s) in enumerate(messages, 1)])
        self.assertEqual(state["tasks"], [dict(id=1, assignee="Bo", assigner="Alice", goal="Build site", status="DONE",
                                              result="Built", depth=0, parent_id=None, failure_kind=None)])
        (self.folder / "rooms" / a / "work" / "a.html").write_bytes(b"Only A")
        self.assertEqual(self.state(a)["workspace_files"], [dict(path="a.html", project="a.html", size=6)])
        other = self.state(b)
        for key in ("messages", "tasks", "workspace_files", "workspace_projects"):
            self.assertEqual(other[key], [])
        response = self.client.get(f"/workspace/{a}/a.html")
        self.assertEqual((response.status_code, response.content), (200, b"Only A"))
        self.assertEqual(self.client.get(f"/workspace/{b}/a.html").status_code, 404)

    def test_workspace_listing_and_preview(self):
        room_id = self.create()["room_id"]
        work = self.folder / "rooms" / room_id / "work"
        for name in ("grokbot-site/index.html", "grokbot-site/a/style.css", "grokbot-site/.hidden", ".tmp/x.txt",
                     "opencode.jsonl", "grokbot-site/node_modules/pkg.js", "__pycache__/cache"):
            path = work / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"<p>OpenBot</p>")
        state = self.state(room_id)
        self.assertEqual(state["workspace_projects"], ["grokbot-site/"])
        self.assertEqual(state["workspace_files"], [dict(path="grokbot-site/" + p, project="grokbot-site", size=14)
                                                   for p in ("a/style.css", "index.html")])
        prefix = f"/workspace/{room_id}/"
        response = self.client.get(prefix + "grokbot-site/index.html")
        self.assertEqual((response.status_code, response.content), (200, b"<p>OpenBot</p>"))
        self.assertIn("text/html", response.headers["content-type"])
        for path, code in [("%2E%2E/group.db", 403), (".tmp/x.txt", 403), ("opencode.jsonl", 403),
                           ("grokbot-site/.hidden", 403), ("missing", 404), ("grokbot-site", 404)]:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(prefix + path).status_code, code)
        for bad in ("unknown", "a%21", "a" * 65):
            self.assertEqual(self.client.get(f"/api/rooms/{bad}/state").status_code, 404)
            self.assertEqual(self.client.post(f"/api/rooms/{bad}/chat", json={"text": "Go"}).status_code, 404)
            self.assertEqual(self.client.get(f"/workspace/{bad}/grokbot-site/index.html").status_code, 404)

    def test_workspace_limit_after_sorting(self):
        room_id = self.create()["room_id"]
        work = self.folder / "rooms" / room_id / "work"
        (work / "next-directory").mkdir()
        for i in reversed(range(502)):
            (work / f"{i:03}.txt").touch()
        visited = []
        walk = os.walk

        def counted_walk(root):
            for row in walk(root):
                visited.append(Path(row[0]))
                yield row

        with patch("room.os.walk", counted_walk):
            files = self.state(room_id)["workspace_files"]
        self.assertEqual(visited, [work.resolve()])
        self.assertEqual([f["path"] for f in files], [f"{i:03}.txt" for i in range(500)])

    def test_invalid_binding_leaves_no_room_and_blank_uses_isolated_workspace(self):
        before = set(self.folder.iterdir())
        for raw in ("relative", str(self.folder / "missing"), str(self.folder), str(self.folder.parent)):
            with self.subTest(raw=raw):
                response = self.client.post("/api/rooms", json={"people": PEOPLE, "work_dir": raw})
                self.assertEqual(response.status_code, 400)
                self.assertRegex(response.json()["detail"], r"[\u4e00-\u9fff]")
                self.assertEqual(set(self.folder.iterdir()), before)
        state = self.create(work_dir="  ")
        self.assertFalse(state["is_custom_workspace"])
        self.assertTrue(state["workspace_available"])
        self.assertEqual(Path(state["workspace_dir"]), self.folder.resolve() / "rooms" / state["room_id"] / "work")

    def test_bound_project_listing_preview_upload_and_cold_restart(self):
        project = Path(self.enterContext(TemporaryDirectory())).resolve()
        (project / "index.html").write_bytes(b"<p>local</p>")
        for name in (".git/config", ".env", ".tmp/run", ".venv/bin/tool", "node_modules/a.js", "venv/bin/tool",
                     "__pycache__/x.pyc", "dist/app.js", "build/out", "target/out", "opencode.jsonl"):
            path = project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        state = self.create(work_dir=f' "{project}" ')
        room_id = state["room_id"]
        expected = dict(workspace_dir=str(project), is_custom_workspace=True, workspace_available=True)
        client, app = self.open_client()
        summary, = client.get("/api/rooms").json()["rooms"]
        self.assertEqual(app.state.manager._rooms, {})
        route = f"/api/rooms/{room_id}"
        cold = client.get(route + "/state").json()
        for view in (state, summary, cold):
            self.assertEqual({k: view[k] for k in expected}, expected)
        self.assertEqual(cold["workspace_projects"], ["index.html"])
        self.assertEqual(cold["workspace_files"], [dict(path="index.html", project="index.html", size=12)])
        preview = f"/workspace/{room_id}/"
        response = client.get(preview + "index.html")
        self.assertEqual((response.status_code, response.content), (200, b"<p>local</p>"))
        for path in (".git/config", ".env", "opencode.jsonl", "%2e%2e/group.db", "%2e%2e%5cgroup.db"):
            with self.subTest(path=path):
                self.assertEqual(client.get(preview + path).status_code, 403)
        uploaded = client.post(route + "/workspace/upload", files={"files": ("hello.md", b"hello")})
        self.assertEqual(uploaded.status_code, 201, uploaded.text)
        self.assertEqual((project / "uploads/hello.md").read_bytes(), b"hello")

    def test_rooms_bound_to_one_project_keep_both_uploads(self):
        project = Path(self.enterContext(TemporaryDirectory())).resolve()
        rooms = [self.create(work_dir=str(project))["room_id"] for _ in range(2)]

        def upload(room_id):
            response = self.client.post(f"/api/rooms/{room_id}/workspace/upload",
                                        files={"files": ("report.md", room_id.encode())})
            self.assertEqual(response.status_code, 201, response.text)
            return response.json()["files"][0]["path"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            paths = list(pool.map(upload, rooms))
        self.assertCountEqual(paths, ["uploads/report.md", "uploads/report_1.md"])
        self.assertEqual([(project / path).read_bytes() for path in paths], [r.encode() for r in rooms])

    def test_missing_project_does_not_block_other_rooms_or_recreate_directory(self):
        parent = Path(self.enterContext(TemporaryDirectory())).resolve()
        project = parent / "project"
        project.mkdir()
        bound = self.create(work_dir=str(project))["room_id"]
        other = self.create()["room_id"]
        project.rmdir()
        client, app = self.open_client()
        rooms = {r["id"]: r for r in client.get("/api/rooms").json()["rooms"]}
        self.assertEqual(app.state.manager._rooms, {})
        self.assertFalse(rooms[bound]["workspace_available"])
        self.assertTrue(rooms[other]["workspace_available"])
        route = f"/api/rooms/{bound}"
        state = client.get(route + "/state").json()
        self.assertTrue(state["is_custom_workspace"])
        self.assertFalse(state["workspace_available"])
        self.assertEqual((state["workspace_files"], state["workspace_projects"]), ([], []))
        for response, status in ((client.get(f"/workspace/{bound}/index.html"), 404),
                                 (client.post(route + "/workspace/upload", files={"files": ("a.md", b"a")}), 404),
                                 (client.post(route + "/chat", json={"text": "Hello"}), 400)):
            self.assertEqual(response.status_code, status)
            self.assertIn("绑定目录不存在或已移动", response.json()["detail"])
        self.assertFalse(project.exists())
        self.assertEqual(client.get(f"/api/rooms/{other}/state").status_code, 200)
        project.mkdir()
        self.assertTrue(client.get(route + "/state").json()["workspace_available"])

    def test_import_legacy_in_place(self):
        with closing(sqlite3.connect(self.folder / "group.db")) as db, db:
            db.executescript("""CREATE TABLE people (id INTEGER PRIMARY KEY, name TEXT, role TEXT);
                                CREATE TABLE messages (name TEXT, kind TEXT, body TEXT);
                                INSERT INTO messages VALUES ('Bo','Chat reply','Archived reply');""")
            db.executemany("INSERT INTO people(name,role) VALUES (:name,:role)", PEOPLE[:2])
        client, app = self.open_client()
        rooms = client.get("/api/rooms").json()["rooms"]
        self.assertEqual([(r["id"], r["title"], r["people"]) for r in rooms], [("default", "默认群聊", PEOPLE[:2])])
        self.assertEqual(app.state.manager._rooms, {})
        self.assertEqual(json.loads((self.folder / "rooms.json").read_text(encoding="utf-8"))[0]["rel_dir"], ".")
        self.assertFalse((self.folder / "rooms").exists())
        state = client.get("/api/rooms/default/state").json()
        self.assertEqual(state["messages"], [dict(id=1, name="Bo", kind="Chat reply", body="Archived reply")])
        self.assertTrue(app.state.manager.get_room("default").work.samefile(self.folder / "work"))
