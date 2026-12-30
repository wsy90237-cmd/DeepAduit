"""C3 研究与工作区：多来源检索、引用、文件预览、版本差异与冲突标注。

知识参考（内置技能、本地资料、只读知识库）与项目证据（项目内的原始资料与
复核产物）严格分开：前者只作背景，不能充当项目证据；后者保留来源、日期与
定位，供人工复核。改动位置按行或字段给出，冲突说法并列展示各方来源与日期。
"""
from __future__ import annotations

import difflib
import json
import re
from datetime import datetime
from pathlib import Path

from . import office, skills

KNOWLEDGE_NOTICE = "知识参考仅作背景，不作为本项目证据；项目证据须保留来源、日期与定位。"
EVIDENCE_NOTICE = "项目证据来自授权目录内的原始资料或复核产物，结论仍需人工复核。"
SOURCE_KINDS = {"knowledge": "知识参考", "evidence": "项目证据", "internal": "内置知识"}
_MAX_PREVIEW = 6000


def _date_of(path, stamp=None):
    if stamp:
        return str(stamp)[:19]
    try:
        return datetime.fromtimestamp(Path(path).stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
    except OSError:
        return ""


def _citation(prefix, index):
    return f"{prefix}{index}"


def from_skills(query, limit=3):
    """内置知识检索 → 知识参考（不充当项目证据）。"""
    hits = skills.search(query, limit=limit) or []
    return [{"citation_id": "", "kind": "knowledge", "source": "内置知识库/" + str(
        item.get("skill_label") or item.get("skill") or ""),
        "title": item.get("title", ""), "date": "",
        "locator": f"{item.get('path', '')} · {item.get('heading', '')}",
        "excerpt": item.get("text", ""), "score": item.get("score", 0)} for item in hits]


def from_library(library, query, limit=4, *, kind="knowledge"):
    """本地资料检索 → 默认知识参考，显式指定 kind='evidence' 才作为项目证据。"""
    try:
        hits = library.search(query, limit=limit) or []
    except Exception:  # noqa: BLE001 - 资料库不可用不应阻断其余来源
        return []
    return [{"citation_id": "", "kind": kind, "source": "本地资料",
             "title": item.get("title", ""), "date": "",
             "locator": item.get("locator", ""),
             "excerpt": item.get("excerpt", ""), "score": item.get("score", 0)} for item in hits]


def from_evidence(items, query=""):
    """项目证据条目：由调用方显式提供，保留来源、日期与定位，不按整串查询丢弃。"""
    result = []
    for item in items or ():
        if not isinstance(item, dict):
            continue
        text = str(item.get("excerpt") or item.get("text") or "")
        result.append({"citation_id": "", "kind": "evidence",
                       "source": str(item.get("source") or "项目证据"),
                       "title": str(item.get("title") or ""),
                       "date": str(item.get("date") or ""),
                       "locator": str(item.get("locator") or ""),
                       "excerpt": text, "score": 0})
    return result


def collect(query, *, library=None, evidence=(), internal=True, limit=8):
    """多来源检索：知识参考与项目证据分列并统一编号，知识参考绝不混入证据。"""
    references = []
    if internal:
        references.extend(from_skills(query, limit=min(3, limit)))
    if library is not None:
        references.extend(from_library(library, query, limit=min(4, limit)))
    references.sort(key=lambda item: (-float(item.get("score") or 0), item["source"], item["title"]))
    # 项目证据由调用方显式提供，优先保留，不被知识参考挤掉。
    proofs = [dict(item, citation_id=_citation("E", i + 1))
              for i, item in enumerate(from_evidence(evidence, query)[:limit])]
    knowledge = [dict(item, citation_id=_citation("K", i + 1))
                 for i, item in enumerate(references[:max(0, limit - len(proofs))])]
    return {"query": str(query or ""), "knowledge_refs": knowledge, "project_evidence": proofs,
            "notices": [KNOWLEDGE_NOTICE, EVIDENCE_NOTICE]}


_AFFIRM = re.compile(r"应当|应该|必须|需要|可以|予以|确认|计入|计提")
_DENY = re.compile(r"不是|并非|不应|不得|不能|无需|不需要|不予|否认|不计提")
_NUMBER = re.compile(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?")


def conflicts(entries, *, limit=12):
    """并列展示相互冲突的说法：同一主题下结论相反或同字段数值不同。"""
    groups = []
    for index, first in enumerate(entries):
        a = str(first.get("excerpt") or first.get("text") or "")
        if not a.strip():
            continue
        for other in entries[index + 1:]:
            b = str(other.get("excerpt") or other.get("text") or "")
            if not b.strip():
                continue
            overlap = _overlap_terms(a, b)
            reason = ""
            if overlap >= 2 and ((_AFFIRM.search(a) and _DENY.search(b))
                                 or (_DENY.search(a) and _AFFIRM.search(b))):
                reason = "结论相互否定"
            elif overlap >= 2 and _NUMBER.search(a) and _NUMBER.search(b):
                na, nb = set(_NUMBER.findall(a)), set(_NUMBER.findall(b))
                if na and nb and not (na & nb):
                    reason = "关键数值不一致"
            if reason:
                groups.append({"reason": reason,
                               "claims": [_claim(first), _claim(other)]})
                if len(groups) >= limit:
                    return groups
    return groups


def _overlap_terms(first, second):
    a = set(re.findall(r"[\u4e00-\u9fff]{2}|[A-Za-z0-9]{3,}", first))
    b = set(re.findall(r"[\u4e00-\u9fff]{2}|[A-Za-z0-9]{3,}", second))
    return len(a & b)


def _claim(item):
    return {key: item.get(key, "") for key in ("citation_id", "kind", "source", "title", "date", "locator", "excerpt")}


def preview(path, *, max_chars=_MAX_PREVIEW):
    """只读预览文件：展示来源、日期、定位与节选，绝不修改原件。"""
    path = Path(path)
    if not path.is_file():
        return {"ok": False, "source": str(path), "date": "", "locator": "",
                "excerpt": "找不到文件。", "limited": False}
    try:
        text = office.read(path)
    except Exception as exc:  # noqa: BLE001 - 转成预览结论
        return {"ok": False, "source": str(path), "date": _date_of(path), "locator": "",
                "excerpt": str(exc)[:400], "limited": False}
    return {"ok": True, "source": str(path.resolve()), "date": _date_of(path),
            "locator": path.name,
            "excerpt": text[:max_chars],
            "limited": text.startswith("【仅节选") or len(text) > max_chars}


def diff_texts(before, after, *, context=1):
    """按行给出改动位置（新增/删除/未变）与行号，便于逐条复核。"""
    left = str(before or "").splitlines()
    right = str(after or "").splitlines()
    changes = []
    matcher = difflib.SequenceMatcher(None, left, right, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        changes.append({"type": {"replace": "修改", "insert": "新增", "delete": "删除"}.get(tag, tag),
                        "before_lines": list(range(i1 + 1, i2 + 1)),
                        "after_lines": list(range(j1 + 1, j2 + 1)),
                        "before": "\n".join(left[i1:i2]),
                        "after": "\n".join(right[j1:j2]),
                        "context_before": "\n".join(left[max(0, i1 - context):i1]),
                        "context_after": "\n".join(right[j2:j2 + context])})
    return {"changed": bool(changes), "changes": changes}


def diff_files(before_path, after_path):
    """对比两个文件版本，展示来源、日期与逐处改动位置。"""
    first, second = Path(before_path), Path(after_path)
    left = preview(first)
    right = preview(second)
    if not left["ok"] or not right["ok"]:
        return {"ok": False, "before": left, "after": right, "diff": {"changed": False, "changes": []},
                "message": "无法读取待比较的版本。"}
    diff = diff_texts(left["excerpt"], right["excerpt"])
    return {"ok": True, "before": {"source": left["source"], "date": left["date"],
                                   "locator": left["locator"], "limited": left["limited"]},
            "after": {"source": right["source"], "date": right["date"],
                      "locator": right["locator"], "limited": right["limited"]},
            "diff": diff}


def diff_records(before, after):
    """结构化记录字段级差异：逐字段给出旧值、新值与改动位置（字段路径）。"""
    def flatten(value, prefix=""):
        out = {}
        if isinstance(value, dict):
            for key, item in value.items():
                out.update(flatten(item, f"{prefix}.{key}" if prefix else str(key)))
        elif isinstance(value, list):
            for index, item in enumerate(value):
                out.update(flatten(item, f"{prefix}[{index}]"))
        else:
            out[prefix] = value
        return out

    a, b = flatten(before), flatten(after)
    changes = []
    for key in sorted(set(a) | set(b)):
        old, new = a.get(key), b.get(key)
        if old != new:
            changes.append({"field": key, "before": old, "after": new,
                            "type": "新增" if key not in a else "删除" if key not in b else "修改"})
    return {"changed": bool(changes), "changes": changes}


def bundle(query, *, library=None, evidence=(), internal=True,
           conflict_entries=None, before=None, after=None):
    """研究包：检索引用、冲突说法与版本改动分开呈现，知识参考与项目证据不混用。"""
    found = collect(query, library=library, evidence=evidence, internal=internal)
    entries = conflict_entries if conflict_entries is not None else (
        found["knowledge_refs"] + found["project_evidence"])
    result = dict(found)
    result["conflicts"] = conflicts(entries)
    result["diff"] = diff_records(before, after) if before is not None or after is not None else None
    return result
