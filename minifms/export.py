from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .config import PLATFORMS
from .expenses import HEADERS
from .store import EXPENSES, LISTS, bounds, daily_rows, expense_totals


REPORTS = {
    "orders": ("订单", {"number": "平台订单号", "platform": "平台", "shop": "店铺", "ordered_at": "下单时间",
                        "paid_at": "付款时间", "paid": "已付金额", "fee": "订单平台费用", "cost": "已匹配成本",
                        "contribution": "已匹配贡献利润"}),
    "items": ("商品明细", {"order_no": "平台订单号", "number": "子订单号", "platform": "平台", "shop": "店铺",
                          "sku": "SKU", "name": "商品", "quantity": "数量", "paid": "已付金额"}),
    "refunds": ("退款", {"number": "退款单号", "platform": "平台", "shop": "店铺", "occurred": "退款时间",
                         "order_no": "平台订单号", "status": "来源状态", "amount": "退款金额"}),
    "bills": ("平台账单", {"number": "来源账单ID", "platform": "平台", "shop": "店铺", "occurred": "记账时间",
                           "order_no": "关联订单号", "original_no": "关联原始单号", "payment_no": "支付单号",
                           "item_id": "类型编号", "sub_item_id": "子类型编号", "item_name": "账务类型",
                           "income": "流入", "expense": "流出", "matched_order": "匹配订单号", "status": "匹配状态"}),
    "costs": ("采购匹配", {"number": "采购明细编号", "sheet_row": "源表行号", "platform": "平台", "shop": "店铺",
                           "order_no": "平台订单号", "item_no": "子订单号", "amount": "采购费用",
                           "shipping": "运费", "status": "匹配状态"}),
}
MONEY = {"paid", "fee", "income", "expense", "amount", "shipping", "bill_income", "bill_expense", "refund",
         "cost", "contribution", "paid_amount", "unpaid"}

EXPENSE_COLUMNS = {"number": "记录编号", "occurred": "费用发生日期", "category": "归集分类", "source_category": "来源分类",
                   "description": "摘要", "payee": "收款方", "amount": "费用金额", "paid_on": "付款日期",
                   "paid_amount": "已付金额", "unpaid": "本期费用截至期末未付", "voucher": "凭证编号",
                   "origin": "来源", "sheet_row": "来源行号", "attachment_count": "附件数"}

TAX_ROWS = {
    "vat": ("增值税", "total_sales", "exempt_sales", "eligible_1", "waived_1", "waived_3", "vat", "prepaid", "due", "excess_prepaid"),
    "income": ("经营所得", "taxable_ytd", "rate", "deduction", "gross", "other_relief_ytd", "relief", "net_ytd", "prepaid_ytd", "due", "excess_prepaid"),
    "surcharges": ("附加税费", "city", "education", "local_education", "total"),
}

TAX_LABELS = {
    "total_sales": "合计不含税销售额", "exempt_sales": "起征点免税销售额", "eligible_1": "适用减按 1% 的普通销售额",
    "waived_1": "放弃免税且按 1% 的销售额", "waived_3": "放弃免税且按 3% 的销售额", "vat": "本期税额",
    "prepaid": "本期已预缴", "due": "预计本期应补", "excess_prepaid": "预缴高于测算额（待核对）",
    "taxable_ytd": "本年累计应纳税所得额", "rate": "适用税率（%）", "deduction": "速算扣除数", "gross": "优惠前累计应纳税额",
    "other_relief_ytd": "其他减免累计", "relief": "个体工商户减半优惠", "net_ytd": "优惠后累计税额", "prepaid_ytd": "本年累计已预缴",
    "city": "城市维护建设税", "education": "教育费附加", "local_education": "地方教育附加", "total": "附加税费合计",
}


def write_sheet(workbook, title, columns, records):
    sheet = workbook.create_sheet(title)
    sheet.append(list(columns.values()))
    for record in records:
        sheet.append([None] * len(columns))
        for cell, key in zip(sheet[sheet.max_row], columns):
            value = record[key]
            if key == "platform":
                value = PLATFORMS.get(value, "")
            if key == "origin":
                value = {"manual": "页面登记", "workbook": "Excel 台账"}.get(value, value)
            if value is not None and key in MONEY:
                cell.value = value / 100
                cell.number_format = '#,##0.00;[Red]-#,##0.00'
            elif isinstance(value, str):
                cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
                cell.data_type = "s"
            else:
                cell.value = value
    for index, (cell, key) in enumerate(zip(sheet[1], columns), 1):
        cell.fill = PatternFill("solid", fgColor="17304B")
        cell.font = Font(color="FFFFFF", bold=True)
        cell.alignment = Alignment(vertical="center")
        sheet.column_dimensions[get_column_letter(index)].width = 26 if key not in MONEY else 17
    sheet.row_dimensions[1].height = 24
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions


def write_tax_sheets(workbook, tax):
    info = [{"label": "资料状态", "value": "演示资料" if tax["demo"] else "税务测算及申报复核草稿"},
            {"label": "纳税主体", "value": tax["taxpayer"] or "待确认"},
            {"label": "税款所属期", "value": f"{tax['start']} 至 {tax['end']}"},
            {"label": "资料截至", "value": tax["as_of"] or "税务口径尚未确认"},
            {"label": "使用说明", "value": "正式申报前需在电子税务局复核税额、表单和申报期限。"}]
    write_sheet(workbook, "申报准备", {"label": "项目", "value": "状态"}, info)
    write_sheet(workbook, "缺项检查", {"label": "复核事项", "status": "状态", "detail": "说明"},
                ({**check, "status": "已就绪" if check["ready"] else "待核对"} for check in tax["checks"]))
    sections = {**tax, "surcharges": tax["vat"]["surcharges"] if tax["vat"] else None}
    for key, (name, *fields) in TAX_ROWS.items():
        section = sections[key]
        detail = [{"label": TAX_LABELS[field], "amount": section[field] if field != "rate" else None,
                   "note": f"{section[field]}%" if field == "rate" else ""} for field in fields] if section else [
                   {"label": "待核对", "amount": None, "note": "缺少适用口径或有效数据"}]
        write_sheet(workbook, name, {"label": "项目", "amount": "金额（元）", "note": "说明"}, detail)
    write_sheet(workbook, "政策依据", {"name": "文件", "url": "官方链接"}, tax["policy"])


def workbook_bytes(store, start, end, shop, tax=None):
    workbook = Workbook()
    workbook.remove(workbook.active)
    if tax is not None:
        write_tax_sheets(workbook, tax)
    with store.connect() as db:
        db.execute("BEGIN")
        write_sheet(workbook, "每日汇总", {"date": "日期", "orders": "已付订单数", "paid": "订单已付金额",
                    "refund": "成功退款", "bill_income": "平台账单流入", "bill_expense": "平台账单流出"},
                    daily_rows(db, start, end, shop))
        for kind, (title, columns) in REPORTS.items():
            write_sheet(workbook, title, columns, db.execute(LISTS[kind], bounds(start, end, shop)))
        if not shop and (tax is not None or db.execute("SELECT 1 FROM expenses WHERE deleted=0 LIMIT 1").fetchone()):
            write_sheet(workbook, "经营支出", EXPENSE_COLUMNS,
                        db.execute(EXPENSES, {**bounds(start, end, ""), "category": ""}))
            totals = expense_totals(db, start, end)
            write_sheet(workbook, "经营支出汇总", {"label": "项目", "amount": "金额（元）"},
                        ({"label": title, "amount": totals[key]} for key, title in (
                            ("incurred", "本期发生费用"), ("paid", "本期实际付款"), ("unpaid", "本期发生费用截至期末未付"))))
            files = db.execute("""SELECT a.expense AS expense_number, a.name, CASE a.kind WHEN 'invoice' THEN '发票' ELSE '附件' END AS kind,
                a.size, a.saved_at, a.checksum FROM expense_attachments a JOIN expenses e ON e.number=a.expense
                WHERE e.deleted=0 AND a.deleted=0 AND ((e.occurred >= :start AND e.occurred < :until)
                    OR (e.paid_on >= :start AND e.paid_on < :until))
                ORDER BY e.occurred, a.expense, a.saved_at""", bounds(start, end, "")).fetchall()
            if files:
                write_sheet(workbook, "支出附件索引", {"expense_number": "记录编号", "name": "文件名", "kind": "类型",
                            "size": "文件字节数", "saved_at": "添加时间", "checksum": "校验值 SHA-256"}, files)
        write_sheet(workbook, "同步覆盖", {"name": "店铺", "platform": "平台", "kind": "来源",
                    "coverage_from": "同步范围起始", "through": "完整同步至", "last_success": "最近成功同步", "last_error": "异常"},
                    (item for item in store.feed_status(db) if not shop or item["number"] == shop))
    content = BytesIO()
    workbook.save(content)
    return content.getvalue()


def expense_template():
    workbook = Workbook()
    workbook.remove(workbook.active)
    write_sheet(workbook, "经营支出", {key: labels[0] for key, labels in HEADERS.items()}, ())
    notes = (
        ("用途", "经营支出台账。请排除平台扣费、已计入采购表的成本、账户互转和个人消费。"),
        ("记录编号", "每笔费用使用唯一稳定编号。同编号相同内容自动去重，同编号可更新已付款信息。"),
        ("分类", "可留空，系统依据摘要归集。可填人员、厂房、办公、运营、物流、水电物业、其他。"),
        ("日期和金额", "填写费用发生日期、摘要、费用金额。日期可用 Excel 日期或 YYYY-MM-DD。"),
        ("付款", "付款日期和已付金额均可留空。仅填写付款日期时按全额已付处理。"),
        ("凭证", "可填写发票号码、工资表批次、租赁付款凭证或内部归档编号。"),
    )
    write_sheet(workbook, "使用说明", {"label": "项目", "detail": "说明"},
                ({"label": label, "detail": detail} for label, detail in notes))
    workbook["使用说明"].column_dimensions["B"].width = 90
    content = BytesIO()
    workbook.save(content)
    return content.getvalue()
