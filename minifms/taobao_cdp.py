"""Read Taobao shop data through the visible QianNiu pages in its local CDP profile."""

import csv
import json
import re
from collections import Counter
from calendar import monthrange
from datetime import date, datetime, timedelta
from io import StringIO
from pathlib import Path
from threading import Event
from urllib.parse import parse_qs, urljoin, urlsplit

from .config import now
from .settlement import source_id
from .taobao import CASH_REFUNDS, DAILY_EXPENSE_TYPES
from .xhs_cdp import LoginRequired, cash_amount, open_browser, open_page


ORIGIN = "https://qn.taobao.com"
HOME = ORIGIN + "/home.htm/QnworkbenchHome/"
SOLD = "/home.htm/trade-platform/tp/sold"
REFUNDS = "/home.htm/trade-platform/refund-list"
CAPITAL = "/home.htm/whale-accountant/pay/capital/home"
GOODS_DAILY = "/home.htm/whale-accountant/bill/summary?billType=day&billDirection=income"
EXPENSE_MONTH = "/home.htm/whale-accountant/bill/summary?billDirection=expense&billType=month"
EXPENSE_DAILY = "/home.htm/whale-accountant/bill/summary?billDirection=expense&billType=day"
DEPOSIT = "/home.htm/deposit"
DEPOSIT_FRAME = 'iframe[src^="https://jibu.taobao.com/"]'
SHELL_SHOP = '[class^="shopName--"]:visible'
SHELL_ACCOUNT = '[class^="userName--"]:visible'
LOGIN_HOSTS = {"login.taobao.com", "loginmyseller.taobao.com"}
CASH_COLUMNS = ("入账时间", "支付流水号", "淘宝订单编号", "入账类型", "收入金额（元）", "支出金额（元）", "业务描述")
WITHDRAW_COLUMNS = ("提现请求单号", "提现金额（元）", "提现状态", "提现成功时间")
MONTH_COLUMNS = ("日期", "明细笔数", "收入金额（元）", "支出金额（元）", "期末余额（元）")
GOODS_COLUMNS = ("业务大类", "日期", "收入金额合计（元）", "退款金额合计（元）")
PLATFORM_FEES = {"合作费用扣款"}
CASH_TRANSFERS = {"提现", "提现失败退回", "保证金扣款", "保证金扣款退回", "转账", "转账退回"}
ORDER_NUMBER = re.compile(r"(?<!\d)\d{12,}(?!\d)")
STAMP = re.compile(r"20\d\d-\d\d-\d\d(?:[ T]\d\d:\d\d(?::\d\d)?)?")
AMOUNT = re.compile(r"[¥￥]\s*([\d,]+(?:\.\d{1,2})?)")
REFUND_AMOUNT = re.compile(r"(?:实际退款金额|退款总额|退款金额)[：:\s]*[¥￥]\s*([\d,.]+)")
EMPTY = re.compile(r"暂无(?:相关数据|数据|记录)|没有符合条件|未查询到|没有找到|没有相关|暂无订单|没有订单|^没有数据$")


def launch(profile):
    return open_browser(profile, home=HOME)


def visit(page, path):
    page.goto(ORIGIN + path, wait_until="domcontentloaded", timeout=20_000)
    if urlsplit(page.url).hostname in LOGIN_HOSTS:
        raise LoginRequired("请在千牛专用浏览器重新登录店铺")


def close_guide(page):
    for _ in range(6):
        guide = page.locator(".driver-popover:visible")
        if not guide.count():
            return
        button = guide.locator("button.driver-popover-close-btn:visible, button.driver-popover-next-btn:visible")
        if not button.count():
            raise ValueError("千牛页面有新手引导，请在专用浏览器完成引导")
        button.first.click()
        page.wait_for_timeout(200)


def identity(page):
    from playwright.sync_api import TimeoutError

    try:
        name = page.locator(SHELL_SHOP).inner_text(timeout=12_000).strip()
        account = page.locator(SHELL_ACCOUNT).inner_text(timeout=7000).strip()
    except TimeoutError:
        address = page.url.split("?", 1)[0]
        prompt = page.locator("body").inner_text(timeout=3000)[:500]
        if urlsplit(address).hostname in LOGIN_HOSTS or any(text in prompt for text in ("扫码登录", "密码登录", "安全验证")):
            raise LoginRequired("请在千牛专用浏览器登录店铺") from None
        raise ValueError("千牛店铺身份暂未加载") from None
    if not name or not account or len(name) > 100 or len(account) > 100:
        raise ValueError("千牛店铺身份不可用")
    return dict(id=source_id("taobao:" + account + ":" + name), name=name, platform=1)


def select_dates(page, first_input, last_input, first, last, *, anchor=None):
    first_input.click()
    calendar = page.locator('td[title^="20"]:visible')
    if not calendar.count():
        raise ValueError("千牛日期选择器暂不可用")
    def cell(day):
        return page.locator(f'td[title="{day}"]:visible:not([aria-disabled="true"]):not([class*="disabled"])')

    for day in (first, last):
        for _ in range(14):
            preferred = cell(day).filter(visible=True)
            if preferred.count():
                preferred.first.click()
                break
            visible_day = calendar.first.get_attribute("title")
            if not visible_day:
                raise ValueError("千牛日历月份不可读")
            direction = "上个月" if str(day) < visible_day else "下个月"
            arrow = page.locator(f'button[title="{direction}"]:visible')
            if arrow.count():
                arrow.first.click()
            elif direction == "上个月":
                page.locator("button.next-calendar2-header-left-btn:visible").nth(1).click()
            else:
                page.locator("button.next-calendar2-header-right-btn:visible").first.click()
        else:
            raise ValueError("日期超出千牛日历可查范围")
    overlay = page.locator(".next-overlay-inner:visible")
    time_fields = overlay.get_by_placeholder("HH:mm:ss", exact=True)
    time_range = time_fields.count() == 2
    if time_range:
        for field, value in zip(time_fields.all(), ("00:00:00", "23:59:59")):
            field.fill(value)
            field.press("Enter")
    confirm = overlay.get_by_role("button", name="确定", exact=True)
    for button in confirm.all():
        if button.is_enabled():
            button.click()
            break
    expected = (str(first), str(last))
    if time_range:
        expected = (str(first) + " 00:00:00", str(last) + " 23:59:59")
    if (first_input.input_value(), last_input.input_value()) != expected:
        raise ValueError(f"{anchor or '千牛'}日期筛选未生效")


def select_months(page, first_input, last_input, first, last):
    if (first_input.input_value(), last_input.input_value()) == (first, last):
        return
    first_input.click()
    cells = page.locator('td[title^="20"][title$="-01"]:visible')
    for month in (first, last):
        desired = int(month[:4])
        for _ in range(20):
            cells.first.wait_for(timeout=3000)
            exact = page.locator(f'td[title="{month}"]:visible')
            target = exact.filter(visible=True).and_(page.locator('td:not([aria-disabled="true"]):not([class*="disabled"])'))
            if target.count():
                target.first.click()
                break
            panel = cells.first.locator("xpath=ancestor::table[1]/../..")
            year_label = panel.get_by_role("button", name=re.compile(r"^20\d\d年$")).inner_text()
            year = int(year_label[:4])
            if year == desired:
                raise ValueError(f"千牛月份不可选择 {month}")
            direction = "left" if desired < year else "right"
            arrow = page.locator(f'button.next-calendar2-header-{direction}-btn:visible, button.wn-calendar2-header-{direction}-btn:visible')
            if not arrow.count() or arrow.first.is_disabled():
                raise ValueError(f"千牛月份超出选择范围 {month}")
            arrow.first.click()
        else:
            raise ValueError(f"千牛月份翻页未到达 {month}")
    if (first_input.input_value(), last_input.input_value()) != (first, last):
        raise ValueError("千牛月份筛选未生效")


def date_form(page, label, selector=".next-form-item"):
    return page.locator(selector).filter(has=page.get_by_text(label, exact=True)).filter(
        has=page.get_by_placeholder("起始日期", exact=True))


def refresh(page, button):
    button.click()
    page.wait_for_timeout(800)
    busy = page.locator(".next-loading-indicator:visible, .next-loading-wrap:visible .next-loading-tip:visible")
    if busy.count():
        busy.first.wait_for(state="hidden", timeout=10_000)


class PageLimit(ValueError):
    pass


def pages(page, scope, reader, stop):
    previous = None
    index = 1
    while not stop.is_set():
        rows = reader()
        next_page = scope.locator("button.next-next:visible, button.wn-next:visible").last
        selected = scope.locator('[aria-current="page"]:visible,.next-pagination-item.next-current:visible,.wn-pagination-item-active:visible').last
        marker = selected.inner_text() if selected.count() else None
        if previous and rows == previous[0] and (not marker or marker == previous[1]):
            raise ValueError("千牛翻页后数据未更新")
        yield from rows
        if not next_page.count() or next_page.is_disabled():
            return
        if index >= 200:
            raise PageLimit("千牛当前查询页数过多，请缩短查询日期")
        index += 1
        refresh(page, next_page)
        previous = (rows, marker)


def text_stamp(value):
    match = STAMP.search(value)
    if not match:
        raise ValueError("千牛记录缺少可核实的时间")
    stamp = match.group().replace(" ", "T")
    if len(stamp) > 10:
        datetime.fromisoformat(stamp)
    else:
        date.fromisoformat(stamp)
    return stamp


def order_ref(value):
    match = ORDER_NUMBER.search(value)
    return source_id(match.group()) if match else ""


def record(stamp, label, amount, reference, order="", order_label=""):
    return dict(occurred=stamp, name=label, amount=amount, reference=reference, order=order, order_label=order_label)


def order_rows(page):
    return page.locator("table.next-table-row:visible").evaluate_all("""tables => tables.map(table => {
        const rows = Array.from(table.rows);
        const header = rows.find(row => row.classList.contains('next-table-group-header'));
        const main = rows.find(row => row.cells.length === 7);
        if (!header || !main) return null;
        const text = header.innerText;
        const id = text.match(/订单号[：:\\s]*(\\d{12,})/)?.[1] || '';
        return [id, text.match(/创建时间[：:\\s]*(\\d{4}-\\d{2}-\\d{2})/)?.[1] || '',
                main.cells[5].innerText.trim(), main.cells[4].innerText.trim()];
    })""")


def orders(page, first, last, stop, refund_links=None):
    if page.url.split("?", 1)[0] != ORIGIN + SOLD:
        visit(page, SOLD)
    page.get_by_role("button", name="搜索订单", exact=True).wait_for()
    page.wait_for_timeout(900)
    close_guide(page)
    for count in range((last - first).days + 1):
        if stop.is_set():
            return
        day = first + timedelta(days=count)
        history = day < now().date() - timedelta(days=89)
        if history:
            raise ValueError("该日已进入历史订单库，网页版历史筛选只提供创建日期")
        fields = date_form(page, "付款时间")
        select_dates(page, fields.get_by_placeholder("起始日期"), fields.get_by_placeholder("结束日期"), day, day)
        refresh(page, page.get_by_role("button", name="搜索订单", exact=True))
        reported = re.search(r"共查询到\s*([\d,]+)\s*个订单", page.locator("body").inner_text())
        if not reported:
            raise ValueError("千牛页面没有返回订单笔数")

        def read():
            result = order_rows(page)
            if refund_links is not None and result:
                links = page.locator("table.next-table-row:visible").evaluate_all("""tables => tables.map(table =>
                    [...table.querySelectorAll('a[href]')].filter(a => a.innerText.trim() === '退款成功')
                        .map(a => a.getAttribute('href')))""")
                for order, references in zip(result, links):
                    if order:
                        refund_links.update((order[0], link) for link in references)
            if not result and not page.get_by_text(EMPTY).first.count():
                raise ValueError("千牛订单查询未返回可识别的列表")
            return result

        result = []
        observed = 0
        for row in pages(page, page, read, stop):
            if row is None:
                raise ValueError("千牛订单行格式已变化")
            number, created, price, state = row
            ref = order_ref(number)
            amount = AMOUNT.search(price)
            if not ref or not created or created > str(day) or not amount:
                raise ValueError("千牛订单缺少订单号或实收金额，或查询未按付款日生效")
            value = cash_amount(amount.group(1))
            observed += 1
            if value or not state.startswith("交易关闭"):
                result.append(record(str(day), "订单实收", value, ref, ref, number[-6:]))
        if not stop.is_set() and observed != int(reported.group(1).replace(",", "")):
            raise ValueError("千牛订单列表与查询笔数不一致")
        yield ("sales", day, day, result, False)


def completed_exchange_without_refund(address, text):
    return (address.hostname == "qn.taobao.com" and address.path == REFUNDS + "/detail"
            and parse_qs(address.query).get("type") == ["6"]
            and re.search(r"换货完成时间[：:]\s*20\d\d-\d\d-\d\d", text) is not None
            and re.search(r"退款成功时间|退款完成时间|退款金额|退款总额|退还差价", text) is None)


def refund_link(href):
    address = urlsplit(urljoin(ORIGIN, href))
    query = parse_qs(address.query)
    refs = query.get("disputeId", query.get("bizOrderId", []))
    if (address.scheme, address.netloc, address.path) != ("https", "qn.taobao.com", REFUNDS + "/detail"):
        return None
    if len(refs) != 1 or not ORDER_NUMBER.fullmatch(refs[0]):
        return None
    return address.geturl(), source_id(refs[0]) if "disputeId" in query else ""


def refunds_from_order_links(page, links, known, stop):
    from playwright.sync_api import Error

    records, unresolved = [], False
    for number, href in sorted(links):
        if stop.is_set():
            break
        link = refund_link(href)
        if not link or not ORDER_NUMBER.fullmatch(number):
            unresolved = True
            continue
        url, ref = link
        if ref in known:
            continue
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=15_000)
            if urlsplit(page.url).hostname in LOGIN_HOSTS:
                raise LoginRequired("请在千牛专用浏览器重新登录店铺")
            marker = page.get_by_text(re.compile(r"^(退款成功时间|换货完成时间)[：:]")).first
            marker.wait_for(timeout=10_000)
            text = page.locator("body").inner_text()
            address = urlsplit(page.url)
            if completed_exchange_without_refund(address, text):
                continue
            success = page.get_by_text(re.compile(r"^退款成功时间[：:]"))
            stamp = text_stamp(success.first.inner_text(timeout=4000))
            amount = REFUND_AMOUNT.search(text)
            resolved = refund_link(page.url)
            shown_id = re.search(r"(?:售后单号|售后编号|退款单号|退款编号)[：:\s]*(\d{12,})", text)
            actual_ref = resolved[1] if resolved and resolved[1] else source_id(shown_id.group(1)) if shown_id else ""
            if not amount or not resolved or not actual_ref or stamp[:10] > str(now().date()) or (ref and actual_ref != ref):
                unresolved = True
                continue
            if actual_ref in known:
                continue
            records.append(dict(record(stamp, "退款成功", cash_amount(amount.group(1)), actual_ref,
                                       order_ref(number), number[-6:]), verified_by_order=True))
            known.add(actual_ref)
        except LoginRequired:
            raise
        except (Error, ValueError):
            unresolved = True
    return records, unresolved


def successful_refunds(page, first, last, stop, checkpoint=None):
    from playwright.sync_api import Error

    today = now().date()
    if first < today - timedelta(days=89):
        raise ValueError("较早退款的成功时点需核实平台历史可查范围")
    windows = [(left, min(left + timedelta(days=20), today))
               for left in (first + timedelta(days=i) for i in range(0, (today - first).days + 1, 21))]
    records, coverage = {}, 0
    while windows and not stop.is_set():
        left, right = windows.pop(0)
        try:
            found, limited = refunds_for_modified_range(page, first, last, left, right, stop)
        except PageLimit:
            if left == right:
                coverage = 2
                continue
            middle = left + (right - left) // 2
            windows[0:0] = [(left, middle), (middle + timedelta(days=1), right)]
            continue
        except LoginRequired:
            raise
        except (Error, ValueError):
            coverage = 2
            continue
        records.update((row["reference"], row) for row in found)
        coverage = max(coverage, limited)
        if checkpoint and found:
            checkpoint(found)
    return list(records.values()), coverage


def refunds_for_modified_range(page, first, last, modified_first, modified_last, stop):
    from playwright.sync_api import TimeoutError

    today = now().date()
    if first < today - timedelta(days=89):
        raise ValueError("较早退款的成功时点需核实平台历史可查范围")
    visit(page, REFUNDS)
    search = page.get_by_role("button", name="搜索售后单", exact=True)
    search.wait_for()
    page.wait_for_timeout(900)
    close_guide(page)
    expand = page.get_by_role("button", name=re.compile("展开筛选项"))
    if expand.is_visible():
        expand.click()
    status = page.locator(".next-form-item").filter(has=page.get_by_text("售后状态", exact=True))
    combo = status.get_by_role("combobox")
    combo.click()
    for label in ("进行中的订单", "退款成功"):
        option = page.get_by_role("option").filter(has_text=re.compile("^" + label + "$"))
        if not option.is_visible():
            combo.click()
        selected = "next-selected" in (option.get_attribute("class") or "")
        if selected != (label == "退款成功"):
            option.click()
    combo.press("Escape")
    application = date_form(page, "申请时间")
    applied = application.get_by_placeholder("起始日期", exact=True).input_value()
    applied_until = application.get_by_placeholder("结束日期", exact=True).input_value()
    if applied and applied[:10] > str(first):
        raise ValueError("该日已早于千牛售后申请可查范围")
    modified = date_form(page, "最近修改时间")
    select_dates(page, modified.get_by_placeholder("起始日期", exact=True),
                 modified.get_by_placeholder("结束日期", exact=True), modified_first, modified_last)
    refresh(page, search)
    rows = page.locator("tbody tr:visible").filter(has=page.get_by_text("查看详情", exact=True))

    def read():
        candidates = rows.evaluate_all("""rows => rows.map((row, index) => {
            const text = row.innerText;
            const heading = row.previousElementSibling?.innerText || '';
            return [index, heading.match(/售后单号[：:\\s]*(\\d{12,})/)?.[1] || '',
                    heading.match(/订单编号[：:\\s]*(\\d{12,})/)?.[1] || '',
                    text.match(/退款总额[：:\\s]*[¥￥]\\s*([\\d,.]+)/)?.[1] || '',
                    text.includes('退款成功')];
        })""")
        if not candidates and not page.get_by_text(EMPTY).first.count():
            raise ValueError("千牛售后查询未返回可识别的结果")
        return candidates

    records = []
    unresolved = False
    failures = 0
    for index, ref, number, amount, success in pages(page, page, read, stop):
        if stop.is_set():
            break
        if not ref or not number or not success:
            raise ValueError("千牛售后列表的编号或状态无法核对")
        try:
            with page.context.expect_page(timeout=8000) as popup:
                rows.nth(index).get_by_text("查看详情", exact=True).click()
        except TimeoutError:
            unresolved = True
            failures += 1
            if failures >= 3:
                break
            continue
        detail = popup.value
        try:
            success_time = detail.get_by_text(re.compile(r"^退款成功时间[：:]"))
            try:
                stamp = text_stamp(success_time.first.inner_text(timeout=15_000 if amount else 4500))
            except TimeoutError:
                if urlsplit(detail.url).hostname in LOGIN_HOSTS:
                    raise LoginRequired("请在千牛专用浏览器重新登录店铺")
                if completed_exchange_without_refund(urlsplit(detail.url), detail.locator("body").inner_text()):
                    failures = 0
                    continue
                unresolved = True
                failures += 1
                if failures >= 3:
                    break
                continue
            failures = 0
            address = urlsplit(detail.url)
            if address.hostname != "qn.taobao.com" or address.path != REFUNDS + "/detail" or not stamp[:10] <= str(today):
                raise ValueError("千牛退款成功时间或来源异常")
            if str(first) <= stamp[:10] <= str(last):
                if not amount:
                    text = detail.locator("body").inner_text()
                    actual = REFUND_AMOUNT.search(text)
                    if not actual:
                        unresolved = True
                        continue
                    amount = actual.group(1)
                records.append(record(stamp, "退款成功", cash_amount(amount), source_id(ref), order_ref(number), number[-6:]))
        finally:
            detail.close()
    return records, 2 if unresolved else int(bool(applied or applied_until))


def table_reader(page, header, selector=".next-table:visible"):
    cell = page.get_by_text(header, exact=True)
    cell.wait_for()
    table = page.locator(selector).filter(has=cell)
    table.wait_for(timeout=5000)
    return table


def finance_rows(table, names):
    rows = table.evaluate("""(t, names) => {
        const headers = Array.from(t.querySelectorAll('th'), e => e.innerText.replace(/[\uE000-\uF8FF]/g, '').trim());
        const indices = names.map(name => headers.indexOf(name));
        if (indices.includes(-1)) return null;
        return Array.from(t.querySelectorAll('.next-table-body tbody tr,.wn-table-body tbody tr'))
            .filter(row => row.cells.length === headers.length && !row.querySelector('th'))
            .map(row => indices.map(index => row.cells[index].innerText.trim()));
    }""", names)
    if rows is None:
        raise ValueError("千牛资金账单列发生变化")
    return rows


def goods_entries(day, rows, summary, *, empty=False):
    totals = [re.search(rf"{label}合计（元）[：:]\s*[¥￥]?\s*([+-]?[\d,.]+)", summary)
              for label in ("收入金额", "退款金额")]
    if not all(totals):
        raise ValueError("未读到千牛货款日报的收入和退款合计")
    expected = (cash_amount(totals[0].group(1)), abs(cash_amount(totals[1].group(1))))
    if not rows and expected == (0, 0):
        return [] if empty else None
    result = []
    for group, stamp, income, refund in rows:
        if stamp != day or not group:
            raise ValueError("千牛货款日报日期与查询条件不一致")
        income, refund = cash_amount(income), abs(cash_amount(refund))
        result.append(dict(record(day, group, income - refund, source_id("goods:" + day + ":" + group)),
                           income=income, refund=refund))
    if tuple(sum(entry[key] for entry in result) for key in ("income", "refund")) != expected:
        raise ValueError("千牛货款日报分项与合计不一致")
    return result


def goods_daily(page, first, last, stop):
    through = min(last, now().date() - timedelta(days=1))
    if first > through:
        return
    visit(page, GOODS_DAILY)
    page.get_by_text("货款收入", exact=True).wait_for(timeout=15_000)
    close_guide(page)
    if page.get_by_role("tab", name="日汇总", exact=True, selected=True).count() != 1:
        raise ValueError("千牛货款收入日汇总未打开")
    table = table_reader(page, "收入金额合计（元）")
    date_start = page.get_by_placeholder("起始日期", exact=True)
    date_end = page.get_by_placeholder("结束日期", exact=True)
    search = page.get_by_role("button", name="搜索", exact=True)
    for offset in range((through - first).days + 1):
        if stop.is_set():
            return
        day = through - timedelta(days=offset)
        if (date_start.input_value(), date_end.input_value()) != (str(day), str(day)):
            select_dates(page, date_start, date_end, day, day, anchor="货款日汇总")
            refresh(page, search)
        rows = list(pages(page, page, lambda: finance_rows(table, GOODS_COLUMNS), stop))
        records = goods_entries(str(day), rows, page.locator("body").inner_text(),
                                empty=not rows and table.get_by_text(EMPTY).first.is_visible())
        if records is not None:
            yield ("goods", day, day, records, False)


def expense_through(at):
    lag = 2 if at.hour < 11 or at.day == 1 else 1
    return at.date() - timedelta(days=lag)


def daily_expense_entries(first, last, totals, daily, charge_total=None, *, logistics=False):
    expected = {}
    for name, currency, paid, returned in totals:
        if not name or currency != "CNY" or name in expected:
            raise ValueError("千牛支出日账单区间汇总分类或币种异常")
        expected[name] = cash_amount(paid), abs(cash_amount(returned))
    actual = {name: [0, 0] for name in expected}
    seen = set()
    entries = []
    for stamp, name, currency, paid, returned in daily:
        day = date.fromisoformat(stamp)
        if not first <= day <= last or name not in expected or currency != "CNY" or (day, name) in seen:
            raise ValueError("千牛支出日账单日期、分类或币种与查询条件不一致")
        seen.add((day, name))
        charge, refund = cash_amount(paid), abs(cash_amount(returned))
        actual[name][0] += charge
        actual[name][1] += refund
        item = record(str(day), name, charge - refund, source_id(f"expense-day:{day}:{name}"))
        entries.append(item if logistics else dict(item, charge=charge, refund=refund))
    if any(tuple(actual[name]) != expected[name] for name in expected):
        raise ValueError("千牛支出按日汇总与区间汇总金额不一致")
    if charge_total is not None and sum(value[0] for value in expected.values()) != charge_total:
        raise ValueError("千牛支出账单明细未达到页面扣费合计")
    return entries


def expense_daily(page, kind, first, last, stop):
    if (first.year, first.month) != (last.year, last.month):
        raise ValueError("千牛支出日账单需要按自然月分别查询")
    visit(page, EXPENSE_DAILY)
    page.get_by_text("按日汇总", exact=True).wait_for(timeout=12_000)
    close_guide(page)
    bill = DAILY_EXPENSE_TYPES[kind]
    if kind != "expense_daily_general":
        page.get_by_text(DAILY_EXPENSE_TYPES["expense_daily_general"], exact=True).filter(visible=True).first.click()
        page.get_by_role("option", name=bill, exact=True).click()
    page.get_by_text(bill, exact=True).filter(visible=True).first.wait_for(timeout=5000)
    start = page.get_by_placeholder("起始日期", exact=True)
    end = page.get_by_placeholder("结束日期", exact=True)
    if (start.input_value(), end.input_value()) != (str(first), str(last)):
        select_dates(page, start, end, first, last, anchor="支出日账单")
    refresh(page, page.get_by_role("button", name="搜索", exact=True))
    logistics = kind == "expense_daily_logistics"
    label = "账单金额" if logistics else "扣费金额合计"
    tables = page.locator(".next-table:visible").filter(has=page.locator("th").filter(has_text=label))
    tables.nth(1).wait_for(timeout=8000)
    if tables.count() != 2:
        raise ValueError("未取得千牛区间及按日支出汇总")
    top, bottom = tables.all()
    headings = [re.sub(r"[\uE000-\uF8FF]", "", cell).strip() for cell in top.locator("th").all_inner_texts()]
    amount = next((heading for heading in headings if heading.startswith(label)), None)
    fields = ("业务大类", "币种", amount) if logistics else ("业务大类", "币种", amount, "退款金额")
    totals = list(pages(page, top.locator(".."), lambda: finance_rows(top, fields), stop))
    daily = list(pages(page, bottom.locator(".."), lambda: finance_rows(bottom, ("日期", *fields)), stop))
    if not totals and not daily and not all(table.get_by_text(EMPTY).first.is_visible() for table in (top, bottom)):
        raise ValueError("千牛支出日账单未返回可识别的结果")
    if logistics:
        return daily_expense_entries(first, last, [(*row, "0") for row in totals],
                                     [(*row, "0") for row in daily], logistics=True)
    summary = re.search(r"扣费金额合计\s*[：:]\s*[¥￥]?\s*([+-]?[\d,.]+)", page.locator("body").inner_text())
    if not summary:
        raise ValueError("千牛支出日账单缺少区间扣费合计")
    return daily_expense_entries(first, last, totals, daily, cash_amount(summary[1]))


DEPOSIT_COLUMNS = ("完成时间", "原因", "操作类型", "收支金额（元）", "现金总余额（元）", "币种", "业务描述", "业务编号/订单编号")


def deposit_entries(first, last, rows, count):
    items = []
    occurrences = Counter()
    signs = {"充值": 1, "入账": 1, "退回": -1, "退保证金": -1, "提现": -1, "出账": -1}
    for stamp, reason, operation, amount, balance, currency, description, references in rows:
        stamp = text_stamp(stamp)
        day = date.fromisoformat(stamp[:10])
        if not first <= day <= last or currency != "CNY" or operation not in signs or not reason:
            raise ValueError(f"无法核实千牛保证金日期、币种或操作类型 {operation}")
        delta = signs[operation] * abs(cash_amount(amount))
        closing = cash_amount(balance.splitlines()[0])
        number = re.search(r"订单编号\s*[：:]\s*(\d{12,})", references)
        order = order_ref(number[1]) if number else ""
        ref = cash_reference(occurrences, "deposit", stamp, reason, operation, delta, closing, references)
        if operation in {"充值", "退回", "退保证金", "提现"} or any(
                label in reason for label in ("保证金退回", "退还保证金", "退保证金")):
            classification = "transfer"
        elif "交易赔付" in reason or "赔付" in description and "保证金" in description:
            classification = "compensation"
        elif "交易售后" in reason or "保证金退款" in description:
            classification = "refund"
        else:
            classification = "unclassified"
        items.append(dict(record(stamp, reason, delta, ref, order, number[1][-6:] if number else ""),
                          operation=operation, balance=closing, classification=classification))
    if len(items) != count:
        raise ValueError("千牛保证金逐笔记录与页面笔数不一致")
    for newer, older in zip(items, items[1:]):
        if newer["occurred"] < older["occurred"] or older["balance"] + newer["amount"] != newer["balance"]:
            raise ValueError("千牛保证金流水的逐笔余额不连续")
    return items


def deposit_flow(page, first, last, stop):
    visit(page, DEPOSIT)
    frame = page.frame_locator(DEPOSIT_FRAME)
    frame.get_by_text("保证金流水", exact=True).wait_for(timeout=14_000)
    frame.get_by_text("余额资金", exact=True).first.wait_for(timeout=6000)
    start = frame.get_by_placeholder("开始", exact=True)
    end = frame.get_by_placeholder("结束", exact=True)
    if (start.input_value(), end.input_value()) != (str(first), str(last)):
        select_dates(frame, start, end, first, last, anchor="保证金流水")
        refresh(page, frame.get_by_role("button", name="搜索", exact=True))
    table = table_reader(frame, "现金总余额（元）")
    count = re.search(r"共\s*([\d,]+)\s*条记录", frame.locator("body").inner_text())
    rows = list(pages(page, frame, lambda: finance_rows(table, DEPOSIT_COLUMNS), stop))
    if not count and (rows or not table.get_by_text(EMPTY).first.is_visible()):
        raise ValueError("千牛保证金流水未返回可验证的记录数")
    return deposit_entries(first, last, rows, int(count[1].replace(",", "")) if count else 0)


def supplemental_ranges(kind, first, last):
    while first <= last:
        end = min(first + timedelta(days=29), last)
        if kind in DAILY_EXPENSE_TYPES:
            end = min(end, first.replace(day=monthrange(first.year, first.month)[1]))
        yield first, end
        first = end + timedelta(days=1)


def supplemental_finance(profile, first, last, expected, stop, save, issue, at):
    from playwright.sync_api import Error

    with open_page(profile, label="千牛", login_host="login.taobao.com") as page:
        visit(page, SOLD)
        shop = identity(page)
        if expected and expected != shop["id"]:
            raise LoginRequired("千牛当前店铺与账套不同")
        for kind, label in (*DAILY_EXPENSE_TYPES.items(), ("deposit", "保证金流水")):
            through = min(last, expense_through(at)) if kind != "deposit" else last
            for begin, end in supplemental_ranges(kind, first, through):
                if stop.is_set():
                    return
                try:
                    rows = (deposit_flow(page, begin, end, stop) if kind == "deposit"
                            else expense_daily(page, kind, begin, end, stop))
                    if identity(page)["id"] != shop["id"]:
                        raise LoginRequired("同步期间千牛店铺发生变化")
                    if not stop.is_set():
                        save(shop, kind, begin, end, rows)
                except LoginRequired:
                    raise
                except (Error, ValueError) as error:
                    issue(kind, f"{label}：{str(error) if isinstance(error, ValueError) else '页面暂未完整加载'}", begin, end)


def finance_start(today):
    month = today.month - 6
    year = today.year
    if month < 1:
        year -= 1
        month += 12
    return today.replace(year=year, month=month, day=min(today.day, monthrange(year, month)[1]))


def capital_home(page, action):
    visit(page, CAPITAL)
    balance = page.get_by_text("可提现余额(元)", exact=True)
    balance.wait_for(timeout=15_000)
    summary = balance.locator("../..").inner_text()
    available = re.search(r"可提现余额\(元\)\s*([\d,]+\.\d{2})", summary)
    page.wait_for_timeout(850)
    guide = page.get_by_role("button", name="关闭", exact=True)
    for button in guide.all():
        if button.is_visible():
            button.click()
    close_guide(page)
    page.get_by_role("button", name=action, exact=True).click()
    return cash_amount(available.group(1)) if available else None


def cash_flow(page, first, last, stop):
    balance = capital_home(page, "收支记录")
    panel = page.get_by_role("tabpanel").filter(has=page.get_by_text("支付流水号", exact=True))
    table = table_reader(page, "支付流水号")
    start = panel.get_by_placeholder("起始日期", exact=True)
    finish = panel.get_by_placeholder("结束日期", exact=True)
    select_dates(page, start, finish, first, last, anchor="入账")
    refresh(page, panel.get_by_role("button", name="搜索", exact=True))
    net, refunds, movements = [], [], []
    summary = panel.inner_text()
    counts = [re.search(rf"{direction}笔数\s*([\d,]+)\s*笔", summary) for direction in ("收入", "支出")]
    if not all(counts):
        raise ValueError("千牛资金明细未返回收支笔数")
    occurrences = Counter()
    for stamp, ref, order, kind, income, expense, description, remark in pages(
            page, panel, lambda: finance_rows(table, (*CASH_COLUMNS, "备注")), stop):
        day = text_stamp(stamp)
        number = ORDER_NUMBER.search(order)
        order = order_ref(order)
        label = number.group()[-6:] if number else ""
        incoming = cash_amount(income or "-")
        outgoing = abs(cash_amount(expense or "-"))
        delta = incoming - outgoing
        if ref in {"", "-", "—"}:
            raise ValueError("千牛资金记录缺少支付流水号")
        description = description.strip()
        payment_ref = source_id("taobao:payment:" + ref.strip())
        declared_merchant_id = re.search(r"支付渠道商户订单号\s*[：:]\s*([\w-]+)", remark)
        merchant_ref = source_id("taobao:merchant:" + declared_merchant_id[1]) if declared_merchant_id else ""
        ref = cash_reference(occurrences, ref, day, order, kind, incoming, outgoing, description)
        operation = kind == "交易收款" or kind in CASH_REFUNDS | PLATFORM_FEES or (
                kind in {"扣款", "扣款退回"} and any(
                    word in description for word in ("服务费", "佣金", "平台费用", "运费险", "延迟发货赔付")))
        classification = "settlement" if operation else "transfer" if kind in CASH_TRANSFERS else "unclassified"
        movements.append(dict(record(day, kind, delta, ref, order, label), income=incoming, expense=outgoing,
                              classification=classification, description=description, payment_ref=payment_ref,
                              merchant_ref=merchant_ref))
        if operation:
            net.append(record(day, kind, delta, ref, order, label))
        if kind in CASH_REFUNDS and delta < 0:
            refunds.append(record(day, kind, -delta, ref, order, label))
    if len(movements) != sum(int(match.group(1).replace(",", "")) for match in counts):
        raise ValueError("千牛资金逐笔记录与页面笔数不一致")
    return balance, net, refunds, movements


def cash_reference(occurrences, *fields):
    basis = json.dumps(fields, ensure_ascii=False, separators=(",", ":"))
    occurrences[basis] += 1
    return source_id(f"{basis}|{occurrences[basis]}")


def withdrawals(page, first, last, stop):
    capital_home(page, "提现记录")
    table = table_reader(page, "提现请求单号")
    requested = page.get_by_role("button", name=re.compile("^提现请求时间")).filter(
        has=page.get_by_placeholder("起始日期", exact=True))
    clear = requested.get_by_role("button", name="清除", exact=True)
    if clear.is_visible():
        clear.click()
    success = page.get_by_role("button", name=re.compile("^提现成功时间")).filter(
        has=page.get_by_placeholder("起始日期", exact=True))
    select_dates(page, success.get_by_placeholder("起始日期"), success.get_by_placeholder("结束日期"),
                 first, last, anchor="提现成功")
    refresh(page, page.get_by_role("button", name=re.compile("^(搜索|查询)$")).last)
    return [record(text_stamp(stamp), "提现成功", cash_amount(amount), source_id(ref))
            for ref, amount, state, stamp in pages(page, page, lambda: finance_rows(table, WITHDRAW_COLUMNS), stop)
            if state in {"提现成功", "成功"} and stamp not in {"-", "—", ""}]


def month_summary(profile, shop, month, *, read_expenses=True, read_statement=True):
    from playwright.sync_api import Error

    with open_page(profile, label="千牛", login_host="login.taobao.com") as page:
        expenses = None
        details = {}
        expense_error = None
        totals = None
        statement_error = False
        if read_expenses:
            try:
                expenses = expense_statement(page, month)
            except LoginRequired:
                raise
            except (Error, ValueError):
                expense_error = "千牛支出账单查询失败"
            if identity(page)["id"] != shop:
                raise LoginRequired("千牛当前店铺与账套不同")
            for group in expenses or []:
                if not (group["charge"] or group["refund"]):
                    continue
                try:
                    rows = download_expense_details(page, month, group)
                    if rows is not None:
                        details[group["name"]] = rows
                except LoginRequired:
                    raise
                except (Error, OSError, csv.Error, ValueError):
                    continue
        if read_statement:
            try:
                totals = capital_month_statement(page, month)
            except LoginRequired:
                raise
            except (Error, ValueError):
                statement_error = True
        if identity(page)["id"] != shop:
            raise LoginRequired("千牛当前店铺与账套不同")
        return dict(statement=totals, expenses=expenses, expense_details=details,
                    expense_error=expense_error, statement_error=statement_error)


def capital_month_statement(page, month):
    capital_home(page, "收支记录")
    refresh(page, page.get_by_role("tab", name="月汇总", exact=True))
    table = table_reader(page, "明细笔数")
    first = date.fromisoformat(month + "-01")
    prior = (first - timedelta(days=1)).strftime("%Y-%m")
    select_months(page, page.get_by_placeholder("起始日期", exact=True),
                  page.get_by_placeholder("结束日期", exact=True), prior, month)
    refresh(page, page.get_by_role("button", name="搜索", exact=True))
    balances = {}
    totals = None
    for stamp, count, income, expense, closing in finance_rows(table, MONTH_COLUMNS):
        match = re.fullmatch(r"(20\d{2})[-年]?(\d{1,2})月?", stamp)
        if not match:
            continue
        key = f"{match[1]}-{int(match[2]):02d}"
        balances[key] = cash_amount(closing) if closing not in {"", "-", "—"} else None
        if key == month:
            totals = dict(count=int(count.replace(",", "")), income=cash_amount(income),
                          expense=abs(cash_amount(expense)), closing=balances[key])
    if totals:
        totals["opening"] = balances.get(prior)
    return totals


def expense_statement(page, month):
    visit(page, EXPENSE_MONTH)
    page.get_by_role("tab", name="支出账单", exact=True, selected=True).wait_for(timeout=12_000)
    first = page.get_by_placeholder("开始月份", exact=True)
    last = page.get_by_placeholder("结束月份", exact=True)
    select_months(page, first, last, month, month)
    refresh(page, page.get_by_role("button", name="查询", exact=True))
    header = re.compile(r"^扣费金额合计\s*[(（]元[)）]$")
    table = page.locator(".wn-table:visible").filter(has=page.locator("th").filter(has_text="扣费金额合计"))
    table.wait_for(timeout=5000)
    page.wait_for_timeout(550)
    loading = page.locator(".wn-spin-spinning:visible, .wn-table-loading:visible")
    if loading.count():
        loading.first.wait_for(state="hidden", timeout=10_000)
    headers = table.locator("th").all_inner_texts()
    fee = next((clean for raw in headers if header.fullmatch(
        clean := re.sub(r"[\uE000-\uF8FF]", "", raw).strip())), None)
    if not fee:
        raise ValueError("千牛支出账单缺少扣费列")
    rows = []
    explicit_amounts = True
    groups = set()
    for stamp, group, currency, charge, refund in pages(
            page, page, lambda: finance_rows(table, ("月份", "业务大类", "币种", fee, "退款金额")), Event()):
        if currency not in {"CNY", "人民币"} or stamp not in {month, month.replace("-", ""),
                                                              month.replace("-", "年") + "月"} or not group:
            raise ValueError("千牛支出账单月份或币种不一致")
        if group in groups:
            raise ValueError("千牛支出账单出现重复费用类型")
        groups.add(group)
        explicit_amounts &= all(re.search(r"\d", value) is not None for value in (charge, refund))
        rows.append(dict(name=group, charge=cash_amount(charge or "-"), refund=abs(cash_amount(refund or "-"))))
    if rows:
        return [] if explicit_amounts and not any(row["charge"] or row["refund"] for row in rows) else rows
    if table.get_by_text(re.compile(r"^本月无支出账单$|^本月无支出记录$")).count():
        return []
    return None


def expense_details_csv(data, month, group):
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("gb18030")
    reader = csv.DictReader(StringIO(text))
    fields = set(reader.fieldnames or [])
    charge_column = "扣费金额(元)" if "扣费金额(元)" in fields else "扣费金额"
    required = {"账期", "业务大类", charge_column, "退款金额(元)", "收/付渠道描述"}
    if not required.issubset(fields):
        raise ValueError("千牛支出明细缺少必要列")
    result = []
    for index, raw in enumerate(reader):
        row = {key: (value or "").strip() for key, value in raw.items() if key is not None}
        if not any(row.values()):
            continue
        day = date.fromisoformat(row["账期"])
        if day.strftime("%Y-%m") != month or row["业务大类"] != group["name"]:
            raise ValueError("千牛支出明细账期或费用类型不一致")
        merchant_id = row.get("支付渠道商户订单号")
        payment_id = row.get("支付流水号")
        channel = row["收/付渠道描述"]
        number = row.get("交易主单号") or row.get("交易主订单号", "")
        for direction, column in (("charge", charge_column), ("refund", "退款金额(元)")):
            value = abs(cash_amount(row[column] or "-"))
            if not value:
                continue
            source = f"{month}|{group['name']}|{day}|{index}|{direction}|{merchant_id or payment_id}"
            result.append(dict(direction=direction, amount=value, bill_day=str(day), channel=channel,
                               other_account=bool(channel and "聚合结算" not in channel), reference=source_id(source),
                               order=order_ref(number),
                               payment_ref=source_id("taobao:payment:" + payment_id) if payment_id and payment_id not in {"-", "—"} else "",
                               merchant_ref=source_id("taobao:merchant:" + merchant_id) if merchant_id and merchant_id not in {"-", "—"} else ""))
    for field in ("charge", "refund"):
        if sum(row["amount"] for row in result if row["direction"] == field) != group[field]:
            raise ValueError("千牛支出明细合计与月账单不一致")
    return result


def expense_history_row(page, month, group):
    page.get_by_role("button", name="历史下载记录", exact=True).filter(visible=True).first.click()
    heading = page.get_by_text("创建时间/完成时间", exact=True)
    table = table_reader(page, "创建时间/完成时间", ".next-table:visible,.wn-table:visible").last
    heading.wait_for(timeout=5000)
    page.wait_for_timeout(600)
    for row in table.locator("tbody tr").all():
        cells = row.locator("td").all_inner_texts()
        if len(cells) == 5 and cells[2].strip() == group and re.findall(r"20\d{2}-\d{2}", cells[1]) == [month, month]:
            return row
    return None


def download_expense_details(page, month, group):
    summaries = expense_statement(page, month)
    if group not in (summaries or []):
        return None
    name = group["name"]
    row = expense_history_row(page, month, name)
    if row is None:
        expense_statement(page, month)
        fee_row = page.locator(".wn-table:visible tbody tr").filter(has=page.get_by_text(name, exact=True))
        fee_row.get_by_role("button", name="下载全量明细", exact=True).click()
        dialog = page.locator(".next-dialog:visible,.wn-modal:visible,[role=dialog]:visible").last
        dialog.wait_for(timeout=5500)
        confirm = dialog.get_by_role("button", name="确定", exact=True)
        if confirm.count():
            if not re.search(r"生成|下载", dialog.inner_text()):
                raise ValueError("千牛费用下载确认内容变化")
            confirm.click()
        expense_statement(page, month)
        row = expense_history_row(page, month, name)
    if row is None:
        return None
    download = row.get_by_role("button", name="下载", exact=True)
    if not download.count():
        return None
    with page.expect_download(timeout=10_000) as event:
        download.click()
    file = event.value
    try:
        path = file.path()
        if Path(file.suggested_filename).suffix.lower() != ".csv" or path.stat().st_size > 20_000_000:
            raise ValueError("千牛支出明细文件格式或大小超出支持范围")
        return expense_details_csv(path.read_bytes(), month, group)
    finally:
        file.delete()


def billed_refund_orders(page, day, stop):
    expected = sum(row["refund"] for feed in goods_daily(page, day, day, stop) for row in feed[3])
    if not expected:
        return set()
    for button in page.get_by_role("button", name="已折叠", exact=True).all():
        button.click()
    query = page.get_by_role("button", name="查询明细", exact=True)
    groups = query.evaluate_all("""buttons => buttons.map((button, index) => {
        const label = '退款金额合计（元）';
        const columns = Array.from(button.closest('table').querySelectorAll('th'), cell => cell.innerText.trim());
        const column = columns.indexOf(label);
        return [index, column < 0 ? '' : button.closest('tr')?.cells[column]?.innerText.trim() || ''];
    })""")
    if any(not refund for _, refund in groups):
        raise ValueError("千牛渠道退款账单缺少金额列")
    if sum(abs(cash_amount(refund)) for _, refund in groups) != expected:
        raise ValueError("千牛账单退款渠道合计与日汇总不一致")
    hints = Counter()
    for index, refund in groups:
        if stop.is_set():
            break
        total = abs(cash_amount(refund))
        if not total:
            continue
        if index and not query.count():
            list(goods_daily(page, day, day, stop))
            for button in page.get_by_role("button", name="已折叠", exact=True).all():
                button.click()
        query.nth(index).click()
        page.get_by_text("退款单号", exact=True).first.wait_for()
        dialog = page.locator('[role="dialog"]:visible,.wn-modal:visible,.next-dialog:visible').filter(
            has=page.get_by_text("退款单号", exact=True)).last
        scope = dialog if dialog.count() == 1 else page
        refresh(page, scope.get_by_role("button", name="查询", exact=True))
        table = table_reader(scope, "退款单号", ".wn-table:visible")
        found = 0
        fields = ("订单号", "退款单号", "退款金额（元）")
        for order, reference, amount in pages(page, scope, lambda: finance_rows(table, fields), stop):
            value = abs(cash_amount(amount or "-"))
            if not value:
                continue
            if not ORDER_NUMBER.fullmatch(order) or not ORDER_NUMBER.fullmatch(reference):
                raise ValueError("千牛账单退款缺少订单号或退款编号")
            hints[(order, source_id(reference))] += value
            found += value
        if not stop.is_set() and found != total:
            raise ValueError("千牛账单退款明细与日汇总不一致")
        if scope is dialog:
            close = dialog.get_by_role("button", name=re.compile(r"^关闭$|^Close$", re.IGNORECASE))
            if close.count() == 1:
                close.click()
            else:
                list(goods_daily(page, day, day, stop))
                for button in page.get_by_role("button", name="已折叠", exact=True).all():
                    button.click()
    return {(order, ref, value) for (order, ref), value in hints.items()}


def lookup_order_refund_links(page, number):
    visit(page, SOLD)
    search = page.get_by_role("button", name="搜索订单", exact=True)
    search.wait_for()
    page.wait_for_timeout(850)
    close_guide(page)
    field = page.get_by_placeholder("请输入订单编号/物流单号/商品id/买家昵称", exact=True)
    field.fill(number)
    refresh(page, search)
    for archive in (False, True):
        if archive:
            page.get_by_role("tab", name=re.compile("3个月前")).click()
            field = page.locator(".next-form-item").filter(has=page.get_by_text("订单编号", exact=True))
            field.get_by_role("textbox").fill(number)
            refresh(page, search)
        for index, row in enumerate(order_rows(page)):
            if row and row[0] == number:
                table = page.locator("table.next-table-row:visible").nth(index)
                return {(number, link) for link in table.get_by_role("link", name="退款成功", exact=True)
                        .evaluate_all("links => links.map(link => link.getAttribute('href'))") if link}
    return set()


def run_collection(profile, begin, end, expected, stop, save, issue, known_refs=None):
    from playwright.sync_api import Error

    with open_page(profile, label="千牛", login_host="login.taobao.com") as page:
        try:
            visit(page, SOLD)
            shop = identity(page)
        except LoginRequired:
            raise
        except (Error, ValueError):
            page.goto(HOME, wait_until="domcontentloaded", timeout=20_000)
            shop = identity(page)
        if expected and shop["id"] != expected:
            raise LoginRequired("千牛当前店铺与已连接店铺不同，请切回原店铺")
        def checked(feeds, balance=None, movements=None):
            if identity(page)["id"] != shop["id"]:
                raise LoginRequired("同步期间切换了店铺，请切回原店铺")
            if not stop.is_set():
                save(shop, feeds, balance, movements)

        refund_days = {}
        try:
            for feed in goods_daily(page, begin, end, stop):
                checked([feed])
                refund_days[feed[1]] = any(row["refund"] for row in feed[3])
        except (Error, ValueError) as error:
            if isinstance(error, LoginRequired):
                raise
            issue("net", str(error) if isinstance(error, ValueError) else "千牛货款收入日汇总暂未取得")
        refund_links = set()
        try:
            for feed in orders(page, begin, end, stop, refund_links):
                checked([feed])
        except (Error, ValueError) as error:
            if isinstance(error, LoginRequired):
                raise
            issue("sales", str(error) if isinstance(error, ValueError) else "千牛订单列表或日期筛选暂未加载")
        if stop.is_set():
            return
        try:
            scan_first = max(begin, now().date() - timedelta(days=89))
            completed, limited = [], 3
            try:
                if scan_first <= end:
                    completed, limited = successful_refunds(page, scan_first, end, stop,
                        checkpoint=lambda rows: checked([("refund_cases", scan_first, end, rows, 2)]))
            except LoginRequired:
                raise
            except (Error, ValueError) as error:
                issue("refunds", str(error) if isinstance(error, ValueError) else "千牛售后成功明细暂未取得")
                completed, limited = [], 3
            known = {row["reference"] for row in completed}
            extra, _ = refunds_from_order_links(page, refund_links, known, stop)
            completed.extend(extra)
            hints = {}
            pending_days = set()
            for day, has_refund in refund_days.items():
                if stop.is_set():
                    break
                try:
                    hints[day] = billed_refund_orders(page, day, stop) if has_refund else set()
                except (Error, ValueError) as error:
                    if isinstance(error, LoginRequired):
                        raise
                    pending_days.add(day)
                    issue("refunds", "千牛当日账单退款明细暂未完整读取", day, day)
            if known_refs:
                known.update(known_refs(shop["id"], {ref for daily in hints.values() for _, ref, _ in daily}))
            pending_orders = {number for daily in hints.values() for number, ref, _ in daily if ref not in known}
            for number in sorted(pending_orders):
                if stop.is_set():
                    break
                try:
                    links = lookup_order_refund_links(page, number)
                    extra, _ = refunds_from_order_links(page, links, known, stop)
                    completed.extend(extra)
                except (Error, ValueError) as error:
                    if isinstance(error, LoginRequired):
                        raise
            for day, daily in hints.items():
                pending = [record(str(day), "货款账单退款", value, ref, order_ref(number), number[-6:])
                           for number, ref, value in daily if ref not in known]
                if pending:
                    pending_days.add(day)
                    issue("refunds", "当日账单有退款待核实成功时间", day, day)
                checked([("refund_clues", day, day, pending, False)])
            if limited == 2:
                issue("refunds", "千牛售后查询有部分窗口或明细未核实")
            unique = list({row["reference"]: row for row in completed}.values())
            if scan_first <= end:
                grade = min(limited, 2)
                coverage = [("refund_coverage", scan_first, end, [], grade)]
                if not grade and pending_days:
                    scan_days = (scan_first + timedelta(days=i) for i in range((end - scan_first).days + 1))
                    coverage = [("refund_coverage", day, day, [], 2 if day in pending_days else 0) for day in scan_days]
                checked([("refund_cases", scan_first, end, unique, grade), *coverage])
            elif unique:
                checked([("refund_cases", begin, end, unique, 2)])
        except (Error, ValueError) as error:
            if isinstance(error, LoginRequired):
                raise
            issue("refunds", str(error) if isinstance(error, ValueError) else "千牛售后成功明细暂未取得")
        if begin < finance_start(now().date()):
            for kind in ("withdrawn", "refunds"):
                issue(kind, "资金逐笔明细已超出平台近 6 个月可查范围")
            begin = max(begin, finance_start(now().date()))
        if begin > end or stop.is_set():
            return
        while begin <= end and not stop.is_set():
            until = min(begin + timedelta(days=29), end)
            for action, kinds in ((cash_flow, ("refunds",)), (withdrawals, ("withdrawn",))):
                try:
                    if action == cash_flow:
                        balance, net, refunds, movements = action(page, begin, until, stop)
                        checked([("net", begin, until, net, True), ("refund_cash", begin, until, refunds, False)],
                                balance, movements)
                    else:
                        rows = action(page, begin, until, stop)
                        checked([("withdrawn", begin, until, rows, True)])
                except (Error, ValueError) as error:
                    if isinstance(error, LoginRequired):
                        raise
                    for kind in kinds:
                        issue(kind, str(error) if isinstance(error, ValueError) else "千牛资金明细或日期筛选暂未加载")
            begin = until + timedelta(days=1)
