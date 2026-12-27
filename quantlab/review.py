"""市场广度、涨停/连板梯队（估算）与每日复盘数据。

说明：
- 首版未接入付费/易限流的东方财富概念板块、资金流接口，板块资金流/轮动强度
  在 `sectors` 字段中明确标记为未接入，由前端展示占位与后续接入计划。
- 涨停/连板为按涨跌幅阈值估算（qfq 相邻收盘计算），不等同于交易所官方涨跌停数据；
  在页面与导出中均标注“估算”。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime

from .data import store


def _limit_pct(board: str, name: str) -> float:
    """近似涨跌停阈值（百分比）。"""
    is_st = "ST" in str(name).upper()
    if is_st:
        return 4.8 if board == "main" else 19.8
    if board == "chinext":
        return 19.8
    return 9.8


def build_market_review(conn: sqlite3.Connection, trade_date: str | None = None) -> dict:
    trade_date = trade_date or store.get_meta(conn, "latest_trade_date") or store.max_bar_date(conn)
    if not trade_date:
        return {"date": None, "available": False, "reason": "无行情数据"}

    secs = store.load_securities(conn)
    stock = secs[(secs["sec_type"] == "stock") & (secs["latest_trade_date"] == trade_date)].copy()
    stock["pct_chg"] = stock["pct_chg"].astype(float)
    active = stock[stock["pct_chg"].notna()].copy()

    # 剔除 ST 后作为市场广度口径（与选股池一致）；ST 仍保留在全量统计说明里
    pool = active[active["in_pool"] == 1].copy() if "in_pool" in active.columns else active
    # 更强过滤：仅主板+创业板入池
    pool = pool[pool["board"].isin(["main", "chinext"])]

    def _breadth(df) -> dict:
        n = int(len(df))
        up = int((df["pct_chg"] > 0).sum())
        down = int((df["pct_chg"] < 0).sum())
        flat = n - up - down
        return {
            "total": n,
            "up": up,
            "down": down,
            "flat": flat,
            "up_ratio": round(up / n, 4) if n else None,
            "median_pct": round(float(df["pct_chg"].median()), 3) if n else None,
        }

    breadth = _breadth(pool)
    by_board = {
        "main": _breadth(pool[pool["board"] == "main"]),
        "chinext": _breadth(pool[pool["board"] == "chinext"]),
    }

    amount_row = conn.execute(
        "SELECT SUM(b.amount) AS amt, COUNT(*) AS n FROM daily_bars b "
        "JOIN securities s ON s.code=b.code "
        "WHERE b.trade_date=? AND s.sec_type='stock' AND s.in_pool=1",
        (trade_date,),
    ).fetchone()
    amount_total = float(amount_row["amt"] or 0.0)

    # 涨停 / 跌停（估算；剔新股/次新与 ETF）
    def _flag_limit(row, kind: str) -> bool:
        if row["board"] not in ("main", "chinext"):
            return False
        name = str(row["name"])
        if name.startswith(("N", "C")):
            return False
        if int(row["listed_bars"] or 0) < 15:
            return False
        p = float(row["pct_chg"])
        lim = _limit_pct(row["board"], name)
        return p >= lim if kind == "up" else p <= -lim

    lim_up = pool[pool.apply(lambda r: _flag_limit(r, "up"), axis=1)].copy() if len(pool) else pool
    lim_down = pool[pool.apply(lambda r: _flag_limit(r, "down"), axis=1)].copy() if len(pool) else pool

    # 连板数估算：读取涨停股的近 15 根日线，按同样阈值回看连续涨停天数
    ladder = []
    if len(lim_up):
        codes = lim_up["code"].tolist()
        placeholders = ",".join(["?"] * len(codes))
        hist = conn.execute(
            f"SELECT code, trade_date, close FROM daily_bars WHERE code IN ({placeholders}) "
            "AND trade_date<=? ORDER BY code, trade_date",
            (*codes, trade_date),
        ).fetchall()
        bars_by: dict[str, list[tuple]] = {}
        for r in hist:
            bars_by.setdefault(r["code"], []).append((r["trade_date"], float(r["close"])))
        for row in lim_up.itertuples(index=False):
            lim = _limit_pct(row.board, row.name)
            seq = bars_by.get(row.code, [])[-15:]
            streak = 0
            for i in range(len(seq) - 1, 0, -1):
                prev_c, cur_c = seq[i - 1][1], seq[i][1]
                if prev_c > 0 and (cur_c / prev_c - 1.0) * 100.0 >= lim - 0.3:
                    streak += 1
                else:
                    break
            if len(seq) >= 1 and streak == 0:
                streak = 1
            ladder.append(
                {
                    "code": row.code,
                    "name": row.name,
                    "board": row.board,
                    "close": round(float(row.latest_close), 2) if row.latest_close is not None else None,
                    "pct_chg": round(float(row.pct_chg), 2),
                    "streak": int(streak),
                    "amount": round(float(row.amount or 0) / 1e8, 2),
                    "turnover": round(float(row.turnover or 0) * 100, 2) if row.turnover is not None else None,
                }
            )
    ladder.sort(key=lambda x: (-x["streak"], -x["pct_chg"]))

    lim_down_list = [
        {
            "code": r.code,
            "name": r.name,
            "board": r.board,
            "close": round(float(r.latest_close), 2) if r.latest_close is not None else None,
            "pct_chg": round(float(r.pct_chg), 2),
        }
        for r in lim_down.itertuples(index=False)
    ]
    lim_down_list.sort(key=lambda x: x["pct_chg"])

    # 涨停斜率/情绪简单读数
    max_streak = max([x["streak"] for x in ladder], default=0)

    # 概念板块：资金流 / 涨跌幅排名 / 轮动强度（同花顺主源，东财降级）
    try:
        from . import concepts

        sectors = concepts.build_sector_review(conn, trade_date)
    except Exception as exc:  # noqa: BLE001
        sectors = {
            "available": False,
            "date": trade_date,
            "reason": f"概念板块复盘生成失败：{type(exc).__name__}: {exc}",
        }

    return {
        "date": trade_date,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "available": True,
        "breadth": breadth,
        "by_board": by_board,
        "limit_up_count": int(len(lim_up)),
        "limit_down_count": int(len(lim_down)),
        "max_streak": int(max_streak),
        "amount_total_yi": round(amount_total / 1e8, 1),
        "limit_up_ladder": ladder[:60],
        "limit_down": lim_down_list[:40],
        "sectors": sectors,
        "method_notes": [
            "市场广度口径：主板 + 创业板、剔除 ST/退市整理、剔除科创/北交所，按当日涨跌幅统计。",
            "涨停/跌停与连板为按板块/ST 涨跌幅阈值估算，非交易所官方数据；新股/次新已剔除。",
            "概念板块：资金流、5/10/20日涨跌幅排名与轮动强度来自同花顺概念资金流排行（不可用时降级东财）；风格/情绪类板块默认从榜单剔除；详见板块分区口径。",
        ],
    }
