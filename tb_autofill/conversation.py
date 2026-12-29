"""通用交流不隐式携带账套或审计工具。"""
import re

from . import agent, brand

SYSTEM = (f"你是{brand.AGENT_NAME}，和用户熟悉的工作搭档。先听懂这句话想要什么，再自然地接话。"
          "单纯打招呼时像熟人一样轻松简短地回应，不介绍自己或列功能。用户吐槽时接住具体感受，别急着给方案，"
          "分享日常时顺着已说的细节接话，保留原话中肯定和否定的意思，别自行补出用户的去向、交通方式、距离、人物关系或计划。不习惯性反问或安排下一步。短问题通常一两句就够，复杂问题按需展开。"
          "写消息时只输出能直接发的成稿，省去引言和客套套话，不添占位称呼、未提过的理由、承诺、联系方式或资料传输渠道。"
          "用户纠正时沿用最新要求。明确要一句话或数字时只给结果。"
          "能根据已有对话继续讨论，不能声称完成了未实际执行的操作。"
          "此轮未连接文件或网络，需要文件操作时说明可点加号分析单个文件或选择办公目录。")


def general(app, text):
    store = getattr(app, "store", None)
    if not store or not store.data.get("ai_enabled") or not store.has_key:
        return False
    if getattr(app, "agent_paper_request", None):
        return False
    if not app.loaded_subject or not app.rows:
        return True
    if re.search("帮我写|写一条|写条|润色|改写|翻译|怎么回复|文案|发条微信", text):
        return True
    return not re.search(r"账|底稿|科目|客户|这家|项目|凭证|余额|审计|报表|模板|导出|函证|调整|复核|"
                         r"分录|收入|成本|资产|负债|存货|应收|应付|货币资金|明细|税|核对|异常|"
                         r"继续|上次|刚才的结果|[0-9]-[0-9]{3}|(?<![a-z])TB(?![a-z])|所有|全部|都做|费用|原材料|折旧|子公司|现金|预收|预付|试算|期初|期末", text, re.I)


def drafting(text, history):
    previous = [turn["content"] for turn in history if turn["role"] == "user"][-3:]
    writing = r"微信|邮件|短信|帮我写|润色|文案|拟一|写条|发给"
    follow = r"短一?点|简短|改成|换个|重写|不要称呼|直接给|能复制|口语|语气"
    return bool(re.search(writing, text) or
                (re.search(follow, text) and any(re.search(writing, q) for q in previous)))


def wechat(text, history):
    for turn in [text, *(m["content"] for m in reversed(history[-6:]) if m["role"] == "user")]:
        if re.search("邮件|正式|短信|通知|报告", turn):
            return False
        if "微信" in turn:
            return True
        if re.search("帮我写|文案|拟一|写条|发给", turn):
            return False
    return False


def messages(text, history, key):
    system = SYSTEM
    if drafting(text, history):
        system += ("\n这轮代拟消息，直接输出可粘贴的文字。照原文保留数字和单位，原文没写币种时不要自行加元。依据用户给出的事实或明确要求转述的已核对结果，"
                   "不要补称呼、材料时间范围、文件格式、缘由或后续安排。"
                   "前面助手自己添加的信息不能当成用户提供的事实。催办类消息写清事项和期限即可。")
        if wechat(text, history):
            system += ("口吻自然，用户要求精简时直接说结果。"
                       "转述表格结果时默认只报总额，除非用户要求明细。省去文件名、后缀、行数和执行步骤。"
                       "避免把几段工作汇报用逗号硬串起来。")
    return [{"role": "system", "content": system}, *history,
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
