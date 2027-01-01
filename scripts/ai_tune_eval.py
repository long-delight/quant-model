# -*- coding: utf-8 -*-
"""AI 调参候选轮次的云端/本地离线评估：真实回测 → 记录 → 综合评分 → 选出最优轮次 → 同步最终执行参数。

输入：候选权重（JSON 文件或字符串）+ 轮次元信息（AI 摘要/用户额外需求/模型等）。
流程：
1) 读取 config/tuning_rounds.json 台账，把候选轮次写入/更新；
2) 加载真实回测面板，对台账内全部轮次用统一口径回测（近3年窗口日频指标 + 综合评分）；
3) 综合评分最高者为最优轮次 → 写入 config/tuning_rounds.json（metrics/score/rank/best/final）
   并同步 config/factor_weights.json（version = weights-<key>，即最终执行参数）；
4) 输出摘要并（可选）写 $GITHUB_OUTPUT，供工作流决定是否重算打分/权重历史/部署。

运行示例：
  python scripts/ai_tune_eval.py --weights-file data/reports/tune_candidate.json \\
      --meta-file data/reports/tune_meta.json --key v1.5 --github-output "$GITHUB_OUTPUT"
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, ".")

from quantlab import tuning as T  # noqa: E402
from quantlab.backtest import BacktestConfig, load_market_panel  # noqa: E402
from quantlab.data import store  # noqa: E402


def _read_json_arg(path: str | None, inline: str | None, default):
    if path:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    if inline:
        return json.loads(inline)
    return default


def _write_output(path: str | None, pairs: dict) -> None:
    if not path:
        return
    lines = "".join(f"{k}={v}\n" for k, v in pairs.items())
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="AI 调参候选轮次评估（真实回测）")
    ap.add_argument("--weights-file", default=None, help="候选权重 JSON 文件（{因子key: 权重} 或 {factors:{...}}）")
    ap.add_argument("--weights-json", default=None, help="候选权重 JSON 字符串")
    ap.add_argument("--meta-file", default=None, help="轮次元信息 JSON 文件（label/note/request/model/summary/proposals）")
    ap.add_argument("--key", default=None, help="期望的轮次 key（如 v1.5）；已被占用时自动分配下一个")
    ap.add_argument("--label", default=None)
    ap.add_argument("--note", default=None)
    ap.add_argument("--source", default="ai", help="manual | ai")
    ap.add_argument("--ledger", default=None, help="台账路径（默认 config/tuning_rounds.json）")
    ap.add_argument("--weights-config", default=None, help="最终权重文件路径（默认 config/factor_weights.json）")
    ap.add_argument("--github-output", default=None, help="写入 promoted/best_key 等键值对的文件（GitHub Actions $GITHUB_OUTPUT）")
    ap.add_argument("--no-write-weights", action="store_true", help="只评估不改最终权重文件（测试/预演）")
    args = ap.parse_args(argv)

    raw_weights = _read_json_arg(args.weights_file, args.weights_json, None)
    if raw_weights is None:
        print("错误：需要 --weights-file 或 --weights-json", file=sys.stderr)
        return 2
    if isinstance(raw_weights, dict) and isinstance(raw_weights.get("factors"), dict):
        raw_weights = raw_weights["factors"]
    if not isinstance(raw_weights, dict) or not raw_weights:
        print("错误：候选权重格式应为 {因子key: 权重}", file=sys.stderr)
        return 2
    weights = T._all_factor_weights(raw_weights)
    if sum(1 for v in weights.values() if v > 0) <= 0:
        print("错误：候选权重全部为 0，无法评估", file=sys.stderr)
        return 2

    meta = _read_json_arg(args.meta_file, None, {}) or {}
    ledger_path = Path(args.ledger) if args.ledger else T.LEDGER_PATH
    weights_path = Path(args.weights_config) if args.weights_config else T.WEIGHTS_PATH
    ledger = T.load_ledger(ledger_path)
    rounds = ledger.setdefault("rounds", [])
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    today = time.strftime("%Y-%m-%d")

    # 幂等 / 分配轮次
    existing = next((r for r in rounds if str(r.get("key")) == str(args.key)), None) if args.key else None
    if existing is not None:
        row = existing
    else:
        new_key = T.next_round_key(rounds, args.key)
        n = T.next_round_number(rounds)
        # 若期望 key 符合 v1.N 命名，可按 key 反推轮次号
        if args.key and str(args.key) == new_key and str(args.key).startswith("v1."):
            try:
                n = int(str(args.key).split(".")[1]) + 1
            except ValueError:
                pass
        row = {
            "round": n, "key": new_key, "label": "", "date": today, "note": "",
            "source": args.source or "ai", "regime": True, "weights": weights,
            "metrics": None, "score": None, "rank": None,
        }
        rounds.append(row)
    # 更新元信息
    row["weights"] = weights
    row.setdefault("regime", True)
    row["source"] = row.get("source") or (args.source or "ai")
    if args.label or meta.get("label"):
        row["label"] = str(args.label or meta.get("label"))
    if not row.get("label"):
        row["label"] = f"第{row.get('round')}轮 · AI 调参"
    if args.note or meta.get("note"):
        row["note"] = str(args.note or meta.get("note"))
    if not row.get("date"):
        row["date"] = today
    ai_meta = {}
    for k in ("request", "model", "summary", "proposals", "created_at", "tokens", "provider"):
        if k in meta and meta[k] not in (None, ""):
            ai_meta[k] = meta[k]
    if ai_meta:
        row["ai"] = ai_meta
    row["evaluated_at"] = now

    # 真实回测评估
    orig = json.loads(json.dumps(ledger))
    was_evaluated = T.ledger_fully_evaluated(orig)
    conn = store.connect("data/quant.db")
    try:
        try:
            imported_rows = int(conn.execute("SELECT COUNT(*) FROM imported_data").fetchone()[0])
        except Exception:  # noqa: BLE001 - 无该表视为无外部数据
            imported_rows = 0
        degraded = bool(was_evaluated and imported_rows == 0 and str(args.source) == "ai")
        cfg = BacktestConfig()
        print("loading market panel ...", flush=True)
        panel = load_market_panel(conn, cfg, progress=lambda m: print(m, flush=True))
        sched, _split = T.schedule_and_split(panel, cfg)
        summary, _ = T.evaluate_rounds(
            panel, sched, cfg, ledger, progress=lambda m: print(m, flush=True),
            weights_path=weights_path,
            write_weights=(not degraded and not args.no_write_weights),
            keep_results=False,
        )
    finally:
        conn.close()

    if degraded:
        # 云端/本机若缺少外部导入数据（资金流/龙虎榜/两融/财务/概念历史），历史轮次的外部因子覆盖会降级：
        # 保留台账已有的全量评估结论（最优/最终参数不变），仅记录本轮候选在缺数据环境下的参考指标，
        # 避免用不完整数据覆盖最终执行参数。
        orig_rows = {str(r.get("key")): r for r in (orig.get("rounds") or [])}
        cand_key = str(row.get("key"))
        for r in ledger["rounds"]:
            k = str(r.get("key"))
            if k != cand_key and k in orig_rows:
                r.clear()
                r.update(json.loads(json.dumps(orig_rows[k])))
        cand = next((r for r in ledger["rounds"] if str(r.get("key")) == cand_key), row)
        cand["degraded_eval"] = True
        cand["eval_note"] = (
            "云端评估环境缺少外部导入数据（资金流/龙虎榜/两融/财务/概念历史均为 0 行），相关因子按覆盖降级；"
            "本轮指标仅供参考，未参与最优轮次评选、未改变最终执行参数。建议在有完整数据的本机运行 "
            "python scripts/ai_tune_eval.py 复核。"
        )
        row = cand
        ledger["best_key"] = orig.get("best_key")
        ledger["final_key"] = orig.get("final_key")
        ledger["updated_at"] = today
        T.save_ledger(ledger, ledger_path)
        best_row = next((r for r in ledger["rounds"] if str(r.get("key")) == str(orig.get("best_key"))), None)
        best_key_out = orig.get("best_key")
        best_round_out = best_row.get("round") if best_row else None
        best_score_out = best_row.get("score") if best_row else None
        promoted = False
        rows_out = T.ledger_evaluation_rows(ledger)
        eval_degraded = True
    else:
        ledger["updated_at"] = today
        T.save_ledger(ledger, ledger_path)
        best_key_out = summary.get("best_key")
        best_round_out = summary.get("best_round")
        best_score_out = summary.get("best_score")
        promoted = bool(best_key_out == row.get("key"))
        rows_out = summary.get("rounds")
        eval_degraded = False

    result = {
        "round_key": row.get("key"),
        "round": row.get("round"),
        "label": row.get("label"),
        "evaluated_at": now,
        "score": row.get("score"),
        "rank": row.get("rank"),
        "best_key": best_key_out,
        "best_round": best_round_out,
        "best_score": best_score_out,
        "promoted": promoted,
        "degraded": eval_degraded,
        "weights_written": bool(promoted and not args.no_write_weights),
        "metrics": row.get("metrics"),
        "eval_note": row.get("eval_note") or None,
        "rows": rows_out,
    }
    print(json.dumps(result, ensure_ascii=False, indent=1))
    _write_output(args.github_output, {
        "promoted": "true" if promoted else "false",
        "best_key": best_key_out or "",
        "round_key": row.get("key") or "",
        "round_number": row.get("round") or "",
        "score": row.get("score") if row.get("score") is not None else "",
        "degraded": "true" if eval_degraded else "false",
        "promoted_flag": "1" if promoted and not args.no_write_weights else "0",
    })
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
