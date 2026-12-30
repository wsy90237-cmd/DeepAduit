"""Production entry points with synthetic files and scripted model proposals."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import json
import unittest

from test_b_review_workflow import transfer_source
from test_c2_cross_office import _Client, make_xlsx
from tb_autofill import permissions, workspace_tools, cross_office, task_eval, conversation


class Acceptance(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.a, self.b, self.ck = (self.root / x for x in ('A', 'B', 'ck'))
        self.a.mkdir()
        self.b.mkdir()
        transfer_source(self.a / 's.xlsx')
        make_xlsx(self.a / 'e.xlsx', [['group', 'amount'], ['x', 1]])

    def call(self, root, action, question, name, *, project='A', consent=True, **options):
        client = _Client([dict(action=action, name=name, data=json.dumps(options))])
        return workspace_tools.run(client, conversation.messages(question, [], ''), root,
                                   permissions.Permissions(), lambda _: consent, Event(),
                                   project=dict(subject=project, period='2026-12', tb_version=project),
                                   checkpoint_dir=self.ck)

    def test_resume_checks_scope_and_explicit_consent(self):
        self.call(self.a, 'review_transfers', '先给计划 r.xlsx', 's.xlsx', output='r.xlsx')
        for root, project, question in [(self.b, 'A', '确认生成 r.xlsx'), (self.a, 'B', '确认生成 r.xlsx'),
                                        (self.a, 'A', '查看 r.xlsx 进度')]:
            self.call(root, 'resume_review', question, 'r.xlsx', project=project)
            self.assertFalse((self.a / 'r.xlsx').exists())
        self.call(self.a, 'resume_review', '确认生成 r.xlsx', 'r.xlsx')
        self.assertTrue((self.a / 'r.xlsx').exists())

    def test_negative_and_model_consent(self):
        for question in ['不要直接生成 z.xlsx，只看计划', '先列计划 z.xlsx', '我不同意写入 z.xlsx']:
            self.call(self.a, 'review_transfers', question, 's.xlsx', output='z.xlsx', confirm=True)
            self.assertFalse((self.a / 'z.xlsx').exists())

    def test_undo_and_ownership(self):
        def generate():
            return self.call(self.a, 'cross_office', '确认生成 out.docx', 'e.xlsx',
                             output='out.docx', group='group', amount='amount')
        generate()
        path = self.a / 'out.docx'
        original = path.read_bytes()
        for question, consent in [('不要撤销 out.docx', True), ('撤销 out.docx', False)]:
            self.call(self.a, 'cross_office', question, 'out.docx', undo=True, consent=consent)
            self.assertEqual(path.read_bytes(), original)
        another = cross_office.run('e.xlsx', path.name, root=self.a, checkpoint_dir=self.root/'new',
                                   confirm=True, group='group', amount='amount')
        self.assertEqual(another['status'], 'blocked')
        path.unlink()
        self.assertNotIn('已写入', generate())

    def test_draft_cannot_execute_office_actions(self):
        client = _Client([])
        client.general_chat = lambda messages: "已发给经理。"
        client.chat_tools = lambda *_: self.fail("拟稿不得调用工具")
        result = workspace_tools.run(client, conversation.messages("只给你拟稿权限", [], ""),
                                     self.a, permissions.Permissions(), lambda _: True, Event())
        self.assertIn("尚未发送", result)

    def test_new_scientific_topics_do_not_inherit_audit(self):
        history = [{"role": "user", "content": "审定栏怎么办？"}]
        for text in ("关于潮汐，哪个直觉可能错了？", "假如我们抵达冰星你想做什么？"):
            self.assertFalse(conversation.needs_audit_rule(text, history))
        self.assertTrue(conversation.needs_audit_rule("写条微信解释给经理", history))

    def test_unconfirmed_statement_does_not_reverse_polarity(self):
        from tb_autofill import claims
        for text in ("没有证据证明询证函已寄出。", "尚未确认是否已发送。"):
            self.assertEqual(claims.reconcile(text)[0], text)
            seen = []
            guard = claims.StreamClaimGuard(seen.append)
            for char in text:
                guard.feed(char)
            guard.finish()
            self.assertEqual("".join(seen), text)

    def test_no_receipt(self):
        client = _Client([])
        client.chat_tools = lambda *_: {'tool_calls': [], 'content': '已发给项目经理。'}
        text = workspace_tools.run(client, conversation.messages('发给经理', [], ''), self.a,
                                   permissions.Permissions(), lambda _: True, Event())
        self.assertNotIn('已发给', text)

    def test_research_and_diff_in_office(self):
        for file, num in [('before.txt', 12), ('after.txt', 24)]:
            (self.a / file).write_text(f'订单金额为{num}万元。', encoding='utf8')
        for name, data, action, key in [('订单金额', '{"files":["before.txt","after.txt"]}', 'research', 'conflicts'),
                                        ('before.txt', 'after.txt', 'diff_files', 'diff')]:
            client = _Client([dict(action=action, name=name, data=data)])
            previews = []
            workspace_tools.run(client, conversation.messages('对比 before.txt 与 after.txt', [], ''),
                                self.a, permissions.Permissions('只读'), lambda s: not previews.append(s), Event())
            result = json.loads(previews[0].split('\n', 1)[1])
            self.assertTrue(result[key])
            self.assertNotIn(str(self.a), previews[0])

    def test_scoped_limits_and_drafts(self):
        from types import SimpleNamespace
        from tb_autofill import review_guard as guard
        app = SimpleNamespace(store=SimpleNamespace(path=self.root/'config.json'),
                              loaded_subject='A', memory_thread='one')
        first = permissions.policy(app)
        rules = guard.LayeredLimits(first.paths['task'])
        rules.set('task', 'create', guard.DENY)
        self.assertFalse(first.allow('create'))
        app.memory_thread = 'two'
        self.assertTrue(permissions.policy(app).allow('create'))
        rules.revoke('task', 'create')
        self.assertTrue(first.allow('create'))
        skills = guard.SkillDrafts(first.skills_path)
        skills.draft('验收', ['先计划再导出'])
        self.assertFalse(first.guidance('@验收'))
        skills.approve('验收', confirm=True)
        self.assertIn('先计划再导出', first.guidance('@验收'))
        self.assertFalse(first.guidance('验收'))
        app.loaded_subject = 'B'
        self.assertFalse(permissions.policy(app).guidance('@验收'))
        skills.revoke('验收')
        self.assertFalse(first.guidance('@验收'))

    def test_public_evaluation_does_not_send_expected(self):
        bank = task_eval.EvalBank(self.root/'eval.json')
        bank.add(task_eval.new_case('1', '生活', '你好吗', 'hidden-answer'))
        bank.seal()
        client = _Client([])
        client.request_usage, client.key = [], ''
        def answer(messages):
            self.assertNotIn('hidden-answer', str(messages))
            return '你好'
        client.general_chat = answer
        report = task_eval.run_bank(bank, client, Event())
        self.assertEqual(report['completed'], 1)
        self.assertEqual(report['first_run']['first_pass_rate'], 0)
        self.assertTrue(task_eval.grade(dict(expected=['星','河', 4],rubric='title'), '星夜渡河')[0])
        altered = json.loads(bank.path.read_text(encoding='utf8'))
        altered['cases']['1']['expected'] = '你好'
        bank.path.write_text(json.dumps(altered), encoding='utf8')
        with self.assertRaises(ValueError):
            task_eval.run_bank(bank, client, Event())

    def test_first_and_integrity(self):
        bank = task_eval.EvalBank(self.root/'bank.json')
        bank.add(task_eval.new_case('1', '生活', 'Q', 'right'))
        bank.seal()
        run = task_eval.Evaluator(bank)
        run.run('1', 'wrong')
        run.run('1', 'right')
        self.assertEqual(run.report()['first_run']['first_pass_rate'], 0)
        bank.cases['1']['expected'] = 'wrong'
        with self.assertRaises(ValueError):
            run.run('1', 'wrong')
