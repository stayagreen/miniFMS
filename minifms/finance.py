"""Range-based merchant dashboard built from independently dated source records."""

import json
from collections import defaultdict
from datetime import date, timedelta

from .config import now
from .settlement import month_dates, source_id, summarize, valid_ref


SCHEMA = """
CREATE TABLE IF NOT EXISTS finance_sources (
    shop TEXT NOT NULL, kind TEXT NOT NULL, month TEXT NOT NULL, through TEXT NOT NULL,
    saved_at TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY (shop, kind, month)
);
"""
METRICS = ("sales", "refunds", "net", "withdrawn")


def finance_dates(query, today):
    yesterday = today - timedelta(days=1)
    first = today.replace(day=1)
    prior = first - timedelta(days=1)
    ranges = {
        "today": (today, today), "yesterday": (yesterday, yesterday),
        "week": (today - timedelta(days=7), yesterday), "month": (first, today),
        "previous": (prior.replace(day=1), prior), "30": (today - timedelta(days=29), today),
    }
    key = query.get("range", ["week"])[0]
    if key == "custom":
        try:
            start, end = (date.fromisoformat(query[field][0]) for field in ("start", "end"))
        except (KeyError, ValueError):
            raise ValueError("请选择有效的开始和结束日期") from None
    elif key in ranges:
        start, end = ranges[key]
    else:
        raise ValueError("无效的日期范围")
    if not date(2026, 4, 1) <= start <= end <= today or (end - start).days >= 366:
        raise ValueError("请选择 2026 年 4 月起、最长 366 天且不晚于今天的范围")
    return start, end


def save_activity(store, shop, kind, first, through, data):
    if not valid_ref(shop) or kind not in {"sales", "withdrawn", "wallet"}:
        raise ValueError("经营数据来源无效")
    stamp = now().isoformat(timespec="seconds")
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if kind == "sales":
            previous = db.execute("SELECT data,through FROM finance_sources WHERE shop=? AND kind=? AND month=?",
                                  (shop, kind, str(first)[:7])).fetchone()
            if previous:
                days = {row[0]: row for row in json.loads(previous["data"])}
                for row in data:
                    old = days.get(row[0], [None] * 5)
                    days[row[0]] = [new if new is not None else old[index] for index, new in enumerate(row)]
                data = [days[key] for key in sorted(days)]
                through = max(str(through), previous["through"])
        db.execute("""INSERT INTO finance_sources VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(shop,kind,month) DO UPDATE SET through=excluded.through,
            saved_at=excluded.saved_at,data=excluded.data
            WHERE finance_sources.through <= excluded.through""",
                   (shop, kind, str(first)[:7], str(through), stamp, json.dumps(data, ensure_ascii=False)))


def latest_shop(store):
    with store.connect() as db:
        row = db.execute("""SELECT shop, json_extract(data,'$.shop.name') AS name FROM (
              SELECT shop, saved_at, data FROM settlement_snapshots
              UNION ALL SELECT shop, saved_at, data FROM settlement_previews WHERE platform=56
            ) ORDER BY saved_at DESC LIMIT 1""").fetchone()
    return {"id": row["shop"], "name": row["name"]} if row else None


def wallet_days(snapshot):
    groups = defaultdict(list)
    for row in snapshot["wallet"]:
        groups[row["occurred"][:10]].append(row)
    return groups


def order_entries(db, shop, metric, start, end):
    number = next((row[0] for row in db.execute("SELECT number FROM shops WHERE platform=56")
                   if source_id(row[0]) == shop), None)
    if not number:
        return {}
    if metric == "sales":
        sql = """SELECT paid_at AS occurred, number AS order_no, paid AS amount, NULL AS paid_at
            FROM orders WHERE shop=? AND paid_at>=? AND paid_at<? AND paid>0"""
    else:
        sql = """SELECT r.occurred,r.order_no,r.amount,o.paid_at FROM refunds r
            LEFT JOIN orders o ON o.shop=r.shop AND o.number=r.order_no
            WHERE r.shop=? AND r.occurred>=? AND r.occurred<? AND r.status=5"""
    grouped = defaultdict(list)
    for row in db.execute(sql, (number, str(start), str(end + timedelta(days=1)))):
        stamp = row["occurred"]
        grouped[stamp[:10]].append(dict(
            occurred=stamp, name="订单支付" if metric == "sales" else "退款成功", amount=row["amount"],
            order=source_id(row["order_no"]), order_date=row["paid_at"][:10] if row["paid_at"] else None,
        ))
    return grouped


def finance_report(store, start, end, shop="", detail="", offset=0, limit=30):
    if detail and detail not in METRICS:
        raise ValueError("未知经营指标")
    if not valid_ref(shop, required=False):
        raise ValueError("结算店铺标识无效")
    identity = latest_shop(store)
    shop = shop or (identity["id"] if identity else "")
    today = now().date()
    today_iso = str(today)
    days = {str(start + timedelta(days=i)): dict.fromkeys(METRICS)
            for i in range((end - start).days + 1)}
    month_names = sorted({d[:7] for d in days})
    saved = {}
    month_sales = {}
    wallet_data = {}
    complete_months = set()
    balances = {}
    entries = []
    with store.connect() as db:
        order_details = order_entries(db, shop, detail, start, end) if detail in {"sales", "refunds"} else {}
        activity = db.execute("""SELECT * FROM finance_sources WHERE shop=? AND month BETWEEN ? AND ?""",
                              (shop, month_names[0], month_names[-1])).fetchall()
        snapshots = db.execute("""SELECT month, saved_at, data, 1 AS closed FROM settlement_snapshots
            WHERE shop=? AND month BETWEEN ? AND ?
            UNION ALL SELECT month,saved_at,data,0 FROM settlement_previews
            WHERE platform=56 AND shop=? AND month BETWEEN ? AND ? ORDER BY closed DESC""",
                               (shop, month_names[0], month_names[-1], shop, month_names[0], month_names[-1])).fetchall()
    for row in snapshots:
        month = row["month"]
        if month in wallet_data:
            continue
        snapshot = summarize(json.loads(row["data"]))
        if (row["closed"] and not snapshot["verified"]) or (not row["closed"] and not snapshot["through"]):
            continue
        finish = snapshot["through"] or str(month_dates(month)[1])
        wallet_data[month] = (str(month_dates(month, allow_current=True)[0]), finish, snapshot, row["saved_at"])
        if row["closed"]:
            complete_months.add(month)
            month_sales[month] = snapshot["sales"]

    for row in activity:
        kind, month = row["kind"], row["month"]
        payload = json.loads(row["data"])
        if kind == "sales":
            for item in payload:
                stamp, gross, refund, count = item[:4]
                if stamp < today_iso and len(item) > 4 and not item[4]:
                    continue
                if stamp not in days:
                    continue
                days[stamp].update(sales=gross, refunds=refund)
                for metric, amount in (("sales", gross), ("refunds", refund)):
                    if amount is not None:
                        saved[metric] = max(saved.get(metric, ""), row["saved_at"])
                    if detail == metric and amount:
                        records = order_details.get(stamp, ())
                        if records and sum(record["amount"] for record in records) == amount:
                            entries.extend(records)
                        else:
                            entries.append(dict(occurred=stamp, name="支付日汇总" if metric == "sales" else "退款成功日汇总",
                                                amount=amount, count=count if metric == "sales" else None))
        elif kind == "withdrawn":
            until = row["through"]
            if until < today_iso and until == row["saved_at"][:10]:
                until = str(date.fromisoformat(until) - timedelta(days=1))
            observed = [key for key in days if key[:7] == month and key <= until]
            for key in observed:
                days[key]["withdrawn"] = 0
            if observed:
                saved[kind] = max(saved.get(kind, ""), row["saved_at"])
            for item in payload:
                stamp = item["occurred"][:10]
                if stamp in days and stamp <= until:
                    days[stamp][kind] += item["amount"]
                    if detail == kind:
                        entries.append(item)
        elif kind == "wallet" and month not in complete_months:
            until = row["through"]
            if until < today_iso and until == row["saved_at"][:10]:
                until = str(date.fromisoformat(until) - timedelta(days=1))
            wallet_data["wallet:" + month] = (payload.get("from", row["through"]), until, payload, row["saved_at"])

    for first, last, snapshot, stamp in wallet_data.values():
        movements = wallet_days(snapshot)
        balance = snapshot["opening"]
        day = date.fromisoformat(first)
        while str(day) <= last:
            key = str(day)
            rows = movements.get(key, [])
            if rows:
                balance = rows[0]["balance"]
            if key in days and days[key]["net"] is None:
                operating = [row for row in rows if row["classification"] == "settlement"]
                days[key]["net"] = sum(row["income"] - row["expense"] for row in operating)
                balances[key] = balance
                saved["net"] = max(saved.get("net", ""), stamp)
                if detail == "net":
                    entries.extend(dict(occurred=row["occurred"], name=row["label"], amount=row["income"] - row["expense"],
                                        reference=row["reference"], order=row["order"], balance=row["balance"])
                                   for row in operating)
            day += timedelta(days=1)

    metrics = {}
    for kind in METRICS:
        missing = [key for key, values in days.items() if values[kind] is None]
        available = [values[kind] for values in days.values() if values[kind] is not None]
        total = sum(available)
        covered_by_month = 0
        if kind in {"sales", "refunds"}:
            for month, totals in month_sales.items():
                first, last = month_dates(month)
                missing_in_month = [key for key in missing if key.startswith(month)]
                if start <= first and last <= end and missing_in_month:
                    total -= sum(values[kind] or 0 for key, values in days.items() if key.startswith(month))
                    total += totals["paid" if kind == "sales" else "refund_by_date"]
                    missing = [key for key in missing if not key.startswith(month)]
                    covered_by_month += len(missing_in_month)
        metrics[kind] = dict(value=total if available or covered_by_month else None,
                             missing=len(missing), missing_dates=missing,
                             through=max((key for key in days if key not in missing), default=None),
                             partial=days.get(today_iso, {}).get(kind) is not None)
    if detail and metrics[detail]["value"] is None:
        entries = []
    entries.sort(key=lambda row: row["occurred"].replace("T", " ", 1), reverse=True)
    return dict(start=str(start), end=str(end), today=today_iso, shop=identity, metrics=metrics,
                days=[dict(date=key, **values) for key, values in days.items()],
                balance=balances.get(str(end)), synced_at=max(saved.values(), default=""),
                month_verified=len(month_names) == 1 and month_names[0] in complete_months
                and start.day == 1 and end == month_dates(month_names[0])[1],
                detail_basis={"sales": "来自千帆支付日报。", "refunds": "来自千帆退款成功日报。原订单关联在有逐单凭证时显示。",
                              "net": "含实际退款冲回和扣费。", "withdrawn": "平台已确认提现成功。"}.get(detail, ""),
                entries=entries[offset:offset + limit], more=len(entries) > offset + limit)


def sync_calendar(store, month, status, demo=False, *, report_loader=None, platform=56):
    today = now().date()
    month = month or today.strftime("%Y-%m")
    first, last = month_dates(month, allow_current=True)
    end = min(last, today)
    report = report_loader(first, end) if report_loader else (
        demo_finance_report if demo else finance_report)(store, first, end)
    shop = report["shop"]
    saved = json.loads(store.local(f"finance:{shop['id']}:issues", "{}")) if shop and not demo and platform == 56 else {}
    sources = {"sales": {"sales", "today"}, "refunds": {"sales", "today"}, "net": {"wallet"},
               "withdrawn": {"withdrawn"}}
    calendar = []
    for row in report["days"]:
        day = row["date"]
        metrics = {}
        for metric, kinds in sources.items():
            relevant = [issue for issue in saved.values() if issue["kind"] in kinds and issue["start"] <= day <= issue["end"]]
            issue = next((issue for issue in relevant if issue["login_required"]), relevant[-1] if relevant else None)
            if row[metric] is not None:
                state, message = ("partial", "已取得今天的数据，还会更新") if day == str(today) else ("done", "已同步")
            elif status.get("login_required") or (issue and issue["login_required"]):
                state, message = "error", "请在电脑端登录" + ("千牛" if platform == 1 else "千帆")
            elif issue and issue["waiting"]:
                state, message = "waiting", issue["message"]
            elif issue and issue["attempts"] >= 2:
                state, message = "error", issue["message"]
            else:
                state, message = "missing", issue["message"] if issue else "待同步"
            metrics[metric] = dict(state=state, message=message)
        states = {item["state"] for item in metrics.values()}
        state = "error" if "error" in states else "done" if states == {"done"} else (
            "partial" if states & {"done", "partial"} else "missing")
        calendar.append(dict(date=day, state=state, metrics=metrics))
    finished_days = sum(item["date"] < str(today) for item in calendar)
    full = sum(item["state"] == "done" for item in calendar)
    return dict(month=month, today=str(today), shop=shop, days=calendar, complete=full, closed_days=finished_days,
                month_verified=report["month_verified"], synced_at=report["synced_at"])


def demo_finance_report(store, start, end, detail="", offset=0):
    if detail and detail not in METRICS:
        raise ValueError("未知经营指标")
    today = now().date()
    first = today - timedelta(days=34)
    dashboard = store.dashboard(start, end, "demo-xhs")
    series = [dict(date=row["date"], sales=row["paid"], refunds=row["refund"],
                   net=row["bill_income"] - row["bill_expense"], withdrawn=None)
              for row in dashboard["daily"]]
    for row in series:
        if row["date"] < str(first):
            row.update(dict.fromkeys(METRICS))
    metrics = {}
    for metric in METRICS:
        covered = [row for row in series if row[metric] is not None]
        metrics[metric] = dict(value=sum(row[metric] for row in covered) if covered else None,
                               through=covered[-1]["date"] if covered else None, missing=len(series) - len(covered),
                               partial=bool(covered and covered[-1]["date"] == str(today)))
    entries = []
    if detail:
        entries = [dict(occurred=row["date"], name="每日汇总", amount=row[detail])
                   for row in reversed(series) if row[detail]]
    return dict(start=str(start), end=str(end), today=str(today), shop={"name": "海奇灯饰 · 演示"},
                metrics=metrics, days=series, balance=None, synced_at="", month_verified=False,
                entries=entries[offset:offset + 30], more=len(entries) > offset + 30)
