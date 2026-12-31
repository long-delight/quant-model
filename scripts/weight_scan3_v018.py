# -*- coding: utf-8 -*-
"""v0.18 第三轮：外部数据因子（margin_mood/lhb_*/growth/quality/concept_heat/fund_flow）
真实数据激活后的组合变体扫描，目标是恢复/改善样本外回撤。全部带弱市状态过滤（MA60, r=0.6）。"""
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, ".")

V12 = {
    "position": 0.65, "volume": 0.4, "momentum": 0.4, "volatility": 1.19, "bias": 0.95,
    "oversold": 1.02, "trend": 0.4, "trend_stock": 0.4, "price_volume": 0.4, "lower_shadow": 0.53,
    "ma5_pressure_days": 0.54, "reversion20": 0.98, "low_vol": 2.0, "pv_corr": 1.8,
    "vol_shrink": 1.16, "ret5_rev": 0.75, "low_upper_shadow": 0.42, "amp_compress": 1.05,
    "vol_stability": 1.8, "max_ret": 2.0, "amihud": 0.5, "neg_skew": 1.6, "overnight": 0.99,
    "low_turnover": 1.28,
}

FILT = dict(regime_filter=True, regime_ma_window=60, regime_position_ratio=0.6)


def w(**extra):
    d = dict(V12)
    for k, v in {
        "limit_up_cnt": 1.0, "limit_streak": 0.0, "low_downside_vol": 0.0,
        "fund_flow": 0.4, "lhb_count": 1.0, "lhb_net_buy": 1.0, "margin_mood": 1.2,
        "growth": 0.4, "quality": 0.5, "concept_heat": 0.4,
    }.items():
        d[k] = v
    for k, v in extra.items():
        d[k] = v
    return d


VARIANTS = {
    "O_v13_baseline": (w(), FILT),
    "P_only_solid": (w(fund_flow=0.0, growth=0.0, quality=0.0, concept_heat=0.0), FILT),
    "Q_only_margin": (w(fund_flow=0.0, growth=0.0, quality=0.0, concept_heat=0.0, lhb_count=0.0, lhb_net_buy=0.0, margin_mood=1.2), FILT),
    "R_only_lhb": (w(fund_flow=0.0, growth=0.0, quality=0.0, concept_heat=0.0, lhb_count=1.0, lhb_net_buy=1.0, margin_mood=0.0), FILT),
    "S_solid+margin1.5": (w(fund_flow=0.0, growth=0.0, quality=0.0, concept_heat=0.0, margin_mood=1.5), FILT),
    "T_solid+lhb0.5": (w(fund_flow=0.0, growth=0.0, quality=0.0, concept_heat=0.0, lhb_count=0.5, lhb_net_buy=0.5), FILT),
    "U_solid_all0": (w(fund_flow=0.0, growth=0.0, quality=0.0, concept_heat=0.0, lhb_count=0.0, lhb_net_buy=0.0, margin_mood=0.0), FILT),
    "V_solid+ff0.2": (w(fund_flow=0.2, growth=0.0, quality=0.0, concept_heat=0.0), FILT),
    "W_solid+growth_rev": (w(fund_flow=0.0, growth=0.0, quality=0.8, concept_heat=0.0), FILT),
}


def main():
    from dataclasses import replace
    from quantlab.data import store
    from quantlab.backtest import (
        BacktestConfig, load_market_panel, score_cross_section,
        schedule_anchor_ids, select_targets, simulate_portfolio, _pack_strategy_result,
    )

    conn = store.connect("data/quant.db")
    cfg = BacktestConfig()
    panel = load_market_panel(conn, cfg, progress=lambda m: print(m, flush=True))
    sched = schedule_anchor_ids(panel, cfg.rebalance_days, cfg.anchor_step)
    split_pos = int(len(sched) * cfg.sample_split)
    split_date = panel.calendar[int(panel.anchor_idx[sched[split_pos]])]

    results = {}
    for name, (weights, kw) in VARIANTS.items():
        cfg_i = replace(cfg, **kw)
        A = len(panel.anchor_dates)
        comp = np.full((A, len(panel.codes)), np.nan, dtype=np.float32)
        elig = np.zeros((A, len(panel.codes)), dtype=bool)
        for a in range(A):
            comp[a], elig[a] = score_cross_section(panel, a, weights, cfg_i)
        targets = [select_targets(panel, comp[aid], elig[aid], "main", cfg.top_k) for aid in sched]
        res = simulate_portfolio(panel, sched, targets, "main", cfg_i)
        packed = _pack_strategy_result(res, split_date, cfg_i)
        full = packed["metrics"]["full"]
        oos = packed["metrics"]["out_of_sample"]
        results[name] = {
            "full": {"ann": round(full["annualized_return"], 4), "excess": round(full["excess_annualized_return"], 4),
                      "mdd": round(full["max_drawdown"], 4), "vol": round(full["annualized_vol"], 4), "sharpe": round(full["sharpe"], 3),
                      "calmar": round(full["calmar"], 3)},
            "oos": {"ann": round(oos["annualized_return"], 4), "excess": round(oos["excess_annualized_return"], 4),
                     "mdd": round(oos["max_drawdown"], 4), "vol": round(oos["annualized_vol"], 4)},
        }
        print(name, json.dumps(results[name], ensure_ascii=False), flush=True)
    Path("data/reports/weight_scan3.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print("DONE")


if __name__ == "__main__":
    main()
