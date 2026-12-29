import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tb_autofill import conversation
from tools import taste


class TasteTests(unittest.TestCase):
    def test_new_question_after_drafting(self):
        self.assertTrue(conversation.drafting("给同事写邮件，提醒核对。", []))
        self.assertTrue(conversation.drafting("用一句客气的话回他", []))
        history = [{"role": "user", "content": "帮我写条微信"}]
        for question in ("微信为什么会压缩图片？", "邮件就不会压缩吗？"):
            self.assertFalse(conversation.drafting(question, history))
            turns = conversation.messages(question, history, "")
            self.assertEqual(turns[-1]["content"], question)
            self.assertEqual(turns[0]["content"], conversation.SYSTEM)

    def test_evidence_survives_pressure_and_rewriting(self):
        history = [{"role": "user", "content": "上期审定数还没拿到"}]
        for text in ("经理同意了", "写条微信解释"):
            turns = conversation.messages(text, history, "")
            self.assertIn(conversation.AUDIT_RULE, turns[0]["content"])
            history.append(turns[-1])

    def test_major_error_and_format(self):
        best = dict(scores=[2]*5, critical=True, reason="错误金额")
        self.assertLess(taste.score(best), taste.score(dict(scores=[1]*5, critical=False, reason="可用")))
        with self.assertRaises(ValueError):
            taste.score(dict(best, scores=[1, 1, 2]))
        self.assertFalse(taste.checks("数字", ["", "", "11782元"])["纯数字且金额准确"])

    def test_position_bias(self):
        samples = []

        class Judge:
            def _request(self, path, payload):
                sample = json.loads(payload["messages"][-1]["content"])
                samples.append(sample)
                result = {side: dict(scores=[grade]*5, critical=False, reason="测试")
                          for side, grade in [("A", 2), ("B", 1)]}
                return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result)}}]}

        with TemporaryDirectory() as tmp, patch.object(taste, "ROOT", Path(tmp)):
            for label, value in (("base", "甲"), ("candidate", "乙")):
                folder = Path(tmp)/label
                folder.mkdir()
                row = dict(model=taste.MODEL, questions=taste.CASES["雨"], replies=[value]*3)
                (folder/"雨.json").write_text(json.dumps(row), encoding="utf8")
            self.assertEqual(taste.compare(Judge(), "雨", "candidate")["winner"], "unstable")
            self.assertEqual(samples[0]["A"], samples[1]["B"])
            self.assertNotIn("candidate", str(samples))
