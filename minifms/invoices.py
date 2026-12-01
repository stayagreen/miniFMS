"""Read-only synchronization from an authorized invoice gateway."""

import json
from datetime import date
from hashlib import sha256
from urllib.error import URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .config import now


SCHEMA = """
CREATE TABLE IF NOT EXISTS issued_invoices (
    feed TEXT NOT NULL, taxpayer TEXT NOT NULL, number TEXT NOT NULL, issued TEXT NOT NULL, buyer TEXT NOT NULL,
    kind TEXT NOT NULL, status TEXT NOT NULL, total INTEGER NOT NULL, tax INTEGER NOT NULL,
    PRIMARY KEY (feed, taxpayer, number)
);
CREATE INDEX IF NOT EXISTS invoices_issued ON issued_invoices(feed, issued DESC);
"""


class InvoiceError(ValueError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class InvoiceSource:
    def __init__(self, endpoint, first_day, token, account=""):
        url = urlsplit(endpoint)
        if url.scheme != "https" or not url.hostname or url.username is not None or url.query or url.fragment:
            raise InvoiceError("发票数据接口须为授权服务商提供的 HTTPS 地址")
        self.endpoint, self.first_day, self.token = endpoint, first_day, token
        scope = f"account:{account}" if account else "token:" + sha256(token.encode()).hexdigest()
        self.key = sha256(f"{endpoint}\n{first_day}\n{scope}".encode()).hexdigest()
        self.opener = build_opener(NoRedirect())

    def fetch(self, cursor):
        query = urlencode({"from": str(self.first_day), "cursor": cursor, "limit": 200})
        request = Request(f"{self.endpoint}?{query}", headers={"Accept": "application/json", "Authorization": f"Bearer {self.token}"})
        try:
            with self.opener.open(request, timeout=20) as response:
                content = response.read(2_000_001)
        except (URLError, OSError) as error:
            raise InvoiceError("发票接口暂时无法读取，请检查授权和连接") from error
        try:
            if len(content) > 2_000_000:
                raise ValueError
            payload = json.loads(content)
            invoices, next_cursor, more = payload["invoices"], payload["next_cursor"], payload["has_more"]
            if (not isinstance(invoices, list) or len(invoices) > 200 or not isinstance(next_cursor, str)
                    or len(next_cursor) > 2000 or type(more) is not bool or (not next_cursor and (invoices or cursor))
                    or (next_cursor == cursor and (more or invoices))):
                raise ValueError
            return [invoice_row(item) for item in invoices], next_cursor, more
        except (KeyError, TypeError, ValueError) as error:
            raise InvoiceError("授权接口返回的发票格式或分页位置不正确") from error


def invoice_row(item):
    values = [item[key] for key in ("taxpayer", "number", "issued", "buyer", "kind", "status", "total", "tax")]
    if any(not isinstance(value, str) or len(value) > 300 for value in values[:6]):
        raise ValueError
    taxpayer, number, issued, _, kind, status, total, tax = values
    if (not all(value.strip() for value in (taxpayer, number, kind, status))
            or date.fromisoformat(issued).isoformat() != issued
            or any(type(value) is not int or abs(value) > 10**15 for value in (total, tax))):
        raise ValueError
    return tuple(values)


def sync_invoices(store, source):
    cursor_name = f"invoice_cursor:{source.key}"
    cursor = store.local(cursor_name)
    invoices, next_cursor, more = source.fetch(cursor)
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        saved = db.execute("SELECT value FROM local_state WHERE name=?", (cursor_name,)).fetchone()
        if (saved[0] if saved else "") != cursor:
            return True
        db.executemany("""INSERT INTO issued_invoices(feed,taxpayer,number,issued,buyer,kind,status,total,tax)
            VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(feed,taxpayer,number) DO UPDATE SET issued=excluded.issued,
            buyer=excluded.buyer,kind=excluded.kind,status=excluded.status,total=excluded.total,tax=excluded.tax""",
                       ((source.key, *item) for item in invoices))
        store.note(db, cursor_name, next_cursor)
        store.note(db, f"invoice_at:{source.key}", now().isoformat(timespec="seconds"))
        store.note(db, f"invoice_error:{source.key}", "")
        store.note(db, f"invoice_more:{source.key}", "1" if more else "")
        if invoices:
            store.audit(db, "系统 · 发票授权同步", "sync", "invoice", "", f"同步 {len(invoices)} 张已开发票")
    return more


def invoice_page(store, source, start, end, offset):
    if not source:
        return {"configured": False, "rows": [], "more": False}
    with store.connect() as db:
        db.execute("BEGIN")
        state = dict(db.execute("SELECT name, value FROM local_state WHERE name IN (?, ?, ?)",
                                tuple(f"invoice_{field}:{source.key}" for field in ("at", "error", "more"))))
        condition = "FROM issued_invoices WHERE feed=? AND issued BETWEEN ? AND ?"
        parameters = (source.key, str(start), str(end))
        totals = dict(db.execute("SELECT COUNT(*) AS count, COALESCE(SUM(total),0) AS total " + condition, parameters).fetchone())
        records = db.execute("SELECT taxpayer, number, issued, buyer, kind, status, total, tax " + condition
                             + " ORDER BY issued DESC,taxpayer,number LIMIT 51 OFFSET ?", (*parameters, offset)).fetchall()
    return {"configured": True, "rows": [dict(row) for row in records[:50]], "more": len(records) > 50, "totals": totals,
            "at": state.get(f"invoice_at:{source.key}"), "error": state.get(f"invoice_error:{source.key}"),
            "syncing": bool(state.get(f"invoice_more:{source.key}")), "from": str(source.first_day)}
