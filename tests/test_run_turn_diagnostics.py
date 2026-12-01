import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from room import TaskTimeout, run_turn


class RunTurnDiagnostics(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.log = self.folder / "opencode.jsonl"
        self.enterContext(patch("room.shutil.which", return_value="opencode"))
        popen = self.enterContext(patch("room.subprocess.Popen"))
        self.proc = popen.return_value.__enter__.return_value
        self.proc.pid = 1234
        self.proc.wait.return_value = 0
        self.proc.poll.return_value = 0
        self.timer = self.enterContext(patch("room.Timer"))

    def test_appends_and_flushes_each_raw_line_before_reading_the_next(self):
        earlier = b"previous turn\n"
        self.log.write_bytes(earlier)
        lines = ['{"type":"text","part":{"text":"收到"}}\r\n',
                 '  {"type":"permission","detail":"auto-rejected"}  \n',
                 'plain output\r\n', '\n', '{"type":"step_finish","part":{"reason":"stop"}}']

        def stdout():
            expected = earlier
            for line in lines:
                yield line
                expected += line.encode("utf-8")
                self.assertEqual(self.log.read_bytes(), expected)

        self.proc.stdout = stdout()
        self.assertEqual(run_turn(self.folder, "plan", "test", self.fail), "收到")

    def test_exit_one_reports_last_tool_and_five_bounded_raw_events(self):
        tool = '{"type":"tool_use","part":{"tool":"read","state":{"status":"running","title":"Open file"}}}'
        permission = '{"type":"permission","detail":"auto-rejected"}'
        long_event = '{"type":"other","detail":"' + 'x' * 600 + '"}'
        finish = '{"type":"step_finish","part":{"reason":"tool-calls"}}'
        tail = ['{"type":"one"}', long_event, permission, '{"type":"two"}', finish]
        self.proc.stdout = [line + "\n" for line in [tool, *tail, "  "]]
        self.proc.wait.return_value = 1
        with self.assertRaises(RuntimeError) as caught:
            run_turn(self.folder, "build", "test", lambda _: None)
        self.assertIs(type(caught.exception), RuntimeError)
        self.assertEqual(str(caught.exception).splitlines(), [
            "OpenCode stopped before it finished (exit 1, reason tool-calls).",
            "Last tool: read (running) · Open file", "Last raw events:",
            *[line[:400] for line in tail], f"Full log: {self.log}"])
        self.assertIn(long_event, self.log.read_text(encoding="utf-8"))

    def test_timeout_is_reported_even_with_a_complete_reply(self):
        self.proc.stdout = ['{"type":"text","part":{"text":"done"}}\n',
                            '{"type":"step_finish","part":{"reason":"stop"}}\n']
        self.proc.stdin.write.side_effect = BrokenPipeError()
        self.timer.return_value.start.side_effect = lambda: self.timer.call_args.args[1]()
        with patch("room.subprocess.run") as taskkill, self.assertRaises(TaskTimeout) as caught:
            run_turn(self.folder, "build", "test", self.fail)
        self.assertEqual(self.timer.call_args.args[0], 600)
        if os.name == "nt":
            taskkill.assert_called_once_with(["taskkill", "/F", "/T", "/PID", "1234"],
                                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        else:
            taskkill.assert_not_called()
        self.proc.kill.assert_called_once_with()
        message = str(caught.exception)
        self.assertTrue(message.startswith("OpenCode timed out after 600s\nLast raw events:\n"))
        self.assertTrue(message.endswith(f"Full log: {self.log}"))
