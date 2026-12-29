"""Blind votes stay local. Only pre-defined descriptions can reach a chat prompt."""
import json
import secrets
import sqlite3
from contextlib import closing

from .taste_samples import SAMPLES, STYLES

TIE, NEITHER, SKIP = 2, 3, 4

GUIDANCE = {
    "闲聊": ("接住原话里有趣的细节，别拿用户开涮", "轻轻回应具体感受，不揣测原因"),
    "建议": ("讲清最重要的一得一失，再给判断", "普通建议用一两句给结论和最关键的下一步，省去清单和扩展"),
    "代写": ("措辞柔和，保留明确的期限和要求", "开门见山，省去寒暄和套话"),
    "解释": ("先举一个小例子，再点明道理", "用一句话讲透核心机制，必要时再举例"),
}


def path_for(store):
    return store.path.with_name("taste.sqlite3")


class Ballots:
    def __init__(self, store):
        self.path = path_for(store)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.sql("""CREATE TABLE IF NOT EXISTS votes(
            id INTEGER PRIMARY KEY, topic TEXT, question TEXT, first TEXT, second TEXT,
            choice INTEGER CHECK(choice BETWEEN 0 AND 4), UNIQUE(question, first, second))""")
        self.sql("CREATE TABLE IF NOT EXISTS paused(id INTEGER PRIMARY KEY)")

    def sql(self, query, params=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(query, params).fetchall()

    def history(self):
        return self.sql("SELECT topic, question, first, second, choice FROM votes ORDER BY id DESC")

    def vote(self, sample, choice):
        self.sql("INSERT INTO votes(topic,question,first,second,choice) VALUES(?,?,?,?,?)",
                 (*sample, choice))

    def undo(self):
        self.sql("DELETE FROM votes WHERE id=(SELECT max(id) FROM votes)")

    def paused(self):
        return bool(self.sql("SELECT 1 FROM paused"))

    def pause(self, value):
        self.sql("INSERT OR IGNORE INTO paused VALUES (1)" if value else "DELETE FROM paused")

    def profile(self, *, detailed=False):
        # The last twelve directional votes per topic can displace older preferences.
        result = []
        for topic, styles in STYLES.items():
            votes = self.sql("SELECT choice FROM votes WHERE topic=? AND choice IN (0,1) ORDER BY id DESC LIMIT 12", (topic,))
            net = sum(1 if choice == 0 else -1 for choice, in votes)
            if net:
                side = int(net < 0)
                line = topic + ("略偏" if abs(net) == 1 else "偏好") + styles[side]
                if detailed and abs(net) >= 2:
                    line += "，" + GUIDANCE[topic][side]
                result.append(line)
        return result


def instruction(store):
    try:
        if not path_for(store).exists():
            return ""
        votes = Ballots(store)
        prefs = [] if votes.paused() else votes.profile(detailed=True)
    except (OSError, sqlite3.Error):
        return ""
    if not prefs:
        return ""
    return ("\n以下只影响相关场景的措辞，用户本轮要求、事实、专业边界和授权优先。"
            "不提偏好本身。情绪沉重时不用玩笑。用户偏好：" + "；".join(prefs) + "。")


def deal(history):
    seen = {row[:4] for row in history}
    rest = [item for item in SAMPLES if item not in seen]
    if not rest:
        return None
    # Keep the first three onboarding questions, then vary the order.
    return rest[0] if rest[0] in SAMPLES[:3] else secrets.choice(rest)


def fresh(client, topic):
    left, right = STYLES[topic]
    prompt = (f"为中文回答盲选生成全新的{topic}场景。用户问题不超过45字，"
              f"两种回答分别采用「{left}」和「{right}」，都准确自然、同等用心，各不超过95字。"
              '只用虚构日常情境，不涉及敏感信息，不声称执行操作，不透露风格、身份或编号。'
              '仅输出JSON数组，依次是问题、回答一、回答二，三项均为纯文本字符串。')
    raw = client.general_chat([{"role": "system", "content": "只输出合法JSON。"},
                               {"role": "user", "content": prompt}])
    data = json.loads(raw.strip().removeprefix("```json").removesuffix("```"))
    if (not isinstance(data, list) or len(data) != 3 or
            not all(isinstance(s, str) and 0 < len(s.strip()) <= limit and client.key not in s
                    for s, limit in zip(data, (55, 110, 110)))):
        raise ValueError("样本不符合展示要求")
    question, a, b = (s.strip() for s in data)
    if a == b:
        raise ValueError("两份回答相同")
    return topic, question, a, b
