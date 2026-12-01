import hashlib
from datetime import date, datetime
from io import BytesIO
from uuid import UUID

from openpyxl import load_workbook

from .config import now
from .purchase import id_cell
from .qimen import SourceError, cents, text
from .workbook import read_stable_xlsx


HEADERS = {
    "number": ("记录编号", "费用单号", "支出编号"),
    "occurred": ("费用发生日期", "发生日期"),
    "category": ("费用分类", "分类"),
    "description": ("摘要", "费用项目", "用途"),
    "payee": ("收款方", "供应商", "往来单位"),
    "amount": ("费用金额", "支出金额"),
    "paid_on": ("付款日期", "支付日期"),
    "paid_amount": ("已付金额", "实付金额"),
    "voucher": ("凭证编号", "发票号码", "附件索引"),
}

CATEGORIES = {
    "人员": ("工资", "薪资", "奖金", "社保", "公积金", "劳务费", "招聘费", "加班费", "人员支出"),
    "厂房": ("厂租", "厂房", "车间租金", "办公租金", "办公场地", "场地租金", "厂区物业", "房屋租赁"),
    "办公": ("办公用品", "文具", "纸张", "打印耗材", "办公软件", "办公设备", "办公支出"),
    "运营": ("运营服务", "推广费", "广告费", "摄影费", "拍摄费", "设计费", "营销费", "代运营", "样品费"),
    "物流": ("快递费", "物流费", "运输费", "仓储费", "包装费"),
    "水电物业": ("水费", "电费", "物业费", "燃气费"),
    "其他": (),
}
UNCATEGORIZED = "待分类"
MANUAL_PREFIX = "WEB-"


def classify(explicit, description):
    if explicit in CATEGORIES:
        return explicit
    if explicit:
        candidates = [name for name, terms in CATEGORIES.items() if explicit in terms]
    else:
        candidates = [name for name, terms in CATEGORIES.items() if any(term in description for term in terms)]
    return candidates[0] if len(candidates) == 1 else UNCATEGORIZED


def expense_date(value):
    try:
        day = value.date() if isinstance(value, datetime) else value if isinstance(value, date) else date.fromisoformat(text(value))
        if date(2000, 1, 1) <= day <= now().date():
            return day.isoformat()
    except ValueError:
        pass
    raise SourceError("日期须为有效的 YYYY-MM-DD，且不能晚于今天")


def expense_values(values):
    date_incurred = expense_date(values.get("occurred"))
    description = text(values.get("description"))
    if not description:
        raise SourceError("请填写摘要")
    amount = cents(values.get("amount"))
    date_paid = expense_date(values["paid_on"]) if text(values.get("paid_on")) else None
    paid = cents(values["paid_amount"]) if text(values.get("paid_amount")) else amount if date_paid else 0
    if amount <= 0 or not 0 <= paid <= amount or bool(paid) != bool(date_paid):
        raise SourceError("费用金额须为正，付款日期与已付金额须对应，实付不能超过费用")
    category = text(values.get("category"))
    return (date_incurred, classify(category, description), category, description, text(values.get("payee")),
            amount, date_paid, paid, text(values.get("voucher")))


def manual_expense(payload):
    if not isinstance(payload, dict):
        raise SourceError("支出登记格式不正确")
    revision = payload.get("revision", 0)
    if type(revision) is not int or revision < 0:
        raise SourceError("支出版本不正确，请刷新后重试")
    if revision and "number" in payload:
        number = payload["number"]
        if not isinstance(number, str) or not 0 < len(number) <= 300:
            raise SourceError("支出编号不正确")
    else:
        try:
            number = MANUAL_PREFIX + str(UUID(payload.get("id")))
        except (AttributeError, TypeError, ValueError):
            raise SourceError("支出登记编号不正确") from None
    for key, maximum in (("description", 160), ("payee", 100), ("voucher", 120), ("category", 24),
                         ("occurred", 10), ("paid_on", 10), ("amount", 30), ("paid_amount", 30)):
        value = payload.get(key, "")
        if not isinstance(value, str) or len(value) > maximum:
            raise SourceError("有字段格式不正确或过长")
    if payload.get("category") and payload["category"] not in {*CATEGORIES, UNCATEGORIZED}:
        raise SourceError("请选择有效的费用分类")
    return number, expense_values(payload), revision


def parse_expenses(content, sheet):
    workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    try:
        source = workbook[sheet] if sheet else workbook.active
        records = source.iter_rows(values_only=True)
        columns = [text(value) for value in next(records, ())]
        indexes = {}
        for key, aliases in HEADERS.items():
            matches = [index for index, col in enumerate(columns) if col in aliases]
            if len(matches) > 1:
                raise SourceError(f"支出表中「{aliases[0]}」对应多列")
            if not matches and key in {"number", "occurred", "description", "amount"}:
                raise SourceError(f"支出表缺少「{aliases[0]}」列")
            if matches:
                indexes[key] = matches[0]

        entries = {}
        for line, row in enumerate(records, 2):
            values = {key: row[index] if index < len(row) else None for key, index in indexes.items()}
            if not any(text(value) for value in values.values()):
                continue
            try:
                number = id_cell(values.get("number"), "记录编号")
                if number.startswith(MANUAL_PREFIX):
                    raise SourceError("该编号属于页面登记记录，请在页面编辑")
                entry = (number, *expense_values(values))
                if number in entries and entries[number][1:] != entry:
                    raise SourceError("同一记录编号有不同内容")
                entries.setdefault(number, (line, *entry))
            except SourceError as error:
                raise SourceError(f"支出表第 {line} 行：{error}") from None
        return list(entries.values())
    finally:
        workbook.close()


def read_expenses(store, path, sheet):
    content = read_stable_xlsx(path)
    digest = hashlib.sha256(content)
    digest.update(sheet.encode("utf-8"))
    fingerprint = digest.hexdigest()
    if store.local("expense_fingerprint") != fingerprint:
        store.expense_snapshot(parse_expenses(content, sheet), fingerprint)
