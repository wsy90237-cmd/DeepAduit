import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from tb_autofill import routing, ai


class RoutingTests(unittest.TestCase):
    def test_local_and_unknown_are_distinct(self):
        with TemporaryDirectory() as temp:
            store = SimpleNamespace(path=Path(temp) / "settings")
            routing.record(store, "local", ok=True)
            routing.record(store, "clarify", ok=None)
            routing.record(store, "model", calls=1)
            summary = routing.summarize(iter(routing.steps(store)))
            self.assertEqual(summary["total"]["cases"], 3)
            self.assertEqual(summary["total"]["usage_unknown"], 1)
            self.assertIn("本地计算", routing.describe(summary))
            self.assertIn("未知", routing.describe(summary))

    def test_usage_after_stream_finish(self):
        chunks = [
            b'data: {"choices":[{"finish_reason":"stop","delta":{"content":"ok"}}]}\n\n',
            b'data: {"choices":[],"usage":{"prompt_tokens":7,"completion_tokens":1,"total_tokens":8}}\n\n',
            b'data: [DONE]\n\n',
        ]
        client = ai.DeepSeekClient("fake", transport=lambda *_: chunks)
        reply = client.general_chat([{"role": "user", "content": "hello"}], on_delta=lambda _: None)
        self.assertEqual(reply, "ok")
        self.assertEqual(client.request_usage[0]["total_tokens"], 8)

    def test_failed_request_does_not_reuse_tokens(self):
        replies = iter([{"usage": {"prompt_tokens": 4, "completion_tokens": 1, "total_tokens": 5}}])
        client = ai.DeepSeekClient("fake", transport=lambda *_: next(replies))
        client._request("/chat/completions", {})
        self.assertEqual(client.last_usage["total_tokens"], 5)
        with self.assertRaises(StopIteration):
            client._request("/chat/completions", {})
        self.assertIsNone(client.last_usage)
        from tb_autofill import agent_ui
        with TemporaryDirectory() as temp:
            app = SimpleNamespace(store=SimpleNamespace(path=Path(temp) / "settings"))
            event = agent_ui._record_model_usage(app, client, ok=False)
            self.assertEqual(event["calls"], 2)
            self.assertEqual(event["usage"]["total_tokens"], routing.UNKNOWN)
