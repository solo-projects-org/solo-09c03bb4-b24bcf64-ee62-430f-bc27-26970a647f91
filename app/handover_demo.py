"""单船交接账的一键可试示例：海宁轮连续航次。

刻意覆盖：
- 3 个航次交接号 + 实测存量完全相接（一段，合计 950 L）；
- 交接号相同但实测期初/期末不一致 -> 断段；后两个航次相接（650 L）；
- 两个航次同一“期初号” -> 全部涉及航次待查；
- 两个航次仅凭交接号成环 -> 待查；
- 一组三航次中删除中间核查 -> 缺档、不计油耗、不跨档接续；
- 一个现用账不闭合航次 -> 不计入汇总。

全部可汇总航次的实际总耗油合计为 1,900 L。
"""

from __future__ import annotations

from . import core, storage

MARKER = "【交接账示例】"

# (名称后缀, 期初, 加注, 耗油, 实测期末参数, 舱容, 期初号, 期末号)
# 实测期末参数默认 = 期初 + 加注 - 耗油（闭合）；不闭合示例单独给。
_CLOSED_VOYAGES = [
    ("V2601", 1000, 300, 400, "HO-001", "HO-100"),
    ("V2602", 900, 200, 250, "HO-100", "HO-200"),
    ("V2603", 850, 0, 300, "HO-200", "HO-300"),
    # 同一 HO-300 交接号，但实测期初 600 != 上一段期末 550 -> 存量断口
    ("V2604", 600, 400, 500, "HO-300", "HO-400"),
    ("V2605", 500, 100, 150, "HO-400", "HO-500"),
    # 两个航次共用同一个期初号 DUP-1 -> 多期初，均待查
    ("V2606", 450, 200, 250, "DUP-1", "DUP-2"),
    ("V2607", 420, 180, 160, "DUP-1", "DUP-3"),
    # CY-1 / CY-2 互换 -> 仅凭交接号成环
    ("V2608", 300, 100, 150, "CY-1", "CY-2"),
    ("V2609", 250, 80, 120, "CY-2", "CY-1"),
    # 缺档三连：中间 V2611 建核查、登记后立即删除核查
    ("V2610", 700, 0, 120, "MS-0", "MS-1"),
    ("V2611", 580, 200, 260, "MS-1", "MS-2"),
    ("V2612", 520, 150, 180, "MS-2", "MS-3"),
]

# 现用账不闭合：期初 500，加注 500、耗油 0 -> 班末 1000 超过舱容 800，
# 且实测期末填报 600 与续算 1000 不一致。
_UNCLOSED = ("V2613（现用账不闭合）", 500, 500, 0, 600, 800, "UC-1", "UC-2")


def _one_shift(refuel: int, consume: int) -> list[core.Shift]:
    return [
        core.Shift(
            pos=0,
            current=core.Report(refuel, consume),
            # 示例不涉及换班翻转，备选给相同数字，避免详情页产生歧义
            alternative=core.Report(refuel, consume),
            label="第 1 班",
        )
    ]


def seed_demo() -> dict[str, object]:
    """创建整套示例。已存在示例登记时跳过，返回 {created: bool, ...}。"""
    if storage.handover_demo_exists(MARKER):
        return {"created": False, "reason": "exists"}

    registered: list[tuple[str, int]] = []
    middle_case_id: int | None = None

    for code, initial, refuel, consume, open_no, close_no in _CLOSED_VOYAGES:
        final = initial + refuel - consume
        case_id = storage.create_case(
            name=f"{MARKER}海宁轮 {code}",
            initial_stock=str(initial),
            final_stock=str(final),
            capacity="2000",
            fuel_limit="2000",
            shifts=_one_shift(refuel, consume),
            original_filename="handover-demo",
        )
        storage.create_handover_entry(case_id=case_id, open_no=open_no, close_no=close_no)
        registered.append((code, case_id))
        if code == "V2611":
            middle_case_id = case_id

    code, initial, refuel, consume, final_param, capacity, open_no, close_no = _UNCLOSED
    unclosed_id = storage.create_case(
        name=f"{MARKER}海宁轮 {code}",
        initial_stock=str(initial),
        final_stock=str(final_param),
        capacity=str(capacity),
        fuel_limit="900",
        shifts=_one_shift(refuel, consume),
        original_filename="handover-demo",
    )
    storage.create_handover_entry(case_id=unclosed_id, open_no=open_no, close_no=close_no)

    # 删除中间核查：交接登记必须保留 -> 缺档
    if middle_case_id is not None:
        storage.delete_case(middle_case_id)

    return {
        "created": True,
        "voyage_count": len(_CLOSED_VOYAGES) + 1,
        "missing_case_id": middle_case_id,
    }
