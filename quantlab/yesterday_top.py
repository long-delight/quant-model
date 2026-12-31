# -*- coding: utf-8 -*-
"""昨日排名 Top30 快照（v0.19）。

用于「01 选股打分 · 昨日Top30」分栏：按现行因子权重与打分口径，回溯计算上一交易日的
主板池综合分排名前 N，并附带今日涨跌幅（及今日综合分/排名，若仍在当前打分池中）。

- 只读计算：不写入 scores / factor_values（避免污染当日打分快照）。
- 结果由 web_build 写入 meta.yesterday_top 缓存（按 latest_date 判断是否过期），
  每个新交易日只重算一次。
"""
from __future__ import annotations

import sqlite3
import time
from typing import Callable

import numpy as np
import pandas as pd

from .config import MIN_FACTOR_WEIGHT_COVERAGE, MIN_LISTED_TRADING_DAYS
from .data import store
from .factors import compute_factors, get_factors
from .scoring import _percentile_scores, resolve_weights

Progress = Callable[[str], None]


def _noop(msg: str) -> None:
    return None


def _prev_trade_date(conn: sqlite3.Connection, latest: str) -> str | None:
    row = conn.execute(
        "SELECT trade_date FROM daily_bars WHERE trade_date < ? ORDER BY trade_date DESC LIMIT 1",
        (latest,),
    ).fetchone()
    return row[0] if row else None


def build_yesterday_top(
    conn: sqlite3.Connection,
    top_n: int = 30,
    pool: str = "main",
    progress: Progress = _noop,
) -> dict:
    started = time.time()
    latest = store.get_meta(conn, "latest_trade_date") or store.max_bar_date(conn)
    if not latest:
        return {"available": False, "reason": "daily_bars 为空，无法计算昨日排名"}
    prev = _prev_trade_date(conn, latest)
    if not prev:
        return {"available": False, "reason": "缺少上一交易日日线，无法计算昨日排名"}

    progress(f"[yesterday_top] 回溯计算 {prev} 的主板排名 Top{top_n} ...")
    sec = store.load_securities(conn)
    bars = store.load_bars_window(conn, prev, n_dates=200)
    if bars.empty:
        return {"available": False, "reason": f"{prev} 窗口日线为空"}

    last_per_code = bars.groupby("code")["trade_date"].max()
    traded = set(last_per_code[last_per_code == prev].index)
    cand = sec[
        (sec["in_pool"] == 1)
        & (sec["listed_bars"] >= MIN_LISTED_TRADING_DAYS)
        & (sec["code"].isin(traded))
    ].copy()
    cand["pool"] = np.where(cand["sec_type"] == "etf", "etf", cand["board"])
    cand = cand[cand["pool"].isin(["main", "chinext", "etf"])].copy()
    if cand.empty:
        return {"available": False, "reason": f"{prev} 没有可打分的标的"}

    factor_keys = [f.key for f in get_factors()]
    bars = bars[bars["code"].isin(set(cand["code"]))].sort_values(["code", "trade_date"])
    pool_map = dict(zip(cand["code"], cand["pool"]))
    bars["limit_pct"] = [0.20 if pool_map.get(str(c)) == "chinext" else 0.10 for c in bars["code"]]
    from .imports import attach_imported_columns

    try:
        attach_imported_columns(conn, bars, cand["code"].tolist(), prev)
    except Exception:  # noqa: BLE001 - 导入数据缺失/异常不应中断
        pass

    factor_rows: dict[str, dict[str, float | None]] = {}
    for code, g in bars.groupby("code", sort=False):
        if len(g) < 62:
            continue
        try:
            vals = compute_factors(g)
        except Exception:  # noqa: BLE001
            continue
        if any(v is not None for v in vals.values()):
            factor_rows[code] = vals

    raw = pd.DataFrame.from_dict(factor_rows, orient="index")
    for k in factor_keys:
        if k not in raw.columns:
            raw[k] = np.nan
    raw = raw[factor_keys].apply(pd.to_numeric, errors="coerce").reindex(cand["code"].tolist())

    directions = {f.key: f.direction for f in get_factors()}
    weights, _ = resolve_weights()
    pos = {k: w for k, w in weights.items() if w > 0}
    active = {k: w for k, w in pos.items() if k in raw.columns and bool(raw[k].notna().any())}
    if active:
        pos = active
    total_w = sum(pos.values()) or 1.0

    cand_idx = cand.set_index("code", drop=False)
    scores = pd.DataFrame(index=raw.index, columns=factor_keys, dtype=float)
    stock_mask = cand_idx["pool"].isin(["main", "chinext"])
    etf_mask = cand_idx["pool"] == "etf"
    if stock_mask.any():
        scores.loc[stock_mask] = _percentile_scores(raw.loc[stock_mask], directions)
    if etf_mask.any():
        scores.loc[etf_mask] = _percentile_scores(raw.loc[etf_mask], directions)

    n_avail = raw.notna().sum(axis=1)
    avail_weight = pd.Series(0.0, index=raw.index)
    weighted_sum = pd.Series(0.0, index=raw.index)
    for k, w in pos.items():
        mask = raw[k].notna()
        avail_weight.loc[mask] += w
        weighted_sum.loc[mask] += scores.loc[mask, k] * w
    coverage = avail_weight / total_w
    composite = (weighted_sum / avail_weight.replace(0, np.nan)).round(2)
    min_cnt = min(8, max(1, len(pos)))
    ok = (
        composite.notna()
        & (coverage >= MIN_FACTOR_WEIGHT_COVERAGE)
        & (n_avail.where(avail_weight > 0, 0) >= min_cnt)
    )

    df = pd.DataFrame(
        {"code": cand_idx.index.astype(str), "name": cand_idx["name"].astype(str).values,
         "pool": cand_idx["pool"].astype(str).values}
    )
    df["composite"] = [float(composite.at[c]) if bool(ok.get(c, False)) else np.nan for c in df["code"]]
    df = df.dropna(subset=["composite"]).reset_index(drop=True)
    df["rk"] = 0
    for _p, idx in df.groupby("pool").groups.items():
        part = df.loc[idx].sort_values(["composite", "code"], ascending=[False, True])
        df.loc[part.index, "rk"] = np.arange(1, len(part) + 1)
    df["rk"] = df["rk"].astype(int)

    # 昨日涨跌幅（prev 收盘 vs 前一交易日收盘，窗口内 tail(2)）
    pc_prev: dict[str, float] = {}
    last_close: dict[str, float] = {}
    for code, g in bars.groupby("code", sort=False):
        cl = g["close"].to_numpy(dtype=float)
        if len(cl) >= 1 and np.isfinite(cl[-1]):
            last_close[str(code)] = float(cl[-1])
        if len(cl) >= 2 and np.isfinite(cl[-2]) and cl[-2] > 0 and np.isfinite(cl[-1]):
            pc_prev[str(code)] = (cl[-1] / cl[-2] - 1.0) * 100.0

    # 今日涨跌幅（latest 收盘 / prev 收盘）
    today_close = {
        str(r[0]): float(r[1])
        for r in conn.execute("SELECT code, close FROM daily_bars WHERE trade_date=?", (latest,))
        if r[1] is not None
    }
    today_scores = {}
    for r in conn.execute(
        "SELECT code, composite, rank, eligible FROM scores WHERE trade_date=?", (latest,)
    ):
        today_scores[str(r[0])] = (r[1], r[2], r[3])

    tops = df[df["pool"] == pool].sort_values("rk").head(top_n)
    rows = []
    for r in tops.itertuples(index=False):
        code = r.code
        c_prev = last_close.get(code)
        c_today = today_close.get(code)
        pc_today = None
        if c_prev and c_today is not None and c_prev > 0:
            pc_today = round((c_today / c_prev - 1.0) * 100.0, 2)
        ts = today_scores.get(code)
        rows.append(
            {
                "c": code,
                "n": r.name,
                "rk": int(r.rk),
                "sc": round(float(r.composite), 2),
                "pc_y": round(pc_prev[code], 2) if code in pc_prev else None,
                "pc_t": pc_today,
                "today_rk": int(ts[1]) if ts and ts[1] is not None else None,
                "today_sc": round(float(ts[0]), 2) if ts and ts[0] is not None else None,
                "today_el": int(ts[2]) if ts and ts[2] is not None else None,
            }
        )

    return {
        "available": True,
        "latest_date": latest,
        "prev_date": prev,
        "pool": pool,
        "top_n": top_n,
        "rows": rows,
        "note": (
            f"以现行因子权重与打分口径，回溯计算上一交易日（{prev}）的主板池综合分排名 Top{top_n}；"
            f"今日涨跌幅 = {latest} 收盘 ÷ {prev} 收盘 − 1；今日综合分/排名来自 {latest} 当日打分（若仍入池）。"
            "回溯排名非当时存档，仅作研究参考，不构成投资建议。"
        ),
        "elapsed_sec": round(time.time() - started, 1),
    }
