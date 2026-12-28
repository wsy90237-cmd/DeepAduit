"""通用交流不隐式携带账套或审计工具。"""
import re

from . import agent, brand

SYSTEM = (f"你是{brand.AGENT_NAME}，一位能和用户自然交流的工作搭档。"
          "理解上下文和更正，按问题需要决定长短。闲聊时倾听，不强行引导工作。"
          "可以讨论日常、写作和专业问题，有依据地提出不同意见。"
          "当前只在对话，不具备文件、联网或项目访问权，不声称已执行任何操作。")


def general(app, text):
    store = getattr(app, "store", None)
    if not store or not store.data.get("ai_enabled") or not store.has_key:
        return False
    if getattr(app, "agent_paper_request", None):
        return False
    if not app.loaded_subject or not app.rows:
        return True
    return not re.search(r"账|底稿|科目|客户|这家|项目|凭证|余额|审计|报表|模板|导出|函证|调整|复核|"
                         r"分录|收入|成本|资产|负债|存货|应收|应付|货币资金|明细|税|核对|异常|"
                         r"继续|上次|刚才的结果|[0-9]-[0-9]{3}|(?<![a-z])TB(?![a-z])|所有|全部|都做|费用|原材料|折旧|子公司|现金|预收|预付|试算|期初|期末", text, re.I)


def messages(text, history, key):
    return [{"role": "system", "content": SYSTEM}, *history,
            {"role": "user", "content": agent.clean_chat_text(text, key)}]


def concern(text):
    if re.search(r"不查|不用|别|不要|生成|导出|怎么做|假设|举例|写一|翻译", text):
        return None
    if re.search("异常|不对劲|有点怪|有问题|不太对|可疑", text):
        return re.search("应收账款|应付账款|其他应收款|其他应付款|应收|应付", text)


def investigate(rows, text):
    name = concern(text)[0]
    name = {"应收": "应收账款", "应付": "应付账款"}.get(name, name)
    matches = [r for r in rows if r.name == name and r.basis == "book" and r.level == 1]
    if len(matches) != 1:
        return f"没有唯一匹配的{name}一级科目，暂不合并计算。请提供具体科目编码。"
    row = matches[0]
    if row.opening is None or row.ending is None:
        return f"{row.code} {name} 缺少期初或期末账面余额，不能计算变动。"
    delta = row.ending-row.opening
    lead = (f"{name}（{row.code}）期末账面余额 {row.ending:,.2f} 元，"
            f"期初 {row.opening:,.2f} 元，变动 {delta:+,.2f} 元。")
    detail = [r for r in rows if r.basis == "book" and r.level == 2 and row.path and
              r.path.startswith(row.path+"/") and r.ending is not None and r.opening is not None]
    if detail:
        largest = max(detail, key=lambda r: abs(r.ending-r.opening))
        if largest.opening != largest.ending:
            lead += (f"可比较的二级明细中，{largest.name}（{largest.code}）变动最大，"
                     f"为 {largest.ending-largest.opening:+,.2f} 元。")
    return lead + "仅凭两期余额无法判断账龄或是否逾期，还需核对往来流水和结算日期。"
