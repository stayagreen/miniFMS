import hashlib
import json
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .config import CHINA, PLATFORMS, Qimen, Shop, now


METHODS = {
    "shops": ("wdt.shop.query", "shoplist"),
    "orders": ("wdt.vip.api.trade.query", "trade_list"),
    "refunds": ("wdt.vip.api.refund.query", "trade_list"),
    "bills": ("wdt.fa.api.account.detail.query", "account_list"),
}


class SourceError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def text(value, fallback=""):
    return str(value).strip() if value is not None and value != "" else fallback


def identity(value, label):
    if isinstance(value, (str, int)) and not isinstance(value, bool) and text(value):
        return text(value)
    raise SourceError(f"缺少有效的{label}")


def cents(value):
    try:
        amount = Decimal(str(value).strip().replace(",", ""))
        if not amount.is_finite() or abs(amount) >= 10**13:
            raise ValueError
        return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError):
        raise SourceError("金额缺失或格式不正确") from None


def timestamp(value, required=True):
    try:
        parsed = datetime.fromisoformat(text(value))
        if parsed.year >= 2000:
            return (parsed.astimezone(CHINA) if parsed.tzinfo else parsed).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        pass
    if required:
        raise SourceError("日期缺失或格式不正确")
    return None


def sign(parameters, secret):
    pairs = "".join(key + str(parameters[key]) for key in sorted(parameters))
    return hashlib.md5((secret + pairs + secret).encode("utf-8"), usedforsecurity=False).hexdigest().upper()


class QimenClient:
    def __init__(self, settings: Qimen):
        self.settings = settings
        self.opener = build_opener(NoRedirect())
        self.last_request = 0.0

    def call(self, method, parameters):
        delay = 1.05 - (monotonic() - self.last_request)
        if delay > 0:
            sleep(delay)
        self.last_request = monotonic()
        settings = self.settings
        payload = {
            **parameters, "method": method, "sid": settings.sid, "app_key": settings.app_key,
            "target_app_key": settings.target_app_key, "timestamp": now().strftime("%Y-%m-%d %H:%M:%S"),
            "format": "json", "sign_method": "md5", "v": "2.0",
        }
        payload["sign"] = sign(payload, settings.secret)
        request = Request(settings.endpoint, data=urlencode(payload).encode("ascii"), method="POST",
                          headers={"Accept": "application/json"})
        try:
            with self.opener.open(request, timeout=25) as response:
                content = response.read(16 * 1024 * 1024 + 1)
            if len(content) > 16 * 1024 * 1024:
                raise SourceError("平台响应过大")
            result = json.loads(content, parse_float=Decimal)
        except HTTPError as error:
            raise SourceError(f"奇门请求失败（HTTP {error.code}）") from None
        except (URLError, TimeoutError, OSError):
            raise SourceError("奇门连接失败或超时") from None
        except (UnicodeError, ValueError):
            raise SourceError("奇门返回的内容无法解析") from None
        if not isinstance(result, dict):
            raise SourceError("奇门响应结构不正确")
        data = result.get(method.replace(".", "_") + "_response", result)
        error = result.get("error_response")
        if isinstance(error, dict):
            data = error
        if not isinstance(data, dict):
            raise SourceError("奇门响应结构不正确")
        code = data.get("errorcode", data.get("code"))
        if error is not None or data.get("flag") == "failure" or str(code) != "0":
            error_code = text(data.get("sub_code", code), "未知")
            if not error_code.replace("-", "").replace("_", "").isalnum() or len(error_code) > 32:
                error_code = "未知"
            raise SourceError(f"奇门未返回数据（{error_code}），请检查权限、服务状态和签名配置")
        return data

    def pages(self, kind, parameters):
        method, key = METHODS[kind]
        size = 50
        for page in range(1000):
            result = self.call(method, {**parameters, "page_no": page, "page_size": size})
            rows = result.get(key)
            if page == 0:
                try:
                    total = int(result["total_count"]) if result.get("total_count") is not None else None
                except (TypeError, ValueError):
                    raise SourceError(f"{method} 返回了无效的总记录数") from None
            if rows is None and (total == 0 or (page > 0 and total is None and key in result)):
                rows = []
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise SourceError(f"{method} 缺少可识别的明细列表")
            yield from rows
            read = page * size + len(rows)
            if len(rows) < size:
                if total is not None and read < total:
                    raise SourceError(f"{method} 提前结束分页")
                return
            if total is not None and read >= total:
                return
        raise SourceError(f"{method} 超过分页上限")

    def shops(self):
        for row in self.pages("shops", {"is_disabled": 0, "platform_ids": "1,56"}):
            platform = int(row["platform_id"])
            if platform in PLATFORMS:
                number = identity(row.get("shop_no"), "店铺编号")
                yield Shop(number, text(row.get("shop_name"), number), platform)

    def fetch(self, kind, shop, start, end):
        params = {"shop_no": shop.number, "start_time": start, "end_time": end}
        for row in self.pages(kind, params):
            if text(row.get("shop_no")) != shop.number or text(row.get("platform_id")) != str(shop.platform):
                raise SourceError("来源返回的店铺编号或平台与当前任务不一致")
            yield NORMALIZE[kind](row)


def order(row):
    number = identity(row.get("tid"), "平台订单号")
    state = int(row["trade_status"])
    pay_state = int(row["pay_status"])
    paid_at = timestamp(row.get("pay_time"), required=pay_state in {1, 2}) if pay_state else None
    items = []
    for item in row.get("goods_list") or []:
        items.append((identity(item.get("oid"), "子订单号"), text(item.get("spec_no") or item.get("goods_no")),
                      text(item.get("goods_name"), "商品"), text(item.get("num")),
                      cents(item["paid"]) if item.get("paid") not in (None, "") else None))
    if len({item[0] for item in items}) != len(items):
        raise SourceError("同一订单内的子订单号重复")
    return number, timestamp(row.get("modified")), (
        timestamp(row.get("trade_time")), paid_at, state, pay_state,
        cents(row["paid"]) if paid_at else 0,
        cents(row["platform_cost"]) if row.get("platform_cost") not in (None, "") else None,
    ), items


def refund(row):
    status = int(row["status"])
    success = status == 5
    occurred = timestamp(row.get("current_phase_timeout"), required=False) if success else None
    occurred = occurred or timestamp(row.get("refund_time"), required=success)
    return identity(row.get("refund_no"), "退款单号"), timestamp(row.get("modified")), (
        identity(row.get("tid"), "退款关联订单号"), status, occurred,
        cents(row["actual_refund_amount"]) if success else 0,
    )


def bill(row):
    return identity(row.get("rec_id"), "平台账单记录 ID"), timestamp(row.get("created")), (
        timestamp(row.get("create_time")), text(row.get("raw_order_no")), text(row.get("order_no")),
        text(row.get("pay_order_no")), text(row.get("item_id")), text(row.get("sub_item_id")),
        text(row.get("item_name"), "未分类"), cents(row.get("in_amount")), cents(row.get("out_amount")),
    )


NORMALIZE = {"orders": order, "refunds": refund, "bills": bill}
