"""双表一级科目建议。这里只形成候选，导入仍由用户确认。"""

from collections import defaultdict
import json

from .ai import AIError
from .excel_source import _ROOT_HINTS, needs_review, valid_fingerprint


# 只发送词表命中的固定标签，绝不回传末级原文、辅助项目或凭证摘要。
_DETAIL_HINTS = {
    "现金": ("库存现金",), "销货款": ("应收账款",),
    "低值易耗品": ("周转材料", "低值易耗品"),
    "开发产品": ("开发产品", "库存商品"), "佣金": ("合同取得成本",),
    "房屋": ("固定资产", "投资性房地产"), "运输工具": ("固定资产",), "电子设备": ("固定资产",),
    "递延支出": ("长期待摊费用",), "应纳税暂时性差异": ("递延所得税负债",),
    "盈余公积": ("盈余公积",), "投资性房地产收益": ("其他综合收益",),
    "长期股权投资减值准备": ("长期股权投资减值准备",),
}
_TAGS = (*_DETAIL_HINTS, "办公用品", "销售代理", "公允价值变动", "投资性房地产", "长期股权投资", "减值准备")
_CUSTOM_TAGS = {"1401": "低值易耗品", "1491": "佣金", "4003": "投资性房地产收益",
                "1512": "长期股权投资减值准备"}


def build_request(source):
    tags = defaultdict(set)
    for leaf, (label, _) in source.accounts.items():
        tags[leaf[:4]].update(tag for tag in _TAGS if tag in label)
    accounts = []
    for code, (name, direction, profit) in source.suggestions().items():
        fixed = code in source.names
        if fixed and not needs_review(code, name):
            continue
        labels = tags[code]
        candidates = []
        if fixed:
            labels.update(tag for tag in _TAGS if tag in name)
        else:
            hint = source.root_hint(code)
            if hint:
                candidates.append(hint)
            if hint.endswith("减值准备") or hint in ("累计折旧", "累计摊销", "坏账准备", "存货跌价准备"):
                direction = "贷"
            if code == "1512" and _CUSTOM_TAGS[code] in labels:
                direction = "贷"
            for tag in sorted(labels):
                for candidate in _DETAIL_HINTS.get(tag, ()):
                    if candidate not in candidates:
                        candidates.append(candidate)
        accounts.append(dict(code=code, tags=sorted(labels), fixed=fixed, candidates=candidates,
                             direction=direction, profit=profit))
    return {
        "system": "你是会计科目复核助手。仅依据编码与通用标签判断一级科目，不推算金额。只输出 JSON。",
        "context": {"accounts": accounts},
        "question": (
            '逐项返回 {"accounts":[{"code":"四位编码","name":"候选名称","direction":"借","profit":false}]}。'
            '编码与输入一一对应。fixed 为 true 时原名锁定，name 必须为空字符串。其他科目只能选该项 '
            'candidates 中的名称，无把握时 name 留空。direction 为借或贷，profit 为是否损益类的布尔值。'
            '方向和损益类别已在本地确定，请原样返回。不得添加其他字段。'
        ),
    }


def local_choices(source):
    choices = source.suggestions()
    for item in build_request(source)["context"]["accounts"]:
        code = item["code"]
        if item["fixed"]:
            continue
        name = source.root_hint(code)
        tag = _CUSTOM_TAGS.get(code)
        if tag in item["tags"]:
            name = _DETAIL_HINTS[tag][0]
        choices[code] = (name, item["direction"], item["profit"])
    return choices


def decisions(source, choices) -> list[str]:
    """集中复核编码与原名冲突、缺乏依据或有多个候选的科目。"""
    result = []
    for item in build_request(source)["context"]["accounts"]:
        code = item["code"]
        name, side, profit = choices[code]
        if item["fixed"]:
            conflict = code in _ROOT_HINTS or name != source.names[code]
        else:
            conflict = item["candidates"] != [name]
        if conflict or not name or (side, profit) != (item["direction"], item["profit"]):
            result.append(code)
    return result


def _unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("重复字段")
    return obj


def suggest(client, source, request):
    """仅发送已预览且和当前来源一致的请求。整批校验成功才返回。"""
    if request != build_request(source) or not valid_fingerprint(source.fingerprints, len(source.fingerprints)):
        raise AIError("来源或建议范围已变化，请重新预览。")
    pending = {item["code"]: item for item in request["context"]["accounts"]}
    choices = local_choices(source)
    if not pending:
        return choices
    response = client.paper_text(request)
    try:
        result = json.loads(response["answer"], object_pairs_hook=_unique_fields)
        if not isinstance(result, dict) or set(result) != {"accounts"} or not isinstance(result["accounts"], list):
            raise ValueError
        for row in result["accounts"]:
            if not isinstance(row, dict) or set(row) != {"code", "name", "direction", "profit"}:
                raise ValueError
            code, name, side, profit = (row[k] for k in ("code", "name", "direction", "profit"))
            item = pending.pop(code)
            if side not in ("借", "贷") or not isinstance(profit, bool):
                raise ValueError
            if name != "" and name not in item["candidates"]:
                raise ValueError
            if name:
                choices[code] = (name, item["direction"], item["profit"])
        if pending:
            raise ValueError
    except (KeyError, TypeError, ValueError, RecursionError):
        raise AIError("模型返回的科目建议不完整或超出候选范围，未采用本批建议。") from None
    return choices
