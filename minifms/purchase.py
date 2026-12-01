import hashlib
import json
from io import BytesIO

from openpyxl import load_workbook

from .qimen import SourceError, cents, identity, text
from .workbook import read_stable_xlsx


HEADERS = {
    "id": ("采购明细编号", "采购记录编号", "明细编号", "记录编号"),
    "shop": ("店铺编号", "店铺编码"),
    "order": ("平台订单号", "订单号", "订单编号"),
    "item": ("子订单号", "子订单编号"),
    "amount": ("采购金额", "采购成本", "成本金额"),
    "shipping": ("采购运费", "运费"),
}


def id_cell(value, label):
    if isinstance(value, (int, float)) and abs(value) >= 10**15:
        raise SourceError(f"{label}超过 Excel 数字精度，原表须保存为文本")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    result = identity(value, label)
    if result.startswith("="):
        raise SourceError(f"{label}须为原始文本或数字")
    return result


def parse_workbook(content, sheet, overrides):
    workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    try:
        table = workbook[sheet] if sheet else workbook.active
        records = table.iter_rows(values_only=True)
        columns = [text(value) for value in next(records, ())]
        indexes = {}
        for key, aliases in HEADERS.items():
            choices = (overrides[key],) if key in overrides else aliases
            matching = [index for index, column in enumerate(columns) if column in choices]
            if len(matching) > 1:
                raise SourceError(f"采购表中「{choices[0]}」对应多列")
            if not matching and (key in {"order", "amount"} or key in overrides):
                raise SourceError(f"采购表缺少「{choices[0]}」列")
            indexes[key] = matching[0] if matching else None
        rows, seen = [], set()
        for row_no, row in enumerate(records, 2):
            values = {key: row[index] if index is not None and index < len(row) else None
                      for key, index in indexes.items()}
            if not any(text(value) for value in values.values()):
                continue
            try:
                number = id_cell(values["id"], "采购明细编号") if text(values["id"]) else f"表格第 {row_no} 行"
                if number in seen:
                    raise SourceError("采购明细编号重复")
                order = id_cell(values["order"], "平台订单号")
                item = id_cell(values["item"], "子订单号") if text(values["item"]) else ""
                shop = id_cell(values["shop"], "店铺编号") if text(values["shop"]) else ""
                amount = cents(values["amount"])
                shipping = cents(values["shipping"]) if text(values["shipping"]) else 0
                seen.add(number)
                rows.append((number, row_no, shop, order, item, amount, shipping))
            except SourceError as error:
                raise SourceError(f"采购表第 {row_no} 行：{error}") from None
        return rows
    finally:
        workbook.close()


def read_purchase(store, settings):
    content = read_stable_xlsx(settings.cost_file)
    fingerprint = hashlib.sha256(content)
    fingerprint.update(json.dumps([settings.cost_sheet, settings.cost_columns], sort_keys=True).encode())
    signature = fingerprint.hexdigest()
    if signature != store.local("purchase_fingerprint"):
        store.cost_snapshot(parse_workbook(content, settings.cost_sheet, settings.cost_columns), signature)
