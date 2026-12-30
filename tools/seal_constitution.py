"""Owner-only provisioning. Read private JSON from stdin, never ship the signing key."""
import base64
import json
import os
from pathlib import Path
import sys

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import win32crypt


def main():
    source = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
    for field in ("book", "core", "chat", "imagination", "writing", "audit", "tools"):
        if not isinstance(source.get(field), str) or not source[field].strip():
            raise ValueError(field)
    key = AESGCM.generate_key(bit_length=256)
    signer = Ed25519PrivateKey.generate()
    public = signer.public_key().public_bytes_raw().hex()
    nonce = os.urandom(12)
    blob = nonce + AESGCM(key).encrypt(nonce, json.dumps(source, ensure_ascii=False).encode(), b"constitution-v1")
    package = base64.b64encode(signer.sign(blob) + blob).decode()
    private = Path(os.environ["LOCALAPPDATA"]) / "ZSZH-TB" / "constitution"
    private.mkdir(parents=True, exist_ok=True)
    with (private / (public + ".dpapi")).open("xb") as file:
        file.write(win32crypt.CryptProtectData(key, "constitution-v1", None, None, None, 1))
    output = Path(__file__).resolve().parents[1] / "tb_autofill/assets/constitution.json"
    output.with_suffix(".tmp").write_text(json.dumps(package), encoding="ascii")
    output.with_suffix(".tmp").replace(output)
    print(public)


if __name__ == "__main__":
    main()
