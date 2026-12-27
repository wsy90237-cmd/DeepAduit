from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from openpyxl import load_workbook
from tb_autofill import agent, agent_ui, audit_index, audit_job, excel_source, fields

try:
    from test_excel_source import save_sheet, synthetic_pair
    from test_agent_acceptance import excel_probe
except ImportError:
    from tests.test_excel_source import save_sheet, synthetic_pair
    from tests.test_agent_acceptance import excel_probe


class AnnualJobTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        paths = self.root / "b.xlsx", self.root / "j.xlsx"
        for path, table in zip(paths, synthetic_pair()):
            save_sheet(path, table)
        self.source = excel_source.preview(*paths)
        subject, rows = self.source.confirm(self.source.suggestions())
        self.snapshot = agent.ProjectSnapshot(subject, tuple(rows), "合成公司 / 2025-12", "", "元",
                                               ("opening", "ending"), None, (), tuple(audit_index.bundled()))

    def test_request_and_source_guard(self):
        self.assertTrue(agent_ui._annual_request("请帮我把这两张表做成全套底稿"))
        self.assertFalse(agent_ui._annual_request("不要生成全部底稿"))
        self.assertFalse(agent_ui._annual_request("怎么生成整套底稿"))
        with self.assertRaisesRegex(ValueError, "任务已停止"):
            audit_job.run(self.snapshot, self.root / "draft", current=lambda: False)
        self.assertFalse((self.root / "draft").exists())

    def test_model_controls_priority_never_output_paths_or_values(self):
        rows, library = self.snapshot.rows, self.snapshot.paper_library
        projects, _ = audit_job.plan(rows, library)
        client = Mock()
        client.chat_tools.return_value = {"tool_calls": [
            {"name": "inspect_entries", "arguments": {"index": "1-010", "check": "sample"}},
            {"name": "inspect_entries", "arguments": {"index": "1-010", "check": "sample", "amount": 5}}]}
        notes = audit_job._investigate(self.source, projects, rows, library, client)
        self.assertEqual(len(notes), 2)
        self.assertIn("第24行", notes[1])
        for private in ("合成公司", "合成摘要", "合成账户"):
            self.assertNotIn(private, str(client.chat_tools.call_args))

    def test_profit_requires_clear_closing_voucher(self):
        source = self.source
        source.names.update({"4103": "本年利润", "6001": "主营业务收入"})
        values = (Decimal(0),) * 4 + (Decimal(10),) * 4 + (Decimal(0),) * 2
        source.accounts = {"6001": ("主营业务收入", values)}
        original = source.entries[0]
        line = replace(original, code="6001", debit=Decimal(10), credit=Decimal(0), summary="结转损益")
        closing = replace(line, code="4103", debit=Decimal(0), credit=Decimal(10))
        source.entries = (line, closing)
        self.assertEqual(source._occurrences(source.suggestions()), {"6001": 10})
        sale = replace(line, summary="销售", voucher="记-2", credit=Decimal(10), debit=Decimal(0))
        source.entries += (sale,)
        subject, rows = source.confirm(source.suggestions())
        self.assertEqual(rows[0].monthly_amounts, (10,) + (0,) * 11)
        source.entries = (line, replace(closing, summary="待核实"))
        self.assertEqual(source._occurrences(source.suggestions()), {})

    def test_whole_delivery_preserves_existing_values(self):
        ok, detail = excel_probe()
        if not ok:
            self.skipTest(detail)
        template = self.root / "template.xlsx"
        save_sheet(template, [["试算平衡表", "单位：元"], ["科目名称", "期初账面余额", "期末账面余额"],
                              ["银行存款", 77, None], ["应付账款", None, None]])
        snapshot = replace(self.snapshot, template_path=str(template), template_digest=fields.file_digest(template))
        with patch.object(excel_source, "reload_source", wraps=excel_source.reload_source) as parse:
            folder, count, gaps = audit_job.run(snapshot, self.root / "draft")
            # 年度账表读取一次，账面 TB 独立复核一次，各册共用年度快照。
            self.assertEqual(parse.call_count, 2)
        self.assertEqual(count, 2)
        self.assertTrue((folder / "账面TB.xlsx").exists())
        self.assertTrue((folder / "模板复核.csv").exists())
        self.assertEqual(fields.file_digest(template), snapshot.template_digest)
        filled = load_workbook(folder / "已填模板.xlsx")
        self.addCleanup(filled.close)
        self.assertEqual([filled.active[key].value for key in ("B3", "C3")], [77, 22])
        self.assertTrue(gaps)
        with self.assertRaises(FileExistsError):
            audit_job.run(snapshot, folder)
