"""单元测试：因子的基本范围、方向与不抛错；不访问网络。"""
import unittest

import numpy as np
import pandas as pd

from quantlab.factors import REGISTRY, compute_factors


def make_bars(closes, volume=None, spread=0.02):
    n = len(closes)
    closes = np.asarray(closes, dtype=float)
    if volume is None:
        volume = np.full(n, 1_000_000.0)
    df = pd.DataFrame(
        {
            "trade_date": pd.period_range("2025-01-01", periods=n, freq="D").astype(str),
            "open": closes * (1 - 0.003),
            "close": closes,
            "high": closes * (1 + spread / 2),
            "low": closes * (1 - spread / 2),
            "volume": np.asarray(volume, dtype=float),
            "amount": closes * np.asarray(volume, dtype=float),
            "turnover": np.full(n, 0.01),
        }
    )
    return df


class TestFactorLibrary(unittest.TestCase):
    def test_registry_has_initial_batch(self):
        self.assertGreaterEqual(len(REGISTRY), 18)
        for key in (
            "position", "volume", "momentum", "volatility", "bias", "oversold",
            "trend", "trend_stock", "price_volume", "lower_shadow",
            "ma5_pressure_days", "reversion20", "low_vol", "pv_corr",
            "vol_shrink", "ret5_rev", "low_upper_shadow", "amp_compress",
        ):
            self.assertIn(key, REGISTRY)

    def test_all_factors_computable_on_long_series(self):
        rng = np.random.default_rng(42)
        rets = rng.normal(0.0005, 0.02, 140)
        closes = 10 * np.cumprod(1 + rets)
        df = make_bars(closes, volume=1_000_000 * (1 + rng.normal(0, 0.2, 140)))
        vals = compute_factors(df)
        self.assertEqual(set(vals), set(REGISTRY))
        # v0.17：导入数据因子（fund_flow/lhb_*/margin_mood/growth/quality/concept_heat）
        # 在未导入数据时合法返回 None（权重自动降级），不要求非空
        import_optional = {
            "fund_flow", "lhb_count", "lhb_net_buy", "margin_mood", "growth", "quality", "concept_heat",
        }
        for key, val in vals.items():
            if key in import_optional:
                continue
            self.assertIsNotNone(val, f"{key} 不应为 None")
        for key in ("position", "volume", "momentum", "volatility", "oversold"):
            self.assertGreaterEqual(vals[key], 0.0, key)
            self.assertLessEqual(vals[key], 100.0, key)
        # v0.16：bias 改为 MA60 连续乖离，可为负；新因子不强制 0~100 截断
        self.assertIsInstance(vals["bias"], float)
        self.assertGreaterEqual(vals["ma5_pressure_days"], 0.0)

    def test_position_direction(self):
        up = make_bars(np.linspace(10, 20, 90))
        down = make_bars(np.linspace(20, 10, 90))
        pos_up = compute_factors(up)["position"]
        pos_down = compute_factors(down)["position"]
        self.assertLess(pos_up, 10, "持续上涨应处于 60 日高位，position 分应低")
        self.assertGreater(pos_down, 90, "持续下跌应处于 60 日低位，position 分应高")

    def test_oversold_rsi(self):
        down = make_bars(np.linspace(20, 10, 30))
        up = make_bars(np.linspace(10, 20, 30))
        self.assertGreater(compute_factors(down)["oversold"], 70)
        self.assertLess(compute_factors(up)["oversold"], 30)

    def test_ma5_pressure_days(self):
        # 先上涨后连续下跌，最新应处于 MA5 下方
        closes = np.concatenate([np.linspace(10, 15, 30), np.linspace(15, 11, 12)])
        df = make_bars(closes)
        vals = compute_factors(df)
        self.assertGreaterEqual(vals["ma5_pressure_days"], 5)
        # 持续上涨时应在 MA5 上方
        up = make_bars(np.linspace(10, 20, 80))
        self.assertEqual(compute_factors(up)["ma5_pressure_days"], 0.0)

    def test_short_series_returns_none(self):
        df = make_bars(np.linspace(10, 11, 10))
        vals = compute_factors(df)
        self.assertIsNone(vals["position"])
        self.assertIsNone(vals["momentum"])

    def test_lower_shadow_detection(self):
        n = 25
        closes = np.full(n, 10.0)
        df = make_bars(closes, spread=0.0)
        # 构造 5 天长下影线：低点 9.0，开盘 9.95，收盘 10.1（收阳收回）
        for i in range(-5, 0):
            df.loc[df.index[i], "open"] = 9.95
            df.loc[df.index[i], "close"] = 10.1
            df.loc[df.index[i], "low"] = 9.0
            df.loc[df.index[i], "high"] = 10.15
        # 其余天普通小阳线，避免影响计数
        df["open"] = df["open"].where(df["open"] != 10.0, 9.95)
        df["close"] = df["close"].where(df["close"] != 10.0, 10.1)
        df["high"] = df["high"].where(df["high"] != 10.0, 10.15)
        df["low"] = df["low"].where(df["low"] != 10.0, 9.95)
        vals = compute_factors(df)
        # v0.16：探底回升改为近20日下影线占振幅比例的均值（连续 0~1），不再是天数×25
        self.assertGreater(vals["lower_shadow"], 0.2)
        self.assertLessEqual(vals["lower_shadow"], 1.0)


if __name__ == "__main__":
    unittest.main()
