"""Synthetic isolation and failure tests for one-message audit trials."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font

from tb_autofill import agent, agent_ui, audit_job, dxn_paper, excel_source, excel_ui, ledger_chat
try:
    from test_excel_source import save_sheet, synthetic_pair
except ImportError:
    from tests.test_excel_source import save_sheet, synthetic_pair


class TrialWorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.paths = [self.root / name for name in ("余额.xlsx", "序时簿.xlsx")]
        balance, journal = synthetic_pair()
        balance.insert(-1, ["1122.01", "销货款", "", ""] + [0] * 10)
        for path, rows in zip(self.paths, (balance, journal)):
            save_sheet(path, rows)
        self.source = excel_source.preview(*self.paths)
        self.app = SimpleNamespace(
            _context_revision=1, annual_trial=True, annual_deepseek=True,
            store=SimpleNamespace(data={"ai_enabled": True}), _audit=Mock(),
            _async=lambda text, work, done, on_error: done(work()))
        self.client = Mock(base_url="https://api.deepseek.com", model="合成模型")
        self.client.paper_text.return_value = {"answer": '{"accounts":[{"code":"1122",'
            '"name":"应收账款","direction":"借","profit":false}]}'}
        factory = patch.object(excel_ui.ai.DeepSeekClient, "from_store", return_value=self.client)
        factory.start()
        self.addCleanup(factory.stop)

    def test_trial_waits_for_preview_and_uses_same_client(self):
        loaded = Mock()
        with patch.object(ledger_chat, "_ask") as ask, patch.object(agent_ui, "_annual_trial") as trial:
            excel_ui.annual_pair(self.app, self.source, None, loaded)
            self.client.paper_text.assert_not_called()
            trial.assert_not_called()
            preview = ask.call_args.args[1]
            for field in (self.client.base_url, self.client.model, "候选名", "分录总数"):
                self.assertIn(field, preview)
            ask.call_args.args[-1]("智能核查并生成")
            self.client.paper_text.assert_called_once()
            for field in ("合成公司", "合成摘要", str(self.root)):
                self.assertNotIn(field, str(self.client.paper_text.call_args))
            trial.assert_called_once()
            self.assertIs(trial.call_args.kwargs["client"], self.client)
            loaded.assert_not_called()

    def test_changed_context_and_redirected_endpoint_cannot_send(self):
        with patch.object(ledger_chat, "_ask") as ask, patch.object(ledger_chat, "_error") as error:
            excel_ui.annual_pair(self.app, self.source, None, Mock())
            self.app._context_revision += 1
            ask.call_args.args[-1]("智能核查并生成")
            self.client.base_url = "https://api.deepseek.com.invalid"
            excel_ui.annual_pair(self.app, self.source, None, Mock())
            ask.assert_called_once()
            self.assertEqual(error.call_count, 2)
            self.client.paper_text.assert_not_called()

    def test_source_change_during_suggestion_blocks_trial(self):
        def change(request):
            self.paths[0].write_bytes(b"edited")
            return self.client.paper_text.return_value

        self.client.paper_text.side_effect = change
        with patch.object(ledger_chat, "_ask") as ask, patch.object(ledger_chat, "_error") as error, \
                patch.object(agent_ui, "_annual_trial") as trial:
            excel_ui.annual_pair(self.app, self.source, None, Mock())
            ask.call_args.args[-1]("智能核查并生成")
            trial.assert_not_called()
            self.assertIn("变化", error.call_args.args[1])

    def test_batch_failure_never_publishes_partial_work(self):
        subject, rows = self.source.confirm(excel_ui.excel_suggestions.local_choices(self.source))
        snapshot = agent.ProjectSnapshot(subject, tuple(rows), "合成公司", "", "元",
                                         ("opening", "ending"), None, (), ())
        destination = self.root / "output"

        def fail(path, *args, **kwargs):
            path.write_bytes(b"partial")
            raise OSError("写入失败")

        with patch.object(audit_job.trial_balance, "generate", side_effect=fail), \
                patch.object(audit_job.dxn_paper, "build_all", return_value={"papers": 0}):
            for _ in range(10):
                with self.assertRaisesRegex(OSError, "写入失败"):
                    audit_job.run(snapshot, destination, provisional=True)
                self.assertFalse(destination.exists())
                self.assertFalse(list(self.root.glob(".audit-*")))


class TrialCommandTests(unittest.TestCase):
    def test_intent_boundaries(self):
        for text, expected in (
            ("生成银行询证函和往来询证函草稿", {"bank", "trade"}),
            ("读取桌面余额表和序时簿，本地试跑全套底稿并生成银行和往来询证函，负数客商重分类",
             {"bank", "trade", "reclass"}),
            ("生成银行询证函，负数往来重分类", {"bank", "reclass"}),
            ("往来重分类是什么意思", set()),
            ("不要生成银行询证函", set()),
            ("怎么做供应商询证函？", set()),
        ):
            with self.subTest(text=text):
                self.assertEqual(agent_ui._letter_request(text), expected)

    def test_style_cache_isolation_under_repeated_writes(self):
        for offset in range(3):
            book = Workbook()
            for i in range(offset):
                book.active.cell(i + 1, 1, "other").font = Font(name=f"synthetic{i}")
            sheet = dxn_paper.Sheet(book, "样式", (20,))
            for i in range(1, 2001):
                sheet.cell(i, 1, i, money=True)
            sheet.ws["A1"].font = Font(name="changed")
            sheet.ws["A2"].number_format = "General"
            sheet.cell(2001, 1, 2001, money=True)
            stream = BytesIO()
            book.save(stream)
            book.close()
            stream.seek(0)
            saved = load_workbook(stream)
            try:
                for pos in ("A3", "A2001"):
                    cell = saved["样式"][pos]
                    self.assertEqual(cell.font.name, dxn_paper.BODY_FONT.name)
                    self.assertEqual(cell.number_format, dxn_paper.MONEY_FORMAT)
                    self.assertEqual(cell.border.left.style, "thin")
            finally:
                saved.close()
