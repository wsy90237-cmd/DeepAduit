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
