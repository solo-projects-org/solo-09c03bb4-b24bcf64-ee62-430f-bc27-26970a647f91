"""单船交接账纯逻辑测试：重号、成环、缺档、不闭合、分段与汇总。"""

from decimal import Decimal

from app import handover


def R(
    rid,
    *,
    open_no=None,
    close_no=None,
    exists=True,
    closed=True,
    initial=0,
    final=0,
    fuel=0,
    case_id=None,
    name=None,
):
    return handover.VoyageRecord(
        reg_id=rid,
        case_id=case_id if case_id is not None else 1000 + rid,
        name=name or f"V{rid}",
        open_no=open_no,
        close_no=close_no,
        exists=exists,
        closed=closed,
        initial_stock=initial,
        final_stock=final,
        total_consume=fuel,
    )


def _ids(ledger):
    return [[e["id"] for e in s["entries"]] for s in ledger["segments"]]


def test_clean_number_and_stock_links_form_one_segment_with_sum():
    recs = [
        R(1, open_no="H0", close_no="H1", initial=1000, final=900, fuel=400),
        R(2, open_no="H1", close_no="H2", initial=900, final=850, fuel=250),
        R(3, open_no="H2", close_no="H3", initial=850, final=700, fuel=300),
    ]
    led = handover.analyze_ledger(recs)
    assert led["pending"] == []
    assert _ids(led) == [[1, 2, 3]]
    seg = led["segments"][0]
    assert seg["total_consume"] == Decimal("950")
    assert led["grand_total_consume"] == Decimal("950")
    assert led["counted_voyage_count"] == 3
    assert all(link["ok"] for link in seg["links"])


def test_same_number_but_stock_mismatch_splits_with_reason():
    recs = [
        R(1, close_no="H1", initial=100, final=90, fuel=10),
        # 交接号 H1 相同，但下一航次期初是 95，不是 90
        R(2, open_no="H1", close_no="H2", initial=95, final=80, fuel=15),
        R(3, open_no="H2", initial=80, final=70, fuel=5),
    ]
    led = handover.analyze_ledger(recs)
    assert _ids(led) == [[1], [2, 3]]
    assert led["segments"][0]["total_consume"] == Decimal("10")
    assert led["segments"][1]["total_consume"] == Decimal("20")

    chain = led["chains"][0]
    kinds = [b["kind"] for b in chain["blocks"]]
    assert kinds == ["segment", "break", "segment"]
    reason = chain["blocks"][1]["connector"]["reason"]
    assert "实测存量不一致" in reason
    assert "90" in reason and "95" in reason


def test_duplicate_openings_mark_every_involved_voyage_pending():
    recs = [
        R(1, close_no="X", final=10),
        R(2, open_no="X", close_no="Y"),
        R(3, open_no="X", close_no="Z"),  # X 有两个期初
    ]
    led = handover.analyze_ledger(recs)
    pending_ids = {e["id"] for e in led["pending"]}
    # 两个重复期初航次 + 唯一的期末持有航次都“涉及”该号
    assert pending_ids == {1, 2, 3}
    assert all(e["status_code"] == handover.STATUS_PENDING_DUP for e in led["pending"])
    assert led["segments"] == []
    assert led["grand_total_consume"] == 0
    joined = " ".join(m for e in led["pending"] for m in e["issues"])
    assert "多个期初" in joined


def test_duplicate_closings_mark_involved_pending():
    recs = [
        R(1, close_no="X"),
        R(2, close_no="X"),  # X 两个期末
        R(3, open_no="X"),
    ]
    led = handover.analyze_ledger(recs)
    assert {e["id"] for e in led["pending"]} == {1, 2, 3}
    joined = " ".join(m for e in led["pending"] for m in e["issues"])
    assert "多个期末" in joined


def test_cycle_by_numbers_is_pending_but_unrelated_voyage_is_not():
    recs = [
        R(1, open_no="T0", close_no="T1", initial=10, final=0, fuel=7),
        R(2, open_no="A", close_no="B"),
        R(3, open_no="B", close_no="A"),  # 2 <-> 3 成环
    ]
    led = handover.analyze_ledger(recs)
    by_id = led["by_id"]
    assert by_id[2]["cycle"] is True and by_id[3]["cycle"] is True
    assert by_id[1]["cycle"] is False and by_id[1]["pending"] is False
    # 无关航次单独成段并计入油耗
    assert _ids(led) == [[1]]
    assert led["segments"][0]["total_consume"] == Decimal("7")
    assert "成环" in by_id[2]["issues"][-1]


def test_self_loop_is_cycle():
    recs = [R(1, open_no="SAME", close_no="SAME", fuel=9)]
    led = handover.analyze_ledger(recs)
    assert led["by_id"][1]["cycle"] is True
    assert led["segments"] == []


def test_missing_archive_blocks_bridge():
    recs = [
        R(1, close_no="M1", initial=100, final=90, fuel=10),
        R(2, open_no="M1", close_no="M2", exists=False),  # 缺档
        R(3, open_no="M2", initial=60, final=55, fuel=5),
    ]
    led = handover.analyze_ledger(recs)
    assert led["by_id"][2]["missing"] is True
    # 不跨过缺档：1 与 3 绝不合并
    assert _ids(led) == [[1], [3]]
    assert led["segments"][0]["total_consume"] == Decimal("10")
    assert led["segments"][1]["total_consume"] == Decimal("5")

    chain = led["chains"][0]
    barrier = next(b for b in chain["blocks"] if b["kind"] == "barrier")
    assert [e["id"] for e in barrier["entries"]] == [2]
    assert any("缺档" in r for r in barrier["reasons"])


def test_unclosed_voyage_excluded_from_total_and_segment():
    recs = [
        R(1, close_no="U1", initial=100, final=90, fuel=10),
        R(2, open_no="U1", close_no="U2", closed=False, initial=90, final=999, fuel=999),
        R(3, open_no="U2", initial=80, final=70, fuel=5),
    ]
    led = handover.analyze_ledger(recs)
    e2 = led["by_id"][2]
    assert e2["countable"] is False
    assert e2["status_code"] == handover.STATUS_UNCLOSED
    # 不闭合航次把汇总断开，且 999 不计入任何段
    assert _ids(led) == [[1], [3]]
    assert led["grand_total_consume"] == Decimal("15")


def test_blank_numbers_are_not_duplicates_and_stay_singletons():
    recs = [
        R(1, open_no="", close_no=None, fuel=4),
        R(2, open_no=None, close_no="   ", fuel=6),
        R(3, open_no="N1", close_no="N2", initial=1, final=0, fuel=3),
    ]
    led = handover.analyze_ledger(recs)
    assert not any(e["duplicate"] for e in led["entries"])
    # 未填号不判重；闭合航次各自成段（单航次段）
    assert _ids(led) == [[1], [2], [3]]
    assert led["grand_total_consume"] == Decimal("13")
    assert len(led["chains"]) == 3


def test_renumber_changes_segmentation():
    recs = [
        R(1, open_no="H0", close_no="H1", initial=100, final=90, fuel=10),
        R(2, open_no="H1", close_no="H2", initial=90, final=80, fuel=20),
        R(3, open_no="H2", initial=80, final=70, fuel=30),
    ]
    before = handover.analyze_ledger(recs)
    assert _ids(before) == [[1, 2, 3]]

    # 更正 2 的期末号，链条在 2/3 间断开
    recs[1] = R(2, open_no="H1", close_no="HX", initial=90, final=80, fuel=20)
    after = handover.analyze_ledger(recs)
    assert _ids(after) == [[1, 2], [3]]
    assert after["segments"][0]["total_consume"] == Decimal("30")
    assert after["segments"][1]["total_consume"] == Decimal("30")
