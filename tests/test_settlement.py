import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

from minifms.config import CHINA
from minifms.finance import save_activity, sync_calendar
from minifms.settlement import save_snapshot, settlement_report, source_id, summarize, validate_snapshot, wallet_class
from minifms.settlement_sync import Scope, SettlementSync
from minifms.store import Store
from minifms.xhs_cdp import LoginRequired, cash_amount, wallet_label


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

    def test_service_labels_use_wallet_remark_aliases(self):
        services = ("赔付薯券", "小额打款", "运费宝")
        self.assertEqual(wallet_label("结算入账", "超期发货消费者赔付P999", services), "赔付薯券")
        self.assertEqual(wallet_label("结算入账", "商家打款补偿", services), "小额打款")
        self.assertEqual(wallet_label("结算入账", "订单结算", services), "结算入账")
        self.assertEqual(wallet_label("提现", "商家打款补偿", services), "提现")
        self.assertEqual(wallet_class({"kind": "退款", "label": "退款"}), "settlement")
        self.assertEqual(wallet_class({"kind": "提现", "label": "提现"}), "transfer")

    def test_scheduler_catches_up_and_monthly_result_takes_priority(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Local State").touch()
            store = Store(root / "book.sqlite3")
            data = snapshot()
            calls = []

            def collect(_profile, month, *, through=None):
                calls.append((month, through))
                if through:
                    return {**data, "month": month, "through": str(through), "statement": None,
                            "orders": [], "services": [], "wallet": [], "coverage": [0, 0, 0]}
                return data

            scope = Scope(56, data["shop"]["id"], root)
            at = datetime(2026, 8, 2, 6, tzinfo=CHINA)
            job = SettlementSync(store, scope, collect)
            job.queue("2026-07")
            job.run(at)
            self.assertEqual(calls, [("2026-07", None), ("2026-08", date(2026, 8, 1))])
            self.assertTrue(settlement_report(store, "2026-07")["check"]["verified"])
            recent = settlement_report(store, "2026-08")["check"]
            self.assertFalse(recent["verified"])
            self.assertEqual(recent["through"], "2026-08-01")
            SettlementSync(store, scope, collect).run(at)
            self.assertEqual(len(calls), 2)

    def test_scheduler_retries_and_keeps_other_shop_out_of_the_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Local State").touch()
            store = Store(root / "book.sqlite3")
            data = snapshot()
            calls = []

            def collect(_profile, month, *, through=None):
                calls.append((month, through))
                if len(calls) == 1:
                    raise LoginRequired("请重新登录")
                return data

            scope = Scope(56, source_id("different-shop"), root)
            job = SettlementSync(store, scope, collect)
            job.queue("2026-07")
            job.run(datetime(2026, 8, 2, 8, tzinfo=CHINA))
            self.assertTrue(job.status()["login_required"])
            job.run(datetime(2026, 8, 2, 8, 5, tzinfo=CHINA))
            self.assertEqual(len(calls), 1)
            job.run(datetime(2026, 8, 2, 8, 21, tzinfo=CHINA))
            self.assertEqual(len(calls), 2)
            self.assertIn("不同", job.status()["error"])
            self.assertIsNone(settlement_report(store)["check"])

    def test_manual_month_and_day_requests_share_a_persistent_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Local State").touch()
            store = Store(root / "book.sqlite3")
            data = snapshot()
            shop = data["shop"]["id"]
            scope = Scope(56, shop, root)
            calls = []

            def collect(_profile, month, *, through=None):
                calls.append(month)
                return data

            def dashboard(_store, _scope, _at, _stop, *, refresh):
                start, end = refresh
                days = [[f"2026-07-{day:02}", 0, 0, 0, True] for day in range(1, 32)]
                save_activity(_store, shop, "sales", start, end, days)
                save_activity(_store, shop, "withdrawn", start, end, [])
                return {"updated": ["sales", "wallet", "withdrawn"], "errors": []}

            worker = SettlementSync(store, scope, collect, dashboard_sync=dashboard)
            with ThreadPoolExecutor(max_workers=4) as threads:
                jobs = list(threads.map(lambda mode: worker.request(
                    mode, "2026-07-22" if mode == "day" else "2026-07", "测试"), ["day", "month", "day", "month"]))
            self.assertEqual(len({job["requested_at"] for job in jobs}), 1)
            self.assertEqual(len(store.activity()["rows"]), 1)
            restarted = SettlementSync(store, scope, collect, dashboard_sync=dashboard)
            restarted.run()
            self.assertEqual(calls, ["2026-07"])
            self.assertEqual(restarted.manual_jobs()[0]["state"], "done")
            calendar = sync_calendar(store, "2026-07", restarted.status())
            self.assertEqual(calendar["complete"], 31)
            self.assertTrue(calendar["month_verified"])

    def test_monthly_reconciliation_does_not_fill_daily_coverage(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "book.sqlite3")
            data = snapshot()
            save_snapshot(store, data, "测试")
            first, last = date(2026, 7, 1), date(2026, 7, 31)
            save_activity(store, data["shop"]["id"], "sales", first, last, [["2026-07-22", 0, 0, 0, True]])
            calendar = sync_calendar(store, "2026-07", {})
            self.assertTrue(calendar["month_verified"])
            self.assertEqual(calendar["complete"], 0)
            self.assertEqual(calendar["days"][21]["metrics"]["sales"]["state"], "done")
            self.assertEqual(calendar["days"][21]["metrics"]["withdrawn"]["state"], "missing")
