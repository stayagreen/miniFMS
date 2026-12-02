"""Schedule QianNiu updates alongside the existing Qianfan worker."""

import json
from datetime import date, datetime, timedelta
from sqlite3 import Error as DatabaseError

from .config import now
from .finance import METRICS, sync_calendar
from .settlement import month_dates
from .settlement_sync import SettlementSync
from .taobao import (SUPPLEMENTAL_METRICS, dates, known_refund_references, reconcile_month, reconciliation_report, report,
                    save_feed, save_refund_cases)
from .taobao_cdp import finance_start, month_summary, run_collection, supplemental_finance
from .xhs_cdp import LoginRequired


class TaobaoSync(SettlementSync):
    def __init__(self, store, scope, collector=run_collection, statement=month_summary):
        super().__init__(store, scope, collector)
        self.statement = statement

    def status(self):
        value = super().status()
        value["issues"] = self.read("status").get("issues", {})
        value["platform"] = 1
        if not self.store.local("taobao:identity") and not self.running and not value.get("message"):
            value.update(login_required=True, message="请打开千牛专用浏览器连接淘宝店铺")
        return value

    def run(self, at=None):
        if not self.lock.acquire(blocking=False):
            return
        try:
            at = at or now()
            opened = self.read("browser").get("opened", "")
            job = next((item for item in self.manual_jobs()
                        if item["state"] in {"queued", "working"} or (
                            item["state"] == "login" and (opened > item["attempt"] or
                                                         at >= datetime.fromisoformat(item["next"])))), None)
            if self.stop.is_set():
                return
            if job:
                self.run_job(at, job)
                self.wake.set()
            elif at.hour >= 8 or opened > self.read("auto").get("attempt", ""):
                self.run_automatic(at, opened)
        finally:
            self.running = ""
            self.lock.release()

    def run_automatic(self, at, opened):
        today = at.date()
        if not (self.scope.profile / "Local State").exists():
            return
        if at.hour >= 11 and self.collect is run_collection:
            extra = self.read("supplemental")
            if extra.get("day") != str(today) and (not extra.get("next") or at >= datetime.fromisoformat(extra["next"])):
                result = self.fetch_supplemental(at, today - timedelta(days=7), today - timedelta(days=1))
                if self.stop.is_set():
                    return
                complete = not result["errors"] and set(result["updated"]) == set(SUPPLEMENTAL_METRICS)
                self.write("supplemental", dict(result, day=str(today) if complete else extra.get("day"),
                                               next=(at + timedelta(hours=2)).isoformat()))
        state = self.read("auto")
        evening = at.hour >= 18 and state.get("bill_day") != str(today)
        if opened <= state.get("attempt", "") and (
                (state.get("day") == str(today) and not evening) or
                (state.get("next") and at < datetime.fromisoformat(state["next"]))):
            return
        first = today - timedelta(days=7)
        last = today - timedelta(days=1)
        target = last
        month = today.replace(day=1) - timedelta(days=1)
        month_label = month.isoformat()[:7]
        shop = json.loads(self.store.local("taobao:identity", "{}")).get("id", "")
        prior_check = json.loads(self.store.local(f"taobao:{shop}:month:{month_label}", "{}"))
        # Revisit a bounded band of legacy zero snapshots during normal automatic sync.
        with self.store.connect() as db:
            gap = db.execute("""SELECT old.day FROM taobao_days old WHERE old.shop=? AND old.metric='refunds'
                AND old.day>=? AND old.day<? AND old.limited<3 AND json_array_length(old.data)=0
                AND NOT EXISTS (SELECT 1 FROM taobao_days new WHERE new.shop=old.shop AND new.day=old.day
                    AND new.metric='refund_coverage') ORDER BY old.day DESC LIMIT 1""",
                (shop, str(today - timedelta(days=30)), str(first))).fetchone()
        if gap:
            first = date.fromisoformat(gap[0])
        # Expense and account statements can become available on different dates.
        bill_groups = prior_check.get("expenses")
        known_details = prior_check.get("expense_details", {})
        expense_due = (today.day >= 8 and (bill_groups is None or any((row["charge"] or row["refund"])
                       and row["name"] not in known_details for row in bill_groups)) and
                       (prior_check.get("expense_next_check") or "") <= str(today))
        statement_due = (today.day >= 2 and prior_check.get("state") != "matched" and
                         (prior_check.get("statement_next_check") or "") <= str(today))
        if statement_due and today.day >= 10:
            coverage = reconciliation_report(self.store, month_label)
            if coverage["movement_days"] < month.day or prior_check.get("state") == "mismatch":
                first = min(first, month.replace(day=1))
        result = self.fetch(at, first, target)
        state.update(attempt=at.isoformat(), next=(at + timedelta(minutes=60)).isoformat())
        if result["state"] == "done":
            state["day"] = str(today)
            if evening:
                state["bill_day"] = str(today)
        if (statement_due or expense_due) and result["state"] != "login":
            if self.check_month(month_label, today, read_expenses=expense_due, read_statement=statement_due) == "matched":
                state["month"] = month_label
        self.write("auto", state)

    def run_job(self, at, job):
        today = at.date()
        label = "manual:" + job["key"]
        if job["mode"] == "latest":
            first, last = today - timedelta(days=7), today
        elif job["mode"] == "month":
            first, last = month_dates(job["target"], allow_current=True)
            last = min(last, today)
        else:
            first = last = date.fromisoformat(job["target"])
        job.update(state="working", message="正在读取千牛", attempt=at.isoformat())
        self.write(label, job)
        extra = self.fetch_supplemental(at, first, last) if self.collect is run_collection else None
        if self.stop.is_set():
            return
        job.update(self.fetch(at, first, last))
        if extra:
            job["supplemental_updated"] = extra["updated"]
            if extra["updated"]:
                job["message"] += " · 已采集支出日账单或保证金流水"
            if extra["errors"]:
                if job["state"] == "done":
                    job.update(state="partial", message="部分数据已同步 · 支出日单或保证金流水待补查")
                job["errors"].extend(extra["errors"])
        if job["mode"] == "month" and last < today and job["state"] != "login":
            month_state = self.check_month(job["target"], today)
            if month_state:
                job["month_check"] = month_state
                job["message"] += " · 已检查聚合月汇总和支出账单"
            if month_state == "matched":
                state = self.read("auto")
                state["month"] = max(state.get("month", ""), job["target"])
                self.write("auto", state)
        if not self.stop.is_set():
            self.write(label, job)

    def fetch_supplemental(self, at, first, last):
        self.running = f"淘宝支出和保证金 {first} 至 {last}"
        key = "taobao:identity"
        expected = json.loads(self.store.local(key, "{}")).get("id", "")
        updated = set()
        errors = []

        def issue(kind, message, begin, end):
            errors.append(dict(kind=kind, message=message, start=str(begin), end=str(end)))

        def save(shop, kind, begin, end, rows):
            with self.store.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                existing = db.execute("SELECT value FROM local_state WHERE name=?", (key,)).fetchone()
                if existing and json.loads(existing[0])["id"] != shop["id"]:
                    raise LoginRequired("千牛当前店铺与账套不同")
                self.store.note(db, key, json.dumps(shop, ensure_ascii=False))
                save_feed(db, shop["id"], kind, begin, end, rows, at.isoformat())
            updated.add(kind)

        try:
            supplemental_finance(self.scope.profile, first, last, expected, self.stop, save, issue, at)
        except (ValueError, OSError, DatabaseError) as error:
            for kind in SUPPLEMENTAL_METRICS:
                issue(kind, str(error) if isinstance(error, ValueError) else "支出日单或保证金流水暂未完整读取", first, last)
        return dict(updated=sorted(updated), errors=errors)

    def check_month(self, month, today, *, read_expenses=True, read_statement=True):
        shop = json.loads(self.store.local("taobao:identity", "{}")).get("id")
        if not shop or self.stop.is_set():
            return ""
        try:
            args = (self.scope.profile, shop, month)
            if self.statement is month_summary:
                totals = self.statement(*args, read_expenses=read_expenses, read_statement=read_statement)
            else:
                totals = self.statement(*args)
        except (ValueError, OSError):
            return ""
        if totals and "statement" in totals:
            return reconcile_month(self.store, shop, month, totals["statement"], today, totals["expenses"],
                                   totals.get("expense_error"), totals.get("statement_error", False),
                                   read_expenses=read_expenses, read_statement=read_statement,
                                   expense_details=totals.get("expense_details"))["state"]
        return reconcile_month(self.store, shop, month, totals, today)["state"]

    def fetch(self, at, first, last):
        self.running = f"淘宝 {first} 至 {last}"
        scope_key = "taobao:identity"
        expected = json.loads(self.store.local(scope_key, "{}")).get("id", "")
        updated = set()
        errors = []
        cash_updated = False
        login = False
        timestamp = at.isoformat(timespec="seconds")
        retry = (at + timedelta(minutes=3)).isoformat()

        def failed(kind, message, begin=first, end=last):
            errors.append(dict(kind=kind, start=str(begin), end=str(end), message=message))

        def save(shop, batches, balance, movements):
            nonlocal cash_updated
            with self.store.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                prior = db.execute("SELECT value FROM local_state WHERE name=?", (scope_key,)).fetchone()
                if prior and json.loads(prior[0])["id"] != shop["id"]:
                    raise LoginRequired("当前千牛店铺与账套不同")
                self.store.note(db, scope_key, json.dumps(shop, ensure_ascii=False))
                complete_days = [day for kind, begin, end, _, limited in batches
                                 if kind == "refund_coverage" and not limited for day in dates(begin, end)]
                for kind, begin, end, rows, limited in batches:
                    if kind == "refund_cases":
                        save_refund_cases(db, shop["id"], rows, timestamp, complete_days)
                    else:
                        save_feed(db, shop["id"], kind, begin, end, rows, timestamp, limited)
                if movements is not None:
                    _, begin, end, _, _ = batches[0]
                    save_feed(db, shop["id"], "movements", begin, end, movements, timestamp)
                if balance is not None:
                    self.store.note(db, f"taobao:{shop['id']}:balance",
                                    json.dumps({"at": timestamp, "amount": balance}))
            updated.update("net" if kind == "goods" else kind for kind, *_ in batches if kind in (*METRICS, "goods") and kind != "net")
            if any(kind == "refund_coverage" and (not limited or limited == 1) or kind == "refund_cases" and rows
                   for kind, _, _, rows, limited in batches):
                updated.add("refunds")
            cash_updated |= movements is not None

        try:
            def known_refs(shop, refs):
                with self.store.connect() as db:
                    return known_refund_references(db, shop, refs)

            args = (self.scope.profile, first, last, expected, self.stop, save, failed)
            if self.collect is run_collection:
                self.collect(*args, known_refs=known_refs)
            else:
                self.collect(*args)
        except LoginRequired as error:
            login = True
            for kind in METRICS:
                failed(kind, str(error))
        except ValueError as error:
            for kind in METRICS:
                failed(kind, str(error))
        except (OSError, DatabaseError):
            for kind in METRICS:
                failed(kind, "千牛读取暂时失败，已保存的记录仍可查询")
        state = self.read("status")
        issues = state.get("issues", {})
        for kind in updated | {error["kind"] for error in errors}:
            existing = issues.pop(kind, {})
            remaining = []
            for previous in existing.get("items", [existing] if existing else []):
                if previous["start"] < str(first):
                    remaining.append(dict(previous, end=min(previous["end"], str(first - timedelta(days=1)))))
                if previous["end"] > str(last):
                    remaining.append(dict(previous, start=max(previous["start"], str(last + timedelta(days=1)))))
            if remaining:
                issues[kind] = dict(remaining[0], items=remaining)
        for issue in errors:
            kind = issue["kind"]
            current = dict(issue, login_required=login, next=retry)
            items = issues.get(kind, {}).get("items", [])
            issues[kind] = dict(current, items=[current, *items])
        if not self.stop.is_set():
            self.write("status", dict(issues=issues, last_success=timestamp if updated else state.get("last_success", "")))
        missing = set(METRICS) - updated
        status = "login" if login else ("partial" if updated and (missing or errors) else "done" if updated else "error")
        messages = {"login": "请登录千牛后继续", "done": "已同步已接入的数据源",
                    "partial": "部分数据已同步", "error": "淘宝同步未完成"}
        return dict(state=status, message=messages[status], finished_at=now().isoformat(timespec="seconds"), next=retry,
                    updated=[kind for kind in METRICS if kind in updated],
                    missing=[kind for kind in METRICS if kind in missing], errors=errors, cash_updated=cash_updated)


def calendar(store, month, status):
    today = now().date()
    first, last = month_dates(month, allow_current=True)
    summary = report(store, first, min(last, today))
    context = sync_calendar(store, month, status, report_loader=lambda *_: summary, platform=1)
    context["month_note"] = summary["month_note"]
    context["aggregate_month_verified"] = summary["aggregate_month_verified"]
    context["complete"] = 0
    cash_start = finance_start(today)
    posted = {row["date"]: row["posted_refunds"] for row in summary["days"] if "posted_refunds" in row}
    for day in context["days"]:
        stamp = day["date"]
        for kind, metric in day["metrics"].items():
            covered = summary["coverage"][kind].get(stamp)
            source_issue = status.get("issues", {}).get(kind, {})
            issue = next((item for item in source_issue.get("items", [source_issue])
                          if item.get("start", "") <= stamp <= item.get("end", "")), None)
            if issue:
                metric.update(state="error" if covered is None else "partial",
                              message=issue["message"] if covered is None else "保留已采数据 · " + issue["message"])
            elif covered:
                description = {1: "已扫描千牛可查售后范围 · 完整退款待核实",
                               2: "部分售后窗口或明细待核实"}.get(covered)
                if kind != "refunds" or not description:
                    description = "已读取聚合结算账户，其他渠道待核对"
                metric.update(state="partial", message=description)
            elif kind == "refunds" and stamp in posted and covered is None:
                metric.update(state="partial", message="已读聚合账户退款入账 · 售后成功金额待核实")
            elif covered is None and kind == "net" and stamp >= str(today - timedelta(days=1)):
                metric.update(state="waiting", message="等待千牛发布或更新货款收入日账单")
            elif covered is None and kind in {"withdrawn", "refunds"} and stamp < str(cash_start):
                metric.update(state="unavailable", message="超出聚合结算逐笔明细的可查范围")
            elif covered is None and kind == "sales" and stamp < str(today - timedelta(days=89)):
                metric.update(state="unavailable", message="近期订单库已过期，历史查询仅支持创建日期")
            elif covered is None and status.get("kind") == kind and status.get("start", "") <= stamp <= status.get("end", ""):
                metric.update(state="error", message=status["message"])
        states = {item["state"] for item in day["metrics"].values()}
        day["state"] = ("done" if states == {"done"} else "partial" if states & {"done", "partial"} else
                        "error" if "error" in states else "missing")
        context["complete"] += day["state"] == "done"
    return context
