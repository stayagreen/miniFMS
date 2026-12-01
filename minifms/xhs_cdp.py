"""Read the visible, authenticated Qianfan UI through a local CDP connection."""

import os
import re
import subprocess
from decimal import Decimal
from pathlib import Path
from time import monotonic, sleep
from urllib.parse import urlsplit

from .settlement import MAX_ROWS, month_dates, source_id


ORIGIN = "https://ark.xiaohongshu.com"
SETTLE = "/app-finance/bill/settle"
ACCOUNT = "/app-merchant/third-settle/account"
OVERVIEW = "/app-datacenter/overview"
SETTLE_FIELDS = ("订单号", "结算时间", "交易类型", "收入合计", "支出合计", "动账金额", "结算账户")
SERVICE_FIELDS = ("业务单号", "订单号", "结算时间", "业务款项", "动账金额", "结算账户")
WALLET_FIELDS = ("业务编号", "备注", "创建时间", "交易类型", "收入", "支出", "账户余额")
TABLE_DOM = r"""fields => {
  for (const table of document.querySelectorAll('table,[role=table]')) {
    const rows = [...table.querySelectorAll('tr,[role=row]')];
    const columnNames = rows.map(row => [...row.querySelectorAll('th,[role=columnheader]')].map(el => el.innerText.trim()))
      .find(columns => fields.every(field => columns.includes(field)));
    if (!columnNames) continue;
    const records = rows.map(row => [...row.querySelectorAll('td,[role=cell]')].map(el => el.innerText.trim()))
      .filter(cells => cells.length >= columnNames.length)
      .map(cells => fields.map(field => cells[columnNames.indexOf(field)]));
    const pagination = document.body.innerText.match(/共\s*([\d,]+)\s*条[，,]\s*([\d,]+)\s*页/);
    if (pagination) return [records, Number(pagination[1].replaceAll(',', '')), Number(pagination[2].replaceAll(',', ''))];
  }
  return null;
}"""


def cash_amount(text):
    value = re.sub(r"[¥￥,\s]", "", text).replace("−", "-")
    if value in {"-", "—"}:
        return 0
    if not re.fullmatch(r"[+-]?\d+(?:\.\d{1,2})?", value):
        raise ValueError("平台金额格式已变化，请检查原页面")
    return int(Decimal(value) * 100)


def order_id(text):
    match = re.search(r"\d{12,}", text)
    return source_id(match.group()) if match else ""


def cdp_port(profile):
    try:
        first = (profile / "DevToolsActivePort").read_text(encoding="ascii").splitlines()[0]
        port = int(first)
    except (OSError, ValueError, IndexError):
        raise ValueError("请打开千帆 CDP 专用浏览器并登录店铺") from None
    if not 1 <= port <= 65535:
        raise ValueError("千帆专用浏览器端口无效")
    return port


def open_browser(profile):
    paths = (("Google", "Chrome", "Application", "chrome.exe"),
             ("Microsoft", "Edge", "Application", "msedge.exe"))
    roots = [Path(os.environ[key]) for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA") if os.environ.get(key)]
    executable = next((root.joinpath(*parts) for parts in paths for root in roots if root.joinpath(*parts).is_file()), None)
    if executable is None:
        raise ValueError("本机未找到 Chrome 或 Edge")
    profile.mkdir(parents=True, exist_ok=True)
    subprocess.Popen([str(executable), f"--user-data-dir={profile.resolve()}", "--remote-debugging-port=0",
                      "--remote-debugging-address=127.0.0.1", "--no-first-run", "--new-window",
                      ORIGIN + "/app-system/home"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def navigate(page, path):
    page.goto(ORIGIN + path, wait_until="domcontentloaded", timeout=20_000)
    if urlsplit(page.url).netloc != "ark.xiaohongshu.com":
        raise ValueError("千帆登录已失效，请在专用浏览器重新登录")


def read_table(page, fields, time_column, month, index, previous=None):
    end = monotonic() + 15
    saved = None
    while monotonic() < end:
        result = page.evaluate(TABLE_DOM, fields)
        if result:
            records, count, pages = result
            if count > MAX_ROWS:
                raise ValueError("当月流水超过单次采集上限")
            expected = min(10, max(0, count - (index - 1) * 10))
            if (len(records) == expected and (bool(records) or count == 0) and records != previous
                    and all(row[time_column].startswith(month + "-") for row in records)
                    and (count or pages == 1)):
                if saved == result:
                    return result
                saved = result
        sleep(.25)
    raise ValueError("千帆查询未返回可验证的分页，请检查登录、筛选条件或页面结构")


def paginated(page, fields, time_column, month, wallet=False):
    records, count, pages = read_table(page, fields, time_column, month, 1)
    if pages > (MAX_ROWS + 9) // 10 or pages != max(1, (count + 9) // 10):
        raise ValueError("千帆的分页大小不是 10 条，无法确认采集完整")
    all_rows = list(records)
    for index in range(2, pages + 1):
        if wallet:
            page.get_by_role("button", name=f"第{index}页", exact=True).click()
        else:
            page.locator(".d-pagination-page-content").get_by_text(str(index), exact=True).click()
        records, next_count, next_pages = read_table(page, fields, time_column, month, index, records)
        if (next_count, next_pages) != (count, pages):
            raise ValueError("翻页期间平台数据变化，请重新同步")
        all_rows.extend(records)
    if len(all_rows) != count or len({tuple(row) for row in all_rows}) != count:
        raise ValueError("千帆页面记录重复或行数不完整")
    return all_rows, count


def select_finance_dates(page, first, last):
    for selector, value in ((".d-daterangepicker-input-start input", f"{first} 00:00:00"),
                            (".d-daterangepicker-input-end input", f"{last} 23:59:59")):
        field = page.locator(selector)
        field.fill(value)
        field.press("Tab")
        if field.input_value() != value:
            raise ValueError("结算日期筛选未生效")
    page.get_by_role("button", name="查询", exact=True).click()


def select_calendar(page, first, last):
    panel = page.locator(".css-1stt2hc")
    year = panel.first.get_by_text(re.compile(r"^\d{4}\s*年$"))
    year.wait_for(state="visible")
    if str(first.year) not in year.inner_text():
        year.click()
        panel.first.get_by_text(re.compile(rf"^{first.year}\s*年?$")).click()
    month = panel.first.get_by_text(re.compile(r"^\d{2}\s+月$"))
    if month.inner_text() != f"{first.month:02d} 月":
        month.click()
        panel.first.get_by_text(f"{first.month}月", exact=True).click()
    month_panel = panel.filter(has_text=f"{first.month:02d} 月")
    for day in (first.day, last.day):
        month_panel.locator(".calendar-dayCell:not([data-outside])").get_by_text(str(day), exact=True).click()


def label_value(page, label):
    return page.get_by_text(label, exact=True).evaluate(r"""(node, label) => {
      for (let element = node.parentElement, i = 0; element && i < 4; element = element.parentElement, i++) {
        const lines = element.innerText.split('\n').map(line => line.trim()).filter(Boolean);
        const index = lines.indexOf(label);
        if (index !== -1 && lines[index + 1]) return lines[index + 1];
      }
      return '';
    }""", label)


def collect_statement(page, first, last):
    navigate(page, SETTLE + "/monthly")
    start_label = re.escape(first.strftime("%Y.%m.%d"))
    end_label = re.escape(last.strftime("%Y.%m.%d"))
    row = page.get_by_role("row").filter(has_text=re.compile(f"{start_label}\\s*~\\s*{end_label}"))
    row.wait_for(state="visible")
    cells = row.get_by_role("cell").all_inner_texts()
    if len(cells) != 8:
        raise ValueError("平台月度汇总列已变化")
    statement = [cash_amount(cells[3]), abs(cash_amount(cells[4])),
                 cash_amount(cells[2]), int(cells[6].replace(",", ""))]
    row.get_by_text("查看账单", exact=True).click()
    page.get_by_role("heading", name="查看结算单", exact=True).wait_for(state="visible")
    code = label_value(page, "商家 ID")
    shop = {"id": source_id(code), "name": label_value(page, "店铺名称")}
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", code) or not shop["name"]:
        raise ValueError("无法从结算单确认当前店铺")
    return statement, shop


def collect_orders_services(page, month, first, last):
    navigate(page, SETTLE)
    page.get_by_role("button", name="订单结算款", exact=True).wait_for(state="visible")
    select_finance_dates(page, first, last)
    orders, order_count = paginated(page, SETTLE_FIELDS, 1, month)
    page.get_by_role("button", name="其他服务款", exact=True).click()
    page.get_by_role("columnheader", name="业务款项", exact=True).wait_for(state="visible")
    select_finance_dates(page, first, last)
    services, service_count = paginated(page, SERVICE_FIELDS, 2, month)
    if any(entry[-1] != "店铺余额" for entry in (*orders, *services)):
        raise ValueError("结算单中还有其他结算账户，本次店铺余额范围不完整")
    return (
        [[order_id(order), ts, kind, cash_amount(gross), cash_amount(fees), cash_amount(net)]
         for order, ts, kind, gross, fees, net, _ in orders],
        [[source_id(ref), order_id(order), ts, kind, cash_amount(net)] for ref, order, ts, kind, net, _ in services],
        [order_count, service_count],
    )


def collect_wallet(page, month, first, last, services):
    navigate(page, ACCOUNT)
    page.get_by_role("heading", name="动账明细", exact=True).wait_for(state="visible")
    page.get_by_role("textbox", name="开始时间", exact=True).click()
    select_calendar(page, first, last)
    for label, expected in (("开始时间", first), ("结束时间", last)):
        if page.get_by_role("textbox", name=label, exact=True).input_value() != str(expected):
            raise ValueError("余额日期筛选未生效")
    page.get_by_role("button", name="查询", exact=True).click()
    rows, count = paginated(page, WALLET_FIELDS, 2, month, wallet=True)
    labels = sorted({entry[3] for entry in services}, key=len, reverse=True)
    wallet = []
    for reference, remark, stamp, kind, incoming, outgoing, balance in rows:
        label = next((name for name in labels if name in remark), "")
        if kind == "结算入账" and "揽收超时主动赔付" in remark:
            label = "赔付薯券"
        if kind in {"转入", "转出"}:
            label = next((name for name in ("保证金", "推广账户", "账户划转") if name in remark), "")
        wallet.append([source_id(reference), order_id(remark) or order_id(reference), stamp, kind, label or kind,
                       cash_amount(incoming), cash_amount(outgoing), cash_amount(balance)])
    return wallet, count


def collect_sales(page, first, last):
    navigate(page, OVERVIEW)
    page.get_by_role("button", name="自定义", exact=True).click()
    if not page.locator(".css-1stt2hc").first.is_visible():
        page.get_by_role("textbox", name="开始时间", exact=True).click()
    select_calendar(page, first, last)
    page.get_by_text(f"统计时间：{first} 至 {last}", exact=True).wait_for(state="visible")
    data = []
    for name in ("支付订单数", "支付金额", "退款金额(退款时间)", "退款金额(支付时间)"):
        value = page.get_by_role("button", name=name, exact=True).first.inner_text()
        lines = [line.strip() for line in value.splitlines() if line.strip()]
        if not lines or lines[0] != name or len(lines) < 2 or lines[1] == "--":
            raise ValueError(f"千帆未返回 {name}，请重新同步")
        data.append(int(lines[1].replace(",", "")) if name == "支付订单数"
                    else cash_amount("".join(lines[1:3] if lines[1] in {"¥", "￥"} else lines[1:2])))
    return data


def collect(profile, month):
    first, last = month_dates(month)
    port = cdp_port(profile)
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        raise ValueError("请安装项目依赖后再同步千帆") from None
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=5000)
            if not browser.contexts:
                raise ValueError("千帆浏览器未就绪")
            page = browser.contexts[0].new_page()
            page.set_default_timeout(8000)
            try:
                statement, shop = collect_statement(page, first, last)
                orders, services, counts = collect_orders_services(page, month, first, last)
                wallet, wallet_count = collect_wallet(page, month, first, last, services)
                sales = collect_sales(page, first, last)
                latest_statement, latest_shop = collect_statement(page, first, last)
                if latest_shop != shop or latest_statement != statement:
                    raise ValueError("采集期间店铺或月度结算单变化，请重新同步")
                return {"month": month, "shop": shop, "statement": statement, "sales": sales,
                        "orders": orders, "services": services, "wallet": wallet, "coverage": [*counts, wallet_count]}
            finally:
                if not page.is_closed():
                    page.close()
    except Error:
        raise ValueError("无法完成千帆页面读取。请确认专用浏览器已登录，并可查看该月账单") from None
