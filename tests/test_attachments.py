import json
import threading
import unittest
from datetime import date
from http.server import ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

from openpyxl import load_workbook

from minifms.__main__ import request_handler
from minifms.attachments import attachment_values
from minifms.config import Settings, now
from minifms.export import workbook_bytes
from minifms.store import Store
from minifms.sync import Sync


PHOTO = b"\x89PNG\r\n\x1a\nfixture"


class AttachmentTest(unittest.TestCase):
    def test_imported_and_mobile_expenses_keep_their_own_files(self):
        with TemporaryDirectory() as folder:
            store = Store(Path(folder) / "store.sqlite3")
            today = now().date()
            store.expense_snapshot([(2, "TEST-LABEL", str(today), "办公", "", "办公室用品", "", 12000, None, 0, "")], "test")
            before = store.expense_totals(today, today)
            upload = store.save_expense_attachment("TEST-LABEL", attachment_values("桌面凭证.png", "attachment", PHOTO))
            replay = store.save_expense_attachment("TEST-LABEL", attachment_values("重传.png", "attachment", PHOTO))
            self.assertEqual(upload, replay)
            self.assertEqual(upload["preview_type"], "image/png")
            self.assertIsNone(store.save_expense_attachment("missing", attachment_values("票据.pdf", "invoice", b"%PDF-1.7")))
            self.assertEqual(store.expense_attachment(upload["id"])["content"], PHOTO)
            self.assertEqual((before["missing_voucher"], store.expense_totals(today, today)["missing_voucher"]), (1, 0))
            workbook = load_workbook(BytesIO(workbook_bytes(store, today, today, "")), read_only=True)
            try:
                self.assertEqual(workbook["支出附件索引"]["B2"].value, "桌面凭证.png")
            finally:
                workbook.close()

    def test_phone_can_upload_only_with_its_receipt_and_desktop_downloads_original(self):
        with TemporaryDirectory() as folder:
            store = Store(Path(folder) / "store.sqlite3")
            settings = Settings(None, date(2025, 1, 1), 30, None, "", {})
            sync = Sync(store, settings)
            with (ThreadingHTTPServer(("127.0.0.1", 0), request_handler(store, settings, sync, True)) as desktop,
                  ThreadingHTTPServer(("127.0.0.1", 0), request_handler(store, settings, sync, True,
                                      mobile_host="127.0.0.1", mobile_token="fixture")) as phone):
                for server in (desktop, phone):
                    threading.Thread(target=server.serve_forever, daemon=True).start()
                try:
                    mobile = f"http://127.0.0.1:{phone.server_port}"
                    payload = json.dumps({"text": "今天买办公用品花了128元", "id": str(uuid4())}).encode()
                    headers = {"Authorization": "Bearer fixture", "Content-Type": "application/json"}
                    with urlopen(Request(mobile + "/api/mobile/expense", data=payload, headers=headers), timeout=4) as response:
                        receipt = json.load(response)
                    invoice = b"%PDF-1.7 test invoice"
                    query = urlencode({"expense": receipt["number"], "name": "电子发票.pdf", "kind": "invoice"})
                    upload = mobile + "/api/mobile/attachment?" + query
                    headers["Content-Type"] = "application/octet-stream"
                    with self.assertRaises(HTTPError) as denied:
                        urlopen(Request(upload, data=invoice, headers=headers), timeout=4)
                    self.assertEqual(denied.exception.code, 403)
                    denied.exception.close()
                    headers["X-Expense-Key"] = receipt["attachment_key"]
                    with urlopen(Request(upload, data=invoice, headers=headers), timeout=4) as response:
                        file = json.load(response)
                    self.assertEqual(file["kind"], "invoice")
                    path = "/api/expense-attachments/file?id=" + file["id"]
                    with self.assertRaises(HTTPError) as forbidden:
                        urlopen(Request(mobile + path, headers={"Authorization": "Bearer fixture"}), timeout=4)
                    self.assertEqual(forbidden.exception.code, 404)
                    forbidden.exception.close()
                    with urlopen(f"http://127.0.0.1:{desktop.server_port}" + path, timeout=4) as response:
                        self.assertEqual(response.read(), invoice)
                        self.assertIn("filename*=UTF-8''", response.headers["Content-Disposition"])
                        self.assertEqual(response.headers["Content-Type"], "application/octet-stream")
                finally:
                    desktop.shutdown()
                    phone.shutdown()
