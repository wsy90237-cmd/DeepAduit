from decimal import Decimal
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tb_autofill import audit_index, auto_intake_ui, auto_project
from tb_autofill.evidence_project import ProjectStore
from tb_autofill.models import LedgerRow, Subject


class IntakeReviewTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = ProjectStore(temp.name, '合成公司 [A]', 2025)
        self.subject = Subject('A', '合成公司', 2025, 12, 'synthetic', ledger_id='1')
        self.rows = [LedgerRow(code, name, path, ending=Decimal(100), subject_id='A', level=level,
                               year=2025, month=12, ledger_id='1')
                     for code, name, path, level in [('1002', '银行存款', '银行存款', 1),
                         ('100201', '银行 01234567', '银行存款/银行 01234567', 2)]]
        self.dirs = auto_project.folders(self.store, self.rows)

    def test_conflicting_pages_do_not_hide_independent_statement(self):
        (self.store.inbox / '合成.pdf').write_bytes(b'synthetic')
        page = '银行回函\n户名：合成公司\n完整账号：01234567\n截止日：2025-12-31\n币种：CNY\n金额单位：元\n期末余额：100'
        pages = [(1, ''), (2, page), (3, page.replace('01234567', '0123 4567') + '0'),
                 (4, page.replace('回函', '对账单'))]
        prepared, notes = auto_project.prepare(self.store, auto_project.inventory(self.dirs),
            self.subject, self.rows, 'CNY', audit_index.bundled(), 'scope', lambda _: pages)
        self.assertEqual([record['field'] for record in prepared[-1]], ['银行对账单余额'])
        self.assertIn('第1页', notes[0])
        self.assertIn('多份银行回函', notes[1])
        self.assertIn('第2页', notes[1])
        self.assertIn('第3页', notes[1])

    def test_report_and_details_recheck_source_before_poll(self):
        for details in (False, True):
            app = SimpleNamespace(rows=self.rows, loaded_subject=self.subject, paper_library=audit_index.bundled(),
                                  scan=object(), intake_status=Mock(), _async=lambda _, work, done: done(work()))
            app.intake = session = auto_intake_ui.Intake(app, self.store)
            session.data, session.confirmed_scan = object(), app.scan
            session.approval = ('scope', 'CNY')
            session.finished = (auto_project.inventory(self.dirs), session.approval)
            session.notes = ['旧结果']
            show = Mock()
            with patch.object(auto_intake_ui.dxn, 'validate_paper_data_source', return_value=True), \
                    patch.object(auto_intake_ui.draft, 'source_key', side_effect=['scope', 'changed']):
                session.show_report(show, details=details)
                self.assertIn('旧结果', show.call_args.args[1])
                session.show_report(show, details=details)
                self.assertNotIn('旧结果', show.call_args.args[1])
                self.assertIsNone(session.approval)
