"""A3 推测与记忆：保留用户陈述、区分推测来源，纠正后采用新说法。"""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tb_autofill import conversation, memory_store
from tb_autofill.memory_sources import DIGEST_PREFIX


class MemorySourceTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.archive = memory_store.Archive(Path(folder.name) / "conversation.sqlite3")
        self.scope, self.thread = "general", "t1"

    def digest(self, context):
        self.assertTrue(context)
        first = context[0]
        self.assertEqual(first["role"], "user")
        self.assertTrue(first["content"].startswith(DIGEST_PREFIX))
        return first["content"]

    def add_filler(self):
        text = "今天把书架整理了一遍，书脊上的灰擦干净，按颜色重新排好，看着整齐多了。"
        for index in range(18):
            self.archive.save(self.scope, self.thread, f"第{index}次收拾房间。" + text,
                              "整理完会舒服一些。" + text)

    def test_sweet_potato_survives_compression_and_motive_stays_speculation(self):
        self.archive.save(self.scope, self.thread,
                          "我爸走之前给我留了一个烤红薯。",
                          "他可能是怕孩子饿，才把吃的留给你。")
        self.add_filler()
        items = self.archive.memories(self.scope, self.thread, "烤红薯")
        self.assertEqual(items[0]["source"], "user_statement")
        self.assertIn("烤红薯", items[0]["content"])
        guesses = self.archive.memories(self.scope, self.thread, "怕孩子饿")
        self.assertTrue(guesses)
        self.assertEqual(guesses[0]["source"], "assistant_speculation")

        context = self.archive.context(self.scope, self.thread, "父亲为什么留烤红薯？", limit=700)
        digest = self.digest(context)
        statement = next(line for line in digest.splitlines() if "烤红薯" in line)
        self.assertIn("[用户陈述]", statement)
        guess = next(line for line in digest.splitlines() if "怕孩子饿" in line)
        self.assertIn("未经证实", guess)
        self.assertNotIn("[用户陈述] 他可能", guess)
        self.assertIn("不得把它们升级为已确认事实", digest)
        # 发给出站请求的历史中摘要和来源标记仍然存在。
        messages = conversation.messages("父亲为什么留烤红薯？", context, "")
        self.assertIn("未经证实", messages[1]["content"])

    def test_correction_supersedes_old_speculation_and_new_reason_wins(self):
        self.archive.save(self.scope, self.thread,
                          "我爸走之前给我留了一个烤红薯。",
                          "他可能是怕孩子饿，才把吃的留给你。")
        self.archive.save(self.scope, self.thread,
                          "其实不是因为怕我们饿，是因为那年冬天我发烧，他想让我吃点热的。",
                          "明白了，是那年冬天你发烧，他想让你吃点热的。")
        self.add_filler()
        items = self.archive.memories(self.scope, self.thread)
        guesses = [item for item in items if item["source"] == "assistant_speculation"]
        self.assertTrue(any(item["superseded"] for item in guesses))
        corrections = [item for item in items if item["source"] == "user_correction"]
        self.assertTrue(corrections)
        self.assertIn("发烧", corrections[0]["content"])

        context = self.archive.context(self.scope, self.thread, "父亲为什么留烤红薯？", limit=800)
        digest = self.digest(context)
        fixed = next(line for line in digest.splitlines() if "发烧" in line)
        self.assertIn("用户更正", fixed)
        self.assertNotIn("怕孩子饿", digest)
        self.assertIn("已被用户更正，不再采用", digest)

    def test_sources_distinguish_statement_speculation_and_tool_observation(self):
        self.archive.save(
            self.scope, self.thread, "把报名表按部门汇总一下。",
            "汇总好了。他可能是怕漏掉临时工才反复核对。",
            observations=["工作表「报名表」共 12 行明细，按部门汇总 3 组，合计 30 人。"])
        items = self.archive.memories(self.scope, self.thread)
        sources = {item["source"] for item in items}
        self.assertIn("tool_observation", sources)
        self.assertIn("assistant_speculation", sources)
        self.assertIn("user_question", sources)
        context = self.archive.context(self.scope, self.thread, "报名表汇总", limit=800)
        digest = self.digest(context)
        self.assertIn("[工具观测]", digest)
        self.assertIn("共 12 行明细", digest)
        self.assertIn("[助手推测·未经证实]", digest)
        self.assertIn("[用户提问/要求]", digest)

    def test_scientific_hypothesis_keeps_conditions_after_compression(self):
        hypothesis = ("目前证据更支持梦主要发生在快速眼动期，但单次梦境的主观时长可能被高估；"
                      "在缺乏醒来信号的情况下，不能把某一种解释当作定论。")
        self.archive.save(self.scope, self.thread, "梦真的只有几秒钟吗？",
                          "这有争议。" + hypothesis)
        self.add_filler()
        items = self.archive.memories(self.scope, self.thread, "缺乏醒来信号")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["content"], hypothesis)
        self.assertEqual(items[0]["source"], "assistant_speculation")
        context = self.archive.context(self.scope, self.thread, "梦境时长的解释为什么有争议？",
                                       limit=900)
        digest = self.digest(context)
        line = next(line for line in digest.splitlines() if "快速眼动期" in line)
        self.assertIn("在缺乏醒来信号的情况下", line)
        self.assertIn("不能把某一种解释当作定论", line)
        self.assertIn("可能被高估", line)
        self.assertIn("未经证实", line)

    def test_pairs_skips_digest_and_keeps_raw_turns(self):
        self.archive.save(self.scope, self.thread, "上期审定数还没有拿到。",
                          "审定栏应留空，他可能是没拿到资料。")
        history = self.archive.context(self.scope, self.thread, "继续", limit=800)
        self.assertTrue(history[0]["content"].startswith(DIGEST_PREFIX))
        pairs = memory_store.pairs(history)
        self.assertEqual(pairs[0], ("上期审定数还没有拿到。", "审定栏应留空，他可能是没拿到资料。"))


if __name__ == "__main__":
    unittest.main()
