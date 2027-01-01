# -*- coding: utf-8 -*-
"""导出台账内全部因子调参轮次（config/tuning_rounds.json）的主板等权回测曲线与评估，写入 meta.weight_history。

用途：
- 前端「04 滚动回测」净值图叠加各轮调参曲线、展示调参评估表与最终执行参数；
- 每轮同时计算「全区间」与「近3年窗口」指标（含日胜率/超额胜率/信息比率），并给出综合评分与排名；
- 评估口径与选优规则统一在 quantlab/tuning.py（综合评分最高 → 最终执行参数）。

评估来源：
- 台账 `config/tuning_rounds.json` 已含全部轮次的 metrics/score/rank/best_key 时（由
  `--persist-eval` 或 `scripts/ai_tune_eval.py` 写入，属全量数据评估结论），直接采用台账评估，
  不再被本机面板重算结果覆盖（云端 CI 若外部数据缺失，不会改写评估结论）；
- 台账未评估时回退：用本机面板对全部轮次重算并评分（只读，不写台账/权重）；
- `--persist-eval`：用本机数据评估全部轮次并把评估结果写入台账（必要时同步最终执行参数）。

口径：统一用当前数据库（因子 raw 面板）+ 各轮当时的权重与弱市过滤配置回测，属「同口径重演」。
运行：python scripts/weight_history_export.py [--if-needed] [--persist-eval]
      --if-needed：meta.weight_history 结构过旧 / 台账轮次数或最优轮次变化 / 与
      config/factor_weights.json 的权重版本不一致时才重算（CI 刷新调用，未变化时秒级跳过）。
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, ".")

from quantlab.data import store  # noqa: E402
from quantlab.backtest import BacktestConfig, load_market_panel, _pack_strategy_result  # noqa: E402
from quantlab import tuning as T  # noqa: E402

WEIGHTS_CONFIG = Path("config/factor_weights.json")
SCHEMA = 2


def _needed(conn) -> bool:
    try:
        cfg_ver = json.loads(WEIGHTS_CONFIG.read_text(encoding="utf-8")).get("version", "")
        row = conn.execute("SELECT value FROM meta WHERE key='weight_history'").fetchone()
        if row is None:
            return True
        cur = json.loads(row[0])
        if cur.get("schema") != SCHEMA:
            return True
        if str(cur.get("current_key", "")) not in cfg_ver:  # weights-v1.4 ↔ v1.4
            return True
        ledger = T.load_ledger()
        if int(cur.get("total_rounds") or 0) != len(ledger.get("rounds") or []):
            return True
        # 台账评估结论（最优轮次）变化 → 需要重算（避免沿用旧评估）
        if ledger.get("best_key") and (cur.get("evaluation") or {}).get("best_key") != ledger.get("best_key"):
            return True
        return False
    except Exception:  # noqa: BLE001 - 判断失败宁可重算
        return True


def main():
    conn = store.connect("data/quant.db")
    if "--if-needed" in sys.argv and "--persist-eval" not in sys.argv and not _needed(conn):
        print("weight_history 与现行权重版本/台账一致，跳过重算")
        conn.close()
        return
    ledger = T.load_ledger()
    rounds = sorted(ledger.get("rounds") or [], key=lambda x: int(x.get("round") or 0))
    if not rounds:
        print("tuning_rounds.json 无轮次记录，跳过")
        conn.close()
        return
    base_cfg = BacktestConfig()
    print("loading market panel ...", flush=True)
    panel = load_market_panel(conn, base_cfg, progress=lambda m: print(m, flush=True))
    sched, split_date = T.schedule_and_split(panel, base_cfg)

    versions_out = []
    ref_curve = None
    metrics_by_key: dict[str, dict] = {}
    full_by_key: dict[str, dict] = {}
    for ver in rounds:
        key = str(ver.get("key"))
        res = T.run_round(panel, sched, base_cfg, ver.get("weights") or {}, bool(ver.get("regime", True)))
        packed = _pack_strategy_result(res, split_date, base_cfg)
        full = packed["metrics"]["full"]
        win = T.window_metrics(res)
        metrics_by_key[key] = win
        full_by_key[key] = full
        stats = packed["stats"]
        curve = packed["curve"]
        if ref_curve is None:
            ref_curve = curve
        nav = [round(float(p[1]), 4) for p in curve]
        versions_out.append({
            "round": ver.get("round"), "key": key, "label": ver.get("label") or key,
            "date": ver.get("date") or "", "note": ver.get("note") or "",
            "source": ver.get("source") or "manual", "regime": bool(ver.get("regime", True)),
            "metrics": {
                "total_return": full.get("total_return"),
                "annualized_return": full.get("annualized_return"),
                "excess_annualized_return": full.get("excess_annualized_return"),
                "max_drawdown": full.get("max_drawdown"),
                "sharpe": full.get("sharpe"),
                "daily_win_rate": full.get("daily_win_rate"),
                "excess_daily_win_rate": full.get("excess_daily_win_rate"),
                "information_ratio": full.get("information_ratio"),
            },
            "window_metrics": win,
            "stats": {
                "costs": stats["costs"], "trades": stats["trades"],
                "start_date": stats["start_date"], "end_date": stats["end_date"],
                "initial_capital": stats["initial_capital"],
                "ending_equity": stats["ending_equity"],
            },
            "nav": nav,
        })
        print(key, "ann", full.get("annualized_return"), "mdd", full.get("max_drawdown"),
              "win", win.get("daily_win_rate"), flush=True)

    # 评估：优先采用台账已存评估（全量数据评估结论）；台账未评估时用本机面板重算只读评估。
    # --persist-eval：用本机数据评估全部轮次并写入台账（必要时同步最终执行参数）。
    persist = "--persist-eval" in sys.argv
    rule = ledger.get("rule") or T.DEFAULT_RULE
    eval_source = "ledger"
    if T.ledger_fully_evaluated(ledger) and not persist:
        best_key = ledger.get("best_key")
        best_round = next((r for r in ledger["rounds"] if r.get("key") == best_key), None)
        best_score = best_round.get("score") if best_round else None
        rows_eval = T.ledger_evaluation_rows(ledger)
    else:
        now_text = time.strftime("%Y-%m-%d %H:%M:%S")
        today = time.strftime("%Y-%m-%d")
        if persist:
            summary = T.apply_evaluation(ledger, metrics_by_key, full_by_key, write_weights=True, updated_at=now_text)
            for r in ledger["rounds"]:
                k = str(r.get("key"))
                if k in metrics_by_key:
                    r["metrics"] = metrics_by_key[k]
                    r["full_metrics"] = full_by_key.get(k)
            ledger["updated_at"] = today
            T.save_ledger(ledger)
            eval_ledger = ledger
            eval_source = "persisted"
        else:
            eval_ledger = json.loads(json.dumps(ledger))
            summary = T.apply_evaluation(eval_ledger, metrics_by_key, full_by_key, write_weights=False)
            eval_source = "recomputed"
        best_key = summary.get("best_key")
        best_round = next((r for r in eval_ledger["rounds"] if r.get("key") == best_key), None)
        best_score = summary.get("best_score")
        rows_eval = [
            {
                "round": r.get("round"), "key": r.get("key"), "label": r.get("label"),
                "date": r.get("date"), "source": r.get("source") or "manual",
                "score": r.get("score"), "rank": r.get("rank"), "is_best": bool(r.get("is_best")),
                "metrics": r.get("metrics"), "sub_scores": r.get("sub_scores"),
            }
            for r in eval_ledger["rounds"]
        ]
    matches = bool(best_round and T.weights_match(best_round.get("weights") or {}, WEIGHTS_CONFIG))
    cfg_doc = {}
    try:
        cfg_doc = json.loads(WEIGHTS_CONFIG.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        pass

    payload = {
        "schema": SCHEMA,
        "available": True,
        "total_rounds": len(rounds),
        "current_round": max(int(r.get("round") or 0) for r in rounds),
        "current_key": best_key,
        "note": "同口径重演：统一用当前数据库因子面板 + 各轮当时的权重与弱市过滤配置回测主板等权组合；"
                "曲线为每 5 个交易日采样，指标含近3年窗口（日频）与全区间两套。",
        "rule": rule,
        "dates": [p[0] for p in ref_curve],
        "bench": [round(float(p[2]), 4) for p in ref_curve],
        "versions": versions_out,
        "evaluation": {
            "rule": rule,
            "source": eval_source,
            "best_key": best_key,
            "best_round": best_round.get("round") if best_round else None,
            "best_score": best_score,
            "final_key": best_key,
            "matches_config": matches,
            "config_version": cfg_doc.get("version"),
            "rows": rows_eval,
        },
        "final": {
            "key": best_key,
            "round": best_round.get("round") if best_round else None,
            "label": best_round.get("label") if best_round else None,
            "score": best_score,
            "weights": T._all_factor_weights(best_round.get("weights") or {}) if best_round else {},
            "matches_config": matches,
            "config_version": cfg_doc.get("version"),
        },
    }
    store.set_meta(conn, "weight_history", json.dumps(payload, ensure_ascii=False))
    conn.commit()
    conn.close()
    Path("data/reports").mkdir(parents=True, exist_ok=True)
    Path("data/reports/weight_history.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    print("DONE weight_history rounds =", len(rounds), "best =", best_key,
          "score =", best_score, "source =", eval_source, "matches_config =", matches)


if __name__ == "__main__":
    main()
