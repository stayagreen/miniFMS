import unittest
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from minifms.config import Qimen, Settings, Shop, now
from minifms.export import workbook_bytes
from minifms.qimen import QimenClient, SourceError, refund, sign
from minifms.store import Store
from minifms.sync import Sync


SHOP = Shop("shop", "样例店铺", 56)


class FixtureSource:
    fail_refunds = True

    def fetch(self, kind, shop, start, end):
        day = start[:10]
        if kind == "refunds" and self.fail_refunds:
            raise SourceError("测试权限错误")
        if day != self.day:
            return []
        time = start[:11] + "09:00:00"
        if kind == "orders":
            return [("9876543210987654321", time, (time, time, 70, 2, 129900, 5500),
                     [("1", "SKU-1", "=单品", "1", 129900)])]
        if kind == "bills":
            return [("B1", time, (time, "9876543210987654321", "", "", "1", "1", "货款", 129900, 5500))]
        return [("R1", time, ("9876543210987654321", 5, time, 9900))]


class AutomationTest(unittest.TestCase):
    def test_qimen_signature_and_pagination(self):
        self.assertEqual(sign({"foo": 1, "bar": 2, "foo_bar": 3, "foobar": 4}, "secret"),
                         "4B4AC0F2D69BA521FFDE55A2BBEE3025")
        client = QimenClient(Qimen("https://example.api.taobao.com/router/qm", "sid", "app", "secret", "target"))
        with patch.object(client, "call", side_effect=[{"trade_list": [{}] * 50, "total_count": "51"},
                                                       {"trade_list": [{"tid": "last"}]}]) as call:
            history = list(client.pages("orders", {"shop_no": "shop"}))
            self.assertEqual(len(history), 51)
            self.assertEqual(call.call_args[0][1]["page_no"], 1)
        with patch.object(client, "call", return_value={"trade_list": [], "total_count": "51"}):
            with self.assertRaises(SourceError):
                list(client.pages("orders", {}))

    def test_refund_uses_success_date(self):
        record = refund({"status": 5, "current_phase_timeout": "2026-11-01 10:00:00",
                         "refund_time": "2026-10-31 20:00:00", "modified": "2026-11-01 10:01:00",
                         "refund_no": "R", "tid": "T", "actual_refund_amount": "12.345"})
        self.assertEqual(record[2], ("T", 5, "2026-11-01 10:00:00", 1235))

    def test_retry_dedup_cost_matching_and_xlsx(self):
        yesterday = now().date() - timedelta(days=1)
        source = FixtureSource()
        source.day = str(yesterday)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            cost_file = root / "采购.xlsx"
            workbook = Workbook()
            workbook.active.append(["平台订单号", "采购金额", "采购运费"])
            workbook.active.append(["9876543210987654321", 350, 28])
            workbook.save(cost_file)
            store = Store(root / "data.sqlite3")
            sync = Sync(store, Settings(None, yesterday, 30, cost_file, "", {}, (SHOP,)), source)
            self.assertFalse(sync.run())
            self.assertIsNone(store.state("shop", "refunds")["through"])
            self.assertEqual(store.state("shop", "orders")["through"], str(yesterday))
            source.fail_refunds = False
            sync.run()
            sync.run()
            report = store.dashboard(yesterday, yesterday, "")
            m = report["metrics"]
            self.assertEqual((m["orders"], m["paid"], m["refund"], m["platform_net"], m["contribution"]),
                             (1, 129900, 9900, 124400, 76700))
            self.assertEqual(m["unmatched_bill"], 0)
            file = load_workbook(BytesIO(workbook_bytes(store, yesterday, yesterday, "")))
            self.assertEqual(file["每日汇总"]["C2"].value, 1299)
            self.assertEqual(file["商品明细"]["F2"].data_type, "s")
            self.assertTrue((root / "backups" / f"minifms-{now().date()}.sqlite3").exists())


if __name__ == "__main__":
    unittest.main()
