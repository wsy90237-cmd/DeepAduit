"""鼎信诺或企业 Excel → 用户模板填列与复核。"""

__version__ = "0.10.2"
from .brand import APP_NAME

# 业务模块单一清单：原生编译门槛与离线自检都从这里取，避免两处清单漂移。
PRODUCT_MODULES = (
    "claims", "review_table", "output_contract", "memory_sources",
    "taste", "taste_samples", "taste_ui",
    "constitution", "conversation", "permissions", "office", "memory_store", "layered_memory", "cross_office", "research", "review_guard", "task_eval", "workspace_tools", "extensions", "computer",
    "desktop", "desktop_ui", "confirmations", "voucher_review",
    'auto_project', 'auto_intake_ui', 'excel_source', 'excel_review', 'excel_suggestions', 'trial_balance', 'audit_job', 'excel_ui',
    "ai", "analysis", "audit_index", "auditlog", "brand", "connections", "dialogs", "dxn", "dxn_paper",
    "dxn_programs", "dxn_templates", "fields", "gui", "knowledge", "knowledge_ui", "layout", "matching",
    "models", "paper_materials", "paper_pack", "paper_sheets", "papers", "reporting", "sampling", "settings",
    "skills", "tb_review", "theme", "workbook", "workflow", "workspace", "netdiag",
    "agent", "agent_checkpoints", "agent_paths", "agent_tools", "agent_ui", "ledger_chat", "file_drop",
    "bank_evidence", "bank_evidence_ui", "bank_listing", "evidence_draft", "evidence_ownership", "evidence_project",
    "evidence_ui", "pdf_text",
    "sheets", "reconcile", "reconcile_ui", "result_card",
    "order_stats", "order_flow", "feedback", "business_rules", "routing", "tasks",
)
