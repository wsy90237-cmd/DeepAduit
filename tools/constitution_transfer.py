"""Offline Windows account transfer. No secret in arguments, stdout or Git."""
import argparse
import hashlib
import os
from pathlib import Path
import tempfile

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from tb_autofill import brand, constitution as policy


def _header():
    return b"Attesta-transfer-v1\0" + bytes.fromhex(policy.PUBLIC)


def _code_path(data):
    return policy.key_path().parent / ("transfer-" + hashlib.sha256(data).hexdigest() + ".dpapi")


def _write_new(path, data):
    # Windows rename fails if the destination exists, including concurrent imports.
    if os.name != "nt":
        raise OSError("Windows only")
    path.parent.mkdir(parents=True, exist_ok=True)
    out = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(out.name)
    try:
        with out:
            out.write(data)
        temp.rename(path)
    finally:
        temp.unlink(missing_ok=True)


def export_file(path):
    import win32crypt
    key = policy._read_key()
    policy._verified_document(key)
    code = AESGCM.generate_key(bit_length=128)
    nonce = os.urandom(12)
    data = _header() + nonce + AESGCM(code).encrypt(nonce, key, _header())
    saved = _code_path(data)
    _write_new(saved, win32crypt.CryptProtectData(code, "transfer", None, None, None, 1))
    try:
        _write_new(path, data)
    except Exception:
        saved.unlink()
        raise


def _read(path):
    with path.open("rb") as stream:
        data = stream.read(len(_header()) + 61)
    if len(data) != len(_header()) + 60 or not data.startswith(_header()):
        raise ValueError("迁移文件损坏或版本不同")
    return data


def read_code(path):
    import win32crypt
    saved = _code_path(_read(path))
    return win32crypt.CryptUnprotectData(saved.read_bytes(), None, None, None, 1)[1].hex("-", 2)


def import_file(path, text):
    import win32crypt
    code = bytes.fromhex(text.replace("-", ""))
    if len(code) != 16:
        raise ValueError("迁移码长度不符")
    payload = _read(path)[len(_header()):]
    key = AESGCM(code).decrypt(payload[:12], payload[12:], _header())
    policy._verified_document(key)
    target = policy.key_path()
    if target.exists():
        if policy._read_key() != key:
            raise FileExistsError(target)
        return
    protected = win32crypt.CryptProtectData(key, "constitution-v1", None, None, None, 1)
    if win32crypt.CryptUnprotectData(protected, None, None, None, 1)[1] != key:
        raise ValueError("本机保护失败")
    _write_new(target, protected)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("export", "show", "import"))
    parser.add_argument("file", type=Path, nargs="?")
    args = parser.parse_args()
    if args.action == "export":
        if not args.file:
            parser.error("请指定新文件路径")
        try:
            export_file(args.file)
        except Exception:
            parser.error("导出失败。请检查本机宪法、目录权限，使用未占用的新文件名。")
        print("已导出。请在原机使用 show 查看迁移码。")
        return

    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog
    root = tk.Tk()
    root.withdraw()
    title = brand.APP_NAME + " 宪法迁移"
    try:
        name = args.file or filedialog.askopenfilename(
            title=title, filetypes=[("迁移文件", "*.attesta-transfer")])
        if not name:
            return
        path = Path(name)
        if args.action == "show":
            messagebox.showinfo(title, "请在新电脑上输入，勿发给他人或模型。\n\n" + read_code(path))
        else:
            text = simpledialog.askstring(title, "输入原机显示的迁移码（可省略短横线）", show="*")
            if text is None:
                return
            import_file(path, text)
            if not policy.load():
                raise ValueError()
            messagebox.showinfo(title, "本机宪法已验证并启用。请重新打开应用。")
    except Exception:
        messagebox.showerror(title, "操作失败。请核对文件、迁移码、源码版本和 Windows 账户。已有密钥不会被覆盖。")
        raise SystemExit(1) from None
    finally:
        root.destroy()


if __name__ == "__main__":
    main()
