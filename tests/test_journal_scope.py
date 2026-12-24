from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from openpyxl import load_workbook

from tb_autofill import agent_tools, audit_index, dxn_paper, papers
from tb_autofill.models import JournalRow, JournalRows, LedgerRow, PaperData


class JournalScopeTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.paper = audit_index.find((), "1-010")
        self.rows = tuple(LedgerRow(code, name, path=name, opening=Decimal(0), ending=Decimal(0),
                                    debit=Decimal(0), credit=Decimal(0), year=2025, month=12)
                          for code, name in (("1001", "库存现金"), ("1002", "银行存款")))
        self.limited = JournalRows([JournalRow(12, "2025-12-31", "记-1", "2", "合成", "1002", Decimal(10))],
                                   complete=False)

    def test_batch_preserves_incomplete_scope_in_sampling_cutoff_and_checks(self):
        result = dxn_paper.build_all(self.root, subject_label="合成企业 / 2025-12", rows=self.rows,
                                     papers=[self.paper], resolve=lambda *_: self.paper,
                                     journals={"1001": JournalRows(), "1002": self.limited})
        book = load_workbook(self.root / result["files"][0], read_only=True)
        self.addCleanup(book.close)
        catalog = load_workbook(result["summary"], read_only=True)
        self.addCleanup(catalog.close)
        listed = next(row for row in catalog.worksheets[0].values if row[8] == result["files"][0])
        self.assertEqual(listed[7], len(book.sheetnames))
        for title in ("抽凭表", "货币资金截止性测试", "复核自检清单"):
            sheet = next(sheet for sheet in book if sheet.title.endswith(title))
            text = " ".join(str(cell) for row in sheet.values for cell in row if cell)
            self.assertIn("读取范围不完整" if title == "复核自检清单" else "抽样总体不完整", text)
            self.assertNotIn("截取", text)
        facts = papers._journal_facts(self.limited, self.rows[1])
        self.assertFalse(facts["tie"]["checked"])
        self.assertNotIn("最近", facts["scope_note"])

    def test_source_warning_reaches_agent_prepare_and_export_once(self):
        warning = "未匹配的冲销分录已排除。"
        data = PaperData(rows=self.rows, journal=self.limited, warnings=(warning,))
        context = Mock(prepared_workpapers={}, paper_library=(), focus="", subject_label="合成企业 / 2025-12",
                       gaps=[], evidence_rows={"1-010": ()})
        runtime = Mock(approved_path=str(self.root / "draft.xlsx"))
        args = {"index_no": "1-010"}
        with patch.object(agent_tools, "read_workpaper_facts", return_value=(self.paper, data, self.rows)), \
                patch.object(papers, "pack_request"), \
                patch.object(papers, "pack_result", return_value={"kind": "local", "validation_warnings": [warning]}):
            prepared = agent_tools.prepare_workpaper(context, args, runtime)
        self.assertEqual(prepared["warnings"], [warning])
        with patch.object(agent_tools, "_write_output", return_value=Path(runtime.approved_path)):
            exported = agent_tools.export_workpaper(context, args, runtime)
        self.assertEqual(exported["warnings"].count(warning), 1)
