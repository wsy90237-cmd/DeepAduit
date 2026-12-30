import base64
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from tb_autofill import ai, constitution as policy, conversation

DOC = dict(core="".join(chr(0x5000 + i) for i in range(90)), book="private book",
           chat="chat tone", writing="writing tone", audit="audit tone", tools="tool tone")
MESSAGES = [{"role": "system", "content": "base"}, {"role": "user", "content": "你好"}]


def answer(text):
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.client = ai.DeepSeekClient("test", transport=lambda _, body: self.calls.append(body) or answer("好"))
        self.enterContext(patch.object(policy, "load", return_value=DOC))

    def test_scoped_copy(self):
        for _ in range(2):
            self.client.general_chat(MESSAGES)
        self.assertEqual(MESSAGES[0]["content"], "base")
        self.assertEqual(self.calls[0]["messages"][0]["content"], DOC["core"] + "\nchat tone\nbase")
        self.assertEqual(self.calls[0], self.calls[1])
        self.client.general_chat(conversation.messages("帮我改一句微信，明天发", [], "test"))
        self.assertIn("writing tone", self.calls[-1]["messages"][0]["content"])
        self.client.chat_tools(MESSAGES, [{"function": {"name": "get_project_context"}}])
        self.assertIn("tool tone\naudit tone", self.calls[-1]["messages"][0]["content"])
        self.client.transport = lambda _, body: self.calls.append(body) or answer(json.dumps({"answer": "好"}))
        self.client.converse("核对余额")
        self.assertIn("audit tone", self.calls[-1]["messages"][0]["content"])
        self.assertNotIn(DOC["book"], str(self.calls))

    def test_custom_host_and_unconfigured(self):
        self.client.base_url = "https://api.deepseek.com.example.org"
        self.client.general_chat(MESSAGES)
        policy.load.assert_not_called()
        self.client.base_url = ai.DEFAULT_BASE_URL
        policy.load.return_value = None
        self.client.general_chat(MESSAGES)
        self.assertTrue(all(call["messages"] == MESSAGES for call in self.calls))

    def test_no_send_on_verification_error(self):
        policy.load.side_effect = policy.ConstitutionError("invalid")
        with self.assertRaises(ai.AIError):
            self.client.general_chat(MESSAGES)
        self.assertFalse(self.calls)

    def test_output_and_split_stream(self):
        secret = DOC["core"]
        self.client.transport = lambda *_: answer(secret)
        with self.assertRaisesRegex(ai.AIError, "拦截"):
            self.client.general_chat(MESSAGES)
        def events(*_):
            for char in secret:
                data = {"choices": [{"delta": {"content": char}}]}
                yield ("data: " + json.dumps(data) + "\n\n").encode()
        self.client.transport = events
        seen = []
        with self.assertRaisesRegex(ai.AIError, "拦截"):
            self.client.general_chat(MESSAGES, on_delta=seen.append)
        self.assertEqual(seen, [])
        self.client.transport = lambda *_: answer("可以" + secret[:6])
        self.assertEqual(self.client.general_chat(MESSAGES, on_delta=seen.append), "".join(seen))

    def test_error_echo_and_tools(self):
        self.client.transport = lambda *_: answer(DOC["core"])
        with self.assertRaisesRegex(ai.AIError, "拦截"):
            self.client.chat_tools(MESSAGES, [{"function": {"name": "inspect_entries"}}])
        self.client.transport = unittest.mock.Mock(side_effect=ai.AIError(DOC["core"]))
        with self.assertRaisesRegex(ai.AIError, "拦截"):
            self.client.general_chat(MESSAGES)


class SealTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_signed_package_and_wrong_key(self):
        import win32crypt
        signer = Ed25519PrivateKey.generate()
        key = AESGCM.generate_key(256)
        nonce = bytes(12)
        blob = nonce + AESGCM(key).encrypt(nonce, json.dumps(DOC).encode(), b"constitution-v1")
        signed = signer.sign(blob) + blob
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        package, private = folder / "test.json", folder / "key"
        self.enterContext(patch.object(policy, "PUBLIC", signer.public_key().public_bytes_raw().hex()))
        self.enterContext(patch.object(policy, "PACKAGE", package))
        self.enterContext(patch.object(policy, "key_path", return_value=private))
        for data, material in [(signed, key), (signed, bytes(32)), (signed[:-1] + bytes([signed[-1] ^ 1]), key)]:
            package.write_text(json.dumps(base64.b64encode(data).decode()))
            private.write_bytes(win32crypt.CryptProtectData(material, "test", None, None, None, 1))
            if data == signed and material == key:
                self.assertEqual(policy.load(), DOC)
            else:
                with self.assertRaises(policy.ConstitutionError):
                    policy.load()
