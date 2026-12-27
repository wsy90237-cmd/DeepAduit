"""按独立年度预期核对模拟企业的每册底稿、函件及调整建议。"""
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from docx import Document
from openpyxl import load_workbook

from tb_autofill import audit_index, audit_job, confirmations, dxn, dxn_paper
from tb_autofill.models import Subject
from enterprise_fixture import database, expected


class EnterpriseDeliveryTests(TestCase):
    def verify_delivery(self, root):
        facts = expected()
        rows, aux = facts["rows"], facts["aux"]
        report, seen, entries, extra = [], [], [], []
        for path in sorted(root.rglob("*-*.xlsx")):
            index = path.name.split()[0]
            book = load_workbook(path, read_only=True)
            try:
                codes = []
                for row in book[index+" 审定表"].values:
                    if row[2] not in ("借", "贷"):
                        continue
                    code = row[0]
                    name, side, opening, _, _, ending, occurrence = rows[code]
                    amount = occurrence if code.startswith("6") else ending
                    self.assertEqual((row[1], row[2], D(str(row[3]))), (name, side, amount))
                    self.assertEqual(row[12], None if code.startswith("6") else opening)
                    self.assertTrue(all(row[i] is None for i in (6, 7, 8, 9, 10, 15, 16)))
                    codes.append(code)
                    seen.append(code)
                count = 0
                for r in book[index+" 明细表"].values:
                    if not str(r[0]).startswith(("1:K", "辅助核算:")):
                        continue
                    count += 1
                    if r[0].startswith("1:K"):
                        code = r[0][3:].replace(".", "")
                        name, side, o, d, c, e, annual = rows[code]
                        entries.append(code)
                    else:
                        code, kind, party = r[0].split(":")[1].split("/")
                        name, label, o, d, c, e = aux[code, party]
                        side = rows[code][1]
                        self.assertEqual(kind, label)
                        entries.append((code, party))
                    self.assertIn(code[:4], codes)
                    self.assertEqual((r[3], r[4]), (name, side))
                    if code.startswith("6"):
                        self.assertEqual(sum(D(str(v)) for v in r[5:17]), annual)
                        self.assertEqual(D(str(r[17])), annual)
                    else:
                        self.assertEqual(tuple(D(str(r[i])) for i in (5, 10, 11, 14)), (o, d, c, e))
                if "损益辅助明细" in book:
                    for r in book["损益辅助明细"].values:
                        if r[0] not in rows:
                            continue
                        name, kind, _, d, c, _ = aux[r[0], r[5]]
                        self.assertEqual((r[3], r[4], D(str(r[6])), D(str(r[7]))), (name, kind, d, c))
                        self.assertEqual(r[2], name if kind == "客户" else None)
                        extra.append((r[0], r[5]))
                if index == "1-010":
                    for title, col in [("银行账户清单", 5), ("银行函证信息汇总表", 3)]:
                        self.assertCountEqual([(r[2], D(str(r[col]))) for r in book[title].values if isinstance(r[0], int)],
                                              [(v[0].split()[-1], v[-1]) for k, v in aux.items() if k[0] == "1002"])
                report.append((path.stem, count, codes))
            finally:
                book.close()
        self.assertEqual(len(report), 16)
        self.assertCountEqual(seen, [code for code in rows if len(code) == 4])
        leaves = [k for k in rows if not any(c.startswith(k) and c != k for c in rows)]
        wanted = [k for k in leaves if k.startswith("6") or not any(code == k for code, _ in aux)]
        self.assertCountEqual(entries + extra, wanted + list(aux))
        path = next(root.rglob("生成清单.xlsx"))
        book = load_workbook(path, read_only=True)
        try:
            self.assertEqual(book["待核"].max_row, 1)
            letters = list(book["函证清单"].values)[1:]
            self.assertEqual(len(letters), len(facts["letters"]))
            self.assertEqual(len(list(path.parent.glob("*.docx"))), 11)
            self.assertEqual({(r[1], r[2]): (r[3], D(str(r[4]))) for r in letters}, facts["letters"])
            for file, party, account, side, amount, *_ in letters:
                doc = Document(path.parent / file)
                self.assertIn(party, doc.paragraphs[2].text)
                self.assertIn("2025-12-31", doc.paragraphs[4].text)
                direction = side if amount >= 0 else ("借" if side == "贷" else "贷")
                self.assertEqual([c.text for c in doc.tables[0].rows[1].cells], [account, direction, f"{abs(amount):,.2f}"])
            adjustments = list(book["重分类建议"].values)[1:]
            self.assertEqual(len(adjustments), 6)
            self.assertEqual({r[:2]: r[2:6] for r in adjustments}, facts["reclass"])
        finally:
            book.close()
        return report

    def test_annual_workbooks(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "data"
            (source / "powersj").mkdir(parents=True)
            (source / "powersj/c_kmyek.frm").touch()
            subject = Subject("1", "模拟星港智造有限公司", 2025, 12, tmp, ledger_id="1")
            data = database(source).paper_data(subject, None)
            self.assertFalse(audit_job._voucher_gaps(data.journal))
            library = audit_index.bundled()
            projects, gaps = audit_job.plan(data.rows, library)
            self.assertFalse(gaps)
            dxn_paper.build_all(root, subject_label=subject.label, rows=data.rows, papers=projects,
                                resolve=lambda c, n: audit_index.resolve(c, n, library)[0],
                                data_for=lambda paper, accounts: audit_job._dxn_slice(data, accounts))
            snapshot = SimpleNamespace(subject=subject, rows=data.rows)
            with patch.object(dxn, "validate_paper_data_source", return_value=True):
                confirmations.generate(snapshot, root / "letters", {"bank", "trade", "reclass"}, data=data)
            self.verify_delivery(root)
