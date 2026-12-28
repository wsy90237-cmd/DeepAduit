import unittest
from types import SimpleNamespace

from tb_autofill import ai, conversation


class PlatformTests(unittest.TestCase):
    def test_general(self):
        app = SimpleNamespace(store=SimpleNamespace(has_key=True, data={"ai_enabled": True}),
                              loaded_subject=None, rows=[])
        self.assertTrue(conversation.general(app, "你好"))
        app.loaded_subject, app.rows = "甲", [1]
        self.assertFalse(conversation.general(app, "应收有点怪"))
        self.assertTrue(conversation.general(app, "帮我写封信"))
        seen = []
        def send(path, payload):
            seen.append(payload)
            return {"choices": [{"message": {"content": "好呀"}, "finish_reason": "stop"}]}
        client = ai.DeepSeekClient("sk-" + "a"*32, "chosen", transport=send)
        self.assertEqual(client.general_chat(conversation.messages("你好", [], client.key)), "好呀")
        self.assertEqual(seen[0]["model"], "chosen")
        self.assertNotIn("甲", str(seen))
