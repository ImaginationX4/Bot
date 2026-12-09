import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from room import Room, list_workspace_projects, validate_workspace_path


class WorkspaceBinding(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.project = self.root / "project with spaces"
        self.project.mkdir()
        self.ledger = self.root / "group-data" / "rooms" / "one"

    def test_existing_absolute_directory_and_paired_quotes(self):
        for raw in (str(self.project), f'  "{self.project}"  ', f"  '{self.project}'  "):
            with self.subTest(raw=raw):
                self.assertEqual(validate_workspace_path(raw), self.project)

    def test_invalid_paths_and_protected_trees(self):
        file = self.project / "main.py"
        file.touch()
        data = self.root / "group-data"
        child = data / "rooms"
        child.mkdir(parents=True)
        system = Path(os.environ["SystemRoot"]) if os.name == "nt" else Path("/usr")
        cases = [("relative", "绝对路径"), (self.root / "missing", "不存在"), (file, "文件夹"),
                 (self.root.anchor, "根目录"), (Path.home(), "主目录"), (system, "系统目录"),
                 (system / ("System32" if os.name == "nt" else "bin"), "系统目录"),
                 (data, "数据目录"), (child, "数据目录"), (data.parent, "数据目录"),
                 (self.project / ".." / data.name, "数据目录")]
        for path, reason in cases:
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, reason):
                validate_workspace_path(str(path), [data])
        sibling = self.root / "group-data-project"
        sibling.mkdir()
        self.assertEqual(validate_workspace_path(str(sibling), [data]), sibling)
        self.assertFalse((self.root / "missing").exists())

    def test_restart_then_run_task_in_project_and_log_in_ledger(self):
        room = Room(self.ledger, work_dir=self.project)
        try:
            room.create([("Lead", "planner"), ("Coder", "developer")])
            self.assertEqual(room.db.execute("SELECT value FROM room_meta WHERE key='work_dir'").fetchone(),
                             (str(self.project),))
        finally:
            room.db.close()
        room = Room(self.ledger)
        self.addCleanup(room.db.close)
        self.assertTrue(room.custom_work_dir)
        self.assertEqual(room.work, self.project)
        self.assertEqual(list(self.project.iterdir()), [])
        self.assertFalse((self.ledger / "work").exists())

        # Exercise the real queue, child cwd, temp directory and log writer with an offline CLI.
        popen = subprocess.Popen
        cli = """
import sys
from pathlib import Path

sys.stdin.read()
Path("result.md").write_text("done")
print('{"type":"text","part":{"text":"done"}}')
print('{"type":"step_finish","part":{"reason":"stop"}}')
"""

        def launch(args, **kwargs):
            self.assertIn("build", args)
            return popen([sys.executable, "-c", cli], **kwargs)

        with patch("room.shutil.which", return_value=sys.executable), patch("room.subprocess.Popen", side_effect=launch):
            room.dispatch_task("Coder", "Write result.md")
            room.wait_for_tasks()
        task, = room.snapshot()[3]
        self.assertEqual((task["status"], task["result"], task["work_dir"]), ("DONE", "done", str(self.project)))
        self.assertEqual((self.project / "result.md").read_text(), "done")
        self.assertIn('"step_finish"', (self.ledger / "opencode.jsonl").read_text(encoding="utf-8"))
        self.assertFalse((self.project / "opencode.jsonl").exists())
        self.assertTrue((self.project / ".tmp").is_dir())
        self.assertEqual(list_workspace_projects(self.project), ["result.md"])

    def test_deleted_binding_survives_restart_and_fails_tasks_without_recreation(self):
        room = Room(self.ledger, self.project)
        try:
            room.create([("A", "planner"), ("B", "developer")])
        finally:
            room.db.close()
        self.project.rmdir()
        room = Room(self.ledger)
        self.addCleanup(room.db.close)
        self.assertEqual(room.work, self.project)
        self.assertTrue(room.custom_work_dir)
        with patch("room.run_turn") as model:
            room.dispatch_task("B", "Write report.md")
            room.wait_for_tasks()
            model.assert_not_called()
        task, = room.snapshot()[3]
        self.assertEqual(task["status"], "FAILED")
        self.assertIn("绑定目录不存在或已移动", task["result"])
        self.assertFalse(self.project.exists())

    def test_changed_canonical_target_makes_existing_binding_unavailable(self):
        room = Room(self.ledger, self.project)
        self.addCleanup(room.db.close)
        # Model the OS resolving a replacement junction without requiring link privileges.
        with patch.object(Path, "resolve", return_value=self.ledger):
            with self.assertRaisesRegex(ValueError, "绑定目录不存在或已移动"):
                room.require_workspace()

    def test_existing_rooms_cannot_be_rebound(self):
        other = self.root / "other"
        other.mkdir()
        for name, binding in (("default", None), ("bound", self.project)):
            with self.subTest(name=name):
                ledger = self.ledger / name
                room = Room(ledger, work_dir=binding)
                try:
                    room.create([("A", "planner"), ("B", "developer")])
                finally:
                    room.db.close()
                with self.assertRaisesRegex(ValueError, "不可更改"):
                    Room(ledger, work_dir=other)
                reopened = Room(ledger)
                try:
                    self.assertEqual(reopened.work, binding or ledger / "work")
                finally:
                    reopened.db.close()
