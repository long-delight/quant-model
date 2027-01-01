# -*- coding: utf-8 -*-
"""调参台账/综合评估/最终参数（quantlab/tuning.py）与 market_brief 协议、web_build 导出测试。"""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from quantlab import tuning as T
from quantlab.ai import protocol as AIP
from quantlab.backtest import sampled_window_start

ROOT = Path(__file__).resolve().parents[1]


def _mk_metrics(ann, ex, win, exwin, mdd, sharpe):
    return {
        "annualized_return": ann, "excess_annualized_return": ex,
        "daily_win_rate": win, "excess_daily_win_rate": exwin,
        "max_drawdown": mdd, "sharpe": sharpe,
        "total_return": ann, "annualized_vol": 0.2, "information_ratio": 0.5,
        "benchmark_annualized_return": 0.01, "benchmark_total_return": 0.03,
    }


class TestTuningMath(unittest.TestCase):
    def test_sampled_window_start_alignment(self):
        # 曲线采样网格：2017-05-05 起每 5 个交易日；末日 2026-12-25 倒推 3 年 → 2023-12-25
        import datetime as dt
        dates = []
        d = dt.date(2017, 5, 5)
        while d <= dt.date(2026, 12, 25):
            if d.weekday() < 5:
                dates.append(d.isoformat())
            d += dt.timedelta(days=1)
        win = sampled_window_start(dates, years=3, step=5)
        self.assertIsNotNone(win)
        self.assertGreaterEqual(win, "2023-12-25")
        idx = dates.index(win)
        self.assertEqual(idx % 5, 0, "窗口起点应落在采样网格（每 5 个交易日）上")
        self.assertLess(idx, 5 + dates.index("2023-12-25"))
        # 与前端算法（窗口起点 >= 倒推日期的第一个采样点）一致
        first = next(i for i, x in enumerate(dates) if x >= "2023-12-25")
        snapped = ((first + 4) // 5) * 5
        self.assertEqual(win, dates[snapped])

    def test_window_start_date(self):
        self.assertEqual(T.window_start_date("2026-12-25"), "2023-12-25")
        self.assertEqual(T.window_start_date("2024-02-29"), "2021-02-28")

    def test_score_rounds_ranking_and_best(self):
        rows = [
            {"key": "a", "metrics": _mk_metrics(0.05, 0.02, 0.50, 0.48, -0.30, 0.3)},
            {"key": "b", "metrics": _mk_metrics(0.10, 0.06, 0.55, 0.52, -0.20, 0.6)},
            {"key": "c", "metrics": _mk_metrics(0.08, 0.08, 0.54, 0.53, -0.25, 0.55)},
            {"key": "pending", "metrics": None},
        ]
        T.score_rounds(rows)
        self.assertEqual(rows[0]["rank"], 3)
        self.assertEqual(rows[1]["rank"], 1)
        self.assertTrue(rows[1]["is_best"])
        self.assertLess(rows[0]["score"], rows[2]["score"])
        self.assertLess(rows[2]["score"], rows[1]["score"])
        self.assertIsNone(rows[3]["score"])
        self.assertFalse(rows[3]["is_best"])
        self.assertEqual(T.pick_best(rows)["key"], "b")

    def test_score_rounds_equal_values(self):
        m = _mk_metrics(0.05, 0.02, 0.50, 0.48, -0.30, 0.3)
        rows = [{"key": "a", "metrics": dict(m)}, {"key": "b", "metrics": dict(m)}]
        T.score_rounds(rows)
        self.assertEqual(rows[0]["score"], rows[1]["score"])
        best = T.pick_best(rows)
        self.assertIn(best["key"], ("a", "b"))

    def test_key_naming_and_next_key(self):
        self.assertEqual(T.key_for_round(1), "v1.0")
        self.assertEqual(T.key_for_round(6), "v1.5")
        self.assertEqual(T.key_for_round(11), "v2.0")
        rounds = [{"key": "v1.4", "round": 5}]
        self.assertEqual(T.next_round_key(rounds, "v1.5"), "v1.5")
        self.assertEqual(T.next_round_key(rounds, "v1.4"), "v1.5")

    def test_apply_evaluation_promotes_better_candidate(self):
        with tempfile.TemporaryDirectory() as td:
            ledger_p = Path(td) / "tuning_rounds.json"
            weights_p = Path(td) / "factor_weights.json"
            ledger = {
                "version": "tuning-v1", "rule": copy.deepcopy(T.DEFAULT_RULE),
                "rounds": [
                    {"round": 1, "key": "v1.0", "label": "r1", "date": "2026-12-31", "weights": {"momentum": 0.5}, "regime": False},
                    {"round": 2, "key": "v1.1", "label": "r2", "date": "2026-12-31", "weights": {"momentum": 1.0}, "regime": True},
                ],
            }
            T.save_ledger(ledger, ledger_p)
            metrics = {
                "v1.0": _mk_metrics(0.05, 0.02, 0.50, 0.48, -0.30, 0.3),
                "v1.1": _mk_metrics(0.12, 0.09, 0.54, 0.52, -0.18, 0.7),
            }
            # 先写权重为 v1.0 → 选优后会提升为 v1.1
            T.write_final_weights(ledger["rounds"][0], ledger["rule"], weights_p, updated_at="t0")
            self.assertTrue(T.weights_match({"momentum": 0.5}, weights_p))
            ledger2 = copy.deepcopy(ledger)
            summary = T.apply_evaluation(ledger2, metrics, weights_path=weights_p, updated_at="t1")
            self.assertEqual(summary["best_key"], "v1.1")
            self.assertEqual(summary["best_round"], 2)
            self.assertTrue(summary["promoted"])
            self.assertEqual(ledger2["final_key"], "v1.1")
            self.assertTrue(T.weights_match({"momentum": 1.0}, weights_p))
            doc = json.loads(weights_p.read_text(encoding="utf-8"))
            self.assertEqual(doc["version"], "weights-v1.1")
            self.assertEqual(doc["factors"]["momentum"], 1.0)
            # 再次评估：已与配置一致 → 不再重复 promoted
            s2 = T.apply_evaluation(copy.deepcopy(ledger2), metrics, weights_path=weights_p, updated_at="t2")
            self.assertFalse(s2["promoted"])

    def test_apply_evaluation_keeps_best_when_candidate_worse(self):
        with tempfile.TemporaryDirectory() as td:
            weights_p = Path(td) / "factor_weights.json"
            ledger = {
                "version": "tuning-v1", "rule": copy.deepcopy(T.DEFAULT_RULE),
                "rounds": [
                    {"round": 1, "key": "v1.0", "label": "r1", "weights": {"momentum": 1.0}},
                    {"round": 2, "key": "v1.1", "label": "r2", "weights": {"momentum": 0.4}},
                ],
            }
            T.write_final_weights(ledger["rounds"][0], ledger["rule"], weights_p, updated_at="t0")
            metrics = {
                "v1.0": _mk_metrics(0.15, 0.10, 0.55, 0.53, -0.15, 0.85),
                "v1.1": _mk_metrics(0.06, 0.02, 0.50, 0.48, -0.28, 0.35),
            }
            summary = T.apply_evaluation(ledger, metrics, weights_path=weights_p, updated_at="t1")
            self.assertEqual(summary["best_key"], "v1.0")
            self.assertFalse(T.weights_match({"momentum": 0.4}, weights_p))
            self.assertTrue(T.weights_match({"momentum": 1.0}, weights_p))

    def test_write_final_weights_fills_all_factors(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "w.json"
            row = {"key": "v1.5", "round": 6, "label": "第6轮 · AI 调参", "date": "2027-01-01",
                   "weights": {"momentum": 1.2, "lower_shadow": 0.0}, "score": 92.0,
                   "metrics": {"annualized_return": 0.17, "daily_win_rate": 0.53}}
            doc = T.write_final_weights(row, T.DEFAULT_RULE, p, updated_at="2027-01-01 10:00:00")
            self.assertEqual(doc["version"], "weights-v1.5")
            self.assertEqual(doc["selected_key"], "v1.5")
            self.assertEqual(doc["selected_round"], 6)
            self.assertEqual(doc["factors"]["momentum"], 1.2)
            self.assertEqual(doc["factors"]["lower_shadow"], 0.0)
            # 因子库内全部因子均写入（缺失=0）
            from quantlab.factors import get_factors
            for f in get_factors():
                self.assertIn(f.key, doc["factors"])
            self.assertEqual(T._all_factor_weights({"momentum": 5})["momentum"], 2.0)
            self.assertEqual(T._all_factor_weights({"momentum": -1})["momentum"], 0.0)
            self.assertEqual(T._all_factor_weights({})["momentum"], 0.0)


class TestLedgerSeed(unittest.TestCase):
    def test_seed_ledger_valid_and_consistent(self):
        ledger = T.load_ledger()
        self.assertEqual(ledger.get("version"), "tuning-v1")
        rounds = ledger["rounds"]
        self.assertGreaterEqual(len(rounds), 5)
        keys = [r["key"] for r in rounds]
        self.assertEqual(keys[:5], ["v1.0", "v1.1", "v1.2", "v1.3", "v1.4"])
        for r in rounds:
            self.assertIn("weights", r)
            self.assertTrue(r["weights"])
            self.assertIn("label", r)
            self.assertIn("regime", r)
        # 现行配置应与台账中某一轮权重一致（默认 v1.4）
        cur = json.loads((ROOT / "config" / "factor_weights.json").read_text(encoding="utf-8"))
        matched = [r["key"] for r in rounds if T.weights_match(r["weights"])]
        self.assertIn("v1.4", matched, f"config/factor_weights.json 版本 {cur.get('version')} 应匹配台账某轮")

    def test_rule_weights_sum_to_one(self):
        rule = T.load_ledger()["rule"]
        self.assertAlmostEqual(sum(rule["weights"].values()), 1.0, places=6)
        for k in rule["weights"]:
            self.assertIn(k, T.METRIC_LABELS)

    def test_build_tuning_payload_merges_eval_rows(self):
        from quantlab.web_build import build_tuning_payload
        wh = {
            "evaluation": {
                "best_key": "v1.4", "final_key": "v1.4", "best_round": 5,
                "rows": [
                    {"round": 5, "key": "v1.4", "label": "第5轮 · 现行权重", "date": "2026-12-31",
                     "score": 90.98, "rank": 1, "is_best": True,
                     "metrics": _mk_metrics(0.16, 0.11, 0.52, 0.51, -0.18, 0.82)},
                ],
            },
            "versions": [{"key": "v1.4", "metrics": {"annualized_return": 0.11}, "window_metrics": {}}],
            "final": {"key": "v1.4", "matches_config": True, "config_version": "weights-v1.4", "weights": {}},
        }
        out = build_tuning_payload(wh)
        self.assertTrue(out["available"])
        self.assertEqual(out["best_key"], "v1.4")
        self.assertEqual(out["final"]["matches_config"], True)
        row = next(r for r in out["rounds"] if r["key"] == "v1.4")
        led = T.load_ledger()
        v14 = next(r for r in led["rounds"] if r["key"] == "v1.4")
        # 台账已含评估时以台账为准（评估结论不被临时 wh 覆盖）
        self.assertEqual(row["score"], v14["score"])
        self.assertAlmostEqual(row["metrics"]["annualized_return"], v14["metrics"]["annualized_return"])
        self.assertTrue(row["is_best"])
        self.assertIn("degraded_eval", row)
        self.assertIn("rule", out)
        # 未评估过的台账（无 metrics/score）才回退使用 weight_history 评估行
        wh2 = {"evaluation": {"best_key": "v1.4", "rows": [
            {"round": 5, "key": "v1.4", "score": 77.7, "rank": 1, "is_best": True,
             "metrics": _mk_metrics(0.10, 0.05, 0.51, 0.50, -0.20, 0.5)},
        ]}}
        orig_load = T.load_ledger
        try:
            T.load_ledger = lambda path=None: {"version": "tuning-v1", "rule": copy.deepcopy(T.DEFAULT_RULE),
                                               "rounds": [{"round": 5, "key": "v1.4", "label": "x", "weights": {"momentum": 1.0}}]}
            out2 = build_tuning_payload(wh2)
        finally:
            T.load_ledger = orig_load
        row2 = next(r for r in out2["rounds"] if r["key"] == "v1.4")
        self.assertEqual(row2["score"], 77.7)
        self.assertAlmostEqual(row2["metrics"]["annualized_return"], 0.10)


class TestMarketBriefProtocol(unittest.TestCase):
    def _payload(self):
        return {
            "as_of": "2027-01-01", "trade_date": "2026-12-31",
            "session": {"date": "2027-01-01", "slot": "14:30", "slot_label": "盘中"},
            "realtime": {"available": True, "indices": [{"name": "上证指数", "pct": 0.76}],
                         "breadth": {"up": 3000, "down": 2000}},
            "news": [{"id": "em-123", "date": "2027-01-01", "title": "快讯"}],
        }

    def _good(self):
        return {
            "summary": "市场震荡走强。",
            "key_points": ["上证指数涨 0.76%", "上涨家数占优", "成交额放大"],
            "suggestions": ["关注领涨板块持续性", "留意成交额变化"],
            "risks": ["盘中数据存在回落风险"],
            "data_gaps": ["无"],
            "citations": [{"claim": "上证指数涨 0.76%", "refs": ["realtime.indices[0].pct"]},
                          {"claim": "快讯", "refs": ["news:em-123"]}],
            "compliance": "本内容仅基于给定数据的研究摘要，不构成投资建议",
        }

    def test_protocol_declares_task(self):
        p = AIP.load_protocol(refresh=True)
        self.assertIn("market_brief", p["tasks"])
        spec = p["tasks"]["market_brief"]
        self.assertIn("suggestions", " ".join(spec["output_spec"]))
        self.assertEqual(spec["max_items"]["suggestions"], 5)
        self.assertTrue(any("market_brief" in x for x in p["roles"]["allowed_tasks"]))
        self.assertEqual(int(p["validation"]["max_payload_chars"]), 6000)
        # 提案/自动分析任务单独放宽载荷上限（含调参历史与额外需求）
        self.assertGreaterEqual(int(p["tasks"]["factor_proposal"]["max_payload_chars"]), 12000)
        self.assertGreaterEqual(int(p["tasks"]["market_brief"]["max_payload_chars"]), 8000)

    def test_validate_market_brief(self):
        payload = self._payload()
        res = AIP.validate_output("market_brief", self._good(), payload)
        self.assertEqual(res["errors"], [])
        self.assertTrue(res["ok"])
        # 缺 suggestions / 空 suggestions
        bad = self._good()
        bad.pop("suggestions")
        self.assertTrue(any("suggestions" in e for e in AIP.validate_output("market_brief", bad, payload)["errors"]))
        bad2 = self._good(); bad2["suggestions"] = []
        self.assertTrue(any("suggestions" in e for e in AIP.validate_output("market_brief", bad2, payload)["errors"]))
        # 引用不存在
        bad3 = self._good(); bad3["citations"] = [{"claim": "x", "refs": ["realtime.indices[0].nope"]}]
        self.assertTrue(any("citations" in e for e in AIP.validate_output("market_brief", bad3, payload)["errors"]))
        # 合规声明必须固定
        bad4 = self._good(); bad4["compliance"] = "不构成投资建议"
        self.assertTrue(any("compliance" in e for e in AIP.validate_output("market_brief", bad4, payload)["errors"]))
        # 风险词只提示不拒绝
        good_risk = self._good(); good_risk["risks"] = ["示例：保证收益"]
        out = AIP.validate_output("market_brief", good_risk, payload)
        self.assertTrue(out["ok"])
        self.assertTrue(out["warnings"])

    def test_web_protocol_assets_include_market_brief(self):
        with tempfile.TemporaryDirectory() as td:
            AIP.write_protocol_assets(Path(td))
            txt = (Path(td) / "ai_protocol.js").read_text(encoding="utf-8")
            self.assertIn("market_brief", txt)
            js = json.loads((Path(td) / "ai_protocol.json").read_text(encoding="utf-8"))
            self.assertIn("market_brief", js["tasks"])


if __name__ == "__main__":
    unittest.main()
