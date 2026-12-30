"""C2 跨软件任务：授权目录交付、弹窗诊断、独立回读、撤销与原件保留。"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

from openpyxl import Workbook, load_workbook

from tb_autofill import cross_office, office, permissions, workspace_tools


class _Client:
    base_url, model = "https://model.invalid", "demo"

    def __init__(self, actions):
        self.actions = list(actions)
        self.step = 0

    def chat_tools(self, messages, tools):
        if self.step >= len(self.actions):
            return {"content": "完成。", "tool_calls": []}
        payload = self.actions[self.step]
        self.step += 1
        return {"content": "", "tool_calls": [{"id": f"c{self.step}", "name": "workspace", "arguments": payload}],
                "message": {"role": "assistant", "content": "", "tool_calls": [
                    {"id": f"c{self.step}", "function": {"name": "workspace", "arguments": json.dumps(payload, ensure_ascii=False)}}]}}


def make_xlsx(path, rows):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    book.save(path)
    book.close()
    return path


class CrossOfficeTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.checkpoints = self.root / "ckpt"
        self.source = make_xlsx(self.root / "部门费用.xlsx", [
            ["部门", "金额"], ["研发", 1200], ["研发", 800], ["销售", 500], ["行政", 300]])
        self.original = cross_office.fingerprint(self.source)

    def policy(self, mode="标准"):
        return permissions.Permissions(mode)

    def test_cross_app_delivery_reads_back_and_preserves_original(self):
        for name in ("部门汇总.docx", "部门汇总.pdf", "部门汇总.pptx", "部门汇总.xlsx", "部门汇总.txt"):
            output = self.root / name
            task = cross_office.run(self.source.name, name, root=self.root,
                                    group="部门", amount="金额", title="部门费用汇总",
                                    confirm=True, checkpoint_dir=self.checkpoints,
                                    question=f"把部门费用汇总生成 {name}")
            self.assertEqual(task["status"], "done", name)
            self.assertTrue(output.is_file(), name)
            self.assertTrue(task["verified"], name)
            self.assertIn("→", task["cross_app"])
            self.assertEqual(cross_office.fingerprint(self.source), self.original)
            notes = cross_office._notes_text(output) or office.read(output)
            self.assertIn("原件未修改", notes)
            self.assertIn(self.source.name, notes)
        book = load_workbook(self.root / "部门汇总.xlsx", data_only=True)
        self.assertEqual([[c.value for c in row] for row in book.active],
                         [["部门", "金额"], ["研发", 2000], ["销售", 500], ["行政", 300]])
        book.close()

    def test_plan_then_resume_without_rereading_source(self):
        task = cross_office.run(self.source.name, "部门汇总.docx", root=self.root,
                                group="部门", amount="金额", confirm=False,
                                checkpoint_dir=self.checkpoints, question="生成 部门汇总.docx")
        self.assertEqual(task["status"], "awaiting_confirmation")
        self.assertFalse((self.root / "部门汇总.docx").exists())
        matches = cross_office.find_tasks(self.checkpoints, output_name="部门汇总.docx")
        self.assertEqual(len(matches), 1)
        resumed = cross_office.resume(matches[0][0], confirmed=True)
        self.assertEqual(resumed["status"], "done")
        self.assertTrue((self.root / "部门汇总.docx").is_file())
        self.assertEqual(cross_office.fingerprint(self.source), self.original)

    def test_source_change_while_paused_blocks_write(self):
        task = cross_office.run(self.source.name, "部门汇总.docx", root=self.root,
                                group="部门", amount="金额", confirm=False,
                                checkpoint_dir=self.checkpoints, question="生成 部门汇总.docx")
        make_xlsx(self.source, [["部门", "金额"], ["研发", 9999]])
        resumed = cross_office.resume(cross_office.find_tasks(self.checkpoints)[0][0], confirmed=True)
        self.assertEqual(resumed["status"], "blocked")
        self.assertIn("发生变化", resumed["diagnostic"]["message"])
        self.assertFalse((self.root / "部门汇总.docx").exists())

    def test_popup_diagnosis_for_occupied_readonly_and_missing(self):
        for exc, kind in ((PermissionError("file in use"), "occupied"),
                          (FileNotFoundError("no such file"), "missing"),
                          (ValueError("请输入密码"), "encrypted"),
                          (ValueError("文件超过 16 MB"), "oversize"),
                          (ValueError("第 2 行金额无法确认"), "columns")):
            diag = cross_office.diagnose(exc)
            self.assertEqual(diag["kind"], kind)
            self.assertTrue(diag["popup"], kind)
            self.assertTrue(diag["suggestion"], kind)
        blocked = cross_office.run(self.source.name, "部门汇总.docx", root=self.root,
                                   group="部门", amount="不存在列", confirm=True,
                                   checkpoint_dir=self.checkpoints, question="生成 部门汇总.docx")
        self.assertEqual(blocked["status"], "blocked")
        self.assertIn("弹窗", cross_office.describe_task(blocked))
        self.assertFalse((self.root / "部门汇总.docx").exists())

    def test_existing_output_is_not_overwritten_and_readonly_policy_blocks(self):
        output = self.root / "部门汇总.docx"
        output.write_bytes(b"not-a-docx")
        task = cross_office.run(self.source.name, output.name, root=self.root,
                                group="部门", amount="金额", confirm=True,
                                checkpoint_dir=self.checkpoints, question="生成 部门汇总.docx")
        self.assertEqual(task["status"], "blocked")
        self.assertEqual(output.read_bytes(), b"not-a-docx")
        blocked = cross_office.run(self.source.name, "只读.docx", root=self.root,
                                   group="部门", amount="金额", confirm=True,
                                   checkpoint_dir=self.checkpoints, policy=self.policy("只读"),
                                   question="生成 只读.docx")
        self.assertEqual(blocked["status"], "blocked")
        self.assertFalse((self.root / "只读.docx").exists())

    def test_undo_removes_only_generated_artifact_and_keeps_original(self):
        task = cross_office.run(self.source.name, "部门汇总.docx", root=self.root,
                                group="部门", amount="金额", confirm=True,
                                checkpoint_dir=self.checkpoints, question="生成 部门汇总.docx")
        self.assertEqual(task["status"], "done")
        undone = cross_office.undo("部门汇总.docx", root=self.root, confirm=lambda _: True,
                                   checkpoint_dir=self.checkpoints, policy=self.policy("标准"),
                                   question="撤销 部门汇总.docx")
        self.assertEqual(undone["status"], "undone")
        self.assertFalse((self.root / "部门汇总.docx").exists())
        self.assertTrue(self.source.is_file())
        self.assertEqual(cross_office.fingerprint(self.source), self.original)

    def test_undo_blocked_when_readonly_or_artifact_changed(self):
        cross_office.run(self.source.name, "部门汇总.docx", root=self.root,
                         group="部门", amount="金额", confirm=True,
                         checkpoint_dir=self.checkpoints, question="生成 部门汇总.docx")
        blocked = cross_office.undo("部门汇总.docx", root=self.root,
                                    checkpoint_dir=self.checkpoints, policy=self.policy("只读"),
                                    question="撤销 部门汇总.docx")
        self.assertEqual(blocked["status"], "blocked")
        self.assertTrue((self.root / "部门汇总.docx").is_file())
        (self.root / "部门汇总.docx").write_bytes(b"changed")
        blocked = cross_office.undo("部门汇总.docx", root=self.root,
                                    checkpoint_dir=self.checkpoints, policy=self.policy("标准"),
                                    question="撤销 部门汇总.docx")
        self.assertEqual(blocked["status"], "blocked")
        self.assertEqual((self.root / "部门汇总.docx").read_bytes(), b"changed")

    def test_workspace_tool_plan_confirm_undo_and_permission(self):
        question = "把部门费用汇总生成 部门汇总.docx"
        options = {"output": "部门汇总.docx", "group": "部门", "amount": "金额"}
        created = []
        first = workspace_tools.run(
            _Client([{"action": "cross_office", "name": self.source.name,
                      "data": json.dumps(options, ensure_ascii=False)}]),
            [{"role": "user", "content": question}], self.root,
            self.policy(), lambda _: True, Event(), created=created,
            checkpoint_dir=self.checkpoints)
        self.assertIn("等待确认写入", first)
        self.assertFalse((self.root / "部门汇总.docx").exists())
        second = workspace_tools.run(
            _Client([{"action": "cross_office", "name": self.source.name,
                      "data": json.dumps({**options, "confirm": True}, ensure_ascii=False)}]),
            [{"role": "user", "content": "确认生成 部门汇总.docx"}],
            self.root, self.policy(), lambda _: True, Event(), created=created,
            checkpoint_dir=self.checkpoints)
        self.assertIn("已写入 部门汇总.docx", second)
        self.assertTrue((self.root / "部门汇总.docx").is_file())
        third = workspace_tools.run(
            _Client([{"action": "cross_office", "name": self.source.name,
                      "data": json.dumps({"output": "部门汇总.docx", "undo": True}, ensure_ascii=False)}]),
            [{"role": "user", "content": "撤销 部门汇总.docx"}],
            self.root, self.policy(), lambda _: True, Event(), created=created,
            checkpoint_dir=self.checkpoints)
        self.assertIn("已撤销", third)
        self.assertFalse((self.root / "部门汇总.docx").exists())
        self.assertEqual(cross_office.fingerprint(self.source), self.original)
        ro = workspace_tools.run(_Client([{"action": "cross_office", "name": self.source.name,
                                          "data": json.dumps({**options, "confirm": True}, ensure_ascii=False)}]),
                                 [{"role": "user", "content": question}], self.root,
                                 self.policy("只读"), lambda _: True, Event(), created=[],
                                 checkpoint_dir=self.checkpoints)
        self.assertIn("操作未获授权", ro)

    def test_output_name_must_come_from_user(self):
        task = cross_office.run(self.source.name, "偷偷写入.docx", root=self.root,
                                group="部门", amount="金额", confirm=True,
                                checkpoint_dir=self.checkpoints,
                                question="把部门费用汇总生成一个文件")
        self.assertEqual(task["status"], "blocked")
        self.assertFalse((self.root / "偷偷写入.docx").exists())


if __name__ == "__main__":
    unittest.main()
