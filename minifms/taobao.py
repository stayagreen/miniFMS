"""Store verified query ranges and report Taobao activity independently of Qianfan."""

import json
from collections import defaultdict
from datetime import date, datetime, timedelta

from .config import CHINA, now
from .finance import METRICS
from .settlement import month_dates


SCHEMA = """
CREATE TABLE IF NOT EXISTS taobao_days (
    shop TEXT NOT NULL, metric TEXT NOT NULL, day TEXT NOT NULL, data TEXT NOT NULL,
    limited INTEGER NOT NULL, saved_at TEXT NOT NULL, PRIMARY KEY (shop, metric, day)
);
CREATE TABLE IF NOT EXISTS taobao_refund_cases (
    shop TEXT NOT NULL, reference TEXT NOT NULL, day TEXT NOT NULL, data TEXT NOT NULL,
    saved_at TEXT NOT NULL, PRIMARY KEY (shop, reference)
);
CREATE INDEX IF NOT EXISTS idx_taobao_refund_case_day ON taobao_refund_cases(shop, day);
"""

CASH_REFUNDS = {"交易退款(售后)", "交易退款(售中)", "交易退款(极速回款售中)"}
DAILY_EXPENSE_TYPES = {"expense_daily_general": "结算通用账单", "expense_daily_logistics": "物流费用通用账单"}
SUPPLEMENTAL_METRICS = (*DAILY_EXPENSE_TYPES, "deposit")

NOTES = {
    "sales": "按千牛付款日期归集订单实收款。",
    "refunds": "售后明细按退款成功日统计。聚合账户已入账退款按入账日单独列示。",
    "net": "按千牛货款收入日账单计算，等于账单收入金额减账单退款金额。其他平台费用在支出账单。",
    "withdrawn": "按聚合结算账户提现成功日期统计。",
}


def dates(first, last):
    return (str(first + timedelta(days=i)) for i in range((last - first).days + 1))


def local_stamp(stamp):
    value = datetime.fromisoformat(stamp)
    return value.astimezone(CHINA) if value.tzinfo else value.replace(tzinfo=CHINA)


def visible_day(row, today):
    return row["day"] <= today and (row["day"] == today or str(local_stamp(row["saved_at"]).date()) > row["day"])


def save_refund_cases(db, shop, rows, stamp, complete_days=()):
    saved_at = local_stamp(stamp).isoformat()
    found = defaultdict(set)
    references = set()
    for item in rows:
        day, ref = str(date.fromisoformat(item["occurred"][:10])), item["reference"]
        if not ref or type(item["amount"]) is not int or ref in references:
            raise ValueError("淘宝退款编号或金额无效")
        references.add(ref)
        found[day].add(ref)
        db.execute("""INSERT INTO taobao_refund_cases SELECT ?,?,?,?,? WHERE NOT EXISTS (
            SELECT 1 FROM taobao_days WHERE shop=? AND metric='refund_coverage' AND day=? AND limited=0 AND saved_at>?)
            ON CONFLICT(shop,reference) DO UPDATE SET day=excluded.day,data=excluded.data,saved_at=excluded.saved_at
            WHERE taobao_refund_cases.saved_at <= excluded.saved_at""",
                   (shop, ref, day, json.dumps(item, ensure_ascii=False), saved_at, shop, day, saved_at))
    for day in complete_days:
        if day >= saved_at[:10]:
            continue
        db.execute("""DELETE FROM taobao_refund_cases WHERE shop=? AND day=? AND saved_at<=?
            AND reference NOT IN (SELECT value FROM json_each(?))""",
                   (shop, day, saved_at, json.dumps(sorted(found[day]))))


def migrate_refund_snapshots(db):
    if not db.execute("SELECT 1 FROM local_state WHERE name='taobao:refund_snapshots:v2'").fetchone():
        for row in db.execute("SELECT shop,day,data,limited,saved_at FROM taobao_days WHERE metric='refunds' ORDER BY day"):
            day = date.fromisoformat(row["day"])
            items = json.loads(row["data"])
            if row["limited"] == 3:
                save_feed(db, row["shop"], "refund_cash", day, day, items, row["saved_at"])
            elif items:
                save_refund_cases(db, row["shop"], items, row["saved_at"])
            # Legacy empty sale snapshots cannot distinguish a complete scan from a checkpoint.
        db.execute("INSERT INTO local_state(name,value) VALUES ('taobao:refund_snapshots:v2','1')")
    if db.execute("SELECT 1 FROM local_state WHERE name='taobao:refund_cash:v1'").fetchone():
        return
    for row in db.execute("SELECT shop,day,data,saved_at FROM taobao_days WHERE metric='movements' ORDER BY day"):
        day = date.fromisoformat(row["day"])
        refunds = [dict(item, amount=-item["amount"]) for item in json.loads(row["data"])
                   if item.get("name") in CASH_REFUNDS and item["amount"] < 0]
        save_feed(db, row["shop"], "refund_cash", day, day, refunds, row["saved_at"])
    db.execute("INSERT INTO local_state(name,value) VALUES ('taobao:refund_cash:v1','1')")


def save_feed(db, shop, kind, first, last, rows, stamp, limited=False):
    if kind not in (*METRICS, *SUPPLEMENTAL_METRICS, "goods", "movements", "refund_clues", "refund_coverage", "refund_cash") or first > last:
        raise ValueError("淘宝同步范围无效")
    daily = {day: [] for day in dates(first, last)}
    ids = set()
    for row in rows:
        day = row["occurred"][:10]
        ref = row["reference"]
        if day not in daily or not ref or ref in ids or type(row["amount"]) is not int:
            raise ValueError("淘宝记录重复或超出查询范围")
        ids.add(ref)
        daily[day].append(row)
    observed = local_stamp(stamp)
    previous_days = {row["day"]: row for row in db.execute("""SELECT day,data,limited,saved_at FROM taobao_days
        WHERE shop=? AND metric=? AND day BETWEEN ? AND ?""", (shop, kind, str(first), str(last)))}
    updates = []
    for day, records in daily.items():
        grade = int(limited)
        previous = previous_days.get(day)
        if previous:
            old_time = local_stamp(previous["saved_at"])
            if observed < old_time:
                continue
            crossed_day = str(old_time.date()) <= day < str(observed.date())
            old_grade = previous["limited"]
            if grade > old_grade and not crossed_day:
                continue
        updates.append((shop, kind, day, json.dumps(records, ensure_ascii=False), grade, observed.isoformat()))
    db.executemany("""INSERT INTO taobao_days VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(shop,metric,day) DO UPDATE SET data=excluded.data,
        limited=excluded.limited,saved_at=excluded.saved_at""", updates)


def reconcile_month(store, shop, month, totals, today, expenses=None, expense_error=None, statement_error=False,
                    *, read_expenses=True, read_statement=True, expense_details=None):
    first, last = month_dates(month)
    opening = closing = gap = None
    with store.connect() as db:
        key = f"taobao:{shop}:month:{month}"
        previous = db.execute("SELECT value FROM local_state WHERE name=?", (key,)).fetchone()
        previous = json.loads(previous[0]) if previous else {}
        old_expense_groups = {row["name"]: row for row in previous.get("expenses") or []}
        expense_attempts = previous.get("expense_attempts", 0)
        expense_next_check = previous.get("expense_next_check")
        if not read_expenses:
            expense_error = previous.get("expense_error")
        if expenses is None or not read_expenses:
            expenses = previous.get("expenses")
        details = {name: rows for name, rows in (expense_details or {}).items()}
        for row in expenses or []:
            name = row["name"]
            if name not in details and old_expense_groups.get(name) == row and name in previous.get("expense_details", {}):
                details[name] = previous["expense_details"][name]
        if read_expenses:
            waiting = expenses is None or any((row["charge"] or row["refund"]) and row["name"] not in details for row in expenses)
            expense_attempts = min(expense_attempts + 1, 4) if waiting else 0
            expense_next_check = str(today + timedelta(days=2 ** (expense_attempts - 1))) if expense_attempts else None
        expense_state = ("available" if expenses else "empty" if expenses == [] else
                         "error" if expense_error else "pending")
        statement_next_check = str(today + timedelta(days=1)) if read_statement else previous.get("statement_next_check")
        if totals is None:
            totals = previous.get("statement")
        if not read_statement:
            statement_error = previous.get("statement_error", False)
        rows = db.execute("""SELECT day,data,saved_at FROM taobao_days
            WHERE shop=? AND metric='movements' AND day BETWEEN ? AND ?
            ORDER BY day""", (shop, str(first), str(last))).fetchall()
        rows = [row for row in rows if str(local_stamp(row["saved_at"]).date()) > row["day"]]
        if totals is None:
            message = ("等待千牛发布聚合结算月账单" if today.day < 10 and (today - last).days < 10
                       else "暂无该月的聚合结算汇总")
            if statement_error:
                message = "暂未读到千牛聚合结算月账单"
            state = "waiting"
        elif [row["day"] for row in rows] != list(dates(first, last)):
            message, state = "聚合结算逐日流水未齐", "missing"
        else:
            movements = [item for row in rows for item in json.loads(row["data"])]
            income = sum(item.get("income", max(item["amount"], 0)) for item in movements)
            expense = sum(item.get("expense", max(-item["amount"], 0)) for item in movements)
            prior_month = (first - timedelta(days=1)).strftime("%Y-%m")
            prior = db.execute("SELECT value FROM local_state WHERE name=?",
                               (f"taobao:{shop}:month:{prior_month}",)).fetchone()
            prior_statement = (json.loads(prior[0]).get("statement") or {}) if prior else {}
            opening = totals.get("opening")
            if opening is None:
                opening = prior_statement.get("closing")
            closing = totals.get("closing")
            if opening is not None and closing is not None:
                gap = opening + income - expense - closing
            if (len(movements), income, expense) != (totals["count"], totals["income"], totals["expense"]):
                message, state = "聚合结算月汇总与逐笔流水有差异", "mismatch"
            elif gap is None:
                message, state = "聚合账户收支合计已核对，等待期初或期末余额", "balance_pending"
            elif gap:
                message, state = "聚合结算账户期初和期末余额存在差额", "mismatch"
            else:
                message, state = "聚合结算账户收支及期初期末余额已核对，其他渠道待核实", "matched"
        if totals is not None:
            closing = totals.get("closing")
            if opening is None:
                opening = totals.get("opening")
        value = dict(state=state, scope="aggregate_account", message=message, statement=totals, expenses=expenses,
                     expense_details=details,
                     expense_state=expense_state, expense_error=expense_error, expense_attempts=expense_attempts,
                     expense_next_check=expense_next_check, statement_next_check=statement_next_check,
                     statement_error=statement_error, opening=opening, closing=closing, balance_gap=gap)
        store.note(db, key, json.dumps(value, ensure_ascii=False))
    return value


def fee_reconciliation(db, shop, month, groups, details, today, category, offset):
    if groups is None:
        return dict(groups=[], entries=[], more=False, label="待核对", message="", **dict.fromkeys(
            ("charge", "refund", "matched_charge", "matched_refund", "pending_charge", "pending_refund")))
    lines = [(name, row) for name, rows in details.items() for row in rows]

    def bill_key(row):
        field = "payment_ref" if row.get("payment_ref") else "merchant_ref"
        return field, row.get(field), row["direction"], row["amount"]

    def order_fee_key(name, row):
        if "聚合结算" in row.get("channel", "") and row.get("order") and row.get("bill_day"):
            return row["order"], name, row["direction"], row["amount"], row["bill_day"]
        return None

    bill_counts = defaultdict(int)
    order_counts = defaultdict(int)
    for name, row in lines:
        bill_counts[bill_key(row)] += 1
        key = order_fee_key(name, row)
        if key:
            order_counts[key] += 1
    references = [{ref for kind, ref, _, _ in bill_counts if kind == field and ref} for field in ("payment_ref", "merchant_ref")]
    orders = {order for order, *_ in order_counts}
    movements = defaultdict(list)
    activity_by_order = defaultdict(list)
    if any(references) or orders:
        candidates = db.execute("""SELECT t.day,t.saved_at,j.value FROM taobao_days t, json_each(t.data) j
            WHERE t.shop=? AND t.metric='movements'
            AND (json_extract(j.value,'$.payment_ref') IN (SELECT value FROM json_each(?))
             OR json_extract(j.value,'$.merchant_ref') IN (SELECT value FROM json_each(?))
             OR (t.day LIKE ? AND json_extract(j.value,'$.order') IN (SELECT value FROM json_each(?))))""",
                                (shop, *(json.dumps(sorted(refs)) for refs in references), month + "-%", json.dumps(sorted(orders))))
        for candidate in candidates:
            if not visible_day(candidate, today):
                continue
            cash = json.loads(candidate["value"])
            income, expense = cash.get("income", 0), cash.get("expense", 0)
            if bool(income) == bool(expense) or cash.get("classification") == "transfer" or cash.get("name") in CASH_REFUNDS | {"交易收款"}:
                continue
            direction = "charge" if expense else "refund"
            for field in ("payment_ref", "merchant_ref"):
                if cash.get(field):
                    movements[(field, cash[field], direction, expense or income)].append(cash)
            if cash.get("order") in orders and cash.get("name") in {"扣款", "扣款退回", "合作费用扣款", "合作费用扣款退回"}:
                fee_names = [name for name in details if name in (cash.get("description") or "")]
                if len(fee_names) == 1:
                    key = cash["order"], fee_names[0], direction, expense or income, candidate["day"]
                    activity_by_order[key].append(cash)
    proposals = {}
    cash_counts = defaultdict(int)
    for index, (name, row) in enumerate(lines):
        if row.get("other_account"):
            continue
        key = bill_key(row)
        candidates = movements.get(key, [])
        if len(candidates) == bill_counts[key] == 1:
            proposals[index] = candidates[0], "编号匹配"
        elif not candidates:
            order_key = order_fee_key(name, row)
            order_entries = activity_by_order.get(order_key, [])
            if len(order_entries) == order_counts[order_key] == 1:
                proposals[index] = order_entries[0], "订单、费用、日期和金额匹配"
        if index in proposals:
            cash_counts[proposals[index][0]["reference"]] += 1
    matched_amounts = defaultdict(int)
    entries = []
    for index, (name, row) in enumerate(lines):
        match, method = proposals.get(index, (None, ""))
        if match and cash_counts[match["reference"]] != 1:
            match = None
        if match:
            matched_amounts[(name, row["direction"])] += row["amount"]
        if name == category:
            entries.append(dict(name=name, direction=row["direction"], amount=row["amount"], bill_month=month,
                                posted_at=match["occurred"] if match else None, matched=match is not None,
                                channel=row.get("channel", ""), bill_day=row.get("bill_day"),
                                match_basis=method if match else "",
                                reference=(row.get("reference") or "")[-8:]))
    results = []
    for item in groups:
        name = item["name"]
        matched_charge = matched_amounts[(name, "charge")]
        matched_refund = matched_amounts[(name, "refund")]
        label = ("已匹配" if (item["charge"], item["refund"]) == (matched_charge, matched_refund) else
                 "待匹配账户流水" if name in details else "待同步费用明细")
        results.append(dict(item, matched_charge=matched_charge, matched_refund=matched_refund, label=label))
    totals = {field: sum(row[field] for row in results) for field in ("charge", "refund", "matched_charge", "matched_refund")}
    for field in ("charge", "refund"):
        totals[f"pending_{field}"] = totals[field] - totals[f"matched_{field}"]
    pending = totals["pending_charge"] or totals["pending_refund"]
    entries.sort(key=lambda row: (row["posted_at"] or row["bill_day"] or "", row["reference"]), reverse=True)
    return dict(**totals, groups=results, entries=entries[offset:offset + 30], more=len(entries) > offset + 30,
                label="费用待核对" if pending else "已核对账单费用",
                message="优先按共同明细编号匹配。聚合账户也可按订单、费用类型、收支方向、日期和金额唯一对应。" if groups else "")


def supplemental_report(db, shop, first, last, today, monthly_expenses, deposit_offset):
    observed = defaultdict(set)
    entries = defaultdict(list)
    for row in db.execute("""SELECT metric,day,data,saved_at FROM taobao_days
            WHERE shop=? AND day BETWEEN ? AND ? AND metric IN ('expense_daily_general','expense_daily_logistics','deposit')
            ORDER BY day DESC""", (shop, str(first), str(last))):
        if visible_day(row, today):
            observed[row["metric"]].add(row["day"])
            entries[row["metric"]].extend(json.loads(row["data"]))
    month_days = (last - first).days + 1
    daily = []
    for metric, label in DAILY_EXPENSE_TYPES.items():
        known = len(observed[metric])
        logistics = metric == "expense_daily_logistics"
        categories = defaultdict(lambda: defaultdict(int))
        rows = entries[metric]
        day_totals = {day: {"charge": 0, "refund": 0, "amount": 0} for day in observed[metric]}
        for item in rows:
            totals = categories[item["name"]]
            day = day_totals[item["occurred"][:10]]
            totals["amount"] += item["amount"]
            day["amount"] += item["amount"]
            if not logistics:
                totals["charge"] += item["charge"]
                totals["refund"] += item["refund"]
                day["charge"] += item["charge"]
                day["refund"] += item["refund"]
        groups = [dict(amounts, name=name) for name, amounts in sorted(categories.items())]
        if not logistics and known == month_days and monthly_expenses is not None:
            monthly = {row["name"]: row for row in monthly_expenses}
            for category in groups:
                bill = monthly.get(category["name"])
                if bill:
                    category.update(charge_gap=category["charge"] - bill["charge"], refund_gap=category["refund"] - bill["refund"])
        daily.append(dict(label=label, days=known, amount=sum(row["amount"] for row in rows) if known else None,
                          charge=sum(row["charge"] for row in rows) if known and not logistics else None,
                          refund=sum(row["refund"] for row in rows) if known and not logistics else None,
                          logistics=logistics, groups=groups,
                          daily=[dict(day_totals[day], date=day) for day in sorted(day_totals, reverse=True)]))

    deposit = sorted(entries["deposit"], key=lambda item: item["occurred"], reverse=True)
    def refund_key(item):
        return item["occurred"][:10], item.get("order"), abs(item["amount"])

    postings = defaultdict(int)
    for item in deposit:
        if item["classification"] == "refund" and item["amount"] < 0 and item.get("order"):
            postings[refund_key(item)] += 1
    confirmed = defaultdict(int)
    if postings:
        orders = sorted({order for _, order, _ in postings})
        for row in db.execute("""SELECT data FROM taobao_refund_cases WHERE shop=? AND day BETWEEN ? AND ?
              AND json_extract(data,'$.order') IN (SELECT value FROM json_each(?))""",
                              (shop, str(first), str(last), json.dumps(orders))):
            confirmed[refund_key(json.loads(row["data"]))] += 1
    totals = defaultdict(int)
    matched_refunds = 0
    shown = []
    for item in deposit:
        group, amount = item["classification"], item["amount"]
        totals[(group, "in" if amount >= 0 else "out")] += abs(amount)
        matched = group == "refund" and amount < 0 and postings[refund_key(item)] == confirmed[refund_key(item)] == 1
        if matched:
            matched_refunds -= amount
        shown.append(dict(occurred=item["occurred"], name=item["name"], amount=amount, balance=item["balance"],
                          operation=item["operation"], classification=group, order_label=item.get("order_label", ""), linked_refund=matched))
    deposit_days = len(observed["deposit"])
    result = dict(days=deposit_days, count=len(deposit), closing=deposit[0]["balance"] if deposit else None,
                  through=deposit[0]["occurred"] if deposit else None, entries=shown[deposit_offset:deposit_offset + 30],
                  more=len(shown) > deposit_offset + 30, matched_refunds=matched_refunds if deposit_days else None)
    for key, group, direction in (("compensation", "compensation", "out"), ("compensation_returns", "compensation", "in"),
                                  ("refunds", "refund", "out"), ("recharge", "transfer", "in"),
                                  ("returned", "transfer", "out"), ("unclassified_out", "unclassified", "out")):
        result[key] = totals[(group, direction)] if deposit_days else None
    return daily, result


def reconciliation_report(store, month, offset=0, fee_category="", fee_offset=0, deposit_offset=0):
    today = now().date()
    month = month or today.strftime("%Y-%m")
    first, last = month_dates(month, allow_current=True)
    identity = json.loads(store.local("taobao:identity", "{}"))
    shop = identity.get("id", "")
    monthly = json.loads(store.local(f"taobao:{shop}:month:{month}", "{}"))
    groups = defaultdict(int)
    unknown = []
    refund_clues = []
    goods_days = 0
    movement_days = 0
    withdrawal_days = 0
    with store.connect() as db:
        for row in db.execute("""SELECT metric,day,data,saved_at FROM taobao_days
                WHERE shop=? AND metric IN ('goods','movements','withdrawn','refund_clues') AND day BETWEEN ? AND ? ORDER BY day DESC""",
                              (shop, str(first), str(min(last, today)))):
            if not visible_day(row, str(today)):
                continue
            records = json.loads(row["data"])
            if row["metric"] == "withdrawn":
                withdrawal_days += 1
                groups["withdrawn"] += sum(record["amount"] for record in records)
                continue
            if row["metric"] == "refund_clues":
                refund_clues.extend({key: record.get(key) for key in ("occurred", "amount", "order_label", "reference")}
                                    for record in records)
                continue
            if row["metric"] == "goods":
                goods_days += 1
                for record in records:
                    groups["goods"] += record["amount"]
                    groups["goods_income"] += record.get("income", 0)
                    groups["goods_refund"] += record.get("refund", 0)
                continue
            movement_days += 1
            for record in records:
                groups["account_income"] += record.get("income", max(record["amount"], 0))
                groups["account_expense"] += record.get("expense", max(-record["amount"], 0))
                label = record.get("classification", "unclassified")
                groups[label] += record["amount"]
                if label == "settlement":
                    groups["operating_income"] += record.get("income", max(record["amount"], 0))
                    groups["operating_expense"] += record.get("expense", max(-record["amount"], 0))
                if label == "unclassified":
                    unknown.append({key: record.get(key) for key in ("occurred", "name", "amount", "order_label", "reference", "description")})
        if refund_clues:
            matched = known_refund_references(db, shop, {row["reference"] for row in refund_clues})
            refund_clues = [row for row in refund_clues if row["reference"] not in matched]
        fees = fee_reconciliation(db, shop, month, monthly.get("expenses"), monthly.get("expense_details", {}),
                                  str(today), fee_category, fee_offset)
        daily_expenses, deposit = supplemental_report(db, shop, first, last, str(today), monthly.get("expenses"), deposit_offset)
    complete = last < today and goods_days == movement_days == (last - first).days + 1
    statement = monthly.get("statement") or {}
    account = dict(opening=monthly.get("opening"), closing=monthly.get("closing"), gap=monthly.get("balance_gap"),
                   income=statement.get("income", groups["account_income"] if movement_days else None),
                   expense=statement.get("expense", groups["account_expense"] if movement_days else None),
                   withdrawn=groups["withdrawn"] if withdrawal_days else None, withdrawal_days=withdrawal_days)
    return dict(month=month, state=monthly.get("state", "waiting"), message=monthly.get("message", "等待月度核对"),
                shop=identity.get("name"), account=account, fees=fees, daily_expenses=daily_expenses, deposit=deposit,
                goods=groups["goods"] if goods_days else None, operating=groups["settlement"] if movement_days else None,
                goods_income=groups["goods_income"] if goods_days else None,
                goods_refund=groups["goods_refund"] if goods_days else None,
                operating_income=groups["operating_income"] if movement_days else None,
                operating_expense=groups["operating_expense"] if movement_days else None,
                transfers=groups["transfer"] if movement_days else None, unknown_total=groups["unclassified"],
                scope_gap=groups["goods"] - groups["settlement"] if complete else None,
                goods_days=goods_days, movement_days=movement_days, month_days=(last - first).days + 1,
                expenses=monthly.get("expenses"), expense_error=monthly.get("expense_error"),
                expense_state=monthly.get("expense_state", "available" if monthly.get("expenses") else
                                          "empty" if monthly.get("expenses") == [] else "pending"),
                statement=monthly.get("statement"),
                opening=monthly.get("opening"), closing=monthly.get("closing"),
                balance_gap=monthly.get("balance_gap"), unknown_count=len(unknown),
                refund_clue_count=len(refund_clues), refund_clues=refund_clues[:30],
                entries=unknown[offset:offset + 30], more=len(unknown) > offset + 30)


def known_refund_references(db, shop, references):
    return {row[0] for row in db.execute("""SELECT reference FROM taobao_refund_cases
        WHERE shop=? AND reference IN (SELECT value FROM json_each(?))""", (shop, json.dumps(sorted(references))))}


def report(store, start, end, detail="", offset=0, limit=30):
    if detail and detail not in METRICS:
        raise ValueError("未知经营指标")
    identity = json.loads(store.local("taobao:identity", "{}"))
    shop = identity.get("id", "")
    day_rows = {day: dict(date=day, **dict.fromkeys(METRICS)) for day in dates(start, end)}
    today = str(now().date())
    coverage = {kind: {} for kind in METRICS}
    entries = []
    with store.connect() as db:
        rows = db.execute("""SELECT metric,day,data,limited,saved_at FROM taobao_days
            WHERE shop=? AND day BETWEEN ? AND ? AND metric IN ('sales','goods','withdrawn','refund_coverage','refund_cash') ORDER BY day""",
                          (shop, str(start), str(end))).fetchall()
        movements = db.execute("""SELECT day,data,saved_at FROM taobao_days
            WHERE shop=? AND day BETWEEN ? AND ? AND metric='movements'""", (shop, str(start), str(end)))
        pending = sum(movement.get("classification") == "unclassified"
                      for cash_day in movements if visible_day(cash_day, today) for movement in json.loads(cash_day["data"]))
        refunds = defaultdict(list)
        for item in db.execute("SELECT day,data FROM taobao_refund_cases WHERE shop=? AND day BETWEEN ? AND ?",
                               (shop, str(start), str(min(end, date.fromisoformat(today))))):
            refunds[item["day"]].append(json.loads(item["data"]))
    posted_cash = {}
    for row in rows:
        kind, day = row["metric"], row["day"]
        if kind == "goods":
            kind = "net"
        # A snapshot taken on the current day cannot prove coverage after midnight.
        if not visible_day(row, today):
            continue
        data = json.loads(row["data"])
        if kind == "refund_coverage":
            coverage["refunds"][day] = row["limited"]
            continue
        if kind == "refund_cash":
            posted_cash[day] = sum(item["amount"] for item in data)
            day_rows[day]["posted_refunds"] = posted_cash[day]
            continue
        day_rows[day][kind] = sum(item["amount"] for item in data)
        coverage[kind][day] = row["limited"]
        if kind == detail:
            entries.extend(data)
    for day in day_rows:
        if day in refunds or coverage["refunds"].get(day) == 0:
            grade = coverage["refunds"].setdefault(day, 2)
            day_rows[day]["refunds"] = sum(item["amount"] for item in refunds[day])
            if grade:
                day_rows[day].setdefault("incomplete", []).append("refunds")
            if detail == "refunds":
                entries.extend(refunds[day])
    metrics = {}
    for kind in METRICS:
        known = {day: grade for day, grade in coverage[kind].items() if day_rows[day][kind] is not None}
        metrics[kind] = dict(value=sum(day_rows[d][kind] for d in known) if known else None,
                             missing=len(day_rows) - len(known), missing_dates=[day for day in day_rows if day not in known],
                             through=max(known, default=None),
                             partial=today in known, limited=any(known.values()),
                             limited_note=("已核实退款 · 数据未齐" if kind == "refunds"
                                           else "仅已覆盖渠道"))
    metrics["refunds"].update(posted_value=sum(posted_cash.values()) if posted_cash else None,
                              posted_days=len(posted_cash), posted_total_days=len(day_rows))
    balance = json.loads(store.local(f"taobao:{shop}:balance", "{}"))
    month = str(start)[:7]
    monthly = json.loads(store.local(f"taobao:{shop}:month:{month}", "{}"))
    month_matched = (start.day == 1 and (end + timedelta(days=1)).day == 1 and
                     month == str(end)[:7] and str(end) < today and monthly.get("state") == "matched")
    entries.sort(key=lambda row: row["occurred"].replace("T", " ", 1), reverse=True)
    shown = entries[offset:offset + limit]
    orders = {item["order"] for item in shown if item.get("order")}
    if orders:
        related = defaultdict(dict)
        with store.connect() as db:
            links = db.execute("""SELECT t.metric,t.day,t.saved_at,j.value FROM taobao_days t, json_each(t.data) j
                WHERE t.shop=? AND t.metric IN ('sales','net')
                AND json_extract(j.value,'$.order') IN (SELECT value FROM json_each(?))""",
                               (shop, json.dumps(sorted(orders))))
            for row in links:
                if not visible_day(row, today):
                    continue
                item = json.loads(row["value"])
                bucket = related[item["order"]]
                kind = "aggregate_net" if row["metric"] == "net" else row["metric"]
                bucket[kind] = bucket.get(kind, 0) + item["amount"]
            for row in db.execute("""SELECT data FROM taobao_refund_cases WHERE shop=? AND day<=?
                AND json_extract(data, '$.order') IN (SELECT value FROM json_each(?))""",
                                  (shop, today, json.dumps(sorted(orders)))):
                item = json.loads(row["data"])
                bucket = related[item["order"]]
                bucket["refunds"] = bucket.get("refunds", 0) + item["amount"]
        for item in shown:
            if item.get("order"):
                item["chain"] = related[item["order"]]
    return dict(start=str(start), end=str(end), today=today, shop=identity or {"name": "淘宝", "platform": 1},
                metrics=metrics, days=list(day_rows.values()), coverage=coverage,
                balance=balance.get("amount") if balance.get("at", "")[:10] == str(end) else None,
                current_balance=balance.get("amount"), balance_at=balance.get("at"),
                synced_at=max((r["saved_at"] for r in rows), default=""),
                month_verified=month_matched and monthly.get("scope") == "platform",
                aggregate_month_verified=month_matched and monthly.get("balance_gap") == 0,
                month_note=monthly.get("message") if month == str(end)[:7] else None,
                detail_basis=NOTES.get(detail, ""),
                coverage_note="货款净到账对照千牛日账单。可提现余额和提现对应聚合结算账户。" +
                (f"所选日期有 {pending} 笔资金流水待归类。" if pending else ""),
                entries=shown, more=len(entries) > offset + limit)
