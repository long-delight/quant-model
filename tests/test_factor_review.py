"""因子复核模块测试：市场状态判定、前段定向/后段验证、候选方向组合可运行。"""
import unittest
from types import SimpleNamespace

import numpy as np
import pandas as pd

from quantlab.backtest import BacktestConfig, MarketPanel, run_phase_sensitivity, score_cross_section
from quantlab.factor_review import _regime_series, build_factor_review


def _synthetic_review_panel(T=220, N=40, seed=5):
    rng = np.random.default_rng(seed)
    cal = pd.bdate_range("2023-01-02", periods=T).strftime("%Y-%m-%d").tolist()
    anchor_idx = np.arange(61, T, 5, dtype=np.int64)
    A = len(anchor_idx)
    base = 10.0 * np.exp(np.cumsum(0.0002 + 0.012 * rng.normal(size=T)))
    close = np.tile(base[:, None], (1, N)).astype(np.float32)
    # 给每只股票一个小的固定偏移，避免因子值完全一样
    close = close * (1.0 + 0.02 * rng.normal(size=N)[None, :]).astype(np.float32)
    open_ = close.copy()
    volume = np.full((T, N), 1_000_000.0, dtype=np.float32)
    close_ffill = close.copy()
    prev_close = np.empty_like(close_ffill)
    prev_close[0, :] = close_ffill[0, :] * 0.99
    prev_close[1:, :] = close_ffill[:-1, :]
    bench = (4000.0 * np.exp(np.cumsum(0.0003 + 0.008 * rng.normal(size=T)))).astype(float)
    raw = rng.standard_normal((A, N, 2)).astype(np.float32)
    # 让每个因子有截面差异
    raw[:, :, 0] += np.linspace(-1, 1, N, dtype=np.float32)[None, :]
    raw[:, :, 1] += np.linspace(1, -1, N, dtype=np.float32)[None, :]
    panel = MarketPanel(
        calendar=cal,
        codes=[f"600{i:03d}" for i in range(N)],
        names=[f"测试{i}" for i in range(N)],
        pools=np.array(["main"] * N, dtype=object),
        is_etf=np.zeros(N, dtype=bool),
        limit_pct=np.full(N, 0.10, dtype=float),
        factor_keys=["position", "momentum"],
        directions=np.array([1, 1], dtype=np.int8),
        anchor_idx=anchor_idx,
        anchor_dates=[cal[i] for i in anchor_idx],
        raw=raw,
        open_=open_,
        close_=close,
        volume_=volume,
        close_ffill=close_ffill,
        prev_close=prev_close,
        bench_close=bench,
        bar_count_anchor=np.full((A, N), 200, dtype=np.int32),
    )
    return panel


class TestRegime(unittest.TestCase):
    def test_regime_uses_trailing_60d_band(self):
        bench = np.full(130, 100.0)
        bench[60] = 100.0
        bench[90] = 110.0     # 相对 t=30 的 100 为 +10%
        bench[120] = 90.0     # 相对 t=60 的 100 为 -10%
        obj = SimpleNamespace(bench_close=bench, anchor_idx=np.array([60, 90, 120]))
        cfg = BacktestConfig(regime_band=0.08)
        self.assertEqual(_regime_series(obj, cfg), ["side", "up", "down"])


class TestFactorReview(unittest.TestCase):
    def test_direction_flip_and_validation(self):
        panel = _synthetic_review_panel()
        cfg = BacktestConfig(top_k=5, rebalance_days=20, review_split_date=panel.anchor_dates[15])
        weights = {"position": 1.0, "momentum": 1.0}
        A, N = len(panel.anchor_dates), len(panel.codes)
        comp_eq = np.full((A, N), np.nan, dtype=np.float32)
        elig_eq = np.zeros((A, N), dtype=bool)
        for a in range(A):
            comp_eq[a], elig_eq[a] = score_cross_section(panel, a, weights, cfg)

        rng = np.random.default_rng(9)
        ic5 = np.full((A, 2), np.nan, dtype=float)
        ic5[:16, 0] = 0.06 + 0.01 * rng.normal(size=16)   # 前段正，应保持显著
        ic5[:16, 1] = -0.06 + 0.01 * rng.normal(size=16)  # 前段负，应建议反向
        ic5[16:, 0] = 0.04 + 0.01 * rng.normal(size=A - 16)   # 后段仍正
        ic5[16:, 1] = -0.04 + 0.01 * rng.normal(size=A - 16)  # 后段当前方向仍负

        review = build_factor_review(panel, ic5, weights, comp_eq, elig_eq, cfg)
        self.assertTrue(review["available"])
        self.assertEqual(review["first_period"]["n_anchors"], 16)
        self.assertEqual(review["validation_period"]["n_anchors"], A - 16)
        by_key = {f["key"]: f for f in review["factors"]}
        self.assertEqual(by_key["position"]["action"], "keep_significant")
        self.assertEqual(by_key["momentum"]["action"], "flip")
        self.assertEqual(by_key["momentum"]["suggested_direction"], -1)
        # 建议反向后，后段验证 IC 应变为正
        self.assertGreater(by_key["momentum"]["validation_suggested"]["mean_ic"], 0.0)
        self.assertGreater(by_key["position"]["validation_suggested"]["mean_ic"], 0.0)
        s = review["summary"]
        self.assertEqual(s["n_flip"], 1)
        self.assertEqual(s["n_keep_significant"], 1)
        self.assertGreater(s["validation_suggested_mean_ic"], s["validation_current_mean_ic"])
        self.assertTrue(review["candidate_backtest"]["available"])
        self.assertIn("mean_excess", review["candidate_backtest"]["current"])
        self.assertIn("mean_excess", review["candidate_backtest"]["suggested"])
        self.assertGreaterEqual(len(review["candidate_backtest"]["phases"]), 2)
        # 每个年度/市场状态字段存在
        self.assertEqual(review["years"], sorted({d[:4] for d in panel.anchor_dates}))
        self.assertIn("up", review["regime_counts"])

    def test_phase_sensitivity_runs_all_phases(self):
        panel = _synthetic_review_panel()
        cfg = BacktestConfig(top_k=5, rebalance_days=20, review_split_date=panel.anchor_dates[15])
        weights = {"position": 1.0, "momentum": 1.0}
        A, N = len(panel.anchor_dates), len(panel.codes)
        comp = np.full((A, N), np.nan, dtype=np.float32)
        elig = np.zeros((A, N), dtype=bool)
        for a in range(A):
            comp[a], elig[a] = score_cross_section(panel, a, weights, cfg)
        out = run_phase_sensitivity(panel, comp, elig, cfg)
        self.assertEqual(out["summary"]["n_phases"], 4)
        self.assertEqual(len(out["rows"]), 4)
        for r in out["rows"]:
            self.assertIn("full", r)
            self.assertIn("validation", r)
        self.assertIn("full_excess", out["summary"])
        self.assertIn("validation_excess", out["summary"])


if __name__ == "__main__":
    unittest.main()
