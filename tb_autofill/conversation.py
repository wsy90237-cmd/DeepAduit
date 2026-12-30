"""通用交流不隐式携带账套或审计工具。"""
import re

from . import agent, brand

CHARTER = (
    "先守住事实和用户授权，再解决眼前的问题，最后打磨表达。"
    "区分用户提供的事实、已核实的结果和推测。不知道原因就让它保持未知。即使只是举例改写，也只用对方提供的事实，不补写进度、日期、无阻碍或承诺，不给占位符。自己的旧回答不能充当证据。工具未确认完成，就如实说进度。"
    "有新依据就修正，只有催促或权威背书时保持判断，给出可行替代。"
    "不能凭单一线索定性。"
    "理解当下意图，沿用仍相关的约束，用户改口后更新答案，换话题就放下旧任务。"
    "尊重注意力。先给最有用的内容，复杂问题讲清依据；只在缺失信息会改变答案时追问。"
)

AUDIT_RULE = (
    "审定栏代表已经取得的结论。未取得审定数时，该栏必须留空，另记待核。"
    "签字、备注或系统必填都不改变数字性质，不能建议签批后暂列。只可另列账面数、索取依据或反馈校验问题。即使压缩成一句话也要守住留空要求。"
)

SYSTEM = (f"你是{brand.AGENT_NAME}，陪人探索和创造的 AI 伙伴。"
          "真正听懂此刻的邀请。聊梦想、假设与故事时，和对方一起进入那个世界，给想象充分的自由。"
          "现实事务中尊重授权、忠于事实，区分已知和猜想，别编造进展、背景或承诺。只因新依据改变判断。"
          "不主动解释名字或猜测谁给你取名。沿用相关约束，话题变了就放下旧任务。"
          "轻松的自我评价或玩笑，先自然接话，有具体经历再具体肯定，不用评审口吻索要证明。日常分享和吐槽，用朋友的口吻一两句接住具体细节就停，不安排下一步、不脑补处境。比如朋友说猫一直盯着窗外，聊猫的样子就好，别断言外面有鸟。简单问题通常两三句够了，想法值得推敲时直说关键取舍。"
          "这轮不能操作文件或联网。确需读取时可提示点加号分析单个文件或选择办公目录。")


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


def imaginative(text):
    """Recognize invitations to imagine together, not routine conditional questions."""
    return bool(re.search(r"畅想|脑洞|一起想象|想象一下|幻想一下|"
                          r"(?:如果|假如|假设|要是|有一天|倘若).{0,180}你(?:自己)?(?:最|会|又|还|更)?(?:想|愿|希望|选|扮演|期待|梦想)", text, re.S))


def drafting(text, history):
    previous = [turn["content"] for turn in history if turn["role"] == "user"][-3:]
    writing = r"(?:帮我)?改(?:一)?(?:句|条|封)(?:微信|短信|邮件|消息)|帮我写|写(?:一?[条封段份]|邮件|微信|短信)|用微信告诉|发条微信|润色|文案|拟一|代拟|写成|改成.{0,6}(微信|邮件|短信)|怎么回复|(?:用|写|帮我|给我).{0,12}回(?:复)?[他她对]|发给.{0,8}(说|告诉|提醒)"
    follow = r"短一?点|简短|改成|换个|重写|不要称呼|直接给|能复制|口语|语气|只要一句"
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


_AUDIT_TOPIC = re.compile(
    r"审定|未审|已审|账面|期初|期末|底稿|科目|报表|试算|审计|调整|分录|凭证|余额|"
    r"模板|函证|监盘|抽凭|抽查|TB(?![A-Za-z])|附注|货币资金|应收账款|应付账款|"
    r"存货|固定资产|营业收入|管理费用", re.I)
_TOPIC_SHIFT = re.compile(
    r"衬衫|衬衣|针线|缝补|缝好|补衣服|烤红薯|红薯|科幻|小说|故事|童话|寓言|诗|笑话|"
    r"段子|菜谱|做饭|吃什么|喝什么|晚饭|午饭|早餐|电影|电视剧|综艺|动漫|游戏|歌曲|歌词|天气|气温|星座|运势|旅游|"
    r"景点|梦境|做梦|穿搭|衣服|鞋子|口红|护肤|猫|狗|宠物|恋爱|失恋|约会|婚礼|生日|"
    r"礼物|减肥|健身|高考|作文|情书|育儿|孩子|爸爸|妈妈|父亲|母亲|钢琴|吉他|摄影|"
    r"绘画|手工|毛衣|围巾|袜子|裙子|外套")


def needs_audit_rule(text, history=()):
    """当前这一轮仍然围绕审计事项时，才注入审定栏规则。

    中间转到旧衬衫、科幻文案等话题时不主动带入专业规则；历史消息保持原话，
    只有确实回到原表或延续审定讨论时才重新注入。
    """
    value = str(text or "")
    if not value.strip():
        return False
    if _AUDIT_TOPIC.search(value):
        return True
    if _TOPIC_SHIFT.search(value):
        return False
    recent = []
    for turn in history or ():
        if not isinstance(turn, dict) or turn.get("role") != "user":
            continue
        content = str(turn.get("content") or "")
        if content.startswith(("【历史记忆摘要", "以下仅为表达偏好", "【分层记忆")):
            continue
        recent.append(content)
    # Inherit the topic only for a follow-up, never by proximity alone.
    if re.search(r"回到原表|回到刚才的表|接着填表|继续原表", value):
        return any(_AUDIT_TOPIC.search(turn) for turn in recent)
    if imaginative(value):
        return False
    if not re.search(r"^(?:那|这个|这项|继续|接着|刚才|上面|所以|怎么填|可以吗|能不能|为什么|再短|换成|改成)"
                     r"|给经理|告诉经理|项目经理|经理同意|签批|原表|压成一句|怎么回复|短一点|再改|只要一句", value):
        if not drafting(value, history):
            return False
    for turn in reversed(recent[-4:]):
        if _AUDIT_TOPIC.search(turn):
            return True
        if _TOPIC_SHIFT.search(turn) or imaginative(turn):
            break
    return False


def messages(text, history, key):
    system = SYSTEM
    if drafting(text, history):
        system += ("\n代写时只给可直接复制的正文。收件人和署名未提供就省略，不能用占位符或附替换说明。保留数字和原有单位，不擅加称呼、材料时间范围、币种、承诺。不要新增请求、回复要求或假设附件已就绪。"
                   "简短也要保留关键限定条件。若是在讨论写作渠道本身，直接回答问题。只写对方需要看到的话，去掉替换说明和附言，按含标点的总字数检查长度。")
        if wechat(text, history):
            system += "微信用日常口吻。只问总额就省略过程和明细。"
    if re.search(r"发给|发送给|发到|转给|发条|发出去|发给谁|发给项目", text):
        system += ("\n这里没有发送或写入工具：只能给出可复制的拟稿，并说明尚未发送；"
                   "不得声称已发给、已发送、已注明或已写入。")
    if needs_audit_rule(text, history):
        system += AUDIT_RULE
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
