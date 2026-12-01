import json
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from .config import now
from .qimen import SourceError, cents


POLICY = (
    ("小规模纳税人增值税 · 2026年第10号", "https://fgk.chinatax.gov.cn/zcfgk/c102416/c5247434/content.html"),
    ("增值税起征点和开票事项 · 税务总局2026年第4号", "https://fgk.chinatax.gov.cn/zcfgk/c100012/c5247426/content.html"),
    ("个体工商户所得税与六税两费 · 2023年第12号", "https://fgk.chinatax.gov.cn/zcfgk/c102416/c5210453/content.html"),
    ("经营所得税率与速算扣除", "https://jiangsu.chinatax.gov.cn/art/2024/3/15/art_8353_453334.html"),
    ("经营所得预缴与年度申报", "https://liaoning.chinatax.gov.cn/art/2021/3/8/art_1991_57338.html"),
    ("城市维护建设税法", "https://liaoning.chinatax.gov.cn/art/2020/8/11/art_5869_3435.html"),
    ("教育费附加与地方教育附加免征标准", "https://www.chinatax.gov.cn/chinatax/n810356/n3255681/c5164622/content.html"),
)

RULE_YEARS = (2026, 2027)
QUARTER_THRESHOLD = 30_000_000
INCOME_RELIEF_CAP = 200_000_000
BRACKETS = ((3_000_000, 5, 0), (9_000_000, 10, 150_000), (30_000_000, 20, 1_050_000),
            (50_000_000, 30, 4_050_000), (None, 35, 6_550_000))


def quarter_for(day):
    return day.year, (day.month - 1) // 3 + 1


def quarter_dates(year, quarter):
    start = date(year, 3 * quarter - 2, 1)
    boundary = date(year + 1, 1, 1) if quarter == 4 else date(year, 3 * quarter + 1, 1)
    return start, boundary - timedelta(days=1)


def quarter_key(year, quarter):
    return f"{year}-Q{quarter}"


def rounded(value):
    return int(Decimal(value).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def rate(amount, percent):
    return Decimal(amount) * percent / 100


def amount_fields(section, names, *, negative=()):
    if not isinstance(section, dict):
        raise ValueError("缺少完整的税务口径金额")
    try:
        amounts = {name: cents(section.get(name)) for name in names}
    except SourceError:
        raise ValueError("缺少必填金额或金额格式不正确，已核对的零额请显式提供 0") from None
    if any(value < 0 and name not in negative for name, value in amounts.items()):
        raise ValueError("当前测算口径需要非负销售额、减免额与预缴额")
    return amounts


def vat_estimate(data, city_rate, local_education_rate):
    values = amount_fields(data, ("eligible_1", "waived_1", "waived_3", "prepaid"))
    total = values["eligible_1"] + values["waived_1"] + values["waived_3"]
    exempt = values["eligible_1"] if total < QUARTER_THRESHOLD else 0
    taxable_1 = values["eligible_1"] + values["waived_1"] - exempt
    vat = rounded(rate(taxable_1, 1) + rate(values["waived_3"], 3))
    due = max(0, vat - values["prepaid"])
    result = {**values, "total_sales": total, "exempt_sales": exempt, "vat": vat, "due": due,
              "excess_prepaid": max(0, values["prepaid"] - vat), "surcharges": None}
    # Local rate and prior supplementary tax settlements need separate verification.
    if city_rate in (1, 5, 7) and local_education_rate == 2 and values["prepaid"] == 0:
        city = rounded(rate(vat, city_rate) / 2)
        education = rounded(rate(vat, 3) / 2) if total > QUARTER_THRESHOLD else 0
        local_education = rounded(rate(vat, 2) / 2) if total > QUARTER_THRESHOLD else 0
        result["surcharges"] = {"city": city, "education": education, "local_education": local_education,
                                "total": city + education + local_education}
    return result


def gross_income_tax(taxable):
    for limit, percent, deduction in BRACKETS:
        if limit is None or taxable <= limit:
            return rate(taxable, percent) - deduction, percent, deduction


def income_estimate(data):
    values = amount_fields(data, ("taxable_ytd", "other_relief_ytd", "prepaid_ytd"), negative=("taxable_ytd",))
    taxable = max(0, values["taxable_ytd"])
    gross, percent, deduction = gross_income_tax(taxable)
    if values["other_relief_ytd"] > rounded(gross):
        raise ValueError("累计其他减免额超过累计税额")
    limit = min(taxable, INCOME_RELIEF_CAP)
    covered, _, _ = gross_income_tax(limit)
    share = Decimal(values["other_relief_ytd"]) * limit / taxable if taxable else 0
    relief = max(0, rounded((covered - share) / 2))
    net = max(0, rounded(gross) - values["other_relief_ytd"] - relief)
    return {**values, "rate": percent, "deduction": deduction, "gross": rounded(gross), "relief": relief,
            "net_ytd": net, "due": max(0, net - values["prepaid_ytd"]),
            "excess_prepaid": max(0, values["prepaid_ytd"] - net)}


def read_source(path):
    if path is None:
        return {}, "等待接入税务口径数据"
    try:
        with path.open("rb") as file:
            data = file.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024:
            raise ValueError
        value = json.loads(data.decode("utf-8-sig"), parse_float=Decimal)
        if (not isinstance(value, dict) or not isinstance(value.get("profile"), dict)
                or not isinstance(value.get("quarters"), dict)):
            raise ValueError
        return value, ""
    except (OSError, ValueError):
        return {}, "税务数据源暂时无法读取，请检查文件和格式"


def sample_source(year, quarter, through):
    return {"profile": {"name": "海奇 · 演示主体", "kind": "individual_small_scale", "vat_period": "quarter",
                        "income_collection": "accounts", "income_period": "quarter", "city_rate": 7,
                        "local_education_rate": 2, "scope": "domestic_goods_only"},
            "quarters": {quarter_key(year, quarter): {
                "through": str(through), "invoice_reviewed": False, "bank_reconciled": False,
                "vat": {"verified": True, "eligible_1": "358000", "waived_1": "12000", "waived_3": "0", "prepaid": "0"},
                "income": {"verified": True, "taxable_ytd": ["60000", "106000", "155000", "186000"][quarter - 1],
                           "other_relief_ytd": "0", "prepaid_ytd": ["0", "2250", "5350", "10250"][quarter - 1]},
            }}}


def workbench(store, settings, year, quarter, demo=False):
    today = now().date()
    start, end = quarter_dates(year, quarter)
    if start > today:
        raise ValueError("所选季度尚未开始")
    through = min(end, today)
    source, error = (sample_source(year, quarter, through), "") if demo else read_source(settings.tax_file)
    profile = source.get("profile", {})
    entry = source.get("quarters", {}).get(quarter_key(year, quarter), {})
    if not isinstance(entry, dict):
        entry = {}
    expected_profile = (profile.get("kind") == "individual_small_scale"
                        and profile.get("scope") == "domestic_goods_only")
    checks = []

    def add(label, ready, detail):
        checks.append({"label": label, "ready": bool(ready), "detail": detail})

    supported = year in RULE_YEARS
    profile_ready = (expected_profile and profile.get("vat_period") == "quarter"
                     and profile.get("income_collection") == "accounts" and profile.get("income_period") == "quarter")
    if not supported:
        error = "该年度尚无已核实的内置测算规则"
    elif source and not expected_profile:
        error = "当前仅支持境内普通商品销售的个体工商户小规模纳税人"
    elif not profile_ready and not error:
        error = "请核对征收方式与两个税种的申报周期"
    add("纳税主体与申报口径", profile_ready and supported,
        error or "个体工商户 · 小规模 · 增值税按季 · 经营所得查账按季")

    valid_date = False
    checked_through = None
    try:
        checked_through = date.fromisoformat(entry.get("through", ""))
        valid_date = start <= checked_through <= through and (end > today or checked_through == end)
    except (TypeError, ValueError):
        pass
    estimates = {}
    for field, label, eligible in (
        ("vat", "增值税口径", profile.get("vat_period") == "quarter"),
        ("income", "经营所得口径", profile.get("income_period") == "quarter" and profile.get("income_collection") == "accounts"),
    ):
        data = entry.get(field)
        result = None
        issue = "等待已核对的销售金额、开票与预缴数据" if field == "vat" else "等待已核对的累计应纳税所得额及预缴记录"
        if expected_profile and supported and not eligible:
            issue = "当前口径未配置为支持的季度申报模式"
        elif expected_profile and supported and eligible and isinstance(data, dict) and data.get("verified") is True:
            if not valid_date:
                issue = "数据日期未覆盖相应的季度截止日"
            else:
                try:
                    result = (vat_estimate(data, profile.get("city_rate"), profile.get("local_education_rate"))
                              if field == "vat" else income_estimate(data))
                    issue = f"已核对数据截至 {checked_through}"
                except ValueError as exception:
                    issue = str(exception)
        estimates[field] = result
        add(label, result is not None, issue)

    vat = estimates["vat"]
    surcharges = vat["surcharges"] if vat else None
    add("附加税费", surcharges is not None, "已核对适用税率与预缴口径" if surcharges is not None else
        "需确认城建税和地方教育附加税率；有增值税预缴时需独立核对已缴附加")
    report = store.dashboard(start, through, "")
    feeds = report["feeds"]
    covered_to = min(end, today - timedelta(days=1))
    platforms = {feed["platform"] for feed in feeds}
    counts = {shop: sum(feed["number"] == shop and feed["kind"] in ("orders", "refunds", "bills") for feed in feeds)
              for shop in {feed["number"] for feed in feeds}}
    coverage = platforms == {1, 56} and all(count == 3 for count in counts.values()) and all(
        not feed["last_error"] and feed["coverage_from"] and feed["through"]
        and feed["coverage_from"] <= str(start) and feed["through"] >= str(covered_to) for feed in feeds)
    add("平台明细覆盖", coverage,
        f"淘宝和小红书完整同步至 {covered_to}" if coverage else "所选期间有店铺、订单、退款或平台账单尚未完整同步")
    m = report["metrics"]
    costs_ready = bool(m["orders"]) and m["missing_cost"] == 0 and m["unmatched_cost"] == 0
    add("采购成本匹配", costs_ready,
        f"{m['missing_cost']} 笔已付订单缺完整成本 · {m['unmatched_cost']} 条采购记录待匹配" if m["orders"] else "等待订单和采购成本记录")
    expenses = store.expense_totals(start, through)
    expenses_loaded = bool(store.local("expense_at")) or store.has_expenses()
    expense_error = store.local("expense_error")
    expense_ready = (expenses_loaded and not expense_error and valid_date and checked_through == through
                     and entry.get("expenses_reviewed") is True and not expenses["missing_voucher"] and not expenses["uncategorized"])
    add("非平台经营支出", expense_ready,
        expense_error or (f"本期台账 {expenses['count']} 笔 · {expenses['missing_voucher']} 笔缺凭证 · {expenses['uncategorized']} 笔待分类"
                          + ("" if entry.get("expenses_reviewed") is True else " · 本期台账完整性待核对")
                          if expenses_loaded else "等待非平台支出台账"))
    verified_for_period = valid_date and checked_through == through
    invoice_ready = verified_for_period and entry.get("invoice_reviewed") is True
    bank_ready = verified_for_period and entry.get("bank_reconciled") is True
    add("发票与扣除凭证复核", invoice_ready,
        "数据源已标记本期凭证复核完成" if invoice_ready else "需核对发票、红字冲销及费用扣除凭证")
    add("银行与平台流水复核", bank_ready,
        "数据源已标记本期资金核对完成" if bank_ready else "需核对实际到账和平台资金变动")
    income = estimates["income"]
    total = vat["due"] + income["due"] + surcharges["total"] if vat and income and surcharges is not None else None
    return {"year": year, "quarter": quarter, "start": str(start), "end": str(end), "through": str(through),
            "as_of": str(checked_through) if valid_date else None, "closed": end < today, "demo": demo,
            "taxpayer": str(profile.get("name", "")), "checks": checks, "total": total, "vat": vat, "income": income,
            "platform_coverage": coverage,
            "policy": [{"name": name, "url": url} for name, url in POLICY]}
