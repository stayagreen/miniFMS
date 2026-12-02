import tempfile
import unittest
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from minifms.config import now
from minifms.settlement_sync import Scope
from minifms.store import Store
from minifms.taobao import migrate_refund_snapshots, reconcile_month, reconciliation_report, report, save_feed, save_refund_cases
from minifms.taobao_cdp import (cash_reference, completed_exchange_without_refund, daily_expense_entries,
                                deposit_entries, expense_details_csv, expense_through, goods_entries, supplemental_ranges)
from minifms.taobao_sync import TaobaoSync, calendar


class TaobaoTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name) / "db.sqlite3")
        self.scope = Scope(1, "", Path(directory.name) / "taobao")
        self.at = now()
        self.day = self.at.date() - timedelta(days=1)

    def test_sources_remain_independent_and_retries_are_idempotent(self):
        shop = {"id": "store-a", "name": "测试淘宝店", "platform": 1}
        entry = dict(occurred=str(self.day), name="交易收款", amount=1000, reference="flow", order="order")

        def collect(_profile, first, last, _expected, _stop, save, issue):
            sale = dict(entry, name="订单实收", amount=1200, reference="order")
            save(shop, [("net", first, last, [entry], True), ("sales", first, last, [sale], False)],
                 3000, [dict(entry, income=1000, expense=0)])
            issue("refunds", "源不可用")

        worker = TaobaoSync(self.store, self.scope, collector=collect)
        for _ in range(2):
            self.assertEqual(worker.fetch(self.at, self.day, self.day)["state"], "partial")
        view = report(self.store, self.day, self.day, "net")
        self.assertIsNone(view["metrics"]["net"]["value"])
        self.assertIsNone(view["metrics"]["refunds"]["value"])
        self.assertEqual(report(self.store, self.day, self.day, "sales")["entries"][0]["chain"],
                         {"sales": 1200, "aggregate_net": 1000})
        self.assertEqual(view["current_balance"], 3000)

    def test_goods_net_uses_billed_refunds_once_and_leaves_missing_days_open(self):
        stamp = self.at.isoformat()
        day = str(self.day)
        result = goods_entries(day, [("交易货款", day, "100.00", "12.00")],
                               "收入金额合计（元）：¥ 100.00\n退款金额合计（元）：¥ 12.00")
        with self.store.connect() as db:
            self.store.note(db, "taobao:identity", '{"id":"s","name":"测试淘宝店","platform":1}')
            save_feed(db, "s", "goods", self.day, self.day, result, stamp)
            refund = dict(occurred=day, reference="after", amount=4000)
            save_refund_cases(db, "s", [refund], stamp)
        view = report(self.store, self.day - timedelta(days=1), self.day, "net")
        self.assertEqual(view["metrics"]["net"]["value"], 8800)
        self.assertEqual(view["metrics"]["net"]["missing"], 1)
        self.assertEqual(view["metrics"]["refunds"]["value"], 4000)
        self.assertEqual(view["entries"][0]["refund"], 1200)
        with self.assertRaisesRegex(ValueError, "日期"):
            goods_entries(day, [("交易货款", "2026-01-01", "100.00", "12.00")],
                          "收入金额合计（元）：¥ 100.00\n退款金额合计（元）：¥ 12.00")

    def test_partial_refunds_and_cash_postings_stay_separate(self):
        stamp = self.at.isoformat()
        entry = dict(occurred=str(self.day), reference="refund", amount=800)
        first = self.day - timedelta(days=1)
        with self.store.connect() as db:
            self.store.note(db, "taobao:identity", '{"id":"s","name":"测试淘宝店","platform":1}')
            save_refund_cases(db, "s", [dict(entry, occurred=str(first))], stamp)
            save_feed(db, "s", "refund_coverage", first, self.day, [], stamp, 2)
            save_feed(db, "s", "refund_cash", first, self.day, [entry], stamp)
        view = report(self.store, first, self.day)["metrics"]["refunds"]
        self.assertEqual((view["value"], view["posted_value"], view["missing"]), (800, 800, 1))
        view = report(self.store, self.day, self.day)["metrics"]["refunds"]
        self.assertEqual((view["value"], view["posted_value"]), (None, 800))

    def test_explicit_empty_zero_statement_is_synced(self):
        day = str(self.day)
        totals = "收入金额合计（元）：¥ 0.00\n退款金额合计（元）：¥ 0.00"
        self.assertIsNone(goods_entries(day, [], totals))
        records = goods_entries(day, [], totals, empty=True)
        self.assertEqual(records, [])
        with self.store.connect() as db:
            self.store.note(db, "taobao:identity", '{"id":"s","name":"测试淘宝店","platform":1}')
            save_feed(db, "s", "goods", self.day, self.day, records, self.at.isoformat())
        result = report(self.store, self.day, self.day)
        self.assertEqual(result["metrics"]["net"]["value"], 0)
        self.assertEqual(result["metrics"]["net"]["missing"], 0)

    def test_exchange_only_can_be_excluded_from_refunds(self):
        address = urlsplit("https://qn.taobao.com/home.htm/trade-platform/refund-list/detail?type=6")
        exchange = "换货完成时间：2026-11-12 15:00:00"
        self.assertTrue(completed_exchange_without_refund(address, exchange))
        self.assertFalse(completed_exchange_without_refund(address, exchange + "\n实际退款金额：6.00 元"))
        self.assertFalse(completed_exchange_without_refund(address, "退款成功时间：2026-11-12 15:00:00"))

    def test_monthly_comparison_needs_complete_days_and_correct_gross_amounts(self):
        first, last = date(2026, 4, 1), date(2026, 4, 30)
        totals = {"count": 1, "income": 1000, "expense": 100, "closing": 900}
        self.assertEqual(reconcile_month(self.store, "s", "2026-04", totals, self.at.date())["state"], "missing")
        movement = dict(occurred=str(last), reference="test", amount=900, income=1000, expense=100)
        with self.store.connect() as db:
            save_feed(db, "s", "movements", first, last, [movement], "2026-05-11T08:00:00+08:00")
        self.assertEqual(reconcile_month(self.store, "s", "2026-04", totals, self.at.date())["state"], "balance_pending")
        totals["opening"] = 0
        self.assertEqual(reconcile_month(self.store, "s", "2026-04", totals, self.at.date())["state"], "matched")
        self.assertEqual(reconcile_month(self.store, "s", "2026-04", dict(totals, expense=90), self.at.date())["state"], "mismatch")
        wrong_balance = reconcile_month(self.store, "s", "2026-04", dict(totals, closing=800), self.at.date())
        self.assertEqual((wrong_balance["state"], wrong_balance["balance_gap"]), ("mismatch", 100))

    def test_identical_cash_lines_get_distinct_references_stable_on_retry(self):
        entry = ("same-flow", "2026-04-30T20:12:10", "", "扣款", 0, 100, "服务费")
        first_run, retry = Counter(), Counter()
        refs = [cash_reference(first_run, *entry) for _ in range(2)]
        self.assertEqual(len(set(refs)), 2)
        self.assertEqual(refs, [cash_reference(retry, *entry) for _ in range(2)])

    def test_bill_refund_is_a_clue_until_success_details_are_verified(self):
        day = date(2026, 4, 1)
        stamp = "2026-04-13T08:00:00+08:00"
        clue = dict(occurred=str(day), amount=1200, reference="case", order_label="123456")
        with self.store.connect() as db:
            self.store.note(db, "taobao:identity", '{"id":"s","platform":1}')
            save_feed(db, "s", "refund_clues", day, day, [clue], stamp)
        self.assertEqual(reconciliation_report(self.store, "2026-04")["refund_clues"], [clue])
        self.assertIsNone(report(self.store, day, day)["metrics"]["refunds"]["value"])
        actual = day - timedelta(days=1)
        with self.store.connect() as db:
            save_refund_cases(db, "s", [dict(clue, occurred=str(actual))], stamp)
        self.assertEqual(reconciliation_report(self.store, "2026-04")["refund_clue_count"], 0)
        self.assertEqual(report(self.store, actual, day)["metrics"]["refunds"]["value"], 1200)

    def test_verified_rescan_can_remove_and_move_refunds(self):
        first = date(2026, 11, 20)
        following = first + timedelta(days=1)
        entry = dict(occurred=str(first), reference="verified", amount=800)
        found = dict(occurred=str(first), reference="new", amount=300)
        with self.store.connect() as db:
            self.store.note(db, "taobao:identity", '{"id":"s","name":"测试淘宝店","platform":1}')
            save_refund_cases(db, "s", [entry, found], "2026-11-20T09:00:00+08:00")
            stamp = "2026-11-21T16:00:00Z"
            save_refund_cases(db, "s", [dict(entry, occurred=str(following))], stamp, [str(first)])
            save_feed(db, "s", "refund_coverage", first, first, [], stamp)
        result = report(self.store, first, following, "refunds")
        self.assertEqual([day["refunds"] for day in result["days"]], [0, 800])

    def test_legacy_empty_snapshot_does_not_mask_next_day_cash(self):
        with self.store.connect() as db:
            self.store.note(db, "taobao:identity", '{"id":"s","platform":1}')
            db.execute("DELETE FROM local_state WHERE name IN ('taobao:refund_snapshots:v2','taobao:refund_cash:v1')")
            save_feed(db, "s", "refunds", self.day, self.day, [], self.at.isoformat(), 2)
            entry = dict(occurred=str(self.day), reference="cash", name="交易退款(售后)", amount=-800)
            save_feed(db, "s", "movements", self.day, self.day, [entry], self.at.isoformat())
            migrate_refund_snapshots(db)
        metric = report(self.store, self.day, self.day)["metrics"]["refunds"]
        self.assertEqual((metric["value"], metric["posted_value"]), (None, 800))

    def test_expense_unknown_retries_but_confirmed_empty_is_preserved(self):
        waiting = reconcile_month(self.store, "s", "2026-04", None, date(2026, 5, 8))
        self.assertEqual((waiting["expense_state"], waiting["expense_next_check"]), ("pending", "2026-05-09"))
        zero = reconcile_month(self.store, "s", "2026-04", None, date(2026, 5, 9), expenses=[])
        self.assertEqual((zero["expense_state"], zero["expense_next_check"]), ("empty", None))
        cached = reconcile_month(self.store, "s", "2026-04", None, date(2026, 5, 10), read_expenses=False)
        self.assertEqual(cached["expense_state"], "empty")

    def test_expense_details_require_matching_month_category_and_totals(self):
        headers = "账期,业务大类,扣费金额,退款金额(元),支付渠道商户订单号,收/付渠道描述\n"
        raw = (headers + "20261031\t,基础软件服务费,12.30\t,0,A123\t,支付宝\t\n").encode("gb18030")
        group = dict(name="基础软件服务费", charge=1230, refund=0)
        rows = expense_details_csv(raw, "2026-10", group)
        self.assertEqual((rows[0]["amount"], rows[0]["bill_day"], rows[0]["other_account"]), (1230, "2026-10-31", True))
        self.assertTrue(rows[0]["merchant_ref"])
        self.assertEqual(rows[0]["payment_ref"], "")
        with self.assertRaisesRegex(ValueError, "合计"):
            expense_details_csv(raw, "2026-10", dict(group, charge=1200))
        new_header = "账期,业务大类,扣费金额(元),退款金额(元),交易主订单号,收/付渠道描述\n"
        new_raw = (new_header + "20261031,淘金币软件服务费,12.30,0.74,123456789012345,聚合结算账户渠道\n").encode()
        new_group = dict(name="淘金币软件服务费", charge=1230, refund=74)
        new_rows = expense_details_csv(new_raw, "2026-10", new_group)
        self.assertEqual([(r["direction"], r["amount"]) for r in new_rows], [("charge", 1230), ("refund", 74)])
        self.assertTrue(new_rows[0]["order"])

    def test_daily_expenses_validate_period_totals_and_publication_time(self):
        first, last = date(2026, 11, 1), date(2026, 11, 30)
        totals = [("基础软件服务费", "CNY", "4.57", "0.10")]
        rows = [("20261103", "基础软件服务费", "CNY", "4.57", "0.10")]
        data = daily_expense_entries(first, last, totals, rows, 457)
        self.assertEqual((data[0]["amount"], data[0]["charge"], data[0]["refund"]), (447, 457, 10))
        with self.assertRaisesRegex(ValueError, "金额不一致"):
            daily_expense_entries(first, last, totals, rows[:-1], 457)
        self.assertEqual(expense_through(datetime.fromisoformat("2026-12-01T13:00:00+08:00")), date(2026, 11, 29))
        self.assertEqual(expense_through(datetime.fromisoformat("2026-12-02T11:00:00+08:00")), date(2026, 12, 1))
        self.assertEqual(expense_through(datetime.fromisoformat("2026-12-04T10:59:00+08:00")), date(2026, 12, 2))
        first, last = date(2026, 11, 25), date(2026, 12, 1)
        self.assertEqual(list(supplemental_ranges("expense_daily_general", first, last)),
                         [(first, date(2026, 11, 30)), (last, last)])

    def test_deposit_recharge_compensation_and_refund_stay_distinct(self):
        day = date(2026, 11, 14)
        order = "订单编号：1234567890123456"
        rows = [("2026-11-14 15:00:00", "交易售后", "出账", "5.00", "21.00", "CNY", "保证金退款", order),
                ("2026-11-14 14:00:00", "交易赔付/缺货", "出账", "4.00", "26.00", "CNY", "保证金扣款", order),
                ("2026-11-14 13:00:00", "交易售后", "充值", "30.00", "30.00", "CNY", "退款锁定", order)]
        records = deposit_entries(day, day, rows, 3)
        with self.assertRaisesRegex(ValueError, "余额不连续"):
            deposit_entries(day, day, rows[::2], 2)
        with self.store.connect() as db:
            self.store.note(db, "taobao:identity", '{"id":"s","platform":1}')
            stamp = "2026-11-15T12:00:00+08:00"
            save_feed(db, "s", "deposit", day, day, records, stamp)
            save_refund_cases(db, "s", [dict(occurred=str(day), reference="case", amount=500, order=records[0]["order"])], stamp)
        view = reconciliation_report(self.store, "2026-11")["deposit"]
        self.assertEqual((view["compensation"], view["refunds"], view["recharge"], view["matched_refunds"]), (400, 500, 3000, 500))
        self.assertEqual(report(self.store, day, day)["metrics"]["refunds"]["value"], 500)

    def test_fee_matching_crosses_month_with_unique_id_and_keeps_other_account_pending(self):
        category = "基础软件服务费"
        bill = [dict(name=category, charge=2600, refund=0)]
        account_row = dict(direction="charge", merchant_ref="shared", amount=1300, reference="bill-a",
                           channel="聚合结算账户渠道", bill_day="2026-04-30")
        other = dict(account_row, reference="bill-b", merchant_ref="other", other_account=True, channel="支付宝")
        posting = date(2026, 5, 1)
        movement = dict(occurred="2026-05-01T10:00:00", name="扣款", amount=-1300, income=0, expense=1300,
                        classification="settlement", reference="movement", merchant_ref="shared")
        with self.store.connect() as db:
            self.store.note(db, "taobao:identity", '{"id":"s","platform":1}')
            save_feed(db, "s", "movements", posting, posting, [movement, dict(movement, reference="movement-other", merchant_ref="other")],
                      "2026-05-03T08:00:00+08:00")
        reconcile_month(self.store, "s", "2026-04", None, self.at.date(), expenses=bill,
                        expense_details={category: [account_row, other]})
        view = reconciliation_report(self.store, "2026-04", fee_category=category)["fees"]
        self.assertEqual((view["matched_charge"], view["pending_charge"]), (1300, 1300))
        self.assertEqual([entry["posted_at"] for entry in view["entries"]], ["2026-05-01T10:00:00", None])

    def test_order_fee_matching_requires_one_matching_fee_type_and_posting_day(self):
        category = "基础软件服务费"
        day = date(2026, 4, 30)
        bill = [dict(name=category, charge=1300, refund=0)]
        entry = dict(direction="charge", amount=1300, channel="聚合结算账户渠道", order="order-a", bill_day=str(day))
        row = dict(occurred="2026-04-30T22:00:00", name="扣款", amount=-1300, income=0, expense=1300,
                   classification="settlement", order="order-a", description=category, reference="cash-a")
        with self.store.connect() as db:
            self.store.note(db, "taobao:identity", '{"id":"s","platform":1}')
            save_feed(db, "s", "movements", day, day, [row, dict(row, reference="cash-b", description="未核实扣款")],
                      "2026-05-02T08:00:00+08:00")
        reconcile_month(self.store, "s", "2026-04", None, self.at.date(), expenses=bill,
                        expense_details={category: [entry]})
        view = reconciliation_report(self.store, "2026-04", fee_category=category)["fees"]
        self.assertEqual((view["matched_charge"], view["pending_charge"]), (1300, 0))
        with self.store.connect() as db:
            save_feed(db, "s", "movements", day, day, [row, dict(row, reference="cash-b")], "2026-05-03T08:00:00+08:00")
        self.assertEqual(reconciliation_report(self.store, "2026-04")["fees"]["matched_charge"], 0)

    def test_manual_old_month_checks_statements_without_daily_cash(self):
        with self.store.connect() as db:
            self.store.note(db, "taobao:identity", '{"id":"s","platform":1}')
        calls = []

        def collect(_profile, _first, _last, _expected, _stop, _save, issue):
            issue("refunds", "已过逐笔可查期限")

        def statement(_profile, shop, month):
            calls.append((shop, month))
            return {"statement": {"count": 2, "income": 200, "expense": 50, "closing": 150}, "expenses": []}

        worker = TaobaoSync(self.store, self.scope, collector=collect, statement=statement)
        job = dict(key="history", target="2026-04", mode="month")
        worker.run_job(self.at, job)
        self.assertEqual(calls, [("s", "2026-04")])
        self.assertEqual(job["month_check"], "missing")
        view = reconciliation_report(self.store, "2026-04")
        self.assertEqual((view["expense_state"], view["statement"]["closing"]), ("empty", 150))

    def test_calendar_displays_multiple_issues_on_a_single_day(self):
        at = str(self.at.date())
        problems = {kind: {"start": at, "end": at, "message": kind + "失败"} for kind in ("sales", "net")}
        day = calendar(self.store, at[:7], {"issues": problems})["days"][-1]
        for kind in problems:
            self.assertEqual(day["metrics"][kind], {"state": "error", "message": kind + "失败"})
