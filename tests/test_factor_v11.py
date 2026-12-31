"""v0.16 因子第一版优化：5 个参数调整 + 6 个新增参考因子 + 证据权重配置的单元测试。"""
import json
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from quantlab.config import WEIGHTS_PATH, V2_WEIGHTS_PATH
from quantlab.factor_panel import compute_factor_arrays
from quantlab.factors import REGISTRY, compute_factors, get_factors
from quantlab.factors.library import PLANNED_FACTORS

ROOT = Path(__file__).resolve().parent.parent
NEW_KEYS = ("vol_stability", "max_ret", "amihud", "neg_skew", "overnight", "low_turnover")
ADJ_KEYS = ("bias", "oversold", "lower_shadow", "vol_shrink", "amp_compress")
WEAK_KEYS = ("volume", "momentum", "trend", "trend_stock", "price_volume", "ma5_pressure_days")


def bars(closes, *, high=None, low=None, open_=None, volume=None, amount=None, turnover=None):
    closes = np.asarray(closes, dtype=float)
    n = len(closes)
    open_ = closes if open_ is None else np.asarray(open_, dtype=float)
    high = closes * 1.01 if high is None else np.asarray(high, dtype=float)
    low = closes * 0.99 if low is None else np.asarray(low, dtype=float)
    volume = np.full(n, 1_000_000.0) if volume is None else np.asarray(volume, dtype=float)
    amount = closes * volume if amount is None else np.asarray(amount, dtype=float)
    turnover = np.full(n, 0.01) if turnover is None else np.asarray(turnover, dtype=float)
    return pd.DataFrame({
        "trade_date": pd.bdate_range("2025-01-01", periods=n).strftime("%Y-%m-%d"),
        "open": open_, "high": high, "low": low, "close": closes,
        "volume": volume, "amount": amount, "turnover": turnover,
    })


class RegistryAndWeightsTests(unittest.TestCase):
    def test_registry_counts_and_new_keys(self):
        # v0.17：v1 注册 34 个（24 基线 + 10 新增）；v2 定义保持 24 个实验口径
        self.assertEqual(len(get_factors()), 34)
        self.assertEqual(len(get_factors("v2")), 24)
        for k in NEW_KEYS:
            self.assertIn(k, REGISTRY)
            self.assertEqual(REGISTRY[k].direction, 1, f"{k} 应按正 IC 方向计分")
        # v0.17 新增：涨停/连板方向为 -1（IC 证据：低涨停频次更优）
        for k in ("limit_up_cnt", "limit_streak"):
            self.assertEqual(REGISTRY[k].direction, -1)
        # v0.18：抓取数据 IC 证据——lhb_net_buy 方向改 -1（净买入越多短期越退潮）
        for k in ("low_downside_vol", "fund_flow", "growth", "quality", "concept_heat"):
            self.assertEqual(REGISTRY[k].direction, 1)
        for k in ("lhb_count", "lhb_net_buy", "margin_mood"):
            self.assertEqual(REGISTRY[k].direction, -1)

    def test_planned_list_prunes_implemented_and_keeps_data_gaps(self):
        planned = {x["key"] for x in PLANNED_FACTORS}
        for k in ("vol_stability", "neg_skew20", "amihud_illiq", "overnight_momentum"):
            self.assertNotIn(k, planned)
        # v0.17：资金流/龙虎榜/融资/财务/概念热度已实现并从规划清单移除
        for k in ("fund_flow", "dragon_tiger", "fundamental", "margin_risk", "sector_catchup", "low_downside_vol"):
            self.assertNotIn(k, planned)
        # 仍缺定义/数据的保留在规划清单
        for k in ("control", "first_board", "dragon_pullback", "size_elasticity"):
            self.assertIn(k, planned)

    def test_weights_config_and_v2(self):
        cfg = json.loads(WEIGHTS_PATH.read_text(encoding="utf-8"))
        w = cfg["factors"]
        self.assertEqual(set(w), set(REGISTRY))
        self.assertEqual(len(w), 34)
        self.assertTrue(all(float(v) >= 0 for v in w.values()))
        # 证据权重：方向与 IC 相反的 6 个因子降到下限
        for k in WEAK_KEYS:
            self.assertLessEqual(float(w[k]), 0.55, k)
        # 风险倾斜：低波/防彩票/低偏度高权重
        for k in ("low_vol", "max_ret", "neg_skew", "vol_stability", "pv_corr"):
            self.assertGreaterEqual(float(w[k]), 1.5, k)
        # v0.18 最终权重（weights-v1.4，变体扫描择优）
        self.assertEqual(float(w["limit_up_cnt"]), 1.0)
        self.assertEqual(float(w["limit_streak"]), 0)
        self.assertEqual(float(w["low_downside_vol"]), 0)
        self.assertEqual(float(w["lhb_count"]), 1.0)
        self.assertEqual(float(w["lhb_net_buy"]), 1.0)
        # 覆盖偏差/IC 不稳的导入数据因子默认关闭（因子保留，数据齐备后可手动开启）
        for k in ("fund_flow", "margin_mood", "growth", "quality", "concept_heat"):
            self.assertEqual(float(w[k]), 0, k)
        self.assertEqual(cfg.get("version"), "weights-v1.4")
        v2 = json.loads(V2_WEIGHTS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(len(v2["factors"]), 24)
        self.assertTrue(all(abs(float(v) - 1.0) < 1e-9 for v in v2["factors"].values()))
        self.assertGreater(sum(float(v) for v in w.values()), 10.0)

    def test_param_adjusted_metadata(self):
        bias = REGISTRY["bias"]
        self.assertEqual(bias.min_bars, 60)
        self.assertIn("MA60", bias.formula)
        self.assertEqual(REGISTRY["oversold"].min_bars, 26)
        self.assertIn("RSI24", REGISTRY["oversold"].label)
        self.assertEqual(REGISTRY["vol_shrink"].min_bars, 70)
        self.assertIn("前60日", REGISTRY["vol_shrink"].formula)
        self.assertEqual(REGISTRY["amp_compress"].min_bars, 120)
        self.assertIn("120", REGISTRY["amp_compress"].formula)
        for k, mb in (("vol_stability", 20), ("max_ret", 21), ("amihud", 21), ("neg_skew", 61), ("overnight", 61), ("low_turnover", 20)):
            self.assertEqual(REGISTRY[k].min_bars, mb, k)


class AdjustedFactorBehaviourTests(unittest.TestCase):
    def test_bias_ma60_continuous(self):
        down = bars(np.linspace(20, 10, 80))
        up = bars(np.linspace(10, 20, 80))
        b_down = compute_factors(down)["bias"]
        b_up = compute_factors(up)["bias"]
        self.assertGreater(b_down, 0.0, "持续下跌应低于 MA60（正乖离/超跌）")
        self.assertLess(b_up, 0.0, "持续上涨应高于 MA60（连续负值，不截断为 0）")

    def test_oversold_rsi24(self):
        down = bars(np.linspace(20, 10, 60))
        up = bars(np.linspace(10, 20, 60))
        self.assertGreater(compute_factors(down)["oversold"], 55.0)
        self.assertLess(compute_factors(up)["oversold"], 45.0)

    def test_lower_shadow_continuous_ratio(self):
        n = 30
        close = np.full(n, 10.0)
        open_ = np.full(n, 9.9)
        high = np.full(n, 10.1)
        low = np.full(n, 9.8)
        # 最近 5 天：下影线长（low=9.0），实体小
        low[-5:] = 9.0
        vals = compute_factors(bars(close, high=high, low=low, open_=open_))["lower_shadow"]
        self.assertGreater(vals, 0.3)
        self.assertLessEqual(vals, 1.0)
        flat = compute_factors(bars(np.full(n, 10.0), high=np.full(n, 10.1), low=np.full(n, 9.9), open_=np.full(n, 10.0)))["lower_shadow"]
        self.assertLess(vals, 1.0)
        self.assertGreater(flat, 0.0)

    def test_vol_shrink_and_amp_min_bars(self):
        c = np.linspace(10, 12, 130)
        self.assertIsNone(compute_factors(bars(c[:69]))["vol_shrink"])
        self.assertIsNotNone(compute_factors(bars(c[:70]))["vol_shrink"])
        self.assertIsNone(compute_factors(bars(c[:119]))["amp_compress"])
        self.assertIsNotNone(compute_factors(bars(c[:120]))["amp_compress"])


class NewFactorTests(unittest.TestCase):
    def test_vol_stability_prefers_stable_volume(self):
        c = np.linspace(10, 11, 40)
        stable = bars(c, volume=np.full(40, 1_000_000.0))
        choppy = bars(c, volume=np.where(np.arange(40) % 2 == 0, 3_000_000.0, 300_000.0))
        vs = compute_factors(stable)["vol_stability"]
        vc = compute_factors(choppy)["vol_stability"]
        self.assertAlmostEqual(vs, 0.0, places=9)
        self.assertLess(vc, 0.0)
        self.assertGreater(vs, vc)

    def test_max_ret_penalises_lottery_day(self):
        base = np.full(40, 10.0)
        calm = bars(base)
        jump = base.copy(); jump[-5] = 11.0  # 单日 +10%
        a = compute_factors(calm)["max_ret"]
        b = compute_factors(bars(jump))["max_ret"]
        self.assertAlmostEqual(a, 0.0, places=9)
        self.assertLess(b, -0.05, "出现 +10% 单日暴涨后 max_ret 应明显为负")
        self.assertGreater(a, b)

    def test_amihud_illiquidity(self):
        c = np.linspace(10, 12, 40)
        liquid = bars(c, amount=np.full(40, 1e9))
        illiquid = bars(c, amount=np.full(40, 1e7))
        a = compute_factors(liquid)["amihud"]
        b = compute_factors(illiquid)["amihud"]
        self.assertGreater(a, 0.0)
        self.assertAlmostEqual(b / a, 100.0, delta=1.0)

    def test_neg_skew_sign(self):
        rng = np.random.default_rng(0)
        r = rng.normal(0.0, 0.01, 80)
        r[40] = -0.08  # 左尾 → 负偏度 → neg_skew 为正
        c1 = 10 * np.cumprod(1 + r)
        r2 = rng.normal(0.0, 0.01, 80)
        r2[40] = 0.08  # 右尾 → 正偏度 → neg_skew 为负
        c2 = 10 * np.cumprod(1 + r2)
        v1 = compute_factors(bars(c1))["neg_skew"]
        v2 = compute_factors(bars(c2))["neg_skew"]
        self.assertGreater(v1, v2)

    def test_overnight_gap(self):
        c = np.full(80, 10.0)
        flat_open = np.full(80, 10.0)
        up_open = np.full(80, 10.2); up_open[0] = 10.0  # 每日高开 2%
        v_flat = compute_factors(bars(c, open_=flat_open))["overnight"]
        v_up = compute_factors(bars(c, open_=up_open))["overnight"]
        self.assertAlmostEqual(v_flat, 0.0, places=9)
        self.assertAlmostEqual(v_up, 0.02, places=3)

    def test_low_turnover_and_missing_turnover(self):
        c = np.linspace(10, 12, 40)
        low_to = compute_factors(bars(c, turnover=np.full(40, 0.005)))["low_turnover"]
        high_to = compute_factors(bars(c, turnover=np.full(40, 0.05)))["low_turnover"]
        self.assertAlmostEqual(low_to, -0.005, places=9)
        self.assertGreater(low_to, high_to)
        df = bars(c).drop(columns=["turnover"])
        self.assertIsNone(compute_factors(df)["low_turnover"])

    def test_all_new_factors_panel_scalar_parity(self):
        rng = np.random.default_rng(9)
        n = 200
        ret = rng.normal(0.0002, 0.018, n)
        close = 10 * np.exp(np.cumsum(ret))
        open_ = close * (1 + 0.004 * rng.normal(size=n))
        high = np.maximum(open_, close) * 1.01
        low = np.minimum(open_, close) * 0.99
        volume = 1e6 * (1 + 0.3 * np.abs(rng.normal(size=n)))
        amount = close * volume
        turnover = 0.01 * (1 + 0.2 * np.abs(rng.normal(size=n)))
        df = bars(close, high=high, low=low, open_=open_, volume=volume, amount=amount, turnover=turnover)
        arrs = compute_factor_arrays(open_, high, low, close, volume, amount=amount, turnover=turnover)
        ref = compute_factors(df)
        for k in NEW_KEYS + ADJ_KEYS:
            self.assertTrue(np.isfinite(arrs[k][-1]), k)
            self.assertAlmostEqual(float(arrs[k][-1]), float(ref[k]), delta=1e-6 * max(1.0, abs(float(ref[k]))), msg=k)
        # 因果性：截断未来不改变历史
        k = 150
        part = compute_factor_arrays(open_[:k], high[:k], low[:k], close[:k], volume[:k], amount=amount[:k], turnover=turnover[:k])
        for key in arrs:
            np.testing.assert_allclose(arrs[key][:k], part[key], rtol=1e-9, atol=1e-9, equal_nan=True, err_msg=key)


if __name__ == "__main__":
    unittest.main()
