import tempfile
import unittest
from datetime import date
from pathlib import Path

from minifms.finance import finance_dates, finance_report, save_activity
from minifms.settlement import save_snapshot, source_id
from minifms.store import Store


class FinanceOverviewTests(unittest.TestCase):
    def test_ranges_use_completed_seven_days_and_allow_cross_month_dates(self):
        boundary = date(2026, 12, 2)
        self.assertEqual(finance_dates({}, boundary), (date(2026, 11, 25), date(2026, 12, 1)))
        self.assertEqual(finance_dates({"range": ["previous"]}, boundary), (date(2026, 11, 1), date(2026, 11, 30)))
        selection = {"range": ["custom"], "start": ["2026-11-30"], "end": ["2026-12-01"]}
        self.assertEqual(finance_dates(selection, boundary), (date(2026, 11, 30), date(2026, 12, 1)))

    def test_wallet_and_payout_use_own_dates_and_missing_days_stay_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "sample.sqlite3")
            shop = source_id("finance-shop")
            order = source_id("order")
            data = {
                "month": "2026-07", "shop": {"id": shop, "name": "示例店铺"}, "coverage": [1, 0, 2],
                "sales": [2, 10_000, 2200, 2200], "statement": [5300, 0, 5300, 1],
                "orders": [[order, "2026-07-15 13:00:00", "结算入账", 5500, -200, 5300]],
                "services": [],
                "wallet": [
                    [source_id("initiate"), "", "2026-07-15 14:00:00", "提现", "提现", 0, 1000, 4300],
                    [source_id("settle"), order, "2026-07-15 13:00:00", "结算入账", "结算入账", 5300, 0, 5300],
                ],
            }
            self.assertTrue(save_snapshot(store, data, "测试")["verified"])
            save_activity(store, shop, "sales", date(2026, 7, 1), date(2026, 7, 31),
                          [["2026-07-15", 5500, 2200, 1]])
            save_activity(store, shop, "withdrawn", date(2026, 7, 1), date(2026, 7, 31),
                          [{"occurred": "2026-07-16 09:00:00", "name": "提现成功", "amount": 1000}])
            report = finance_report(store, date(2026, 7, 15), date(2026, 7, 16), detail="withdrawn")
            self.assertEqual([row["withdrawn"] for row in report["days"]], [0, 1000])
            self.assertEqual([row["net"] for row in report["days"]], [5300, 0])
            self.assertEqual(report["balance"], 4300)
            self.assertIsNone(report["days"][1]["refunds"])
            self.assertEqual(report["metrics"]["refunds"]["missing"], 1)
            self.assertEqual(report["entries"][0]["occurred"], "2026-07-16 09:00:00")
            month = finance_report(store, date(2026, 7, 1), date(2026, 7, 31))
            self.assertEqual(month["metrics"]["sales"]["value"], 10_000)
            self.assertEqual(month["metrics"]["sales"]["missing"], 0)
