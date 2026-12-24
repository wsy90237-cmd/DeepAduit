import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from tb_autofill import ai, audit_index, audit_job, excel_source

try:
    from test_excel_source import save_sheet, synthetic_pair
except ImportError:
    from tests.test_excel_source import save_sheet, synthetic_pair


def request(check, index="1-010", **extra):
    return {"name": "inspect_entries", "id": "私密编号", "raw": {"text": "私密内容"},
            "arguments": {"index": index, "check": check, **extra}}


class InvestigationLoopTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        paths = [Path(directory.name) / name for name in ("私密余额.xlsx", "私密凭证.xlsx")]
        for path, table in zip(paths, synthetic_pair()):
            save_sheet(path, table)
        source = excel_source.preview(*paths)
        _, rows = source.confirm(source.suggestions())
        library = audit_index.bundled()
        projects, _ = audit_job.plan(rows, library)
        self.client = Mock()
        self.args = source, projects, rows, library, self.client

    def test_zero_hits_then_followup_then_stop(self):
        self.client.chat_tools.side_effect = [
            {"content": "私密文本", "tool_calls": [request("negative"), request("sample", amount=986543)]},
            {"tool_calls": [request("negative"), request("sample")]},
            {"content": "伪造结论", "tool_calls": []}]
        notes = audit_job._investigate(*self.args)
        self.assertEqual(len(notes), 3)
        self.assertIn("未命中", notes[1])
        self.assertIn("第24行", notes[2])
        self.assertNotIn("伪造结论", str(notes))
        calls = self.client.chat_tools.call_args_list
        self.assertEqual(len(calls), 3)
        for call, action, count in zip(calls[1:], ("negative", "sample"), (0, 3)):
            messages, tools = call.args
            transcript = json.dumps([messages, tools], ensure_ascii=False)
            for private in ("合成", "私密", "986543", "2025", "银行存款", "应付账款"):
                self.assertNotIn(private, transcript)
            self.assertEqual(messages[-1]["role"], "tool")
            self.assertEqual(messages[-1]["tool_call_id"], messages[-2]["tool_calls"][0]["id"])
            self.assertEqual(json.loads(messages[-1]["content"]),
                             {"index": "1-010", "check": action, "hits": count})

    def test_zero_hits_and_early_finish_supplements_locally(self):
        self.client.chat_tools.side_effect = [
            {"tool_calls": [request("negative")]}, {"tool_calls": []}]
        progress = []
        notes = audit_job._investigate(*self.args, progress=progress.append)
        self.assertIn("本地规则补查", notes[0])
        self.assertIn("第24行", str(notes))
        self.assertIn("1002.01，借方 1.00 元", str(notes))
        self.assertIn("核对原始单据", str(notes))
        self.assertIn("第 2 轮", progress[1])
        self.assertLessEqual(len(notes) - 1, 5)
        self.assertEqual(self.client.chat_tools.call_count, 2)

    def test_limit_allows_final_review_only(self):
        self.client.chat_tools.side_effect = [
            {"tool_calls": [request(action, index)]} for index in ("1-010", "2-070")
            for action in ("negative", "sample", "cutoff")]
        notes = audit_job._investigate(*self.args)
        self.assertEqual(len(notes), 6)
        self.assertEqual(self.client.chat_tools.call_count, 6)

    def test_invalid_input_or_interrupted_review_uses_local_rules(self):
        for replies in ([{"tool_calls": [None, request([]), request("sample", "私密路径")]}],
                        [{"tool_calls": [request("sample")]}, ai.AIError("失败")]):
            self.client.chat_tools.side_effect = replies
            notes = audit_job._investigate(*self.args)
            self.assertIn("本地规则", notes[0])
            self.assertIn("截止测试", str(notes))
            self.assertEqual(str(notes).count("第24行"), 1)

    def test_stop_before_feedback(self):
        self.client.chat_tools.return_value = {"tool_calls": [request("sample")]}
        with self.assertRaisesRegex(ValueError, "停止"):
            audit_job._investigate(*self.args, verify=Mock(side_effect=[None, ValueError("停止")]))
        self.client.chat_tools.assert_called_once()
