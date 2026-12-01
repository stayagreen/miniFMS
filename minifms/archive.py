import sqlite3
from datetime import date, timedelta

from .config import now
from .export import workbook_bytes
from .tax import quarter_dates, quarter_for, quarter_key, workbench


def archive_daily(store):
    today = now().date()
    directory = store.path.parent / "backups"
    directory.mkdir(exist_ok=True)
    target = directory / f"minifms-{today}.sqlite3"
    if not target.exists():
        staging = target.with_suffix(".tmp")
        with store.connect() as live:
            backup = sqlite3.connect(staging)
            try:
                live.backup(backup)
            finally:
                backup.close()
        staging.replace(target)

    quarter_start = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)
    end = quarter_start - timedelta(days=1)
    start = date(end.year, end.month - 2, 1)
    with store.connect() as db:
        feeds = store.feed_status(db)
    if not feeds or any(not feed["through"] or feed["through"] < str(end) or not feed["coverage_from"]
                        or feed["coverage_from"] > str(start) for feed in feeds):
        return
    if any(sum(feed["number"] == shop and feed["kind"] in ("orders", "refunds", "bills") for feed in feeds) < 3
           for shop in {feed["number"] for feed in feeds}):
        return
    if store.local("quarter_archive_day") == str(today):
        return
    reports = store.path.parent / "reports"
    reports.mkdir(exist_ok=True)
    report = reports / f"miniFMS-{end.year}-Q{end.month // 3}.xlsx"
    staging = report.with_suffix(".tmp")
    staging.write_bytes(workbook_bytes(store, start, end, ""))
    staging.replace(report)
    with store.connect() as db:
        store.note(db, "quarter_archive_day", str(today))


def archive_tax(store, settings):
    today = now().date()
    this_start, _ = quarter_dates(*quarter_for(today))
    year, quarter = quarter_for(this_start - timedelta(days=1))
    if store.local("tax_archive_day") == str(today):
        return
    report = workbench(store, settings, year, quarter)
    if not report["platform_coverage"] or report["total"] is None:
        return
    start, end = quarter_dates(year, quarter)
    directory = store.path.parent / "reports"
    directory.mkdir(exist_ok=True)
    target = directory / f"miniFMS-tax-{quarter_key(year, quarter)}-draft.xlsx"
    staging = target.with_suffix(".tmp")
    staging.write_bytes(workbook_bytes(store, start, end, "", tax=report))
    staging.replace(target)
    with store.connect() as db:
        store.note(db, "tax_archive_day", str(today))
