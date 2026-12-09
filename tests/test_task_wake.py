import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread, current_thread
from unittest.mock import patch

from room import MAX_WAKE_DEPTH, Room, TaskTimeout


def assignment(goal):
    return "```task\n" + json.dumps({"assignee": "Coder", "goal": goal}) + "\n```"


class TaskWake(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.room = Room(self.folder)
        self.addCleanup(self.room.db.close)
        self.room.create([("Lead", "planner"), ("Coder", "developer"), ("QA", "reviewer")])
        self.chats = []

        def thread(**kwargs):
            instance = Thread(**kwargs)
            if kwargs.get("name") != "task-worker":
                self.chats.append(instance)
            return instance

        self.enterContext(patch("room.Thread", side_effect=thread))

    def settle(self):
        # A completed build can start a chat, which can dispatch another build.
        joined = 0
        while True:
            self.room.wait_for_tasks()
            if joined == len(self.chats):
                return self.room.snapshot()
            chat = self.chats[joined]
            chat.join(5)
            self.assertFalse(chat.is_alive(), "chat did not finish")
            joined += 1

    def test_handoffs_use_actual_speaker_and_inherit_wake_parent(self):
        prompts = []
        replies = iter(["@QA", assignment("prepare"), "@Lead please check", assignment("revise"), "All done."])

        def model(folder, mode, prompt, show_tool, *, log_dir):
            if mode == "build":
                return "output for " + json.loads(prompt.splitlines()[0])["goal"]
            prompts.append(prompt)
            return next(replies)

        with patch("room.run_turn", side_effect=model):
            self.room.start("Begin")
            _, messages, active, tasks = self.settle()
        self.assertEqual(active, "")
        self.assertEqual([(t["assigner"], t["depth"], t["parent_id"], t["failure_kind"]) for t in reversed(tasks)],
                         [("QA", 0, None, None), ("Lead", 1, 1, None)])
        self.assertEqual([body for _, kind, body in messages if kind == "TaskWake"],
                         ["Waking QA for Task #1", "Waking Lead for Task #2"])
        self.assertEqual([p.split(".")[0] for p in prompts], ["You are Lead", "You are QA", "You are QA", "You are Lead", "You are Lead"])
        self.assertIn("Task #1 that you assigned to Coder has finished with status DONE.\nGoal: prepare\nResult: output for prepare", prompts[2])
        self.assertIn("Check the current task board first: do not duplicate tasks that are already PENDING or RUNNING", prompts[2])
        self.assertNotIn("You assigned this task, so you own the follow-up.", prompts[3])

    def test_timeout_wakes_assigner_with_splitting_advice(self):
        with patch("room.run_turn", side_effect=[TaskTimeout("deadline"), "I will split it."]) as model:
            self.room.dispatch_task("Coder", "Large job", assigner="QA")
            _, messages, _, tasks = self.settle()
        self.assertEqual((tasks[0]["status"], tasks[0]["failure_kind"]), ("FAILED", "timeout"))
        self.assertIn(("Group", "TaskWake", "Waking QA for Task #1"), messages)
        prompt = model.call_args_list[1].args[2]
        self.assertTrue(prompt.startswith("You are QA."))
        self.assertIn("status FAILED.\nGoal: Large job\nResult: deadline", prompt)
        self.assertIn("Consider splitting it into smaller tasks or making the goal more specific.", prompt)

    def test_terminal_notifications_without_a_wake(self):
        user = "\n(No automatic follow-up: this failure needs the user.)"
        limit = "\n(Automatic follow-up limit reached; waiting for the user.)"
        cases = [("QA", 0, "error", user), ("QA", 3, "error", user), ("QA", 3, "timeout", limit),
                 (None, 0, "done", ""), (None, 0, "error", ""), (None, 3, "timeout", ""), ("Absent", 0, "done", "")]

        def model(folder, mode, prompt, show_tool, *, log_dir):
            goal = json.loads(prompt.split("\n", 1)[0])["goal"]
            if goal == "error":
                raise RuntimeError("timed out")  # Wording alone must not trigger a timeout wake.
            if goal == "timeout":
                raise TaskTimeout("timed out")
            return "done"

        with patch("room.run_turn", side_effect=model) as turns:
            for assigner, depth, goal, _ in cases:
                self.room.dispatch_task("Coder", goal, assigner=assigner, depth=depth)
            _, messages, _, tasks = self.settle()
        self.assertEqual([c.args[1] for c in turns.call_args_list], ["build"] * len(cases))
        self.assertFalse(any(k == "TaskWake" for _, k, _ in messages))
        results = [b for _, k, b in messages if k == "TaskResult"]
        self.assertEqual(len(results), len(cases))
        for task, (_, _, goal, suffix), body in zip(reversed(tasks), cases, results):
            status, result = ("DONE", "done") if goal == "done" else ("FAILED", "timed out")
            self.assertEqual((task["status"], task["result"], task["failure_kind"]),
                             (status, result, None if goal == "done" else goal))
            self.assertEqual(body, f"[Task #{task['id']} | {status}] {result}{suffix}")

    def test_fifo_reserves_next_speaker_before_starting_thread_outside_lock(self):
        user_started, release_user, reserved, release_launch = (Event() for _ in range(4))
        plan_threads = []
        start_thread = Thread.start

        def pause_at_first_handoff(thread):
            if current_thread() is self.chats[0]:
                reserved.set()
                self.assertTrue(release_launch.wait(5))
            start_thread(thread)

        def model(folder, mode, prompt, show_tool, *, log_dir):
            if mode == "plan":
                plan_threads.append(current_thread())
                if len(plan_threads) == 1:
                    user_started.set()
                    self.assertTrue(release_user.wait(5))
            return "Finished."

        with patch("room.run_turn", side_effect=model), patch.object(Thread, "start", pause_at_first_handoff):
            try:
                self.room.start("Hold the floor")
                self.assertTrue(user_started.wait(3))
                self.room.dispatch_task("Coder", "First", assigner="QA")
                self.room.dispatch_task("Coder", "Second", assigner="Lead")
                self.room.wait_for_tasks()
                self.assertEqual(len(plan_threads), 1)
                release_user.set()
                self.assertTrue(reserved.wait(3))
                self.assertTrue(self.room.lock.acquire(timeout=2), "thread startup still holds room.lock")
                try:
                    self.assertEqual(self.room.active, "QA · Chat")
                    with self.assertRaises(ValueError):
                        self.room.start("Try to take the reserved turn")
                finally:
                    self.room.lock.release()
            finally:
                release_user.set()
                release_launch.set()
                _, messages, active, _ = self.settle()
        self.assertEqual(active, "")
        self.assertEqual(plan_threads, self.chats)
        self.assertNotIn(self.room._worker_thread, plan_threads)
        self.assertEqual([(n, k) for n, k, _ in messages if k in ("TaskWake", "Chat reply")],
                         [("Lead", "Chat reply"), ("Group", "TaskWake"), ("QA", "Chat reply"),
                          ("Group", "TaskWake"), ("Lead", "Chat reply")])

    def test_rework_chain_stops_at_depth_three(self):
        def model(folder, mode, prompt, show_tool, *, log_dir):
            if mode == "build":
                return "done"
            return assignment("follow-up") if len(self.chats) < 6 else "test guard"

        with patch("room.run_turn", side_effect=model):
            self.room.dispatch_task("Coder", "Initial", assigner="Lead")
            _, messages, _, tasks = self.settle()
        self.assertEqual(MAX_WAKE_DEPTH, 3)
        self.assertEqual([(t["id"], t["depth"], t["parent_id"]) for t in reversed(tasks)],
                         [(1, 0, None), (2, 1, 1), (3, 2, 2), (4, 3, 3)])
        self.assertEqual(len(self.chats), 3)
        self.assertEqual(messages[-1], ("Group", "TaskResult",
                         "[Task #4 | DONE] done\n(Automatic follow-up limit reached; waiting for the user.)"))

    def test_directory_and_worker_guard_failures_need_user(self):
        (self.room.work / "site").touch()
        with patch("room.run_turn", side_effect=lambda folder, *_, log_dir: (folder / "site").mkdir()):
            self.room.dispatch_task("Coder", "Create the site folder", assigner="Lead")
            self.room.wait_for_tasks()
        with patch.object(self.room, "run_task", side_effect=RuntimeError("worker fault")) as run:
            self.room.dispatch_task("Coder", "Worker error", assigner="Lead")
            _, messages, _, tasks = self.settle()
        run.assert_called_once_with(2)
        self.assertEqual([(t["status"], t["failure_kind"]) for t in tasks], [("FAILED", "error")] * 2)
        self.assertFalse(any(k == "TaskWake" for _, k, _ in messages))

    def test_interrupted_wake_marks_stopped_once_and_never_replays(self):
        self.room.post("Group", "TaskWake", "Waking QA for Task #1")
        self.room.post("Coder", "Tool", "worker output")
        self.room.post("Group", "TaskResult", "sibling finished")
        with patch("room.run_turn") as model:
            for _ in range(2):
                reopened = Room(self.folder)
                self.addCleanup(reopened.db.close)
                reopened.wait_for_tasks()
                _, messages, active, _ = reopened.snapshot()
                self.assertEqual(active, "")
                self.assertEqual([k for _, k, _ in messages], ["TaskWake", "Tool", "TaskResult", "Stopped"])
            model.assert_not_called()

    def test_legacy_and_partial_migrations_and_restart(self):
        for partial in (False, True):
            with self.subTest(partial=partial), TemporaryDirectory() as folder:
                db = sqlite3.connect(Path(folder) / "group.db")
                with db:
                    db.execute("""CREATE TABLE tasks (id INTEGER PRIMARY KEY, assignee TEXT NOT NULL, goal TEXT NOT NULL,
                               status TEXT NOT NULL, result TEXT DEFAULT '', work_dir TEXT NOT NULL)""")
                    for status in ("DONE", "FAILED", "RUNNING", "PENDING"):
                        db.execute("INSERT INTO tasks(assignee,goal,status,result,work_dir) VALUES ('Coder','goal',?,'old','dir')", (status,))
                    if partial:
                        db.execute("ALTER TABLE tasks ADD COLUMN assigner TEXT")
                        db.execute("UPDATE tasks SET assigner='Lead'")
                db.close()
                reopened = Room(Path(folder))
                try:
                    _, messages, _, tasks = reopened.snapshot()
                    self.assertEqual(messages, [])
                    self.assertEqual([(t["assigner"], t["depth"], t["parent_id"]) for t in tasks],
                                     [("Lead" if partial else None, 0, None)] * 4)
                    self.assertEqual([(t["status"], t["result"], t["failure_kind"]) for t in tasks],
                                     [("FAILED", "App restarted before task finished.", "restart")] * 2
                                     + [("FAILED", "old", None), ("DONE", "old", None)])
                finally:
                    reopened.db.close()
