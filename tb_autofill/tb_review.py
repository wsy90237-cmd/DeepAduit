"""TB 核对列表与批量操作共用的筛选规则。"""

from . import matching, workbook


STATUS_LABEL = {
    "matched": "已匹配",
    "ambiguous": "待确认",
    "unmatched": "未匹配",
    "protected": "公式保护",
    "included": "已含在总额",
    "duplicate": "重复认领",
    "missing": "缺少依据",
    "basis_mismatch": "口径不符",
    "invalid": "数据异常",
}


def has_value(value):
    return value is not None and str(value).strip() != ""


def writable(item):
    return item.status == "matched" and item.amount is not None and not item.target.is_formula


def visible(item, rows, mode, query):
    if query:
        target = item.target
        fields = [target.id, target.label, target.parent, target.index_code, item.reason]
        fields.extend(f"{row.code} {row.name}" for row in item.sources)
        if not any(query in str(field or "").casefold() for field in fields):
            return False
    if mode == "全部":
        return True
    if mode == "需我处理":
        return matching.tb_review_item(item, rows)
    if mode == "可写入":
        return writable(item)
    if mode == "已选中":
        return item.selected
    if mode == "已有差异":
        difference = item.difference
        return difference is not None and workbook.tb_has_gap(difference * item.target.unit_factor)
    return STATUS_LABEL.get(item.status) == mode


def change_selection(items, select):
    changed = 0
    for item in items:
        if item.selected == select:
            continue
        if select and (not writable(item) or has_value(item.target.value)):
            continue
        item.selected = select
        item.overwrite = False
        changed += 1
    return changed
