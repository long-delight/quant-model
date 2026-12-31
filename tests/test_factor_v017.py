"""v0.17 新增因子测试：涨停历史 / 下行波动 / 导入数据因子 + 面板一致性。"""
import unittest

import numpy as np
import pandas as pd

from quantlab.factor_panel import compute_factor_arrays
from quantlab.factors import compute_factors


def _base_df(n=140, seed=5):
    rng = np.random.default_rng(seed)
    ret = 0.0005 + 0.012 * rng.normal(size=n)
    close = 12.0 * np.exp(np.cumsum(ret))
    return pd.DataFrame(
        {
            "trade_date": pd.bdate_range("2024-01-02", periods=n).strftime("%Y-%m-%d"),
            "open": close * (1.0 + 0.004 * rng.normal(size=n)),
            "high": close * (1.0 + 0.006 * np.abs(rng.normal(size=n))),
            "low": close * (1.0 - 0.006 * np.abs(rng.normal(size=n))),
            "close": close,
            "volume": rng.uniform(1e6, 5e6, n),
            "amount": close * rng.uniform(1e6, 5e6, n),
            "turnover": rng.uniform(0.5, 5, n),
            "limit_pct": 0.10,
        }
    )


class TestLimitFactors(unittest.TestCase):
    def _with_limit_ups(self, df, days, limit=0.10):
        c = df["close"].to_numpy(dtype=float).copy()
        for d in days:
            c[d] = c[d - 1] * (1.0 + limit)
        df = df.copy()
        df["close"] = c
        df["open"] = df["open"] * (c / df["close"].to_numpy(dtype=float))
        df["high"] = np.maximum(df["high"] * (c / df["close"].to_numpy(dtype=float)), c)
        df["low"] = np.minimum(df["low"] * (c / df["close"].to_numpy(dtype=float)), c * 0.99)
        return df

    def test_limit_up_cnt(self):
        df = _base_df()
        # 全部放在近 60 日窗口内：最后一根 K 线 + 前 30/50 日（索引 n-1, n-31, n-51）
        n = len(df)
        df = self._with_limit_ups(df, [n - 1, n - 31, n - 51])
        v = compute_factors(df)
        self.assertEqual(v["limit_up_cnt"], 3.0)
        self.assertEqual(v["limit_streak"], 1.0)

    def test_limit_streak_multi(self):
        df = _base_df()
        n = len(df)
        # 按时间顺序连续三个涨停（从早到晚，保证逐日 +10%）
        df = self._with_limit_ups(df, [n - 3, n - 2, n - 1])
        v = compute_factors(df)
        self.assertEqual(v["limit_streak"], 3.0)
        self.assertGreaterEqual(v["limit_up_cnt"], 3.0)

    def test_chinext_threshold(self):
        df = _base_df()
        df["limit_pct"] = 0.20
        n = len(df)
        # +10.5% 在创业板不算涨停
        c = df["close"].to_numpy(dtype=float).copy()
        c[n - 1] = c[n - 2] * 1.105
        df["close"] = c
        v = compute_factors(df)
        self.assertEqual(v["limit_up_cnt"], 0.0)
        self.assertEqual(v["limit_streak"], 0.0)

    def test_min_bars(self):
        df = _base_df(n=61)
        v = compute_factors(df)
        self.assertIsNone(v["limit_up_cnt"])  # min_bars 62
        self.assertIsNotNone(v["limit_streak"])


class TestLowDownsideVol(unittest.TestCase):
    def test_value_matches_manual(self):
        df = _base_df()
        v = compute_factors(df)
        ret = df["close"].pct_change().dropna().tail(60)
        downside = ret.clip(upper=0.0)
        expect = float(-downside.std(ddof=0) * 100.0)
        self.assertAlmostEqual(v["low_downside_vol"], expect, places=8)

    def test_panels_consistency_with_extra(self):
        df = _base_df()
        df["imp_moneyflow_main_net"] = np.where(
            np.arange(len(df)) % 3 == 0, np.nan, 123.0
        )
        df["imp_moneyflow_amount"] = df["amount"]
        df["imp_lhb___row__"] = np.nan
        df.loc[df.index[40], "imp_lhb___row__"] = 1.0
        df["imp_margin_margin_balance"] = np.linspace(1e8, 2e8, len(df))
        df["imp_finance_profit_yoy"] = 15.5
        df["imp_finance_roe"] = 10.2
        v = compute_factors(df)
        extra = {c: df[c].to_numpy(dtype=float) for c in df.columns if c.startswith("imp_")}
        arrs = compute_factor_arrays(
            df["open"].to_numpy(), df["high"].to_numpy(), df["low"].to_numpy(),
            df["close"].to_numpy(), df["volume"].to_numpy(),
            amount=df["amount"].to_numpy(), turnover=df["turnover"].to_numpy(),
            extra=extra, limit_pct=0.10,
        )
        for key in (
            "limit_up_cnt", "limit_streak", "low_downside_vol", "fund_flow",
            "lhb_count", "lhb_net_buy", "margin_mood", "growth", "quality", "concept_heat",
        ):
            ref = v.get(key)
            val = arrs[key][-1]
            if ref is None:
                self.assertTrue(np.isnan(val), f"{key} should be NaN")
            else:
                self.assertAlmostEqual(float(ref), float(val), places=6, msg=key)

    def test_import_factors_missing_columns(self):
        df = _base_df()
        v = compute_factors(df)
        for key in ("fund_flow", "lhb_count", "lhb_net_buy", "margin_mood", "growth", "quality", "concept_heat"):
            self.assertIsNone(v[key], key)


class TestImportFactorValues(unittest.TestCase):
    def test_fund_flow_ratio(self):
        df = _base_df()
        n = len(df)
        net = np.where(np.arange(n) % 2 == 0, 100.0, -50.0)
        amt = np.full(n, 1000.0)
        df["imp_moneyflow_main_net"] = net
        df["imp_moneyflow_amount"] = amt
        v = compute_factors(df)
        # 近20日：10 个 +100 与 10 个 -50 → Σnet=500，Σamt=20000 → 2.5%
        self.assertAlmostEqual(v["fund_flow"], 2.5, places=6)

    def test_fund_flow_raw_sum_without_amount(self):
        df = _base_df()
        df["imp_moneyflow_main_net"] = np.arange(len(df), dtype=float) + 1.0
        v = compute_factors(df)
        expect = float((np.arange(20) + 121.0).sum())
        self.assertAlmostEqual(v["fund_flow"], expect, places=6)

    def test_margin_mood(self):
        df = _base_df()
        vals = np.full(len(df), 1e8)
        vals[-5:] = 2e8  # shift(5)：最后一行相对 5 日前(1e8) → +100%
        df["imp_margin_margin_balance"] = vals
        v = compute_factors(df)
        self.assertAlmostEqual(v["margin_mood"], -100.0, places=6)

    def test_lhb_count(self):
        df = _base_df()
        n = len(df)
        col = np.full(n, np.nan)
        col[n - 5] = 1.0
        col[n - 100] = 1.0
        df["imp_lhb___row__"] = col
        v = compute_factors(df)
        self.assertEqual(v["lhb_count"], 2.0)

    def test_growth_quality_latest(self):
        df = _base_df()
        df["imp_finance_profit_yoy"] = -3.5
        df["imp_finance_roe"] = 7.8
        v = compute_factors(df)
        self.assertEqual(v["growth"], -3.5)
        self.assertEqual(v["quality"], 7.8)


if __name__ == "__main__":
    unittest.main()
