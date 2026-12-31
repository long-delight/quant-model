"""多因子打分：截面标准化、可配置权重、分池排名与风险标记。

口径（首版，已与用户确认按默认）：
- 解释变量为「未来 5/10/20 个交易日相对沪深300 超额为正的比例」——历史胜率回测模块
  在下一阶段实现；本模块只输出当期打分与风险标记，不构成买卖建议。
- 权重：默认等权（config/factor_weights.json 可逐因子调整，支持为 0 暂时关闭）。
- 缺失：可用因子权重覆盖率 ≥ 60% 且至少 8 个因子才输出综合分，否则不参与排名。
- 排名分别在三类池内进行：main（主板）、chinext（创业板参考）、etf（宽基/行业主题/跨境）。
- 风险标记：MA5 压制 > 5 天（模板中“>5 天回避”）、一手金额超过账户 40%（默认 5 万元账户）。
"""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime
from typing import Callable

import numpy as np
import pandas as pd

from .config import (
    DEFAULT_CAPITAL,
    LOT_SIZE,
    MAX_LOT_PCT_OF_CAPITAL,
    MIN_FACTOR_WEIGHT_COVERAGE,
    MIN_LISTED_TRADING_DAYS,
    RISK_MA5_PRESSURE_DAYS,
    load_weights,
)
from .factors import REGISTRY, compute_factors, factor_metadata, get_factors
from .factors.library import PLANNED_FACTORS  # noqa: F401  (供上层导出)
from .data import store
from .timeutil import now_str

Progress = Callable[[str], None]


def _noop(msg: str) -> None:
    return None


def resolve_weights(factors=None, weights_path=None) -> tuple[dict[str, float], list[dict]]:
    """返回 (按因子键的权重, 标准化后的权重表)。可按因子集/权重文件覆盖（v2 复核用）。"""
    cfg = load_weights(weights_path)
    rows = []
    total = 0.0
    for f in (factors if factors is not None else get_factors()):
        w = float(cfg.get(f.key, 1.0))
        if w < 0:
            w = 0.0
        rows.append({"key": f.key, "weight": w})
        total += w
    if total <= 0:
        # 全部被关闭时退回等权，避免无法打分
        for r in rows:
            r["weight"] = 1.0
        total = float(len(rows)) or 1.0
    for r in rows:
        r["weight_norm"] = round(r["weight"] / total, 6)
    return {r["key"]: r["weight"] for r in rows}, rows


def _percentile_scores(raw: pd.DataFrame, directions: dict[str, int]) -> pd.DataFrame:
    """按列做截面百分位打分（0~100）；方向为 -1 的因子反向。"""
    out = pd.DataFrame(index=raw.index, columns=raw.columns, dtype=float)
    for col in raw.columns:
        s = raw[col]
        if s.notna().sum() == 0:
            continue
        pct = s.rank(pct=True, method="average") * 100.0
        if directions.get(col, 1) < 0:
            pct = 100.0 - pct
        out[col] = pct
    return out


def run_scoring(
    conn: sqlite3.Connection,
    trade_date: str | None = None,
    *,
    progress: Progress = _noop,
) -> dict:
    started = time.time()
    trade_date = trade_date or store.get_meta(conn, "latest_trade_date") or store.max_bar_date(conn)
    if not trade_date:
        raise RuntimeError("daily_bars 为空，请先执行数据更新")

    progress(f"[scoring] 交易日 {trade_date}，载入证券与日线窗口 ...")
    sec = store.load_securities(conn)
    bars = store.load_bars_window(conn, trade_date, n_dates=200)  # v0.16：最长因子窗口 120 + 缓冲，覆盖全部 24 因子
    if bars.empty:
        raise RuntimeError("窗口内日线为空")

    # 候选池：入池、当日有交易、上市交易日数量达标
    cand = sec[
        (sec["in_pool"] == 1)
        & (sec["latest_trade_date"] == trade_date)
        & (sec["listed_bars"] >= MIN_LISTED_TRADING_DAYS)
    ].copy()
    cand["pool"] = np.where(cand["sec_type"] == "etf", "etf", cand["board"])
    cand = cand[cand["pool"].isin(["main", "chinext", "etf"])].copy()
    if cand.empty:
        raise RuntimeError("没有可打分的标的")
    progress(f"          候选标的 {len(cand)} 只（主板/创业板/ETF），计算因子 ...")

    factor_keys = [f.key for f in get_factors()]
    bars = bars[bars["code"].isin(set(cand["code"]))].sort_values(["code", "trade_date"])
    # v0.17：涨停阈值列（创业板 20%，其余按 10% 近似）+ 导入数据附加列（资金流/龙虎榜/融资/财务PIT/概念）
    pool_map = dict(zip(cand["code"], cand["pool"]))
    bars["limit_pct"] = [0.20 if pool_map.get(str(c)) == "chinext" else 0.10 for c in bars["code"]]
    from .imports import attach_imported_columns

    try:
        imp_added = attach_imported_columns(conn, bars, cand["code"].tolist(), trade_date)
    except Exception:  # noqa: BLE001 - 导入数据异常不应中断打分
        imp_added = []
    factor_rows: dict[str, dict[str, float | None]] = {}
    compute_errors = 0
    for code, g in bars.groupby("code", sort=False):
        if len(g) < 62:
            continue
        try:
            vals = compute_factors(g)
        except Exception:  # noqa: BLE001
            compute_errors += 1
            continue
        # 至少留一个有效值才纳入
        if any(v is not None for v in vals.values()):
            factor_rows[code] = vals

    raw = pd.DataFrame.from_dict(factor_rows, orient="index")
    for k in factor_keys:
        if k not in raw.columns:
            raw[k] = np.nan
    raw = raw[factor_keys].apply(pd.to_numeric, errors="coerce")
    raw = raw.reindex(cand["code"].tolist())

    directions = {f.key: f.direction for f in get_factors()}
    weights, weight_rows = resolve_weights()
    pos = {k: w for k, w in weights.items() if w > 0}
    # v0.17：导入数据缺失的因子自动降级——截面上完全无值的因子不计入权重分母
    active_pos = {k: w for k, w in pos.items() if k in raw.columns and bool(raw[k].notna().any())}
    if not active_pos:
        active_pos = pos
    pos = active_pos
    total_w = sum(pos.values()) or 1.0

    # 按「股票池（主板+创业板合并）/ ETF 池」分别做截面标准化，保证口径可比
    cand = cand.set_index("code", drop=False)
    scores = pd.DataFrame(index=raw.index, columns=factor_keys, dtype=float)
    stock_mask = cand["pool"].isin(["main", "chinext"])
    etf_mask = cand["pool"] == "etf"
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
    n_avail = n_avail.where(avail_weight > 0, 0)

    min_avail_factor_count = min(8, max(1, len(pos)))
    ok = (
        composite.notna()
        & (coverage >= MIN_FACTOR_WEIGHT_COVERAGE)
        & (n_avail >= min_avail_factor_count)
    )

    # 汇总每只标的
    lot_threshold = DEFAULT_CAPITAL * MAX_LOT_PCT_OF_CAPITAL
    records = []
    for code, row in cand.iterrows():
        if code not in composite.index or not bool(ok.get(code, False)):
            continue
        flags: list[str] = []
        ma5_days = raw.at[code, "ma5_pressure_days"] if "ma5_pressure_days" in raw.columns else np.nan
        if pd.notna(ma5_days) and float(ma5_days) > RISK_MA5_PRESSURE_DAYS:
            flags.append("ma5_pressure_gt5")
        close = row.get("latest_close")
        if pd.notna(close) and float(close) * LOT_SIZE > lot_threshold:
            flags.append("lot_over_40pct")
        eligible = 1 if not flags else 0
        records.append(
            {
                "code": code,
                "name": row["name"],
                "pool": row["pool"],
                "board": row["board"],
                "etf_category": row["etf_category"] if pd.notna(row["etf_category"]) else None,
                "close": float(close) if pd.notna(close) else None,
                "pct_chg": float(row["pct_chg"]) if pd.notna(row["pct_chg"]) else None,
                "amount": float(row["amount"]) if pd.notna(row["amount"]) else None,
                "turnover": float(row["turnover"]) if pd.notna(row["turnover"]) else None,
                "listed_bars": int(row["listed_bars"]),
                "composite": float(composite.at[code]),
                "n_factors": int(n_avail.at[code]),
                "weight_coverage": round(float(coverage.at[code]), 4),
                "flags": ",".join(flags),
                "eligible": eligible,
            }
        )

    scores_df = pd.DataFrame(records)
    if scores_df.empty:
        raise RuntimeError("所有标的均未达到打分条件")
    # 分池排名
    scores_df["rank"] = 0
    for pool, idx in scores_df.groupby("pool").groups.items():
        part = scores_df.loc[idx].sort_values(["composite", "code"], ascending=[False, True])
        ranks = np.arange(1, len(part) + 1)
        scores_df.loc[part.index, "rank"] = ranks
    scores_df["rank"] = scores_df["rank"].astype(int)

    # 写入 SQLite（覆盖当日）
    progress(f"          写入打分结果：{len(scores_df)} 只 ...")
    conn.execute("DELETE FROM scores WHERE trade_date=?", (trade_date,))
    conn.execute("DELETE FROM factor_values WHERE trade_date=?", (trade_date,))
    conn.executemany(
        "INSERT INTO scores(trade_date, code, pool, composite, rank, n_factors, weight_coverage, flags, eligible) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        [
            (
                trade_date,
                r.code,
                r.pool,
                r.composite,
                r.rank,
                r.n_factors,
                r.weight_coverage,
                r.flags,
                r.eligible,
            )
            for r in scores_df.itertuples(index=False)
        ],
    )
    fv_rows = []
    scored_codes = set(scores_df["code"])
    for code in scored_codes:
        for k in factor_keys:
            rv = raw.at[code, k] if k in raw.columns else np.nan
            sv = scores.at[code, k] if k in scores.columns else np.nan
            if pd.isna(rv) and pd.isna(sv):
                continue
            fv_rows.append(
                (
                    trade_date,
                    code,
                    k,
                    None if pd.isna(rv) else float(rv),
                    None if pd.isna(sv) else float(sv),
                )
            )
    conn.executemany(
        "INSERT OR REPLACE INTO factor_values(trade_date, code, factor, raw, score) VALUES (?,?,?,?,?)",
        fv_rows,
    )
    conn.commit()

    counts = scores_df.groupby("pool").agg(total=("code", "size"), eligible=("eligible", "sum"))
    summary = {
        "trade_date": trade_date,
        "computed_at": now_str(),
        "candidate_count": int(len(cand)),
        "scored_count": int(len(scores_df)),
        "factor_count": int(len(factor_keys)),
        "weights": weight_rows,
        "min_coverage": MIN_FACTOR_WEIGHT_COVERAGE,
        "min_factors_required": min_avail_factor_count,
        "capital": DEFAULT_CAPITAL,
        "lot_size": LOT_SIZE,
        "max_lot_pct_of_capital": MAX_LOT_PCT_OF_CAPITAL,
        "risk_ma5_pressure_days": RISK_MA5_PRESSURE_DAYS,
        "pool_counts": {
            str(pool): {"scored": int(row["total"]), "eligible": int(row["eligible"] or 0)}
            for pool, row in counts.iterrows()
        },
        "compute_errors": compute_errors,
        "imported_columns": imp_added,
        "active_factor_count": len(pos),
        "elapsed_sec": round(time.time() - started, 1),
        "factor_metadata": factor_metadata(),
        "planned_factors": PLANNED_FACTORS,
    }
    store.set_meta(conn, "scoring_summary", summary)
    store.set_meta(conn, "scoring_trade_date", trade_date)
    conn.commit()
    progress(
        f"[scoring] 完成：{len(scores_df)} 只参与打分，异常 {compute_errors} 只，"
        f"耗时 {summary['elapsed_sec']}s"
    )
    return summary
