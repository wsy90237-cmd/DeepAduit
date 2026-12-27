"""合成商贸企业，年度金额由分录和期初推算，模拟 SQL 返回，不含客户数据。"""
from calendar import monthrange
from collections import defaultdict
from decimal import Decimal as D
from unittest.mock import MagicMock

from tb_autofill import dxn


# 代码、自然方向、科目名。末级代码可另带 :辅助编码。
ACCOUNTS = {
    "1001": "借库存现金", "1002": "借银行存款",
    "1122": "借应收账款", "112201": "借境内销售", "11220101": "借华东片区",
    "1123": "借预付账款", "1221": "借其他应收款", "1405": "借库存商品",
    "140501": "借工业组件", "1601": "借固定资产", "160101": "借机器设备",
    "160102": "借运输工具", "1602": "贷累计折旧", "160201": "贷机器设备",
    "160202": "贷运输工具", "2001": "贷短期借款", "2202": "贷应付账款",
    "2203": "贷预收账款", "2241": "贷其他应付款", "4001": "贷实收资本",
    "4103": "贷本年利润", "4104": "贷利润分配", "410415": "贷未分配利润",
    "6001": "贷主营业务收入", "600101": "贷商品销售", "600102": "贷技术服务",
    "6401": "借主营业务成本", "640101": "借商品成本", "6602": "借管理费用",
    "660201": "借办公费", "660202": "借折旧费", "6603": "借财务费用",
}
AUX = {
    "1002:B1": ("模拟银行城南支行 000000100001", "银行账户"),
    "1002:B2": ("模拟银行城北支行 000000100002", "银行账户"),
    "1002:B3": ("模拟银行新区支行 000000100003", "银行账户"),
    "11220101:C1": ("合成远帆有限公司", "客户"),
    "11220101:C2": ("合成远帆有限公司", "客户"),
    "1123:S3": ("合成南方有限公司", "供应商"),
    "1221:O1": ("合成园区有限公司", "往来单位"),
    "2202:S1": ("合成精工有限公司", "供应商"),
    "2202:S2": ("合成包装有限公司", "供应商"),
    "2203:C3": ("合成服务有限公司", "客户"),
    "2241:O2": ("合成物流有限公司", "往来单位"),
    "600101:C1": ("合成远帆有限公司", "客户"),
    "600102:R1": ("设备维护", "收入类别"),
}
OPEN = {"1001": 5000, "1002:B1": 650000, "1002:B2": 200000,
        "11220101:C1": 140000, "11220101:C2": 10000, "1123:S3": 20000, "1221:O1": 5000,
        "140501": 200000, "160101": 450000, "160102": 150000, "160201": 90000,
        "160202": 30000, "2001": 300000, "2202:S1": 170000, "2202:S2": 10000,
        "2203:C3": 20000, "2241:O2": 10000, "4001": 1200000}


def vouchers():
    for m in range(1, 13):
        price = D("4600.35") + 100 * m
        for _ in range(25):
            yield m, "赊销工业组件", "11220101:C1", "600101:C1", price
            yield m, "结转商品成本", "640101", "140501", 2600
        yield m, "销售红字折让", "11220101:C1", "600101:C1", D("-800.50")
        for _ in range(10):
            yield m, "收到货款", "1002:B1", "11220101:C1", 9500
            yield m, "采购入库", "140501", "2202:S1", 7700
            yield m, "支付采购款", "2202:S1", "1002:B1", 6400
        yield m, "项目回款", "1002:B1", "11220101:C2", 3000
        yield m, "结算包装费", "2202:S2", "1002:B1", 2000
        yield m, "预付退回", "1002:B1", "1123:S3", 2000
        yield m, "收回押金", "1002:B1", "1221:O1", 1000
        yield m, "预收转服务收入", "2203:C3", "600102:R1", 3000
        yield m, "返还保证金", "2241:O2", "1002:B1", 1000
        yield m, "支付利息", "6603", "1002:B2", 1150
        yield m, "购买办公用品", "660201", "1001", D("280.65")
        yield m, "机器计提折旧", "660202", "160201", 4500
        yield m, "车辆计提折旧", "660202", "160202", 1500
        yield m, "结转损益", "600101:C1", "4103", 25 * price - D("800.50")
        yield m, "结转损益", "600102:R1", "4103", 3000
        for code, value in [("640101", 65000), ("660201", D("280.65")), ("660202", 6000), ("6603", 1150)]:
            yield m, "结转损益", "4103", code, value
    yield 12, "结转本年利润", "4103", "410415", D("732331.20")


def expected():
    """独立按全年分录汇总。返回科目与辅助的期初、借贷累计、期末及函证和调账预期。"""
    totals = defaultdict(lambda: [D(0), D(0), D(0)])
    for _, memo, dr, cr, value in vouchers():
        for side, key in enumerate((dr, cr)):
            totals[key][side] += value
            if "结转损益" != memo:
                totals[key][2] += value if ACCOUNTS[key.split(":")[0]][0] == "借贷"[side] else -value
    rows, aux, letters = {}, {}, {}
    for code, desc in ACCOUNTS.items():
        opening = sum((D(v) for k, v in OPEN.items() if k.startswith(code)), D(0))
        d, c, net = [sum((v[i] for k, v in totals.items() if k.startswith(code)), D(0)) for i in range(3)]
        rows[code] = (desc[1:], desc[0], opening, d, c, opening + (d-c if desc[0] == "借" else c-d), net)
    for key, (name, kind) in AUX.items():
        code, party = key.split(":")
        side, title = ACCOUNTS[code][0], ACCOUNTS[code[:4]][1:]
        opening = D(OPEN.get(key, 0))
        d, c, _ = totals[key]
        ending = opening + (d-c if side == "借" else c-d)
        aux[code, party] = (name, kind, opening, d, c, ending)
        if not code.startswith("6"):
            letters[f"{party} {name}", title] = (side, ending)
    reclass = {}
    for key, dr, cr, value in [
            ("11220101:C2", "应收账款", "预收账款", 26000), ("2202:S2", "预付账款", "应付账款", 14000),
            ("1123:S3", "预付账款", "应付账款", 4000), ("2203:C3", "应收账款", "预收账款", 16000),
            ("1221:O1", "其他应收款", "其他应付款", 7000), ("2241:O2", "其他应收款", "其他应付款", 2000)]:
        label = key.split(":")[1] + " " + AUX[key][0]
        reclass[label, ACCOUNTS[key[:4]][1:]] = (-D(value), dr, cr, D(value))
    assert rows["4103"][5] == 0 and rows["410415"][5] == D("732331.20")
    roots = [v for k, v in rows.items() if len(k) == 4]
    assert sum(v[3] for v in roots) == sum(v[4] for v in roots) == D("8613664.80")
    for field in (2, 5):
        assert sum(v[field] if v[1] == "借" else -v[field] for v in roots) == 0
    assert {k: v[1] for k, v in letters.items() if v[1] < 0} == {k: v[0] for k, v in reclass.items()}
    return dict(rows=rows, aux=aux, letters=letters, reclass=reclass)


def database(source):
    db = object.__new__(dxn.DxnLedgerDB)
    db.data = source
    db.tables = (*dxn._TABLES, *dxn._AUXILIARY_TABLES, dxn._JOURNAL_TABLE)
    db.connection = MagicMock()
    balances, configs, auxiliary, journal = [], [], [], []
    movements = defaultdict(lambda: [D(0), D(0), D(0)])
    numbers = defaultdict(int)
    for month, memo, dr, cr, value in vouchers():
        numbers[month] += 1
        number = numbers[month]
        day = min((number-1)//3 + 1, monthrange(2025, month)[1])
        for side, key in enumerate((dr, cr)):
            code = key.split(":")[0]
            journal.append(dict(kjmonth=month, jzsj=f"2025-{month:02d}-{day:02d}", pzzl="记", pzbh=number,
                                bh=side+1, sm=memo, kmbh=code, jffse=value if side == 0 else 0,
                                dffse=value if side else 0, dfkmmc=ACCOUNTS[(cr, dr)[side].split(":")[0]][1:]))
            for target in {key, *(code[:n] for n in range(4, len(code)+1, 2))}:
                movement = movements[month, target]
                movement[side] += value
                if memo != "结转损益":
                    movement[2] += value if side == 0 else -value
    for key in [*ACCOUNTS, *AUX]:
        code, _, party = key.partition(":")
        side, name = ACCOUNTS[code][0], ACCOUNTS[code][1:]
        sign = 1 if side == "借" else -1
        opening = sum((D(v) for k, v in OPEN.items() if k.startswith(key)), D(0))
        if party:
            label, kind = AUX[key]
            config = dict(kmbh=code, hsxmlxbh=kind, hsxmlxmc=kind, xz="1")
            if config not in configs:
                configs.append(config)
        for month in range(1, 13):
            d, c, movement = movements[month, key]
            closing = opening + sign * (d-c)
            row = dict(kjmonth=month, kmbh=code, kmmc=name, jdfx=side, kmjc=len(code)//2-1,
                       qcs=opening, qms=closing, jffse=d, dffse=c, fse=sign*movement)
            if party:
                auxiliary.append(dict(row, hsxmlxbh=kind, hsxmlxmc=kind, hsxmjc=1, hsxmsfmx="1",
                                      hsxmbh=party, hsxmmc=label))
            else:
                balances.append(row)
            opening = closing
    cursor = db.connection.cursor.return_value.__enter__.return_value
    cursor.fetchall.side_effect = [balances, [], [], configs, auxiliary, journal[::-1]]
    return db
