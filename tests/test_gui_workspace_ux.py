"""工作台体验回归：来源失败行内提示，以及 Agent 运行中关窗真正退出。"""

from __future__ import annotations

from contextlib import ExitStack
from decimal import Decimal
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import tkinter as tk
import unittest
from unittest.mock import MagicMock, patch

from tb_autofill import agent_ui, dxn, excel_ui, gui, ledger_chat
from tb_autofill.models import LedgerRow, MatchResult, Subject, TargetField

try:
    from test_excel_source import save_sheet, synthetic_pair
except ImportError:
    from tests.test_excel_source import save_sheet, synthetic_pair


def _fake_store():
    return SimpleNamespace(
        has_key=True,
        data={"ai_enabled": False, "model": "synthetic", "prepared_by": "", "reviewed_by": ""},
        get_key=lambda *_args, **_kwargs: "synthetic-key",
        save_signers=lambda *_args, **_kwargs: None,
    )


def _dispose(app):
    """先撤销残留的 after 任务再销毁，避免 Tk 在销毁后执行已删除的回调命令。"""
    try:
        if not app.winfo_exists():
            return
    except tk.TclError:
        return
    for job in app.tk.call("after", "info"):
        app.tk.call("after", "cancel", job)
    app.destroy()


class WorkspaceUxTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        store = _fake_store()

        def isolated_settings(app):
            app.store = store
            app._pending_error = ""

        self.stack.enter_context(patch.object(gui.App, "_load_settings", isolated_settings))
        self.stack.enter_context(patch.object(gui.App, "_autodetect"))
        self.stack.enter_context(patch.object(gui.auditlog, "AuditLog", return_value=MagicMock()))
        self.stack.enter_context(patch.object(gui.knowledge, "LocalLibrary", return_value=MagicMock()))
        try:
            self.app = gui.App()
        except tk.TclError as exc:  # pragma: no cover - 取决于运行环境
            self.skipTest(f"无可用显示：{exc}")
        self.addCleanup(_dispose, self.app)
        self.app.withdraw()

    def test_account_tables_are_deferred_and_reused(self):
        app = self.app
        self.assertFalse(hasattr(app, "accounts_tree"))
        gui.workspace.navigate(app, "papers")
        tree = app.accounts_tree
        gui.workspace.navigate(app, "agent")
        gui.workspace.navigate(app, "papers")
        self.assertIs(app.accounts_tree, tree)

    def test_review_search_limits_bulk_actions_and_warns_about_hidden_writes(self):
        app = self.app
        row = LedgerRow("1002", "银行存款")
        app.results = [
            MatchResult(TargetField("TB", "B2", "货币资金", "ending"), [row], Decimal(2), "matched"),
            MatchResult(TargetField("TB", "B3", "库存现金", "ending"), amount=Decimal(4), status="matched"),
            MatchResult(TargetField("TB", "B4", "银行", "ending", value=0), amount=Decimal(1), status="matched"),
            MatchResult(TargetField("TB", "B5", "银行", "ending"), amount=Decimal(1), status="ambiguous"),
            MatchResult(TargetField("TB", "B6", "银行", "ending", is_formula=True), amount=Decimal(1), status="matched"),
        ]
        app.review_query.set(" 银行 ")
        app._select_all_fillable()
        self.assertEqual([r.selected for r in app.results], [True, False, False, False, False])
        app.review_query.set("tb!b3")
        app._select_all_fillable()
        self.assertIn("筛选外 1", app.stats.get())
        app._clear_selection()
        self.assertTrue(app.results[0].selected)
        self.assertFalse(app.results[1].selected)
        app.scan = SimpleNamespace(path=Path("synthetic.xlsx"))
        with patch.object(gui.filedialog, "asksaveasfilename", return_value="copy.xlsx"), \
                patch.object(gui.messagebox, "askyesno", return_value=False) as confirm, \
                patch.object(app, "_async") as write:
            app._write_excel()
            confirm.assert_called_once()
            write.assert_not_called()

    def test_review_difference_and_live_selected_filter(self):
        app = self.app
        target = TargetField("TB", "B2", "银行", "ending", value=1, unit_factor=Decimal(10000))
        item = MatchResult(target, amount=Decimal("1.000001"), status="matched", selected=True, overwrite=True)
        app.results = [item]
        app.filter_var.set("已有差异")
        app._refresh_tree()
        self.assertEqual(app.tree.get_children(), ("0",))
        self.assertEqual(app._row_values(item)[7], "0.000001")
        app.filter_var.set("已选中")
        app._toggle("0")
        self.assertFalse(app.tree.get_children())
        self.assertFalse(item.overwrite)

    def test_source_failure_expands_card_and_shows_inline_hint(self):
        self.assertFalse(self.app.home_source.winfo_manager())
        self.app._on_installations([])
        self.assertEqual(self.app.home_source.winfo_manager(), "grid")
        self.assertTrue(self.app.source_hint.winfo_manager())
        self.assertIn("未发现鼎信诺安装目录", self.app.source_hint_var.get())
        self.app._source_hint("")
        self.assertFalse(self.app.source_hint.winfo_manager())

    def _chat_project(self):
        app = self.app
        root = Path(self.stack.enter_context(TemporaryDirectory()))
        project = root / "合成 项目"
        marker = project / "data/powersj/c_kmyek.frm"
        marker.parent.mkdir(parents=True)
        marker.touch()
        drafts = [Subject("1", "星河公司", year, 12, str(project), ledger_id="3")
                  for year in (2024, 2025)]
        app.projects = [project]
        self.stack.enter_context(patch.object(dxn, "scan_projects", return_value=[]))
        self.stack.enter_context(patch.object(dxn, "list_subjects", return_value=drafts))
        self.stack.enter_context(patch("tb_autofill.evidence_ui.activate_project"))
        self.stack.enter_context(patch.object(agent_ui, "start", side_effect=AssertionError("不应调用模型")))
        read = self.stack.enter_context(patch.object(dxn, "read_ledger", return_value=[
            LedgerRow("1002", "银行存款", ending=Decimal(22), year=2025, month=12)]))
        app._async = lambda label, work, done, **kwargs: done(work())
        return project, drafts, read

    def test_drop_project_and_template_resumes_after_inline_choices(self):
        app = self.app
        project, drafts, read = self._chat_project()
        template = project.parent / "合成 TB.xlsx"
        save_sheet(template, [["科目名称", "期末余额"], ["银行存款", None]])
        original = template.read_bytes()
        ledger_chat.drop(app, [project / "data", template])
        read.assert_not_called()
        app.agent_question_submit("2025年")
        self.assertEqual(app.loaded_subject, drafts[1])
        self.assertEqual(app.current_subject, drafts[1])
        self.assertIsNone(app.scan)
        app.agent_question_submit("千元")
        self.assertEqual(app.results[0].amount, Decimal("0.022"))
        self.assertEqual(template.read_bytes(), original)
        self.assertFalse(app.agent_chat_turns)
        self.assertIsNone(app.agent_prompt_active)

    def test_project_selection_preserves_discovered_key(self):
        project, drafts, _ = self._chat_project()
        key = project.parent / "alias" / ".." / project.name
        with patch.object(dxn, "projects_at", return_value=[key]):
            ledger_chat.drop(self.app, [project])
            self.app.agent_question_submit("2025年")
        self.assertEqual(self.app.loaded_subject, drafts[1])
        self.assertEqual(self.app.projects, [key])

    def test_name_then_template_path_without_model(self):
        app = self.app
        project, drafts, read = self._chat_project()
        app.agent_input.insert("1.0", "读取鼎信诺的星河公司2025年账套，只匹配期末")
        agent_ui._send(app)
        self.assertEqual(read.call_args.args[0], drafts[1])
        self.assertEqual(app.loaded_subject, drafts[1])
        self.assertEqual(app.period_var.get(), "ending")
        self.assertIn("报表项目", app.agent_chat.get("1.0", "end"))
        template = project.parent / "合成 TB.xlsx"
        save_sheet(template, [["科目名称", "期初余额", "期末余额"], ["银行存款", None, None]])
        ledger_chat.drop(app, [template])
        app.agent_question_submit("元")
        self.assertEqual([r.target.period for r in app.results], ["ending"])
        self.assertEqual(app.results[0].amount, 22)
        read.assert_called_once()

    @unittest.skipUnless(os.name == "nt", "Windows 本地路径")
    def test_paste_folder_and_template_without_model(self):
        app = self.app
        project, drafts, read = self._chat_project()
        template = project.parent / "合成 TB.xlsx"
        save_sheet(template, [["科目名称", "期末余额"], ["银行存款", None]])
        app.agent_input.insert("1.0", f'账套在 "{project}"，模板在 "{template}"，只匹配期末')
        agent_ui._send(app)
        read.assert_not_called()
        app.agent_question_submit("2")
        self.assertEqual(app.current_subject, drafts[1])
        app.agent_question_submit("元")
        self.assertEqual(app.results[0].amount, 22)
        self.assertEqual(app.period_var.get(), "ending")

    def test_partial_name_requires_confirmation_even_if_unique(self):
        app = self.app
        _, drafts, read = self._chat_project()
        app.agent_input.insert("1.0", "读取鼎信诺星河2025年账套")
        agent_ui._send(app)
        read.assert_not_called()
        app.agent_question_submit("1")
        self.assertEqual(app.current_subject, drafts[1])

    def test_stale_choice_cannot_switch_ledger(self):
        app = self.app
        project, _, read = self._chat_project()
        ledger_chat.drop(app, [project])
        app.month_var.set("6")
        app.agent_question_submit("1")
        read.assert_not_called()
        self.assertIn("变化", app.agent_chat.get("1.0", "end"))

    def test_reverse_order_excel_drop_auto_matches(self):
        app = self.app
        project, _, read = self._chat_project()
        files = [project / "余额.xlsx", project / "序时簿.xlsx"]
        for path, rows in zip(files, synthetic_pair()):
            save_sheet(path, rows)
        ledger_chat.drop(app, files[::-1])
        self.assertIsNone(app.agent_prompt_active)
        self.assertEqual(app.loaded_subject.name, "合成公司")
        self.assertEqual(app.rows[0].ending, 22)
        read.assert_not_called()

    def test_single_balance_auto_finds_same_year_journal_and_suggests_reports(self):
        app = self.app
        project, _, read = self._chat_project()
        balance, journal = synthetic_pair()
        path = project / "科目余额表2025年.xlsx"
        save_sheet(path, balance)
        save_sheet(project / "凭证序时簿2025.xlsx", journal)
        save_sheet(project / "凭证序时簿2024.xlsx", balance)
        ledger_chat.drop(app, [path])
        self.assertIn("凭证序时簿2025", app.agent_chat.get("1.0", "end"))
        self.assertIsNone(app.agent_prompt_active)
        self.assertNotIn("一级科目核对", app.agent_chat.get("1.0", "end"))
        self.assertEqual(app.loaded_subject.name, "合成公司")
        self.assertEqual(app.account_reports["1002"], "货币资金")
        self.assertEqual(len(dxn.read_journal(app.loaded_subject, "1002")), 12)
        read.assert_not_called()

    def test_balance_without_journal_asks_identity_then_allows_tb(self):
        app = self.app
        project, _, _ = self._chat_project()
        path = project / "科目余额表2025年.xlsx"
        save_sheet(path, synthetic_pair()[0])
        ledger_chat.drop(app, [path])
        self.assertIsNone(app.loaded_subject)
        app.agent_question_submit("星河公司")
        app.agent_question_submit("确认导入")
        subject = app.loaded_subject
        self.assertEqual((subject.name, subject.year, subject.source_path), ("星河公司", 2025, ""))
        self.assertEqual(gui.excel_source.reload_source(subject).ledger(subject), app.rows)
        with self.assertRaisesRegex(ValueError, "序时簿"):
            dxn.read_journal(subject, "1002")
        template = project / "合成 TB.xlsx"
        save_sheet(template, [["科目名称", "期末余额"], ["银行存款", None]])
        ledger_chat.drop(app, [template])
        app.agent_question_submit("元")
        self.assertEqual(app.results[0].amount, 22)
        path.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            gui.excel_source.verify(subject)

    def test_multiple_nearby_journals_require_a_choice(self):
        app = self.app
        project, _, _ = self._chat_project()
        balance, journal = synthetic_pair()
        path = project / "科目余额表2025年.xlsx"
        save_sheet(path, balance)
        for name in ("A", "B"):
            save_sheet(project / f"{name}凭证序时簿2025.xlsx", journal)
        with patch.object(gui.excel_source, "preview", wraps=gui.excel_source.preview) as preview:
            ledger_chat.drop(app, [path])
            preview.assert_not_called()
            app.agent_question_submit("2")
            self.assertEqual(preview.call_args.args[1].name, "B凭证序时簿2025.xlsx")
            self.assertIsNone(app.agent_prompt_active)
            self.assertEqual(app.loaded_subject.name, "合成公司")

    def test_missing_root_names_can_be_supplied_in_one_reply(self):
        app = self.app
        project, _, _ = self._chat_project()
        balance = synthetic_pair()[0]
        for code in ("1556", "1557"):
            balance.insert(-1, [code + ".01", "合成明细", "", ""] + [0] * 10)
        path = project / "余额.xlsx"
        save_sheet(path, balance)
        ledger_chat.drop(app, [path])
        app.agent_question_submit("合成公司 2025年")
        app.agent_question_submit("1556 甲科目，1557 乙科目")
        app.agent_question_submit("确认")
        names = {row.code: row.name for row in app.rows}
        self.assertEqual((names["1556"], names["1557"]), ("甲科目", "乙科目"))

    def _send(self, text):
        self.app.agent_input.insert("1.0", text)
        agent_ui._send(self.app)

    def test_desktop_year_filter_then_local_balance_and_clear(self):
        app = self.app
        project, _, _ = self._chat_project()
        balance, journal = synthetic_pair()
        save_sheet(project / "科目余额表2025年.xlsx", balance)
        save_sheet(project / "科目余额表2024年.xlsx", balance)
        save_sheet(project / "凭证序时簿2025年.xlsx", journal)
        with patch.object(ledger_chat, "_desktop", return_value=project):
            self._send("帮我读取桌面上2025年的科目余额表")
        self.assertEqual(app.loaded_subject.name, "合成公司")
        self.assertIsNone(app.agent_prompt_active)
        self._send("银行存款的期末余额是多少？")
        self.assertIn("22.00 元", app.agent_chat.get("1.0", "end"))
        self.assertFalse(app.agent_chat_turns)
        agent_ui._clear(app)
        self.assertEqual(app.agent_chat.get("1.0", "end").strip(), "")

    def test_conflicting_file_year_blocks_automatic_activation(self):
        app = self.app
        project, _, _ = self._chat_project()
        files = [project / "余额表2024.xlsx", project / "序时簿2025.xlsx"]
        for path, rows in zip(files, synthetic_pair()):
            save_sheet(path, rows)
        with self.assertRaisesRegex(ValueError, "不一致"):
            ledger_chat.drop(app, files)
        self.assertIsNone(app.loaded_subject)

    def test_duplicate_name_balance_query_asks_once_and_uses_selected_code(self):
        app = self.app
        _, drafts, _ = self._chat_project()
        app.loaded_subject = drafts[1]
        app.rows = [LedgerRow("660201", "其他", path="管理费用/其他", ending=Decimal(25)),
                    LedgerRow("660301", "其他", path="财务费用/其他", ending=Decimal(13))]
        self._send("其他期末余额多少")
        self.assertIsNotNone(app.agent_question_submit)
        self._send("660301")
        self.assertIn("13.00 元", app.agent_chat.get("1.0", "end"))
        self.assertNotIn("25.00 元", app.agent_chat.get("1.0", "end"))

    def test_partial_match_question_can_pause_and_resume_in_composer(self):
        app = self.app
        project, drafts, read = self._chat_project()
        ledger_chat.drop(app, [project])
        self.assertEqual(app.agent_composer.winfo_manager(), "grid")
        self._send("你这个能力怎么样")
        self.assertIn("自动匹配", app.agent_chat.get("1.0", "end"))
        self._send("稍后")
        self.assertIsNone(app.agent_question_submit)
        read.assert_not_called()
        self._send("继续")
        self._send("第二个")
        self.assertEqual(app.loaded_subject, drafts[1])
        read.assert_called_once()
        self.assertFalse(app.agent_chat_turns)

    def test_stale_paused_match_cannot_be_resumed(self):
        app = self.app
        project, _, read = self._chat_project()
        ledger_chat.drop(app, [project])
        self._send("暂停")
        app._context_revision += 1
        self._send("继续")
        read.assert_not_called()
        self.assertIsNone(app.agent_prompt_active)
        self.assertIn("变化", app.agent_chat.get("1.0", "end"))

    def test_excel_and_template_together_only_ask_for_missing_unit(self):
        app = self.app
        project, _, _ = self._chat_project()
        template, balance, journal = [project / f"{name}.xlsx" for name in ("TB", "甲", "乙")]
        save_sheet(template, [["科目名称", "期初余额", "期末余额"], ["银行存款", None, None]])
        for file, rows in zip((balance, journal), synthetic_pair()):
            save_sheet(file, rows)
        files = [journal, template, balance]
        original = [file.read_bytes() for file in files]
        ledger_chat.drop(app, files)
        self.assertEqual(app.loaded_subject.name, "合成公司")
        self._send("元")
        self.assertEqual([r.amount for r in app.results], [10, 22])
        self.assertIsNone(app.agent_prompt_active)
        self.assertEqual([file.read_bytes() for file in files], original)
        self.assertFalse(app.agent_chat_turns)
        agent_ui._clear(app)
        self.assertIsNone(app.ledger_actions)

    def test_only_custom_roots_asked_and_can_be_corrected_in_bulk(self):
        app = self.app
        project, _, _ = self._chat_project()
        balance, journal = synthetic_pair()
        for code in ("8100", "8200"):
            balance.insert(-1, [code, "专用科目" + code, "", ""] + [0] * 10)
        files = [project / "余额.xlsx", project / "序时簿.xlsx"]
        for path, rows in zip(files, (balance, journal)):
            save_sheet(path, rows)
        with patch.object(agent_ui, "prompt_question", wraps=agent_ui.prompt_question) as prompt:
            ledger_chat.drop(app, files)
            question = prompt.call_args.args[1]
            self.assertIn("8100", question)
            self.assertNotIn("银行存款", question)
            self.assertNotIn("应付账款", question)
            self._send("8100 贷 非损益，8200 借 损益")
        rows = {row.code: row for row in app.rows}
        self.assertEqual(rows["8100"].direction, "贷")
        self.assertTrue(rows["8200"].is_profit_loss)
        self.assertEqual(app.account_reports["8100"], "待确认")
        self._send("8100 货币资金，8200 未知项目")
        self.assertEqual(app.account_reports["8100"], "待确认")
        self._send("8100 货币资金，8200 5-110")
        self.assertEqual(app.account_reports["8100"], "货币资金")
        self.assertEqual(app.account_reports["8200"], "管理费用")
        self.assertFalse(app.agent_chat_turns)

    def test_confirm_one_source_for_both_periods_on_same_row(self):
        app = self.app
        project, drafts, _ = self._chat_project()
        app.loaded_subject = drafts[1]
        app.rows = [LedgerRow(code, "其他", path=parent + "/其他", level=2,
                              opening=Decimal(10), ending=Decimal(amount))
                    for code, parent, amount in [("660201", "管理费用", 25), ("660301", "财务费用", 13)]]
        template = project.parent / "两期.xlsx"
        save_sheet(template, [["科目名称", "期初余额", "期末余额"], ["其他", None, None]])
        ledger_chat.drop(app, [template])
        self._send("元")
        self._send("660301")
        self.assertIsNone(app.agent_prompt_active)
        self.assertEqual([r.amount for r in app.results], [10, 13])
        self.assertEqual([r.method for r in app.results], ["manual", "manual"])

    def test_plain_dxn_statement_scans_without_preselected_project(self):
        app = self.app
        project, drafts, read = self._chat_project()
        app.projects = []
        dxn.scan_projects.return_value = [project]
        app.agent_input.insert("1.0", "账套在鼎信诺里面")
        agent_ui._send(app)
        dxn.scan_projects.assert_called_once_with("")
        read.assert_not_called()
        app.agent_question_submit("2025年")
        self.assertEqual(app.loaded_subject, drafts[1])

    def test_dxn_conversational_location_is_not_part_of_name(self):
        for phrase in ("去鼎信诺里面找一下账套", "账套在鼎信诺里面，帮我自动匹配", "你帮我看一下鼎信诺里的账套"):
            self.assertEqual(ledger_chat._filters(phrase), ("", None, None))
        self.assertEqual(ledger_chat._filters("账套在鼎信诺里面，是星河公司2025年"), ("星河公司", 2025, None))

    def test_missing_period_and_name_do_not_fall_back_to_first(self):
        app = self.app
        project, _, read = self._chat_project()
        for text in ("读取鼎信诺星河公司2023年账套", "读取鼎信诺星海公司账套"):
            app.agent_input.insert("1.0", text)
            agent_ui._send(app)
            self.assertIn("没有符合条件", app.agent_chat.get("1.0", "end"))
        read.assert_not_called()
        self.assertIsNone(app.loaded_subject)

    def test_ambiguous_field_answer_uses_real_manual_validation(self):
        app = self.app
        project, drafts, _ = self._chat_project()
        app.loaded_subject = drafts[1]
        app.rows = [LedgerRow(code, "其他", path=parent + "/其他", level=2, ending=Decimal(amount))
                    for code, parent, amount in [("660201", "管理费用", 25), ("660301", "财务费用", 13)]]
        template = project.parent / "待核.xlsx"
        save_sheet(template, [["科目名称", "期末余额"], ["其他", None]])
        ledger_chat.drop(app, [template])
        app.agent_question_submit("元")
        self.assertEqual(app.results[0].status, "ambiguous")
        app.agent_question_submit("660301")
        self.assertEqual(app.results[0].source_ids, ["660301"])
        self.assertEqual(app.results[0].amount, 13)
        self.assertEqual(app.results[0].method, "manual")

    def test_excel_import_cancel_confirm_review_and_switch_source(self):
        app = self.app
        folder = Path(self.stack.enter_context(TemporaryDirectory()))
        paths = [folder / "合成余额.xlsx", folder / "合成凭证.xlsx"]
        for path, rows in zip(paths, synthetic_pair()):
            save_sheet(path, rows)
        app._async = lambda label, work, done: done(work())
        self.stack.enter_context(patch("tb_autofill.evidence_ui.activate_project"))
        self.stack.enter_context(patch.object(excel_ui.filedialog, "askopenfilename", side_effect=paths * 2))
        app.home_select.invoke()
        app.home_excel.invoke()
        dialog = next(child for child in app.winfo_children() if isinstance(child, excel_ui.Review))
        dialog.destroy()
        self.assertIsNone(app.loaded_subject)
        self.assertTrue(app.home_source.winfo_manager())
        app.home_excel.invoke()
        dialog = next(child for child in app.winfo_children() if isinstance(child, excel_ui.Review))
        with patch.object(gui.messagebox, "showwarning") as alert:
            dialog.confirm()
            alert.assert_called_once()
        dialog.accept_scope.set(True)
        dialog.confirm()
        self.assertFalse(app.home_source.winfo_manager())
        self.assertEqual(app.loaded_subject.name, "合成公司")
        self.assertTrue(app.home_import_review.winfo_manager())
        self.assertEqual(len(app.rows), 3)
        template = folder / "合成TB.xlsx"
        save_sheet(template, [["科目名称", "期末余额"], ["银行存款", None]])
        app.template_var.set(str(template))
        app._recognize(open_review=True)
        self.assertEqual(app.results[0].amount, 22)
        app.home_import_review.invoke()
        dialog = next(child for child in app.winfo_children() if isinstance(child, excel_ui.Review))
        dialog.confirm()
        self.assertIsNotNone(app.scan)
        app.project_var.set("切换至鼎信诺")
        self.assertIsNone(app.loaded_subject)
        self.assertIsNone(app.scan)
        self.assertFalse(app.home_import_review.winfo_manager())
        self.assertFalse(app.rows)

    def test_project_and_subject_failures_also_report_inline(self):
        self.app._on_projects([])
        self.assertIn("未找到含科目余额数据库", self.app.source_hint_var.get())
        self.app._on_subjects([])
        self.assertIn("未识别到可用主体", self.app.source_hint_var.get())

    def test_close_while_agent_running_stops_then_exits_when_idle(self):
        self.app.agent_running = True
        with patch.object(gui.messagebox, "askyesno", return_value=True) as ask, \
                patch.object(agent_ui, "stop") as stop:
            self.app._request_close()
        ask.assert_called_once()
        stop.assert_called_once_with(self.app)
        self.assertTrue(self.app._close_after_agent)
        self.assertTrue(self.app.winfo_exists())
        # 本地写入未结束前不关窗。
        self.assertFalse(self.app._close_after_agent_when_idle())
        self.assertTrue(self.app.winfo_exists())
        # 收尾完成后自动关窗（销毁后 Tk 命令不可再调用，异常本身即证明已关闭）。
        self.app.agent_running = False
        self.assertTrue(self.app._close_after_agent_when_idle())
        with self.assertRaises(tk.TclError):
            self.app.winfo_exists()

    def test_close_while_agent_running_keeps_window_when_user_declines(self):
        self.app.agent_running = True
        with patch.object(gui.messagebox, "askyesno", return_value=False), \
                patch.object(agent_ui, "stop") as stop:
            self.app._request_close()
        stop.assert_not_called()
        self.assertFalse(getattr(self.app, "_close_after_agent", False))
        self.assertTrue(self.app.winfo_exists())


if __name__ == "__main__":
    unittest.main()
