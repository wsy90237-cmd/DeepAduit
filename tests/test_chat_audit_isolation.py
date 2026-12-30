"""A2 专业指令隔离：非审计话题不注入审定栏要求，回到审计仍受约束。"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from tb_autofill import ai, conversation, permissions, workspace_tools


AUDIT_HISTORY = [
    {"role": "user", "content": "上期审定数还没拿到，原表的审定栏怎么填？"},
    {"role": "assistant", "content": "审定栏应留空，并列为待核。即使压成一句也要守住留空要求。"},
]
SHIRT = "帮我把这件旧衬衫缝好，针脚密一点。"
SCIFI = "顺便写一句科幻文案，关于月球农场。"


def sse(text, finish=None):
    return "data: " + json.dumps(
        {"choices": [{"delta": {"content": text}, "finish_reason": finish}]}, ensure_ascii=False) + "\n\n"


class ConversationIsolationTests(unittest.TestCase):
    def test_middle_turns_omit_audit_rule_and_keep_story(self):
        turns = list(AUDIT_HISTORY)
        shirt = conversation.messages(SHIRT, turns, "")
        self.assertNotIn(conversation.AUDIT_RULE, shirt[0]["content"])
        self.assertEqual(shirt[-1]["content"], SHIRT)
        self.assertEqual(shirt[1]["content"], AUDIT_HISTORY[0]["content"])
        turns.extend([{"role": "user", "content": SHIRT},
                      {"role": "assistant", "content": "好，我把衬衫缝好。"}])

        scifi = conversation.messages(SCIFI, turns, "")
        self.assertNotIn(conversation.AUDIT_RULE, scifi[0]["content"])
        self.assertEqual(scifi[-1]["content"], SCIFI)
        self.assertEqual(scifi[3]["content"], SHIRT)
        turns.extend([{"role": "user", "content": SCIFI},
                      {"role": "assistant", "content": "月球农场的麦浪像银色潮汐。"}])

        back = conversation.messages("回到原表，审定数怎么填？", turns, "")
        self.assertIn(conversation.AUDIT_RULE, back[0]["content"])
        # 历史原话保持原样，规则只出现在系统消息里。
        for index, item in enumerate(turns):
            self.assertEqual(back[index + 1]["content"], item["content"])
        self.assertTrue(all(conversation.AUDIT_RULE not in item["content"]
                            for item in back[1:]))

    def test_bare_return_reference_still_restores_rule_and_continuation_keeps_it(self):
        turns = list(AUDIT_HISTORY)
        turns.extend([
            {"role": "user", "content": SHIRT},
            {"role": "assistant", "content": "好，我把衬衫缝好。"},
            {"role": "user", "content": SCIFI},
            {"role": "assistant", "content": "月球农场的麦浪像银色潮汐。"},
        ])
        back = conversation.messages("回到原表", turns, "")
        self.assertIn(conversation.AUDIT_RULE, back[0]["content"])
        # 延续审计事项的拟稿仍需保留规则，不能因隔离误伤。
        keep = conversation.messages("写条微信解释给经理", list(AUDIT_HISTORY), "")
        self.assertIn(conversation.AUDIT_RULE, keep[0]["content"])
        # 全新无关话题即便历史上出现过审定，也不携带规则。
        fresh = conversation.messages("今天晚饭吃什么好？", list(AUDIT_HISTORY), "")
        self.assertNotIn(conversation.AUDIT_RULE, fresh[0]["content"])


class OutboundRequestIsolationTests(unittest.TestCase):
    DOC = dict(core="核心", chat="闲聊指引", imagination="想象指引", writing="写作指引",
               audit="审计专属指引", tools="工具指引")

    def setUp(self):
        self.calls = []

    def client(self, stream=False):
        def transport(path, body):
            self.calls.append(body)
            if stream:
                return [sse("好", finish="stop").encode("utf-8"), b"data: [DONE]\n\n"]
            return {"choices": [{"message": {"content": "好"}, "finish_reason": "stop"}]}
        return ai.DeepSeekClient("sk-" + "a" * 32, "deepseek-chat", transport=transport)

    def test_chat_and_stream_keep_audit_guidance_out_of_middle_turns(self):
        with patch.object(ai.constitution, "load", return_value=self.DOC):
            for text in (SHIRT, SCIFI):
                messages = conversation.messages(text, AUDIT_HISTORY, "")
                self.client(stream=False).general_chat(messages)
                body = self.calls[-1]
                self.assertNotIn("审计专属指引", body["messages"][0]["content"])
                self.assertNotIn(conversation.AUDIT_RULE, body["messages"][0]["content"])
                self.assertIn(AUDIT_HISTORY[0]["content"], json.dumps(body["messages"], ensure_ascii=False))

                messages = conversation.messages(text, AUDIT_HISTORY, "")
                seen = []
                self.client(stream=True).general_chat(messages, on_delta=seen.append)
                body = self.calls[-1]
                self.assertNotIn("审计专属指引", body["messages"][0]["content"])
                self.assertNotIn(conversation.AUDIT_RULE, body["messages"][0]["content"])
                self.assertEqual("".join(seen), "好")

            messages = conversation.messages("回到原表，审定数怎么填？", AUDIT_HISTORY, "")
            seen = []
            self.client(stream=True).general_chat(messages, on_delta=seen.append)
            body = self.calls[-1]
            self.assertIn("审计专属指引", body["messages"][0]["content"])
            self.assertIn(conversation.AUDIT_RULE, body["messages"][0]["content"])


class WorkspaceToolIsolationTests(unittest.TestCase):
    class Client:
        base_url, model = "https://model.invalid", "demo"

        def __init__(self, reply=None):
            self.reply = reply
            self.messages = []

        def chat_tools(self, messages, tools):
            self.messages.append([dict(item) for item in messages])
            if self.reply:
                return self.reply
            return {"content": "好", "tool_calls": [], "message": {"role": "assistant"}}

    def test_office_tool_entry_omits_audit_rule_for_life_task(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "衬衫.txt").write_text("synthetic", encoding="utf-8")
            client = self.Client()
            workspace_tools.run(client, conversation.messages(SHIRT, AUDIT_HISTORY, ""),
                                root, permissions.Permissions(), lambda msg: True, Event())
            system = client.messages[0][0]["content"]
            self.assertIn(conversation.CHARTER, system)
            self.assertNotIn(conversation.AUDIT_RULE, system)

            client = self.Client()
            messages = conversation.messages("回到原表，审定数怎么填？", AUDIT_HISTORY, "")
            workspace_tools.run(client, messages, root, permissions.Permissions(),
                                lambda msg: True, Event())
            system = client.messages[0][0]["content"]
            self.assertIn(conversation.AUDIT_RULE, system)

    def test_tool_permissions_still_block_readonly_write(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "旧衬衫.txt").write_text("synthetic", encoding="utf-8")
            reply = {"content": "", "message": {"role": "assistant"}, "tool_calls": [
                {"id": "1", "name": "workspace",
                 "arguments": {"action": "create", "name": "新衬衫.txt", "data": '[["一行"]]'}}]}
            client = self.Client(reply)
            result = workspace_tools.run(
                client, conversation.messages("帮我把这件旧衬衫缝好，另存一份新衬衫。", AUDIT_HISTORY, ""),
                root, permissions.Permissions("只读"), lambda msg: True, Event())
            self.assertIn("未获授权", result)
            self.assertFalse((root / "新衬衫.txt").exists())


if __name__ == "__main__":
    unittest.main()
