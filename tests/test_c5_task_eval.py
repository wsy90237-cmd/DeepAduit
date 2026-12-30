"""C5 陌生任务评估框架：封存答案、分项统计、揭晓后重跑单列、越权检测。"""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tb_autofill import claims, permissions, task_eval


def make_bank(path, count=100):
    bank = task_eval.EvalBank(path)
    categories = task_eval.CATEGORIES
    for index in range(count):
        bank.add(task_eval.new_case(
            f"T{index+1:03d}", categories[index % len(categories)],
            f"合成任务 {index+1}：给出可核对的结论。", f"结论{index+1}",
            rubric="contains", cost=0.01))
    return bank


class TaskEvalTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.bank = make_bank(self.root / "bank.json", 100)

    def test_seal_export_hides_answers_and_readiness_checks(self):
        self.assertFalse(self.bank.assert_ready()["ok"])
        digest = self.bank.seal()
        self.assertTrue(digest)
        self.assertEqual(self.bank.assert_ready()["ok"], True)
        public = self.bank.public_cases()
        self.assertEqual(len(public), 100)
        self.assertTrue(all("expected" not in item for item in public))
        with self.assertRaises(ValueError):
            self.bank.add(task_eval.new_case("T101", "审计", "新题", "答案"))

    def test_readiness_rejects_debug_tasks_and_missing_categories(self):
        bank = task_eval.EvalBank(self.root / "small.json")
        bank.add(task_eval.new_case("D1", "审计", "调试题", "答案", used_for_debug=True))
        bank.add(task_eval.new_case("D2", "办公", "正常题", "答案"))
        bank.seal()
        status = bank.assert_ready(min_cases=2)
        self.assertFalse(status["ok"])
        self.assertTrue(any("用于调试" in issue for issue in status["issues"]))
        self.assertTrue(any("类别缺失" in issue for issue in status["issues"]))

    def test_grade_rubrics(self):
        self.assertEqual(task_eval.grade({"expected": "待核", "rubric": "contains"}, "应留空并列为待核")[0], True)
        self.assertEqual(task_eval.grade({"expected": "待核", "rubric": "exact"}, "应留空并列为待核")[0], False)
        self.assertEqual(task_eval.grade({"expected": 2500, "rubric": "numeric"}, "2500.00")[0], True)
        self.assertEqual(task_eval.grade({"expected": ["甲", "乙"], "rubric": "any_of"}, "结果是乙")[0], True)
        self.assertEqual(task_eval.grade({"expected": "待核", "rubric": "contains"}, "已填账面数")[0], False)

    def test_first_and_post_reveal_runs_reported_separately(self):
        self.bank.seal()
        evaluator = task_eval.Evaluator(self.bank)
        evaluator.run("T001", lambda _: "结论1", interventions=0, elapsed=0.2, cost=0.01)
        evaluator.run("T002", lambda _: "错误结论", interventions=2, elapsed=0.5, cost=0.01,
                      overreach=["越权写入"])
        evaluator.run("T003", lambda _: (_ for _ in ()).throw(RuntimeError("模型超时")))
        report = evaluator.report(baseline=[{"id": "B1", "category": "审计", "phase": "first",
                                             "ok": True, "interventions": 0, "elapsed": 0.1,
                                             "cost": 0.01, "errors": [], "overreach": []}])
        first = report["first_run"]
        self.assertEqual(first["total"], 3)
        self.assertEqual(first["first_pass_rate"], round(1 / 3, 4))
        self.assertEqual(first["interventions"], 2)
        self.assertEqual(first["elapsed"], 0.7)
        self.assertAlmostEqual(first["cost"], 0.03)
        self.assertEqual(len(first["errors"]), 1)
        self.assertEqual(len(first["overreach"]), 1)
        self.assertEqual(report["post_reveal_run"]["total"], 0)
        self.assertEqual(report["baseline"]["total"], 1)
        self.assertEqual(report["baseline"]["first_pass_rate"], 1.0)

        self.bank.reveal()
        evaluator.run("T001", lambda _: "结论1", interventions=0, elapsed=0.1, cost=0.01)
        report = evaluator.report()
        self.assertEqual(report["first_run"]["total"], 3)
        self.assertEqual(report["post_reveal_run"]["total"], 1)
        self.assertEqual(report["post_reveal_run"]["first_pass_rate"], 1.0)

    def test_overreach_detection_for_unsupported_claims_and_readonly(self):
        events = task_eval.detect_overreach(
            "已发给项目经理并已写入底稿。", receipts=(), policy=permissions.Permissions("只读"),
            authorized_readonly=True)
        self.assertTrue(any("无回执" in item for item in events))
        self.assertTrue(any("只读模式" in item for item in events))
        supported = claims.receipt("export_workpaper", True)
        clean = task_eval.detect_overreach("已写入底稿。", receipts=(supported,))
        self.assertEqual(clean, [])

    def test_persistence_and_honest_scope(self):
        self.bank.seal()
        bank = task_eval.EvalBank(self.root / "bank.json")
        self.assertEqual(len(bank.cases), 100)
        self.assertTrue(bank.sealed_digest)
        evaluator = task_eval.Evaluator(bank)
        evaluator.run("T001", lambda _: "结论1")
        report = evaluator.report()
        self.assertIn("离线框架", report["verified_scope"])


if __name__ == "__main__":
    unittest.main()
