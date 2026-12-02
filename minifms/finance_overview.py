"""Combine platform reports without filling gaps or combining unlike balances."""

from .config import PLATFORMS
from .finance import METRICS, finance_report, sync_calendar
from .taobao import report as taobao_report
from .taobao_sync import calendar as taobao_calendar


def sum_available(values):
    amounts = [value for value in values if value is not None]
    return sum(amounts) if amounts else None


def all_platforms_report(store, start, end, detail="", offset=0):
    limit = offset + 30
    reports = {
        56: finance_report(store, start, end, detail=detail, limit=limit),
        1: taobao_report(store, start, end, detail=detail, limit=limit),
    }
    xhs, taobao = reports[56], reports[1]
    days = []
    for same_date in zip(xhs["days"], taobao["days"]):
        day = {"date": same_date[0]["date"], "incomplete": []}
        for kind in METRICS:
            if kind == "net":
                day[kind] = None
                continue
            amounts = [row[kind] for row in same_date]
            day[kind] = sum_available(amounts)
            if day[kind] is not None and (None in amounts or any(kind in row.get("incomplete", []) for row in same_date)):
                day["incomplete"].append(kind)
        days.append(day)

    metrics = {}
    for kind in METRICS:
        parts = {platform: report["metrics"][kind] for platform, report in reports.items()}
        missing = {day for metric in parts.values() for day in metric["missing_dates"]}
        limited = [PLATFORMS[platform] for platform, metric in parts.items() if metric.get("limited")]
        metrics[kind] = dict(
            value=None if kind == "net" else sum_available(metric["value"] for metric in parts.values()),
            missing=len(missing), missing_platforms=[PLATFORMS[p] for p, metric in parts.items() if metric["missing"]],
            partial=any(metric["partial"] for metric in parts.values()),
            limited=bool(limited), limited_note="、".join(limited) + "覆盖有限" if limited else "",
        )
    # Taobao's current goods statement excludes separately booked platform costs.
    metrics["net"].update(reconciliation_pending=True,
                          components=[
                              {"label": "小红书结算净到账", "value": xhs["metrics"]["net"]["value"]},
                              {"label": "淘宝货款净到账", "value": taobao["metrics"]["net"]["value"]},
                          ])
    metrics["refunds"].update({field: taobao["metrics"]["refunds"][field]
                                for field in ("posted_value", "posted_days", "posted_total_days")})

    entries = [dict(entry, platform=PLATFORMS[platform]) for platform, report in reports.items() for entry in report["entries"]]
    entries.sort(key=lambda entry: entry["occurred"].replace("T", " ", 1), reverse=True)
    balances = [
        {"label": "小红书期末店铺余额", "value": xhs["balance"]},
        {"label": "淘宝当前可提现余额", "value": taobao["current_balance"]},
    ]
    return dict(start=str(start), end=str(end), today=xhs["today"], shop={"name": "全平台"},
                metrics=metrics, days=days, balances=balances,
                synced_at=max(report["synced_at"] for report in reports.values()),
                month_verified=all(report["month_verified"] for report in reports.values()),
                coverage_note="全平台实际净到账待核对。淘宝提现与可提现余额覆盖聚合结算账户。",
                detail_basis=("按平台列示已取得的明细。淘宝货款金额待核对独立扣费。" if detail == "net"
                              else "明细标注所属平台。"), entries=entries[offset:limit],
                more=len(entries) > limit or any(report["more"] for report in reports.values()))


def coverage_state(states):
    if states == {"done"}:
        return "done"
    if states & {"done", "partial"}:
        return "partial"
    if "error" in states:
        return "error"
    if "waiting" in states:
        return "waiting"
    return "unavailable" if states == {"unavailable"} else "missing"


def all_platforms_calendar(store, month, statuses):
    xhs = sync_calendar(store, month, statuses["56"])
    taobao = taobao_calendar(store, month, statuses["1"])
    days = []
    for xhs_day, tb_day in zip(xhs["days"], taobao["days"]):
        metrics = {}
        for kind in METRICS:
            left, right = xhs_day["metrics"][kind], tb_day["metrics"][kind]
            metrics[kind] = dict(state=coverage_state({left["state"], right["state"]}),
                                 message=f"小红书 · {left['message']}　淘宝 · {right['message']}")
        days.append(dict(date=xhs_day["date"], metrics=metrics,
                         state=coverage_state({metric["state"] for metric in metrics.values()})))
    return dict(month=month, today=xhs["today"], shop={"name": "全平台"}, days=days,
                complete=sum(day["state"] == "done" and day["date"] < xhs["today"] for day in days),
                closed_days=xhs["closed_days"], month_verified=xhs["month_verified"] and taobao["month_verified"],
                synced_at=max(xhs["synced_at"], taobao["synced_at"]))
