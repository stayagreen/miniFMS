import json
import sqlite3
from contextlib import contextmanager
from datetime import date, timedelta

from .config import PLATFORMS, now
from .finance import SCHEMA as FINANCE_SCHEMA
from .invoices import SCHEMA as INVOICE_SCHEMA
from .settlement import SCHEMA as SETTLEMENT_SCHEMA
from .taobao import SCHEMA as TAOBAO_SCHEMA
from .taobao import migrate_refund_snapshots


SCHEMA = """
CREATE TABLE IF NOT EXISTS shops (
    number TEXT PRIMARY KEY, name TEXT NOT NULL, platform INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    shop TEXT NOT NULL REFERENCES shops(number), number TEXT NOT NULL, updated TEXT NOT NULL,
    ordered_at TEXT NOT NULL, paid_at TEXT, status INTEGER NOT NULL, pay_status INTEGER NOT NULL,
    paid INTEGER NOT NULL, fee INTEGER, PRIMARY KEY (shop, number)
);
CREATE TABLE IF NOT EXISTS items (
    shop TEXT NOT NULL, order_no TEXT NOT NULL, number TEXT NOT NULL, sku TEXT NOT NULL,
    name TEXT NOT NULL, quantity TEXT NOT NULL, paid INTEGER,
    PRIMARY KEY (shop, order_no, number), FOREIGN KEY (shop, order_no) REFERENCES orders(shop, number)
);
CREATE TABLE IF NOT EXISTS refunds (
    shop TEXT NOT NULL REFERENCES shops(number), number TEXT NOT NULL, updated TEXT NOT NULL,
    order_no TEXT NOT NULL, status INTEGER NOT NULL, occurred TEXT, amount INTEGER NOT NULL,
    PRIMARY KEY (shop, number)
);
CREATE TABLE IF NOT EXISTS bills (
    shop TEXT NOT NULL REFERENCES shops(number), number TEXT NOT NULL, updated TEXT NOT NULL,
    occurred TEXT NOT NULL, order_no TEXT NOT NULL, original_no TEXT NOT NULL, payment_no TEXT NOT NULL,
    item_id TEXT NOT NULL, sub_item_id TEXT NOT NULL, item_name TEXT NOT NULL,
    income INTEGER NOT NULL, expense INTEGER NOT NULL, PRIMARY KEY (shop, number)
);
CREATE TABLE IF NOT EXISTS costs (
    number TEXT PRIMARY KEY, sheet_row INTEGER NOT NULL, shop TEXT NOT NULL, order_no TEXT NOT NULL,
    item_no TEXT NOT NULL, amount INTEGER NOT NULL, shipping INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS expenses (
    sheet_row INTEGER NOT NULL, number TEXT PRIMARY KEY, occurred TEXT NOT NULL, category TEXT NOT NULL,
    source_category TEXT NOT NULL, description TEXT NOT NULL, payee TEXT NOT NULL, amount INTEGER NOT NULL,
    paid_on TEXT, paid_amount INTEGER NOT NULL, voucher TEXT NOT NULL,
    origin TEXT NOT NULL DEFAULT 'workbook', revision INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS expense_attachments (
    id TEXT PRIMARY KEY, expense TEXT NOT NULL REFERENCES expenses(number), name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('attachment', 'invoice')), preview_type TEXT NOT NULL,
    size INTEGER NOT NULL, checksum TEXT NOT NULL, saved_at TEXT NOT NULL, content BLOB NOT NULL,
    UNIQUE (expense, kind, checksum)
);
CREATE TABLE IF NOT EXISTS sync_state (
    shop TEXT NOT NULL REFERENCES shops(number), kind TEXT NOT NULL, through TEXT,
    last_success TEXT, last_error TEXT NOT NULL DEFAULT '', coverage_from TEXT, PRIMARY KEY (shop, kind)
);
CREATE TABLE IF NOT EXISTS local_state (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, occurred_at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
    entity TEXT NOT NULL, target TEXT NOT NULL, label TEXT NOT NULL, before_json TEXT, after_json TEXT
);
CREATE INDEX IF NOT EXISTS audit_target ON audit_log(entity, target, id);
CREATE INDEX IF NOT EXISTS orders_paid_at ON orders(paid_at);
CREATE INDEX IF NOT EXISTS orders_number ON orders(number);
CREATE INDEX IF NOT EXISTS items_number ON items(shop, number);
CREATE INDEX IF NOT EXISTS refunds_occurred ON refunds(occurred);
CREATE INDEX IF NOT EXISTS refunds_order ON refunds(shop, order_no, status);
CREATE INDEX IF NOT EXISTS bills_occurred ON bills(occurred);
CREATE INDEX IF NOT EXISTS costs_order ON costs(order_no, shop, item_no);
CREATE INDEX IF NOT EXISTS expenses_occurred ON expenses(occurred);
CREATE INDEX IF NOT EXISTS expenses_paid_on ON expenses(paid_on);

CREATE VIEW IF NOT EXISTS matched_costs AS
SELECT c.*, o.shop AS matched_shop
FROM costs c JOIN orders o ON o.number = c.order_no
AND (c.shop = o.shop OR (c.shop = '' AND
     (SELECT COUNT(*) FROM orders other WHERE other.number = c.order_no) = 1))
WHERE c.item_no = '' OR EXISTS (
    SELECT 1 FROM items i WHERE i.shop = o.shop AND i.order_no = o.number AND i.number = c.item_no
);

CREATE VIEW IF NOT EXISTS order_costs AS
SELECT matched_shop AS shop, order_no, SUM(amount + shipping) AS cost,
       CASE WHEN SUM(item_no = '') > 0 THEN SUM(item_no <> '') = 0
            ELSE COUNT(DISTINCT item_no) = (
                SELECT COUNT(*) FROM items i WHERE i.shop = m.matched_shop AND i.order_no = m.order_no
            ) END AS complete
FROM matched_costs m GROUP BY matched_shop, order_no;

CREATE VIEW IF NOT EXISTS bill_matches AS
WITH links AS (
    SELECT b.shop, b.number, o.number AS order_no FROM bills b JOIN orders o ON b.shop=o.shop
      AND o.number IN (b.order_no, b.original_no)
    UNION
    SELECT b.shop, b.number, i.order_no FROM bills b JOIN items i ON b.shop=i.shop
      AND i.number IN (b.order_no, b.original_no)
)
SELECT shop, number, COUNT(*) AS count, CASE WHEN COUNT(*) = 1 THEN MIN(order_no) END AS order_no
FROM links GROUP BY shop, number;
"""


UPSERT = {
    "orders": """INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(shop, number) DO UPDATE SET updated=excluded.updated, ordered_at=excluded.ordered_at,
        paid_at=excluded.paid_at, status=excluded.status, pay_status=excluded.pay_status,
        paid=excluded.paid, fee=excluded.fee WHERE excluded.updated >= orders.updated""",
    "refunds": """INSERT INTO refunds VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(shop, number) DO UPDATE SET updated=excluded.updated, order_no=excluded.order_no,
        status=excluded.status, occurred=excluded.occurred, amount=excluded.amount
        WHERE excluded.updated >= refunds.updated""",
    "bills": """INSERT INTO bills VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(shop, number) DO UPDATE SET updated=excluded.updated, occurred=excluded.occurred,
        order_no=excluded.order_no, original_no=excluded.original_no, payment_no=excluded.payment_no,
        item_id=excluded.item_id, sub_item_id=excluded.sub_item_id, item_name=excluded.item_name,
        income=excluded.income, expense=excluded.expense WHERE excluded.updated >= bills.updated""",
}

EXPENSE_FIELDS = "occurred, category, source_category, description, payee, amount, paid_on, paid_amount, voucher"
EXPENSE_KEYS = EXPENSE_FIELDS.split(", ")


class Store:
    def __init__(self, path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(SCHEMA)
            db.executescript(INVOICE_SCHEMA)
            db.executescript(SETTLEMENT_SCHEMA)
            db.executescript(FINANCE_SCHEMA)
            db.executescript(TAOBAO_SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            migrate_refund_snapshots(db)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(expenses)")}
            if "origin" not in columns:
                db.execute("ALTER TABLE expenses ADD COLUMN origin TEXT NOT NULL DEFAULT 'workbook'")
            if "revision" not in columns:
                db.execute("ALTER TABLE expenses ADD COLUMN revision INTEGER NOT NULL DEFAULT 1")
            for column in ("deleted", "local_override"):
                if column not in columns:
                    db.execute(f"ALTER TABLE expenses ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0")
            file_columns = {row["name"] for row in db.execute("PRAGMA table_info(expense_attachments)")}
            if "deleted" not in file_columns:
                db.execute("ALTER TABLE expense_attachments ADD COLUMN deleted INTEGER NOT NULL DEFAULT 0")
            if "revision" not in file_columns:
                db.execute("ALTER TABLE expense_attachments ADD COLUMN revision INTEGER NOT NULL DEFAULT 1")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                yield db
        finally:
            db.close()

    def register(self, shops):
        with self.connect() as db:
            db.executemany("""INSERT INTO shops VALUES (?, ?, ?)
                ON CONFLICT(number) DO UPDATE SET name=excluded.name WHERE platform=excluded.platform""",
                           [(s.number, s.name, s.platform) for s in shops])
            for shop in shops:
                if db.execute("SELECT platform FROM shops WHERE number=?", (shop.number,)).fetchone()[0] != shop.platform:
                    raise ValueError("同步来源重复使用了不同平台的店铺编号")

    def state(self, shop, kind):
        with self.connect() as db:
            row = db.execute("SELECT * FROM sync_state WHERE shop=? AND kind=?", (shop, kind)).fetchone()
            return dict(row) if row else {}

    def write_records(self, db, shop, kind, records):
        for number, updated, data, *detail in records:
            saved = db.execute(UPSERT[kind], (shop, number, updated, *data))
            if kind == "orders" and saved.rowcount:
                db.execute("DELETE FROM items WHERE shop=? AND order_no=?", (shop, number))
                db.executemany("INSERT INTO items VALUES (?, ?, ?, ?, ?, ?, ?)",
                               [(shop, number, *item) for item in detail[0]])

    def prepare_feed(self, shop, kind, start):
        with self.connect() as db:
            db.execute("""INSERT INTO sync_state (shop,kind,coverage_from) VALUES (?,?,?)
                ON CONFLICT(shop,kind) DO UPDATE SET through=NULL, last_success=NULL,
                last_error='', coverage_from=excluded.coverage_from
                WHERE sync_state.coverage_from IS NULL OR excluded.coverage_from < sync_state.coverage_from""",
                       (shop, kind, str(start)))

    def save_day(self, shop, kind, day, records, completed):
        with self.connect() as db:
            self.write_records(db, shop, kind, records)
            db.execute("""INSERT INTO sync_state (shop,kind,through,last_success,last_error) VALUES (?, ?, ?, ?, '')
                ON CONFLICT(shop, kind) DO UPDATE SET
                through=COALESCE(MAX(sync_state.through, excluded.through), sync_state.through, excluded.through),
                last_success=excluded.last_success, last_error=''""",
                       (shop, kind, str(day) if completed else None, now().isoformat(timespec="seconds")))

    def sync_error(self, shop, kind, message):
        with self.connect() as db:
            db.execute("""INSERT INTO sync_state (shop, kind, last_error) VALUES (?, ?, ?)
                ON CONFLICT(shop, kind) DO UPDATE SET last_error=excluded.last_error""", (shop, kind, message))

    def local(self, name, default=""):
        with self.connect() as db:
            row = db.execute("SELECT value FROM local_state WHERE name=?", (name,)).fetchone()
            return row[0] if row else default

    def note(self, db, name, value):
        db.execute("INSERT OR REPLACE INTO local_state VALUES (?, ?)", (name, value))

    def cost_snapshot(self, rows, signature):
        with self.connect() as db:
            db.execute("DELETE FROM costs")
            db.executemany("INSERT INTO costs VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
            self.note(db, "purchase_fingerprint", signature)
            self.note(db, "purchase_error", "")
            self.note(db, "purchase_at", now().isoformat(timespec="seconds"))

    def expense_snapshot(self, rows, signature):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for sheet_row, number, *values in rows:
                existing = self.expense_version(db, number)
                if not existing:
                    db.execute(f"""INSERT INTO expenses (sheet_row, number, {EXPENSE_FIELDS})
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", (sheet_row, number, *values))
                elif existing["origin"] != "workbook" or existing["local_override"] or existing["deleted"]:
                    continue
                elif [existing[key] for key in EXPENSE_KEYS] == values:
                    db.execute("UPDATE expenses SET sheet_row=? WHERE number=? AND sheet_row<>?", (sheet_row, number, sheet_row))
                    continue
                else:
                    db.execute(f"""UPDATE expenses SET sheet_row=?, ({EXPENSE_FIELDS})=(?, ?, ?, ?, ?, ?, ?, ?, ?),
                        revision=revision+1 WHERE number=?""", (sheet_row, *values, number))
                after = self.expense_version(db, number)
                self.audit(db, "系统 · Excel 同步", "sync", "expense", number, after["description"], existing, after)
            self.note(db, "expense_fingerprint", signature)
            self.note(db, "expense_error", "")
            self.note(db, "expense_at", now().isoformat(timespec="seconds"))

    def expense_version(self, db, number):
        row = db.execute("SELECT * FROM expenses WHERE number=?", (number,)).fetchone()
        return dict(row) if row else None

    def save_manual_expense(self, number, values, revision, actor="本机用户"):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = self.expense_version(db, number)
            if not existing and revision == 0:
                db.execute(f"""INSERT INTO expenses (sheet_row, number, {EXPENSE_FIELDS}, origin)
                            VALUES (0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'manual')""", (number, *values))
                after = self.expense_version(db, number)
                self.audit(db, actor, "create", "expense", number, after["description"], None, after)
                return True
            if not existing or existing["deleted"] or (revision == 0 and existing["origin"] != "manual"):
                return False
            if existing["origin"] == "workbook" and values[1] == existing["category"] and values[2] == existing["category"]:
                values = (*values[:2], existing["source_category"], *values[3:])
            if tuple(existing[key] for key in EXPENSE_KEYS) == values:
                return True
            if revision != existing["revision"]:
                return False
            db.execute(f"""UPDATE expenses SET ({EXPENSE_FIELDS}) = (?, ?, ?, ?, ?, ?, ?, ?, ?),
                revision=revision+1, local_override=1 WHERE number=?""",
                       (*values, number))
            after = self.expense_version(db, number)
            self.audit(db, actor, "edit", "expense", number, after["description"], existing, after)
            return True

    def delete_expense(self, number, revision, actor):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = self.expense_version(db, number)
            if not existing or existing["deleted"] or existing["revision"] != revision:
                return False
            db.execute("UPDATE expenses SET deleted=1, local_override=1, revision=revision+1 WHERE number=?", (number,))
            self.audit(db, actor, "delete", "expense", number, existing["description"], existing,
                       self.expense_version(db, number))
            return True

    def audit(self, db, actor, action, entity, target, label, before=None, after=None):
        db.execute("""INSERT INTO audit_log(occurred_at,actor,action,entity,target,label,before_json,after_json)
            VALUES (?,?,?,?,?,?,?,?)""", (now().isoformat(timespec="seconds"), actor, action, entity, target, label,
            json.dumps(before, ensure_ascii=False) if before is not None else None,
            json.dumps(after, ensure_ascii=False) if after is not None else None))

    def audit_event(self, actor, action, entity, target, label):
        with self.connect() as db:
            self.audit(db, actor, action, entity, target, label)

    def activity(self, offset=0):
        with self.connect() as db:
            entries = rows(db, """SELECT l.*, CASE l.entity WHEN 'expense' THEN e.revision WHEN 'attachment' THEN f.revision END AS current_revision
                FROM audit_log l LEFT JOIN expenses e ON l.entity='expense' AND l.target=e.number
                LEFT JOIN expense_attachments f ON l.entity='attachment' AND l.target=f.id
                ORDER BY l.id DESC LIMIT 51 OFFSET ?""", (offset,))
        for entry in entries:
            for key in ("before", "after"):
                entry[key] = json.loads(entry.pop(key + "_json") or "null")
            entry["can_restore"] = bool(entry["after"] and entry["current_revision"] is not None
                and entry["entity"] in {"expense", "attachment"})
        return {"rows": entries[:50], "more": len(entries) > 50}

    def restore_activity(self, event, revision, actor):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            entry = db.execute("SELECT * FROM audit_log WHERE id=?", (event,)).fetchone()
            if not entry or not entry["after_json"]:
                return False
            number = entry["target"]
            before = json.loads(entry["before_json"] or "null")
            if entry["entity"] == "expense":
                existing = self.expense_version(db, number)
                if not existing or existing["revision"] != revision:
                    return False
                value = before or existing
                deleted = value["deleted"] if before else 1
                db.execute(f"""UPDATE expenses SET ({EXPENSE_FIELDS})=(?, ?, ?, ?, ?, ?, ?, ?, ?),
                    deleted=?, local_override=1, revision=revision+1 WHERE number=?""",
                           (*(value[key] for key in EXPENSE_KEYS), deleted, number))
                after = self.expense_version(db, number)
            elif entry["entity"] == "attachment":
                existing = self.attachment_version(db, number)
                if not existing or existing["revision"] != revision:
                    return False
                db.execute("UPDATE expense_attachments SET deleted=?, revision=revision+1 WHERE id=?",
                           (before["deleted"] if before else 1, number))
                after = self.attachment_version(db, number)
            else:
                return False
            self.audit(db, actor, "restore", entry["entity"], number, entry["label"], existing, after)
            return True

    def has_expenses(self):
        with self.connect() as db:
            return db.execute("SELECT 1 FROM expenses WHERE deleted=0 LIMIT 1").fetchone() is not None

    def has_settlement(self):
        with self.connect() as db:
            return db.execute("SELECT 1 FROM settlement_snapshots UNION ALL SELECT 1 FROM settlement_previews LIMIT 1").fetchone() is not None

    def mobile_receipt(self, number):
        with self.connect() as db:
            record = db.execute("""SELECT number, description, occurred, category, amount, paid_on, paid_amount
                FROM expenses WHERE number=? AND origin='manual' AND deleted=0""", (number,)).fetchone()
            return dict(record) if record else None

    def expense_attachments(self, number):
        with self.connect() as db:
            return rows(db, """SELECT id, name, kind, size, preview_type, saved_at FROM expense_attachments
                WHERE expense=? AND deleted=0 AND EXISTS (SELECT 1 FROM expenses WHERE number=? AND deleted=0)
                ORDER BY saved_at, id""", (number, number))

    def attachment_version(self, db, file_id):
        row = db.execute("""SELECT id, expense, name, kind, size, preview_type, saved_at, deleted, revision
            FROM expense_attachments WHERE id=?""", (file_id,)).fetchone()
        return dict(row) if row else None

    def save_expense_attachment(self, number, values, actor="本机用户"):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM expenses WHERE number=? AND deleted=0", (number,)).fetchone():
                return None
            inserted = db.execute("""INSERT INTO expense_attachments (expense,id,name,kind,preview_type,size,checksum,saved_at,content)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(expense,kind,checksum) DO NOTHING""", (number, *values))
            file_id = db.execute("SELECT id FROM expense_attachments WHERE expense=? AND kind=? AND checksum=?",
                                 (number, values[2], values[5])).fetchone()[0]
            item = self.attachment_version(db, file_id)
            if inserted.rowcount:
                self.audit(db, actor, "upload", "attachment", file_id, item["name"], None, item)
            elif item["deleted"]:
                db.execute("UPDATE expense_attachments SET deleted=0, revision=revision+1 WHERE id=?", (file_id,))
                after = self.attachment_version(db, file_id)
                self.audit(db, actor, "upload", "attachment", file_id, after["name"], item, after)
                item = after
            return item

    def expense_attachment(self, file_id):
        with self.connect() as db:
            entry = db.execute("""SELECT name, preview_type, content FROM expense_attachments a JOIN expenses e ON e.number=a.expense
                WHERE a.id=? AND a.deleted=0 AND e.deleted=0""", (file_id,)).fetchone()
            return dict(entry) if entry else None

    def expenses(self, start, end, category="", offset=0):
        with self.connect() as db:
            db.execute("BEGIN")
            params = {**bounds(start, end, ""), "category": category, "offset": offset}
            totals = expense_totals(db, start, end, category)
            categories = rows(db, """SELECT category, SUM(amount) AS amount, COUNT(*) AS count FROM expenses
                WHERE deleted=0 AND occurred >= :start AND occurred < :until GROUP BY category ORDER BY amount DESC, category""", params)
            records = rows(db, EXPENSES + " LIMIT 51 OFFSET :offset", params)
            return {"totals": totals, "categories": categories, "rows": records[:50], "more": len(records) > 50}

    def expense_totals(self, start, end):
        with self.connect() as db:
            return expense_totals(db, start, end)

    def feed_status(self, db):
        return rows(db, """SELECT s.number, s.name, s.platform, t.kind, t.coverage_from, t.through, t.last_success, t.last_error
            FROM shops s LEFT JOIN sync_state t ON t.shop=s.number ORDER BY s.platform DESC, s.name, t.kind""")

    def dashboard(self, start, end, shop):
        with self.connect() as db:
            db.execute("BEGIN")
            feeds = self.feed_status(db)
            daily = daily_rows(db, start, end, shop)
            metrics = {key: sum(row[key] for row in daily) for key in (
                "orders", "paid", "refund", "bill_income", "bill_expense", "bill_count",
            )}
            metrics["platform_net"] = metrics["bill_income"] - metrics["bill_expense"]
            metrics["sales"] = metrics["paid"] - metrics["refund"]
            metrics.update(dict(db.execute("""SELECT
                COUNT(*) FILTER (WHERE o.paid>0 AND COALESCE(c.complete,0)=0) AS missing_cost,
                COUNT(*) FILTER (WHERE o.paid>0 AND c.complete=1 AND o.fee IS NULL) AS missing_fee,
                COUNT(*) FILTER (WHERE o.paid>0 AND c.complete=1 AND o.fee IS NOT NULL) AS profit_orders,
                SUM(CASE WHEN o.paid>0 AND c.complete=1 AND o.fee IS NOT NULL THEN
                    o.paid - c.cost - o.fee - COALESCE((SELECT SUM(r.amount) FROM refunds r
                     WHERE r.shop=o.shop AND r.order_no=o.number AND r.status=5 AND r.occurred < :until),0)
                END) AS contribution
                FROM orders o LEFT JOIN order_costs c ON c.shop=o.shop AND c.order_no=o.number
                WHERE o.paid_at >= :start AND o.paid_at < :until AND (:shop='' OR o.shop=:shop)""",
                                                   bounds(start, end, shop)).fetchone()))
            metrics["unmatched_cost"] = db.execute("""SELECT COUNT(*) FROM costs c
                WHERE (:shop='' OR c.shop=:shop) AND NOT EXISTS
                (SELECT 1 FROM matched_costs m WHERE m.number=c.number)""", {"shop": shop}).fetchone()[0]
            metrics["unmatched_bill"] = db.execute("""SELECT COUNT(*) FROM bills b
                LEFT JOIN bill_matches m ON m.shop=b.shop AND m.number=b.number
                WHERE (:shop='' OR b.shop=:shop) AND b.occurred >= :start AND b.occurred < :until
                AND (b.order_no <> '' OR b.original_no <> '') AND COALESCE(m.count, 0) <> 1""",
                                                   bounds(start, end, shop)).fetchone()[0]
            return {"start": str(start), "end": str(end), "metrics": metrics, "daily": daily, "feeds": feeds,
                    "shops": [{"number": item["number"], "name": item["name"], "platform": PLATFORMS[item["platform"]]}
                              for item in {row["number"]: row for row in feeds}.values()]}


def rows(db, query, params=()):
    return [dict(row) for row in db.execute(query, params)]


def bounds(start, end, shop):
    return {"start": str(start), "until": str(end + timedelta(days=1)), "shop": shop}


def daily_rows(db, start, end, shop):
    days = {str(start + timedelta(days=delta)): dict.fromkeys(
        ("paid", "orders", "refund", "bill_count", "bill_income", "bill_expense"), 0)
        for delta in range((end - start).days + 1)}
    params = bounds(start, end, shop)
    queries = (
        """SELECT substr(paid_at,1,10) AS day, SUM(paid) AS paid, COUNT(*) AS orders FROM orders
           WHERE paid_at >= :start AND paid_at < :until AND (:shop='' OR shop=:shop) AND paid>0 GROUP BY day""",
        """SELECT substr(occurred,1,10) AS day, SUM(amount) AS refund FROM refunds WHERE status=5
           AND occurred >= :start AND occurred < :until AND (:shop='' OR shop=:shop) GROUP BY day""",
        """SELECT substr(occurred,1,10) AS day, SUM(income) AS bill_income, SUM(expense) AS bill_expense,
           COUNT(*) AS bill_count FROM bills WHERE occurred >= :start AND occurred < :until
           AND (:shop='' OR shop=:shop) GROUP BY day""",
    )
    for query in queries:
        for result in rows(db, query, params):
            days[result.pop("day")].update(result)
    return [{"date": day, **day_rows} for day, day_rows in days.items()]


EXPENSES = """SELECT number, occurred, category, source_category, description, payee, amount, paid_on, paid_amount, voucher,
  NULLIF(sheet_row, 0) AS sheet_row, origin, revision, local_override,
  (SELECT COUNT(*) FROM expense_attachments a WHERE a.expense=expenses.number AND a.deleted=0) AS attachment_count,
  CASE WHEN occurred >= :start AND occurred < :until THEN amount - CASE WHEN paid_on < :until THEN paid_amount ELSE 0 END END AS unpaid
  FROM expenses WHERE deleted=0 AND ((occurred >= :start AND occurred < :until) OR (paid_on >= :start AND paid_on < :until))
  AND (:category='' OR category=:category) ORDER BY max(occurred, COALESCE(paid_on, occurred)) DESC, number"""


def expense_totals(db, start, end, category=""):
    params = {**bounds(start, end, ""), "category": category}
    return dict(db.execute("""SELECT
      COALESCE(SUM(amount) FILTER (WHERE occurred >= :start AND occurred < :until),0) AS incurred,
      COALESCE(SUM(paid_amount) FILTER (WHERE paid_on >= :start AND paid_on < :until),0) AS paid,
      COALESCE(SUM(amount - CASE WHEN paid_on < :until THEN paid_amount ELSE 0 END)
          FILTER (WHERE occurred >= :start AND occurred < :until),0) AS unpaid,
      COUNT(*) FILTER (WHERE occurred >= :start AND occurred < :until) AS count,
      COUNT(*) FILTER (WHERE occurred >= :start AND occurred < :until AND voucher='' AND NOT EXISTS
          (SELECT 1 FROM expense_attachments a WHERE a.expense=expenses.number AND a.deleted=0)) AS missing_voucher,
      COUNT(*) FILTER (WHERE occurred >= :start AND occurred < :until AND category='待分类') AS uncategorized
      FROM expenses WHERE deleted=0 AND (:category='' OR category=:category)
        AND ((occurred >= :start AND occurred < :until) OR (paid_on >= :start AND paid_on < :until))""", params).fetchone())


LISTS = {
    "orders": """SELECT o.number, s.name AS shop, s.platform, o.ordered_at, o.paid_at, o.status, o.paid, o.fee,
           c.cost, c.complete, CASE WHEN o.paid>0 AND c.complete=1 AND o.fee IS NOT NULL THEN
               o.paid - c.cost - o.fee - COALESCE((SELECT SUM(r.amount) FROM refunds r WHERE r.shop=o.shop
                AND r.order_no=o.number AND r.status=5 AND r.occurred < :until),0) END AS contribution,
           (SELECT GROUP_CONCAT(i.name, '、') FROM items i
            WHERE i.shop=o.shop AND i.order_no=o.number) AS products
           FROM orders o JOIN shops s ON s.number=o.shop LEFT JOIN order_costs c ON c.shop=o.shop AND c.order_no=o.number
           WHERE COALESCE(o.paid_at,o.ordered_at) >= :start AND COALESCE(o.paid_at,o.ordered_at) < :until
           AND (:shop='' OR o.shop=:shop) ORDER BY COALESCE(o.paid_at,o.ordered_at) DESC, o.shop, o.number""",
    "items": """SELECT s.name AS shop, s.platform, i.order_no, i.number, i.sku, i.name, i.quantity, i.paid
           FROM items i JOIN orders o ON o.shop=i.shop AND o.number=i.order_no JOIN shops s ON s.number=i.shop
           WHERE COALESCE(o.paid_at,o.ordered_at) >= :start AND COALESCE(o.paid_at,o.ordered_at) < :until
           AND (:shop='' OR i.shop=:shop) ORDER BY o.ordered_at DESC, i.shop, i.order_no, i.number""",
    "bills": """SELECT b.number, s.name AS shop, s.platform, b.occurred, b.order_no, b.original_no,
           b.payment_no, b.item_id, b.sub_item_id, b.item_name, b.income, b.expense, m.order_no AS matched_order,
           CASE WHEN m.count=1 THEN '已匹配' WHEN m.count>1 THEN '关联有冲突'
                WHEN b.order_no='' AND b.original_no='' THEN '账户流水' ELSE '待匹配' END AS status
           FROM bills b JOIN shops s ON s.number=b.shop
           LEFT JOIN bill_matches m ON m.shop=b.shop AND m.number=b.number
           WHERE b.occurred >= :start AND b.occurred < :until
           AND (:shop='' OR b.shop=:shop) ORDER BY b.occurred DESC, b.shop, b.number""",
    "refunds": """SELECT r.number, s.name AS shop, s.platform, r.occurred, r.order_no, r.status, r.amount FROM refunds r
           JOIN shops s ON s.number=r.shop WHERE COALESCE(r.occurred,r.updated) >= :start
           AND COALESCE(r.occurred,r.updated) < :until AND (:shop='' OR r.shop=:shop)
           ORDER BY COALESCE(r.occurred,r.updated) DESC, r.shop, r.number""",
    "costs": """SELECT c.number, c.sheet_row, s.name AS shop, s.platform, c.order_no, c.item_no, c.amount, c.shipping,
           CASE WHEN m.number IS NULL THEN '待匹配' WHEN oc.complete=0 THEN '成本待补齐' ELSE '已匹配' END AS status
           FROM costs c LEFT JOIN matched_costs m ON m.number=c.number
           LEFT JOIN orders o ON o.shop=m.matched_shop AND o.number=c.order_no
           LEFT JOIN shops s ON s.number=COALESCE(m.matched_shop,NULLIF(c.shop,''))
           LEFT JOIN order_costs oc ON oc.shop=m.matched_shop AND oc.order_no=c.order_no
           WHERE (:shop='' OR m.matched_shop=:shop OR c.shop=:shop) AND
           (o.number IS NULL OR (COALESCE(o.paid_at,o.ordered_at) >= :start AND COALESCE(o.paid_at,o.ordered_at) < :until))
           ORDER BY m.number IS NOT NULL, c.sheet_row""",
}
