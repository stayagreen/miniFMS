import json
import unittest
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from openpyxl import load_workbook

from minifms.config import CHINA, Settings
from minifms.export import workbook_bytes
from minifms.store import Store
from minifms.tax import income_estimate, quarter_dates, sample_source, vat_estimate, workbench


DATE = datetime(2026, 12, 1, tzinfo=CHINA)


class TaxTest(unittest.TestCase):
    def test_vat_boundary_and_voluntary_tax_at_either_rate(self):
        def calculate(eligible_1, waived_1="0", waived_3="0", prepaid="0"):
            return vat_estimate(dict(eligible_1=eligible_1, waived_1=waived_1, waived_3=waived_3,
                                     prepaid=prepaid), 7, 2)

        self.assertEqual(calculate("299999.99")["vat"], 0)
        boundary = calculate("300000.00")
        self.assertEqual(boundary["vat"], 300_000)
        self.assertEqual(boundary["surcharges"], {"city": 10_500, "education": 0, "local_education": 0, "total": 10_500})
        above = calculate("310000")
        self.assertEqual(above["surcharges"]["total"], 18_600)
        self.assertEqual(calculate("150000", "1000", "1000")["vat"], 4_000)
        self.assertIsNone(calculate("310000", prepaid="1")["surcharges"])

    def test_income_cap_losses_and_prepayment(self):
        def calculate(taxable_ytd, other_relief_ytd="0", prepaid_ytd="0"):
            return income_estimate(dict(taxable_ytd=taxable_ytd, other_relief_ytd=other_relief_ytd, prepaid_ytd=prepaid_ytd))

        self.assertEqual(calculate("90000")["gross"], 750_000)
        above = calculate("2200000", "22000", "100000")
        self.assertEqual((above["gross"], above["relief"], above["due"]), (70_450_000, 30_725_000, 27_525_000))
        self.assertEqual(calculate("-12000", prepaid_ytd="500")["excess_prepaid"], 50_000)
        with self.assertRaises(ValueError):
            calculate("1000", other_relief_ytd="500")

    @patch("minifms.tax.now", return_value=DATE)
    def test_real_empty_and_partial_sources_and_demo_export(self, _now):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            store = Store(folder / "test.sqlite3")
            source = folder / "tax.json"
            settings = Settings(None, date(2026, 1, 1), 30, None, "", {}, tax_file=source)
            real = workbench(store, settings, 2026, 4)
            self.assertIsNone(real["total"])
            self.assertIsNone(real["vat"])
            self.assertFalse(real["platform_coverage"])

            start, end = quarter_dates(2026, 3)
            unclosed = sample_source(2026, 3, date(2026, 9, 20))
            source.write_text(json.dumps(unclosed), encoding="utf-8")
            self.assertIsNone(workbench(store, settings, 2026, 3)["income"])

            demo = workbench(store, settings, 2026, 3, demo=True)
            self.assertEqual(demo["total"], 882_200)
            self.assertTrue(demo["closed"])
            workbook = load_workbook(BytesIO(workbook_bytes(store, start, end, "", tax=demo)))
            self.assertEqual(workbook.sheetnames[:5], ["申报准备", "缺项检查", "增值税", "经营所得", "附加税费"])
            self.assertEqual(workbook["增值税"]["B2"].value, 370000)
            self.assertEqual(workbook["申报准备"]["B2"].value, "演示资料")


if __name__ == "__main__":
    unittest.main()
