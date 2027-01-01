# -*- coding: utf-8 -*-
"""因子调参轮次台账、评估与最终执行参数选择（tuning-v1）。

职责：
1) 读取/保存 `config/tuning_rounds.json`：每轮因子参数（权重快照、是否启用弱市过滤、
   来源/说明/AI 元信息）与最近一次评估结果（近 3 年窗口指标 + 综合评分 + 排名）。
2) 统一用真实回测管道评估候选轮次：近 3 年窗口（回测末日倒推 3 年，日频净值）统计
   年化收益、年化超额、最大回撤、Sharpe、日胜率、超额日胜率、信息比率等。
3) 综合评分（0~100）：各指标在参与评估的轮次间 min-max 归一后加权 ——
   年化收益 35% + 年化超额 25% + 日胜率 15% + 超额日胜率 5% + 最大回撤 10% + Sharpe 10%。
   综合评分最高者（平分看年化收益）为「最优轮次」，其参数即「最终执行参数」。
4) 最终执行参数同步写入 `config/factor_weights.json`（version = weights-<key>），供打分与
   回测直接使用，实现「评估 → 选最优 → 生效」的闭环。
"""
from __future__ import annotations

import json
import time
from datetime import date
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
LEDGER_PATH = ROOT / "config" / "tuning_rounds.json"
WEIGHTS_PATH = ROOT / "config" / "factor_weights.json"

# 评估口径：近 3 年窗口（与页面「统计口径 近3年」一致；此处用日频净值，胜率统计更准确）
WINDOW_YEARS = 3

DEFAULT_RULE: dict[str, Any] = {
    "name": "综合评分（近3年窗口，日频）",
    "window_years": WINDOW_YEARS,
    "weights": {
        "annualized_return": 0.35,
        "excess_annualized_return": 0.25,
        "daily_win_rate": 0.15,
        "excess_daily_win_rate": 0.05,
        "max_drawdown": 0.1,
        "sharpe": 0.1,
    },
    "higher_is_better": {
        "annualized_return": True,
        "excess_annualized_return": True,
        "daily_win_rate": True,
        "excess_daily_win_rate": True,
        "max_drawdown": True,
        "sharpe": True,
    },
    "method": (
        "各指标在参与评估的轮次间做 min-max 归一（全相同记 0.5），按权重加权得 0~100 综合评分；"
        "综合评分最高者为最优轮次（平分看年化收益），最优轮次参数即最终执行参数。"
    ),
    "tie_break": "annualized_return",
    "window_note": "近3年窗口 = 回测末日倒推 3 年起的日频净值；含全部交易成本与 A 股约束。",
}

METRIC_LABELS = {
    "total_return": "累计收益",
    "annualized_return": "年化收益",
    "excess_annualized_return": "年化超额",
    "max_drawdown": "最大回撤",
    "sharpe": "Sharpe",
    "daily_win_rate": "日胜率",
    "excess_daily_win_rate": "超额日胜率",
    "information_ratio": "信息比率",
    "max_drawdown_days": "最长回撤天数",
    "annualized_vol": "年化波动",
    "benchmark_annualized_return": "基准年化",
    "trading_days": "交易日数",
}


# ---------------------------------------------------------------- 台账读写
def load_ledger(path: str | Path | None = None) -> dict:
    p = Path(path) if path else LEDGER_PATH
    if not p.exists():
        return {"version": "tuning-v1", "updated_at": None, "best_key": None, "final_key": None,
                "rule": json.loads(json.dumps(DEFAULT_RULE)), "rounds": []}
    raw = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("config/tuning_rounds.json 格式不正确")
    raw.setdefault("rule", json.loads(json.dumps(DEFAULT_RULE)))
    raw.setdefault("rounds", [])
    return raw


def save_ledger(ledger: dict, path: str | Path | None = None) -> None:
    p = Path(path) if path else LEDGER_PATH
    p.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


# ---------------------------------------------------------------- 指标计算
def window_start_date(end_date: str, years: int = WINDOW_YEARS) -> str:
    """回测末日倒推 N 年（与网页「近3年」窗口起点算法一致：YYYY-MM-DD 减 N 年）。"""
    y, m, d = (int(x) for x in str(end_date)[:10].split("-"))
    yy = y - int(years)
    try:
        return date(yy, m, d).isoformat()
    except ValueError:  # 2/29 → 2/28
        return date(yy, m, 28).isoformat()


def window_metrics(result: dict, years: int = WINDOW_YEARS, step: int = 5) -> dict:
    """按近 N 年窗口（日频）计算指标（已舍入，字段含义同 backtest.compute_metrics）。

    窗口起点与页面净值曲线采样网格对齐（backtest.sampled_window_start），使调参评估表、
    KPI 卡片与图表窗口一致（均为同一窗口首日）。
    """
    from .backtest import _round_metrics, _slice_result_metrics, sampled_window_start

    dates = result.get("dates") or []
    if not dates:
        return {}
    start = sampled_window_start(dates, years=years, step=step)
    if not start:
        return {}
    m = _slice_result_metrics(result, start_date=start)
    return _round_metrics(m)


def full_metrics(result: dict) -> dict:
    from .backtest import _round_metrics, compute_metrics

    return _round_metrics(compute_metrics(result["equity"], result["bench"]))


# ---------------------------------------------------------------- 单轮回测
def schedule_and_split(panel, cfg):
    from .backtest import schedule_anchor_ids

    sched = schedule_anchor_ids(panel, cfg.rebalance_days, cfg.anchor_step)
    split_pos = int(len(sched) * cfg.sample_split)
    split_date = panel.calendar[int(panel.anchor_idx[sched[split_pos]])]
    return sched, split_date


def run_round(panel, sched, cfg, weights: dict, regime: bool = True) -> dict:
    """用给定权重与弱市过滤开关跑一轮主板等权回测，返回 simulate_portfolio 结果。"""
    from dataclasses import replace

    from .backtest import score_cross_section, select_targets, simulate_portfolio

    rcfg = replace(cfg, regime_filter=bool(regime))
    targets = []
    for aid in sched:
        c, e = score_cross_section(panel, aid, weights, rcfg)
        targets.append(select_targets(panel, c, e, "main", rcfg.top_k))
    return simulate_portfolio(panel, sched, targets, "main", rcfg)


# ---------------------------------------------------------------- 综合评分
def _norm(values: list[float | None], higher_is_better: bool) -> list[float]:
    vals = [float(v) for v in values if v is not None and isinstance(v, (int, float))]
    if not vals:
        return [0.5] * len(values)
    lo, hi = min(vals), max(vals)
    out: list[float] = []
    for v in values:
        if v is None or not isinstance(v, (int, float)):
            out.append(0.5)
        elif hi - lo < 1e-12:
            out.append(0.5)
        else:
            x = (float(v) - lo) / (hi - lo)
            out.append(x if higher_is_better else 1.0 - x)
    return out


def score_rounds(rows: list[dict], rule: dict | None = None) -> list[dict]:
    """给已含 metrics 的各轮打分（就地更新并返回）：score / sub_scores / rank / is_best。"""
    r = rule or DEFAULT_RULE
    weights = r.get("weights") or DEFAULT_RULE["weights"]
    hib = r.get("higher_is_better") or DEFAULT_RULE["higher_is_better"]
    evaluated = [x for x in rows if isinstance(x.get("metrics"), dict) and x["metrics"]]
    if not evaluated:
        return rows
    norm_cols: dict[str, list[float]] = {}
    for col in weights:
        norm_cols[col] = _norm([x["metrics"].get(col) for x in evaluated], bool(hib.get(col, True)))
    for i, row in enumerate(evaluated):
        total = 0.0
        subs: dict[str, float] = {}
        for col, w in weights.items():
            s = round(norm_cols[col][i] * 100.0, 2)
            subs[col] = s
            total += float(w) * norm_cols[col][i] * 100.0
        row["score"] = round(total, 2)
        row["sub_scores"] = subs
    tie = r.get("tie_break") or "annualized_return"

    def sort_key(x: dict):
        return (float(x.get("score") or 0.0), float((x.get("metrics") or {}).get(tie) or 0.0))

    ordered = sorted(evaluated, key=sort_key, reverse=True)
    for idx, row in enumerate(ordered):
        row["rank"] = idx + 1
        row["is_best"] = idx == 0
    for row in rows:
        if row not in evaluated:
            row["score"] = None
            row["rank"] = None
            row["is_best"] = False
    return rows


def pick_best(rounds: list[dict]) -> dict | None:
    ev = [r for r in rounds if isinstance(r.get("metrics"), dict) and r["metrics"] and r.get("score") is not None]
    if not ev:
        return None
    ev.sort(key=lambda x: (float(x.get("score") or 0.0), float(x["metrics"].get("annualized_return") or 0.0)), reverse=True)
    return ev[0]


# ---------------------------------------------------------------- 最终参数写入
def _all_factor_weights(weights: dict) -> dict[str, float]:
    """补齐全部已实现因子（缺失=0），权重限制在 0~2。"""
    from .factors import get_factors

    keys = [f.key for f in get_factors()]
    out: dict[str, float] = {}
    for k in keys:
        try:
            v = float(weights.get(k, 0.0) or 0.0)
        except (TypeError, ValueError):
            v = 0.0
        out[k] = round(min(2.0, max(0.0, v)), 4)
    # 台账里若出现因子库之外的键（历史遗留）也原样保留
    for k, v in (weights or {}).items():
        if k not in out:
            try:
                out[k] = round(min(2.0, max(0.0, float(v or 0.0))), 4)
            except (TypeError, ValueError):
                pass
    return out


def weights_match(round_weights: dict, path: str | Path | None = None) -> bool:
    p = Path(path) if path else WEIGHTS_PATH
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return False
    cur = cfg.get("factors") or {}
    a = _all_factor_weights(round_weights)
    keys = set(a) | set(cur)
    for k in keys:
        if abs(float(a.get(k, 0.0) or 0.0) - float(cur.get(k, 0.0) or 0.0)) > 1e-6:
            return False
    return True


def write_final_weights(round_row: dict, rule: dict | None = None, path: str | Path | None = None,
                        updated_at: str | None = None) -> dict:
    """把指定轮次写为最终执行参数（config/factor_weights.json）。"""
    p = Path(path) if path else WEIGHTS_PATH
    factors = _all_factor_weights(round_row.get("weights") or {})
    nonzero = sum(1 for v in factors.values() if v > 0)
    r = rule or DEFAULT_RULE
    key = round_row.get("key")
    ts = updated_at or time.strftime("%Y-%m-%d %H:%M:%S")
    doc = {
        "_comment": (
            f"最终执行参数（weights-{key}，v0.21 调参闭环）：由调参台账 config/tuning_rounds.json 评估选出 —— "
            f"{round_row.get('label') or key}（第 {round_row.get('round')} 轮，{round_row.get('date') or ''}）。"
            f"综合评分规则：{r.get('method')}；本轮综合评分 {round_row.get('score')}，近3年年化 "
            f"{round_row.get('metrics', {}).get('annualized_return')}、日胜率 {round_row.get('metrics', {}).get('daily_win_rate')}。"
            f"非零权重 {nonzero} 个 / 共 {len(factors)} 个因子。修改后重新运行 python -m quantlab score && build-web。"
        ),
        "updated_at": ts,
        "version": f"weights-{key}",
        "selected_by": "tuning-ledger",
        "selected_round": round_row.get("round"),
        "selected_key": key,
        "factors": factors,
    }
    p.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return doc


# ---------------------------------------------------------------- 台账评估入口
def next_round_number(rounds: list[dict]) -> int:
    return max([int(r.get("round") or 0) for r in rounds] + [0]) + 1


def key_for_round(n: int) -> str:
    """轮次 → 版本 key：第 1 轮 v1.0、第 2 轮 v1.1、…（与既有 v1.0~v1.4 命名一致）。"""
    major = 1 + (n - 1) // 10
    minor = (n - 1) % 10
    return f"v{major}.{minor}"


def next_round_key(rounds: list[dict], preferred: str | None = None) -> str:
    used = {str(r.get("key")) for r in rounds}
    if preferred and str(preferred) not in used:
        return str(preferred)
    n = next_round_number(rounds)
    while key_for_round(n) in used:
        n += 1
    return key_for_round(n)


def apply_evaluation(ledger: dict, metrics_by_key: dict[str, dict], full_by_key: dict[str, dict] | None = None,
                     weights_path: str | Path | None = None, write_weights: bool = True,
                     updated_at: str | None = None) -> dict:
    """写入各轮近3年指标 → 综合评分排名 → 选最优并同步最终执行参数。返回摘要。"""
    rule = ledger.get("rule") or DEFAULT_RULE
    rounds = ledger.get("rounds") or []
    for row in rounds:
        key = str(row.get("key"))
        if key in metrics_by_key:
            row["metrics"] = metrics_by_key[key]
            row["evaluated_at"] = updated_at or time.strftime("%Y-%m-%d %H:%M:%S")
        if full_by_key and key in full_by_key:
            row["full_metrics"] = full_by_key[key]
    score_rounds(rounds, rule)
    best = pick_best(rounds)
    best_key = best.get("key") if best else None
    prev_final = ledger.get("final_key")
    promoted = False
    if best is not None:
        ledger["best_key"] = best_key
        ledger["final_key"] = best_key
        if write_weights and not weights_match(best.get("weights") or {}, weights_path):
            write_final_weights(best, rule, weights_path, updated_at=updated_at)
            promoted = True
        elif write_weights:
            # 权重文件已是该轮参数：仅同步 version 标记（若版本号未指向该轮）
            p = Path(weights_path) if weights_path else WEIGHTS_PATH
            try:
                cfg = json.loads(p.read_text(encoding="utf-8"))
                if cfg.get("version") != f"weights-{best_key}" or cfg.get("selected_key") != best_key:
                    write_final_weights(best, rule, weights_path, updated_at=updated_at)
                    promoted = True
            except Exception:  # noqa: BLE001
                write_final_weights(best, rule, weights_path, updated_at=updated_at)
                promoted = True
    ledger["updated_at"] = updated_at or time.strftime("%Y-%m-%d")

    # 评估摘要行（给页面/日志）
    rows = []
    for row in sorted(rounds, key=lambda x: int(x.get("round") or 0)):
        if not row.get("metrics"):
            continue
        rows.append({
            "round": row.get("round"), "key": row.get("key"), "label": row.get("label"),
            "date": row.get("date"), "source": row.get("source") or "manual",
            "score": row.get("score"), "rank": row.get("rank"), "is_best": bool(row.get("is_best")),
            "metrics": row.get("metrics"),
            "sub_scores": row.get("sub_scores"),
        })
    return {
        "best_key": best_key,
        "best_round": best.get("round") if best else None,
        "best_score": best.get("score") if best else None,
        "prev_final": prev_final,
        "promoted": promoted,
        "rounds": rows,
    }


def ledger_fully_evaluated(ledger: dict) -> bool:
    """台账是否已含全部轮次的评估结果（metrics + score + best_key）。"""
    rounds = ledger.get("rounds") or []
    if not rounds or not ledger.get("best_key"):
        return False
    for r in rounds:
        if not isinstance(r.get("metrics"), dict) or not r.get("metrics"):
            return False
        if r.get("score") is None:
            return False
    return True


def ledger_evaluation_rows(ledger: dict) -> list[dict]:
    """从台账已存的评估结果生成与 weight_history.evaluation.rows 相同的行。"""
    rows = []
    for r in sorted(ledger.get("rounds") or [], key=lambda x: int(x.get("round") or 0)):
        if not r.get("metrics"):
            continue
        rows.append({
            "round": r.get("round"), "key": r.get("key"), "label": r.get("label"),
            "date": r.get("date"), "source": r.get("source") or "manual",
            "score": r.get("score"), "rank": r.get("rank"),
            "is_best": bool(r.get("key") == ledger.get("best_key")),
            "metrics": r.get("metrics"), "sub_scores": r.get("sub_scores"),
            "evaluated_at": r.get("evaluated_at"),
        })
    return rows


def evaluate_rounds(panel, sched, cfg, ledger: dict, progress: Callable[[str], None] | None = None,
                    weights_path: str | Path | None = None, write_weights: bool = True,
                    keep_results: bool = False) -> tuple[dict, dict]:
    """用面板对台账内所有轮次做真实回测并评估（每轮 2~3 秒）。

    返回 (summary, results_by_key)（results 仅在 keep_results=True 时保留）。
    """
    rounds = ledger.get("rounds") or []
    metrics_by_key: dict[str, dict] = {}
    full_by_key: dict[str, dict] = {}
    results: dict[str, dict] = {}
    for row in rounds:
        key = str(row.get("key"))
        if progress:
            progress(f"[tuning] evaluate round {row.get('round')} {key} ...")
        res = run_round(panel, sched, cfg, row.get("weights") or {}, bool(row.get("regime", True)))
        metrics_by_key[key] = window_metrics(res)
        full_by_key[key] = full_metrics(res)
        if keep_results:
            results[key] = res
        row["metrics"] = metrics_by_key[key]
    summary = apply_evaluation(ledger, metrics_by_key, full_by_key, weights_path=weights_path,
                               write_weights=write_weights)
    return summary, results
