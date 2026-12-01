import json
import threading
import unittest
from datetime import date
from http.server import ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, build_opener, urlopen

from minifms.__main__ import request_handler
from minifms.attachments import attachment_values
from minifms.config import DEFAULT_TAX_PORTAL, Settings, now
from minifms.expenses import manual_expense
from minifms.invoices import InvoiceError, InvoiceSource, NoRedirect, invoice_page, sync_invoices
from minifms.store import Store
from minifms.sync import Sync


class WorkbenchTest(unittest.TestCase):
    def test_workbook_edit_delete_and_restore_keep_files_and_audit_versions(self):
        with TemporaryDirectory() as directory:
            store = Store(Path(directory) / "ledger.sqlite3")
            today = now().date()
            workbook = (2, "Excel-17", str(today), "办公", "文具", "原摘要", "甲方", 1250, None, 0, "")
            store.expense_snapshot([workbook], "first")
            attachment = store.save_expense_attachment("Excel-17", attachment_values("票.pdf", "invoice", b"original"))
            edit = {"number": "Excel-17", "revision": 1, "occurred": str(today), "category": "办公",
                    "description": "更正摘要", "payee": "甲方", "amount": "18.50"}
            self.assertTrue(store.save_manual_expense(*manual_expense(edit), "张会计"))
            self.assertFalse(store.save_manual_expense(*manual_expense({**edit, "amount": "17.50"}), "过期会话"))
            store.expense_snapshot([(*workbook[:7], 9900, *workbook[8:])], "second")
            row = store.expenses(today, today)["rows"][0]
            self.assertEqual((row["amount"], row["source_category"], row["revision"], row["attachment_count"]), (1850, "文具", 2, 1))
            self.assertTrue(store.delete_expense(row["number"], row["revision"], "张会计"))
            self.assertEqual(store.expenses(today, today)["totals"]["incurred"], 0)
            self.assertIsNone(store.expense_attachment(attachment["id"]))
            activity = {item["action"]: item for item in store.activity()["rows"]}
            self.assertEqual(activity["edit"]["before"]["amount"], 1250)
            self.assertEqual(activity["edit"]["after"]["amount"], 1850)
            self.assertFalse(store.restore_activity(activity["delete"]["id"], 2, "复核人"))
            self.assertTrue(store.restore_activity(activity["delete"]["id"], 3, "复核人"))
            self.assertEqual(store.expense_attachment(attachment["id"])["content"], b"original")
            self.assertTrue(store.restore_activity(activity["edit"]["id"], 4, "复核人"))
            self.assertEqual(store.expense_totals(today, today)["incurred"], 1250)
            self.assertTrue(store.restore_activity(activity["upload"]["id"], 1, "复核人"))
            self.assertEqual(store.expense_attachments("Excel-17"), [])
            self.assertEqual(store.activity()["rows"][0]["actor"], "复核人")

    def test_named_mobile_link_and_desktop_invoice_redirect(self):
        with TemporaryDirectory() as directory:
            store = Store(Path(directory) / "db.sqlite3")
            settings = Settings(None, date(2025, 1, 1), 30, None, "", {})
            sync = Sync(store, settings)
            today = now().date()
            store.expense_snapshot([(2, "private-id", str(today), "办公", "", "文具", "敏感收款方", 300, None, 0, "")], "test")
            with (ThreadingHTTPServer(("127.0.0.1", 0), request_handler(store, settings, sync, True, desktop_user="会计")) as desktop,
                  ThreadingHTTPServer(("127.0.0.1", 0), request_handler(store, settings, sync, True, mobile_host="127.0.0.1",
                                      mobile_token="entry", mobile_accounts={"personal": "小陈"})) as mobile):
                for server in (desktop, mobile):
                    threading.Thread(target=server.serve_forever, daemon=True).start()
                try:
                    origin = f"http://127.0.0.1:{mobile.server_port}"
                    path = origin + "/api/mobile/overview"
                    for headers, code in (({}, 401), ({"Authorization": "Bearer entry"}, 403)):
                        with self.assertRaises(HTTPError) as denied:
                            urlopen(Request(path, headers=headers), timeout=4)
                        self.assertEqual(denied.exception.code, code)
                        denied.exception.close()
                    headers = {"Authorization": "Bearer personal", "Content-Type": "application/json"}
                    with urlopen(Request(path, headers=headers), timeout=4) as response:
                        record = json.load(response)["expenses"][0]
                    self.assertEqual(record["description"], "文具")
                    self.assertNotIn("payee", record)
                    with urlopen(Request(origin + "/api/mobile/activity", headers=headers,
                                         data=b'{"view":"overview"}'), timeout=4) as response:
                        self.assertTrue(json.load(response)["ok"])
                    with self.assertRaises(HTTPError) as redirect:
                        build_opener(NoRedirect()).open(f"http://127.0.0.1:{desktop.server_port}/open-invoicing", timeout=4)
                    self.assertEqual((redirect.exception.code, redirect.exception.headers["Location"]), (303, DEFAULT_TAX_PORTAL))
                    redirect.exception.close()
                    self.assertEqual([item["actor"] for item in store.activity()["rows"][:2]], ["会计", "手机 · 小陈"])
                finally:
                    desktop.shutdown()
                    mobile.shutdown()

    def test_invoice_cursor_persists_and_existing_invoice_receives_status_update(self):
        class Gateway:
            def __init__(self, replies):
                self.replies = iter(replies)
                self.requests = []

            def open(self, request, timeout):
                self.requests.append((parse_qs(urlsplit(request.full_url).query, keep_blank_values=True), request.headers))
                return BytesIO(json.dumps(next(self.replies)).encode())

        invoice = {"taxpayer": "T01", "number": "N01", "issued": "2025-11-05", "buyer": "企业甲", "kind": "数电普票",
                   "status": "正常", "total": 12800, "tax": 128}
        with TemporaryDirectory() as directory:
            store = Store(Path(directory) / "db.sqlite3")
            start = date(2025, 11, 1)
            end = date(2025, 11, 30)
            source = InvoiceSource("https://example.test/authorized-invoices", start, "secret")
            gateway = Gateway([
                {"invoices": [invoice], "next_cursor": "p1", "has_more": True},
                {"invoices": [{**invoice, "tax": "错误"}], "next_cursor": "p2", "has_more": False},
                {"invoices": [{**invoice, "status": "已红冲"}], "next_cursor": "p2", "has_more": False},
                {"invoices": [], "next_cursor": "p2", "has_more": False},
            ])
            source.opener = gateway
            self.assertTrue(sync_invoices(store, source))
            self.assertTrue(invoice_page(store, source, start, end, 0)["syncing"])
            with self.assertRaises(InvoiceError):
                sync_invoices(store, source)
            self.assertFalse(sync_invoices(store, source))
            self.assertFalse(sync_invoices(store, source))
            page = invoice_page(store, source, start, end, 0)
            self.assertEqual((len(page["rows"]), page["rows"][0]["status"]), (1, "已红冲"))
            self.assertEqual([query["cursor"][0] for query, _ in gateway.requests], ["", "p1", "p1", "p2"])
            self.assertEqual(gateway.requests[0][1]["Authorization"], "Bearer secret")
