"""Signed local constitution. Only selected guidance enters a transient request."""
import base64
import json
import os
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import brand, settings

PUBLIC = "3642a92f25502da00ea9be7c478490a584339d7848e0e469c3fc42133e7cacb6"
PACKAGE = brand.ASSETS / "constitution.json"
WINDOW = 32


class ConstitutionError(Exception):
    pass


def key_path():
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "ZSZH-TB/constitution" / (PUBLIC + ".dpapi")


def preview(endpoint):
    if endpoint.rstrip("/") not in (settings.DEFAULT_BASE_URL, settings.DEFAULT_BASE_URL + "/v1"):
        return "自定义服务不发送私有宪法摘要。"
    return "含本机宪法 v1.1 任务摘要。" if key_path().is_file() else "未配置本机宪法，使用基础规则。"


def _read_key():
    import win32crypt
    return win32crypt.CryptUnprotectData(key_path().read_bytes(), None, None, None, 1)[1]


def _verified_document(key):
    signed = base64.b64decode(json.loads(PACKAGE.read_bytes()), validate=True)
    blob = signed[64:]
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(PUBLIC)).verify(signed[:64], blob)
    return json.loads(AESGCM(key).decrypt(blob[:12], blob[12:], b"constitution-v1"))


def load():
    path = key_path()
    if not path.is_file():
        return None
    try:
        return _verified_document(_read_key())
    except Exception:
        raise ConstitutionError("本机宪法验签或解密失败，已停止本次模型请求。") from None


def prepare(endpoint, messages, *sections):
    if (endpoint not in (settings.DEFAULT_BASE_URL, settings.DEFAULT_BASE_URL + "/v1")
            or messages[0].get("role") != "system"):
        return messages, ""
    document = load()
    if not document:
        return messages, ""
    guidance = "\n".join(document[name] for name in ("core", *sections))
    first = dict(messages[0], content=guidance + "\n" + messages[0]["content"])
    return [first, *messages[1:]], guidance


def check(text, guidance):
    if guidance and len(text) >= WINDOW:
        if any(guidance[i:i + WINDOW] in text for i in range(len(guidance) - WINDOW + 1)):
            raise ConstitutionError("回复含内部指令片段，已拦截，请换个方式提问。")


class StreamGuard:
    """Hold back possible verbatim matches until the next chunk disambiguates."""
    def __init__(self, guidance, emit):
        self.guidance = guidance
        self.emit = emit
        self.tail = ""
        self.recent = ""

    def feed(self, chunk):
        text = self.tail + chunk
        check(self.recent + chunk, self.guidance)
        self.recent = (self.recent + chunk)[1-WINDOW:]
        n = min(len(text), WINDOW - 1) if self.guidance else 0
        while n and text[-n:] not in self.guidance:
            n -= 1
        if n == 1 and text[-1] in "，。！？、： ":
            n = 0  # Keep sentence punctuation visible during network pauses.
        self.tail = text[len(text) - n:]
        if len(text) > n:
            self.emit(text[:len(text) - n])

    def finish(self):
        if self.tail:
            self.emit(self.tail)
