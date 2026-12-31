# -*- coding: utf-8 -*-
"""权重变体扫描：面板只载入一次，多组权重快速对比（主板等权）。"""
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, ".")

V11 = {
    "position": 0.65, "volume": 0.4, "momentum": 0.4, "volatility": 1.19, "bias": 0.95,
    "oversold": 1.02, "trend": 0.4, "trend_stock": 0.4, "price_volume": 0.4, "lower_shadow": 0.53,
    "ma5_pressure_days": 0.54, "reversion20": 0.98, "low_vol": 2.0, "pv_corr": 1.8,
    "vol_shrink": 1.16, "ret5_rev": 0.75, "low_upper_shadow": 0.42, "amp_compress": 1.05,
    "vol_stability": 1.8, "max_ret": 2.0, "amihud": 0.5, "neg_skew": 1.6, "overnight": 0.99,
    "low_turnover": 1.28,
}

def w11(**extra):
    w = dict(V11)
    for k, v in extra.items():
        if v is None:
            w.pop(k, None)
        else:
            w[k] = v
    return w

VARIANTS = {
    # 名称: (权重, 是否启用状态过滤)
    "A_v11_moderate": (w11(limit_up_cnt=1.0, limit_streak=0.0, low_downside_vol=1.0), False),
    "B_offset_stack": (w11(limit_up_cnt=0.8, limit_streak=0.0, low_downside_vol=0.8, max_ret=1.6, low_vol=1.7), False),
    "C_evidence": (w11(limit_up_cnt=1.8, limit_streak=1.35, low_downside_vol=0.67), False),
    "D_only_ddvol": (w11(limit_up_cnt=0.0, limit_streak=0.0, low_downside_vol=1.2), False),
    "E_luc_only": (w11(limit_up_cnt=1.0, limit_streak=0.0, low_downside_vol=0.0), False),
    "F_B_plus_filter": (w11(limit_up_cnt=0.8, limit_streak=0.0, low_downside_vol=0.8, max_ret=1.6, low_vol=1.7), True),
    "G_A_plus_filter": (w11(limit_up_cnt=1.0, limit_streak=0.0, low_downside_vol=1.0), True),
    "H_ddvol1.0_luc1.2_filter": (w11(limit_up_cnt=1.2, limit_streak=0.0, low_downside_vol=1.0), True),
}

def main():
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
    for name, (weights, use_filter) in VARIANTS.items():
        cfg_i = BacktestConfig(regime_filter=use_filter)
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
            "filter": use_filter,
            "full": {"ann": round(full["annualized_return"], 4), "excess": round(full["excess_annualized_return"], 4),
                      "mdd": round(full["max_drawdown"], 4), "vol": round(full["annualized_vol"], 4), "sharpe": round(full["sharpe"], 3),
                      "calmar": round(full["calmar"], 3)},
            "oos": {"ann": round(oos["annualized_return"], 4), "excess": round(oos["excess_annualized_return"], 4),
                     "mdd": round(oos["max_drawdown"], 4)},
        }
        print(name, json.dumps(results[name], ensure_ascii=False), flush=True)
    Path("data/reports/weight_scan.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print("DONE")

if __name__ == "__main__":
    main()
