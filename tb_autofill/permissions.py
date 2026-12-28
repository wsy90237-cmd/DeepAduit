"""用户选择的模式限制对话工具。远端请求先展示目标及数据。"""
from dataclasses import dataclass

MODES = ("只读", "标准", "高度自主")


@dataclass
class Permissions:
    mode: str = "标准"

    def select(self, mode):
        if mode not in MODES:
            raise ValueError("未知权限模式")
        self.mode = mode

    def allow(self, action, details="", confirm=None):
        if action in {"read", "search"}:
            return True
        if action in {"remote", "submit"}:
            return bool(details and confirm and confirm(details))
        if self.mode == "只读":
            return False
        if action in {"create", "trusted_script"}:
            return True
        if action in {"move", "desktop"} and self.mode == "高度自主":
            return True
        if action in {"move", "desktop", "install", "script", "overwrite", "delete"}:
            return bool(details and confirm and confirm(details))
        return False


def policy(app):
    return getattr(app, "assistant_permissions", None) or Permissions()
