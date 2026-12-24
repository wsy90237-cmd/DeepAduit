import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from tb_autofill import excel_source, excel_suggestions as suggestions
from tb_autofill.ai import AIError, DeepSeekClient


class ExcelSuggestionsTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        paths = [Path(folder.name) / name for name in ("余额", "凭证")]
        for path in paths:
            path.write_bytes(b"synthetic")
        self.balance = paths[0]
        _, fingerprints = excel_source._snapshot(paths)
        self.source = excel_source.Preview(
            "合成公司", 2025,
            {"1401.01": ("合成项目低值易耗品 7890123", (987654,)),
             "1512": ("长期股权投资减值准备", ()), "1002": ("银行存款", ())},
            {"1401.01": [(3, "合成客户", ())]},
            {"1512": "长期股权投资减值准备", "1002": "银行存款"},
            ("敏感凭证",), (), fingerprints)
        self.request = suggestions.build_request(self.source)
        self.rows = [dict(code="1401", name="低值易耗品", direction="借", profit=False),
                     dict(code="1512", name="", direction="贷", profit=False)]

    def test_local_batch_does_not_modify_source_and_leaves_unknowns_blank(self):
        self.source.accounts.update({"1491.01": ("销售代理佣金", ()), "4003.02": ("投资性房地产收益", ()),
                                     "1122.01": ("销货款", ()), "1999.01": ("未知项目", ())})
        choices = suggestions.local_choices(self.source)
        self.assertEqual(choices["1401"], ("周转材料", "借", False))
        self.assertEqual(choices["1491"][0], "合同取得成本")
        self.assertEqual(choices["4003"], ("其他综合收益", "贷", False))
        self.assertEqual(choices["1122"][0], "应收账款")
        self.assertEqual(choices["1999"][0], "")
        self.assertEqual(self.source.suggestions()["1122"][0], "")

    def test_transport_sees_only_reviewed_generic_labels_and_gap_codes(self):
        def transport(path, body):
            self.assertEqual(path, "/chat/completions")
            self.assertEqual(json.loads(body["messages"][1]["content"]), self.request["context"])
            sent = json.dumps(body, ensure_ascii=False)
            for private in ("合成", "7890123", "987654", "敏感凭证", "1002", "1401.01", "银行存款"):
                self.assertNotIn(private, sent)
            return {"choices": [{"finish_reason": "stop", "message": {
                "content": json.dumps({"accounts": self.rows})}}]}

        client = DeepSeekClient("sk-test", transport=transport)
        result = suggestions.suggest(client, self.source, self.request)
        self.assertEqual(result["1401"][0], "低值易耗品")
        self.assertEqual(result["1512"][0], "长期股权投资减值准备")
        self.assertEqual(result["1002"][0], "银行存款")

    def test_invalid_batch_never_partially_applied(self):
        client = Mock()
        a, b = self.rows
        for rows in ([a], [a, a], [a, dict(b, name="替换")], [dict(a, name="库存现金"), b],
                     [dict(a, code="1002"), b], [dict(a, profit=1), b], [dict(a, amount=1), b]):
            client.paper_text.return_value = {"answer": json.dumps({"accounts": rows})}
            with self.subTest(rows=rows), self.assertRaises(AIError):
                suggestions.suggest(client, self.source, self.request)
        self.assertNotIn("1401", self.source.names)

    def test_changed_preview_or_source_never_sent(self):
        client = Mock()
        with self.assertRaises(AIError):
            suggestions.suggest(client, self.source, dict(self.request, question="替换"))
        self.balance.write_bytes(b"changed")
        with self.assertRaises(AIError):
            suggestions.suggest(client, self.source, self.request)
        client.paper_text.assert_not_called()
