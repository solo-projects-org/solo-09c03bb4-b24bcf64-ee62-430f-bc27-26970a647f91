"""单船交接账 —— 交接号核对、成环检查、分段与实际油耗汇总（纯逻辑）。

不依赖 Flask / sqlite，便于单测。

规则（与交付说明一致）
----------------------
1. 先按**全部登记**核对交接单号：同一号码若有多个期初或多个期末，
   所有涉及该号码的航次都列为“待查”，不计入汇总。
2. 其余航次若仅凭交接单号（期末号 = 另一航次期初号）即成环，
   环上航次列为“待查”，不计油耗。
3. 只汇总其余“现用账闭合”的航次。
4. 相邻航次只有在交接单号相同 **且** 实测存量相同
   （上一航次实测期末 = 下一航次实测期初）时才接在同一段。
5. 原核查被删除的登记保留为“缺档”：不计油耗，也不跨过它接续。
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Sequence

from .core import format_liters, num_to_json

# 状态码 -> 中文徽章
STATUS_PENDING_DUP = "pending_duplicate"
STATUS_PENDING_CYCLE = "pending_cycle"
STATUS_MISSING = "missing"
STATUS_UNCLOSED = "unclosed"
STATUS_OK = "ok"

STATUS_ZH = {
    STATUS_PENDING_DUP: "待查 · 交接号重复",
    STATUS_PENDING_CYCLE: "待查 · 交接号成环",
    STATUS_MISSING: "缺档 · 原核查已删除",
    STATUS_UNCLOSED: "现用账不闭合 · 不计油耗",
    STATUS_OK: "现用账闭合 · 可汇总",
}


@dataclass(frozen=True)
class VoyageRecord:
    """参与交接账核对的一条登记及其核查实况。"""

    reg_id: int
    case_id: int | None
    name: str
    open_no: str | None
    close_no: str | None
    exists: bool
    closed: bool | None = None
    initial_stock: Decimal | int | str | None = None
    final_stock: Decimal | int | str | None = None
    total_consume: Decimal | int | str | None = None


def normalize_no(value: Any) -> str | None:
    """交接单号去首尾空白；空白视为未填写（None），不参与同号核对。"""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _decimal_or_none(value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _stock_equal(a: dict[str, Any], b: dict[str, Any]) -> bool:
    fa, ib = a["final_stock"], b["initial_stock"]
    if fa is None or ib is None:
        return False
    return Decimal(fa) == Decimal(ib)


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------


def analyze_ledger(records: Sequence[VoyageRecord]) -> dict[str, Any]:
    """对全部交接登记执行核对并给出分段账视图模型（纯数据结构）。"""

    # ---- 装入条目 -------------------------------------------------------
    entries: list[dict[str, Any]] = []
    for r in records:
        initial = _decimal_or_none(r.initial_stock) if r.exists else None
        final = _decimal_or_none(r.final_stock) if r.exists else None
        total = _decimal_or_none(r.total_consume) if r.exists else None
        entries.append(
            {
                "id": r.reg_id,
                "case_id": r.case_id,
                "name": r.name or f"交接登记 #{r.reg_id}",
                "open_no": normalize_no(r.open_no),
                "close_no": normalize_no(r.close_no),
                "exists": bool(r.exists),
                "missing": not r.exists,
                "closed": (bool(r.closed) if r.exists and r.closed is not None else None),
                "initial_stock": initial,
                "final_stock": final,
                "initial_display": format_liters(initial) if initial is not None else "—",
                "final_display": format_liters(final) if final is not None else "—",
                "total_consume": total,
                "total_display": format_liters(total) if total is not None else "—",
                "duplicate": False,
                "cycle": False,
                "pending": False,
                "countable": False,
                "issues": [],
                "status_code": STATUS_OK,
                "status_zh": "",
            }
        )

    by_id = {e["id"]: e for e in entries}

    # ---- 1) 全部登记范围内核对同号多期初 / 多期末 -----------------------
    open_holders: dict[str, list[int]] = {}
    close_holders: dict[str, list[int]] = {}
    for e in entries:
        if e["open_no"]:
            open_holders.setdefault(e["open_no"], []).append(e["id"])
        if e["close_no"]:
            close_holders.setdefault(e["close_no"], []).append(e["id"])

    conflict_notes: dict[str, list[str]] = {}
    for no, ids in open_holders.items():
        if len(ids) > 1:
            conflict_notes.setdefault(no, []).append(
                f"交接号 {no} 有 {len(ids)} 个期初登记（同一号码多个期初），涉及航次均列为待查"
            )
    for no, ids in close_holders.items():
        if len(ids) > 1:
            conflict_notes.setdefault(no, []).append(
                f"交接号 {no} 有 {len(ids)} 个期末登记（同一号码多个期末），涉及航次均列为待查"
            )

    for e in entries:
        touched = {no for no in (e["open_no"], e["close_no"]) if no and no in conflict_notes}
        if touched:
            e["duplicate"] = True
            for no in sorted(touched):
                for note in conflict_notes[no]:
                    if note not in e["issues"]:
                        e["issues"].append(note)

    # ---- 2) 其余航次按交接号建图并查环 ----------------------------------
    alive = [e for e in entries if not e["duplicate"]]
    alive_ids = {e["id"] for e in alive}

    alive_open: dict[str, int] = {}
    for e in alive:
        if e["open_no"]:
            # 重号的全部涉及者已在上一步剔除，因此这里每个号至多一个期初
            alive_open[e["open_no"]] = e["id"]

    succ: dict[int, int] = {}
    for e in alive:
        if e["close_no"] and e["close_no"] in alive_open:
            target = alive_open[e["close_no"]]
            if target in alive_ids:
                succ[e["id"]] = target

    _mark_cycles(entries, by_id, succ)

    # ---- 状态 / 可汇总标记 ---------------------------------------------
    for e in entries:
        e["pending"] = e["duplicate"] or e["cycle"]
        e["countable"] = e["exists"] and not e["pending"] and e["closed"] is True
        if e["duplicate"]:
            code = STATUS_PENDING_DUP
        elif e["cycle"]:
            code = STATUS_PENDING_CYCLE
            if e.get("cycle_note") and e["cycle_note"] not in e["issues"]:
                e["issues"].append(e["cycle_note"])
        elif e["missing"]:
            code = STATUS_MISSING
            e["issues"].append("原核查已删除，交接登记保留为缺档：不计油耗，也不跨过它接续")
        elif e["closed"] is False:
            code = STATUS_UNCLOSED
            e["issues"].append("该航次现用账不闭合，按规则不纳入油耗汇总")
        else:
            code = STATUS_OK
        e["status_code"] = code
        e["status_zh"] = STATUS_ZH[code]

    # ---- 3-5) 成链、核对存量、切分段 ------------------------------------
    chains = _build_chains(entries, by_id, succ)

    segments: list[dict[str, Any]] = []
    for chain in chains:
        chain["blocks"], chain_segments = _build_blocks(chain["nodes"], chain["connectors"])
        segments.extend(chain_segments)

    for idx, seg in enumerate(segments, start=1):
        seg["index"] = idx

    pending = [e for e in entries if e["pending"]]
    pending.sort(key=lambda e: e["id"])

    counted = [e for e in entries if e["countable"]]
    grand_total = sum((e["total_consume"] or Decimal(0)) for e in counted) or Decimal(0)

    return {
        "entries": entries,
        "by_id": by_id,
        "pending": pending,
        "chains": chains,
        "segments": segments,
        "counted_voyage_count": len(counted),
        "counted_reg_ids": [e["id"] for e in counted],
        "grand_total_consume": grand_total,
        "grand_total_display": format_liters(grand_total),
        "has_any": bool(entries),
    }


# ---------------------------------------------------------------------------
# 成环检测
# ---------------------------------------------------------------------------


def _mark_cycles(
    entries: list[dict[str, Any]],
    by_id: dict[int, dict[str, Any]],
    succ: dict[int, int],
) -> None:
    processed: set[int] = set()
    for start_e in entries:
        start = start_e["id"]
        if start in processed:
            continue

        order: list[int] = []
        position: dict[int, int] = {}
        cur: int | None = start
        while cur is not None and cur not in processed and cur not in position:
            position[cur] = len(order)
            order.append(cur)
            cur = succ.get(cur)

        if cur is not None and cur in position:
            cycle_ids = order[position[cur] :]
            labels = [_short_label(by_id[cid]) for cid in cycle_ids]
            chain_text = " → ".join(labels + [labels[0]])
            if len(cycle_ids) == 1:
                cid = cycle_ids[0]
                no = by_id[cid]["open_no"]
                note = f"仅凭交接单号即成环：期初与期末为同一号码 {no}（自身成环），列为待查"
            else:
                note = f"仅凭交接单号即成环：{chain_text}，列为待查"
            for cid in cycle_ids:
                e = by_id[cid]
                e["cycle"] = True
                e["cycle_note"] = note

        processed.update(order)


def _short_label(e: dict[str, Any]) -> str:
    no_part = ""
    if e["open_no"] or e["close_no"]:
        no_part = f"[{e['open_no'] or '?'}→{e['close_no'] or '?'}]"
    return f"#{e['id']}{no_part}"


# ---------------------------------------------------------------------------
# 成链
# ---------------------------------------------------------------------------


def _build_chains(
    entries: list[dict[str, Any]],
    by_id: dict[int, dict[str, Any]],
    succ_full: dict[int, int],
) -> list[dict[str, Any]]:
    non_pending_ids = {e["id"] for e in entries if not e["pending"]}
    chain_succ = {
        a: b for a, b in succ_full.items() if a in non_pending_ids and b in non_pending_ids
    }
    pred: dict[int, int] = {}
    for a, b in chain_succ.items():
        pred[b] = a

    starts = sorted(i for i in non_pending_ids if i not in pred)
    chains: list[dict[str, Any]] = []
    reached: set[int] = set()

    for start in starts:
        nodes: list[dict[str, Any]] = []
        cur: int | None = start
        seen: set[int] = set()
        while cur is not None and cur not in seen:
            seen.add(cur)
            nodes.append(by_id[cur])
            reached.add(cur)
            cur = chain_succ.get(cur)
        chains.append(_make_chain(nodes))

    # 防御性兜底：理论上无遗漏（环已剔除）
    leftover = sorted(non_pending_ids - reached)
    for cid in leftover:
        chains.append(_make_chain([by_id[cid]]))

    chains.sort(key=lambda c: min(e["id"] for e in c["nodes"]))
    for idx, chain in enumerate(chains, start=1):
        chain["index"] = idx
    return chains


def _make_chain(nodes: list[dict[str, Any]]) -> dict[str, Any]:
    connectors = [_link_info(a, b) for a, b in zip(nodes, nodes[1:])]
    return {"nodes": nodes, "connectors": connectors, "blocks": [], "index": 0}


def _link_info(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """相邻节点在图上已是同号衔接；这里判定能否真正接在同一段。"""
    number = a["close_no"]
    base = {
        "from_id": a["id"],
        "to_id": b["id"],
        "number": number,
        "ok": False,
        "code": "stock_mismatch",
        "reason": "",
    }

    if a["missing"] or b["missing"]:
        if b["missing"] and not a["missing"]:
            reason = (
                f"交接号 {number} 虽指向登记 #{b['id']}，但该航次原核查已删除（缺档），不能接续"
            )
        elif a["missing"] and not b["missing"]:
            reason = "上一航次为缺档登记，按规定不跨过缺档与后续航次接续"
        else:
            reason = "相邻航次均为缺档登记，无档可核，不能接续"
        base.update(code="missing", reason=reason)
        return base

    if _stock_equal(a, b):
        base.update(
            ok=True,
            code="connected",
            reason=(
                f"交接号 {number} 相接，实测存量一致："
                f"{a['final_display']} L = {b['initial_display']} L"
            ),
        )
        return base

    base.update(
        code="stock_mismatch",
        reason=(
            f"交接号 {number} 相同，但实测存量不一致："
            f"上一航次期末 {a['final_display']} L ≠ 下一航次期初 {b['initial_display']} L，"
            "在此断开"
        ),
    )
    return base


# ---------------------------------------------------------------------------
# 段 / 阻断块
# ---------------------------------------------------------------------------


def _build_blocks(
    nodes: list[dict[str, Any]], connectors: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """把一条链切成“可汇总段”和段间阻断块，供网页逐段渲染。"""
    n = len(nodes)

    # run_of[k] = 局部段序号（segments 列表下标），不可计入汇总的节点为 None
    run_of: list[int | None] = [None] * n
    segments: list[dict[str, Any]] = []

    for k, e in enumerate(nodes):
        if not e["countable"]:
            continue
        if k > 0 and run_of[k - 1] is not None and connectors[k - 1]["ok"]:
            rid = run_of[k - 1]
            assert rid is not None
            run_of[k] = rid
            segments[rid]["entries"].append(e)
            segments[rid]["indices"].append(k)
        else:
            rid = len(segments)
            run_of[k] = rid
            segments.append({"entries": [e], "indices": [k]})

    finalized: list[dict[str, Any]] = []
    for seg in segments:
        idxs = seg["indices"]
        entries = seg["entries"]
        total = sum((e["total_consume"] or Decimal(0)) for e in entries) or Decimal(0)
        links = [connectors[k - 1] for k in idxs[1:]]
        finalized.append(
            {
                "index": 0,  # 由调用方全局编号
                "entries": entries,
                "links": links,
                "voyage_count": len(entries),
                "total_consume": total,
                "total_display": format_liters(total),
                "first_index": idxs[0],
                "last_index": idxs[-1],
            }
        )

    blocks: list[dict[str, Any]] = []
    k = 0
    while k < n:
        rid = run_of[k]
        if rid is not None:
            seg = finalized[rid]
            # 相邻两个可计入段：唯一可能是存量不一致导致连接失败
            if k > 0 and run_of[k - 1] is not None and run_of[k - 1] != rid:
                blocks.append(
                    {
                        "kind": "break",
                        "connector": connectors[k - 1],
                        "from": nodes[k - 1],
                        "to": nodes[k],
                    }
                )
            blocks.append({"kind": "segment", "segment": seg})
            k = seg["last_index"] + 1
            continue

        # 连续的不可计入节点（缺档 / 不闭合）合成一个阻断块
        start = k
        mids: list[dict[str, Any]] = []
        while k < n and run_of[k] is None:
            mids.append(nodes[k])
            k += 1

        lo = start - 1 if start > 0 else 0
        edge_connectors = connectors[lo:k]
        before = nodes[start - 1] if start > 0 else None
        after = nodes[k] if k < n else None

        reasons: list[str] = []
        if any(m["missing"] for m in mids):
            reasons.append("中间存在缺档航次：不计油耗，且不跨过缺档接续")
        if any((not m["missing"]) and m["closed"] is False for m in mids):
            reasons.append("存在现用账不闭合航次：该航次油耗不计入汇总")
        if any(m["pending"] for m in mids):  # 防御：待查不会进入链
            reasons.append("存在待查航次：不计油耗")

        blocks.append(
            {
                "kind": "barrier",
                "entries": mids,
                "connectors": edge_connectors,
                "before": before,
                "after": after,
                "reasons": reasons,
            }
        )

    return blocks, finalized


# ---------------------------------------------------------------------------
# JSON 序列化
# ---------------------------------------------------------------------------


def to_jsonable(obj: Any) -> Any:
    """把分析结果中的 Decimal 转成 int / 字符串，便于 jsonify。"""
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(v) for v in obj]
    if isinstance(obj, Decimal):
        return num_to_json(obj)
    return obj
