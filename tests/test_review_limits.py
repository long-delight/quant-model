"""涨停/跌停阈值与筛选口径单测（quantlab.review）。

覆盖：主板 9.8% / 创业板 19.8% / ST 4.8% / 创业板 ST 19.8% 阈值；
9.7% 不误判、次新（listed_bars<15）剔除、N/C 开头新股剔除、ST/非入池剔除；
连板天数按相邻收盘涨幅回看；复盘生成时间为北京时间。
"""
from __future__ import annotations

import datetime as dt
import sqlite3

import pytest

from quantlab import review, timeutil
from quantlab.data import store

TRADE = "2026-12-29"


def _db(tmp_path):
    conn = store.connect(tmp_path / "review.db")
    store.init_db(conn)
    return conn


def _add(
    conn: sqlite3.Connection,
    code: str,
    name: str,
    board: str,
    pct: float,
    *,
    listed: int = 100,
    in_pool: int = 1,
    close: float = 10.0,
    prev: float = 9.0,
    bars: list[tuple[str, float]] | None = None,
) -> None:
    conn.execute(
        "INSERT INTO securities(code,symbol,name,sec_type,board,etf_category,is_st,in_pool,listed_bars,"
        "latest_trade_date,latest_close,prev_close,pct_chg,volume,amount,turnover,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            code, "s" + code, name, "stock", board, None,
            1 if "ST" in name.upper() else 0, in_pool, listed,
            TRADE, close, prev, pct, 1000.0, 1e8, 0.01, "2026-12-29 20:00:00",
        ),
    )
    conn.execute(
        "INSERT OR REPLACE INTO daily_bars(code,trade_date,open,high,low,close,volume,amount,turnover) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (code, TRADE, prev, close, prev, close, 1000.0, 1e8, 0.01),
    )
    for d, c in bars or []:
        conn.execute(
            "INSERT OR REPLACE INTO daily_bars(code,trade_date,open,high,low,close,volume,amount,turnover) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (code, d, c, c, c, c, 1000.0, 1e8, 0.01),
        )


def _make_review(conn):
    conn.commit()
    return review.build_market_review(conn, TRADE)


@pytest.mark.parametrize(
    ("board", "name", "expected"),
    [
        ("main", "正常股份", 9.8),
        ("chinext", "创业股份", 19.8),
        ("main", "*ST测试", 4.8),
        ("chinext", "*ST创业", 19.8),
    ],
)
def test_limit_pct_by_board_and_st(board, name, expected):
    assert review._limit_pct(board, name) == expected


def test_limit_up_down_filters_and_thresholds(tmp_path):
    conn = _db(tmp_path)
    try:
        _add(conn, "600001", "正常A", "main", 10.0)          # 主板涨停
        _add(conn, "600002", "不足B", "main", 9.7)           # 低于 9.8 阈值，不算涨停
        _add(conn, "600003", "次新C", "main", 10.0, listed=10)  # listed<15 剔除
        _add(conn, "600004", "N新股", "main", 10.0)          # N 开头新股剔除
        _add(conn, "600005", "C新股", "main", 10.0)          # C 开头新股剔除
        _add(conn, "300001", "创业D", "chinext", 20.0)       # 创业板涨停
        _add(conn, "300002", "创业E", "chinext", 10.0)       # 创业板 10% 不算涨停（阈值 19.8）
        _add(conn, "600006", "跌停F", "main", -10.0)          # 主板跌停
        _add(conn, "600007", "跌停不足G", "main", -9.7)       # 未到 -9.8
        _add(conn, "300003", "创业跌停H", "chinext", -20.0)   # 创业板跌停
        _add(conn, "600008", "ST剔除I", "main", 5.0, in_pool=0)  # 非入池（ST 已剔除）不参与
        _add(conn, "600009", "涨停ST", "main", 4.9, in_pool=0)   # ST 不入池
        r = _make_review(conn)

        assert r["limit_up_count"] == 2, r["limit_up_ladder"]
        ups = {x["code"] for x in r["limit_up_ladder"]}
        assert ups == {"600001", "300001"}
        assert r["limit_down_count"] == 2
        downs = {x["code"] for x in r["limit_down"]}
        assert downs == {"600006", "300003"}
        assert r["breadth"]["total"] == 10  # 入池主板+创业（不含 in_pool=0 的两只）
        # 生成时间为北京时间（UTC+8）
        stamp = dt.datetime.strptime(r["generated_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timeutil.BJ_TZ)
        assert abs((timeutil.now_bj() - stamp).total_seconds()) < 120
    finally:
        conn.close()


def test_limit_up_streak_counts_consecutive_days(tmp_path):
    conn = _db(tmp_path)
    try:
        # 10.0 → 11.0 (+10%) → 12.1 (+10%)：当日涨停且回看连板=2
        _add(
            conn, "600010", "连板A", "main", 10.0, close=12.1, prev=11.0,
            bars=[("2026-12-25", 10.0), ("2026-12-28", 11.0)],
        )
        # 非连续：12-25 +10%，12-28 +5%，12-29 +10% → 连板=1
        _add(
            conn, "600011", "断板B", "main", 10.0, close=12.1, prev=11.0,
            bars=[("2026-12-25", 10.0), ("2026-12-28", 11.0)],
        )
        # 修正 600011：12-28 收盘 10.5 只涨 5%，12-29 从 10.5 → 11.55 (+10%)，仅 1 板
        conn.execute(
            "UPDATE daily_bars SET close=10.5 WHERE code='600011' AND trade_date='2026-12-28'"
        )
        conn.execute(
            "UPDATE daily_bars SET close=11.55 WHERE code='600011' AND trade_date=?", (TRADE,)
        )
        conn.execute(
            "UPDATE securities SET latest_close=11.55, prev_close=10.5 WHERE code='600011'"
        )
        r = _make_review(conn)
        ladder = {x["code"]: x for x in r["limit_up_ladder"]}
        assert ladder["600010"]["streak"] == 2
        assert ladder["600011"]["streak"] == 1
        assert r["max_streak"] == 2
    finally:
        conn.close()
