from datetime import timedelta
from random import Random

from .config import Shop, now


SHOPS = (Shop("demo-xhs", "海奇灯饰", 56), Shop("demo-tb", "海奇家居", 1))
PRODUCTS = (("BD-01", "贝壳吊灯", 129900), ("MS-02", "麻绳吊灯", 72900),
            ("BZ-03", "贝壳壁灯", 45900), ("TG-04", "中古台灯", 35900))


def seed(store):
    if store.local("demo_seeded"):
        return
    store.register(SHOPS)
    today = now().date()
    rng = Random(147)
    costs = []
    for shop_index, shop in enumerate(SHOPS):
        orders, refunds, bills = [], [], []
        for day_offset in reversed(range(35)):
            day = today - timedelta(days=day_offset)
            for order_index in range(rng.randrange(2, 10)):
                suffix = f"{shop_index}{day_offset:02d}{order_index:02d}"
                number = f"{day:%Y%m%d}{suffix}001"
                sku, name, value = rng.choice(PRODUCTS)
                quantity = rng.choice((1, 1, 1, 2))
                paid = value * quantity
                fee = paid // 25
                paid_at = f"{day} {8 + order_index:02d}:23:00"
                orders.append((number, paid_at, (paid_at, paid_at, 70 if day_offset > 3 else 30, 2, paid, fee),
                               [(number + "1", sku, name, str(quantity), paid)]))
                if rng.random() < .94:
                    costs.append(("C" + suffix, len(costs) + 2, shop.number, number, "", paid * 36 // 100, 2800))
                if day_offset >= 2 and rng.random() < .11:
                    refunded = f"{day + timedelta(days=2)} 13:18:00"
                    refunds.append(("R" + suffix, refunded, (number, 5, refunded, paid // 5)))
                if day_offset >= 3:
                    booked = f"{day + timedelta(days=3)} 16:10:00"
                    bills.append(("B" + suffix, booked, (booked, number, "", "P" + suffix, "1", "1", "交易收款", paid, 0)))
                    bills.append(("F" + suffix, booked, (booked, number, "", "P" + suffix, "2", "1", "交易服务费", 0, fee)))
        for key, records in (("orders", orders), ("refunds", refunds), ("bills", bills)):
            store.prepare_feed(shop.number, key, today - timedelta(days=34))
            store.save_day(shop.number, key, today - timedelta(days=1), records, True)
    costs.append(("C-PENDING", len(costs) + 2, "", "999999999", "", 13900, 0))
    store.cost_snapshot(costs, "demo")
    with store.connect() as db:
        store.note(db, "demo_seeded", "1")


def seed_expenses(store):
    if store.local("expense_fingerprint") == "demo-expenses-v1":
        return
    today = now().date()
    fixtures = (
        (10, "人员", "生产与运营人员工资", "工资汇总", 3_850_000, 8, 3_850_000, "DEMO-PAY-01"),
        (9, "厂房", "工厂车间租金", "产业园物业", 1_200_000, 9, 1_200_000, "DEMO-RENT-01"),
        (8, "运营", "新品摄影费", "灯光摄影工作室", 168_000, 8, 168_000, "DEMO-OPS-01"),
        (7, "办公", "办公软件订阅", "办公软件服务商", 69_900, 7, 69_900, "DEMO-OFFICE-01"),
        (3, "物流", "样品运输费", "本地物流服务商", 42_100, 2, 42_100, "DEMO-LOG-01"),
        (2, "水电物业", "工厂车间用电", "产业园物业", 147_800, None, 0, ""),
        (1, "待分类", "本地服务结算", "供应商服务", 24_000, 0, 24_000, ""),
    )
    records = []
    for index, (days, category, detail, payee, amount, paid_days, paid, voucher) in enumerate(fixtures, 2):
        occurred = str(today - timedelta(days=days))
        paid_on = str(today - timedelta(days=paid_days)) if paid_days is not None else None
        records.append((index, f"DEMO-EXP-{index}", occurred, category, "", detail, payee, amount, paid_on, paid, voucher))
    store.expense_snapshot(records, "demo-expenses-v1")
