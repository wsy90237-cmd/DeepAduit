"""桌面 Agent 冒烟测试：真实 ``App`` + 脚本化假模型，不联网、不读真实账套。

覆盖两条路径：

* 只勾选 TB 副本：假模型依次调用 ``scan_template``、``export_tb_copy``、``finish(done)``，
  自动确认启动与写入后，真实 Agent 页应把 TB 副本与待处理清单登记为产物，原模板字节不变。
* 同时勾选整册底稿却不填报表项目索引：假模型只扫描模板后结束，本地核对应把结果降级为
  ``partial``，缺口包含“整册底稿未指定报表项目范围”。

写入 Excel 的步骤替换成本地合成的字节，避免依赖 Excel COM；临时目录放在工作区
``build/`` 下，Windows 沙箱下也可写。没有可用显示时整体跳过。
"""

from __future__ import annotations

import json
import os
from contextlib import ExitStack
from decimal import Decimal
from pathlib import Path
import shutil
import time
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from openpyxl import Workbook, load_workbook

from tb_autofill import agent_tools, agent_ui, gui, theme, workspace
from tb_autofill.agent import ApprovalDecision
from tb_autofill.models import JournalRows, LedgerRow, MatchResult, PaperData, Subject, TargetField

BUILD = Path(__file__).resolve().parents[1] / "build"
TIMEOUT_SECONDS = 60


def make_template(path):
    """最小合成模板：单个“期末余额”字段，供真实本地扫描/匹配使用。"""
    book = Workbook()
    sheet = book.active
    sheet.title = "期末"
    sheet.append(["科目名称", "期末余额"])
    sheet.append(["库存现金", None])
    book.save(path)
    book.close()


def balanced_checks_for(_path, scan):
    """让本地合成模板在“已核验平衡”路径上运行；真实检查逻辑由 workbook 测试覆盖。"""
    keys = {(field.sheet, field.period, field.basis)
            for field in scan.fields if field.measure == "balance"}
    return [(sheet, period, basis, "借贷余额", ("B2", "B3"), Decimal("0"))
            for sheet, period, basis in sorted(keys)]


def ledger_rows():
    return [
        LedgerRow("1001", "库存现金", path="库存现金", opening=Decimal("50"),
                  debit=Decimal("60"), credit=Decimal("10"), ending=Decimal("100"),
                  subject_id="S1", year=2026, month=12, ledger_id="L1"),
        LedgerRow("1002", "银行存款", path="银行存款", opening=Decimal("200"),
                  debit=Decimal("30"), credit=Decimal("20"), ending=Decimal("210"),
                  subject_id="S1", year=2026, month=12, ledger_id="L1"),
    ]


def tool_call(name, arguments=None, call_id="call-1"):
    return {"id": call_id, "type": "function",
            "function": {"name": name,
                         "arguments": json.dumps(arguments or {}, ensure_ascii=False)}}


def reply(calls=(), content=""):
    normalized = [{"id": raw["id"], "name": raw["function"]["name"],
                   "arguments": json.loads(raw["function"]["arguments"] or "{}"), "raw": raw}
                  for raw in calls]
    return {"content": content, "tool_calls": normalized,
            "finish_reason": "tool_calls" if calls else "stop"}


def _dispose(app):
    """先撤销残留的 after 任务再销毁，避免 Tk 在销毁后执行已删除的回调命令。"""
    try:
        for job in app.tk.call("after", "info"):
            try:
                app.after_cancel(job)
            except tk.TclError:
                pass
    except tk.TclError:
        pass
    try:
        app.destroy()
    except tk.TclError:
        pass


class ScriptedClient:
    """按脚本返回工具调用；接口与 DeepSeekClient.chat_tools 一致。"""

    model = "synthetic-tb-agent"
    base_url = "https://model.invalid"

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = 0
        self.sent = []

    def chat_tools(self, messages, tools):
        self.calls += 1
        self.sent.append(json.dumps(messages, ensure_ascii=False))
        if not self.replies:
            raise RuntimeError("脚本化模型回复已用尽")
        return self.replies.pop(0)

    def paper_text(self, _request):
        return {"intent": "audit", "answer": "{}"}


class AgentUiSmokeTests(unittest.TestCase):
    def setUp(self):
        BUILD.mkdir(parents=True, exist_ok=True)
        self.root = BUILD / f"test-agent-ui-smoke-{os.getpid()}-{time.time_ns()}"
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.template = self.root / "template.xlsx"
        make_template(self.template)
        self.original_template = self.template.read_bytes()
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)

    def _fake_store(self):
        return SimpleNamespace(
            has_key=True,
            data={"ai_enabled": True, "model": ScriptedClient.model,
                  "base_url": ScriptedClient.base_url, "prepared_by": "",
                  "reviewed_by": "", "evidence_root": ""},
            get_key=lambda *_args, **_kwargs: "synthetic-key",
            save_signers=lambda *_args, **_kwargs: None,
        )

    def _run_agent(self, *, replies, out_dir_name, template=True,
                   message="复核 TB 并生成所需交付物", block_workpaper_locations=False,
                   retry_workpaper=False, choose_template_in_chat=False, previous_scan=False,
                   follow_up=False, disconnected_evidence=False):
        """构造真实 App，跑一轮脚本化 Agent，返回运行结果与调用证据。"""
        fake_client = ScriptedClient(replies)
        out = self.root / out_dir_name
        tb_copy = out / "Agent-TB副本.xlsx"
        dialogs = {
            "askokcancel": MagicMock(return_value=True),
            "askyesno": MagicMock(return_value=False),
            "showinfo": MagicMock(),
            "showwarning": MagicMock(),
            "showerror": MagicMock(),
        }
        approvals = []
        temp_output = self.root / "user-temp"
        temp_output.mkdir()
        paper_path = out / "货币资金底稿.xlsx"
        retry_path = self.root / "另选位置" / paper_path.name
        denied_paths = []
        before_retry = []
        first_results = []

        if block_workpaper_locations:
            self.stack.enter_context(patch.dict(os.environ, {
                "USERPROFILE": str(self.root), "LOCALAPPDATA": str(self.root / "local")}))
            self.stack.enter_context(patch.object(agent_tools, "gettempdir", return_value=str(temp_output)))
            data = PaperData(rows=tuple(ledger_rows()), journal=JournalRows())
            self.stack.enter_context(patch.object(agent_tools.dxn, "read_paper_data", return_value=data))
            self.stack.enter_context(patch.object(agent_tools.papers, "pack_result", return_value={"kind": "local"}))
            check_write = agent_tools.dxn_paper.require_writable

            def require_temp_output(directory):
                allowed = directory == retry_path.parent if retry_workpaper else directory.is_relative_to(temp_output)
                if not allowed:
                    denied_paths.append(directory)
                    raise PermissionError(13, "synthetic permission failure", str(directory))
                return check_write(directory)

            self.stack.enter_context(patch.object(agent_tools.dxn_paper, "require_writable",
                                                  side_effect=require_temp_output))
            if retry_workpaper:
                self.stack.enter_context(patch.object(agent_ui, "prompt_approval",
                    side_effect=lambda _app, _request, done: done(ApprovalDecision(True, str(retry_path)))))

        def approve(_app, request):
            approvals.append(request)
            path = paper_path if "导出底稿" in request.summary else tb_copy
            return ApprovalDecision(True, path=str(path))

        def fake_write_results(_scan, _results, path, **_kwargs):
            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"synthetic-tb-copy")
            return path

        def fake_export_report(report, _unresolved, **_kwargs):
            report = Path(report)
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text("synthetic-pending", encoding="utf-8")

        fake_store = self._fake_store()
        if disconnected_evidence:
            fake_store.data["evidence_root"] = str(self.root / "disconnected")

        def isolated_settings(app):
            app.store = fake_store
            app._pending_error = ""

        self.stack.enter_context(patch.object(gui.App, "_load_settings", isolated_settings))
        # 真实 _autodetect 会扫描本机鼎信诺安装目录并改写 install_var；冒烟测试只验证 Agent 接入。
        self.stack.enter_context(patch.object(gui.App, "_autodetect"))
        self.stack.enter_context(patch.object(gui.auditlog, "AuditLog", return_value=MagicMock()))
        self.stack.enter_context(patch.object(gui.knowledge, "LocalLibrary", return_value=MagicMock()))
        if not retry_workpaper:
            self.stack.enter_context(patch.object(agent_ui, "_save_run_record", return_value=None))
        self.stack.enter_context(patch.object(agent_ui.ai.DeepSeekClient, "from_store",
                                              return_value=fake_client))
        self.stack.enter_context(patch.object(agent_ui, "_ask_approval", side_effect=approve))
        for name, mock in dialogs.items():
            self.stack.enter_context(patch.object(agent_ui.messagebox, name, mock))
        self.stack.enter_context(patch.object(agent_tools.workbook, "write_results",
                                              side_effect=fake_write_results))
        self.stack.enter_context(patch.object(agent_tools.workbook, "tb_balance_checks",
                                              side_effect=balanced_checks_for))
        self.stack.enter_context(patch.object(agent_tools.workbook, "export_report",
                                              side_effect=fake_export_report))

        try:
            app = gui.App()
        except tk.TclError as exc:  # pragma: no cover - 取决于运行环境
            self.skipTest(f"无可用显示：{exc}")
        self.addCleanup(_dispose, app)
        if not choose_template_in_chat:
            app.withdraw()

        deadline = time.monotonic() + TIMEOUT_SECONDS
        failures = []

        def begin():
            try:
                # _autodetect 等在初始化时可能置 busy；快照与启动前显式复位。
                app.busy = False
                app.template_var.set(str(self.template) if template else "")
                app.period_var.set("ending")
                # 账套事实在 App 初始化后再设，避免变量 trace 清空。
                app.rows = ledger_rows()
                app.loaded_subject = Subject("S1", "合成企业", 2026, 12, str(self.root),
                                             ledger_id="L1")
                app.scan = None
                app.results = []
                if previous_scan:
                    app.scan = agent_ui.fields.scan_template(self.template)
                    app.results = [MatchResult(TargetField("专属模板页", "B2", "专属待核字段",
                                                           "ending", value=98172365))]
                agent_ui.refresh(app)
                app.agent_input.insert("1.0", message)
                agent_ui._send(app)
                if choose_template_in_chat:
                    self.assertEqual(fake_client.calls, 0)
                    dialog = next(child for child in app.winfo_children()
                                  if isinstance(child, tk.Toplevel) and child.title() == "TB 模板")
                    children = list(dialog.winfo_children())
                    while children:
                        widget = children.pop()
                        children.extend(widget.winfo_children())
                        if hasattr(widget, "invoke") and widget.cget("text") == "浏览…":
                            with patch.object(agent_ui.filedialog, "askopenfilename",
                                              return_value=str(self.template)):
                                widget.invoke()
                        if hasattr(widget, "invoke") and widget.cget("text") == "继续任务":
                            continue_button = widget
                    continue_button.invoke()
            except Exception as exc:  # 界面回调里的异常不会让 mainloop 退出，必须自己转达
                failures.append(exc)
                app.quit()

        def poll():
            if time.monotonic() >= deadline:
                app.quit()
                return
            if app.agent_result is not None and not app.agent_running:
                if retry_workpaper and not before_retry:
                    before_retry.append((fake_client.calls, app.agent_artifacts_empty.cget("text"),
                                         app.agent_artifacts.get_children()))
                    app.agent_reexport_btn.invoke()
                elif follow_up and not first_results:
                    first_results.append(app.agent_result)
                    fake_client.replies.append(reply(content="已核对科目数。"))
                    app.agent_input.insert("1.0", "这个账套有多少科目？")
                    agent_ui._send(app)
                else:
                    app.quit()
                    return
            app.after(50, poll)

        app.after(0, begin)
        app.after(50, poll)
        app.after(TIMEOUT_SECONDS * 1000, app.quit)
        app.mainloop()

        if failures:
            raise failures[0]
        result = app.agent_result
        self.assertIsNotNone(
            result,
            "Agent 未在时限内结束："
            f"{app.agent_state_var.get()}；最后事件：{[event.title for event in app.agent_events][-5:]}")
        if follow_up:
            # The follow-up deliberately claims "已核对科目数" with no tool call.
            self.assertEqual(result.status, "partial", result.error)
            self.assertIn("尚未核对科目数", result.summary)
            self.assertEqual(result.artifacts, ())
            result, = first_results
            path = Path(result.artifacts[0]["path"])
            with patch.object(os, "startfile") as startfile:
                app.agent_open_btn.invoke()
                startfile.assert_called_once_with(str(path))
                startfile.reset_mock()
                app.agent_folder_btn.invoke()
                startfile.assert_called_once_with(str(path.parent))
        if retry_workpaper:
            self.assertEqual(app.agent_record_btn.winfo_manager(), "pack")
            self.assertNotIn(str(app.agent_run_record), app.agent_chat.get("1.0", "end"))
            with patch.object(os, "startfile") as startfile:
                app.agent_record_btn.invoke()
                startfile.assert_called_once_with(str(app.agent_run_record))
        return SimpleNamespace(
            result=result, out=out, tb_copy=tb_copy, client=fake_client,
            approvals=approvals, dialogs=dialogs,
            denied_paths=denied_paths, temp_output=temp_output, before_retry=before_retry,
            retry_path=retry_path,
            record=app.agent_run_record,
            chat_text=app.agent_chat.get("1.0", "end"),
            delivery_buttons=tuple(child.cget("text") for child in app.agent_chat.winfo_children()
                                   if isinstance(child, gui.ttk.Button)),
            periods=app._periods(),
            review_ready="disabled" not in app.agent_review_btn.state(),
            artifact_rows=tuple(app.agent_artifacts.item(item, "values")
                                for item in app.agent_artifacts.get_children()),
            events=tuple(app.agent_events), state=app.agent_state_var.get())

    def test_ledger_question_excludes_previous_tb_from_every_request(self):
        run = self._run_agent(previous_scan=True, message="这个账套有多少个科目？",
                              out_dir_name="ledger-only", replies=[
                                  reply([tool_call("get_project_context")], "我先读取项目上下文。"),
                                  reply([tool_call("finish", {"status": "done", "summary": "两个科目"})])])
        self.assertEqual(len(run.client.sent), 2)
        self.assertNotIn("发送预览", run.chat_text)
        self.assertNotIn("model.invalid", run.chat_text)
        self.assertNotIn("我先读取项目上下文。", run.chat_text)
        self.assertEqual(run.chat_text.count("两个科目"), 1)
        self.assertTrue(any(event.kind == "thought" for event in run.events))
        self.assertIn("合成企业", run.client.sent[-1])
        for payload in run.client.sent:
            for private in (self.template.name, "专属模板页", "专属待核字段", "98172365"):
                self.assertNotIn(private, payload)

    def test_company_overview_sends_project_totals_with_first_request(self):
        rows = ledger_rows()
        rows.extend(LedgerRow(f"1002{index:04d}", f"专属明细{index}", level=2,
                              subject_id="S1", year=2026, month=12, ledger_id="L1")
                    for index in range(1129))
        with patch(f"{__name__}.ledger_rows", return_value=rows):
            run = self._run_agent(template=False, out_dir_name="overview",
                                  message="你帮我看看现在这家公司整体运营情况怎么样",
                                  replies=[reply(content="按账面摘要已查看整体经营情况。")])
        self.assertEqual(run.result.status, "done", run.result.error)
        self.assertEqual(run.client.calls, 1)
        messages = json.loads(run.client.sent[0])
        payload = json.loads(messages[-1]["content"].split("\n", 1)[1])
        self.assertEqual(payload["project"]["accounts"], 1131)
        self.assertIn({"index_no": "1-010", "name": "货币资金",
                       "opening": "250", "ending": "310", "change": "60"},
                      payload["ledger_overview"]["projects"])
        self.assertNotIn("专属明细", run.client.sent[0])

    def test_local_template_question_survives_reopening_and_exports_once(self):
        template = self.root / "TB-另一个有限公司.xlsx"
        self.template.rename(template)
        out = self.root / "approved-output"
        out.mkdir()
        local = self.root / "local"
        client = ScriptedClient([
            reply([tool_call("ask_user", {"question": "是否保留待核项目？", "options": ["保留", "人工复核"]}, "ask"),
                   tool_call("get_project_context", call_id="after-ask")]),
            reply([tool_call("export_tb_copy", call_id="export")]),
            reply([tool_call("export_tb_copy", call_id="repeat-export")]),
            reply([tool_call("finish", {"status": "done", "summary": "已导出"}, "finish")]),
        ])
        chat_tools = client.chat_tools

        def disconnect_after_export(messages, tools):
            if client.calls == 2:
                client.calls += 1
                raise agent_ui.ai.AIError("合成网络中断")
            return chat_tools(messages, tools)

        client.chat_tools = disconnect_after_export
        fake_store = self._fake_store()
        approvals = []

        def settings_for(app):
            app.store, app._pending_error = fake_store, ""

        def approve(_app, request):
            approvals.append(request.default_path)
            return ApprovalDecision(True, request.default_path)

        def wait_for(app, condition):
            deadline = time.monotonic() + 10
            while not condition() and time.monotonic() < deadline:
                app.update()
                time.sleep(0.02)
            self.assertTrue(condition(), ascii((app.agent_state_var.get(), app.agent_result,
                                                app.agent_chat.get("1.0", "end"))))

        def open_app():
            try:
                app = gui.App()
            except tk.TclError as exc:
                self.skipTest(str(exc))
            self.addCleanup(_dispose, app)
            app.busy = False
            app.rows = ledger_rows()
            app.loaded_subject = Subject("S1", "当前企业有限公司", 2026, 12, str(self.root), ledger_id="L1")
            workspace.navigate(app, "agent")
            return app

        self.stack.enter_context(patch.dict(os.environ, {"LOCALAPPDATA": str(local), "USERPROFILE": str(self.root)}))
        self.stack.enter_context(patch.object(gui.App, "_load_settings", settings_for))
        self.stack.enter_context(patch.object(gui.App, "_autodetect"))
        self.stack.enter_context(patch.object(gui.auditlog, "AuditLog"))
        self.stack.enter_context(patch.object(gui.knowledge, "LocalLibrary"))
        self.stack.enter_context(patch.object(agent_ui.ai.DeepSeekClient, "from_store", return_value=client))
        self.stack.enter_context(patch.object(agent_ui, "_ask_approval", side_effect=approve))
        self.stack.enter_context(patch.object(agent_tools.workbook, "tb_balance_checks",
                                              side_effect=balanced_checks_for))

        def write_synthetic(scan, results, output, *, rows, allow_empty, **_kwargs):
            writes = agent_tools.workbook.planned_writes(scan, results, rows=rows, allow_empty=allow_empty)
            book = load_workbook(scan.path)
            try:
                for field, amount in writes:
                    book[field.sheet][field.cell] = amount
                book.save(output)
            finally:
                book.close()
            return output

        self.stack.enter_context(patch.object(agent_tools.workbook, "write_results", side_effect=write_synthetic))

        first = open_app()
        first.agent_input.insert("1.0", f'做期末 TB，模板在 "{template}"，结果保存到："{out}"')
        agent_ui._send(first)
        wait_for(first, lambda: first.agent_result is not None and first.agent_question_submit is not None)
        self.assertEqual(first.agent_result.status, "needs_input")
        self.assertIn("另一个有限公司", first.agent_result.summary)
        self.assertEqual(client.calls, 0)
        pending = local / "ZSZH-TB" / "agent" / "pending"
        first_checkpoint, = pending.glob("*.json")
        first_record = agent_ui.agent_checkpoints.load(first_checkpoint)
        self.assertEqual(first_record["identity"]["periods"], ["ending"])
        _dispose(first)

        reopened = open_app()
        wait_for(reopened, lambda: reopened.agent_has_pending)
        template.write_bytes(self.original_template + b"changed")
        reopened.agent_resume_btn.invoke()
        reopened.agent_input.insert("1.0", "借格式，按当前账套填期末")
        agent_ui._send(reopened)
        self.assertIn("模板内容已变化", reopened.agent_chat.get("1.0", "end"))
        self.assertEqual(client.calls, 0)
        template.write_bytes(self.original_template)

        reopened.agent_resume_btn.invoke()
        reopened.agent_input.insert("1.0", "借格式，按当前账套填期末")
        agent_ui._send(reopened)
        wait_for(reopened, lambda: reopened.agent_result is not None and reopened.agent_question_submit is not None)
        self.assertEqual(reopened.agent_result.summary, "是否保留待核项目？")
        self.assertEqual(client.calls, 1)
        self.assertNotIn("发送预览", reopened.agent_chat.get("1.0", "end"))
        self.assertNotIn("model.invalid", reopened.agent_chat.get("1.0", "end"))
        next_checkpoint, = pending.glob("*.json")
        self.assertEqual(first_checkpoint, next_checkpoint)
        self.assertGreater(agent_ui.agent_checkpoints.load(next_checkpoint)["state"]["sequence"],
                           first_record["state"]["sequence"])
        reopened.agent_input.insert("1.0", "保留，后续人工复核。")
        agent_ui._send(reopened)
        wait_for(reopened, lambda: reopened.agent_result is not None and not reopened.agent_running)
        self.assertEqual(reopened.agent_result.status, "error", reopened.agent_result.error)
        self.assertTrue(reopened.agent_has_pending)
        self.assertEqual(len(agent_ui.agent_checkpoints.load(next_checkpoint)["artifacts"]), 2)
        _dispose(reopened)

        reopened = open_app()
        wait_for(reopened, lambda: reopened.agent_has_pending)
        reopened.agent_resume_btn.invoke()
        reopened.agent_input.insert("1.0", "保留，后续人工复核。")
        agent_ui._send(reopened)
        wait_for(reopened, lambda: reopened.agent_result is not None and not reopened.agent_running)
        self.assertEqual(reopened.agent_result.status, "done", reopened.agent_result.error)
        self.assertEqual(sum(item.kind == "question" for item in reopened.agent_result.events), 2)
        self.assertEqual(len(approvals), 1, ascii((approvals, reopened.agent_result.artifacts,
            [(item.kind, item.detail) for item in reopened.agent_events if item.kind == "tool_result"])))
        book_path, = out.glob("*.xlsx")
        self.assertTrue(book_path.with_name(f"{book_path.stem}-待处理.csv").is_file())
        book = load_workbook(book_path, read_only=True)
        try:
            self.assertEqual(book["期末"]["B2"].value, 100)
        finally:
            book.close()
        self.assertEqual(template.read_bytes(), self.original_template)
        self.assertFalse(list(pending.glob("*.json")))
        messages = json.loads(client.sent[1])
        self.assertTrue(any(item.get("tool_call_id") == "ask" and "人工复核" in item["content"] for item in messages))
        self.assertTrue(any(item.get("tool_call_id") == "after-ask" for item in messages))
        self.assertTrue(all(str(self.root).replace("\\", "\\\\") not in payload for payload in client.sent))

        reopened.geometry("1450x660")
        reopened.update()
        side = reopened.agent_side_area
        self.assertFalse(side.winfo_ismapped())
        reopened.agent_arrange(toggle=True)
        reopened.update()
        self.assertTrue(side.winfo_ismapped())
        self.assertLess(side.canvas.yview()[1], 1.0)
        side.canvas.yview_moveto(1.0)
        self.assertAlmostEqual(side.canvas.yview()[1], 1.0)

        reopened.geometry("1060x660")
        reopened.update()
        self.assertTrue(side.winfo_ismapped())
        self.assertFalse(reopened.agent_input.winfo_ismapped())
        reopened.agent_arrange(toggle=True)
        reopened.update()
        self.assertFalse(side.winfo_ismapped())
        self.assertTrue(reopened.agent_input.winfo_ismapped())

    def test_chat_keeps_user_messages_in_bubbles_and_drops_template_button(self):
        self.stack.enter_context(patch.dict(os.environ, {
            "LOCALAPPDATA": str(self.root / "local"), "USERPROFILE": str(self.root)}))

        def settings_for(app):
            app.store, app._pending_error = self._fake_store(), ""

        self.stack.enter_context(patch.object(gui.App, "_load_settings", settings_for))
        self.stack.enter_context(patch.object(gui.App, "_autodetect"))
        self.stack.enter_context(patch.object(gui.auditlog, "AuditLog"))
        self.stack.enter_context(patch.object(gui.knowledge, "LocalLibrary"))
        try:
            app = gui.App()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(_dispose, app)
        app.busy = False
        app.rows = ledger_rows()
        app.loaded_subject = Subject("S1", "合成企业", 2026, 12, str(self.root), ledger_id="L1")
        workspace.navigate(app, "agent")
        app.update()
        self.assertFalse(hasattr(app, "agent_template_btn"))
        agent_ui.refresh(app)
        self.assertEqual(app.bind_all("<MouseWheel>"), "",
                         "滚轮不应再全局绑定：指针划到子控件会解绑整页")
        preview = app.agent_send_preview.cget("text")
        self.assertIn("科目余额", preview)
        self.assertIn("model.invalid", preview)
        self.assertFalse(app.agent_send_preview.winfo_ismapped())
        app.agent_scope_btn.invoke()
        app.update()
        self.assertTrue(app.agent_send_preview.winfo_ismapped())
        self.assertTrue(app.agent_scope_btn.cget("text").endswith("▴"))
        app.agent_scope_btn.invoke()
        self.assertTrue(app.agent_scope_btn.cget("text").endswith("▾"))
        app.agent_input.insert("1.0", "明细\n" * 8)
        app.update()
        self.assertEqual(int(app.agent_input.cget("height")), 6)
        app.agent_input.delete("1.0", "end")
        app.agent_input.insert("1.0", "你好")
        app.update()
        self.assertEqual(int(app.agent_input.cget("height")), 2)
        self.assertIn("通用对话", app.agent_scope_btn.cget("text"))
        with patch.object(agent_ui, "start") as start, patch.object(
                agent_ui.messagebox, "askyesno", return_value=True), patch.object(
                agent_ui.ai.DeepSeekClient, "general_chat", return_value="今天过得怎么样？"), patch.object(
                app, "_async", lambda title, work, done, **kw: done(work())):
            app.agent_start_btn.invoke()
        start.assert_not_called()
        self.assertEqual(app.agent_chat.get("1.0", "end").strip(), "今天过得怎么样？")
        app.update()
        self.assertFalse(app.agent_shortcuts.winfo_ismapped())
        active_top = app.agent_composer.winfo_rooty()
        agent_ui._clear(app)
        app.update()
        self.assertTrue(app.agent_shortcuts.winfo_ismapped())
        self.assertLess(app.agent_composer.winfo_rooty(), active_top)
        agent_ui._append_message(app, "me", "做个实收资本的底稿")
        app.update()
        self.assertEqual(len(app.agent_bubbles), 1)
        spacer, holder = app.agent_bubbles[0]
        self.assertGreater(spacer.winfo_width(), 0)
        self.assertGreater(holder.winfo_rootx(),
                           app.agent_chat.winfo_rootx() + app.agent_chat.winfo_width() // 2)
        agent_ui._append_message(app, "me", "这是一段比较长的中文说明，" * 8 + "结束。")
        app.update()
        lines = app.agent_bubbles[-1][1].winfo_children()[0].winfo_children()[0].cget("text").split("\n")
        self.assertGreater(len(lines), 2)
        self.assertFalse([line for line in lines if line[:1] in "，。、；：？！"])
        agent_ui._append_message(app, "agent", "**结论**：账套能对上。\n\n\n### 依据\n- 合计一致")
        app.update()
        self.assertNotIn("**", app.agent_chat.get("1.0", "end"))
        self.assertIn("结论：账套能对上。", app.agent_chat.get("1.0", "end"))
        self.assertTrue(app.agent_chat.tag_ranges("agent_bold"))
        self.assertTrue(app.agent_chat.tag_ranges("agent_heading"))
        self.assertIn("能对上。\n\n依据\n•  合计一致", app.agent_chat.get("1.0", "end"))

        app.rows = []
        app.loaded_subject = None
        app.store.data["ai_enabled"] = False
        app.agent_input.insert("1.0", "你是谁？")
        with patch.object(agent_ui, "start") as start:
            app.agent_start_btn.invoke()
        start.assert_not_called()
        self.assertIn("我是 Attesta，陪你解决问题、探索新想法的 AI 伙伴。", app.agent_chat.get("1.0", "end"))

    def test_question_has_one_reply_area_and_wraps_long_options(self):
        self.stack.enter_context(patch.dict(os.environ, {
            "LOCALAPPDATA": str(self.root / "local"), "USERPROFILE": str(self.root)}))

        def settings_for(app):
            app.store, app._pending_error = self._fake_store(), ""

        self.stack.enter_context(patch.object(gui.App, "_load_settings", settings_for))
        self.stack.enter_context(patch.object(gui.App, "_autodetect"))
        self.stack.enter_context(patch.object(gui.auditlog, "AuditLog"))
        self.stack.enter_context(patch.object(gui.knowledge, "LocalLibrary"))
        try:
            app = gui.App()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(_dispose, app)
        app.busy = False
        workspace.navigate(app, "agent")
        app.geometry("1000x650")
        app.update()
        answers = []
        option = "按本期已核对的科目余额生成待核清单，供项目组后续逐项复核。" * 6
        agent_ui.prompt_question(app, "这次要完成哪项工作？", (option,), answers.append,
                                 cancel_text="稍后处理")
        app.update()
        self.assertFalse(app.agent_composer.winfo_ismapped())
        area, _, footer = app.agent_prompt.winfo_children()
        button, = [item for item in area.body.winfo_children() if isinstance(item, tk.Button)]
        self.assertEqual(button.cget("text"), option)
        self.assertGreater(button.winfo_height(), theme.px(app, 40))
        self.assertTrue(footer.winfo_ismapped())
        self.assertGreaterEqual(footer.winfo_rooty(), area.winfo_rooty() + area.winfo_height())
        button.invoke()
        app.update()
        self.assertEqual(answers, [option])
        self.assertTrue(app.agent_composer.winfo_ismapped())

        agent_ui.prompt_question(app, "还有其他要求吗？", (), answers.append, cancel_text="稍后处理")
        footer = app.agent_prompt.winfo_children()[-1]
        entry, reply_button, _ = footer.winfo_children()[-1].winfo_children()
        entry.insert(0, "复核期末")
        reply_button.invoke()
        self.assertEqual(answers, [option, "复核期末"])

    def test_reply_avatar_spins_while_running_and_stops(self):
        self.stack.enter_context(patch.dict(os.environ, {
            "LOCALAPPDATA": str(self.root / "local"), "USERPROFILE": str(self.root)}))

        def settings_for(app):
            app.store, app._pending_error = self._fake_store(), ""

        self.stack.enter_context(patch.object(gui.App, "_load_settings", settings_for))
        self.stack.enter_context(patch.object(gui.App, "_autodetect"))
        self.stack.enter_context(patch.object(gui.auditlog, "AuditLog"))
        self.stack.enter_context(patch.object(gui.knowledge, "LocalLibrary"))
        try:
            app = gui.App()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(_dispose, app)
        app.busy = False
        app.rows = ledger_rows()
        app.loaded_subject = Subject("S1", "合成企业", 2026, 12, str(self.root), ledger_id="L1")
        workspace.navigate(app, "agent")
        app.update()
        if app.agent_avatar_photo is None:
            self.skipTest("本机无法生成头像图片")
        self.assertIn(theme.FAMILY["body"], str(app.agent_chat.tag_cget("agent", "font")))

        app.agent_running = True
        agent_ui._append_message(app, "agent", "先说结论。")
        app.update()
        canvas = app.agent_turn_avatar
        self.assertIsNotNone(canvas)
        dots = [item for item in canvas.find_all() if canvas.type(item) == "oval"]
        self.assertEqual(len(dots), 1)
        first = canvas.coords(dots[0])
        deadline = time.monotonic() + 2
        while canvas.coords(dots[0]) == first and time.monotonic() < deadline:
            app.update()
            time.sleep(0.05)
        self.assertNotEqual(canvas.coords(dots[0]), first)

        app.agent_running = False
        deadline = time.monotonic() + 2
        while any(canvas.type(item) == "oval" for item in canvas.find_all()) and time.monotonic() < deadline:
            app.update()
            time.sleep(0.05)
        self.assertFalse([item for item in canvas.find_all() if canvas.type(item) == "oval"])

    def test_launch_into_chat_with_only_data_and_settings(self):
        def isolated_settings(app):
            app.store = self._fake_store()
            app._pending_error = ""

        with patch.object(gui.App, "_autodetect"), \
                patch.object(gui.App, "_load_settings", isolated_settings), \
                patch.object(gui.auditlog, "AuditLog"), patch.object(gui.knowledge, "LocalLibrary"):
            try:
                app = gui.App()
            except tk.TclError as exc:
                self.skipTest(str(exc))
            self.addCleanup(_dispose, app)
            self.assertEqual(app.active_page, "agent")
            self.assertEqual(set(app.nav_buttons), {"agent", "papers", "security"})
            self.assertFalse(hasattr(app, "home_entity"))
            self.assertIn("科目余额表", app.agent_intro.cget("text"))
            workspace.navigate(app, "papers")
            self.assertEqual(app.page_title.get(), "账套数据")
            workspace.navigate(app, "security")
            app.home_select.invoke()
            self.assertEqual(app.home_source.winfo_manager(), "grid")
            workspace.navigate(app, "agent")
            self.assertFalse(app.page_header.winfo_manager())

    def test_tb_only_run_exports_copy_and_pending_list_in_real_app(self):
        run = self._run_agent(
            template=False, choose_template_in_chat=True, message="只填期末 TB，列出待处理项",
            replies=[
                reply([tool_call("scan_template", call_id="call-scan")]),
                reply([tool_call("export_tb_copy", call_id="call-export")]),
                reply([tool_call("finish", {"status": "done", "summary": "已生成 TB 副本"},
                                 call_id="call-finish")]),
            ],
            out_dir_name="out-tb")

        self.assertEqual(run.result.status, "done",
                         f"{run.result.summary} / {run.result.gaps} / {run.result.error}")
        kinds = {item["kind"] for item in run.result.artifacts}
        self.assertTrue({"tb", "tb_pending"} <= kinds, kinds)
        for artifact in run.result.artifacts:
            if artifact["kind"] in {"tb", "tb_pending"}:
                self.assertTrue(Path(artifact["path"]).is_file(), artifact["path"])
        self.assertEqual(tuple(run.periods), ("ending",))
        self.assertNotIn("发送预览", run.chat_text)
        self.assertTrue(run.review_ready)
        self.assertEqual(len(run.approvals), 1)
        self.assertEqual(self.template.read_bytes(), self.original_template)
        self.assertEqual(run.result.error, "")
        self.assertNotEqual(run.result.status, "error")
        self.assertIn("已完成", run.state)
        self.assertNotIn("已写入：", run.chat_text)
        self.assertEqual(run.delivery_buttons, ("查看 2 个文件",))

    def test_workpaper_only_does_not_require_user_tb_template(self):
        run = self._run_agent(
            replies=[
                reply([tool_call("finish", {"status": "done", "summary": "完成"},
                                 call_id="call-finish")]),
            ],
            out_dir_name="out-papers-only",
            template=False,
            disconnected_evidence=True,
            message="帮我做货币资金底稿")

        self.assertEqual(run.result.status, "partial",
                         f"{run.result.summary} / {run.result.gaps} / {run.result.error}")
        self.assertFalse(any("模板" in gap for gap in run.result.gaps), run.result.gaps)
        self.assertTrue(any("整册底稿未生成：1-010" in gap for gap in run.result.gaps),
                        run.result.gaps)
        self.assertIn(agent_tools.EVIDENCE_READ_GAP, run.result.gaps)

    def test_papers_with_scope_but_missing_workpaper_is_partial(self):
        run = self._run_agent(
            replies=[
                reply([tool_call("scan_template", call_id="call-scan")]),
                reply([tool_call("finish", {"status": "done", "summary": "已扫描模板"},
                                 call_id="call-finish")]),
            ],
            out_dir_name="out-partial",
            message="复核 TB 并制作货币资金底稿")

        self.assertEqual(run.result.status, "partial",
                         f"{run.result.summary} / {run.result.gaps} / {run.result.error}")
        self.assertTrue(any("整册底稿未生成：1-010" in gap for gap in run.result.gaps),
                        run.result.gaps)
        self.assertTrue(any("未生成" in gap for gap in run.result.gaps), run.result.gaps)
        self.assertEqual(run.result.artifacts, ())
        self.assertEqual(self.template.read_bytes(), self.original_template)
        self.assertEqual(run.result.error, "")
        self.assertIn("部分完成", run.state)

    def test_workpaper_uses_another_directory_and_appears_in_artifacts(self):
        run = self._run_agent(
            template=False, message="制作货币资金底稿", out_dir_name="out-paper",
            block_workpaper_locations=True, follow_up=True,
            replies=[
                reply([tool_call("prepare_workpaper", {"index_no": "1-010"}, "prepare")]),
                reply([tool_call("export_workpaper", {"index_no": "1-010"}, "export")]),
                reply([tool_call("finish", {"status": "done",
                                           "summary": r"货币资金已导出。文件 C:\私有目录\底稿.xlsx"}, "finish")]),
            ])
        self.assertEqual(run.result.status, "done", run.result.error)
        self.assertEqual(len(run.denied_paths), 3)
        history = json.loads(run.client.sent[-1])
        self.assertEqual(history[1], {"role": "user", "content": "制作货币资金底稿"})
        self.assertEqual(history[2]["role"], "assistant")
        self.assertIn("货币资金已导出", history[2]["content"])
        self.assertNotIn("私有目录", history[2]["content"])
        self.assertEqual(len(set(run.denied_paths)), 3)
        artifact, = run.result.artifacts
        path = Path(artifact["path"])
        self.assertTrue(path.is_relative_to(run.temp_output))
        self.assertEqual(run.artifact_rows, (("整册底稿", path.name),))
        self.assertNotIn("发送预览", run.chat_text)
        book = load_workbook(path, read_only=True)
        try:
            self.assertGreater(len(book.sheetnames), 1)
        finally:
            book.close()

    def test_failed_export_can_be_saved_elsewhere_without_another_model_request(self):
        run = self._run_agent(
            template=False, message="制作货币资金底稿", out_dir_name="blocked-paper",
            block_workpaper_locations=True, retry_workpaper=True,
            replies=[
                reply([tool_call("prepare_workpaper", {"index_no": "1-010"}, "prepare")]),
                reply([tool_call("export_workpaper", {"index_no": "1-010"}, "export")]),
                reply([tool_call("finish", {"status": "blocked", "summary": "输出位置不可写"}, "finish")]),
            ])
        self.assertEqual(run.before_retry, [(run.client.calls, "1 册草稿待保存", ())])
        self.assertEqual(run.state, "重新导出完成 1/1")
        self.assertEqual(run.artifact_rows, (("整册底稿", run.retry_path.name),))
        self.assertTrue(run.retry_path.is_file())
        self.assertNotIn("整册底稿未生成：1-010", run.result.gaps)
        history = json.loads(run.record.read_text(encoding="utf-8"))
        self.assertEqual(history["original_result"]["status"], "blocked")
        self.assertEqual(history["result"]["summary"], "重新导出完成 1/1")
        self.assertEqual(history["result"]["artifacts"][0]["path"], str(run.retry_path))
        self.assertEqual(history["result"]["artifacts"][0]["sha256"], run.result.artifacts[0]["sha256"])

    def test_requested_period_recognizes_both_after_only(self):
        self.assertEqual(agent_ui._requested_period("只填期初和期末"), "both")
        self.assertEqual(agent_ui._requested_period("不要填期初，只填期末"), "ending")


if __name__ == "__main__":
    unittest.main()
