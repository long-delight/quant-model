# -*- coding: utf-8 -*-
"""导出最近 5 次因子参数更新（权重版本）各自的主板等权回测曲线，写入 meta.weight_history。

用途：前端「04 滚动回测」净值图可叠加最近 5 次调参的收益曲线，并显示当前调参轮次。
口径：统一用当前数据库（34 因子 raw 面板）+ 各版本当时的权重与弱市过滤配置回测，
      属"同口径重演"，与当年发布时的数字可能有细微差异（因子库与数据覆盖在扩展）。
运行：python scripts/weight_history_export.py [--if-needed]
      --if-needed：meta.weight_history 缺失或与 config/factor_weights.json 的
      权重版本不一致时才重算（CI 每次刷新调用，权重未变时秒级跳过）。
"""
import json
import sys
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, ".")

from quantlab.data import store  # noqa: E402
from quantlab.backtest import (  # noqa: E402
    BacktestConfig,
    load_market_panel,
    score_cross_section,
    schedule_anchor_ids,
    select_targets,
    simulate_portfolio,
    _pack_strategy_result,
)

WEIGHTS_CONFIG = Path("config/factor_weights.json")

V10 = {
    "position": 1.0, "volume": 1.0, "momentum": 1.0, "volatility": 1.0, "bias": 1.0,
    "oversold": 1.0, "trend": 1.0, "trend_stock": 1.0, "price_volume": 1.0,
    "lower_shadow": 1.0, "ma5_pressure_days": 1.0, "reversion20": 1.0, "low_vol": 1.0,
    "pv_corr": 1.0, "vol_shrink": 1.0, "ret5_rev": 1.0, "low_upper_shadow": 1.0,
    "amp_compress": 1.0,
}

V11 = {
    "position": 0.65, "volume": 0.4, "momentum": 0.4, "volatility": 1.19, "bias": 0.95,
    "oversold": 1.02, "trend": 0.4, "trend_stock": 0.4, "price_volume": 0.4,
    "lower_shadow": 0.53, "ma5_pressure_days": 0.54, "reversion20": 0.98, "low_vol": 2.0,
    "pv_corr": 1.8, "vol_shrink": 1.16, "ret5_rev": 0.75, "low_upper_shadow": 0.42,
    "amp_compress": 1.05, "vol_stability": 1.8, "max_ret": 2.0, "amihud": 0.5,
    "neg_skew": 1.6, "overnight": 0.99, "low_turnover": 1.28,
}

# v1.2（v0.17）：外部数据首接（CSV 导入通道），10 个导入因子全激活
V12 = dict(V11)
V12.update({
    "limit_up_cnt": 1.0, "fund_flow": 1.0, "lhb_count": 0.8, "lhb_net_buy": 0.8,
    "margin_mood": 0.8, "growth": 1.0, "quality": 1.0, "concept_heat": 1.0,
})

# v1.3（v0.18 初版）：IC 校准前组合（weight_scan3 的 O_v13_baseline）
V13 = dict(V11)
V13.update({
    "limit_up_cnt": 1.0, "limit_streak": 0.0, "low_downside_vol": 0.0,
    "fund_flow": 0.4, "lhb_count": 1.0, "lhb_net_buy": 1.0, "margin_mood": 1.2,
    "growth": 0.4, "quality": 0.5, "concept_heat": 0.4,
})

# v1.4（v0.18 现行）：IC 校准后仅保留龙虎榜反拥挤双因子
V14 = dict(V11)
V14.update({"limit_up_cnt": 1.0, "lhb_count": 1.0, "lhb_net_buy": 1.0})

VERSIONS = [
    {"round": 1, "key": "v1.0", "label": "第1轮 · 首版等权", "date": "2026-12-27",
     "note": "18 因子等权 1.0 · 无弱市过滤",
     "weights": V10, "regime": False},
    {"round": 2, "key": "v1.1", "label": "第2轮 · 因子优化", "date": "2026-12-31",
     "note": "24 因子 · 方向异常降权 · 证据权重校准 · 无弱市过滤",
     "weights": V11, "regime": False},
    {"round": 3, "key": "v1.2", "label": "第3轮 · 外部数据接入", "date": "2026-12-31",
     "note": "导入 8 因子全激活（资金流/融资/龙虎榜/财务/概念）+ 弱市过滤 MA60·60% 仓位",
     "weights": V12, "regime": True},
    {"round": 4, "key": "v1.3", "label": "第4轮 · IC 校准初版", "date": "2026-12-31",
     "note": "真实数据 IC 校准前的组合（growth/quality/fund_flow/concept_heat 激活），OOS 回撤恶化，已被第5轮替换",
     "weights": V13, "regime": True},
    {"round": 5, "key": "v1.4", "label": "第5轮 · 现行权重", "date": "2026-12-31",
     "note": "9 组合变体扫描后仅保留龙虎榜反拥挤双因子（lhb_count/lhb_net_buy）+ 弱市过滤",
     "weights": V14, "regime": True},
]


def _needed(conn) -> bool:
    """meta.weight_history 缺失或与现行权重版本不一致时才重算。"""
    try:
        cfg_ver = json.loads(WEIGHTS_CONFIG.read_text(encoding="utf-8")).get("version", "")
        row = conn.execute("SELECT value FROM meta WHERE key='weight_history'").fetchone()
        if row is None:
            return True
        cur = json.loads(row[0])
        return str(cur.get("current_key", "")) not in cfg_ver  # weights-v1.4 ↔ v1.4
    except Exception:  # noqa: BLE001 - 判断失败宁可重算
        return True


def main():
    conn = store.connect("data/quant.db")
    if "--if-needed" in sys.argv and not _needed(conn):
        print("weight_history 与现行权重版本一致，跳过重算")
        conn.close()
        return
    base_cfg = BacktestConfig()
    print("loading market panel ...", flush=True)
    panel = load_market_panel(conn, base_cfg, progress=lambda m: print(m, flush=True))
    sched = schedule_anchor_ids(panel, base_cfg.rebalance_days, base_cfg.anchor_step)
    split_pos = int(len(sched) * base_cfg.sample_split)
    split_date = panel.calendar[int(panel.anchor_idx[sched[split_pos]])]

    versions_out = []
    ref_curve = None
    for ver in VERSIONS:
        cfg = replace(base_cfg, regime_filter=ver["regime"])
        # targets[i] 必须与 sched[i] 按位置对齐（simulate_portfolio 内部按 targets[exec_map[t]] 取用）
        targets = []
        for aid in sched:
            c, e = score_cross_section(panel, aid, ver["weights"], cfg)
            targets.append(select_targets(panel, c, e, "main", base_cfg.top_k))
        res = simulate_portfolio(panel, sched, targets, "main", cfg)
        packed = _pack_strategy_result(res, split_date, cfg)
        full = packed["metrics"]["full"]
        stats = packed["stats"]
        curve = packed["curve"]
        if ref_curve is None:
            ref_curve = curve
        nav = [round(float(p[1]), 4) for p in curve]
        versions_out.append({
            "round": ver["round"], "key": ver["key"], "label": ver["label"],
            "date": ver["date"], "note": ver["note"],
            "metrics": {
                "total_return": full["total_return"],
                "annualized_return": full["annualized_return"],
                "excess_annualized_return": full["excess_annualized_return"],
                "max_drawdown": full["max_drawdown"],
                "sharpe": full["sharpe"],
            },
            "stats": {
                "costs": stats["costs"], "trades": stats["trades"],
                "start_date": stats["start_date"], "end_date": stats["end_date"],
                "initial_capital": stats["initial_capital"],
                "ending_equity": stats["ending_equity"],
            },
            "nav": nav,
        })
        print(ver["key"], "ann", full["annualized_return"], "mdd", full["max_drawdown"], flush=True)

    payload = {
        "available": True,
        "current_round": len(VERSIONS),
        "current_key": VERSIONS[-1]["key"],
        "note": "同口径重演：统一用当前数据库因子面板 + 各版本当时的权重与弱市过滤配置回测主板等权组合；"
                "与当年发布时的数字可能有细微差异。曲线为每 5 个交易日采样。",
        "dates": [p[0] for p in ref_curve],
        "bench": [round(float(p[2]), 4) for p in ref_curve],
        "versions": versions_out,
    }
    store.set_meta(conn, "weight_history", json.dumps(payload, ensure_ascii=False))
    conn.commit()
    conn.close()
    Path("data/reports/weight_history.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    print("DONE weight_history rounds =", len(VERSIONS))


if __name__ == "__main__":
    main()
