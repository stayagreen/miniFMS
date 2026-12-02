import argparse
import json
import logging
import os
import re
import ssl
import sqlite3
import webbrowser
from contextlib import ExitStack
from dataclasses import replace
from datetime import date, timedelta
from getpass import getuser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address
from pathlib import Path
from secrets import compare_digest, token_urlsafe
from threading import Thread
from urllib.parse import parse_qs, quote, urlsplit

from .attachments import MAX_ATTACHMENT_SIZE, attachment_values, receipt_attachment_key
from .config import PLATFORMS, ROOT, Settings, get_settings, now
from .demo import seed, seed_expenses
from .expenses import CATEGORIES, UNCATEGORIZED, manual_expense
from .export import expense_template, workbook_bytes
from .finance import demo_finance_report, finance_dates, finance_report, sync_calendar
from .finance_overview import all_platforms_calendar, all_platforms_report
from .finance_sync import sync_finance
from .invoices import InvoiceSource, invoice_page
from .qimen import QimenClient, SourceError
from .settlement import settlement_report
from .settlement_sync import Scope, SettlementSync
from .taobao import reconciliation_report as taobao_reconciliation, report as taobao_report
from .taobao_cdp import launch as open_taobao_browser
from .taobao_sync import TaobaoSync, calendar as taobao_calendar
from .store import LISTS, Store, bounds, rows
from .sync import Sync
from .tax import quarter_for, workbench
from .voice import OpenCode, book_spoken_expense
from .xhs_cdp import collect as collect_xhs, open_browser as open_xhs_browser


STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/mobile": ("mobile.html", "text/html; charset=utf-8"),
    "/mobile.css": ("mobile.css", "text/css; charset=utf-8"),
    "/mobile.js": ("mobile.js", "text/javascript; charset=utf-8"),
    "/attachments.js": ("attachments.js", "text/javascript; charset=utf-8"),
    "/finance.js": ("finance.js", "text/javascript; charset=utf-8"),
    "/finance.css": ("finance.css", "text/css; charset=utf-8"),
    "/sync-center.js": ("sync-center.js", "text/javascript; charset=utf-8"),
}
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MOBILE_STATIC = {"/mobile", "/mobile.css", "/mobile.js", "/attachments.js", "/finance.js", "/finance.css", "/sync-center.js"}
DESKTOP_VIEWS = {"overview": "经营总览", "records": "账目明细", "expenses": "经营支出", "tax": "税务申报",
                 "sources": "数据同步", "invoices": "发票管理", "activity": "操作日志", "settlement": "结算核对"}
MOBILE_VIEWS = {"overview": "经营看板", "expenses": "支出浏览", "entry": "记支出"}


def period(query):
    today = now().date()
    start = date.fromisoformat(query.get("start", [str(today - timedelta(days=13))])[0])
    end = date.fromisoformat(query.get("end", [str(today)])[0])
    if not 0 <= (end - start).days < 366 or not date(2000, 1, 1) <= start <= end <= today:
        raise ValueError("请选择不超过 366 天、且不晚于今天的日期范围")
    return start, end, query.get("shop", [""])[0]


def selected_quarter(query):
    year, quarter = quarter_for(now().date())
    year = int(query.get("year", [year])[0])
    quarter = int(query.get("quarter", [quarter])[0])
    if not 2000 <= year <= now().year or quarter not in range(1, 5):
        raise ValueError("请选择有效的申报年度和季度")
    return year, quarter


def request_handler(store, settings, sync, demo, assistant=None, mobile_host=None, mobile_token=None, mobile_link=None,
                    mobile_accounts=None, desktop_user=None, settlement_sync=None, taobao_sync=None):
    accounts = mobile_accounts or {}
    attachment_secret = token_urlsafe(24)
    desktop_actor = desktop_user or f"本机 · {getuser()}"
    workers = {"56": settlement_sync, "1": taobao_sync}

    def settlement_status():
        return settlement_sync.status() if settlement_sync else {"enabled": False}

    def platform_worker(platform):
        if platform not in workers:
            raise ValueError("请选择淘宝或小红书")
        return workers[platform]

    class Handler(BaseHTTPRequestHandler):
        def reply(self, content, media_type, status=200, filename=None, inline=False):
            self.send_response(status)
            self.send_header("Content-Type", media_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.send_header("Permissions-Policy", "microphone=(self)")
            if filename:
                safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", filename)
                disposition = f'{"inline" if inline else "attachment"}; filename="{safe_name}"'
                if filename != safe_name:
                    disposition += "; filename*=UTF-8''" + quote(filename, safe="")
                self.send_header("Content-Disposition", disposition)
            self.end_headers()
            self.wfile.write(content)

        def json(self, payload, status=200):
            self.reply(json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", status)

        def local_host(self):
            port = self.server.server_port
            if mobile_host:
                return self.headers.get("Host") == f"{mobile_host}:{port}"
            return self.headers.get("Host") in {f"127.0.0.1:{port}", f"localhost:{port}"}

        def mobile_identity(self):
            if not mobile_host:
                return f"{desktop_actor} · 手机页", True
            authorization = self.headers.get("Authorization", "").encode()
            for key, name in accounts.items():
                if compare_digest(authorization, f"Bearer {key}".encode()):
                    return f"手机 · {name}", True
            if mobile_token and compare_digest(authorization, f"Bearer {mobile_token}".encode()):
                return "手机 · 录入链接", False
            return None, False

        def record(self, action, entity, target, label):
            store.audit_event(desktop_actor, action, entity, target, label)

        def open_tax_portal(self):
            self.record("open", "invoice", "", "打开电子税务局开票入口")
            self.send_response(303)
            self.send_header("Location", settings.tax_portal)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            if not self.local_host():
                self.json({"error": "请从本机打开 miniFMS"}, 403)
                return
            url = urlsplit(self.path)
            path = "/mobile" if mobile_host and url.path == "/" else url.path
            if mobile_host and path not in MOBILE_STATIC | {"/api/mobile/status", "/api/mobile/overview", "/api/finance", "/api/sync"}:
                self.json({"error": "手机入口未开放此页面"}, 404)
                return
            try:
                if path in STATIC:
                    file, media_type = STATIC[path]
                    self.reply((ROOT / "web" / file).read_bytes(), media_type)
                elif path in {"/api/mobile/status", "/api/mobile/overview"}:
                    self.mobile_read(path, parse_qs(url.query))
                elif path == "/api/mobile-link":
                    self.json({"url": mobile_link})
                elif url.path == "/api/status":
                    self.json(self.status())
                elif path == "/api/finance":
                    if mobile_host and not self.mobile_identity()[1]:
                        self.json({"error": "这个链接仅用于登记支出"}, 403)
                        return
                    query = parse_qs(url.query)
                    start, end = finance_dates(query, now().date())
                    detail = query.get("detail", [""])[0]
                    offset = page_offset(query)
                    platform = query.get("platform", ["all"])[0]
                    if platform != "all":
                        platform_worker(platform)
                    if demo:
                        self.json(demo_finance_report(store, start, end, detail, offset))
                    elif platform == "all":
                        self.json(all_platforms_report(store, start, end, detail, offset))
                    elif platform == "1":
                        self.json(taobao_report(store, start, end, detail, offset))
                    else:
                        self.json(finance_report(store, start, end, detail=detail, offset=offset))
                elif path == "/api/taobao/reconciliation":
                    query = parse_qs(url.query)
                    fee = query.get("fee", [""])[0]
                    if len(fee) > 160:
                        raise ValueError("费用分类无效")
                    self.json(taobao_reconciliation(store, query.get("month", [""])[0], page_offset(query),
                                                    fee, page_offset({"offset": query.get("fee_offset", ["0"])}),
                                                    page_offset({"offset": query.get("deposit_offset", ["0"])})))
                elif path == "/api/sync":
                    if mobile_host and not self.mobile_identity()[1]:
                        self.json({"error": "这个链接仅用于登记支出"}, 403)
                        return
                    query = parse_qs(url.query)
                    month = query.get("month", [""])[0]
                    platform = query.get("platform", ["all"])[0]
                    if platform == "all":
                        platforms = {key: {"name": PLATFORMS[int(key)],
                                           "status": worker.status() if worker else {"enabled": False},
                                           "jobs": worker.manual_jobs() if worker else []}
                                     for key, worker in workers.items()}
                        statuses = {key: part["status"] for key, part in platforms.items()}
                        combined = {"status": {"enabled": any(status["enabled"] for status in statuses.values())},
                                    "platforms": platforms, "today": str(now().date())}
                        if month:
                            combined["calendar"] = (sync_calendar(store, month, {}, demo) if demo
                                                    else all_platforms_calendar(store, month, statuses))
                        self.json(combined)
                        return
                    worker = platform_worker(platform)
                    status = worker.status() if worker else {"enabled": False}
                    jobs = worker.manual_jobs() if worker else []
                    current = {"status": status, "today": str(now().date()), "jobs": jobs}
                    if month:
                        current["calendar"] = (taobao_calendar(store, month, status) if platform == "1" and not demo
                                               else sync_calendar(store, month, status, demo))
                    self.json(current)
                elif url.path == "/api/dashboard":
                    self.json(store.dashboard(*period(parse_qs(url.query))))
                elif path == "/api/settlement":
                    query = parse_qs(url.query)
                    summary = query.get("summary", ["0"])[0] == "1"
                    result = settlement_report(store, query.get("month", [""])[0], query.get("shop", [""])[0],
                                               settings.settlement_cost_file, include_rows=not summary)
                    self.json({**result, "job": settlement_status()})
                elif url.path == "/api/expenses":
                    query = parse_qs(url.query)
                    start, end, _ = period(query)
                    category = query.get("category", [""])[0]
                    if category and category not in CATEGORIES and category != UNCATEGORIZED:
                        raise ValueError("未知支出分类")
                    offset = int(query.get("offset", ["0"])[0])
                    if not 0 <= offset <= 1000000:
                        raise ValueError("页码超出范围")
                    self.json(store.expenses(start, end, category, offset))
                elif path == "/api/expense-attachments":
                    number = parse_qs(url.query).get("expense", [""])[0]
                    self.json({"files": store.expense_attachments(number)})
                elif path == "/api/expense-attachments/file":
                    query = parse_qs(url.query)
                    item = store.expense_attachment(query.get("id", [""])[0])
                    if not item:
                        self.json({"error": "未找到附件"}, 404)
                    else:
                        preview = query.get("preview", [""])[0] == "1" and bool(item["preview_type"])
                        self.record("preview" if preview else "download", "attachment", query["id"][0], item["name"])
                        self.reply(item["content"], item["preview_type"] if preview else "application/octet-stream",
                                   filename=item["name"], inline=preview)
                elif url.path == "/api/expenses-template.xlsx":
                    self.record("download", "report", "", "经营支出模板")
                    self.reply(expense_template(), XLSX, filename="miniFMS-expense-template.xlsx")
                elif url.path in {"/api/tax", "/api/tax.xlsx"}:
                    year, quarter = selected_quarter(parse_qs(url.query))
                    report = workbench(store, settings, year, quarter, demo)
                    if url.path == "/api/tax":
                        self.json(report)
                    else:
                        start, end = (date.fromisoformat(report[key]) for key in ("start", "through"))
                        self.record("download", "report", f"{year}-Q{quarter}", "申报辅助资料")
                        self.reply(workbook_bytes(store, start, end, "", tax=report), XLSX,
                                   filename=f"miniFMS-tax-{year}-Q{quarter}-draft.xlsx")
                elif url.path == "/api/records":
                    query = parse_qs(url.query)
                    start, end, shop = period(query)
                    kind = query.get("kind", [""])[0]
                    if kind not in LISTS:
                        raise ValueError("未知记录类型")
                    offset = int(query.get("offset", ["0"])[0])
                    if not 0 <= offset <= 1000000:
                        raise ValueError("页码超出范围")
                    with store.connect() as db:
                        result = rows(db, LISTS[kind] + " LIMIT 51 OFFSET :offset", {**bounds(start, end, shop), "offset": offset})
                    self.json({"rows": result[:50], "more": len(result) > 50})
                elif url.path == "/api/report.xlsx":
                    start, end, shop = period(parse_qs(url.query))
                    self.record("download", "report", shop, f"经营核对表 · {start} 至 {end}")
                    self.reply(workbook_bytes(store, start, end, shop), XLSX,
                               filename=f"miniFMS-{start}-{end}.xlsx")
                elif path == "/api/activity":
                    self.json(store.activity(page_offset(parse_qs(url.query))))
                elif path == "/api/invoices":
                    query = parse_qs(url.query)
                    start, end, _ = period(query)
                    self.json(invoice_page(store, sync.invoices, start, end, page_offset(query)))
                elif path == "/open-invoicing":
                    self.open_tax_portal()
                else:
                    self.json({"error": "页面不存在"}, 404)
            except ValueError as error:
                self.json({"error": str(error)}, 400)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except (sqlite3.Error, OSError):
                logging.exception("网页请求失败")
                self.json({"error": "本地数据暂时无法读取"}, 500)

        def mobile_read(self, path, query):
            actor, browse = self.mobile_identity()
            if not actor:
                self.json({"error": "请使用电脑端生成的手机链接"}, 401)
                return
            if path.endswith("/status"):
                self.json({"demo": demo, "opencode": bool(assistant), "today": str(now().date()), "browse": browse,
                           "finance_home": demo or store.has_settlement() or bool(store.local("taobao:identity")) or not settings.qimen})
                return
            if not browse:
                self.json({"error": "这个链接仅用于登记支出"}, 403)
                return
            end = now().date()
            range_key = query.get("range", ["month"])[0]
            if range_key not in {"month", "30"}:
                raise ValueError("请选择本月或近 30 天")
            start = end.replace(day=1) if range_key == "month" else end - timedelta(days=29)
            report = store.dashboard(start, end, "")
            expenses = store.expenses(start, end, offset=page_offset(query))
            metrics = {key: report["metrics"][key] for key in ("sales", "orders", "refund")}
            if not any(feed["last_success"] and feed["kind"] == "orders" for feed in report["feeds"]):
                metrics = dict.fromkeys(metrics)
            shops = {shop["number"] for shop in report["shops"]}
            refund_shops = {feed["number"] for feed in report["feeds"] if feed["kind"] == "refunds" and feed["last_success"]}
            refunds_ready = bool(shops) and shops <= refund_shops
            metrics["contribution"] = report["metrics"]["contribution"] if refunds_ready else None
            metrics["profit_orders"] = report["metrics"]["profit_orders"] if refunds_ready else None
            recent = [{key: item[key] for key in ("description", "category", "occurred", "amount",
                       "paid_on", "paid_amount", "attachment_count")} for item in expenses["rows"]]
            cash = settlement_report(store, cost_file=settings.settlement_cost_file, include_rows=False)["check"]
            cash = {key: cash[key] for key in ("shop", "month", "actual", "cash_profit", "verified", "through", "saved_at")} if cash else None
            self.json({"start": str(start), "end": str(end), "metrics": metrics, "totals": expenses["totals"],
                       "expenses": recent, "more": expenses["more"], "cash": cash})

        def do_POST(self):
            origin = self.headers.get("Origin")
            scheme = "https" if mobile_host else "http"
            if (not self.local_host() or origin not in (None, f"{scheme}://{self.headers.get('Host')}")
                    or self.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"}):
                self.json({"error": "请在本机工作台中登记支出"}, 403)
                return
            url = urlsplit(self.path)
            path = url.path
            mobile_paths = {"/api/mobile/expense", "/api/mobile/attachment", "/api/mobile/activity", "/api/sync"}
            desktop_paths = {"/api/expenses", "/api/expenses/delete", "/api/expense-attachments", "/api/activity",
                             "/api/activity/restore", "/api/settlement/browser"}
            if path not in (mobile_paths if mobile_host else mobile_paths | desktop_paths):
                self.json({"error": "页面不存在"}, 404)
                return
            actor, browse = self.mobile_identity() if path in mobile_paths else (desktop_actor, False)
            if not actor:
                self.json({"error": "请使用电脑端生成的手机录入链接"}, 401)
                return
            if path == "/api/sync" and not browse:
                self.json({"error": "这个链接仅用于登记支出"}, 403)
                return
            if path in {"/api/mobile/attachment", "/api/expense-attachments"}:
                self.add_attachment(parse_qs(url.query), actor, mobile=path == "/api/mobile/attachment")
                return
            if self.headers.get_content_type() != "application/json":
                self.json({"error": "支出登记格式不正确"}, 415)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 16384:
                    raise ValueError
                data = json.loads(self.rfile.read(size).decode("utf-8"))
                if not isinstance(data, dict):
                    raise ValueError
                if path == "/api/sync":
                    mode, target = data.get("mode"), data.get("target", "")
                    if not isinstance(mode, str) or not isinstance(target, str):
                        self.json({"error": "请选择有效的同步范围"}, 400)
                        return
                    try:
                        platform = str(data.get("platform", "all"))
                        selected = workers if platform == "all" else {platform: platform_worker(platform)}
                        active = {key: worker for key, worker in selected.items() if worker}
                        if not active:
                            self.json({"error": "请在正式工作台同步平台数据"}, 403)
                            return
                        jobs = {key: worker.request(mode, target, actor if mobile_host else desktop_actor)
                                for key, worker in active.items()}
                    except ValueError as error:
                        self.json({"error": str(error)}, 400)
                    else:
                        self.json({"jobs": jobs} if platform == "all" else {"job": jobs[platform]}, 202)
                    return
                if path == "/api/settlement/browser":
                    self.manage_settlement(str(data.get("platform", "56")))
                    return
                if path == "/api/mobile/expense":
                    result = book_spoken_expense(store, assistant, data, actor)
                    if result["state"] == "saved":
                        result["attachment_key"] = receipt_attachment_key(attachment_secret, actor + "\n" + result["number"])
                    else:
                        store.audit_event(actor, "review", "expense", "", "语音或文字登记需要补充")
                    self.json(result)
                    return
                if path in {"/api/activity", "/api/mobile/activity"}:
                    views = DESKTOP_VIEWS if path == "/api/activity" else MOBILE_VIEWS if browse else {"entry": MOBILE_VIEWS["entry"]}
                    view = data.get("view")
                    detail = data.get("detail", "")
                    if (not isinstance(view, str) or view not in views or not isinstance(detail, str)
                            or len(detail) > 100 or (detail and not detail.isprintable())):
                        raise ValueError
                    store.audit_event(actor, "view", "page", view, f"{views[view]} · {detail}" if detail else views[view])
                    self.json({"ok": True})
                    return
                if path in {"/api/expenses/delete", "/api/activity/restore"}:
                    revision = data.get("revision")
                    if type(revision) is not int or revision < 1:
                        raise ValueError
                    if path.endswith("/delete"):
                        number = data.get("number")
                        if not isinstance(number, str) or not 0 < len(number) <= 300:
                            raise ValueError
                        saved = store.delete_expense(number, revision, actor)
                    else:
                        event = data.get("event")
                        if type(event) is not int or not 0 < event <= 2**63 - 1:
                            raise ValueError
                        saved = store.restore_activity(event, revision, actor)
                    self.json({"ok": True} if saved else {"error": "记录已变化，请刷新后重试"}, 200 if saved else 409)
                    return
                number, values, revision = manual_expense(data)
                saved = store.save_manual_expense(number, values, revision, actor)
                if saved:
                    self.json({"number": number, "occurred": values[0]})
                else:
                    self.json({"error": "这笔支出已变化，请刷新后再编辑"}, 409)
            except SourceError as error:
                self.json({"error": str(error)}, 400)
            except ValueError:
                self.json({"error": "支出登记内容不正确"}, 400)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except (sqlite3.Error, OSError):
                logging.exception("登记支出失败")
                self.json({"error": "暂时无法保存，请重试"}, 500)

        def manage_settlement(self, platform):
            try:
                worker = platform_worker(platform)
                label = "千牛" if platform == "1" else "千帆"
                if not worker:
                    self.json({"error": f"请在正式工作台连接{label}"}, 403)
                    return
                if not worker.lock.acquire(blocking=False):
                    self.json({"error": f"正在同步{label}数据"}, 409)
                    return
                try:
                    (open_taobao_browser if platform == "1" else open_xhs_browser)(worker.scope.profile)
                    worker.login_opened()
                    self.record("open", "settlement", platform, f"打开{label}专用浏览器")
                finally:
                    worker.lock.release()
                self.json({"ok": True})
            except (ValueError, OSError):
                self.json({"error": "暂时无法打开店铺专用浏览器"}, 400)

        def add_attachment(self, query, actor, mobile):
            expense = query.get("expense", [""])[0]
            if not 0 < len(expense) <= 300:
                self.json({"error": "请先选择一笔有效支出"}, 400)
                return
            if mobile and not compare_digest(self.headers.get("X-Expense-Key", "").encode(),
                                             receipt_attachment_key(attachment_secret, actor + "\n" + expense).encode()):
                self.json({"error": "请从本次手机登记的记录中添加附件"}, 403)
                return
            if self.headers.get_content_type() != "application/octet-stream":
                self.json({"error": "附件上传格式不正确"}, 415)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= MAX_ATTACHMENT_SIZE:
                    self.json({"error": "附件须非空且单个文件不超过 20 MB"}, 413)
                    return
                content = self.rfile.read(size)
                if len(content) != size:
                    raise SourceError("文件没有传完整，请重试")
                values = attachment_values(query.get("name", [""])[0], query.get("kind", ["attachment"])[0], content)
                item = store.save_expense_attachment(expense, values, actor)
                if item:
                    self.json(item)
                else:
                    self.json({"error": "对应支出不存在"}, 404)
            except (ValueError, SourceError) as error:
                self.json({"error": str(error) if isinstance(error, SourceError) else "附件上传格式不正确"}, 400)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except (sqlite3.Error, OSError):
                logging.exception("保存支出附件失败")
                self.json({"error": "附件保存失败，请重试"}, 500)

        def status(self):
            taobao_job = {"enabled": False}
            if taobao_sync:
                taobao_job = taobao_sync.status()
                recent = taobao_sync.manual_jobs()
                if recent:
                    job = recent[-1]
                    taobao_job["last_manual"] = {key: job[key] for key in ("mode", "target", "state", "message", "missing")
                                                 if key in job}
            return {"demo": demo, "today": str(now().date()), "configured": bool(settings.qimen) or demo,
                    "settlement_available": store.has_settlement(),
                    "taobao_available": bool(store.local("taobao:identity")),
                    "taobao_running": bool(taobao_sync and taobao_sync.running),
                    "taobao_job": taobao_job,
                    "settlement_job": settlement_status(),
                    "running": sync.lock.locked(), "interval": settings.interval, "start": str(settings.start),
                    "error": store.local("source_error"), "purchase": demo or settings.cost_file is not None,
                    "purchase_at": store.local("purchase_at"), "purchase_error": store.local("purchase_error"),
                    "expense_at": store.local("expense_at"), "expense_error": store.local("expense_error"),
                    "expense_records": store.has_expenses(),
                    "mobile_lan": bool(mobile_link),
                    "expense_source": settings.expense_file.name if settings.expense_file else "",
                    "archive_error": store.local("archive_error"), "quarter_archived": store.local("quarter_archive_day")}

        def log_message(self, _format, *_args):
            pass

    return Handler


def page_offset(query):
    offset = int(query.get("offset", ["0"])[0])
    if not 0 <= offset <= 1000000:
        raise ValueError("页码超出范围")
    return offset


def main():
    parser = argparse.ArgumentParser(description="miniFMS 本地经营工作台")
    parser.add_argument("--port", type=int, default=2080)
    parser.add_argument("--demo", action="store_true", help="查看独立的演示数据")
    parser.add_argument("--open", action="store_true", help="启动后在默认浏览器中打开工作台")
    parser.add_argument("--runtime", type=Path, default=ROOT / "runtime")
    parser.add_argument("--settlement-backfill", action="append", default=[], metavar="YYYY-MM", help="将历史月单加入后台补采队列")
    parser.add_argument("--mobile-host", help="手机录入监听的本机局域网 IPv4 地址")
    parser.add_argument("--mobile-port", type=int, default=2444)
    parser.add_argument("--mobile-cert", type=Path, help="手机信任的 HTTPS 证书")
    parser.add_argument("--mobile-key", type=Path, help="HTTPS 证书对应的私钥")
    parser.add_argument("--mobile-user", action="append", default=[], metavar="姓名", help="为个人签发可浏览经营数据的手机链接，可重复设置")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    try:
        settings = (Settings(None, now().date() - timedelta(days=35), 30, None, "", {}) if args.demo
                    else get_settings(ROOT / "settings.local.json"))
        store = Store(args.runtime / ("demo.sqlite3" if args.demo else "minifms.sqlite3"))
        if not args.demo and not settings.expense_file:
            inbox = store.path.parent / "inbox"
            inbox.mkdir(exist_ok=True)
            settings = replace(settings, expense_file=inbox / "经营支出.xlsx")
        invoice_token = os.environ.get("MINIFMS_INVOICE_TOKEN", "").strip()
        invoices = (InvoiceSource(settings.invoice_endpoint, settings.invoice_from, invoice_token, settings.invoice_account)
                    if settings.invoice_endpoint and invoice_token else None)
        sync = Sync(store, settings, QimenClient(settings.qimen) if settings.qimen else None, invoices)
        prior = settlement_report(store, include_rows=False)["check"] if not args.demo else None
        shop = prior["shop"]["id"] if prior and not store.local("settlement:56:default:start") else ""
        scope = Scope(56, shop, store.path.parent / "xhs-browser")
        settlement_sync = None if args.demo else SettlementSync(store, scope, collect_xhs, dashboard_sync=sync_finance)
        taobao_sync = None if args.demo else TaobaoSync(store, Scope(1, "", store.path.parent / "taobao-browser"))
        assistant = None if args.demo else OpenCode.from_environment(args.runtime / "opencode-work")
        with ExitStack() as servers:
            link = None
            if any((args.mobile_host, args.mobile_cert, args.mobile_key, args.mobile_user)):
                if not all((args.mobile_host, args.mobile_cert, args.mobile_key)):
                    raise ValueError("手机入口需要同时设置监听地址、HTTPS 证书和私钥")
                address = IPv4Address(args.mobile_host)
                if not address.is_private or address.is_unspecified or address.is_multicast or not 1 <= args.mobile_port <= 65535:
                    raise ValueError("手机入口须使用本机的私有 IPv4 地址和有效端口")
                tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                tls.load_cert_chain(args.mobile_cert, args.mobile_key)
                token = token_urlsafe(24)
                names = [name.strip() for name in args.mobile_user]
                if any(not name or len(name) > 60 or not name.isprintable() for name in names) or len(names) != len(set(names)):
                    raise ValueError("手机用户名须填写不同且不超过 60 字的姓名")
                accounts = {token_urlsafe(24): name for name in names}
                mobile = servers.enter_context(ThreadingHTTPServer((str(address), args.mobile_port),
                    request_handler(store, settings, sync, args.demo, assistant, str(address), token,
                                    mobile_accounts=accounts, settlement_sync=settlement_sync, taobao_sync=taobao_sync)))
                mobile.socket = tls.wrap_socket(mobile.socket, server_side=True)
                link = f"https://{address}:{mobile.server_port}/mobile#token={token}"
            server = servers.enter_context(ThreadingHTTPServer(("127.0.0.1", args.port),
                request_handler(store, settings, sync, args.demo, assistant, mobile_link=link, settlement_sync=settlement_sync,
                                taobao_sync=taobao_sync)))
            if args.demo:
                seed(store)
                seed_expenses(store)
            else:
                sync.start()
                settlement_sync.start(args.settlement_backfill)
                taobao_sync.start()
            url = f"http://127.0.0.1:{server.server_port}"
            print(f"miniFMS {'演示' if args.demo else '本地工作台'}  {url}", flush=True)
            if link:
                Thread(target=mobile.serve_forever, name="minifms-mobile", daemon=True).start()
                print(f"手机录入链接（含本次访问令牌）：{link}", flush=True)
                for key, name in accounts.items():
                    print(f"{name} 的手机工作台链接：{link.split('#')[0]}#token={key}", flush=True)
            if args.open:
                webbrowser.open(url)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                sync.close()
                if settlement_sync:
                    settlement_sync.close()
                if taobao_sync:
                    taobao_sync.close()
                if link:
                    mobile.shutdown()
    except (ValueError, OSError) as error:
        parser.exit(1, f"miniFMS 启动失败 · {error}\n")


if __name__ == "__main__":
    main()
