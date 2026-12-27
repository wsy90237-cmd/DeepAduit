"""合成鼎信诺年度账套。仅模拟数据库返回值，不依赖真实客户数据。"""
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import MagicMock, patch

from tb_autofill import audit_job, dxn_paper, confirmations, dxn, ledger_chat, paper_sheets
from tb_autofill.models import Subject


def database(source, repeat=1):
    db = object.__new__(dxn.DxnLedgerDB)
    db.data = source
    db.tables = (*dxn._TABLES, *dxn._AUXILIARY_TABLES, dxn._JOURNAL_TABLE)
    db.connection = MagicMock()
    balances, configs, auxiliary, journal = [], [], [], []

    def monthly(code, name, side, opening, debit, credit, level=1, kind="", party=""):
        for month in range(1, 13):
            d, c = (debit, credit) if month == 12 else (0, 0)
            entry = dict(kjmonth=month, kmbh=code, kmmc=name, jdfx=side, kmjc=level,
                         qcs=opening, qms=opening + (d-c)*(1 if side == "借" else -1),
                         jffse=d, dffse=c, fse=c-d if side == "贷" else d-c)
            if kind:
                auxiliary.append(dict(entry, hsxmlxbh=kind, hsxmlxmc=kind, hsxmjc=1,
                                      hsxmsfmx="1", hsxmbh=party, hsxmmc=name))
            else:
                balances.append(entry)
        if kind:
            configs.append(dict(kmbh=code, hsxmlxbh=kind, hsxmlxmc=kind, xz="1"))

    monthly("1002", "银行存款", "借", 100, 50, 40)
    monthly("1002", "合成银行甲", "借", 60, 50, 0, kind="银行账户", party="01")
    monthly("1002", "合成银行乙", "借", 40, 0, 40, kind="银行账户", party="02")
    monthly("1122", "应收账款", "借", 30, 100, 50)
    monthly("1122", "合成客户", "借", 30, 0, 50, kind="客户", party="A")
    monthly("1122", "合成客户", "借", 0, 100, 0, kind="客户", party="B")
    monthly("2202", "应付账款", "贷", 0, 40, 0)
    monthly("2202", "合成供应商", "贷", 0, 40, 0, kind="供应商", party="S")
    monthly("4001", "实收资本", "贷", 130, 0, 0)
    monthly("6001", "主营业务收入", "贷", 0, 0, 100)
    monthly("600101", "服务收入", "贷", 0, 0, 100, 2)
    monthly("600101", "维护服务", "贷", 0, 0, 100, kind="收入类别", party="R")
    for i in range(repeat):
        for n, debit, credit, amount in [(1, "1002", "1122", 50), (2, "1122", "600101", 100),
                                         (3, "2202", "1002", 40)]:
            for line, code in enumerate((debit, credit), 1):
                journal.append(dict(kjmonth=12, jzsj="2025-12-28", pzzl="记", pzbh=n+i*3,
                                    bh=line, sm="合成分录", kmbh=code, jffse=amount if line == 1 else 0,
                                    dffse=amount if line == 2 else 0))
    cursor = db.connection.cursor.return_value.__enter__.return_value
    cursor.fetchall.side_effect = [balances, [], [], configs, auxiliary, journal]
    return db


class AnnualTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / "data"
        schema = self.source / "powersj"
        schema.mkdir(parents=True)
        (schema / "c_kmyek.frm").touch()
        self.subject = Subject("1", "合成验证有限公司", 2025, 12, tmp.name, ledger_id="1")

    def test_single_query_includes_more_than_preview_and_distinct_vouchers(self):
        db = database(self.source, 500)
        data = db.paper_data(self.subject, None)
        self.assertEqual(len(data.journal), 3000)
        self.assertTrue(data.journal.complete)
        self.assertEqual(len(data.auxiliary), 6)
        self.assertEqual(data.auxiliary[-1].name, "维护服务")
        self.assertTrue(all(c["status"] == "matched" for c in data.auxiliary_checks))
        roots = [r for r in data.rows if r.level == 1 and r.code in {"1002", "1122", "2202"}]
        groups, pending = confirmations._collect(replace(data, rows=tuple(roots)), roots, True)
        self.assertEqual(pending, [])
        self.assertEqual(len(groups), 5)
        self.assertEqual(sorted(sum(v.ending for v in values) for values in groups.values()),
                         [-40, -20, 0, 100, 110])
        scoped = audit_job._dxn_slice(data, [next(r for r in data.rows if r.code == "6001")])
        self.assertEqual(len(scoped.journal), 500)
        self.assertEqual([r.code for r in scoped.rows], ["6001", "600101"])
        self.assertEqual(scoped.auxiliary[0].credit, Decimal(100))

    def test_account_schedule_uses_matched_accounts_including_zero(self):
        data = database(self.source).paper_data(self.subject, None)
        state = paper_sheets.facts(data.rows, auxiliary=data.auxiliary, checks=data.auxiliary_checks)
        self.assertEqual([(v["name"], v["number"], v["balance"]) for v in state["bank_accounts"]],
                         [("合成银行甲", "", 110), ("合成银行乙", "", 0)])
        self.assertFalse(paper_sheets.facts(data.rows, auxiliary=data.auxiliary)["bank_accounts"])

    def test_truncation_is_explicit(self):
        with patch.object(dxn, "ANNUAL_JOURNAL_LIMIT", 3):
            data = database(self.source).paper_data(self.subject, None)
        self.assertFalse(data.journal.complete)
        self.assertEqual(len(data.journal), 3)

    def test_reject_changed_snapshot_before_export(self):
        data = database(self.source).paper_data(self.subject, None)
        snapshot = MagicMock(subject=self.subject, rows=data.rows[:-1])
        with self.assertRaisesRegex(ValueError, "快照"):
            audit_job.run_dxn(snapshot, self.source / "draft", data)

    def test_sentence_routes_after_unique_match(self):
        app = MagicMock(scan=None, projects=(), loaded_subject=None)
        app.install_var.get.return_value = ""
        app._async.side_effect = lambda status, work, done, **kw: done(work())
        with patch.object(dxn, "scan_projects", return_value=[self.source.parent]), \
                patch.object(dxn, "list_subjects", return_value=[self.subject]), \
                patch.object(ledger_chat.agent_ui, "_dxn_trial") as trial:
            ledger_chat.start(app, "读取鼎信诺合成验证有限公司2025年账套，用DeepSeek试跑全套底稿，生成银行和往来询证函，负数客商重分类", [], [])
        trial.assert_called_once_with(app, self.subject, "", {"bank", "trade", "reclass"},
                                      only_letters=False, local=False)

    def test_unknown_or_incomplete_entries_do_not_report_false_imbalance(self):
        data = database(self.source).paper_data(self.subject, None)
        self.assertEqual(audit_job._voucher_gaps(data.journal), [])
        data.journal.pop()
        self.assertIn("40.00", audit_job._voucher_gaps(data.journal)[0])
        data.journal.complete = False
        self.assertEqual(audit_job._voucher_gaps(data.journal), [])

    def test_readback_rejects_missing_duplicate_and_wrong_amounts(self):
        from openpyxl import Workbook
        book = Workbook()
        sheet = book.active
        sheet.title = "1-010 明细表"
        data = database(self.source).paper_data(self.subject, None)
        root = next(r for r in data.rows if r.code == "1002")
        def verify():
            return dxn_paper._verify_written_details(book, "1-010", [root], data, False)
        for a in data.auxiliary:
            if a.account_code == root.code:
                sheet.append([f"辅助核算:{a.account_code}/{a.type_code}/{a.code}", "", "", a.name,
                              a.direction, a.opening, None, None, None, None, a.debit, a.credit, None, None, a.ending])
        self.assertEqual(verify(), 2)
        sheet["O2"] = 1
        with self.assertRaisesRegex(ValueError, "不一致"):
            verify()
        sheet["O2"] = 0
        sheet.append([c.value for c in sheet[2]])
        with self.assertRaisesRegex(ValueError, "不一致"):
            verify()
        sheet.delete_rows(2, 2)
        with self.assertRaisesRegex(ValueError, "缺少"):
            verify()
        book.close()
