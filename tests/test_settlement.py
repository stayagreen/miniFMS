import json
import tempfile
import unittest
from pathlib import Path

from minifms.settlement import save_snapshot, settlement_report, source_id, summarize, validate_snapshot
from minifms.store import Store
from minifms.xhs_cdp import cash_amount


def snapshot():
    order = source_id("fixture-order")
    return {
        "month": "2026-07",
        "shop": {"id": source_id("fixture-shop"), "name": "示例店铺"},
        "coverage": [2, 1, 2],
        "sales": [2, 50_000, 25_000, 25_000],
        "statement": [9500, 9620, -120, 3],
        "orders": [
            [order, "2026-07-22 12:00:00", "退款", -10_000, 500, -9500],
            [order, "2026-07-22 12:00:00", "结算入账", 10_000, -500, 9500],
        ],
        "services": [[source_id("fee"), order, "2026-07-22 12:00:10", "运费宝", -120]],
        "wallet": [
            [source_id("wallet fee"), order, "2026-07-22 12:00:12", "结算入账", "运费宝", 0, 120, 880],
            [source_id("deposit"), "", "2026-07-21 12:00:00", "转入", "保证金", 1000, 0, 1000],
        ],
    }


class SettlementTest(unittest.TestCase):
    def test_booked_settlement_is_separate_from_sales_and_deposit(self):
        data = snapshot()
        validate_snapshot(data)
        result = summarize(data)
        self.assertTrue(result["verified"])
        self.assertEqual(result["actual"], -120)
        self.assertEqual(result["gap"], 0)
        self.assertEqual(result["sales"]["paid"], 50_000)
        self.assertEqual(result["transfers"], 1000)
        self.assertEqual((result["opening"], result["closing"]), (0, 880))
        self.assertEqual(result["service_links"], 1)

    def test_incomplete_or_changed_batch_cannot_replace_verified_cash(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "ledger.sqlite3")
            data = snapshot()
            save_snapshot(store, data, "测试 · CDP")
            data["wallet"][0][-1] = 881
            self.assertFalse(summarize(data)["verified"])
            with self.assertRaisesRegex(ValueError, "保留上次"):
                save_snapshot(store, data, "测试 · CDP")
            data["orders"].pop()
            with self.assertRaisesRegex(ValueError, "分页总数"):
                save_snapshot(store, data, "测试 · CDP")
            result = settlement_report(store)["check"]
            self.assertEqual(result["closing"], 880)
            self.assertEqual(len(store.activity()["rows"]), 1)

    def test_profit_requires_reviewed_costs_for_the_same_shop_and_month(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "ledger.sqlite3")
            data = snapshot()
            save_snapshot(store, data, "测试 · CDP")
            self.assertIsNone(settlement_report(store)["check"]["cash_profit"])
            inputs = Path(tmp) / "paid.json"
            inputs.write_text(json.dumps([{"shop": data["shop"]["id"], "month": "2026-07", "reviewed": True,
                                           "procurement_paid": 200, "operating_paid": 50}]), encoding="utf-8")
            result = settlement_report(store, cost_file=inputs, include_rows=False)["check"]
            self.assertEqual(result["cash_profit"], -370)
            self.assertNotIn("wallet", result)
            self.assertIsNone(settlement_report(store, "2026-08", cost_file=inputs)["check"])

    def test_cdp_amount_is_integer_cents_and_rejects_ambiguous_text(self):
        self.assertEqual(cash_amount("+¥1,234.56"), 123456)
        self.assertEqual(cash_amount("−¥17.20"), -1720)
        self.assertEqual(cash_amount("—"), 0)
        with self.assertRaises(ValueError):
            cash_amount("¥12.345")
