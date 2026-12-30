"""用户选择的模式限制对话工具。远端请求先展示目标及数据。"""
from dataclasses import dataclass

MODES = ("只读", "标准", "高度自主")
# 界面显示用的能力与范围说法；内部模式名保持不变，旧配置与测试仍按 MODES 判定。
MODE_LABELS = {"只读": "只读", "标准": "按需批准", "高度自主": "完全访问"}


def mode_label(mode):
    return MODE_LABELS.get(mode, mode)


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
    base = getattr(app, "assistant_permissions", None) or Permissions()
    if not getattr(getattr(app, "store", None), "path", None):
        return base
    from .review_guard import ScopedPolicy
    return ScopedPolicy(base, app)
