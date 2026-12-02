"""Schedule read-only settlement jobs and keep progress per platform and shop."""

import json
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Protocol

from .config import now
from .finance import METRICS, finance_report
from .settlement import month_dates, save_preview, save_snapshot, settlement_report
from .xhs_cdp import LoginRequired


@dataclass(frozen=True)
class Scope:
    platform: int
    shop: str
    profile: Path


class Collector(Protocol):
    def __call__(self, profile: Path, month: str, *, through: date | None = None) -> dict: ...


class SettlementSync:
    def __init__(self, store, scope: Scope, collector: Collector, dashboard_sync=None):
        self.store = store
        self.scope = scope
        self.collect = collector
        self.dashboard_sync = dashboard_sync
        self.lock = Lock()
        self.wake = Event()
        self.stop = Event()
        self.running = ""

    def start(self, backfills=()):
        for month in backfills:
            self.queue(month)
        Thread(target=self.loop, name="minifms-settlement", daemon=True).start()

    def queue(self, month):
        month_dates(month)
        self.write("backfill:" + month, {"requested": True})
        self.wake.set()

    def manual_jobs(self):
        with self.store.connect() as db:
            rows = db.execute("SELECT value FROM local_state WHERE name LIKE ?", (self.key("manual:") + "%",))
            return sorted((json.loads(row[0]) for row in rows), key=lambda job: job["requested_at"])

    def request(self, mode, target, actor):
        today = now().date()
        if mode == "latest":
            key = "latest"
        elif mode == "day":
            day = date.fromisoformat(target)
            if not date(2026, 4, 1) <= day <= today:
                raise ValueError("请选择可同步的日期")
            key = day.isoformat()[:7]
        elif mode == "month":
            month_dates(target, allow_current=True)
            key = target
        else:
            raise ValueError("未知同步范围")
        stamp = now()
        name = self.key("manual:" + key)
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT value FROM local_state WHERE name=?", (name,)).fetchone()
            prior = json.loads(row[0]) if row else {}
            if prior and (prior["state"] in {"queued", "working", "login"}
                          or stamp - datetime.fromisoformat(prior["requested_at"]) < timedelta(seconds=15)):
                return prior
            job = {"key": key, "mode": mode, "target": target if mode != "latest" else "",
                   "state": "queued", "requested_at": stamp.isoformat(), "message": "已加入同步队列"}
            self.store.note(db, name, json.dumps(job, ensure_ascii=False))
            caption = "立即同步" if key == "latest" else f"补采 {target}"
            if self.scope.platform == 1:
                caption = f"淘宝 · {caption}"
            self.store.audit(db, actor, "sync", "settlement", key, caption)
        self.wake.set()
        return job

    def close(self):
        self.stop.set()
        self.wake.set()

    def key(self, label):
        shop = self.scope.shop or "default"
        return f"settlement:{self.scope.platform}:{shop}:{label}"

    def read(self, label):
        return json.loads(self.store.local(self.key(label), "{}"))

    def write(self, label, value):
        with self.store.connect() as db:
            self.store.note(db, self.key(label), json.dumps(value, ensure_ascii=False))

    def status(self):
        state = self.read("status")
        issues = state.get("issues", {}).values()
        issue = min(issues, key=lambda item: (not item["login_required"], item["next"]), default={})
        return {**issue, "last_success": state.get("last_success", ""),
                "enabled": True, "running": bool(self.running), "target": self.running}

    def login_opened(self):
        self.write("browser", {"opened": now().isoformat()})
        self.wake.set()

    def loop(self):
        while not self.stop.is_set():
            self.wake.clear()
            try:
                self.run()
            except Exception:
                logging.exception("结算同步任务异常")
            self.wake.wait(180)

    def run(self, at=None):
        if not self.lock.acquire(blocking=False):
            return
        try:
            current = at or now()
            if self.dashboard_sync and self.run_manual(current):
                self.wake.set()
                return
            self.run_due(current)
            if self.dashboard_sync and not self.status().get("login_required") and not self.stop.is_set():
                self.running = "经营数据"
                self.dashboard_sync(self.store, self.scope, current, self.stop)
        finally:
            self.running = ""
            self.lock.release()

    def run_manual(self, at):
        opened = self.read("browser").get("opened", "")
        job = next((job for job in self.manual_jobs() if
                    job["state"] in {"queued", "working"} or
                    (job["state"] == "login" and (opened > job["attempt"] or at >= datetime.fromisoformat(job["next"])))),
                   None)
        if not job or self.stop.is_set():
            return False
        key = job["key"]
        label = "manual:" + key
        job.update(state="working", message="正在读取千帆数据", attempt=at.isoformat())
        self.write(label, job)
        self.running = "最新数据" if key == "latest" else key
        try:
            if not (self.scope.profile / "Local State").exists():
                raise LoginRequired("请先在电脑端登录千帆")
            today = at.date()
            if key == "latest":
                first, last = max(date(2026, 4, 1), today - timedelta(days=7)), today
                month_error = ""
            else:
                first, calendar_end = month_dates(key, allow_current=True)
                last = min(calendar_end, today)
                closed = calendar_end < today
                through = None if closed else today - timedelta(days=1)
                month_error = ""
                if closed or through >= first:
                    task = ("month:" if closed else "preview:") + key
                    self.attempt(at, task, self.read(task), key, through, learn=False)
                    issue = self.read("status").get("issues", {}).get(task, {})
                    if issue.get("login_required"):
                        raise LoginRequired(issue["error"])
                    if closed and issue:
                        month_error = issue["error"]
                        self.queue(key)
            self.running = "最新经营数据" if key == "latest" else key + " 经营数据"
            result = self.dashboard_sync(self.store, self.scope, at, self.stop, refresh=(first, last))
            login_error = next((issue for issue in result["errors"] if issue["login_required"]), None)
            if login_error:
                raise LoginRequired(login_error["message"])
            if self.stop.is_set():
                job.update(state="queued", message="服务恢复后继续同步")
            else:
                report = finance_report(self.store, first, last, shop=self.scope.shop)
                missing = [metric for metric in METRICS if report["metrics"][metric]["missing"]]
                updated = sorted({metric for kind in result["updated"]
                                  for metric in {"sales": ("sales", "refunds"), "today": ("sales", "refunds"),
                                                 "wallet": ("net",), "withdrawn": ("withdrawn",)}.get(kind, ())})
                issues = result["errors"]
                state = "partial" if missing or issues or month_error else "done"
                if not updated and issues and all(not issue["waiting"] for issue in issues):
                    state = "error"
                message = "本次同步完成" if state == "done" else "本次同步有项目待补齐"
                if state == "error":
                    message = "本次同步未取得新数据"
                job.update(state=state, message=message, updated=updated, missing=missing, errors=issues,
                           month_error=month_error, finished_at=now().isoformat())
        except LoginRequired as error:
            job.update(state="login", message=str(error), next=(at + timedelta(minutes=20)).isoformat())
        except (ValueError, OSError) as error:
            job.update(state="error", message=str(error)[:160])
        self.write(label, job)
        return True

    def run_due(self, at):
        yesterday = at.date() - timedelta(days=1)
        first_this_month = at.date().replace(day=1)
        previous_month = (first_this_month - timedelta(days=1)).replace(day=1)
        start = self.read("start")
        if not start:
            start = {"month": previous_month.isoformat()[:7]}
            self.write("start", start)
        settled = self.status()
        if not (self.scope.profile / "Local State").exists():
            if not settled.get("login_required"):
                state = self.read("status")
                state.setdefault("issues", {})["browser"] = {"login_required": True, "next": "",
                                                          "error": "首次使用请登录千帆，登录后程序会自动同步"}
                self.write("status", state)
            return
        opened = self.read("browser").get("opened", "")
        if (settled.get("login_required") and settled.get("next") and opened <= settled.get("attempt", "")
                and at < datetime.fromisoformat(settled["next"])):
            return
        with self.store.connect() as db:
            pending = [row[0].rsplit(":", 1)[-1] for row in db.execute(
                "SELECT name FROM local_state WHERE name LIKE ? AND json_extract(value, '$.requested') = 1 ORDER BY name",
                (self.key("backfill:") + "%",)
            )]
        target = date.fromisoformat(start["month"] + "-01")
        months = []
        while target <= previous_month:
            months.append(target.isoformat()[:7])
            target = (target.replace(day=28) + timedelta(days=4)).replace(day=1)
        day = at.date().isoformat()
        tasks = [("month", month, None) for month in pending]
        if yesterday >= date(2026, 4, 1):
            daily = self.read("daily-timing")
            hour = daily.get("hour", 6)
            # Run missed work immediately after restart, including midnight rollover of the preceding month.
            if at.hour >= hour or daily.get("day", day) < (at.date() - timedelta(days=1)).isoformat():
                daily_month = yesterday.isoformat()[:7]
                tasks.append(("daily", daily_month, yesterday))
                if at.day <= 7 and daily_month != previous_month.isoformat()[:7]:
                    prior = previous_month.isoformat()[:7]
                    if not self.read("month:" + prior).get("verified"):
                        tasks.append(("recent", prior, first_this_month - timedelta(days=1)))
        tasks.extend(("month", month, None) for month in reversed(months) if month not in pending)
        for kind, month, through in tasks:
            if self.stop.is_set():
                break
            label = "preview:" + month if through else "month:" + month
            if kind == "recent" and self.read("month:" + month).get("verified"):
                continue
            record = self.read(label)
            due = record.get("next", "")
            if due and at < datetime.fromisoformat(due) and opened <= record.get("attempt", ""):
                continue
            if through and record.get("through") == str(through) and (kind == "daily" or record.get("day") == day):
                continue
            if not through and record.get("verified") and month not in pending:
                # Recheck the immediately preceding month during the first week for late platform corrections.
                if month != previous_month.isoformat()[:7] or at.day > 7 or record.get("day") == day:
                    continue
            if not through and not record and month not in pending:
                existing = settlement_report(self.store, month, self.scope.shop, include_rows=False)["check"]
                if existing and existing["verified"] and month != previous_month.isoformat()[:7]:
                    continue
            if not self.attempt(at, label, record, month, through, learn=kind == "daily"):
                break

    def attempt(self, at, label, record, month, through, learn):
        self.running = str(through or month)
        job = {**record, "attempt": at.isoformat(), "day": at.date().isoformat()}
        status = self.read("status")
        issues = status.setdefault("issues", {})
        issues.pop("browser", None)
        actor = "系统 · 千帆 CDP"
        try:
            data = self.collect(self.scope.profile, month, through=through)
            expected_shop = self.scope.shop or self.read("identity").get("shop")
            if expected_shop and data["shop"]["id"] != expected_shop:
                raise LoginRequired("当前登录的千帆店铺与本账套绑定店铺不同，请切回原店铺")
            self.write("identity", {"shop": data["shop"]["id"]})
            if through:
                save_preview(self.store, self.scope.platform, data, actor)
                if learn:
                    timing = self.read("daily-timing")
                    hour = timing.get("hour", 6)
                    late = timing.get("late", 0) + 1 if job.get("unready_day") == job["day"] else 0
                    self.write("daily-timing", {"day": job["day"], "hour": min(10, hour + 1) if late >= 3 else hour,
                                                "late": 0 if late >= 3 else late})
                job.update(through=str(through), next="")
            else:
                computed = save_snapshot(self.store, data, actor)
                if not computed["verified"]:
                    raise ValueError("平台月单和余额存在差额，详情见结算核对")
                job.update(verified=True, next="")
                self.write("backfill:" + month, {})
                issues.pop("preview:" + month, None)
            status["last_success"] = now().isoformat(timespec="seconds")
            issues.pop(label, None)
            for other in list(issues):
                if issues[other]["login_required"]:
                    del issues[other]
        except (ValueError, OSError) as issue:
            login = isinstance(issue, LoginRequired)
            delay = timedelta(minutes=20) if login else timedelta(hours=1 if through else 24)
            retry = (at + delay).isoformat()
            job.update(next=retry, unready_day=job["day"] if not login else "")
            issues[label] = {"error": str(issue) if isinstance(issue, ValueError) else "连接暂不可用，将自动重试",
                             "login_required": login, "next": retry, "period": self.running, "attempt": job["attempt"]}
            self.write(label, job)
            self.write("status", status)
            return not login
        self.write(label, job)
        self.write("status", status)
        return True
