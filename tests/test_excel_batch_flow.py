import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from tb_autofill import excel_source, excel_ui, ledger_chat

try:
    from test_excel_source import save_sheet, synthetic_pair
except ImportError:
    from tests.test_excel_source import save_sheet, synthetic_pair


class BatchImportTests(unittest.TestCase):
    def setUp(self):
        try:
            self.app = app = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(app.destroy)
        app.withdraw()
        app._context_revision, app.busy, app.loaded_subject = 0, False, None
        app.store = SimpleNamespace(data={"ai_enabled": True})
        app._audit = Mock()
        app._async = lambda _, work, done, on_error: done(work())
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = [Path(folder.name) / name for name in ("余额.xlsx", "序时簿.xlsx")]
        balance, journal = synthetic_pair()
        for code, name in (("1122", "销货款"), ("1491", "销售代理佣金")):
            balance.insert(-1, [code + ".01", name, "", ""] + [0] * 10)
        for code, name, amounts in (("8888", "测试甲", (1, -1)), ("7777.01", "测试乙_明细", (1, 2, -3))):
            journal.extend(journal[1][:11] + [code, name, "人民币", n, n, None] for n in amounts)
        for path, rows in zip(self.paths, (balance, journal)):
            save_sheet(path, rows)
        self.source = excel_source.preview(*self.paths)

    def dialog(self):
        self.app.update_idletasks()
        return next(w for w in self.app.winfo_children() if isinstance(w, excel_ui.Review))

    def test_local_trial_does_not_activate_or_authorize(self):
        app = self.app
        app.scan = None
        app.agent_state_var, app._audit, app._post = Mock(), Mock(), Mock()
        with patch.object(ledger_chat, "_desktop", return_value=self.paths[0].parent), \
                patch.object(ledger_chat, "_say"), patch.object(ledger_chat, "_ask") as ask, \
                patch.object(excel_ui.ai.DeepSeekClient, "from_store") as client, \
                patch.object(ledger_chat.agent_ui, "_show_delivery"), \
                patch("tb_autofill.audit_job.run", return_value=(self.paths[0].parent, 2, [])) as run:
            ledger_chat.start(app, "读取两张表，本地试跑全套底稿", self.paths, [])
            run.assert_called_once()
            self.assertTrue(run.call_args.kwargs["provisional"])
            self.assertFalse(run.call_args.args[0].template_path)
            self.assertIsNone(app.loaded_subject)
            ask.assert_not_called()
            client.assert_not_called()
            self.assertFalse(ledger_chat.agent_ui._annual_request("先别本地试跑全套底稿"))

    def test_local_generation_keeps_exception_review(self):
        app = self.app
        app.annual_requested = app.annual_local = True
        with patch.object(ledger_chat, "_say"), patch.object(ledger_chat, "_ask") as ask, \
                patch.object(excel_ui.ai.DeepSeekClient, "from_store") as client:
            ledger_chat._confirm_excel(app, self.source, "", None)
            ask.assert_not_called()
            client.assert_not_called()
            self.assertIsNotNone(self.dialog())

    @patch.object(excel_ui.ai.DeepSeekClient, "from_store")
    def test_annual_preview_once_and_resume_after_exceptions(self, factory):
        app = self.app
        app.annual_requested = True
        client = factory.return_value
        client.base_url, client.model = "https://service.invalid", "合成模型"
        client.paper_text.return_value = {"answer": json.dumps({"accounts": [
            dict(code=k, name=v, direction="借", profit=False)
            for k, v in [("1122", "应收账款"), ("1491", "合同取得成本")]]})}
        def activate(app, source, subject, rows):
            app.loaded_subject = subject
        with patch.object(ledger_chat, "_ask") as ask, patch.object(excel_ui, "activate", activate), \
                patch.object(ledger_chat.agent_ui, "_annual_job") as job:
            ledger_chat._confirm_excel(app, self.source, "", None)
            client.paper_text.assert_not_called()
            for field in (client.base_url, "通用标签", "候选条数", "6 轮"):
                self.assertIn(field, ask.call_args.args[1])
            ask.call_args.args[-1]("智能核查并生成")
            client.paper_text.assert_called_once()
            job.assert_not_called()
            self.dialog().confirm()
            job.assert_called_once_with(app, authorized=True, approved_client=client)
            ask.assert_called_once()

    @patch.object(excel_ui.ai.DeepSeekClient, "from_store")
    @patch.object(excel_ui.dialogs, "askyesno", return_value=True)
    def test_model_preview_before_request_and_one_approval_resumes_task(self, preview, factory):
        client = factory.return_value
        client.base_url, client.model = "https://service.invalid", "合成模型"

        def answer(request):
            preview.assert_called_once()
            scope = preview.call_args.args[1]
            for text in (client.base_url, client.model, "通用标签", "2 个一级编码"):
                self.assertIn(text, scope)
            self.assertNotIn("合成公司", str(request))
            rows = [{"code": a["code"], "name": a["candidates"][0], "direction": "借", "profit": False}
                    for a in request["context"]["accounts"]]
            return {"answer": json.dumps({"accounts": rows})}
        client.paper_text.side_effect = answer
        with patch.object(excel_ui, "activate") as activate, patch.object(ledger_chat, "_match") as match:
            ledger_chat._confirm_excel(self.app, self.source, "both", "TB.xlsx")
            dialog = self.dialog()
            client.paper_text.assert_called_once()
            activate.assert_not_called()
            match.assert_not_called()
            text = "".join(w.cget("text") for w in dialog.winfo_children() if isinstance(w, tk.Label))
            for value in ("8888（2 条）", "7777.01（3 条）", "仅保留在差异清单", "不计入 TB 或抽凭"):
                self.assertIn(value, text)
            self.assertEqual(dialog.fields["1122"][0].get(), "应收账款")
            dialog.fields["1491"][0].set("自定义名称")
            dialog.confirm()
            rows = {r.code: r for r in activate.call_args.args[-1]}
            self.assertEqual(rows["1491"].name, "自定义名称")
            self.assertNotIn("8888", rows)
            match.assert_called_once_with(self.app, "TB.xlsx", "both")

    @patch.object(excel_ui.ai.DeepSeekClient, "from_store")
    @patch.object(excel_ui.dialogs, "askyesno", return_value=False)
    def test_no_consent_only_local_and_changed_source_blocked(self, _, factory):
        loaded = Mock()
        excel_ui.review_pair(self.app, self.source, loaded)
        dialog = self.dialog()
        factory.return_value.paper_text.assert_not_called()
        self.assertEqual(dialog.fields["1491"][0].get(), "合同取得成本")
        self.paths[1].write_bytes(b"changed")
        with patch.object(excel_ui.dialogs, "showwarning") as warn:
            dialog.confirm()
            warn.assert_called_once()
        loaded.assert_not_called()

    @patch.object(excel_ui.ai.DeepSeekClient, "from_store")
    @patch.object(excel_ui.dialogs, "askyesno", return_value=True)
    def test_failed_model_leaves_local_batch_pending(self, _, factory):
        self.app._async = lambda label, work, done, on_error: on_error(ValueError("invalid"))
        loaded = Mock()
        excel_ui.review_pair(self.app, self.source, loaded)
        dialog = self.dialog()
        self.assertIn("本地建议", dialog.batch)
        self.assertEqual(dialog.fields["1122"][0].get(), "应收账款")
        loaded.assert_not_called()
