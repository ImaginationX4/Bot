import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from room import Room

try:
    from streamlit import cache_resource
    from streamlit.testing.v1 import AppTest
except ImportError:
    AppTest = None


@unittest.skipUnless(AppTest, "requires Streamlit")
class GroupPlanningUI(unittest.TestCase):
    def test_reopen_and_plan_for_second_group(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(cache_resource.clear)
        root = Path(temp.name)
        app = root / "app.py"
        shutil.copyfile(Path(__file__).resolve().parents[1] / "app.py", app)
        room = Room(root / "group-data")
        try:
            room.create([("A", "设计"), ("B", "编写说明")])
            room.add_member(("C", "检查构建步骤"))
        finally:
            room.db.close()

        def open_app():
            cache_resource.clear()
            # Retain the real connection for deterministic cleanup on Windows.
            harness = ("import runpy, streamlit as st\n"
                       f"st.session_state['test_room'] = runpy.run_path({str(app)!r})['room']")
            session = AppTest.from_string(harness, default_timeout=30).run()
            self.addCleanup(session.session_state["test_room"].db.close)
            return session

        def widget(kind, label):
            return next(item for item in getattr(page, kind) if item.label == label)

        page = open_app()
        labels = {1: "A · 设计", 2: "B · 编写说明", 3: "C · 检查构建步骤"}

        def check_group(name, members, coordinator):
            self.assertFalse(page.exception)
            self.assertEqual([t.value for t in page.title], [name])
            self.assertEqual([t.value for t in page.text],
                             ["协调者：" + coordinator, *(labels[i] for i in members)])
            self.assertIn(name, [button.label for button in page.sidebar.button])

        for name, members, coordinator in [("甲群", [1, 2], 1), ("乙群", [2, 3], 3)]:
            next(b for b in page.sidebar.button if b.label == "创建群聊").click().run()
            widget("text_input", "群名").set_value(name)
            self.assertEqual(widget("multiselect", "群成员").options, list(labels.values()))
            widget("multiselect", "群成员").set_value(members).run()
            self.assertEqual(widget("selectbox", "群协调者").options,
                             [labels[i] for i in members])
            widget("selectbox", "群协调者").set_value(coordinator)
            widget("button", "创建").click().run()
            check_group(name, members, "A" if coordinator == 1 else "C")

        page.session_state["test_room"].db.close()
        page = open_app()
        page.sidebar.button(key="open_group_2").click().run()
        check_group("乙群", [2, 3], "C")
        goal = "编写构建说明"
        a = dict(id=1, name="A", role="设计")
        b = dict(id=2, name="B", role="编写说明")
        c = dict(id=3, name="C", role="检查构建步骤")
        def submit_goal(card, planner, candidates):
            with patch("room.run_turn", return_value=json.dumps([card])) as model:
                widget("text_area", "群目标").set_value(goal)
                widget("button", "生成计划").click().run()
            self.assertFalse(page.exception)
            model.assert_called_once()
            _, mode, prompt, _ = model.call_args.args
            self.assertEqual(mode, "plan")
            self.assertEqual(json.loads(prompt.split("\n", 1)[1]),
                             dict(goal=goal, planner=planner, candidates=candidates))

        def check_plan(owner_and_task, details, coordinator):
            self.assertEqual([m.value for m in page.markdown], [owner_and_task])
            self.assertIn(details, [t.value for t in page.text])
            self.assertEqual([c.value for c in page.caption], ["协调者：" + coordinator])
            self.assertIn(goal, [s.value for s in page.subheader])

        submit_goal(dict(owner_id=2, description="整理构建步骤", deliverable="build.md",
                         criteria="列出构建命令"), c, [b, c])
        second = ("1. B · 整理构建步骤", "交付物：build.md\n完成条件：列出构建命令", "C")
        check_plan(*second)
        page.sidebar.button(key="open_group_1").click().run()
        check_group("甲群", [1, 2], "A")
        self.assertFalse(page.markdown)
        submit_goal(dict(owner_id=1, description="设计文档结构", deliverable="outline.md",
                         criteria="列出章节"), a, [a, b])
        check_plan("1. A · 设计文档结构", "交付物：outline.md\n完成条件：列出章节", "A")
        page.sidebar.button(key="open_group_2").click().run()
        check_plan(*second)
        def execute(folder, mode, prompt, show_tool):
            self.assertEqual(mode, "build")
            self.assertTrue(prompt.startswith("You are B."))
            (folder / "build.md").write_text("build result", encoding="utf-8")
            return "已交付"

        with patch("room.run_turn", side_effect=execute) as model:
            widget("button", "开始").click().run()
            self.assertFalse(page.exception)
            self.assertIn("build result", [e.value for e in page.code])
            page.run()
            page.sidebar.button(key="open_group_1").click().run()
            self.assertFalse(page.code)
            page.sidebar.button(key="open_group_2").click().run()
            self.assertIn("build result", [e.value for e in page.code])
            self.assertFalse(any(b.label == "开始" for b in page.button))
            model.assert_called_once()
