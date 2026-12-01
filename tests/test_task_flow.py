import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from room import Room


class RoomRecovery(unittest.TestCase):
    def test_existing_group_can_continue_chatting(self):
        with TemporaryDirectory() as folder:
            group = Room(Path(folder))
            try:
                people = [("Alice", "Owner"), ("Bob", "Reviewer")]
                group.create(people)
                group.post("You", "Task", "Write a greeting")
                group.post("Bob", "Final result", "Greeting delivered")
                group.db.close()
                group = Room(Path(folder))
                with patch("room.Thread.start", lambda thread: thread.run()), patch("room.run_turn", return_value="Hi again"):
                    group.start("Hello again")
                self.assertEqual(group.snapshot()[1], [
                    ("You", "Task", "Write a greeting"), ("Bob", "Final result", "Greeting delivered"),
                    ("You", "Chat", "Hello again"), ("Alice", "Chat reply", "Hi again")])
            finally:
                group.db.close()
