"""Reconcile closed platform statements against posted store balance movements."""

import json
import re
from calendar import monthrange
from collections import Counter
from datetime import date, datetime
from hashlib import sha256

from .config import now


SCHEMA = """
CREATE TABLE IF NOT EXISTS settlement_snapshots (
    shop TEXT NOT NULL, month TEXT NOT NULL, saved_at TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY (shop, month)
);
CREATE TABLE IF NOT EXISTS settlement_previews (
    platform INTEGER NOT NULL, shop TEXT NOT NULL, month TEXT NOT NULL, saved_at TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY (platform, shop, month)
);
"""
ORDER_FIELDS = ("order", "occurred", "kind", "gross", "charges", "net")
SERVICE_FIELDS = ("reference", "order", "occurred", "kind", "net")
WALLET_FIELDS = ("reference", "order", "occurred", "kind", "label", "income", "expense", "balance")
TRANSFER_KINDS = {"提现", "提现退回", "充值", "充值退回"}
TRANSFER_LABELS = {"保证金", "推广账户", "账户划转"}
ORDER_KINDS = {"结算入账", "退款"}
MAX_ROWS = 20_000


def source_id(value):
    return sha256(value.encode("utf-8")).hexdigest()[:24] if value else ""


def month_dates(month, allow_current=False):
    if not isinstance(month, str) or not re.fullmatch(r"\d{4}-\d{2}", month):
        raise ValueError("请选择有效的结算月份")
    first = date.fromisoformat(month + "-01")
    last = first.replace(day=monthrange(first.year, first.month)[1])
    if first < date(2026, 4, 1) or (first > now().date() if allow_current else last >= now().date()):
        raise ValueError("请选择 2026 年 4 月起已结束的结算月份")
    return first, last


def checked_int(value, nonnegative=False):
    return type(value) is int and abs(value) <= 10**15 and (not nonnegative or value >= 0)


def valid_text(value, maximum=100):
    return isinstance(value, str) and 0 < len(value) <= maximum and value.isprintable() and bool(value.strip())


def valid_ref(value, required=True):
    return isinstance(value, str) and ((not required and value == "") or bool(re.fullmatch(r"[a-f0-9]{24}", value)))


def validate_snapshot(data):
    if not isinstance(data, dict):
        raise ValueError("结算采集格式不正确")
    provisional = data.get("statement") is None and "through" in data
    first, last = month_dates(data.get("month"), allow_current=provisional)
    if provisional:
        through = date.fromisoformat(data["through"])
        if not first <= through <= last or through >= now().date():
            raise ValueError("日采集范围无效")
        last = through
    shop = data.get("shop")
    if not isinstance(shop, dict) or not valid_ref(shop.get("id")) or not valid_text(shop.get("name")):
        raise ValueError("无法确认采集所属店铺")
    coverage = data.get("coverage")
    if (not isinstance(coverage, list) or len(coverage) != 3
            or any(not checked_int(n, True) or n > MAX_ROWS for n in coverage)):
        raise ValueError("无法确认采集页数及明细总数")
    for name, count, fields in zip(("orders", "services", "wallet"), coverage, (ORDER_FIELDS, SERVICE_FIELDS, WALLET_FIELDS)):
        entries = data.get(name)
        if not isinstance(entries, list) or len(entries) != count:
            raise ValueError(f"{name} 实际读取行数与平台分页总数不一致")
        observed = set()
        for entry in entries:
            if not isinstance(entry, list) or len(entry) != len(fields):
                raise ValueError("结算行字段缺失或格式变化")
            item = dict(zip(fields, entry))
            stamp = item["occurred"]
            if not isinstance(stamp, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", stamp):
                raise ValueError("结算明细时间格式变化")
            if not first <= datetime.fromisoformat(stamp).date() <= last:
                raise ValueError("平台明细包含查询月份之外的记录")
            if (not valid_text(item["kind"]) or not valid_ref(item["order"], name == "orders")
                    or ("reference" in item and not valid_ref(item["reference"]))
                    or ("label" in item and not valid_text(item["label"]))):
                raise ValueError("结算明细业务类型或引用编号无效")
            for key in ("gross", "charges", "net", "income", "expense", "balance"):
                if key in item and not checked_int(item[key], key in {"income", "expense"}):
                    raise ValueError("结算明细金额格式不正确")
            key = tuple(entry)
            if key in observed:
                raise ValueError("采集结果含重复明细，请重新同步")
            observed.add(key)
    sales = data.get("sales")
    statement = data.get("statement")
    if not isinstance(sales, list) or len(sales) != 4 or any(not checked_int(n, True) for n in sales):
        raise ValueError("支付与退款汇总字段不正确")
    if not provisional and (not isinstance(statement, list) or len(statement) != 4
                            or any(not checked_int(n, i != 2) for i, n in enumerate(statement))):
        raise ValueError("平台月度汇总字段不正确")


def wallet_class(item):
    if item["kind"] in ORDER_KINDS:
        return "settlement"
    if item["kind"] in TRANSFER_KINDS or (
            item["kind"] in {"转入", "转出"} and item["label"] in TRANSFER_LABELS):
        return "transfer"
    return "unknown"


def summarize(data):
    orders = [dict(zip(ORDER_FIELDS, row)) for row in data["orders"]]
    services = [dict(zip(SERVICE_FIELDS, row)) for row in data["services"]]
    wallet = [dict(zip(WALLET_FIELDS, row)) for row in data["wallet"]]
    groups = {}
    order_net = 0
    order_ok = True
    for row in orders:
        group = groups.setdefault(row["kind"], dict(count=0, gross=0, charges=0, net=0))
        group["count"] += 1
        for key in ("gross", "charges", "net"):
            group[key] += row[key]
        order_net += row["net"]
        order_ok &= row["kind"] in ORDER_KINDS and row["gross"] + row["charges"] == row["net"]

    fees = {}
    service_net = 0
    for row in services:
        group = fees.setdefault(row["kind"], dict(count=0, net=0))
        group["count"] += 1
        group["net"] += row["net"]
        service_net += row["net"]

    actual = transfers = unclassified = unknown_count = 0
    ledger_ok = True
    closing = wallet[0]["balance"] if wallet else None
    expected = closing
    wallet_fees = Counter()
    for row_index, row in enumerate(wallet):
        net = row["income"] - row["expense"]
        ledger_ok &= row["balance"] == expected
        ledger_ok &= not row_index or wallet[row_index - 1]["occurred"] >= row["occurred"]
        expected = row["balance"] - net
        row["classification"] = wallet_class(row)
        if row["classification"] == "settlement":
            actual += net
            if row["label"] in fees:
                wallet_fees[row["order"], row["label"], net] += 1
        elif row["classification"] == "transfer":
            transfers += net
        else:
            unknown_count += 1
            unclassified += net
    service_keys = Counter((row["order"], row["kind"], row["net"]) for row in services)
    linked = sum(value for (order, _, _), value in (service_keys & wallet_fees).items() if order)
    services_ok = linked == len(services) and sum(wallet_fees.values()) == len(services)
    expected_net = order_net + service_net
    statement_in, statement_out, statement_net, statement_count = data["statement"] or (None,) * 4
    expected_in = sum(max(0, row["net"]) for row in (*orders, *services))
    expected_out = sum(max(0, -row["net"]) for row in (*orders, *services))
    statement_ok = (statement_in == expected_in and statement_out == expected_out
                    and statement_net == expected_net == statement_in - statement_out
                    and statement_count == len(orders) + len(services))
    checks = [
        {"name": "订单结算逐笔复算", "ready": bool(order_ok)},
        {"name": "服务款匹配余额流水", "ready": services_ok},
        {"name": "平台月度汇总核对", "ready": statement_ok},
        {"name": "余额流水连续", "ready": bool(ledger_ok and not unknown_count)},
        {"name": "结算净额对上余额", "ready": actual == expected_net},
    ]
    remaining = wallet_fees.copy()
    for row in services:
        key = (row["order"], row["kind"], row["net"])
        row["linked"] = bool(row["order"]) and remaining[key] > 0
        if row["linked"]:
            remaining[key] -= 1
    return {
        "actual": actual, "calculated": expected_net, "gap": actual - expected_net,
        "statement_net": statement_net, "statement_gap": expected_net - statement_net if statement_net is not None else None,
        "through": data.get("through"),
        "verified": all(check["ready"] for check in checks), "checks": checks,
        "sales": dict(zip(("order_count", "paid", "refund_by_date", "refund_of_paid"), data["sales"])),
        "order_groups": groups, "service_groups": fees, "service_links": linked,
        "transfers": transfers, "unclassified": unclassified, "unknown_count": unknown_count,
        "opening": expected, "closing": closing, "counts": data["coverage"],
        "orders": orders, "services": services, "wallet": wallet,
    }


def save_snapshot(store, data, actor):
    validate_snapshot(data)
    computed = summarize(data)
    payload = {key: data[key] for key in ("shop", "month", "coverage", "sales", "statement", "orders", "services", "wallet")}
    saved = now().isoformat(timespec="seconds")
    key = (data["shop"]["id"], data["month"])
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        previous = db.execute("SELECT data FROM settlement_snapshots WHERE shop=? AND month=?", key).fetchone()
        if previous and not computed["verified"] and summarize(json.loads(previous["data"]))["verified"]:
            raise ValueError("本次采集对账有差异，已保留上次核对通过的记录")
        db.execute("""INSERT INTO settlement_snapshots VALUES (?, ?, ?, ?)
            ON CONFLICT(shop,month) DO UPDATE SET saved_at=excluded.saved_at,data=excluded.data""",
                   (*key, saved, json.dumps(payload, ensure_ascii=False, separators=(",", ":"))))
        store.audit(db, actor, "sync", "settlement", f"{key[0]}:{key[1]}",
                    f"{data['shop']['name']} · {key[1]} · {'核对通过' if computed['verified'] else '待核对'}")
    return computed


def save_preview(store, platform, data, actor):
    validate_snapshot(data)
    if data["statement"] is not None:
        raise ValueError("日采集不应包含平台月单")
    computed = summarize(data)
    differences = [check["name"] for check in computed["checks"]
                   if not check["ready"] and check["name"] != "平台月度汇总核对"]
    if differences:
        raise ValueError("日采集待核对（" + "、".join(differences) + "），已保留上次记录")
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    key = (platform, data["shop"]["id"], data["month"])
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        previous = db.execute("SELECT data FROM settlement_previews WHERE platform=? AND shop=? AND month=?", key).fetchone()
        if previous and json.loads(previous["data"])["through"] > data["through"]:
            return computed
        db.execute("""INSERT INTO settlement_previews VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(platform,shop,month) DO UPDATE SET saved_at=excluded.saved_at,data=excluded.data""",
                   (*key, now().isoformat(timespec="seconds"), payload))
        if not previous or previous["data"] != payload:
            store.audit(db, actor, "sync", "settlement", f"{key[1]}:{key[2]}",
                        f"{data['shop']['name']} · 余额动账已更新至 {data['through']}")
    return computed


def verified_costs(path, month, shop):
    if not path:
        return None
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, list) or any(not isinstance(entry, dict) for entry in data):
        raise ValueError("实付成本来源格式不正确")
    matches = [entry for entry in data if entry.get("month") == month and entry.get("shop") == shop]
    if not matches:
        return None
    if len(matches) != 1:
        raise ValueError("同一店铺月份在实付成本来源中重复")
    if matches[0].get("reviewed") is not True:
        return None
    keys = ("procurement_paid", "operating_paid")
    if any(not checked_int(matches[0].get(key)) for key in keys):
        raise ValueError("实付成本须提供采购、经营两项已核对金额，单位为分")
    return {key: matches[0][key] for key in keys}


def settlement_report(store, month="", shop="", cost_file=None, include_rows=True):
    if month:
        month_dates(month, allow_current=True)
    if not valid_ref(shop, required=False):
        raise ValueError("结算店铺标识无效")
    with store.connect() as db:
        source = """WITH periods AS (
            SELECT shop, month, saved_at, data, 1 AS priority FROM settlement_snapshots
            UNION ALL SELECT shop, month, saved_at, data, 0 FROM settlement_previews WHERE platform=56
        )"""
        options = [dict(row) for row in db.execute(source + """
            SELECT DISTINCT shop AS id, month, json_extract(data,'$.shop.name') AS name FROM periods ORDER BY month DESC, shop""")]
        if not month:
            month = next((entry["month"] for entry in options if not shop or entry["id"] == shop), "")
        record = db.execute(source + """ SELECT shop,saved_at,data FROM periods
            WHERE month=? AND (?='' OR shop=?) ORDER BY priority DESC, saved_at DESC, shop LIMIT 1""",
                            (month, shop, shop)).fetchone()
        preview = db.execute("""SELECT saved_at,data FROM settlement_previews
            WHERE platform=56 AND shop=? AND month=?""", (record["shop"], month)).fetchone() if record else None
    response = {"month": month, "options": options, "check": None}
    if not record:
        return response
    data = json.loads(record["data"])
    result = summarize(data)
    if preview and not result["verified"] and not result["through"]:
        record = preview
        data = json.loads(record["data"])
        result = summarize(data)
    if not include_rows:
        for key in ("orders", "services", "wallet"):
            result.pop(key)
    result.update(shop=data["shop"], saved_at=record["saved_at"], month=month, cash_profit=None, costs=None, cost_error="")
    try:
        result["costs"] = verified_costs(cost_file, month, data["shop"]["id"])
    except (OSError, ValueError) as error:
        result["cost_error"] = str(error) if isinstance(error, ValueError) else "暂时无法读取实付成本来源"
    if result["verified"] and result["costs"] is not None:
        result["cash_profit"] = result["actual"] - sum(result["costs"].values())
    return {**response, "check": result}
