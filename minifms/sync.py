import logging
from datetime import date, timedelta
from threading import Event, Lock, Thread

from .archive import archive_daily, archive_tax
from .config import now
from .expenses import read_expenses
from .invoices import InvoiceError, sync_invoices
from .purchase import read_purchase
from .qimen import SourceError


FEEDS = {"orders": "订单", "refunds": "退款", "bills": "平台账单"}
LOGGER = logging.getLogger(__name__)


class Sync:
    def __init__(self, store, settings, source=None, invoices=None):
        self.store = store
        self.settings = settings
        self.source = source
        self.invoices = invoices
        self.lock = Lock()
        self.stop = Event()
        self.last_expense_version = None

    def start(self):
        Thread(target=self._loop, name="minifms-sync", daemon=True).start()
        if self.settings.expense_file:
            Thread(target=self._expense_loop, name="minifms-expenses", daemon=True).start()
        if self.invoices:
            Thread(target=self._invoice_loop, name="minifms-invoices", daemon=True).start()

    def close(self):
        self.stop.set()

    def _loop(self):
        while not self.stop.is_set():
            try:
                more = self.run()
            except Exception:
                LOGGER.exception("同步任务异常")
                more = False
            self.stop.wait(5 if more else self.settings.interval * 60)

    def run(self):
        if not self.lock.acquire(blocking=False):
            return False
        try:
            self._purchase()
            if self.source is None:
                if self.settings.cost_file or self.settings.tax_file or self.store.local("expense_at") or self.store.has_expenses():
                    self._archive()
                return False
            try:
                shops = self.settings.shops or tuple(self.source.shops())
                if not shops:
                    raise SourceError("授权来源未返回小红书或淘宝店铺")
                self.store.register(shops)
            except (SourceError, ValueError, KeyError, TypeError) as error:
                self._note("source_error", str(error) if isinstance(error, SourceError) else "店铺配置或来源响应不正确")
                return False
            self._note("source_error", "")
            more = False
            for shop in shops:
                for kind in FEEDS:
                    if self.stop.is_set():
                        return False
                    more = self._feed(shop, kind) or more
            if not more:
                self._archive()
            return more
        finally:
            self.lock.release()

    def _note(self, name, value):
        with self.store.connect() as db:
            self.store.note(db, name, value)

    def _expense_loop(self):
        while not self.stop.is_set():
            try:
                self.refresh_expenses()
            except Exception:
                LOGGER.exception("支出表同步异常")
            self.stop.wait(20)

    def _invoice_loop(self):
        while not self.stop.is_set():
            more = False
            try:
                more = sync_invoices(self.store, self.invoices)
            except InvoiceError as error:
                self._note(f"invoice_error:{self.invoices.key}", str(error))
            except Exception:
                LOGGER.exception("发票同步任务异常")
                self._note(f"invoice_error:{self.invoices.key}", "发票同步暂时失败，将自动重试")
            self.stop.wait(2 if more else self.settings.interval * 60)

    def refresh_expenses(self):
        try:
            info = self.settings.expense_file.stat()
            version = (info.st_ino, info.st_size, info.st_mtime_ns)
            if self.last_expense_version == version:
                return
            read_expenses(self.store, self.settings.expense_file, self.settings.expense_sheet)
            self.last_expense_version = version
            error = ""
        except FileNotFoundError:
            self.last_expense_version = None
            error = "支出表暂时找不到，正在显示上次成功读取的记录" if self.store.local("expense_at") else ""
        except SourceError as issue:
            error = str(issue)
        except Exception:
            error = "支出表暂时无法读取，请检查工作簿、工作表和保存状态"
        if error != self.store.local("expense_error"):
            self._note("expense_error", error)

    def _purchase(self):
        if self.settings.cost_file is None:
            return
        try:
            read_purchase(self.store, self.settings)
            self._note("purchase_error", "")
        except SourceError as error:
            self._note("purchase_error", str(error))
        except Exception:
            self._note("purchase_error", "采购表暂时无法读取，请检查文件路径、工作表和保存状态")

    def _archive(self):
        try:
            archive_daily(self.store)
            if self.settings.tax_file:
                archive_tax(self.store, self.settings)
            self._note("archive_error", "")
        except Exception:
            LOGGER.exception("定期存档失败")
            self._note("archive_error", "本地备份或季度核对表暂未生成")

    def _feed(self, shop, kind):
        today = now().date()
        self.store.prepare_feed(shop.number, kind, self.settings.start)
        state = self.store.state(shop.number, kind)
        first = date.fromisoformat(state["coverage_from"])
        if state.get("through"):
            through = date.fromisoformat(state["through"])
            first = max(first, through + timedelta(days=1) if through < today - timedelta(days=2)
                        else through - timedelta(days=1))
        last = min(first + timedelta(days=13), today)
        current = first
        while current <= last and not self.stop.is_set():
            start = f"{current} 00:00:00"
            end = now().strftime("%Y-%m-%d %H:%M:%S") if current == today else f"{current} 23:59:59"
            try:
                records = list(self.source.fetch(kind, shop, start, end))
                self.store.save_day(shop.number, kind, current, records, current < today)
            except (SourceError, TypeError, ValueError, KeyError) as error:
                message = str(error) if isinstance(error, SourceError) else "来源字段与账单格式不符"
                self.store.sync_error(shop.number, kind, f"{current} {FEEDS[kind]}：{message}")
                return False
            current += timedelta(days=1)
        return last < today
