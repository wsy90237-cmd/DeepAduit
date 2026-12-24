import json
import unittest
from unittest.mock import Mock, patch

from tb_autofill import excel_source, excel_suggestions as suggestions


class ExcelDecisionTests(unittest.TestCase):
    def setUp(self):
        labels = {
            "1122.01": "销货款", "1401.01": "办公用品", "1401.02": "工程用低值易耗品",
            "1491.01": "自销团队佣金", "1491.02": "销售代理佣金", "4003.01": "投资性房地产收益",
            "1512": "长期股权投资减值准备", "1602.01": "合成项目", "1999.01": "未知",
            "2202": "银行存款",
        }
        self.source = excel_source.Preview(
            "合成公司", 2025, {code: (label, ()) for code, label in labels.items()}, {},
            {code: labels[code] for code in ("1512", "2202")}, (), (), ((), ()))

    def test_only_ambiguous_unknown_and_conflicting_codes_need_decisions(self):
        choices = suggestions.local_choices(self.source)
        self.assertEqual(choices["1401"], ("周转材料", "借", False))
        self.assertEqual(choices["1491"], ("合同取得成本", "借", False))
        self.assertEqual(choices["4003"], ("其他综合收益", "贷", False))
        self.assertEqual(choices["1512"], ("长期股权投资减值准备", "贷", False))
        self.assertEqual(choices["1602"], ("累计折旧", "贷", False))
        self.assertEqual(suggestions.decisions(self.source, choices), ["1401", "1999", "2202"])

    @patch.object(suggestions, "valid_fingerprint", return_value=True)
    def test_empty_model_names_keep_local_choices_and_model_cannot_change_side_or_class(self, _):
        request = suggestions.build_request(self.source)
        rows = [dict(code=item["code"], name="低值易耗品" if item["code"] == "1401" else "",
                     direction="借" if item["direction"] == "贷" else "贷", profit=True)
                for item in request["context"]["accounts"]]
        client = Mock()
        client.paper_text.return_value = {"answer": json.dumps({"accounts": rows})}
        expected = suggestions.local_choices(self.source)
        expected["1401"] = ("低值易耗品", "借", False)
        self.assertEqual(suggestions.suggest(client, self.source, request), expected)

    def test_missing_reserve_name_with_matching_detail_is_credit(self):
        self.source.accounts["1512.01"] = self.source.accounts.pop("1512")
        del self.source.names["1512"]
        self.assertEqual(suggestions.local_choices(self.source)["1512"], ("长期股权投资减值准备", "贷", False))
