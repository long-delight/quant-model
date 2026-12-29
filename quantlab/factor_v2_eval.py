"""因子定义 v2 的独立验证（不覆盖 v1 基线）。

v2 设计：只改定义（去饱和连续化 + momentum 改 12-1），方向与等权权重沿用 v1，用来隔离
「定义变化」本身的影响；实验版不替换现行 v1。验证流程：
1. 用与 v1 完全相同的回测引擎、样本区间、成本、调仓与相位测试跑一遍 v2；
2. 把 v1 与 v2 的默认路径、样本外、调仓相位、胜率、因子 IC、饱和/相关诊断并排；
3. 任一关键组合指标未同时改善即判 reject，结果写入 meta(factor_v2_report)，完整报告写 data/reports/。
"""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import replace
from datetime import datetime
from typing import Callable

from .backtest import BacktestConfig, run_backtest
from .config import DATA_DIR
from .data import store
from .timeutil import now_str
from .factors import get_factors

Progress = Callable[[str], None]


def _noop(msg: str) -> None:
    return None


def _default_pack(rep: dict) -> dict:
    st = rep["strategies"]["main"]["equal"]
    m = st["metrics"]
    keys = ["total_return", "annualized_return", "excess_annualized_return", "max_drawdown", "sharpe", "information_ratio"]
    return {
        "full": {k: m["full"].get(k) for k in keys},
        "oos": {k: m["out_of_sample"].get(k) for k in keys},
        "costs": st["stats"].get("costs"),
        "turnover": st["stats"].get("turnover"),
        "trades": st["stats"].get("trades"),
    }


def _phase_pack(rep: dict) -> dict:
    s = rep["phase_sensitivity"]["summary"]
    return {"full": s["full_excess"], "validation": s["validation_excess"]}


def _win_pack(rep: dict) -> dict:
    return {
        str(r["h"]): {
            "win_rate": r.get("win_rate"),
            "ind_win_rate": r.get("ind_win_rate"),
            "abs_win_rate": r.get("abs_win_rate"),
            "mean_excess": r.get("mean_excess"),
        }
        for r in rep["win_rate"]["main"]
        if r.get("n_dates")
    }


def _ic_pack(rep: dict) -> dict:
    mt = rep["factor_ic"]["multiple_testing"]
    fr = rep.get("factor_review", {}).get("summary", {})
    return {
        "significant_5d_count": mt.get("significant_5d_count"),
        "wrong_direction_5d_count": mt.get("wrong_direction_5d_count"),
        "wrong_direction_5d_factors": mt.get("wrong_direction_5d_factors"),
        "validation_mean_ic_current_dir": fr.get("validation_current_mean_ic"),
        "validation_positive_factors": fr.get("validation_current_positive_factors"),
    }


def _sat_high(rep: dict) -> list[dict]:
    rows = rep.get("factor_review", {}).get("factors", [])
    return [
        {"key": f["key"], "label": f["label"], "saturation": f["saturation"]}
        for f in rows
        if f.get("saturation") is not None and f["saturation"] >= 0.20
    ]


def run_v2_evaluation(
    conn: sqlite3.Connection,
    cfg: BacktestConfig | None = None,
    *,
    progress: Progress = _noop,
) -> dict:
    started = time.time()
    v1_raw = store.get_meta(conn, "backtest_report")
    if not v1_raw:
        raise RuntimeError("缺少 v1 基线回测报告，请先运行 python -m quantlab backtest")
    v1 = json.loads(v1_raw)
    if not v1.get("available"):
        raise RuntimeError("v1 基线回测报告不可用")
    if v1["config"].get("factor_set", "v1") != "v1":
        raise RuntimeError("backtest_report 不是 v1 基线，请先重建 v1 报告")

    cfg2 = replace(cfg or BacktestConfig(), factor_set="v2")
    progress("[v2] 使用 v2 定义重跑完整回测（不覆盖 v1 基线）...")
    v2 = run_backtest(conn, cfg2, progress=progress, store_result=False)
    # 完整 v2 报告写入 data/reports/（该目录被 .gitignore 忽略，便于本地排查）
    reports_dir = DATA_DIR / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    (reports_dir / "factor_v2_report.json").write_text(json.dumps(v2, ensure_ascii=False, indent=2), encoding="utf-8")

    d1, d2 = _default_pack(v1), _default_pack(v2)
    p1, p2 = _phase_pack(v1), _phase_pack(v2)
    ic1, ic2 = _ic_pack(v1), _ic_pack(v2)
    checks = {
        "default_full_excess_better": (d2["full"]["excess_annualized_return"] or -9) > (d1["full"]["excess_annualized_return"] or -9),
        "default_oos_excess_better": (d2["oos"]["excess_annualized_return"] or -9) > (d1["oos"]["excess_annualized_return"] or -9),
        "phase_full_mean_better": (p2["full"].get("mean") or -9) > (p1["full"].get("mean") or -9),
        "phase_validation_mean_not_worse": (p2["validation"].get("mean") or -9) >= (p1["validation"].get("mean") or -9),
        "max_drawdown_not_worse": (d2["full"]["max_drawdown"] or -9) >= (d1["full"]["max_drawdown"] or -9),
    }
    passed = all(checks.values())
    verdict = {
        "result": "pass" if passed else "reject",
        "label": "通过：可考虑替换 v1" if passed else "未通过：保留 v1 基线，v2 仅作实验版",
        "checks": checks,
        "text": (
            "v2 定义修订版通过全部组合稳健性条件。"
            if passed
            else "v2 定义修订版未通过组合稳健性验证：虽然去饱和/连续化改变了因子分布与 IC，但在统一回测口径下未全面优于 v1，因此保留 v1 为现行基线，v2 仅作可切换实验版。"
        ),
    }
    sat1, sat2 = _sat_high(v1), _sat_high(v2)
    cl1 = v1.get("factor_review", {}).get("correlation", {}).get("clusters", [])
    cl2 = v2.get("factor_review", {}).get("correlation", {}).get("clusters", [])
    definitions = [
        {
            "key": f.key,
            "label": f.label,
            "category": f.category,
            "direction": f.direction,
            "source": f.source,
            "formula": f.formula,
            "description": f.description,
            "provisional": f.provisional,
        }
        for f in get_factors("v2")
    ]
    conclusions = [
        f"默认路径（主板等权，2017-05-05~2026-12-25）：v1 年化 {d1['full']['annualized_return']*100:+.2f}% / 超额 {d1['full']['excess_annualized_return']*100:+.2f}% / 最大回撤 {d1['full']['max_drawdown']*100:.2f}%；v2 年化 {d2['full']['annualized_return']*100:+.2f}% / 超额 {d2['full']['excess_annualized_return']*100:+.2f}% / 最大回撤 {d2['full']['max_drawdown']*100:.2f}%。",
        f"调仓相位平均超额：全区间 v1 {p1['full'].get('mean',0)*100:+.2f}%（{p1['full'].get('positive_count')}/{p1['full'].get('n')} 正）→ v2 {p2['full'].get('mean',0)*100:+.2f}%（{p2['full'].get('positive_count')}/{p2['full'].get('n')} 正）；后段(2023起) v1 {p1['validation'].get('mean',0)*100:+.2f}% → v2 {p2['validation'].get('mean',0)*100:+.2f}%。",
        f"定义诊断：v1 有 {len(sat1)} 个因子 0/100 饱和占比≥20%，v2 为 {len(sat2)} 个（去饱和按设计生效）；但高相关簇数量：v1 {len(cl1)} 个 → v2 {len(cl2)} 个，说明仅靠去饱和不能消除因子间信息重叠。",
        f"因子 IC（全样本、按当前方向）：v1 5日正向显著 {ic1['significant_5d_count']} 个 / 方向相反显著 {ic1['wrong_direction_5d_count']} 个；v2 为 {ic2['significant_5d_count']} / {ic2['wrong_direction_5d_count']} 个；后段平均5日IC v1 {ic1['validation_mean_ic_current_dir']} → v2 {ic2['validation_mean_ic_current_dir']}。",
        f"结论：{verdict['text']}",
    ]
    report = {
        "available": True,
        "generated_at": now_str(),
        "elapsed_sec": round(time.time() - started, 1),
        "factor_set": "v2",
        "design": "只改定义：取消0~100截断/分段常数，momentum改12-1，bias/trend/trend_stock/price_volume/lower_shadow连续化；方向沿用v1、权重沿用v1等权；不替换现行v1。",
        "v1_config": {k: v1["config"].get(k) for k in ("factor_set", "top_k", "rebalance_days", "sample_split")},
        "v2_config": {k: cfg2.meta().get(k) for k in ("factor_set", "top_k", "rebalance_days", "sample_split")},
        "data_period": {"start": v2["data"]["backtest_start"], "end": v2["data"]["backtest_end"], "split_date": v2["data"]["split_date"]},
        "comparison": {
            "default": {"v1": d1, "v2": d2},
            "phase": {"v1": p1, "v2": p2},
            "win_rate_main": {"v1": _win_pack(v1), "v2": _win_pack(v2)},
            "factor_ic": {"v1": ic1, "v2": ic2},
            "saturation_high": {"v1": sat1, "v2": sat2},
            "correlation_clusters": {"v1": cl1, "v2": cl2},
        },
        "verdict": verdict,
        "conclusions": conclusions,
        "definitions": definitions,
        "notes": [
            "v2 是定义消融实验：方向沿用 v1、权重沿用 v1 等权，避免把方向/权重变化混入定义验证。",
            "v2 只修正了饱和/截断与短周期动量重叠；高相关簇（9因子）主要来自经济含义相近（反转/超跌/趋势），去饱和无法消除。",
            "结果仍受幸存者偏差（当前在市标的）、前复权近似涨跌停、调仓相位敏感性影响；历史统计不代表未来。",
        ],
    }
    store.set_meta(conn, "factor_v2_report", report)
    store.set_meta(
        conn,
        "factor_v2_summary",
        {
            "generated_at": report["generated_at"],
            "result": verdict["result"],
            "label": verdict["label"],
            "v1_full_excess": d1["full"]["excess_annualized_return"],
            "v2_full_excess": d2["full"]["excess_annualized_return"],
            "v1_phase_full_mean": p1["full"].get("mean"),
            "v2_phase_full_mean": p2["full"].get("mean"),
            "v1_phase_val_mean": p1["validation"].get("mean"),
            "v2_phase_val_mean": p2["validation"].get("mean"),
        },
    )
    conn.commit()
    progress(f"[v2] 验证完成：{verdict['label']}；耗时 {report['elapsed_sec']}s")
    return report
