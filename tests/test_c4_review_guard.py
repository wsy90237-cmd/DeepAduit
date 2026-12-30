"""C4 扩展与复核：逐层生效可撤回的限制、独立复核发现故意错误、技能草稿确认保存。"""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook, load_workbook

from tb_autofill import cross_office, permissions, review_guard


def make_book(path, rows, formulas=None, notes=()):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    for cell, formula in (formulas or {}).items():
        book.active[cell] = formula
    sheet = book.create_sheet("复核说明")
    for line in notes or rows[0]:
        sheet.append([str(line)])
    book.save(path)
    book.close()


class ReviewGuardTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.limits = review_guard.LayeredLimits(self.root / "limits.json")

    def test_layered_limits_take_strictest_and_revoke_takes_effect(self):
        self.assertIsNone(self.limits.can("delete"))
        self.limits.set("global", "delete", review_guard.DENY)
        self.assertTrue(self.limits.deny("delete"))
        self.limits.set("task", "delete", review_guard.ALLOW)
        self.assertFalse(self.limits.can("delete", "task"), "任务层允许不能覆盖全局禁止")
        self.assertEqual(self.limits.decisions("delete"),
                         {"global": review_guard.DENY, "project": None, "task": review_guard.ALLOW})
        self.assertEqual(self.limits.revoke("global", "delete"), 1)
        self.assertTrue(self.limits.can("delete"), "撤回全局禁止后任务层允许生效")
        self.assertEqual(self.limits.revoke(key="delete"), 1)
        self.assertIsNone(self.limits.can("delete"))

    def test_layered_allow_cannot_override_base_permission(self):
        self.limits.set("global", "delete", review_guard.ALLOW)
        standard = permissions.Permissions("标准")
        self.assertTrue(review_guard.guarded_allow(self.limits, standard, "delete", "删除",
                                                   confirm=lambda _: True))
        self.assertFalse(review_guard.guarded_allow(self.limits, standard, "delete", "删除",
                                                    confirm=None))
        readonly = permissions.Permissions("只读")
        self.assertFalse(review_guard.guarded_allow(self.limits, readonly, "delete", "删除",
                                                    confirm=lambda _: True))
        self.limits.set("project", "delete", review_guard.DENY)
        self.assertFalse(review_guard.guarded_allow(self.limits, standard, "delete", "删除",
                                                    confirm=lambda _: True))

    def test_limits_persist_and_revoke_survives_reload(self):
        self.limits.set("project", "overwrite", review_guard.DENY)
        reloaded = review_guard.LayeredLimits(self.root / "limits.json")
        self.assertTrue(reloaded.deny("overwrite", "project"))
        reloaded.revoke("project", "overwrite")
        self.assertFalse(review_guard.LayeredLimits(self.root / "limits.json").deny("overwrite"))

    def test_independent_review_passes_clean_artifact(self):
        original = self.root / "原件.xlsx"
        make_book(original, [["部门", "金额"], ["研发", 2000], ["销售", 500]])
        artifact = self.root / "复核表.xlsx"
        make_book(artifact, [["部门", "金额"], ["研发", 2000], ["销售", 500]],
                  formulas={"C2": "=SUM(B2:B3)"}, notes=["来源：原件.xlsx", "原件未修改"])
        fp = cross_office.fingerprint(original)
        result = review_guard.audit_artifact(
            artifact, expected_rows=2, expected_amounts={"合计": 2500},
            expected_formulas={"C2": "=SUM(B2:B3)"},
            expected_sources=["原件.xlsx"], original_fingerprint=fp, original_path=original,
            amount_column="金额")
        self.assertTrue(result["ok"], result["errors"])
        self.assertIn("公式逐格核对一致", result["findings"])
        self.assertIn("原件指纹未变化", result["findings"])

    def test_independent_review_detects_deliberately_planted_errors(self):
        original = self.root / "原件.xlsx"
        make_book(original, [["部门", "金额"], ["研发", 2000], ["销售", 500]])
        fp = cross_office.fingerprint(original)
        artifact = self.root / "复核表.xlsx"
        make_book(artifact, [["部门", "金额"], ["研发", 2000], ["销售", 500]],
                  formulas={"C2": "=SUM(B2:B3)"})
        # 故意改错金额、删除一行、改公式、改来源标注。
        book = load_workbook(artifact)
        book.active["B2"] = 9999
        book.active["C2"] = "=SUM(B2:B2)"
        book.active.delete_rows(3)
        book["复核说明"]["A1"] = "别的来源.xlsx"
        book.save(artifact)
        book.close()
        result = review_guard.audit_artifact(
            artifact, expected_rows=2, expected_amounts={"合计": 2500},
            expected_formulas={"C2": "=SUM(B2:B3)"},
            expected_sources=["原件.xlsx"], original_fingerprint=fp, original_path=original,
            amount_column="金额")
        self.assertFalse(result["ok"])
        joined = " ".join(result["errors"])
        self.assertIn("笔数不符", joined)
        self.assertIn("金额核对不符", joined)
        self.assertIn("公式不符", joined)
        self.assertIn("缺少来源标注", joined)

    def test_independent_review_detects_modified_original(self):
        original = self.root / "原件.xlsx"
        make_book(original, [["部门", "金额"], ["研发", 2000]])
        fp = cross_office.fingerprint(original)
        make_book(original, [["部门", "金额"], ["研发", 8888]])
        result = review_guard.audit_artifact(original, original_path=original,
                                             original_fingerprint=fp)
        self.assertFalse(result["ok"])
        self.assertIn("原件指纹已变化", " ".join(result["errors"]))

    def test_skill_draft_requires_confirmation_and_can_be_revoked(self):
        store = review_guard.SkillDrafts(self.root / "skills.json")
        draft = store.draft("资金往来复核", ["一致副本", "展示计划", "独立回读"],
                            source="B 阶段流程", limitations=["线索交人复核"])
        self.assertEqual(draft["status"], "draft")
        self.assertEqual(store.active(), [])
        self.assertFalse(store.approve("资金往来复核"))
        self.assertEqual(store.active(), [])
        self.assertTrue(store.approve("资金往来复核", confirm=True))
        self.assertEqual(len(store.active()), 1)
        reloaded = review_guard.SkillDrafts(self.root / "skills.json")
        self.assertEqual(reloaded.peek("资金往来复核")["status"], "active")
        self.assertTrue(reloaded.revoke("资金往来复核"))
        self.assertEqual(reloaded.active(), [])
        self.assertEqual(reloaded.peek("资金往来复核")["status"], "revoked")


if __name__ == "__main__":
    unittest.main()
