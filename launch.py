import sys
import json
from pathlib import Path
import tempfile
from decimal import Decimal

from tb_autofill import APP_NAME, PRODUCT_MODULES, __version__


def _selftest(report=None):
    """Offline packaged checks use synthetic data and never read user settings."""
    import importlib
    from tb_autofill import (agent, agent_tools, audit_index, auditlog, brand, fields, gui,
                              knowledge, matching, models, settings, workflow)
    from openpyxl import Workbook
    from pypdf import PdfReader, PdfWriter
    import tkinter as tk
    modules = tuple(importlib.import_module(f"tb_autofill.{name}") for name in PRODUCT_MODULES)
    registry = agent_tools.build_registry()
    if not {"export_tb_copy", "prepare_workpaper", "export_workpaper"} <= set(registry.specs):
        raise RuntimeError("审计 Agent 工具自检失败")
    if agent.AgentBudget(max_steps=1).max_steps != 1:
        raise RuntimeError("审计 Agent 预算自检失败")
    result = matching.resolve_match(models.TargetField("Synthetic", "B2", "库存现金", "ending"),
                                    [models.LedgerRow("1001", "库存现金", ending=Decimal("100"))])
    if result.amount != 100 or not result.selected:
        raise RuntimeError("金额保护自检失败")
    with tempfile.TemporaryDirectory(prefix="attesta_selftest_") as folder:
        root = Path(folder)
        store = settings.SettingsStore(root / "synthetic-settings.json")
        synthetic_key = "selftest-non-secret-key"
        store.save_ai(synthetic_key, enabled=True)
        if store.get_key() != synthetic_key or synthetic_key in store.path.read_text(encoding="utf-8"):
            raise RuntimeError("本机密钥加密自检失败")
        log = auditlog.AuditLog(root / "synthetic.jsonl", actor="selftest")
        log.append("synthetic_first")
        log.append("synthetic_second")
        if not log.verify()[0]:
            raise RuntimeError("日志自检失败")
        lines = log.path.read_text(encoding="utf-8").splitlines()
        log.path.write_text(lines[0] + "\n", encoding="utf-8")
        if log.verify()[0]:
            raise RuntimeError("日志截断保护自检失败")
        book = Workbook()
        sheet = book.active
        sheet.append(["科目名称", "期末余额"])
        sheet.merge_cells("A1:A2")
        sheet["B2"], sheet["A3"] = "审定数", "库存现金"
        path = root / "synthetic.xlsx"
        book.save(path)
        book.close()
        scan = fields.scan_template(path, unit="元")
        if not scan.fields or scan.fields[0].basis != "audited":
            raise RuntimeError("表头保护自检失败")
        reference = root / "synthetic-reference.md"
        reference.write_text("Synthetic audit evidence reference.", encoding="utf-8")
        library = knowledge.LocalLibrary(root / "synthetic-library.sqlite3")
        library.import_file(reference)
        if not library.search("audit evidence"):
            raise RuntimeError("本地知识检索自检失败")
        pdf = root / "synthetic.pdf"
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        with pdf.open("wb") as stream:
            writer.write(stream)
        if len(PdfReader(pdf).pages) != 1:
            raise RuntimeError("PDF 运行依赖自检失败")
        if workflow.readiness([], [])["ready_to_issue"]:
            raise RuntimeError("报告准备度保护自检失败")
        if len(audit_index.bundled()) < 60 or audit_index.resolve("1002", "银行存款")[0] is None:
            raise RuntimeError("底稿索引映射自检失败")
    icon_root = tk.Tk()
    icon_root.withdraw()
    try:
        for size in (32, 48, 256):
            icon = tk.PhotoImage(master=icon_root, file=str(brand.icon(size)))
            if (icon.width(), icon.height()) != (size, size):
                raise RuntimeError("品牌图片自检失败")
    finally:
        icon_root.destroy()
    native = {module.__name__: bool(getattr(module, "__compiled__", False)) for module in modules}
    value = {"product": APP_NAME, "version": __version__, "native_modules": native,
             "checks": ["decimal_amount", "dpapi_key", "audit_checkpoint", "protected_header", "local_knowledge", "pdf_runtime", "report_readiness", "brand_assets", "paper_index", "agent_tools"],
             "data": "synthetic only"}
    if report:
        with Path(report).open("x", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
    if sys.stdout is not None:
        print(f"{APP_NAME} selftest ok {__version__}")
    return 0


def _gui_smoke():
    """Run in a separate process, with fresh settings, logs and knowledge storage."""
    import os
    with tempfile.TemporaryDirectory(prefix="attesta_gui_") as folder:
        os.environ["LOCALAPPDATA"] = folder
        from tb_autofill.gui import App

        errors = []

        class SmokeApp(App):
            def report_callback_exception(self, exc_type, exc, tb):
                errors.append(exc)

        app = SmokeApp()
        try:
            app.update()
            if errors:
                raise errors[0]
            if not app.winfo_viewable() or not app.agent_input.winfo_viewable() or app.agent_input.winfo_width() <= 1:
                raise RuntimeError("主窗口或对话输入框未正常显示")
        finally:
            app.destroy()


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        report = next((arg.split("=", 1)[1] for arg in sys.argv if arg.startswith("--selftest-report=")), None)
        raise SystemExit(_selftest(report))
    if "--gui-smoke" in sys.argv:
        report = next((arg.split("=", 1)[1] for arg in sys.argv if arg.startswith("--gui-smoke-report=")), None)
        try:
            _gui_smoke()
            result = {"gui_ready": True}
        except Exception as exc:
            result = {"gui_ready": False, "error": f"{type(exc).__name__}: {exc}"}
        if report:
            with Path(report).open("x", encoding="utf-8") as stream:
                json.dump(result, stream, ensure_ascii=False)
        if sys.stdout is not None:
            print(result)
        raise SystemExit(0 if result["gui_ready"] else 1)
    try:
        from tb_autofill.gui import main
        main()
    except Exception as exc:
        if sys.platform == "win32" and "__compiled__" in globals():
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, f"{type(exc).__name__}: {exc}", f"{APP_NAME} 启动失败", 0x10)
        raise
