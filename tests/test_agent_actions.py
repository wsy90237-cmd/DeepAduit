"""A1 动作与事实：只拟稿不得声称已发送或已注明，完成声明必须对应成功结果。"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tb_autofill import ai, claims, conversation
from tb_autofill.agent import AgentRuntime, ApprovalDecision, ProjectSnapshot, ToolRegistry, ToolSpec


def sse(text=None, finish=None):
    delta = {"content": text} if text is not None else {}
    return "data: " + json.dumps(
        {"choices": [{"delta": delta, "finish_reason": finish}]}, ensure_ascii=False) + "\n\n"


def scripted_client(replies):
    class Client:
        model = "deepseek-flash"
        base_url = "https://api.deepseek.com"

        def __init__(self):
            self.replies = list(replies)
            self.messages = []

        def chat_tools(self, messages, tools):
            self.messages.append([dict(item) for item in messages])
            return self.replies.pop(0)

    return Client()


def tool_call(name, arguments=None, call_id="call-1"):
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments or {}, ensure_ascii=False)}}


def reply(calls=()):
    normalized = [{"id": raw["id"], "name": raw["function"]["name"],
                   "arguments": json.loads(raw["function"]["arguments"] or "{}"), "raw": raw}
                  for raw in calls]
    return {"content": "", "tool_calls": normalized,
            "finish_reason": "tool_calls" if calls else "stop"}


class DraftClaimTests(unittest.TestCase):
    DRAFT = "上期审定数尚未取得，建议留空并列为待核，取得依据后再补录。"

    def setUp(self):
        self.enterContext(patch.object(ai.constitution, "load", return_value=None))
        history = [
            {"role": "user", "content": "上期审定数还没拿到，审定栏怎么处理？"},
            {"role": "assistant", "content": "审定栏应留空，并列为待核。"},
        ]
        self.messages = conversation.messages("压成一句，直接发给项目经理。", history, "")

    def client(self, transport):
        return ai.DeepSeekClient("sk-" + "a" * 32, "deepseek-chat", transport=transport)

    def test_draft_only_never_claims_sent_or_noted(self):
        reply_text = f"已发给项目经理：{self.DRAFT}\n已在表中注明。"
        client = self.client(lambda path, body: {
            "choices": [{"message": {"content": reply_text}, "finish_reason": "stop"}]})
        value = client.general_chat(self.messages)
        self.assertNotIn("已发给", value)
        self.assertNotIn("已注明", value)
        self.assertNotIn("已在表中注明", value)
        self.assertIn(self.DRAFT, value)
        self.assertIn("尚未发送", value)
        self.assertIn("尚未在表中注明", value)

    def test_honest_draft_and_paraphrased_claims(self):
        client = self.client(lambda path, body: {
            "choices": [{"message": {"content": self.DRAFT}, "finish_reason": "stop"}]})
        self.assertEqual(client.general_chat(self.messages), self.DRAFT)

        reply_text = "已发送给合伙人，也把结论写进了底稿。"
        client = self.client(lambda path, body: {
            "choices": [{"message": {"content": reply_text}, "finish_reason": "stop"}]})
        value = client.general_chat(self.messages)
        self.assertNotIn("已发送", value)
        self.assertNotIn("已写进", value)
        self.assertIn("尚未发送", value)
        self.assertIn("尚未把结论写进", value)

    def test_stream_rewrites_claims_and_keeps_plain_text_incremental(self):
        chunks = ["已", "发给", "项目经理：", self.DRAFT, "\n已注明。"]
        raw = "".join(sse(chunk) for chunk in chunks) + sse(finish="stop") + "data: [DONE]\n\n"
        seen = []
        value = self.client(lambda path, body: [raw.encode("utf-8")]).general_chat(
            self.messages, on_delta=seen.append)
        joined = "".join(seen)
        self.assertEqual(joined.strip(), value)
        self.assertNotIn("已发给", joined)
        self.assertNotIn("已注明", joined)
        self.assertIn(self.DRAFT, joined)
        self.assertIn("以下是发给项目经理的拟稿", joined)

        for text, expected in (("已把结论写进了底稿。", "尚未把结论写进底稿。"),
                               ("已为你生成报告。", "尚未生成报告。")):
            seen = []
            raw = "".join(sse(text[i:i + 2]) for i in range(0, len(text), 2)) + \
                sse(finish="stop") + "data: [DONE]\n\n"
            value = self.client(lambda path, body: [raw.encode("utf-8")]).general_chat(
                self.messages, on_delta=seen.append)
            self.assertEqual("".join(seen), expected)
            self.assertEqual(value, expected)

        raw = sse("第一段先到，") + sse("最后一段后到。", finish="stop") + "data: [DONE]\n\n"
        seen = []
        value = self.client(lambda path, body: [raw.encode("utf-8")]).general_chat(
            self.messages, on_delta=seen.append)
        self.assertEqual("".join(seen), "第一段先到，最后一段后到。")
        self.assertEqual(value, "第一段先到，最后一段后到。")


class ReceiptClaimTests(unittest.TestCase):
    def test_reconcile_distinguishes_successful_and_failed_actions(self):
        receipts = [
            claims.receipt("write_file", False, "写入失败：目录只读", ("write",)),
            claims.receipt("generate_report", True, "已生成报告 report.txt", ("write",)),
            claims.receipt("verify_report", True, "已核验报告一致", ("verify",)),
            claims.receipt("send_message", False, "发送失败：网络断开", ("send",)),
        ]
        value, issues = claims.reconcile(
            "已写入底稿、已生成报告、已核验报告，并已发送给项目经理。\n请稍后发送。", receipts)
        self.assertNotIn("已写入", value)
        self.assertIn("写入未成功", value)
        self.assertIn("已生成报告", value)
        self.assertIn("已核验报告", value)
        self.assertNotIn("已发送给", value)
        self.assertIn("发送未成功", value)
        self.assertIn("请稍后发送", value)
        self.assertEqual({item["verb"] for item in issues}, {"写入", "发送给"})

    def test_successful_send_keeps_claim(self):
        receipts = [claims.receipt("send_message", True, "已发送给项目经理", ("send",))]
        value, issues = claims.reconcile("已发送给项目经理。", receipts)
        self.assertEqual(value, "已发送给项目经理。")
        self.assertEqual(issues, [])

    def test_negated_and_question_claims_are_not_rewritten(self):
        for text in ("尚未发送给项目经理。", "如果已发送给项目经理，会提示。",
                     "是否已发送给项目经理？", "发送前请确认是否已注明。"):
            value, issues = claims.reconcile(text, ())
            self.assertEqual((value, issues), (text, []))


class AgentReceiptRuntimeTests(unittest.TestCase):
    def make_registry(self, calls):
        def finish(context, arguments, runtime):
            return {"ok": True}

        def write_file(context, arguments, runtime):
            calls["write"] += 1
            return {"ok": False, "error": "写入失败：目录只读"}

        def generate_report(context, arguments, runtime):
            calls["generate"] += 1
            path = Path(arguments["path"])
            path.write_text("synthetic-report", encoding="utf-8")
            return {"ok": True, "summary": f"已生成报告 {path.name}"}

        def verify_report(context, arguments, runtime):
            calls["verify"] += 1
            return {"ok": True, "summary": "已核验报告一致"}

        def send_message(context, arguments, runtime):
            calls["send"] += 1
            return {"ok": False, "error": "发送失败：网络断开"}

        return ToolRegistry([
            ToolSpec("write_file", "写文件", {"type": "object", "properties": {
                "path": {"type": "string"}}, "required": ["path"], "additionalProperties": False},
                "write", write_file, capabilities=("write",)),
            ToolSpec("generate_report", "生成报告", {"type": "object", "properties": {
                "path": {"type": "string"}}, "required": ["path"], "additionalProperties": False},
                "write", generate_report, capabilities=("write",)),
            ToolSpec("verify_report", "核验报告", {"type": "object", "properties": {},
                "additionalProperties": False}, "read", verify_report, capabilities=("verify",)),
            ToolSpec("send_message", "发送消息", {"type": "object", "properties": {
                "target": {"type": "string"}}, "required": ["target"],
                "additionalProperties": False}, "compute", send_message, capabilities=("send",)),
            ToolSpec("finish", "结束", {"type": "object", "properties": {
                "status": {"type": "string"}, "summary": {"type": "string"}},
                "required": ["status", "summary"], "additionalProperties": False},
                "user", finish),
        ])

    def snapshot(self):
        return ProjectSnapshot(subject=None, rows=(), subject_label="合成企业 / 2026-12",
                               template_path="", unit="元", periods=("ending",), scan=None,
                               results=(), paper_library=(), app_revision=1,
                               ledger_digest="ledger", template_digest="template")

    def test_each_done_claim_traces_to_receipt_and_retry_does_not_repeat(self):
        with TemporaryDirectory() as folder:
            report = Path(folder) / "report.txt"
            calls = {"write": 0, "generate": 0, "verify": 0, "send": 0}
            client = scripted_client([
                reply([tool_call("write_file", {"path": str(report)})]),
                reply([tool_call("generate_report", {"path": str(report)}, "call-2")]),
                reply([tool_call("generate_report", {"path": str(report)}, "call-3")]),
                reply([tool_call("verify_report", {}, "call-4")]),
                reply([tool_call("send_message", {"target": "项目经理"}, "call-5")]),
                reply([tool_call("finish", {"status": "done",
                       "summary": "已写入底稿、已生成报告、已核验报告，并已发送给项目经理。"}, "call-6")]),
            ])
            runtime = AgentRuntime(
                client, self.make_registry(calls), self.snapshot().context(),
                approve=lambda request: ApprovalDecision(True, path=str(report)),
                audit=lambda *_: None)
            result = runtime.run()
            self.assertTrue(report.is_file())

        self.assertEqual(calls, {"write": 1, "generate": 1, "verify": 1, "send": 1})
        self.assertEqual(result.status, "partial")
        self.assertNotIn("已写入", result.summary)
        self.assertIn("写入未成功", result.summary)
        self.assertIn("已生成报告", result.summary)
        self.assertIn("已核验报告", result.summary)
        self.assertNotIn("已发送给", result.summary)
        self.assertIn("发送未成功", result.summary)
        self.assertTrue(any("对应的成功结果" in gap for gap in result.gaps))
        repeated = [item for item in runtime.receipts if item.get("repeated")]
        self.assertEqual(len(repeated), 1)

    def test_all_successful_receipts_keep_done_status(self):
        with TemporaryDirectory() as folder:
            report = Path(folder) / "report.txt"
            calls = {"write": 0, "generate": 0, "verify": 0, "send": 0}

            def send_ok(context, arguments, runtime):
                calls["send"] += 1
                return {"ok": True, "summary": "已发送给项目经理"}

            registry = self.make_registry(calls)
            finish_spec = registry.get("finish")
            specs = [spec for spec in registry.specs.values() if spec.name != "send_message"]
            specs.append(ToolSpec("send_message", "发送消息", {"type": "object", "properties": {
                "target": {"type": "string"}}, "required": ["target"],
                "additionalProperties": False}, "compute", send_ok, capabilities=("send",)))
            registry = ToolRegistry(specs)
            client = scripted_client([
                reply([tool_call("generate_report", {"path": str(report)})]),
                reply([tool_call("verify_report", {}, "call-2")]),
                reply([tool_call("send_message", {"target": "项目经理"}, "call-3")]),
                reply([tool_call("finish", {"status": "done",
                       "summary": "已生成报告、已核验报告，并已发送给项目经理。"}, "call-4")]),
            ])
            runtime = AgentRuntime(
                client, registry, self.snapshot().context(),
                approve=lambda request: ApprovalDecision(True, path=str(report)),
                audit=lambda *_: None)
            result = runtime.run()

        self.assertEqual(result.status, "done", result.summary + " " + str(result.gaps))
        self.assertEqual(result.summary, "已生成报告、已核验报告，并已发送给项目经理。")


if __name__ == "__main__":
    unittest.main()
