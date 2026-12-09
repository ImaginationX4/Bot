import json
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock, current_thread
from unittest.mock import patch

from room import Room, find_disallowed_path, list_workspace_projects, parse_tasks, run_turn


def block(body):
    return f"```task\n{body}\n```"


class TaskDispatch(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.room = Room(self.folder)
        self.addCleanup(self.room.db.close)
        self.room.create([("Lead", "planner"), ("Coder", "developer")])

    def test_parse_tasks(self):
        names = ["Lead", "Coder"]
        first = {"assignee": "Coder", "goal": "write report"}
        second = {"assignee": "Lead", "goal": "read report"}
        valid = block('{"assignee":" coder ", "goal":"write report"}')
        self.assertEqual(parse_tasks(valid, names), [first])
        invalid = ["{broken", "[]", '{"assignee":"Other","goal":"x"}', '{"assignee":"Lead","goal":" "}',
                   '{"goal":"x"}', '{"assignee":[],"goal":"x"}']
        reply = "\n".join([valid, *map(block, invalid), block(json.dumps(second))])
        self.assertEqual(parse_tasks(reply, names), [first, second])

    def test_run_turn_sets_private_temp_for_child_only(self):
        folder = self.room.work
        keys = ("TEMP", "TMP", "TMPDIR")
        parent_temp = {key: str(self.folder) for key in keys}
        with patch.dict(os.environ, {**parent_temp, "GROKBOT_TEST_MARKER": "inherited"}), \
                patch("room.shutil.which", return_value="opencode"), patch("room.subprocess.Popen") as popen:
            process = popen.return_value.__enter__.return_value
            process.stdout = ['{"type":"text","part":{"text":"done"}}', '{"type":"step_finish","part":{"reason":"stop"}}']
            process.wait.return_value = 0
            self.assertEqual(run_turn(folder, "build", "test", self.fail), "done")
            tmp_dir = folder / ".tmp"
            self.assertTrue(tmp_dir.is_dir())
            env = popen.call_args.kwargs["env"]
            self.assertEqual({key: env[key] for key in keys}, dict.fromkeys(keys, str(tmp_dir.resolve())))
            self.assertEqual(env["GROKBOT_TEST_MARKER"], "inherited")
            self.assertEqual({key: os.environ[key] for key in keys}, parent_temp)

    def test_chat_dispatches_build_and_continues_while_running(self):
        started, release = Event(), Event()
        goal = "Write a report for @Lead"
        plans, builds = [], []

        def model(folder, agent, prompt, show_tool, *, log_dir):
            if agent == "plan":
                plans.append(prompt)
                return block(json.dumps({"assignee": "Coder", "goal": goal})) if len(plans) == 1 else "Hello"
            payload, boundary = prompt.split("\n", 1)
            builds.append((folder, agent, json.loads(payload), boundary))
            show_tool("Write file\nreport.txt")
            started.set()
            if not release.wait(10):
                raise TimeoutError("build was not released")
            return "Report ready"

        with patch("room.run_turn", side_effect=model), patch("room.Thread.start", lambda chat: chat.run()):
            try:
                self.room.start("Private chat context")
                self.assertTrue(started.wait(3))
                _, _, active, tasks = self.room.snapshot()
                self.assertEqual((active, tasks[0]["status"]), ("", "RUNNING"))
                self.room.start("Another question")
                self.assertEqual(len(plans), 2)
                self.assertIn(f"[Task #1 | Coder | RUNNING] {goal}", plans[1])
            finally:
                release.set()
                self.room.wait_for_tasks()
        folder = self.room.work
        self.assertTrue(folder.is_dir())
        self.assertFalse((folder / "task-1").exists())
        boundary = ("You are running unattended inside an isolated workspace. "
                    "Never read or write any path outside the current working directory. "
                    "Put all temporary files and self-check artifacts inside the current directory.\n"
                    "The current directory is the shared workspace root. Work in the project subfolder "
                    "using the relative paths specified in the goal.")
        self.assertEqual(builds, [(folder, "build", {"name": "Coder", "role": "developer", "goal": goal}, boundary)])
        _, messages, _, tasks = self.room.snapshot()
        self.assertEqual((tasks[0]["status"], tasks[0]["result"], tasks[0]["work_dir"]), ("DONE", "Report ready", str(folder)))
        self.assertIn(("Coder", "Tool", "[Task #1] Write file\nreport.txt"), messages)
        self.assertIn(("Group", "TaskResult", "[Task #1 | DONE] Report ready"), messages)

    def test_failed_build(self):
        with patch("room.run_turn", side_effect=RuntimeError("build failed")):
            self.room.dispatch_task("Coder", "Write report")
            self.room.wait_for_tasks()
        _, messages, _, tasks = self.room.snapshot()
        self.assertEqual((tasks[0]["status"], tasks[0]["result"]), ("FAILED", "build failed"))
        self.assertIn(("Group", "TaskResult", "[Task #1 | FAILED] build failed"), messages)

    def test_disallowed_paths_and_safe_text(self):
        for path in [r"C:\Users\a\Desktop\site", "D:/proj", "../secret", r"..\secret", "site/../config",
                     r"site\..", "..", "~/test", r"~\test", r"\\server\share\site",
                     "/Users/a/b", "/home/a", "/etc/hosts", "/tmp/file", "/var/log"]:
            with self.subTest(path=path):
                self.assertEqual(find_disallowed_path(f'Write to "{path}"'), path)
        for goal in ["grokbot-site/css/style.css", "A/B test", "src/home/page", "site/.../foo",
                     "file..txt", "theme~/style.css", "https://example.com/a/b",
                     "HTTPS://example.com/a/../b?ref=D:/proj", "See https://example.com/~/etc/hosts"]:
            with self.subTest(goal=goal):
                self.assertIsNone(find_disallowed_path(goal))
        self.assertEqual(find_disallowed_path("Read https://example.com/a/b then write /tmp/data"), "/tmp/data")

    def test_rejected_task_never_enqueues_and_other_blocks_can_dispatch(self):
        bad = block(json.dumps({"assignee": "Coder", "goal": r"Build in C:\Users\a\Desktop\site"}))
        good = block(json.dumps({"assignee": "Coder", "goal": "Build project-name/index.html"}))
        with patch("room.Thread.start", lambda chat: chat.run()), patch.object(self.room._task_queue, "put") as enqueue:
            with patch("room.run_turn", return_value=bad):
                self.room.start("Build the site")
            _, messages, active, tasks = self.room.snapshot()
            self.assertEqual((active, tasks), ("", []))
            enqueue.assert_not_called()
            name, kind, message = messages[-1]
            self.assertEqual((name, kind), ("Group", "TaskRejected"))
            self.assertIn("outside the workspace", message)
            self.assertIn("project-name/index.html", message)
            with patch("room.run_turn", side_effect=[bad + "\n" + good + "\n@Coder", "Understood"]):
                self.room.start("Try again")
            enqueue.assert_called_once_with(1)
            _, messages, _, tasks = self.room.snapshot()
            self.assertEqual([t["goal"] for t in tasks], ["Build project-name/index.html"])
            self.assertEqual(messages[-1], ("Coder", "Chat reply", "Understood"))

    def test_shared_workspace_handoff_and_inventory(self):
        root = self.room.work
        (root / ".tmp").mkdir()
        (root / ".hidden").touch()
        (root / "opencode.jsonl").touch()
        self.assertEqual(list_workspace_projects(root), [])
        with patch("room.Thread.start", lambda chat: chat.run()), patch("room.run_turn", return_value="Ready") as chat:
            self.room.start("What is here?")
            self.assertIn("Workspace directories/files: (empty)", chat.call_args.args[2])

        def build(folder, mode, prompt, show_tool, *, log_dir):
            page = folder / "grokbot-site" / "index.html"
            goal = json.loads(prompt.splitlines()[0])["goal"]
            if goal == "Create grokbot-site/index.html":
                page.parent.mkdir()
                page.write_text("draft", encoding="utf-8")
            else:
                page.write_text(page.read_text(encoding="utf-8") + " revised", encoding="utf-8")
            return "Done"

        with patch("room.run_turn", side_effect=build) as model:
            self.room.dispatch_task("Coder", "Create grokbot-site/index.html")
            self.room.dispatch_task("Lead", "Revise grokbot-site/index.html")
            self.room.wait_for_tasks()
        self.assertEqual([c.args[:2] for c in model.call_args_list], [(root, "build")] * 2)
        self.assertEqual([(t["work_dir"], t["status"]) for t in self.room.snapshot()[3]], [(str(root), "DONE")] * 2)
        self.assertEqual((root / "grokbot-site" / "index.html").read_text(encoding="utf-8"), "draft revised")
        (root / "README.txt").touch()
        self.assertEqual(list_workspace_projects(root), ["README.txt", "grokbot-site/"])
        with patch("room.Thread.start", lambda chat: chat.run()), patch("room.run_turn", return_value="Found it") as chat:
            self.room.start("What is here now?")
            prompt = chat.call_args.args[2]
            self.assertIn("Workspace directories/files: README.txt, grokbot-site/", prompt)
            self.assertIn("All tasks share one workspace root.", prompt)
            self.assertIn("NEVER put absolute paths", prompt)

    def test_builds_run_fifo_without_overlap(self):
        events = []
        lock = Lock()
        active = 0
        started, release = Event(), Event()

        def build(folder, agent, prompt, show_tool, *, log_dir):
            nonlocal active
            task_id = {"First": 1, "Second": 2}[json.loads(prompt.splitlines()[0])["goal"]]
            with lock:
                active += 1
                self.assertLessEqual(active, 1)
                events.append((task_id, "start"))
            self.assertIs(current_thread(), self.room._worker_thread)
            if task_id == 1:
                started.set()
                self.assertTrue(release.wait(3))
            time.sleep(0.05)
            with lock:
                events.append((task_id, "end"))
                active -= 1
            return "done"

        with patch("room.run_turn", side_effect=build):
            first = self.room.dispatch_task("Coder", "First")
            try:
                self.room.dispatch_task("Coder", "Second")
                self.assertTrue(started.wait(3))
                self.assertEqual([(t["id"], t["status"]) for t in self.room.snapshot()[3]],
                                 [(2, "PENDING"), (1, "RUNNING")])
            finally:
                release.set()
                self.room.wait_for_tasks()
            self.room.run_task(first)  # A duplicate claim after completion must do nothing.
        self.assertEqual(events, [(1, "start"), (1, "end"), (2, "start"), (2, "end")])
        self.assertEqual([t["status"] for t in self.room.snapshot()[3]], ["DONE", "DONE"])

    def test_worker_continues_after_uncaught_task_exception(self):
        run_task = self.room.run_task

        def fail_first(task_id):
            if task_id == 1:
                raise RuntimeError("unexpected worker error")
            run_task(task_id)

        with patch.object(self.room, "run_task", side_effect=fail_first), patch("room.run_turn", return_value="second result"):
            self.room.dispatch_task("Coder", "First")
            self.room.dispatch_task("Coder", "Second")
            self.room.wait_for_tasks()
        self.assertEqual([(t["id"], t["status"], t["result"]) for t in self.room.snapshot()[3]],
                         [(2, "DONE", "second result"), (1, "FAILED", "unexpected worker error")])
        self.assertTrue(self.room._worker_thread.is_alive())

    def test_restart_recovers_only_unfinished_tasks(self):
        with self.room.db:
            self.room.db.executemany("INSERT INTO tasks(assignee,goal,status,result,work_dir) VALUES ('Coder','x',?,'old','dir')",
                                     [(s,) for s in ("DONE", "FAILED", "RUNNING", "PENDING")])
        reopened = Room(self.folder)
        self.addCleanup(reopened.db.close)
        self.assertEqual([(t["status"], t["result"]) for t in reopened.snapshot()[3]],
                         [("FAILED", "App restarted before task finished.")] * 2 + [("FAILED", "old"), ("DONE", "old")])
