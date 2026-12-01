import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from minifms.store import Store
from minifms.voice import OpenCode, book_spoken_expense, evidence


class VoiceTest(unittest.TestCase):
    def test_explicit_expense_and_ambiguous_inputs(self):
        today = date(2026, 12, 1)
        result, problem = evidence("昨天买了办公用品，花了三百五十元", today)
        self.assertFalse(problem)
        self.assertEqual(result, {"description": "办公用品", "amount": "350.00", "occurred": "2026-11-30", "paid_on": "2026-11-30"})
        for sentence in ("工资500元，租金600元", "上周买了笔120元", "收到退款128元", "支出-500元", "办公用品三块五", "花了128元"):
            with self.subTest(sentence=sentence):
                self.assertIsNone(evidence(sentence, today)[0])

    def test_ai_enrichment_does_not_override_money_and_retry_does_not_duplicate(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "voice.sqlite3")
            assistant = Mock()
            assistant.analyze.return_value = {"review": False, "category": "办公", "amount": "50000", "payee": "未出现的收款方"}
            message = {"id": str(uuid4()), "text": "今天买办公用品花了128元"}
            saved = book_spoken_expense(store, assistant, message)
            self.assertEqual((saved["state"], saved["engine"], saved["amount"], saved["paid_amount"]), ("saved", "OpenCode", 12800, 12800))
            self.assertEqual(book_spoken_expense(store, assistant, message)["number"], saved["number"])
            self.assertEqual(assistant.analyze.call_count, 1)
            with store.connect() as db:
                self.assertEqual(db.execute("SELECT COUNT(*), MAX(payee) FROM expenses").fetchone()[:], (1, ""))
            assistant.analyze.return_value = {"review": True}
            self.assertEqual(book_spoken_expense(store, assistant, {**message, "id": str(uuid4())})["state"], "review")

    def test_opencode_transport_creates_denied_tool_session_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as folder:
            client = OpenCode("http://127.0.0.1:4096", Path(folder), "provider/model")
            result = {"parts": [{"type": "text", "text": '{"review":false,"category":"办公"}'}]}
            with patch.object(client, "_request", side_effect=[{"id": "ses_test"}, result, True]) as request:
                self.assertEqual(client.analyze("办公用品128元", {"amount": "128.00"})["category"], "办公")
            self.assertEqual(request.call_args_list[0].args[2]["permission"][0]["action"], "deny")
            self.assertEqual(request.call_args_list[1].args[2]["model"], {"providerID": "provider", "modelID": "model"})
            self.assertEqual(request.call_args_list[2].args[:2], ("DELETE", "/session/ses_test"))
