"""因子定义 v2：与 v1 同键同方向、连续定义正确性与因果性测试。"""
import json
import unittest

import numpy as np
import pandas as pd

from quantlab.config import V2_WEIGHTS_PATH
from quantlab.factor_panel import compute_factor_arrays
from quantlab.factors import get_factors


def _syn(n=260, seed=17):
    rng = np.random.default_rng(seed)
    close = 10.0 * np.exp(np.cumsum(0.0004 + 0.02 * rng.normal(size=n)))
    open_ = close * (1.0 + 0.008 * rng.normal(size=n))
    high = np.maximum(open_, close) * (1.0 + 0.006 * np.abs(rng.normal(size=n)))
    low = np.minimum(open_, close) * (1.0 - 0.006 * np.abs(rng.normal(size=n)))
    volume = 1_000_000.0 * (1.0 + 0.3 * np.abs(rng.normal(size=n)) + 0.1 * np.sin(np.arange(n) / 4.0))
    return open_, high, low, close, volume


class TestFactorV2(unittest.TestCase):
    def test_keys_and_directions_match_v1(self):
        v1 = {f.key: f for f in get_factors("v1")}
        v2 = {f.key: f for f in get_factors("v2")}
        # v0.17：v1 扩展为 34 个（新增导入数据因子等），v2 实验口径保持 24 个且为 v1 子集
        self.assertEqual(len(v1), 34)
        self.assertEqual(len(v2), 24)
        self.assertTrue(set(v2).issubset(set(v1)))
        for k in v2:
            self.assertEqual(v2[k].direction, v1[k].direction, f"v2 {k} 应沿用 v1 方向")
        w = json.loads(V2_WEIGHTS_PATH.read_text(encoding="utf-8"))["factors"]
        self.assertEqual(set(w), set(v2))
        self.assertTrue(all(abs(float(v) - 1.0) < 1e-9 for v in w.values()))

    def test_continuous_definitions_exact(self):
        open_, high, low, close, volume = _syn()
        arrs = compute_factor_arrays(open_, high, low, close, volume, version="v2")
        i = 200
        # momentum: 12-1
        self.assertAlmostEqual(arrs["momentum"][i], close[i - 20] / close[i - 120] - 1.0, places=9)
        # volume: log(volume / mean(prev 5))
        self.assertAlmostEqual(arrs["volume"][i], np.log(volume[i] / volume[i - 5 : i].mean()), places=9)
        # bias: (ma20 - close)/ma20*100
        ma20 = close[i - 19 : i + 1].mean()
        self.assertAlmostEqual(arrs["bias"][i], (ma20 - close[i]) / ma20 * 100.0, places=9)
        # volatility: -ATR14/close
        prev = close[i - 14 : i]
        h = high[i - 13 : i + 1]
        l = low[i - 13 : i + 1]
        tr = np.maximum.reduce([h - l, np.abs(h - prev), np.abs(l - prev)])
        self.assertAlmostEqual(arrs["volatility"][i], -tr.mean() / close[i], places=6)
        # trend continuous formula
        ma5 = close[i - 4 : i + 1].mean()
        ma20p = close[i - 24 : i - 4].mean()
        expected_trend = 0.4 * (ma5 / ma20 - 1.0) + 0.3 * (ma20 / ma20p - 1.0) + 0.3 * (close[i] / ma20 - 1.0)
        self.assertAlmostEqual(arrs["trend"][i], expected_trend, places=9)
        # lower_shadow: 20-day mean lower shadow ratio
        rng = high[i - 19 : i + 1] - low[i - 19 : i + 1]
        lower = np.minimum(open_[i - 19 : i + 1], close[i - 19 : i + 1]) - low[i - 19 : i + 1]
        self.assertAlmostEqual(arrs["lower_shadow"][i], float(np.mean(lower / rng)), places=9)
        # v2 不应出现 0~100 的硬截断分数堆积（trend/price_volume 可有负值）
        self.assertTrue(np.nanmin(arrs["trend"]) < 0)
        self.assertTrue(np.nanmin(arrs["price_volume"]) < 0)

    def test_causality_no_lookahead(self):
        open_, high, low, close, volume = _syn(n=220, seed=23)
        full = compute_factor_arrays(open_, high, low, close, volume, version="v2")
        k = 170
        part = compute_factor_arrays(open_[:k], high[:k], low[:k], close[:k], volume[:k], version="v2")
        for key in full:
            np.testing.assert_allclose(full[key][:k], part[key], rtol=1e-9, atol=1e-9, equal_nan=True, err_msg=f"v2 lookahead {key}")

    def test_momentum_min_bars(self):
        open_, high, low, close, volume = _syn(n=130, seed=5)
        arrs = compute_factor_arrays(open_, high, low, close, volume, version="v2")
        self.assertTrue(np.isnan(arrs["momentum"][119]))
        self.assertTrue(np.isfinite(arrs["momentum"][120]))


if __name__ == "__main__":
    unittest.main()
