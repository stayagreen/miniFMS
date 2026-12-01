import sqlite3
import unittest
from contextlib import closing
from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from openpyxl import Workbook, load_workbook

from minifms.config import Settings
from minifms.expenses import HEADERS, classify, manual_expense
from minifms.export import expense_template, workbook_bytes
from minifms.store import Store
from minifms.sync import Sync


class ExpenseTest(unittest.TestCase):
    def test_autoclassification_leaves_ambiguous_records_for_review(self):
        self.assertEqual(classify("", "每月车间租金"), "厂房")
        self.assertEqual(classify("", "办公用品与广告费"), "待分类")
        self.assertEqual(classify("人员", "运营服务"), "人员")

    def test_manual_entry_migrates_old_ledger_and_supports_safe_retries(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "existing.sqlite3"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("""CREATE TABLE expenses (sheet_row INTEGER, number TEXT PRIMARY KEY, occurred TEXT,
                    category TEXT, source_category TEXT, description TEXT, payee TEXT, amount INTEGER, paid_on TEXT,
                    paid_amount INTEGER, voucher TEXT)""")
                db.execute("INSERT INTO expenses VALUES (2,'OLD','2025-11-05','办公','','文具','',1000,NULL,0,'')")
            store = Store(path)
            payload = {"id": str(uuid4()), "description": "生产人员工资", "occurred": "2025-11-06", "amount": "250.00"}
            self.assertTrue(store.save_manual_expense(*manual_expense(payload)))
            self.assertTrue(store.save_manual_expense(*manual_expense(payload)))
            paid = {**payload, "paid_on": "2025-11-07", "voucher": "薪资表01", "revision": 1}
            self.assertTrue(store.save_manual_expense(*manual_expense(paid)))
            self.assertTrue(store.save_manual_expense(*manual_expense(paid)))
            self.assertFalse(store.save_manual_expense(*manual_expense({**paid, "voucher": "过期修改"})))
            results = store.expenses(date(2025, 11, 1), date(2025, 11, 30))
            self.assertEqual([(row["origin"], row["category"], row["paid_amount"]) for row in results["rows"]],
                             [("manual", "人员", 25000), ("workbook", "办公", 0)])
            self.assertEqual(results["rows"][0]["voucher"], "薪资表01")

    def test_refresh_deduplicates_keeps_history_and_separates_months(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            file = root / "ledger.xlsx"
            store = Store(root / "db.sqlite3")
            sync = Sync(store, Settings(None, date(2025, 10, 1), 30, None, "", {}, expense_file=file))

            def save(*records):
                workbook = Workbook()
                workbook.active.append([labels[0] for labels in HEADERS.values()])
                for record in records:
                    workbook.active.append(tuple(record))
                workbook.save(file)

            rent = ("RENT1", "2025-10-31", "", "车间租金", "产业园", 12000, "2025-11-02", 10000, "R-1")
            wages = ("PAY1", "2025-11-05", "", "工资", "工资表", 40000, None, None, "")
            save(rent, rent, wages)
            sync.refresh_expenses()
            sync.refresh_expenses()
            october = store.expenses(date(2025, 10, 1), date(2025, 10, 31))
            november = store.expenses(date(2025, 11, 1), date(2025, 11, 30))
            self.assertEqual(october["totals"], dict(incurred=1_200_000, paid=0, unpaid=1_200_000, count=1,
                                                    missing_voucher=0, uncategorized=0))
            self.assertEqual((november["totals"]["incurred"], november["totals"]["paid"], len(november["rows"])),
                             (4_000_000, 1_000_000, 2))
            self.assertEqual(november["totals"]["missing_voucher"], 1)
            self.assertEqual(store.expenses(date(2025, 11, 1), date(2025, 11, 30), "人员")["rows"][0]["number"], "PAY1")

            save((*wages[:6], "2025-11-05", None, "W-1"))
            sync.refresh_expenses()
            november = store.expenses(date(2025, 11, 1), date(2025, 11, 30))
            self.assertEqual((november["totals"]["paid"], november["totals"]["missing_voucher"]), (5_000_000, 0))
            save(wages, (*wages[:5], 45000, *wages[6:]))
            sync.refresh_expenses()
            self.assertIn("同一记录编号", store.local("expense_error"))
            self.assertEqual(store.expense_totals(date(2025, 11, 1), date(2025, 11, 30)), november["totals"])

            report = load_workbook(BytesIO(workbook_bytes(store, date(2025, 11, 1), date(2025, 11, 30), "")))
            self.assertEqual(report["经营支出汇总"]["B3"].value, 50000)
            self.assertEqual(report["经营支出"].max_row, 3)

    def test_template_can_be_reused_as_source_workbook(self):
        template = load_workbook(BytesIO(expense_template()))
        self.assertEqual(tuple(cell.value for cell in template.active[1]), tuple(labels[0] for labels in HEADERS.values()))


if __name__ == "__main__":
    unittest.main()
