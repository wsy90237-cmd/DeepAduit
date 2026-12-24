from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tb_autofill import ledger_chat


class ExcelChatReviewTests(unittest.TestCase):
    def test_hint_requires_explicit_adoption_and_classification(self):
        app = Mock()
        source = Mock(names={}, unmatched=())
        source.suggestions.return_value = {"1001": ("", "借", False), "8888": ("", "借", False)}
        source.root_hint.side_effect = lambda code: "库存现金" if code == "1001" else ""
        with patch.object(ledger_chat, "_ask") as ask, patch.object(ledger_chat, "_error") as error:
            ledger_chat._confirm_excel(app, source, "", None)
            self.assertIn("建议「库存现金」", ask.call_args.args[1])
            ask.call_args.args[3]("确认")
            error.assert_called_once()
            ask.call_args.args[3]("采用本组建议名")
            self.assertNotIn("采用本组建议名", ask.call_args.args[2])
            self.assertIn("8888", ask.call_args.args[1])
            ask.call_args.args[3]("8888 合成科目")
            self.assertIn("库存现金", ask.call_args.args[1])
            self.assertIn("合成科目", ask.call_args.args[1])
            app._async.assert_not_called()
            ask.call_args.args[3]("按建议继续")
            app._async.call_args.args[1]()
            source.confirm.assert_called_once_with({"1001": ("库存现金", "借", False), "8888": ("合成科目", "借", False)})

    def test_unlisted_entries_must_be_reviewed_before_exclusion(self):
        app = Mock()
        source = Mock(names={"1002": "银行存款"})
        source.suggestions.return_value = {"1002": ("银行存款", "借", False)}
        source.unmatched = [SimpleNamespace(code=code) for code in ["8888"] * 2 + ["7777.01"] * 3]
        with patch.object(ledger_chat, "_ask") as ask, patch.object(ledger_chat.excel_ui, "Review") as review:
            ledger_chat._confirm_excel(app, source, "", None)
            for text in ("5 条分录", "8888（2 条）", "7777.01（3 条）", "仅保留在差异清单", "不计入 TB 或抽凭"):
                self.assertIn(text, ask.call_args.args[1])
            ask.call_args.args[3]("确认导入")
            review.assert_not_called()
            ask.call_args.args[3]("查看差异")
            review.assert_called_once()
            app._async.assert_not_called()
