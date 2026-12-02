"""Read the visible, authenticated Qianfan UI through a local CDP connection."""

import os
import re
import subprocess
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener

from .config import now
from .settlement import MAX_ROWS, WALLET_FIELDS as WALLET_KEYS, month_dates, source_id, wallet_class


ORIGIN = "https://ark.xiaohongshu.com"
SETTLE = "/app-finance/bill/settle"
ACCOUNT = "/app-merchant/third-settle/account"
OVERVIEW = "/app-datacenter/overview"
SETTLE_FIELDS = ("订单号", "结算时间", "交易类型", "收入合计", "支出合计", "动账金额", "结算账户")
SERVICE_FIELDS = ("业务单号", "订单号", "结算时间", "业务款项", "动账金额", "结算账户")
WALLET_FIELDS = ("业务编号", "备注", "创建时间", "交易类型", "收入", "支出", "账户余额")
WITHDRAW_FIELDS = ("提现单号", "申请时间", "提现状态", "到账时间", "提现金额")
SERVICE_REMARKS = {
    "赔付薯券": ("揽收超时主动赔付", "缺货赔付", "超期发货消费者赔付"),
    "小额打款": ("商家打款补偿",),
}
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
    if (!records.length && /暂无数据|暂无相关数据/.test(table.innerText)) return [[], 0, 1];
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


class LoginRequired(ValueError):
    pass


def open_browser(profile, background=False, *, home=ORIGIN + "/app-system/home"):
    paths = (("Google", "Chrome", "Application", "chrome.exe"),
             ("Microsoft", "Edge", "Application", "msedge.exe"))
    roots = [Path(os.environ[key]) for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA") if os.environ.get(key)]
    executable = next((root.joinpath(*parts) for parts in paths for root in roots if root.joinpath(*parts).is_file()), None)
    if executable is None:
        raise ValueError("本机未找到 Chrome 或 Edge")
    profile.mkdir(parents=True, exist_ok=True)
    args = ["--headless", "--disable-gpu", "about:blank"] if background else ["--new-window", home]
    return subprocess.Popen([str(executable), f"--user-data-dir={profile.resolve()}", "--remote-debugging-port=0",
                             "--remote-debugging-address=127.0.0.1", "--no-first-run", *args],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def running_port(profile):
    try:
        port = cdp_port(profile)
        with build_opener(ProxyHandler({})).open(f"http://127.0.0.1:{port}/json/version", timeout=1) as response:
            if response.status == 200:
                return port
    except (OSError, ValueError):
        pass
    return None


def navigate(page, path):
    page.goto(ORIGIN + path, wait_until="domcontentloaded", timeout=20_000)
    if urlsplit(page.url).netloc != "ark.xiaohongshu.com":
        raise LoginRequired("千帆登录已失效，请在专用浏览器重新登录")


def read_table(page, fields, time_column, first, last, index, previous=None):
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
                    and all(str(first) <= row[time_column][:10] <= str(last) for row in records)
                    and (count or pages == 1)):
                if saved == result:
                    return result
                saved = result
        sleep(.25)
    raise ValueError("千帆查询未返回可验证的分页，请检查登录、筛选条件或页面结构")


def paginated(page, fields, time_column, first, last, wallet=False):
    records, count, pages = read_table(page, fields, time_column, first, last, 1)
    if pages > (MAX_ROWS + 9) // 10 or pages != max(1, (count + 9) // 10):
        raise ValueError("千帆的分页大小不是 10 条，无法确认采集完整")
    all_rows = list(records)
    for index in range(2, pages + 1):
        if wallet:
            page.get_by_role("button", name=f"第{index}页", exact=True).click()
        else:
            page.locator(".d-pagination-page-content").get_by_text(str(index), exact=True).click()
        records, next_count, next_pages = read_table(page, fields, time_column, first, last, index, records)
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


def collect_statement(page, first=None, last=None):
    from playwright.sync_api import TimeoutError

    navigate(page, SETTLE + "/monthly")
    rows = page.get_by_role("row").filter(has=page.get_by_text("查看账单", exact=True))
    if first:
        start_label = re.escape(first.strftime("%Y.%m.%d"))
        end_label = re.escape(last.strftime("%Y.%m.%d"))
        row = rows.filter(has_text=re.compile(f"{start_label}\\s*~\\s*{end_label}"))
    else:
        row = rows.first
    try:
        row.wait_for(state="visible")
    except TimeoutError:
        if urlsplit(page.url).hostname != "ark.xiaohongshu.com" or "/login" in urlsplit(page.url).path:
            raise LoginRequired("千帆登录已失效，请在专用浏览器重新登录") from None
        raise ValueError("平台暂未显示这份月度结算单，将自动重试") from None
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


def collect_orders_services(page, first, last):
    navigate(page, SETTLE)
    page.get_by_role("button", name="订单结算款", exact=True).wait_for(state="visible")
    select_finance_dates(page, first, last)
    orders, order_count = paginated(page, SETTLE_FIELDS, 1, first, last)
    page.get_by_role("button", name="其他服务款", exact=True).click()
    select_finance_dates(page, first, last)
    services, service_count = paginated(page, SERVICE_FIELDS, 2, first, last)
    if any(entry[-1] != "店铺余额" for entry in (*orders, *services)):
        raise ValueError("结算单中还有其他结算账户，本次店铺余额范围不完整")
    return (
        [[order_id(order), ts, kind, cash_amount(gross), cash_amount(fees), cash_amount(net)]
         for order, ts, kind, gross, fees, net, _ in orders],
        [[source_id(ref), order_id(order), ts, kind, cash_amount(net)] for ref, order, ts, kind, net, _ in services],
        [order_count, service_count],
    )


def collect_wallet(page, first, last, services):
    navigate(page, ACCOUNT)
    page.get_by_role("heading", name="动账明细", exact=True).wait_for(state="visible")
    page.get_by_role("textbox", name="开始时间", exact=True).click()
    select_calendar(page, first, last)
    for label, expected in (("开始时间", first), ("结束时间", last)):
        if page.get_by_role("textbox", name=label, exact=True).input_value() != str(expected):
            raise ValueError("余额日期筛选未生效")
    page.get_by_role("button", name="查询", exact=True).click()
    rows, count = paginated(page, WALLET_FIELDS, 2, first, last, wallet=True)
    categories = {entry[3] for entry in services} or {"赔付薯券", "小额打款", "运费宝", "运费报销"}
    labels = sorted(categories, key=len, reverse=True)
    wallet = []
    for reference, remark, stamp, kind, incoming, outgoing, balance in rows:
        wallet.append([source_id(reference), order_id(remark) or order_id(reference), stamp, kind, wallet_label(kind, remark, labels),
                       cash_amount(incoming), cash_amount(outgoing), cash_amount(balance)])
    return wallet, count


def wallet_label(kind, remark, labels):
    if kind in {"转入", "转出"}:
        return next((name for name in ("保证金", "推广账户", "账户划转") if name in remark), kind)
    if kind == "结算入账":
        return next((name for name in labels if name in remark or
                     any(phrase in remark for phrase in SERVICE_REMARKS.get(name, ()))), kind)
    return kind


def sales_page(page, first, last):
    navigate(page, OVERVIEW)
    custom = page.get_by_role("button", name="自定义", exact=True)
    custom.wait_for(state="visible")
    tour = page.locator(".dm-tour-guide-mark").get_by_text("跳过", exact=True)
    if tour.is_visible():
        tour.click()
    if first == last == now().date() - timedelta(days=1):
        from playwright.sync_api import TimeoutError

        page.get_by_role("button", name="近1日", exact=True).first.click()
        try:
            page.get_by_text(re.compile(rf"^统计时间：{first}( 至 {last})?$")).first.wait_for(state="visible")
        except TimeoutError:
            raise ValueError("千帆尚未发布昨日经营日报") from None
        return
    calendar = page.locator(".css-1stt2hc").first
    start = page.get_by_role("textbox", name="开始时间", exact=True)
    if not calendar.is_visible() and not start.is_visible():
        custom.click()
    if not calendar.is_visible():
        start.click()
    select_calendar(page, first, last)
    page.get_by_text(f"统计时间：{first} 至 {last}", exact=True).wait_for(state="visible")


def collect_sales(page, first, last):
    sales_page(page, first, last)
    data = []
    for name in ("支付订单数", "支付金额", "退款金额(退款时间)", "退款金额(支付时间)"):
        value = page.get_by_role("button", name=name, exact=True).first.inner_text()
        lines = [line.strip() for line in value.splitlines() if line.strip()]
        if not lines or lines[0] != name or len(lines) < 2 or lines[1] == "--":
            raise ValueError(f"千帆未返回 {name}，请重新同步")
        data.append(int(lines[1].replace(",", "")) if name == "支付订单数"
                    else cash_amount("".join(lines[1:3] if lines[1] in {"¥", "￥"} else lines[1:2])))
    return data


def read_sales_days(reader, first, last):
    from openpyxl import load_workbook

    workbook = load_workbook(reader, read_only=True, data_only=True)
    try:
        headings = ("支付金额", "退款金额（退款时间）", "支付订单数")

        def rows_of(marker, fields):
            sheet = next((sheet for sheet in workbook if marker in sheet.title), None)
            if sheet is None:
                raise ValueError("千帆经营报表缺少按日数据")
            source = iter(sheet.values)
            header = next(source, ())
            try:
                indexes = [header.index(name) for name in fields]
            except ValueError:
                raise ValueError("千帆经营报表字段已变化") from None
            return [tuple(row[index] for index in indexes) for row in source if row[0] not in ("", None)]

        def cents(value):
            raw = Decimal(str(value or 0)) * 100
            rounded = raw.to_integral_value()
            if abs(raw - rounded) > Decimal("0.000001"):
                raise ValueError("经营日报的金额不是分")
            return int(rounded)

        daily = {}
        for day, sales, refunds, count in rows_of("商家经营核心数据-(", ("时间", *headings)):
            try:
                stamp = datetime.strptime(str(int(day)), "%Y%m%d").date()
                amounts = [cents(value) for value in (sales, refunds)]
                if not first <= stamp <= last or stamp in daily or any(value < 0 for value in amounts):
                    raise ValueError
                daily[stamp] = [str(stamp), *amounts, int(count or 0), True]
            except (TypeError, ValueError):
                raise ValueError("按日经营报表日期或金额异常") from None
        expected = {first + timedelta(days=index) for index in range((last - first).days + 1)}
        if daily.keys() != expected:
            raise ValueError("千帆经营日报有缺日，将自动重试")
        summary = rows_of("商家经营核心数据汇总", headings)
        if len(summary) != 1:
            raise ValueError("千帆经营报表缺少区间合计")
        sales, refunds, count = summary[0]
        totals = [cents(value) for value in (sales, refunds)] + [int(count or 0)]
        if totals != [sum(row[i] for row in daily.values()) for i in range(1, 4)]:
            raise ValueError("经营日报合计与千帆区间汇总存在差额")
        return [daily[day] for day in sorted(expected)]
    finally:
        workbook.close()


def collect_sales_days(page, first, last):
    sales_page(page, first, last)
    page.get_by_role("button", name="下载数据", exact=True).click()
    with page.expect_download(timeout=20_000) as pending:
        page.get_by_text("下载全部数据", exact=True).click()
    download = pending.value
    try:
        named_range = re.findall(r"\d{4}-\d{2}-\d{2}", download.suggested_filename)
        if not named_range or named_range[0] != str(first) or named_range[-1] != str(last) or not download.suggested_filename.endswith(".xlsx"):
            raise ValueError("千帆经营报表的日期范围不匹配")
        with TemporaryDirectory(prefix="minifms-qianfan-") as directory:
            file = Path(directory) / "daily.xlsx"
            download.save_as(file)
            with file.open("rb") as reader:
                return read_sales_days(reader, first, last)
    finally:
        download.delete()


def collect_sales_today(page, today):
    navigate(page, OVERVIEW)
    page.get_by_role("button", name="实时", exact=True).first.click()
    page.get_by_text(re.compile(rf"^统计时间：{today} \d{{2}}:\d{{2}}:\d{{2}}$")).wait_for(state="visible")
    result = []
    for name in ("支付金额", "退款金额(退款时间)", "支付订单数"):
        lines = page.get_by_role("button", name=name, exact=True).first.inner_text().strip().splitlines()
        if len(lines) < 2 or lines[0].strip() != name:
            raise ValueError("千帆实时经营指标格式已变更")
        if lines[1].strip() == "--":
            result.append(None)
        elif name == "支付订单数":
            result.append(int(lines[1].strip().replace(",", "")))
        else:
            result.append(cash_amount("".join(lines[1:3] if lines[1].strip() in {"¥", "￥"} else lines[1:2])))
    return [str(today), *result, False]


def collect_withdrawals(page, today):
    navigate(page, ACCOUNT)
    page.get_by_role("heading", name="提现记录", exact=True).click()
    page.get_by_role("columnheader", name="提现单号", exact=True).wait_for()
    records, _ = paginated(page, WITHDRAW_FIELDS, 1, date(2000, 1, 1), today, wallet=True)
    found = {}
    for reference, _, state, credited, amount in records:
        if state != "提现成功":
            continue
        stamp = datetime.fromisoformat(credited)
        if stamp.date() > today or not reference:
            raise ValueError("提现成功记录缺少有效到账时间或单号")
        key = source_id(reference)
        item = dict(occurred=stamp.isoformat(sep=" "), name=state, amount=cash_amount(amount), reference=key)
        if key in found or item["amount"] < 0:
            raise ValueError("提现成功记录金额或单号异常")
        found[key] = item
    return list(found.values())


def collect_wallet_recent(page, first, today):
    current, _ = collect_wallet(page, first, today, [])
    wallet = [dict(zip(WALLET_KEYS, row)) for row in current]
    previous = wallet[0]["balance"] if wallet else None
    for row in wallet:
        row["classification"] = wallet_class(row)
        if row["classification"] == "unknown" or row["balance"] != previous:
            raise ValueError("近期钱包流水待核对")
        previous = row["balance"] - row["income"] + row["expense"]
    return {"wallet": wallet, "opening": previous, "from": str(first)}


@contextmanager
def open_page(profile, *, label="千帆", login_host="customer.xiaohongshu.com"):
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        raise ValueError(f"请安装项目依赖后再同步{label}") from None
    process = None
    browser = None
    page = None
    port = running_port(profile)
    if port is None:
        if not (profile / "Local State").exists():
            raise LoginRequired(f"请打开{label}专用浏览器并登录店铺")
        process = open_browser(profile, background=True)
        for _ in range(24):
            port = running_port(profile)
            if port is not None:
                break
            sleep(.25)
        if port is None:
            if process.poll() is None:
                process.terminate()
            raise ValueError(f"{label}专用浏览器暂未就绪，将自动重试")
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=5000)
            if not browser.contexts:
                raise ValueError(f"{label}浏览器未就绪")
            page = browser.contexts[0].new_page()
            page.set_default_timeout(8000)
            yield page
        except Error as error:
            if page and (urlsplit(page.url).hostname == login_host or "/login" in urlsplit(page.url).path):
                raise LoginRequired(f"{label}登录已失效，请在专用浏览器重新登录") from None
            raise ValueError(f"{label}页面读取不完整，将自动重试") from None
        finally:
            if page and not page.is_closed():
                page.close()
            if process and browser:
                browser.close()
            if process and process.poll() is None:
                process.terminate()


def collect(profile, month, *, through=None):
    first, end_of_month = month_dates(month, allow_current=through is not None)
    last = through or end_of_month
    if not first <= last <= end_of_month:
        raise ValueError("结算采集日期范围不正确")
    with open_page(profile) as page:
        statement_dates = () if through else (first, last)
        statement, shop = collect_statement(page, *statement_dates)
        orders, services, counts = collect_orders_services(page, first, last)
        wallet, wallet_count = collect_wallet(page, first, last, services)
        sales = collect_sales(page, first, last)
        latest_statement, latest_shop = collect_statement(page, *statement_dates)
        if latest_shop != shop or latest_statement != statement:
            raise ValueError("采集期间店铺或月度结算单变化，将自动重试")
        result = {"month": month, "shop": shop, "statement": None if through else statement, "sales": sales,
                  "orders": orders, "services": services, "wallet": wallet, "coverage": [*counts, wallet_count]}
        if through:
            result["through"] = str(through)
        return result
