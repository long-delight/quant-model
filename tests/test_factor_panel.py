"""历史因子面板与逐日 compute_factors 的一致性、因果性测试。"""
import unittest

import numpy as np
import pandas as pd

from quantlab.factor_panel import compute_factor_arrays
from quantlab.factors import compute_factors


def _synthetic_ohlcv(n=240, seed=7):
    rng = np.random.default_rng(seed)
    ret = 0.0005 + 0.018 * rng.normal(size=n)
    close = 12.0 * np.exp(np.cumsum(ret))
    open_ = close * (1.0 + 0.006 * rng.normal(size=n))
    high = np.maximum(open_, close) * (1.0 + 0.007 * np.abs(rng.normal(size=n)))
    low = np.minimum(open_, close) * (1.0 - 0.007 * np.abs(rng.normal(size=n)))
    volume = 1_000_000.0 * (1.0 + 0.35 * np.abs(rng.normal(size=n)) + 0.1 * np.sin(np.arange(n) / 5.0))
    amount = close * volume
    turnover = 0.01 * (1.0 + 0.2 * np.abs(rng.normal(size=n)))
    return open_, high, low, close, volume, amount, turnover


class TestFactorPanel(unittest.TestCase):
    def test_matches_compute_factors_on_synthetic(self):
        open_, high, low, close, volume, amount, turnover = _synthetic_ohlcv()
        n = len(close)
        df = pd.DataFrame(
            {
                "trade_date": pd.bdate_range("2024-01-02", periods=n).strftime("%Y-%m-%d"),
                "open": open_,
                "high": high,
                "low": low,
                "close": close,
                "volume": volume,
                "amount": close * volume,
                "turnover": turnover,
            }
        )
        arrs = compute_factor_arrays(open_, high, low, close, volume, amount=amount, turnover=turnover)
        for idx in (84, 120, 180, n - 1):
            ref = compute_factors(df.iloc[: idx + 1])
            for key, ref_val in ref.items():
                val = arrs[key][idx]
                if ref_val is None:
                    self.assertTrue(np.isnan(val), f"{key} @ {idx} should be NaN, got {val}")
                else:
                    self.assertTrue(
                        np.isfinite(val) and abs(val - float(ref_val)) <= 1e-6 * max(1.0, abs(float(ref_val))),
                        f"{key} @ {idx}: panel={val} ref={ref_val}",
                    )

    def test_causal_no_lookahead(self):
        """截断未来数据不应改变历史日期的因子值。"""
        open_, high, low, close, volume, amount, turnover = _synthetic_ohlcv(n=180, seed=11)
        full = compute_factor_arrays(open_, high, low, close, volume, amount=amount, turnover=turnover)
        k = 130
        part = compute_factor_arrays(open_[:k], high[:k], low[:k], close[:k], volume[:k], amount=amount[:k], turnover=turnover[:k])
        for key in full:
            a = full[key][:k]
            b = part[key]
            np.testing.assert_allclose(a, b, rtol=1e-9, atol=1e-9, equal_nan=True, err_msg=f"lookahead in {key}")

    def test_min_bars_nan_before_available(self):
        open_, high, low, close, volume, amount, turnover = _synthetic_ohlcv(n=100, seed=3)
        arrs = compute_factor_arrays(open_, high, low, close, volume, amount=amount, turnover=turnover)
        self.assertTrue(np.isnan(arrs["trend_stock"][78]))
        self.assertTrue(np.isfinite(arrs["trend_stock"][79]))
        self.assertTrue(np.isnan(arrs["position"][58]))
        self.assertTrue(np.isfinite(arrs["position"][59]))


if __name__ == "__main__":
    unittest.main()
