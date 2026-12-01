"""Refresh dashboard sources through the same authenticated settlement browser."""

import json
import logging
from collections import defaultdict
from datetime import datetime, timedelta

from .finance import latest_shop, save_activity
from .settlement import month_dates
from .xhs_cdp import (LoginRequired, collect_sales_days, collect_sales_today,
                      collect_statement, collect_wallet_recent, collect_withdrawals, open_page)


def sync_finance(store, scope, at, stop, refresh=None):
    shop = latest_shop(store)
    if not shop or (scope.shop and scope.shop != shop["id"]):
        return
    shop_id = shop["id"]
    today = at.date()
    month = today.strftime("%Y-%m")
    yesterday = today - timedelta(days=1)
    recent = yesterday.strftime("%Y-%m")
    with store.connect() as db:
        months = [row[0] for row in db.execute(
            "SELECT month FROM settlement_snapshots WHERE shop=? ORDER BY month DESC", (shop_id,))]
        saved = {(row["kind"], row["month"]): row for row in db.execute(
            "SELECT kind,month,through,saved_at,data FROM finance_sources WHERE shop=?", (shop_id,))}
    tasks = []
    history = []
    for target in dict.fromkeys([recent, *months]):
        first, last = month_dates(target, allow_current=True)
        last = min(last, yesterday)
        row = saved.get(("sales", target))
        available = {item[0] for item in json.loads(row["data"])
                     if item[1] is not None and item[2] is not None and (len(item) < 5 or item[4])} if row else set()
        wanted = {str(first + timedelta(days=step)) for step in range((last - first).days + 1)}
        if not wanted <= available or (row and target == recent and datetime.fromisoformat(row["saved_at"]).date() < today):
            if first <= last:
                (tasks if target == recent else history).append(("sales", first, last))
    for kind in ("withdrawn", "wallet", "today"):
        row = saved.get(("sales" if kind == "today" else kind, month))
        last_at = datetime.fromisoformat(row["saved_at"]) if row and row["through"] == str(today) else None
        if not last_at or at - last_at >= timedelta(hours=1):
            tasks.append((kind, today.replace(day=1), today))
    tasks += history
    if refresh:
        begin, finish = refresh
        selected = sorted({(begin + timedelta(days=i)).strftime("%Y-%m")
                           for i in range((finish - begin).days + 1)})
        tasks = [("withdrawn", begin, finish)]
        for target in selected:
            first, last = month_dates(target, allow_current=True)
            if first <= yesterday:
                tasks.append(("sales", first, min(last, yesterday)))
            cash_start = max(first, begin)
            cash_end = min(last, finish)
            tasks.append(("wallet", cash_start, cash_end))
        if finish == today:
            tasks.append(("today", today.replace(day=1), today))
        months = sorted(set(months) | set(selected))
    retry_key = f"finance:{shop_id}:retry"
    retries = json.loads(store.local(retry_key, "{}"))
    if not refresh:
        tasks = [task for task in tasks if not retries.get(task[0] + str(task[1])) or
                 at >= datetime.fromisoformat(retries[task[0] + str(task[1])])]
    if not tasks or stop.is_set():
        return {"errors": [], "updated": []}
    from playwright.sync_api import Error

    issue_key = f"finance:{shop_id}:issues"
    issues = json.loads(store.local(issue_key, "{}"))
    result = {"errors": [], "updated": []}
    pending = []
    updated = []

    def failed(kind, first, last, reason, login=False):
        key = kind + str(first)[:7]
        message = str(reason).splitlines()[0][:160]
        waiting = any(text in message for text in ("尚未发布", "有缺日", "暂未显示"))
        previous = issues.get(key, {})
        item = dict(kind=kind, start=str(first), end=str(last), message=message,
                    attempts=previous.get("attempts", 0) + 1, waiting=waiting, login_required=login)
        issues[key] = item
        result["errors"].append(item)
        retries[kind + str(first)] = (at + timedelta(minutes=20 if login else 60)).isoformat()

    try:
        with open_page(scope.profile) as page:
            if collect_statement(page)[1]["id"] != shop_id:
                raise LoginRequired("千帆当前店铺与账套不同")
            for kind, first, last in tasks:
                if stop.is_set():
                    break
                key = kind + str(first)
                issue = kind + str(first)[:7]
                try:
                    if kind == "sales":
                        data = collect_sales_days(page, first, last)
                        pending.append((kind, first, last, data))
                    elif kind == "today":
                        today_row = collect_sales_today(page, today)
                        pending.append(("sales", first, today, [today_row]))
                    elif kind == "withdrawn":
                        grouped = defaultdict(list)
                        for row in collect_withdrawals(page, today):
                            grouped[row["occurred"][:7]].append(row)
                        for target in dict.fromkeys([month, recent, *months]):
                            start, end = month_dates(target, allow_current=True)
                            pending.append((kind, start, min(end, today), grouped[target]))
                    else:
                        start, end = (first, last) if refresh else (max(first, today - timedelta(days=7)), today)
                        pending.append((kind, start, end, collect_wallet_recent(page, start, end)))
                except LoginRequired:
                    raise
                except (ValueError, OSError, Error) as error:
                    logging.info("经营数据 %s %s 暂未更新: %s", kind, first, str(error).splitlines()[0])
                    failed(kind, first, last, error)
                else:
                    retries.pop(key, None)
                    issues.pop(issue, None)
                    if kind != "today" or any(value is not None for value in today_row[1:3]):
                        updated.append(kind)
            if pending and not stop.is_set():
                if collect_statement(page)[1]["id"] != shop_id:
                    raise LoginRequired("经营数据采集期间切换了千帆店铺")
                for kind, first, last, data in pending:
                    save_activity(store, shop_id, kind, first, last, data)
                result["updated"] = updated
    except (ValueError, OSError) as error:
        logging.info("经营数据暂未同步: %s", error)
        for kind, first, last in tasks:
            failed(kind, first, last, error, login=isinstance(error, LoginRequired))
    finally:
        with store.connect() as db:
            store.note(db, retry_key, json.dumps(retries))
            store.note(db, issue_key, json.dumps(issues, ensure_ascii=False))
    return result
