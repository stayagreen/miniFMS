import json
import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
CHINA = timezone(timedelta(hours=8))
PLATFORMS = {1: "淘宝", 56: "小红书"}
DEFAULT_TAX_PORTAL = "https://etax.guangdong.chinatax.gov.cn/"


def now():
    return datetime.now(CHINA)


@dataclass(frozen=True)
class Shop:
    number: str
    name: str
    platform: int


@dataclass(frozen=True)
class Qimen:
    endpoint: str
    sid: str
    app_key: str
    secret: str
    target_app_key: str

    def __post_init__(self):
        url = urlsplit(self.endpoint)
        host = url.hostname or ""
        if (url.scheme != "https" or not host.endswith(".api.taobao.com")
                or url.path not in {"/router/qm", "/router/qmtest"}
                or url.netloc != host or url.query or url.fragment):
            raise ValueError("奇门地址必须是服务商授权通知中的 HTTPS 淘宝奇门地址")


@dataclass(frozen=True)
class Settings:
    qimen: Qimen | None
    start: date
    interval: int
    cost_file: Path | None
    cost_sheet: str
    cost_columns: dict[str, str]
    shops: tuple[Shop, ...] = ()
    tax_file: Path | None = None
    expense_file: Path | None = None
    expense_sheet: str = ""
    tax_portal: str = DEFAULT_TAX_PORTAL
    invoice_endpoint: str = ""
    invoice_from: date = date(2000, 1, 1)
    invoice_account: str = ""
    settlement_cost_file: Path | None = None


def tax_portal(value):
    url = urlsplit(value)
    host = url.hostname or ""
    if url.scheme != "https" or not host.endswith(".chinatax.gov.cn") or url.netloc != host:
        raise ValueError("开票入口须为中国税务机关的 HTTPS 官网地址")
    return value


def get_settings(path: Path):
    raw = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    values = [os.environ.get(f"MINIFMS_{key}", "").strip() for key in (
        "QIMEN_ENDPOINT", "QIMEN_SID", "QIMEN_APP_KEY", "QIMEN_SECRET", "QIMEN_TARGET_APP_KEY",
    )]
    if any(values) and not all(values):
        raise ValueError("奇门连接信息不完整，请设置 README 中的五项环境变量")
    qimen = Qimen(*values) if all(values) else None
    interval = int(raw.get("sync_minutes", 30))
    if not 5 <= interval <= 1440:
        raise ValueError("同步间隔须在 5 至 1440 分钟之间")
    first_day = date.fromisoformat(raw.get("sync_from", str(now().date() - timedelta(days=7))))
    if not date(2000, 1, 1) <= first_day <= now().date():
        raise ValueError("同步起始日须在 2000 年至今天之间")
    cost = raw.get("purchase", {})
    file = (path.resolve().parent / cost["file"]).resolve() if cost.get("file") else None
    tax = raw.get("tax", {})
    tax_file = (path.resolve().parent / tax["file"]).resolve() if tax.get("file") else None
    expense = raw.get("expenses", {})
    expense_file = (path.resolve().parent / expense["file"]).resolve() if expense.get("file") else None
    invoice = raw.get("invoices", {})
    invoice_from = date.fromisoformat(invoice.get("from", "2000-01-01"))
    invoice_account = invoice.get("account", "").strip()
    settlement = raw.get("settlement", {})
    settlement_file = (path.resolve().parent / settlement["cost_file"]).resolve() if settlement.get("cost_file") else None
    if not date(2000, 1, 1) <= invoice_from <= now().date():
        raise ValueError("发票同步起始日须在 2000 年至今天之间")
    shops = tuple(Shop(str(entry["number"]), str(entry["name"]), int(entry["platform"]))
                  for entry in raw.get("shops", []))
    if any(shop.platform not in PLATFORMS or not shop.number.strip() for shop in shops):
        raise ValueError("店铺须使用有效店铺编号和平台编号（淘宝 1、小红书 56）")
    if len({shop.number for shop in shops}) != len(shops):
        raise ValueError("店铺编号重复")
    return Settings(qimen, first_day, interval, file, cost.get("sheet", ""), cost.get("columns", {}), shops,
                    tax_file, expense_file, expense.get("sheet", ""), tax_portal(tax.get("portal", DEFAULT_TAX_PORTAL)),
                    invoice.get("endpoint", ""), invoice_from, invoice_account, settlement_file)
