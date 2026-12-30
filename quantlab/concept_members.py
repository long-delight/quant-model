"""概念板块深度（v0.8）：成分归属、历史轮动序列、板块内梯队与「老龙」追踪。

数据源与口径（全部免费、无需 API Key）：
1. 概念索引：同花顺概念板块名称 + 详情页 code（AKShare stock_board_concept_name_ths，一次请求）。
2. 成分股：同花顺概念详情页「成分股涨跌排行榜」（/gn/detail/code/<code>/page/<n>/，每页 10 只，
   按当日涨跌幅降序）。本项目只取重点概念的前 2 页（20 只/板块），**不是完整成分清单**。
3. 个股历史：本地 SQLite 前复权日线（daily_bars），用于近 5/10/20 日涨幅、涨停估算、
   最大连板估算与「老龙」规则标签。

诚实约束：
- 涨停/连板为按板块阈值的涨跌幅估算，不等同交易所官方涨停池；
- 「老龙」是按规则打的标签（近 20 日曾连续涨停、近 3 日退潮），不是官方或第三方认证；
- 概念快照按交易日累积，快照不足时明确标注无法做历史趋势判断；
- 同花顺概念索引与资金流榜名称口径略有差异，匹配不上的概念跳过并计数。
本模块只做研究与展示，不构成推荐或买卖建议。
"""
from __future__ import annotations

import json
import random
import sqlite3
import time
from datetime import datetime
from typing import Callable

from .data import providers, store
from .timeutil import now_str

Progress = Callable[[str], None]

FOCUS_BOARDS = 12          # 重点概念数量上限（控制请求数与 bundle 体积）
MEMBER_PAGES = 2           # 每个重点概念抓取的详情页页数（10 只/页）
REQUEST_DELAY = 0.7        # 同花顺匿名访问礼貌间隔（秒）
HISTORY_LOOKBACK = 20      # 轮动序列最多保留的快照日数
LADDER_LOOKBACK = 60       # 个股历史窗口（交易日）
TOP_HISTORY_BOARDS = 12    # 轮动序列展示的概念数（按最新轮动排名）

SOURCE_LABEL = "同花顺概念详情页成分股涨跌排行榜（AKShare 索引 + 同花顺首页映射 + 缓存）"
MIN_SUCCESS_BOARD_RATIO = 0.5  # 成功板块 < 重点概念 50% 视为整体失败，不覆盖快照


def _noop(msg: str) -> None:
    return None


def _f(v, nd: int = 2):
    if v is None:
        return None
    try:
        if v != v:  # NaN
            return None
    except (TypeError, ValueError):
        pass
    return round(float(v), nd)


def _limit_pct(board: str | None, name: str | None, code: str) -> float:
    """涨停估算阈值（%）。池内用 securities.board，池外用代码前缀兜底。"""
    n = str(name or "").upper()
    if "ST" in n:
        return 4.8 if board in (None, "main") else 19.8
    if board == "chinext" or code.startswith(("300", "301", "688")):
        return 19.8
    if code.startswith(("8", "4", "9")):
        return 29.8
    return 9.8


def pick_focus_boards(conn: sqlite3.Connection, trade_date: str, max_boards: int = FOCUS_BOARDS) -> list[dict]:
    """从当日概念快照挑重点概念：轮动前 6 + 今日净额前 4 + 今日涨幅前 4 + 5日涨幅前 3，去重。"""
    rows = conn.execute(
        "SELECT name, rotation_rank, rotation_score, pct_1d, ret_5d, net_flow_1d, special "
        "FROM concept_daily WHERE trade_date=?",
        (trade_date,),
    ).fetchall()
    if not rows:
        return []
    theme = [dict(r) for r in rows if not (r["special"] or 0)]
    if len(theme) < 5:
        theme = [dict(r) for r in rows]

    def take(key: str, n: int, reason: str) -> list[tuple[dict, str]]:
        arr = [r for r in theme if r.get(key) is not None]
        arr.sort(key=lambda r: float(r[key]), reverse=True)
        return [(r, reason) for r in arr[:n]]

    picks: list[tuple[dict, str]] = []
    def rank_take(n: int, reason: str) -> list[tuple[dict, str]]:
        arr = [r for r in theme if r.get("rotation_rank") is not None]
        arr.sort(key=lambda r: int(r["rotation_rank"]))
        return [(r, reason) for r in arr[:n]]

    picks += rank_take(6, "轮动前6")
    picks += take("net_flow_1d", 4, "今日净额前4")
    picks += take("pct_1d", 4, "今日涨幅前4")
    picks += take("ret_5d", 3, "5日涨幅前3")

    seen: set[str] = set()
    out: list[dict] = []
    for r, reason in picks:
        name = str(r["name"])
        if name in seen:
            continue
        seen.add(name)
        out.append(
            {
                "n": name,
                "rr": int(r["rotation_rank"]) if r.get("rotation_rank") is not None else None,
                "rot": _f(r.get("rotation_score"), 1),
                "p1": _f(r.get("pct_1d")),
                "nf1": _f(r.get("net_flow_1d")),
                "why": reason,
            }
        )
        if len(out) >= max_boards:
            break
    return out


def _error_kind(exc: Exception) -> str:
    kind = getattr(exc, "kind", None)
    if kind:
        return str(kind)
    if isinstance(exc, TimeoutError) or "Timeout" in type(exc).__name__:
        return "network"
    return "provider"


def _load_code_cache(conn: sqlite3.Connection) -> dict[str, str]:
    raw = store.get_meta(conn, "concept_code_map")
    if not raw:
        return {}
    try:
        obj = json.loads(raw)
    except Exception:  # noqa: BLE001
        return {}
    data = obj.get("map") if isinstance(obj, dict) and isinstance(obj.get("map"), dict) else obj
    if not isinstance(data, dict):
        return {}
    return {
        str(k).strip(): str(v).strip()
        for k, v in data.items()
        if str(k).strip() and str(v).strip()
    }


def _load_summary(conn: sqlite3.Connection) -> dict:
    raw = store.get_meta(conn, "concept_members_summary")
    if not raw:
        return {}
    try:
        obj = json.loads(raw)
    except Exception:  # noqa: BLE001
        return {}
    return obj if isinstance(obj, dict) else {}


def refresh_concept_members(
    conn: sqlite3.Connection,
    trade_date: str | None = None,
    *,
    max_boards: int = FOCUS_BOARDS,
    pages: int = MEMBER_PAGES,
    delay: float = REQUEST_DELAY,
    progress: Progress = _noop,
) -> dict:
    """抓取重点概念成分股并写入 concept_members。失败可降级，不阻断主流程。

    v0.12.3 修复：
    - 解析器不再盲取第一个 tbody（避开「产业链一览」series-table）；
    - 名称映射 = 缓存 + AKShare 索引 + 同花顺首页 #gnSection 并集，支持归一化/括号匹配；
    - 错误分类（index_unmatched / parse_empty / blocked / network / http / provider），
      解析为空不重试，网络/限流指数退避+抖动；单页失败继续尝试下一页；
    - 成功板块低于 50% 不写快照（保留旧数据），并在 summary 记录每板块状态；
    - 每板块请求间加随机抖动，降低固定节拍触发限流的概率。
    """
    started = time.time()
    trade_date = trade_date or store.get_meta(conn, "latest_trade_date") or store.max_bar_date(conn)
    if not trade_date:
        raise RuntimeError("缺少交易日，请先更新行情")
    focus = pick_focus_boards(conn, trade_date, max_boards=max_boards)
    if not focus:
        return {"available": False, "trade_date": trade_date, "reason": "当日无概念板块快照"}

    now = now_str()
    cached = _load_code_cache(conn)
    try:
        code_map, map_meta = providers.fetch_concept_code_map(cached)
    except Exception as exc:  # noqa: BLE001
        msg = f"{type(exc).__name__}: {exc}"
        progress(f"      同花顺概念索引抓取失败：{msg[:120]}（保留已有成分数据）")
        return {
            "available": False, "trade_date": trade_date,
            "reason": "概念索引不可用", "error": msg[:200],
        }
    store.set_meta(conn, "concept_code_map", {
        "updated_at": now, "count": len(code_map), "sources": map_meta, "map": code_map,
    })

    norm_map = {providers.normalize_concept_name(k): str(v) for k, v in code_map.items()}
    rows: list[tuple] = []
    errors: list[dict] = []
    statuses: list[dict] = []
    matched = 0
    for b_i, b in enumerate(focus):
        code = providers.match_concept_code(b["n"], code_map, norm_map)
        st: dict = {
            "board": b["n"], "code": code, "status": "ok",
            "pages_ok": 0, "rows": 0, "errors": [],
        }
        if not code:
            err = {"board": b["n"], "kind": "index_unmatched", "error": "概念索引名称未匹配"}
            errors.append(err)
            st["status"] = "index_unmatched"
            st["errors"].append(err)
            statuses.append(st)
            progress(f"      {b['n']}: 名称未匹配（跳过）")
            continue
        matched += 1
        got = 0
        pages_ok = 0
        empty_pages = 0
        max_pages = max(1, pages)
        for page in range(1, max_pages + 1):
            if b_i or page > 1:
                wait = max(0.0, delay)
                if wait > 0:
                    wait += random.uniform(0.2, 0.5)
                time.sleep(wait)
            try:
                items = providers.fetch_concept_cons_ths(code, page=page)
            except Exception as exc:  # noqa: BLE001
                err = {
                    "board": b["n"], "code": code, "page": page,
                    "kind": _error_kind(exc),
                    "error": f"{type(exc).__name__}: {exc}"[:180],
                }
                errors.append(err)
                st["errors"].append(err)
                # 单页失败继续尝试下一页，不因一页失败放弃整个板块
                continue
            if not items:
                # 页面显示「暂无成份股数据」（通常为超出页数/空板块），不算抓取失败
                empty_pages += 1
                break
            pages_ok += 1
            got += len(items)
            for it in items:
                rows.append(
                    (
                        trade_date, b["n"], code, it["code"], it.get("name"),
                        it.get("rank"), _f(it.get("pct_1d")), _f(it.get("price")),
                        it.get("amount_label"), "ths_concept_detail", now,
                    )
                )
        st["rows"] = got
        st["pages_ok"] = pages_ok
        if got == 0:
            st["status"] = "no_data" if (empty_pages and not st["errors"]) else "failed"
        elif pages_ok < max_pages and not empty_pages:
            st["status"] = "partial"
        else:
            st["status"] = "ok"
        statuses.append(st)
        extra = f"，{st['status']}" if st["status"] != "ok" else ""
        progress(f"      {b['n']}: 成分 {got} 只（成功 {pages_ok}/{max_pages} 页{extra}）")

    if not rows:
        return {
            "available": False, "trade_date": trade_date,
            "reason": "重点概念成分抓取全部失败（保留已有数据）",
            "focus_boards": len(focus), "matched_boards": matched,
            "pages_per_board": pages, "failed_pages": len(errors),
            "errors": errors[:20], "board_statuses": statuses,
            "index_sources": map_meta,
            "elapsed_sec": round(time.time() - started, 1),
        }

    grabbed = sorted({r[1] for r in rows})
    min_boards = max(1, int(len(focus) * MIN_SUCCESS_BOARD_RATIO + 0.999))
    if len(grabbed) < min_boards:
        summary = {
            "trade_date": trade_date,
            "updated_at": now,
            "available": False,
            "source": "ths_concept_detail",
            "source_label": SOURCE_LABEL,
            "focus_boards": len(focus),
            "matched_boards": matched,
            "pages_per_board": pages,
            "board_count": len(grabbed),
            "member_rows": len(rows),
            "unique_codes": len({r[3] for r in rows}),
            "failed_pages": len(errors),
            "failed_boards": [s["board"] for s in statuses if s["status"] != "ok"],
            "errors": errors[:20],
            "board_statuses": statuses,
            "index_sources": map_meta,
            "reason": (
                f"成功板块过少（{len(grabbed)}/{len(focus)}，低于 {int(MIN_SUCCESS_BOARD_RATIO * 100)}%），"
                "保留已有快照"
            ),
            "elapsed_sec": round(time.time() - started, 1),
        }
        store.set_meta(conn, "concept_members_summary", summary)
        conn.commit()
        progress(f"      [降级] {summary['reason']}")
        return summary

    conn.execute("DELETE FROM concept_members WHERE trade_date=?", (trade_date,))
    conn.executemany(
        "INSERT OR REPLACE INTO concept_members "
        "(trade_date, board_name, board_code, code, name, rank_in_board, pct_1d, price, amount_label, source, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        rows,
    )
    conn.commit()
    summary = {
        "trade_date": trade_date,
        "updated_at": now,
        "available": True,
        "source": "ths_concept_detail",
        "source_label": SOURCE_LABEL,
        "focus_boards": len(focus),
        "matched_boards": matched,
        "pages_per_board": pages,
        "board_count": len(grabbed),
        "member_rows": len(rows),
        "unique_codes": len({r[3] for r in rows}),
        "failed_pages": len(errors),
        "failed_boards": [s["board"] for s in statuses if s["status"] != "ok"],
        "errors": errors[:20],
        "board_statuses": statuses,
        "index_sources": map_meta,
        "elapsed_sec": round(time.time() - started, 1),
    }
    store.set_meta(conn, "concept_members_summary", summary)
    conn.commit()
    return summary


def load_members(conn: sqlite3.Connection, trade_date: str) -> list[dict]:
    rows = conn.execute(
        "SELECT board_name, board_code, code, name, rank_in_board, pct_1d, price, amount_label "
        "FROM concept_members WHERE trade_date=? ORDER BY board_name, rank_in_board",
        (trade_date,),
    ).fetchall()
    return [dict(r) for r in rows]


def build_rotation_history(conn: sqlite3.Connection, as_of: str | None = None) -> dict:
    """由 concept_daily 多交易日快照生成概念轮动序列（不虚构历史）。

    as_of 给定时只读取 <= as_of 的快照，避免行情回退上一交易日时把更新日概念混入。
    """
    if as_of:
        rows = conn.execute(
            "SELECT trade_date, name, rotation_rank, rotation_score, pct_1d, ret_5d, net_flow_1d "
            "FROM concept_daily WHERE trade_date<=? ORDER BY trade_date, name",
            (str(as_of),),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT trade_date, name, rotation_rank, rotation_score, pct_1d, ret_5d, net_flow_1d "
            "FROM concept_daily ORDER BY trade_date, name"
        ).fetchall()
    dates = sorted({r["trade_date"] for r in rows})
    if not dates:
        return {"available": False, "n_dates": 0, "dates": [], "series": [], "notes": ["无概念板块快照。"]}
    by_name: dict[str, list[dict]] = {}
    for r in rows:
        by_name.setdefault(r["name"], []).append(dict(r))
    for name in by_name:
        by_name[name].sort(key=lambda x: x["trade_date"])
    window = dates[-HISTORY_LOOKBACK:]
    latest = dates[-1]
    latest_rank = {r["name"]: r["rotation_rank"] for r in rows if r["trade_date"] == latest}
    names = sorted(
        [n for n, v in latest_rank.items() if v is not None],
        key=lambda n: (latest_rank[n] or 99999, n),
    )[:TOP_HISTORY_BOARDS]

    series = []
    for name in names:
        pts = [p for p in by_name.get(name, []) if p["trade_date"] in window]
        streak = 0
        for p in reversed(pts):
            rr = p.get("rotation_rank")
            if rr is not None and int(rr) <= 10:
                streak += 1
            else:
                break
        first, last = pts[0], pts[-1]
        nf = [float(p["net_flow_1d"]) for p in pts if p.get("net_flow_1d") is not None]
        series.append(
            {
                "n": name,
                "rr": int(last["rotation_rank"]) if last.get("rotation_rank") is not None else None,
                "rot": _f(last.get("rotation_score"), 1),
                "points": [
                    {
                        "d": p["trade_date"],
                        "rr": int(p["rotation_rank"]) if p.get("rotation_rank") is not None else None,
                        "rot": _f(p.get("rotation_score"), 1),
                        "p1": _f(p.get("pct_1d")),
                        "nf1": _f(p.get("net_flow_1d")),
                    }
                    for p in pts
                ],
                "n_points": len(pts),
                "streak_top10": streak,
                "rank_delta": (
                    int(first["rotation_rank"]) - int(last["rotation_rank"])
                    if first.get("rotation_rank") is not None and last.get("rotation_rank") is not None
                    else None
                ),
                "flow_sum": _f(sum(nf)) if nf else None,
            }
        )
    notes = [
        f"概念快照按交易日累积：当前库内 {len(dates)} 个快照日（{dates[0]} ~ {latest}），本表最多展示最近 {HISTORY_LOOKBACK} 日。",
        "轮动排名为当日截面排名（1 最强）；rank_delta = 首日排名 − 最新排名，正数表示名次提升。",
        "连续前10天数按展示窗口内快照计算；快照不连续（非每日刷新）时应视作「连续入榜次数」而非自然日。",
    ]
    if len(dates) < 3:
        notes.insert(0, "⚠ 快照不足 3 个交易日：目前只能展示已有快照点，不能据此判断轮动趋势；随每日刷新自动累积。")
    return {
        "available": len(dates) >= 2,
        "n_dates": len(dates),
        "dates": window,
        "latest": latest,
        "series": series,
        "notes": notes,
    }


def _recent_dates(conn: sqlite3.Connection, trade_date: str, n: int) -> list[str]:
    rows = conn.execute(
        "SELECT trade_date FROM benchmark_daily WHERE symbol='sh000300' AND trade_date<=? "
        "ORDER BY trade_date DESC LIMIT ?",
        (trade_date, n),
    ).fetchall()
    if rows:
        return sorted(r["trade_date"] for r in rows)
    rows = conn.execute(
        "SELECT DISTINCT trade_date FROM daily_bars WHERE trade_date<=? ORDER BY trade_date DESC LIMIT ?",
        (trade_date, n),
    ).fetchall()
    return sorted(r["trade_date"] for r in rows)


def build_board_ladders(conn: sqlite3.Connection, trade_date: str, members: list[dict]) -> dict:
    """用本地日线计算板块内梯队与「老龙」规则标签。"""
    if not members:
        return {"available": False, "boards": [], "notes": ["无成分股快照。"]}
    dates = _recent_dates(conn, trade_date, LADDER_LOOKBACK)
    if not dates:
        return {"available": False, "boards": [], "notes": ["本地日线不足，无法计算梯队。"]}
    start = dates[0]
    codes = sorted({m["code"] for m in members})
    ph = ",".join(["?"] * len(codes))
    bars = conn.execute(
        f"SELECT code, trade_date, close, amount FROM daily_bars "
        f"WHERE code IN ({ph}) AND trade_date>=? AND trade_date<=? ORDER BY code, trade_date",
        (*codes, start, trade_date),
    ).fetchall()
    seq_by: dict[str, list[tuple]] = {}
    for r in bars:
        seq_by.setdefault(r["code"], []).append((r["trade_date"], float(r["close"]), float(r["amount"] or 0)))

    sec = {r["code"]: dict(r) for r in conn.execute("SELECT code, name, board FROM securities").fetchall()}
    by_board: dict[str, list[dict]] = {}
    for m in members:
        by_board.setdefault(m["board_name"], []).append(m)

    def metrics(code: str, m: dict) -> dict:
        seq = seq_by.get(code, [])
        closes = [x[1] for x in seq]
        lim = _limit_pct(sec.get(code, {}).get("board"), sec.get(code, {}).get("name") or m.get("name"), code)
        n = len(closes)

        def ret(k: int):
            return (closes[-1] / closes[-1 - k] - 1.0) * 100.0 if n > k and closes[-1 - k] > 0 else None

        pcts = [(closes[i] / closes[i - 1] - 1.0) * 100.0 for i in range(1, n) if closes[i - 1] > 0]
        lim_flags = [p >= lim - 0.3 for p in pcts]
        last20 = lim_flags[-20:]
        streak, best = 0, 0
        for f in last20:
            streak = streak + 1 if f else 0
            best = max(best, streak)
        last_limit = None
        for i, f in enumerate(lim_flags):
            if f:
                last_limit = seq[i + 1][0]
        recent3 = lim_flags[-3:]
        p1 = pcts[-1] if pcts else m.get("pct_1d")
        r20 = ret(20)
        old = bool(sum(last20) >= 2 and best >= 2 and not any(recent3) and (r20 or 0) >= 10.0)
        return {
            "c": code,
            "n": m.get("name") or sec.get(code, {}).get("name") or code,
            "p1": _f(p1),
            "r3": _f(ret(3)),
            "r5": _f(ret(5)),
            "r10": _f(ret(10)),
            "r20": _f(r20),
            "am": _f(seq[-1][2] / 1e8) if seq else None,
            "ld": int(sum(last20)),
            "st": int(best),
            "ll": last_limit,
            "old": old,
            "lu": bool(lim_flags and lim_flags[-1]),
            "rk": m.get("rank_in_board"),
            "bars": n,
        }

    boards = []
    for name, ms in sorted(by_board.items()):
        items = [metrics(m["code"], m) for m in ms]
        r5s = [x["r5"] for x in items if x["r5"] is not None]
        median = sorted(r5s)[len(r5s) // 2] if r5s else 0.0
        for x in items:
            if x["lu"]:
                x["tier"] = "涨停/领涨"
            elif x["r5"] is not None and x["r5"] > 0 and x["r5"] >= median:
                x["tier"] = "强势接力"
            else:
                x["tier"] = "跟随/回踩"
            x.pop("bars", None)
        items.sort(key=lambda x: (x["lu"], x["r5"] if x["r5"] is not None else -1e9), reverse=True)
        old = [x for x in items if x["old"]]
        boards.append(
            {
                "b": name,
                "bc": ms[0].get("board_code"),
                "n": len(items),
                "lu": sum(1 for x in items if x["lu"]),
                "od": len(old),
                "avg": _f(sum(x["p1"] for x in items if x["p1"] is not None) / max(1, sum(1 for x in items if x["p1"] is not None))),
                "ladder": items[:10],
                "old_dragons": old[:5],
            }
        )
    boards.sort(key=lambda x: (-x["lu"], -x["od"], x["b"]))
    notes = [
        "成分来自同花顺概念详情页「成分股涨跌排行榜」前 2 页（每页 10 只，按当日涨跌幅降序），不是完整成分清单；池外个股（如科创板）仅作展示，不参与选股打分。",
        "涨跌幅/近 N 日收益由本地前复权日线计算；涨停与连板为按板块阈值的估算（主板约 9.8%、创业板/科创约 19.8%、ST 约 4.8%，容差 0.3pct），非交易所官方涨停池。",
        "「老龙」为规则标签：近 20 个交易日涨停估算 ≥2 天且最大连板 ≥2，最近 3 日无涨停估算，且近 20 日涨幅 ≥10%；表示曾领涨后退潮，不构成推荐。",
        "梯队分档：当日涨停估算→涨停/领涨；近 5 日涨幅为正且不低于板块中位数→强势接力；其余→跟随/回踩。",
        f"历史窗口：最近 {len(dates)} 个交易日（{start} ~ {trade_date}）；日线不足的个股收益字段为空。",
    ]
    return {"available": True, "boards": boards, "window": {"start": start, "end": trade_date, "n": len(dates)}, "notes": notes}


def build_membership_index(members: list[dict]) -> dict:
    """个股 → 重点概念归属（仅基于已抓取的成分快照）。"""
    index: dict[str, list[dict]] = {}
    names: dict[str, str] = {}
    for m in members:
        c = m["code"]
        names.setdefault(c, m.get("name") or c)
        index.setdefault(c, []).append({"b": m["board_name"], "rk": m.get("rank_in_board"), "p1": _f(m.get("pct_1d"))})
    for c in index:
        index[c].sort(key=lambda x: (x["rk"] if x["rk"] is not None else 9999))
    return {"index": index, "names": names, "count": len(index)}


def build_concept_deep(conn: sqlite3.Connection, trade_date: str | None = None) -> dict:
    # 优先 latest_trade_date（cmd_update 写入的新交易日），其次 scoring_trade_date，最后库内最大日线日。
    # 注意：refresh 里 concept_deep 在 score 之前执行，scoring_trade_date 仍是上一交易日；
    # 若优先取 scoring_trade_date，会把当日刚抓到的成分写成当日快照、报告却按昨日读取（线上 12-28 曾出现 date=12-25）。
    trade_date = (
        trade_date
        or store.get_meta(conn, "latest_trade_date")
        or store.get_meta(conn, "scoring_trade_date")
        or store.max_bar_date(conn)
    )
    if not trade_date:
        return {"available": False, "reason": "无交易日数据"}

    requested_date = str(trade_date)
    summary = _load_summary(conn)
    members = load_members(conn, requested_date)
    used_date = requested_date
    degraded_reason = ""
    summary_bad = (
        bool(summary)
        and summary.get("trade_date") == requested_date
        and summary.get("available") is False
    )
    if (not members) or summary_bad:
        prev_row = conn.execute(
            "SELECT MAX(trade_date) AS d FROM concept_members WHERE trade_date<?",
            (requested_date,),
        ).fetchone()
        prev_date = prev_row["d"] if prev_row and prev_row["d"] else None
        why = summary.get("reason") if summary_bad else "当日无成分快照"
        if prev_date:
            used_date = str(prev_date)
            members = load_members(conn, used_date)
            degraded_reason = (
                f"当日（{requested_date}）概念成分抓取不完整（{why or '无有效快照'}），"
                f"已回退展示最近快照日 {used_date}"
            )
        elif summary_bad:
            members = []
            degraded_reason = (
                f"当日（{requested_date}）概念成分抓取不完整（{summary.get('reason') or '无有效快照'}），"
                "暂无历史快照可回退"
            )

    ladders = build_board_ladders(conn, used_date, members)
    history = build_rotation_history(conn, as_of=used_date)
    membership = build_membership_index(members)
    focus = pick_focus_boards(conn, used_date)
    if not focus and used_date != requested_date:
        focus = pick_focus_boards(conn, requested_date)
    grabbed = sorted({m["board_name"] for m in members})
    # summary 只在其属于当前请求日或展示日时用于覆盖信息，避免展示旧日失败记录
    summ = summary if summary.get("trade_date") in (requested_date, used_date) else {}
    cov_errors = summ.get("errors", []) or []
    board_statuses = summ.get("board_statuses", []) or []
    coverage = {
        "focus_boards": summ.get("focus_boards", len(focus)),
        "matched_boards": summ.get("matched_boards"),
        "grabbed_boards": len(grabbed),
        "captured_boards": summ.get("board_count", len(grabbed)),
        "member_rows": len(members),
        "unique_codes": membership["count"],
        "pages_per_board": summ.get("pages_per_board", MEMBER_PAGES),
        "failed_pages": summ.get("failed_pages", len(cov_errors)),
        "failed_boards": summ.get("failed_boards", []),
        "errors": cov_errors[:12],
        "board_statuses": board_statuses,
        "index_sources": summ.get("index_sources"),
        "updated_at": summ.get("updated_at"),
        "snapshot_date": used_date,
        "degraded": bool(degraded_reason),
    }
    notes = [
        "本区块为 v0.8 概念板块增强：个股→概念归属、概念历史轮动序列、板块内梯队与老龙追踪，全部基于免费数据与本地日线。",
        "同花顺概念索引与资金流榜名称口径略有差异：现用「AKShare 索引 + 同花顺首页映射 + 本地缓存」合并匹配，仍可能有少量概念未匹配并在覆盖信息中计数。",
        "重点概念按当日轮动强度/资金流/涨幅机械选取，不代表推荐；成分与梯队仅为研究参考。",
    ]
    if degraded_reason:
        notes.insert(0, f"⚠ {degraded_reason}")
    report = {
        "available": bool(members),
        "version": "concept-deep-v1",
        "date": used_date,
        "requested_date": requested_date,
        "degraded_reason": degraded_reason,
        "generated_at": now_str(),
        "source_label": SOURCE_LABEL,
        "reason": "" if members else (degraded_reason or "尚无重点概念成分快照：运行 python -m quantlab concept-deep 抓取（失败自动保留旧数据）。"),
        "coverage": coverage,
        "focus_boards": focus,
        "ladders": ladders,
        "membership": membership,
        "rotation_history": history,
        "notes": notes + (history.get("notes") or [])[:1] + (ladders.get("notes") or []),
    }
    store.set_meta(conn, "concept_deep_report", report)
    conn.commit()
    return report
