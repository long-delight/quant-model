"""因子复核（v0.4）：方向、定义诊断、更长样本与不同市场状态。

方法（避免用同一段样本自我验证）：
1. 前段（<= review_split_date，默认 2022-12-30）用于判定方向：对每个因子计算周度 5 日 IC 的均值与 t 值；
   t <= -1.96 判为「方向相反」并建议反向；t >= +1.96 判为「保持（显著）」；其余判为「保持（证据不足）」。
2. 后段（> review_split_date，默认 2023-01 起）只用于验证：报告「按前段建议方向」的 IC 与 t 值。
   注意：2023-2026 已被 v0.3 回测使用过，因此后段不是首次盲测；前段才是本次新增的长样本。
3. 年度 IC（2017~2026）与市场状态 IC：市场状态按沪深300 60 日涨跌幅的事前值划分：
   >= +8% 为上行、<= -8% 为下行、其余为震荡（只使用锚点当日及之前的数据）。
4. 定义诊断：原始值饱和率（仅对设计为 0~100 截断的因子）、缺失率、因子间截面秩相关（平均，抽样锚点），
   以及高相关因子对/簇。
5. 候选方向组合对照：用前段判定的建议方向构建「候选方向版」等权组合，只在与当前方向版相同的后段区间上模拟，
   对比年化、超额、最大回撤与成本；结果仅用于评估，不会自动改动现行因子方向或权重。
"""
from __future__ import annotations

import math
import time
from typing import Callable

import numpy as np
import pandas as pd

from .backtest import (
    MarketPanel,
    _round_metrics,
    compute_metrics,
    score_cross_section,
    select_targets,
    simulate_portfolio,
)
from .factors import get_factors
from .timeutil import now_str

Progress = Callable[[str], None]
REGIMES = ("up", "side", "down")
REGIME_LABELS = {"up": "上行", "side": "震荡", "down": "下行"}
# 原始值被设计为 0~100 截断的因子（饱和率仅对这些因子有意义）
BOUNDED_100 = {
    "position",
    "volume",
    "momentum",
    "volatility",
    "bias",
    "oversold",
    "trend",
    "trend_stock",
    "price_volume",
    "lower_shadow",
}


def _noop(msg: str) -> None:
    return None


def _stats(vals: np.ndarray) -> dict:
    v = np.asarray(vals, dtype=float)
    v = v[np.isfinite(v)]
    n = int(len(v))
    if n == 0:
        return {"mean_ic": None, "t_stat": None, "n_periods": 0, "positive_ratio": None}
    mean = float(np.mean(v))
    std = float(np.std(v, ddof=1)) if n > 1 else 0.0
    t = float(mean / std * math.sqrt(n)) if std > 1e-12 else None
    return {
        "mean_ic": round(mean, 4),
        "t_stat": round(t, 2) if t is not None else None,
        "n_periods": n,
        "positive_ratio": round(float(np.mean(v > 0)), 3),
    }


def _fnum(v, digits: int = 4):
    if v is None:
        return None
    f = float(v)
    if not math.isfinite(f):
        return None
    return round(f, digits)


def _regime_series(panel: MarketPanel, cfg) -> list[str | None]:
    """按锚点当日的沪深300 60日涨跌幅划分市场状态（不回看未来）。"""
    T = len(panel.bench_close)
    out: list[str | None] = []
    lookback = 60
    for t in panel.anchor_idx:
        t = int(t)
        if t < lookback:
            out.append(None)
            continue
        prev = float(panel.bench_close[t - lookback])
        cur = float(panel.bench_close[t])
        if prev <= 0:
            out.append(None)
            continue
        r60 = cur / prev - 1.0
        if r60 >= cfg.regime_band:
            out.append("up")
        elif r60 <= -cfg.regime_band:
            out.append("down")
        else:
            out.append("side")
    return out


def _factor_correlation(panel: MarketPanel, keys: list[str], step: int = 2) -> dict:
    """抽样锚点上的因子截面秩相关（股票池）。返回平均相关矩阵与高相关对/簇。"""
    F = len(keys)
    stock_idx = np.flatnonzero(~panel.is_etf)
    acc = np.zeros((F, F), dtype=np.float64)
    cnt = np.zeros((F, F), dtype=np.float64)
    A = panel.raw.shape[0]
    used = 0
    for a in range(0, A, max(1, step)):
        raw = panel.raw[a, stock_idx, :].astype(np.float64, copy=False)
        if len(stock_idx) < 200:
            continue
        df = pd.DataFrame(raw, columns=keys).rank(axis=0, method="average")
        c = df.corr(method="pearson", min_periods=200).to_numpy(dtype=float)
        ok = np.isfinite(c)
        acc[ok] += c[ok]
        cnt[ok] += 1.0
        used += 1
    if used == 0:
        return {"avg_abs_corr": None, "top_pairs": [], "clusters": [], "n_anchors_sampled": 0, "threshold": 0.65}
    avg = np.divide(acc, cnt, out=np.full_like(acc, np.nan), where=cnt > 0)
    pairs = []
    for i in range(F):
        for j in range(i + 1, F):
            v = avg[i, j]
            if np.isfinite(v):
                pairs.append({"a": keys[i], "b": keys[j], "corr": round(float(v), 3)})
    pairs.sort(key=lambda x: -abs(x["corr"]))
    off = [abs(p["corr"]) for p in pairs]
    avg_abs = float(np.mean(off)) if off else None

    threshold = 0.65
    # 简单连通簇：仅用 |corr| >= threshold 的边
    parent = list(range(F))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i in range(F):
        for j in range(i + 1, F):
            if np.isfinite(avg[i, j]) and abs(avg[i, j]) >= threshold:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[ri] = rj
    groups: dict[int, list[str]] = {}
    for i, k in enumerate(keys):
        groups.setdefault(find(i), []).append(k)
    clusters = [g for g in groups.values() if len(g) >= 2]
    clusters.sort(key=lambda g: -len(g))
    return {
        "avg_abs_corr": _fnum(avg_abs, 3),
        "top_pairs": pairs[:10],
        "clusters": clusters,
        "n_anchors_sampled": int(used),
        "threshold": threshold,
        "matrix": [[_fnum(avg[i, j], 2) for j in range(F)] for i in range(F)],
    }


def build_factor_review(
    panel: MarketPanel,
    ic5_all: np.ndarray,
    weights_cfg: dict[str, float],
    comp_eq: np.ndarray,
    elig_eq: np.ndarray,
    cfg,
    *,
    progress: Progress = _noop,
) -> dict:
    started = time.time()
    keys = panel.factor_keys
    labels = {f.key: f.label for f in get_factors(panel.factor_set)}
    dirs = panel.directions.astype(int)
    A, F = ic5_all.shape
    dates = np.array(panel.anchor_dates, dtype=object)
    split = cfg.review_split_date
    first_mask = dates <= split
    second_mask = dates > split
    if not first_mask.any() or not second_mask.any():
        return {"available": False, "reason": f"样本不足以在 {split} 两侧切分（共 {A} 个锚点）"}

    regimes = _regime_series(panel, cfg)
    regime_arr = np.array([r if r is not None else "na" for r in regimes], dtype=object)
    regime_counts = {r: int((regime_arr == r).sum()) for r in REGIMES}
    first_dates = dates[first_mask]
    second_dates = dates[second_mask]
    years = sorted({str(d)[:4] for d in dates})
    year_arr = np.array([str(d)[:4] for d in dates], dtype=object)

    # ---- 定义诊断：饱和度 / 缺失率 ----
    present = np.isfinite(panel.close_[panel.anchor_idx])  # (A, N)
    n_present = int(present.sum())
    diag: dict[str, dict] = {}
    for fi, key in enumerate(keys):
        vals = panel.raw[:, :, fi]
        finite = np.isfinite(vals)
        n_fin = int(finite.sum())
        missing = 1.0 - (n_fin / n_present) if n_present > 0 else None
        sat = None
        bounded = BOUNDED_100 if getattr(panel, "factor_set", "v1") == "v1" else set()
        if key in bounded and n_fin > 0:
            edge = finite & ((vals <= 1e-6) | (vals >= 100.0 - 1e-6))
            sat = float(edge.sum()) / n_fin
        diag[key] = {
            "saturation": _fnum(sat, 4) if sat is not None else None,
            "missing_ratio": _fnum(missing, 4) if missing is not None else None,
        }

    # ---- 逐因子：前段判定、后段验证、年度、市场状态 ----
    factors = []
    suggested_dirs = dirs.copy()
    for fi, key in enumerate(keys):
        series = ic5_all[:, fi].astype(float)
        first_vals = series[first_mask]
        second_vals = series[second_mask]
        st1 = _stats(first_vals)
        st2 = _stats(second_vals)
        t1 = st1["t_stat"]
        cur_dir = int(dirs[fi])
        if t1 is not None and t1 <= -cfg.direction_t_threshold:
            action = "flip"
            action_label = "建议反向"
            suggested_dir = -cur_dir
        elif t1 is not None and t1 >= cfg.direction_t_threshold:
            action = "keep_significant"
            action_label = "保持（前段显著）"
            suggested_dir = cur_dir
        else:
            action = "keep_weak"
            action_label = "保持（前段证据不足）"
            suggested_dir = cur_dir
        suggested_dirs[fi] = suggested_dir
        st_val = _stats(second_vals if suggested_dir == cur_dir else -second_vals)

        by_year = {}
        for y in years:
            m = year_arr == y
            v = series[m]
            v = v[np.isfinite(v)]
            by_year[y] = round(float(np.mean(v)), 4) if len(v) else None
        by_regime = {}
        for r in REGIMES:
            v = series[(regime_arr == r)]
            v = v[np.isfinite(v)]
            by_regime[r] = round(float(np.mean(v)), 4) if len(v) else None

        factors.append(
            {
                "key": key,
                "label": labels.get(key, key),
                "current_direction": cur_dir,
                "suggested_direction": int(suggested_dir),
                "action": action,
                "action_label": action_label,
                "first_period": st1,
                "second_period_current": st2,
                "validation_suggested": st_val,
                "by_year": by_year,
                "by_regime": by_regime,
                "saturation": diag[key]["saturation"],
                "missing_ratio": diag[key]["missing_ratio"],
            }
        )

    # ---- 汇总 ----
    n_flip = sum(1 for f in factors if f["action"] == "flip")
    n_keep_sig = sum(1 for f in factors if f["action"] == "keep_significant")
    n_keep_weak = sum(1 for f in factors if f["action"] == "keep_weak")

    def _mean_factor_metric(field: str, sub: str | None = None):
        vals = []
        for f in factors:
            v = f[field][sub] if sub else f[field]
            if v is not None:
                vals.append(float(v))
        return float(np.mean(vals)) if vals else None

    cur_val_mean = _mean_factor_metric("second_period_current", "mean_ic")
    sug_val_mean = _mean_factor_metric("validation_suggested", "mean_ic")
    first_mean = _mean_factor_metric("first_period", "mean_ic")
    n_cur_pos = sum(1 for f in factors if (f["second_period_current"]["mean_ic"] or 0) > 0)
    n_sug_pos = sum(1 for f in factors if (f["validation_suggested"]["mean_ic"] or 0) > 0)
    flips = [
        {"key": f["key"], "label": f["label"], "from": f["current_direction"], "to": f["suggested_direction"]}
        for f in factors
        if f["action"] == "flip"
    ]

    # ---- 相关性 ----
    progress("[因子复核] 计算因子截面秩相关（抽样锚点）...")
    corr = _factor_correlation(panel, keys)

    # ---- 候选方向组合：只在后段（2023-01 起）验证；在全部调仓相位上分别模拟，避免单一路径偏差 ----
    progress("[因子复核] 用前段判定的建议方向，在后段全部调仓相位上验证等权组合 ...")
    val_ids_all = [i for i in range(A) if dates[i] > split]
    stride = max(1, int(round(cfg.rebalance_days / cfg.anchor_step)))
    candidate: dict = {"available": False}
    if len(val_ids_all) >= stride * 2:
        # 先算好后段每个锚点在「建议方向」下的得分，再按相位取子集
        comp_sug: dict[int, np.ndarray] = {}
        elig_sug: dict[int, np.ndarray] = {}
        for aid in val_ids_all:
            comp_sug[aid], elig_sug[aid] = score_cross_section(
                panel, aid, weights_cfg, cfg, directions=suggested_dirs
            )

        def _pack_one(res) -> dict:
            m = compute_metrics(res["equity"], res["bench"])
            return {
                "metrics": _round_metrics(m),
                "stats": {
                    "rebalances": res["rebalances"],
                    "trades": res["trades"],
                    "costs": _fnum(res["costs"], 2),
                    "turnover": _fnum(res["turnover"], 2),
                    "end_equity": _fnum(float(res["equity"][-1]), 2) if len(res["equity"]) else None,
                },
            }

        phase_rows = []
        for phase in range(stride):
            sched = val_ids_all[phase::stride]
            if len(sched) < 2:
                continue
            tgt_cur = [select_targets(panel, comp_eq[aid], elig_eq[aid], "main", cfg.top_k) for aid in sched]
            res_cur = simulate_portfolio(panel, sched, tgt_cur, "main", cfg)
            tgt_sug = [select_targets(panel, comp_sug[aid], elig_sug[aid], "main", cfg.top_k) for aid in sched]
            res_sug = simulate_portfolio(panel, sched, tgt_sug, "main", cfg)
            phase_rows.append(
                {
                    "phase": int(phase),
                    "start": panel.calendar[int(panel.anchor_idx[sched[0]])],
                    "end": panel.calendar[-1],
                    "n_rebalances": len(sched),
                    "current": _pack_one(res_cur),
                    "suggested": _pack_one(res_sug),
                }
            )

        def _agg(side: str) -> dict:
            ms = [r[side]["metrics"] for r in phase_rows]
            ann = [m.get("annualized_return") for m in ms if m.get("annualized_return") is not None]
            exc = [m.get("excess_annualized_return") for m in ms if m.get("excess_annualized_return") is not None]
            mdd = [m.get("max_drawdown") for m in ms if m.get("max_drawdown") is not None]
            return {
                "mean_annualized_return": _fnum(float(np.mean(ann)), 4) if ann else None,
                "min_annualized_return": _fnum(min(ann), 4) if ann else None,
                "max_annualized_return": _fnum(max(ann), 4) if ann else None,
                "mean_excess": _fnum(float(np.mean(exc)), 4) if exc else None,
                "min_excess": _fnum(min(exc), 4) if exc else None,
                "max_excess": _fnum(max(exc), 4) if exc else None,
                "mean_max_drawdown": _fnum(float(np.mean(mdd)), 4) if mdd else None,
                "positive_phases": int(sum(1 for v in exc if v > 0)),
                "n_phases": len(exc),
            }

        candidate = {
            "available": bool(phase_rows),
            "pool": "main",
            "top_k": cfg.top_k,
            "rebalance_days": cfg.rebalance_days,
            "n_phases": len(phase_rows),
            "n_rebalances_per_phase": int(round(len(val_ids_all) / max(1, stride))),
            "current": _agg("current"),
            "suggested": _agg("suggested"),
            "phases": phase_rows,
            "direction_changes": flips,
            "note": "候选方向只由前段（≤2022-12-30）IC 判定，后段（2023-01 起）不再调方向；后段在 4 个调仓相位上分别模拟再取均值/范围（相同 TopK、等权、调仓间隔）。仅用于评估，不自动修改现行配置。",
        }

    # ---- 定义诊断发现 ----
    findings = []
    sat_high = sorted(
        [(f["label"], f["key"], f["saturation"]) for f in factors if f["saturation"] is not None and f["saturation"] >= 0.20],
        key=lambda x: -x[2],
    )
    if sat_high:
        txt = "、".join(f"{lab}({key}) {sat*100:.0f}%" for lab, key, sat in sat_high)
        findings.append(
            f"原始值饱和（0 或 100 占比≥20%）：{txt}。百分位打分对这些极端值只能大量并列，建议后续把这些因子改成不截断的连续原始值再做截面排名。"
        )
    if corr.get("clusters"):
        cl = "；".join("{" + ", ".join(c) + "}" for c in corr["clusters"][:6])
        findings.append(f"高相关因子簇（平均 |秩相关|≥{corr.get('threshold')}）：{cl}。簇内因子信息重叠，等权相当于重复计权，后续可考虑每簇只保留一个代表或按簇降权。")
    high_missing = sorted(
        [(f["label"], f["key"], f["missing_ratio"]) for f in factors if f["missing_ratio"] is not None and f["missing_ratio"] >= 0.15],
        key=lambda x: -x[2],
    )
    if high_missing:
        txt = "、".join(f"{lab}({key}) {mr*100:.0f}%" for lab, key, mr in high_missing)
        findings.append(f"缺失率较高（≥15%）：{txt}。主要来自上市时间不足 80 个交易日的长窗口因子限制，需注意小样本/次新阶段的覆盖差异。")
    provisional_cnt = sum(1 for f in get_factors(panel.factor_set) if f.provisional)
    findings.append(
        f"定义来源核对：{len(factors)} 个因子中 {provisional_cnt} 个为『口径暂定』（按业界通用/公开口径实现），仅 {len(factors) - provisional_cnt} 个为模板明确口径；拿到原始定义后应逐项校准。"
    )

    summary_text = (
        f"以前段（{first_dates[0]}~{first_dates[-1]}）判定、后段（{second_dates[0]}~{second_dates[-1]}）验证："
        f"建议反向 {n_flip} 个、保持（显著）{n_keep_sig} 个、保持（证据不足）{n_keep_weak} 个。"
        f"后段因子平均 5 日 IC：当前方向 {cur_val_mean:.4f} → 建议方向 {sug_val_mean:.4f}；"
        f"正 IC 因子数 {n_cur_pos}/{F} → {n_sug_pos}/{F}。"
        if cur_val_mean is not None and sug_val_mean is not None
        else ""
    )
    review = {
        "available": True,
        "generated_at": now_str(),
        "elapsed_sec": round(time.time() - started, 1),
        "horizon_days": cfg.review_horizon,
        "review_split_date": split,
        "first_period": {
            "start": str(first_dates[0]),
            "end": str(first_dates[-1]),
            "n_anchors": int(first_mask.sum()),
            "role": "方向判定（前段）",
        },
        "validation_period": {
            "start": str(second_dates[0]),
            "end": str(second_dates[-1]),
            "n_anchors": int(second_mask.sum()),
            "role": "方向验证（后段；2023-2026 曾被 v0.3 回测使用，不是首次盲测）",
        },
        "direction_rule": f"前段 5 日 IC 的 t 值：t≤-{cfg.direction_t_threshold} 建议反向；t≥+{cfg.direction_t_threshold} 保持（显著）；其余保持（证据不足）。后段不参与调方向。",
        "regime_rule": f"按锚点当日沪深300过去 60 个交易日涨跌幅：≥+{cfg.regime_band*100:.0f}% 为上行，≤-{cfg.regime_band*100:.0f}% 为下行，其余为震荡；只使用当日及以前数据。",
        "regime_counts": {**regime_counts, "na": int((regime_arr == "na").sum())},
        "regime_labels": REGIME_LABELS,
        "years": years,
        "summary": {
            "n_factors": F,
            "n_flip": n_flip,
            "n_keep_significant": n_keep_sig,
            "n_keep_weak": n_keep_weak,
            "first_mean_ic": _fnum(first_mean, 4),
            "validation_current_mean_ic": _fnum(cur_val_mean, 4),
            "validation_suggested_mean_ic": _fnum(sug_val_mean, 4),
            "validation_current_positive_factors": n_cur_pos,
            "validation_suggested_positive_factors": n_sug_pos,
            "flips": flips,
            "text": summary_text,
        },
        "factors": factors,
        "correlation": corr,
        "candidate_backtest": candidate,
        "definition_findings": findings,
        "notes": [
            "因子 IC 为 5 日持有期的股票池截面 Spearman 秩相关（已乘当前打分方向：正=当前方向有效，负=当前方向相反），周度锚点不重叠。",
            "前段判定、后段验证只是时间顺序上的样本外；后段 2023-2026 已在 v0.3 回测中使用过，因此不是完全盲测；真正新增的独立样本是 2017-2022 前段。",
            "候选方向组合仅用于检验方向复核是否有效，不自动修改现行配置；是否应用需结合更长样本、定义校准与交易成本再决定。",
            "更长样本仍只含当前在市标的（幸存者偏差更明显：2017-2026 期间退市/被并购的股票不在库中），且为前复权价格；2017-2022 的结论可能偏乐观。",
        ],
    }
    progress(
        f"[因子复核] 完成：前段 {first_dates[0]}~{first_dates[-1]}，后段 {second_dates[0]}~{second_dates[-1]}；"
        f"建议反向 {n_flip} 个、后段平均IC {cur_val_mean} → {sug_val_mean}；耗时 {review['elapsed_sec']}s"
    )
    return review
