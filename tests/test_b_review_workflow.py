"""B 阶段：合成 Excel 端到端复核任务、检查点续作与陌生表格去重。"""

from __future__ import annotations

from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat as stat_module
import tempfile
import time
import unittest
from threading import Event
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from tb_autofill import agent_checkpoints, conversation, permissions, review_table, workspace_tools

ROOT = Path(__file__).resolve().parents[1]


def make_workbook(path, sheets):
    book = Workbook()
    book.remove(book.active)
    for title, rows in sheets:
        sheet = book.create_sheet(title)
        for row in rows:
            sheet.append(row)
    book.save(path)
    book.close()
    return Path(path)


def transfer_source(path):
    rows = [
        ["交易日期", "付款方", "收款方", "金额", "摘要", "凭证号", "往来性质"],
        ["2026-12-03", "甲公司", "乙公司", 200000, "货款", "记-001", "对公"],
        ["2026-12-05", "丙公司", "丁公司", 82000, "退款", "记-002", "对公"],
        ["2026-12-05", "丁公司", "丙公司", 82000, "退款", "记-003", "对公"],
        ["2026-12-08", "王五", "甲公司", 125000, "借款", "记-004", "个人"],
        ["2026-12-09", "甲公司", "乙公司", 12000, "货款", "记-006", "对公"],
        ["2026-12-10", "丙公司", "丁公司", 50000, "货款", "记-007", "对公"],
        ["2026-12-10", "丙公司", "丁公司", 50000, "货款", "记-007", "对公"],
        ["2026-11-20", "甲公司", "戊公司", 999999, "保证金", "记-008", "对公"],
    ]
    return make_workbook(path, [("流水", rows)])


def audit_template(path):
    return make_workbook(path, [
        ("TB", [["科目名称", "期末余额", "期初余额"],
                ["库存现金", 100, 80],
                ["银行存款", 200, 150],
                ["合计", "=SUM(B2:B3)", "=SUM(C2:C3)"]]),
        ("调整分录", [["序号", "摘要", "借方", "贷方"],
                     [1, "调整收入", 10, 0],
                     [2, "调整费用", 20, 5],
                     ["合计", "", "=SUM(C2:C3)", "=SUM(D2:D3)"]]),
        ("说明", [["模板备注", "保留公式、调整分录与未选期间"]]),
    ])


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def checkpoint_of(directory, task_id):
    return Path(directory) / "tasks" / f"{task_id}.json"


class TransferReviewTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.root = self.base / "work"
        self.root.mkdir()
        self.ckpt = self.base / "checkpoints"
        self.source = transfer_source(self.root / "资金往来.xlsx")
        self.template = audit_template(self.root / "TB模板.xlsx")
        self.output = self.root / "复核表.xlsx"
        self.project = {"subject": "合成科技有限公司", "period": "2026-12", "tb_version": "tb-2026-12-v1"}

    def test_plan_snapshot_resume_and_independent_verification(self):
        source_before = sha256(self.source)
        template_before = sha256(self.template)
        task = review_table.start_review(
            "transfer_review", self.source, self.output, template_path=self.template,
            project=self.project, authorized_root=self.root, checkpoint_dir=self.ckpt,
            pause_before_write=True)
        self.assertEqual(task["status"], "awaiting_confirmation", task.get("message"))
        self.assertEqual(task["pending"]["kind"], "confirm_write")
        plan = task["plan_text"]
        for expected in ("合成科技有限公司", "2026-12", "tb-2026-12-v1", "资金往来.xlsx",
                         "TB模板.xlsx", "执行计划"):
            self.assertIn(expected, plan)
        snapshot = Path(task["source"]["snapshot"])
        self.assertNotEqual(snapshot.resolve(), self.source.resolve())
        self.assertEqual(snapshot.read_bytes(), self.source.read_bytes())
        self.assertEqual(sha256(self.source), source_before)
        self.assertEqual(task["evidence"], {
            "sheet": "流水", "raw_rows": 8, "in_period_rows": 7, "out_of_period_rows": 1,
            "raw_total": "1600999.00", "in_period_total": "601000.00",
            "out_of_period_total": "999999.00", "findings": 6, "findings_total": "589000.00",
            "rule_hits": {"大额交易": 2, "大额整数": 3, "当日双向往来": 2,
                          "个人或非经营性往来": 1, "重复流水": 2},
        })
        self.assertEqual(task["steps_run"], {"analyze": 1})
        found_rows = {item["row"] for item in task["findings"]}
        self.assertEqual(found_rows, {2, 3, 4, 5, 7, 8})
        self.assertNotIn(6, found_rows)
        self.assertNotIn(9, found_rows)
        self.assertTrue(any("未核验合同" in line for line in task["limitations"]))
        self.assertFalse(self.output.exists())
        checkpoint = checkpoint_of(self.ckpt, task["task_id"])
        self.assertTrue(checkpoint.is_file())
        saved = agent_checkpoints.load_task(checkpoint)
        self.assertEqual(saved["status"], "awaiting_confirmation")
        self.assertTrue(saved["steps_run"] == {"analyze": 1})

        # 中途切到生活话题：不注入审计规则，任务检查点保持待确认。
        history = [{"role": "user", "content": "帮我检查资金往来.xlsx 的异常往来"},
                   {"role": "assistant", "content": task["message"]}]
        life = conversation.messages("今天午饭吃什么好？", history, "")
        self.assertNotIn(conversation.AUDIT_RULE, life[0]["content"])
        self.assertEqual(agent_checkpoints.load_task(checkpoint)["status"], "awaiting_confirmation")

        done = review_table.resume_review(checkpoint, confirmed=True)
        self.assertEqual(done["status"], "done", done.get("message"))
        self.assertTrue(done["verification"]["ok"])
        self.assertEqual(done["steps_run"]["analyze"], 1)
        self.assertEqual(done["steps_run"]["write"], 1)
        self.assertEqual(done["steps_run"]["verify"], 1)
        self.assertEqual(Path(done["artifact"]["path"]), self.output.resolve())
        self.assertEqual(done["artifact"]["sha256"], sha256(self.output))
        self.assertEqual(sha256(self.source), source_before)
        self.assertEqual(sha256(self.template), template_before)
        self.assertNotEqual(self.output.resolve(), self.source.resolve())
        self.assertNotEqual(self.output.resolve(), self.template.resolve())
        self.assertIn("限制", review_table.describe_task(done))
        self.assertTrue(any("调整分录工作表保留" in item for item in done["verification"]["checks"]))
        self.assertTrue(any("未选期间与模板原值保留" in item for item in done["verification"]["checks"]))

        # 独立重新打开输出文件核对笔数、金额、公式、来源与未选期间。
        book = load_workbook(self.output, data_only=False)
        try:
            self.assertEqual(book.sheetnames[:3], ["TB", "调整分录", "说明"])
            self.assertIn(review_table.REVIEW_SHEET, book.sheetnames)
            self.assertIn(review_table.SUMMARY_SHEET, book.sheetnames)
            original = load_workbook(self.template, data_only=False)
            try:
                for name in ("TB", "调整分录", "说明"):
                    for row in range(1, max(original[name].max_row, book[name].max_row) + 1):
                        for col in range(1, max(original[name].max_column, book[name].max_column) + 1):
                            self.assertEqual(original[name].cell(row, col).value, book[name].cell(row, col).value)
                # 未选期间列（期初余额）保持原值，调整分录公式保留。
                self.assertEqual(book["TB"]["C2"].value, 80)
                self.assertEqual(book["TB"]["C4"].value, "=SUM(C2:C3)")
                self.assertEqual(book["调整分录"]["C4"].value, "=SUM(C2:C3)")
            finally:
                original.close()
            detail = book[review_table.REVIEW_SHEET]
            data_rows = [row for row in detail.iter_rows(min_row=2, values_only=True)
                         if row and row[0] not in (None, "合计")]
            self.assertEqual(len(data_rows), 6)
            total = sum(Decimal(str(row[5])) for row in data_rows)
            self.assertEqual(total, Decimal("589000.00"))
            self.assertEqual(detail.cell(row=8, column=1).value, "合计")
            self.assertEqual(detail.cell(row=8, column=6).value, "=SUM(F2:F7)")
            self.assertTrue(all(row[10] == "待人工复核" for row in data_rows))
            self.assertNotIn("戊公司", " ".join(str(cell) for row in data_rows for cell in row))
            summary = {row[0]: row[1] for row in book[review_table.SUMMARY_SHEET].iter_rows(
                min_row=2, max_col=2, values_only=True) if row and row[0]}
            self.assertEqual(summary["主体"], "合成科技有限公司")
            self.assertEqual(summary["期间"], "2026-12")
            self.assertEqual(summary["TB版本"], "tb-2026-12-v1")
            self.assertEqual(summary["来源SHA-256"], source_before)
            self.assertEqual(summary["原始流水笔数"], 8)
            self.assertEqual(summary["期间外笔数（未纳入异常统计）"], 1)
            self.assertEqual(summary["命中异常笔数"], "=COUNTA('异常资金往来复核'!B2:B7)")
            self.assertEqual(summary["命中异常金额合计"], "=SUM('异常资金往来复核'!F2:F7)")
            self.assertIn("未核验合同", " ".join(str(row[1]) for row in book[review_table.SUMMARY_SHEET].iter_rows(
                min_row=2, max_col=2, values_only=True) if row and row[0] == "限制"))
        finally:
            book.close()

        # 已完成任务再次继续：直接复用结果，不重复写入。
        artifact_sha = sha256(self.output)
        again = review_table.resume_review(checkpoint, confirmed=True)
        self.assertTrue(again.get("reused"))
        self.assertEqual(again["steps_run"]["write"], 1)
        self.assertEqual(sha256(self.output), artifact_sha)

    def test_output_occupied_failure_is_inspected_before_retry(self):
        task = review_table.start_review(
            "transfer_review", self.source, self.output, template_path=self.template,
            project=self.project, authorized_root=self.root, checkpoint_dir=self.ckpt,
            pause_before_write=True)
        checkpoint = checkpoint_of(self.ckpt, task["task_id"])
        real_replace = review_table._replace_file
        calls = {"replace": 0}

        def locked_once(source, target):
            calls["replace"] += 1
            if calls["replace"] == 1 and Path(target) == self.output.resolve():
                raise PermissionError("[WinError 32] 文件正被占用")
            return real_replace(source, target)

        with patch.object(review_table, "_replace_file", side_effect=locked_once):
            blocked = review_table.resume_review(checkpoint, confirmed=True)
        self.assertEqual(blocked["status"], "blocked")
        self.assertIn("占用或不可写", blocked["message"])
        self.assertFalse(self.output.exists())
        self.assertEqual(blocked["steps_run"]["analyze"], 1)
        self.assertEqual(blocked["steps_run"]["write"], 1)
        self.assertEqual(blocked["pending"]["kind"], "retry_write")
        self.assertTrue(blocked["write_inspection"]["temp_cleaned"])
        self.assertFalse(blocked["write_inspection"]["target_is_task_artifact"])
        self.assertEqual(list(self.root.glob(".复核表.*.tmp.xlsx")), [])

        retried = review_table.resume_review(checkpoint, confirmed=True)
        self.assertEqual(retried["status"], "done", retried.get("message"))
        self.assertEqual(retried["steps_run"]["analyze"], 1)
        self.assertEqual(retried["steps_run"]["write"], 2)
        self.assertTrue(self.output.is_file())
        book = load_workbook(self.output, data_only=False)
        try:
            rows = [row for row in book[review_table.REVIEW_SHEET].iter_rows(min_row=2, values_only=True)
                    if row and row[0] not in (None, "合计")]
            self.assertEqual(len(rows), 6)
        finally:
            book.close()

    def test_retry_inspects_actual_artifact_and_adopts_without_repeating_write(self):
        task = review_table.start_review(
            "transfer_review", self.source, self.output, template_path=self.template,
            project=self.project, authorized_root=self.root, checkpoint_dir=self.ckpt,
            pause_before_write=True)
        checkpoint = checkpoint_of(self.ckpt, task["task_id"])
        real_atomic = review_table._save_atomic

        def wrote_then_interrupted(book, target):
            real_atomic(book, target)
            raise PermissionError("synthetic interruption after replace")

        with patch.object(review_table, "_save_atomic", side_effect=wrote_then_interrupted):
            blocked = review_table.resume_review(checkpoint, confirmed=True)
        self.assertEqual(blocked["status"], "blocked")
        self.assertTrue(self.output.is_file())
        self.assertTrue(blocked["write_inspection"]["target_is_task_artifact"])

        with patch.object(review_table, "_save_atomic") as save_mock:
            recovered = review_table.resume_review(checkpoint, confirmed=True)
        self.assertEqual(recovered["status"], "done", recovered.get("message"))
        self.assertEqual(save_mock.call_count, 0)
        self.assertEqual(recovered["steps_run"]["analyze"], 1)
        self.assertEqual(recovered["steps_run"]["write"], 1)
        book = load_workbook(self.output, data_only=False)
        try:
            rows = [row for row in book[review_table.REVIEW_SHEET].iter_rows(min_row=2, values_only=True)
                    if row and row[0] not in (None, "合计")]
            self.assertEqual(len(rows), 6)
        finally:
            book.close()

    def test_source_change_stops_retrieval_and_requires_rereview(self):
        task = review_table.start_review(
            "transfer_review", self.source, self.output, template_path=self.template,
            project=self.project, authorized_root=self.root, checkpoint_dir=self.ckpt,
            pause_before_write=True)
        checkpoint = checkpoint_of(self.ckpt, task["task_id"])
        snapshot_bytes = Path(task["source"]["snapshot"]).read_bytes()
        # 暂停期间来源被修改。
        book = load_workbook(self.source)
        book["流水"]["D2"] = 250000
        book.save(self.source)
        book.close()
        self.assertNotEqual(sha256(self.source), task["source"]["sha256"])

        stale = review_table.resume_review(checkpoint, confirmed=True)
        self.assertEqual(stale["status"], "stale")
        self.assertIn("来源文件已变化", stale["message"])
        self.assertFalse(self.output.exists())
        self.assertEqual(stale["steps_run"]["analyze"], 1)
        self.assertEqual(Path(task["source"]["snapshot"]).read_bytes(), snapshot_bytes)

        # 同一待办再次继续仍为 stale，不会拿旧副本写出。
        again = review_table.resume_review(checkpoint, confirmed=True)
        self.assertEqual(again["status"], "stale")
        self.assertFalse(self.output.exists())

        # 重新复核新来源会生成新任务（新的任务编号），不沿用旧结论。
        fresh = review_table.start_review(
            "transfer_review", self.source, self.output, template_path=self.template,
            project=self.project, authorized_root=self.root, checkpoint_dir=self.ckpt,
            pause_before_write=True)
        self.assertNotEqual(fresh["task_id"], task["task_id"])
        self.assertEqual(fresh["status"], "awaiting_confirmation")
        self.assertEqual(fresh["evidence"]["findings_total"], "639000.00")

    def test_template_change_also_blocks_write(self):
        task = review_table.start_review(
            "transfer_review", self.source, self.output, template_path=self.template,
            project=self.project, authorized_root=self.root, checkpoint_dir=self.ckpt,
            pause_before_write=True)
        checkpoint = checkpoint_of(self.ckpt, task["task_id"])
        book = load_workbook(self.template)
        book["TB"]["B2"] = 999
        book.save(self.template)
        book.close()
        stale = review_table.resume_review(checkpoint, confirmed=True)
        self.assertEqual(stale["status"], "stale")
        self.assertIn("模板文件已变化", stale["message"])
        self.assertFalse(self.output.exists())


class DedupeWorkflowTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.root = self.base / "work"
        self.root.mkdir()
        self.ckpt = self.base / "checkpoints"

    def make(self, name, header, rows):
        return make_workbook(self.root / name, [("报名表", [header, *rows])])

    def test_renamed_columns_dedupe_conflicts_and_formulas(self):
        source = self.make("报名表.xlsx", ["Name", "Phone", "Activity", "Team"], [
            ["张三", "138-0000-0001", "篮球", "甲班"],
            ["张三", "13800000001", "篮球", "甲班"],
            ["张三", "13800000001", "足球", "甲班"],
            ["李四", "13800000002", "篮球", "乙班"],
            ["李四", "13800000002", "篮球", "丙班"],
            ["王五", "", "篮球", "乙班"],
            ["王五", "", "篮球", "乙班"],
            ["", "13800000004", "篮球", "甲班"],
        ])
        source_before = sha256(source)
        output = self.root / "去重结果.xlsx"
        task = review_table.start_review(
            "dedupe_conflicts", source, output, project={}, authorized_root=self.root,
            checkpoint_dir=self.ckpt, pause_before_write=False)
        self.assertEqual(task["status"], "done", task.get("message"))
        evidence = task["evidence"]
        self.assertEqual(evidence["raw_rows"], 8)
        self.assertEqual(evidence["unique_records"], 3)
        self.assertEqual(evidence["conflict_groups"], 2)
        self.assertEqual(evidence["conflict_items"], 2)
        self.assertEqual(evidence["problem_rows"], 1)
        self.assertEqual(evidence["detail_rows"], 3)
        self.assertEqual(evidence["exact_duplicates"], 1)
        self.assertEqual(task["columns"]["name"], "Name")
        self.assertEqual(task["columns"]["phone"], "Phone")
        self.assertTrue(any("不自动删除原始记录" in line for line in task["limitations"]))
        self.assertEqual(sha256(source), source_before)
        self.assertTrue(output.is_file())

        book = load_workbook(output, data_only=False)
        try:
            retained = [row for row in book[review_table.RETAINED_SHEET].iter_rows(
                min_row=2, values_only=True) if row and row[0] is not None]
            self.assertEqual(len(retained), 3)
            self.assertEqual({row[2] for row in retained}, {"张三", "李四", "王五"})
            status = {row[2]: row[10] for row in retained}
            self.assertEqual(status["张三"], "存在冲突待人工确认")
            self.assertEqual(status["李四"], "存在冲突待人工确认")
            self.assertEqual(status["王五"], "已合并完全重复")
            conflicts = [row for row in book[review_table.CONFLICT_SHEET].iter_rows(
                min_row=2, values_only=True) if row and row[0] is not None]
            self.assertEqual(len(conflicts), 3)
            self.assertEqual({row[3] for row in conflicts if row[1] != "问题行"}, {"活动项目", "单位/班级"})
            self.assertTrue(any(row[3] == "必填项-姓名" and "缺少姓名" in row[5] for row in conflicts))
            summary = {row[0]: row[1] for row in book[review_table.SUMMARY_SHEET].iter_rows(
                min_row=2, max_col=2, values_only=True) if row and row[0]}
            self.assertEqual(summary["来源SHA-256"], source_before)
            self.assertEqual(summary["原始记录数"], 8)
            self.assertEqual(summary["冲突组数"], 2)
            self.assertEqual(summary["问题行数"], 1)
            self.assertEqual(summary["去重后记录数"], "=COUNTA('保留名单'!C2:C4)")
            self.assertEqual(summary["冲突及问题明细条数"], "=COUNTA('冲突明细'!D2:D4)")
            self.assertIn("Name→姓名", summary["列映射"])
            self.assertEqual(task["verification"]["ok"], True)
        finally:
            book.close()

    def test_missing_optional_columns_and_chinese_renamed_columns(self):
        source = self.make("名单_缺列.xlsx", ["姓名"], [["赵六"], ["赵六"], ["钱七"]])
        output = self.root / "去重_缺列.xlsx"
        task = review_table.start_review(
            "dedupe_conflicts", source, output, project={}, authorized_root=self.root,
            checkpoint_dir=self.ckpt, pause_before_write=False)
        self.assertEqual(task["status"], "done", task.get("message"))
        self.assertEqual(task["evidence"]["unique_records"], 2)
        self.assertEqual(task["evidence"]["exact_duplicates"], 1)
        self.assertTrue(any("缺少联系电话列" in line for line in task["limitations"]))
        self.assertTrue(any("缺少活动项目列" in line for line in task["limitations"]))
        self.assertTrue(output.is_file())

        renamed = self.make("名单_中文别名.xlsx", ["名字", "手机号", "课程", "部门"], [
            ["周一", "13900000001", "书法", "一组"],
            ["周一", "13900000001", "绘画", "一组"],
        ])
        output2 = self.root / "去重_中文别名.xlsx"
        task2 = review_table.start_review(
            "dedupe_conflicts", renamed, output2, project={}, authorized_root=self.root,
            checkpoint_dir=self.ckpt, pause_before_write=False)
        self.assertEqual(task2["status"], "done", task2.get("message"))
        self.assertEqual(task2["evidence"]["unique_records"], 1)
        self.assertEqual(task2["evidence"]["conflict_items"], 1)
        self.assertEqual(task2["columns"]["activity"], "课程")
        self.assertEqual(task2["columns"]["team"], "部门")

    def test_missing_required_column_is_blocked_with_readable_reason(self):
        source = self.make("名单_无姓名.xlsx", ["金额", "备注"], [[100, "甲"], [200, "乙"]])
        output = self.root / "不应该生成.xlsx"
        task = review_table.start_review(
            "dedupe_conflicts", source, output, project={}, authorized_root=self.root,
            checkpoint_dir=self.ckpt, pause_before_write=False)
        self.assertEqual(task["status"], "blocked")
        self.assertIn("缺少必要列", task["message"])
        self.assertIn("姓名", task["message"])
        self.assertFalse(output.exists())
        self.assertEqual(sha256(source), sha256(source))

    def test_readonly_source_is_supported_and_locked_output_explains_blocking(self):
        source = self.make("只读报名表.xlsx", ["姓名", "联系电话", "活动"], [
            ["甲", "13600000001", "合唱"],
            ["甲", "13600000001", "合唱"],
        ])
        os.chmod(source, stat_module.S_IREAD)
        self.addCleanup(lambda: os.chmod(source, stat_module.S_IWRITE | stat_module.S_IREAD))
        source_before = sha256(source)
        output = self.root / "只读源_结果.xlsx"
        task = review_table.start_review(
            "dedupe_conflicts", source, output, project={}, authorized_root=self.root,
            checkpoint_dir=self.ckpt, pause_before_write=False)
        self.assertEqual(task["status"], "done", task.get("message"))
        self.assertTrue(output.is_file())
        self.assertEqual(sha256(source), source_before)

        output2 = self.root / "被占用.xlsx"
        real_replace = review_table._replace_file

        def locked(source_path, target_path):
            if Path(target_path) == output2.resolve():
                raise PermissionError("file in use")
            return real_replace(source_path, target_path)

        with patch.object(review_table, "_replace_file", side_effect=locked):
            blocked = review_table.start_review(
                "dedupe_conflicts", source, output2, project={}, authorized_root=self.root,
                checkpoint_dir=self.ckpt, pause_before_write=False)
        self.assertEqual(blocked["status"], "blocked")
        self.assertIn("占用或不可写", blocked["message"])
        self.assertFalse(output2.exists())
        self.assertEqual(blocked["steps_run"]["write"], 1)
        checkpoint = checkpoint_of(self.ckpt, blocked["task_id"])
        done = review_table.resume_review(checkpoint, confirmed=True)
        self.assertEqual(done["status"], "done", done.get("message"))
        self.assertEqual(done["steps_run"]["analyze"], 1)
        self.assertEqual(done["steps_run"]["write"], 2)
        self.assertTrue(output2.is_file())


class WorkspaceAgentFlowTests(unittest.TestCase):
    """沿用办公 Agent 工具循环与文件检查点：计划 → 生活话题 → 重启确认继续。"""

    class ScriptedClient:
        base_url, model = "https://model.invalid", "demo"

        def __init__(self, replies):
            self.replies = list(replies)
            self.messages = []

        def chat_tools(self, messages, tools):
            self.messages.append([dict(item) for item in messages])
            return self.replies.pop(0)

    @staticmethod
    def reply(calls=(), content=""):
        return {"content": content, "message": {"role": "assistant"}, "tool_calls": calls}

    def test_plan_pause_life_topic_restart_and_resume(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        root = base / "work"
        root.mkdir()
        ckpt = base / "checkpoints"
        source = transfer_source(root / "资金往来.xlsx")
        template = audit_template(root / "TB模板.xlsx")
        output = root / "复核表.xlsx"
        project = {"subject": "合成科技有限公司", "period": "2026-12", "tb_version": "tb-2026-12-v1"}

        client = self.ScriptedClient([
            self.reply(calls=[{"id": "call-1", "arguments": {
                "action": "review_transfers", "name": "资金往来.xlsx",
                "data": json.dumps({"output": "复核表.xlsx", "template": "TB模板.xlsx",
                                    "confirm": False}, ensure_ascii=False)}}]),
            self.reply(content="已读取来源并完成计划与异常线索筛查，等待确认写入 复核表.xlsx。"),
        ])
        created = []
        first = workspace_tools.run(
            client, conversation.messages(
                "帮我检查 资金往来.xlsx 的异常资金往来，模板用 TB模板.xlsx，输出 复核表.xlsx，先给计划等我确认。",
                [], ""),
            root, permissions.Permissions(), lambda msg: True, Event(), created=created,
            project=project, checkpoint_dir=ckpt)
        self.assertIn("执行计划", first)
        self.assertIn("合成科技有限公司", first)
        self.assertIn("2026-12", first)
        self.assertIn("tb-2026-12-v1", first)
        self.assertIn("资金往来.xlsx", first)
        self.assertIn("等待确认写入", first)
        self.assertEqual(created, [])
        self.assertFalse(output.exists())
        pending = review_table.find_tasks(ckpt, output_name="复核表.xlsx")
        self.assertEqual(len(pending), 1)
        pending_task = pending[0][1]
        self.assertEqual(pending_task["status"], "awaiting_confirmation")
        self.assertEqual(pending_task["steps_run"], {"analyze": 1})
        tool_result = client.messages[1][-1]["content"]
        self.assertIn("执行计划", tool_result)

        # 中途插话切到生活话题：普通聊天不携带审计规则，也不改动待确认检查点。
        life = conversation.messages("今天天气不错，晚饭吃点什么？", [], "")
        self.assertNotIn(conversation.AUDIT_RULE, life[0]["content"])
        self.assertEqual(review_table.find_tasks(ckpt, output_name="复核表.xlsx")[0][1]["status"],
                         "awaiting_confirmation")

        # 模拟重启后继续：新的客户端只调用 resume_review，不重新读取来源。
        restarted = self.ScriptedClient([
            self.reply(calls=[{"id": "call-2", "arguments": {
                "action": "resume_review", "name": "复核表.xlsx",
                "data": json.dumps({"output": "复核表.xlsx", "confirm": True}, ensure_ascii=False)}}]),
            self.reply(content="已生成并独立回读核对 复核表.xlsx。"),
        ])
        created2 = []
        second = workspace_tools.run(
            restarted, conversation.messages("确认生成复核表.xlsx", [], ""),
            root, permissions.Permissions(), lambda msg: True, Event(), created=created2,
            project=project, checkpoint_dir=ckpt)
        self.assertIn("已完成", second)
        self.assertEqual([Path(path).name for path in created2], ["复核表.xlsx"])
        self.assertTrue(output.is_file())
        final = review_table.find_tasks(ckpt, output_name="复核表.xlsx")[0][1]
        self.assertEqual(final["status"], "done")
        self.assertEqual(final["steps_run"]["analyze"], 1)
        self.assertEqual(final["steps_run"]["write"], 1)
        self.assertEqual(final["steps_run"]["verify"], 1)
        book = load_workbook(output, data_only=False)
        try:
            rows = [row for row in book[review_table.REVIEW_SHEET].iter_rows(min_row=2, values_only=True)
                    if row and row[0] not in (None, "合计")]
            self.assertEqual(len(rows), 6)
        finally:
            book.close()

    def test_output_filename_must_come_from_user_and_permission_is_enforced(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        root = base / "work"
        root.mkdir()
        transfer_source(root / "资金往来.xlsx")

        class Client:
            base_url, model = "https://model.invalid", "demo"

            def chat_tools(self, messages, tools):
                return {"content": "", "message": {"role": "assistant"}, "tool_calls": [
                    {"id": "1", "arguments": {"action": "review_transfers", "name": "资金往来.xlsx",
                     "data": json.dumps({"output": "别的文件.xlsx", "confirm": True},
                                        ensure_ascii=False)}}]}

        result = workspace_tools.run(
            Client(), conversation.messages("检查 资金往来.xlsx 并输出 复核表.xlsx", [], ""),
            root, permissions.Permissions(), lambda msg: True, Event(),
            checkpoint_dir=base / "ckpt")
        self.assertIn("输出文件名需来自用户明确要求", result)
        self.assertFalse((root / "别的文件.xlsx").exists())
        readonly = workspace_tools.run(
            Client(), conversation.messages("检查 资金往来.xlsx 并输出 别的文件.xlsx", [], ""),
            root, permissions.Permissions("只读"), lambda msg: True, Event(),
            checkpoint_dir=base / "ckpt")
        self.assertIn("未获授权", readonly)
        self.assertFalse((root / "别的文件.xlsx").exists())


if __name__ == "__main__":
    unittest.main()
