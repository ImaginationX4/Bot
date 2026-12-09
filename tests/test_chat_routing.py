import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from room import MAX_TURNS, Room, parse_mention


class ChatRouting(unittest.TestCase):
    def test_parse_mention(self):
        names = ["Ann", "Anna", "小明", "Bo Li", "C++"]
        for text, expected in [
            ("请 @小明，接着说。", "小明"), ("@aNNa and @Ann", "Anna"),
            ("@outside then @BO LI!", "Bo Li"), ("Ask @C++.", "C++"),
            ("@Annette", None), ("@outside", None), ("", None),
        ]:
            with self.subTest(text=text):
                self.assertEqual(parse_mention(text, names), expected)

    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.room = Room(self.folder)
        self.addCleanup(self.room.db.close)
        self.people = [(name, f"role-{name}") for name in "ABCDE"]

    def chat(self, message, replies):
        self.room.create(self.people)
        speakers = []
        answers = iter(replies)

        def reply(folder, agent, prompt, show_tool, *, log_dir):
            self.assertEqual(log_dir, self.room.folder)
            speakers.append(self.room.active)
            return next(answers)

        with patch("room.Thread.start", lambda thread: thread.run()), patch("room.run_turn", side_effect=reply) as model:
            self.room.start(message)
        _, messages, active, _ = self.room.snapshot()
        self.assertEqual(active, "")
        self.assertEqual(messages[-1][1], "Chat reply")
        self.assertEqual([call.args[1] for call in model.call_args_list], ["plan"] * len(speakers))
        return speakers, model

    def test_handoff_then_stop(self):
        speakers, model = self.chat("Hello", ["What do you think, @B?", "Agreed."])
        self.assertEqual(speakers, ["A · Chat", "B · Chat"])
        self.assertIn("What do you think, @B?", model.call_args_list[1].args[2])
        reopened = Room(self.folder)
        self.addCleanup(reopened.db.close)
        self.assertEqual(reopened.snapshot()[1], self.room.snapshot()[1])

    def test_self_mention_stops(self):
        speakers, _ = self.chat("Hello", ["@a"])
        self.assertEqual(speakers, ["A · Chat"])

    def test_cycle_stops_at_five(self):
        speakers, _ = self.chat("Hello", ["@B", "@A", "@B", "@A", "@B"])
        self.assertEqual(MAX_TURNS, 5)
        self.assertEqual(speakers, ["A · Chat", "B · Chat", "A · Chat", "B · Chat", "A · Chat"])

    def test_direct_mention_roster_and_recent_history(self):
        for i in range(25):
            self.room.post("A", "Chat reply", str(i))
            self.room.post("A", "Tool", "tool output")
        speakers, model = self.chat("Hello @e", ["@outsider"])
        self.assertEqual(speakers, ["E · Chat"])
        prompt = model.call_args.args[2]
        header, history = prompt.rsplit("\n", 1)
        for name, role in self.people:
            self.assertIn(json.dumps(name) + ": " + json.dumps(role), header)
        self.assertEqual(json.loads(history), [["A", "Chat reply", str(i)] for i in range(6, 25)]
                         + [["You", "Chat", "Hello @e"]])

    def test_invalid_members(self):
        for people in [self.people[:1], self.people + [("F", "role")], [("A", "x"), (" a ", "y")],
                       [(" ", "x"), ("B", "y")], [("A", " "), ("B", "y")]]:
            with self.subTest(people=people), self.assertRaises(ValueError):
                self.room.create(people)
        self.assertEqual(self.room.snapshot()[0], [])
