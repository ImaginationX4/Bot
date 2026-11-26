import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from room import Room


class ReusableGroups(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.room = Room(self.folder)
        self.addCleanup(lambda: self.room.db.close())
        self.room.create([("A", "Build"), ("B", "Review")])
        self.room.add_member(("C", "Test"))
        ids = {name: agent_id for agent_id, name, _ in self.room.members()}
        self.a, self.b, self.c = ids["A"], ids["B"], ids["C"]
        self.group_id = self.room.create_group("AB team", [self.a, self.b], self.b)
        self.expected = {"id": self.group_id, "name": "AB team",
                         "member_ids": [self.a, self.b], "coordinator_id": self.b}

    def test_read_after_restart(self):
        self.room.db.close()
        self.room = Room(self.folder)
        self.assertEqual(self.room.get_group(self.group_id), self.expected)

    def test_reject_coordinator_outside_group(self):
        with self.assertRaises(ValueError):
            self.room.create_group("Invalid team", [self.a, self.b], self.c)
        self.assertEqual(self.room.db.execute("SELECT id FROM agent_groups").fetchall(), [(self.group_id,)])
        memberships = self.room.db.execute("SELECT group_id, agent_id FROM group_members ORDER BY agent_id")
        self.assertEqual(memberships.fetchall(), [(self.group_id, self.a), (self.group_id, self.b)])
        self.assertEqual(self.room.get_group(self.group_id), self.expected)

    def test_plan_with_reopened_group(self):
        self.room.db.close()
        self.room = Room(self.folder)
        goal = "编写构建说明"
        card = {"owner_id": self.a, "description": "编写说明", "deliverable": "build.md",
                "criteria": "说明列出构建步骤"}
        outside = dict(card, owner_id=self.c)
        with patch("room.run_turn", side_effect=[json.dumps([card]), json.dumps([outside])]) as model:
            parent = self.room.plan_group(self.group_id, goal)
            self.assertEqual(model.call_count, 1)
            _, agent, prompt, _ = model.call_args.args
            self.assertEqual(agent, "plan")
            context = json.loads(prompt.split("\n", 1)[1])
            a = {"id": self.a, "name": "A", "role": "Build"}
            b = {"id": self.b, "name": "B", "role": "Review"}
            self.assertEqual(context, {"goal": goal, "planner": b, "candidates": [a, b]})
            saved = self.room.team_plans()
            (plan_id, saved_goal, planner, raw), = saved
            self.assertEqual((plan_id, saved_goal, planner, json.loads(raw)), (parent, goal, self.b, [card]))

            with self.assertRaisesRegex(ValueError, "负责人必须在候选名单内"):
                self.room.plan_group(self.group_id, goal)
            self.assertEqual(model.call_count, 2)
            self.assertEqual(self.room.team_plans(), saved)

    def test_delegation_rejects_agent_outside_group(self):
        card = dict(owner_id=self.a, description="写作", deliverable="guide.md", criteria="取得队友意见")
        with patch("room.run_turn", return_value=json.dumps([card])):
            plan = self.room.plan_group(self.group_id, "编写说明")
        request = "REQUEST_REVIEW " + json.dumps(dict(reviewer_id=self.c, file="guide.md", question="审阅"))
        with patch("room.run_turn", return_value=request) as member:
            self.room.start_team(plan, group_id=self.group_id)
            self.room.start_team(plan, group_id=self.group_id)
            member.assert_called_once()
        task, status, reason = self.room.team_child(plan, 1)
        self.assertEqual(status, "failed")
        self.assertIn("同群队友", reason)
        self.assertEqual(self.room.review_record(task), (request, None, None, None, None))
