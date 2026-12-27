"""多指标加权买卖点测试：指标范围/无未来函数、标签阈值、前向收益、累计胜率、扫描集成。"""
import sqlite3
import unittest
from datetime import date, timedelta

import numpy as np
import pandas as pd

from quantlab import signals as sg
from quantlab.backtest import wilson_interval
from quantlab.data import store


def _make_series(n=140, seed=7, drift=0.001, vol=0.02):
    rng = np.random.default_rng(seed)
    rets = drift + rng.normal(0, vol, n)
    close = 10.0 * np.cumprod(1 + rets)
    open_ = close * (1 + rng.normal(0, 0.004, n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.008, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.008, n)))
    volume = rng.uniform(1e6, 5e6, n) * (1 + 0.5 * np.abs(rets) / 0.02)
    return open_, high, low, close, volume


class TestSignalsCore(unittest.TestCase):
    def setUp(self):
        self.cfg = sg.SignalConfig()

    def test_scores_bounds_and_thresholds(self):
        o, h, l, c, v = _make_series()
        sig = sg.compute_stock_signals(o, h, l, c, v, self.cfg)
        for side in ("buy_ind", "sell_ind"):
            for key, arr in sig[side].items():
                valid = np.isfinite(arr)
                self.assertTrue(valid.any(), key)
                self.assertTrue((arr[valid] >= -1e-9).all() and (arr[valid] <= 1 + 1e-9).all(), key)
                self.assertTrue(np.isnan(arr[: sg.WARMUP]).all(), key)
        self.assertTrue((sig["bs"][np.isfinite(sig["bs"])] >= 0).all())
        self.assertTrue((sig["ss"][np.isfinite(sig["ss"])] <= 100).all())
        valid = np.isfinite(sig["net"])
        self.assertTrue(valid.any())
        lab = sig["label"]
        th = self.cfg.thresholds
        for i in np.where(valid)[0]:
            net = sig["net"][i]
            expect = 2 if net >= th["strong_buy"] else 1 if net >= th["buy"] else -2 if net <= th["strong_sell"] else -1 if net <= th["sell"] else 0
            self.assertEqual(int(lab[i]), expect)
        self.assertTrue(np.all(lab[: sg.WARMUP] == 0))

    def test_no_lookahead(self):
        o, h, l, c, v = _make_series(seed=11)
        full = sg.compute_stock_signals(o, h, l, c, v, self.cfg)
        for t in (80, 100, 125):
            part = sg.compute_stock_signals(o[:t], h[:t], l[:t], c[:t], v[:t], self.cfg)
            self.assertTrue(np.allclose(full["bs"][:t], part["bs"], equal_nan=True))
            self.assertTrue(np.allclose(full["ss"][:t], part["ss"], equal_nan=True))
            for key in sg.BUY_KEYS:
                self.assertTrue(np.allclose(full["buy_ind"][key][:t], part["buy_ind"][key], equal_nan=True))
            self.assertTrue(np.array_equal(full["label"][:t], part["label"]))

    def test_label_boundaries(self):
        th = {"strong_buy": 20.0, "buy": 10.0, "sell": -10.0, "strong_sell": -20.0}
        net = np.array([np.nan, 25, 20, 19.99, 10, 9.99, 0, -9.99, -10, -19.99, -20, -25])
        lab = sg._label_codes(net, th)
        self.assertEqual(lab.tolist(), [0, 2, 2, 1, 1, 0, 0, 0, -1, -1, -2, -2])

    def test_forward_returns(self):
        close = np.array([10.0, 11.0, 12.0, 13.0, 14.0])
        ti = np.array([0, 1, 2, 3, 4], dtype=np.int64)
        bench = np.array([100.0, 100.0, 100.0, 100.0, 100.0])
        fwd = sg._forward_returns(close, ti, close, bench, 5, (2,))
        ex, ar = fwd[2]
        # 第 0 根：2 日后 12/10-1=+20%，基准 0 -> 超额 +20%
        self.assertAlmostEqual(ar[0], 0.2)
        self.assertAlmostEqual(ex[0], 0.2)
        # 最后两根不足 2 日 -> NaN
        self.assertTrue(np.isnan(ex[3]) and np.isnan(ex[4]))
        # 基准上涨 10% 时超额相应减少
        bench2 = np.array([100.0, 100.0, 110.0, 100.0, 100.0])
        ex2, _ = sg._forward_returns(close, ti, close, bench2, 5, (2,))[2]
        self.assertAlmostEqual(ex2[0], 0.2 - 0.1)
        # 停牌用前向填充价格
        cf = np.array([10.0, 10.0, 10.0, 10.0, 10.0])
        ex3, ar3 = sg._forward_returns(close, ti, cf, bench, 5, (1,))[1]
        self.assertAlmostEqual(ar3[0], 0.0)

    def test_accumulators_and_stats(self):
        acc = sg._new_acc()
        ex = np.array([0.02, -0.01, 0.001, -0.03])
        ar = np.array([0.03, -0.02, -0.005, -0.04])
        cost = 0.0035
        sg._acc_add(acc, ex, ar, cost, 1)
        st = sg._stat_from_acc(acc, 1)
        self.assertEqual(st["n"], 4)
        self.assertAlmostEqual(st["hit_rate"], 0.5, places=4)          # 2 个 >0
        self.assertAlmostEqual(st["abs_win_rate"], 0.25, places=4)     # 1 个绝对收益 >0
        self.assertAlmostEqual(st["cost_adj_hit_rate"], 0.25, places=4)  # 仅 0.02 > 0.0035
        lo, hi = wilson_interval(2, 4)
        self.assertAlmostEqual(st["ci_low"], round(lo, 4), places=4)
        self.assertAlmostEqual(st["ci_high"], round(hi, 4), places=4)
        # 看空方向：excess<0 命中；-excess>cost 才算成本调整后命中（-0.01 与 -0.03 均超过 0.35%）
        acc_s = sg._new_acc()
        sg._acc_add(acc_s, ex, ar, cost, -1)
        st_s = sg._stat_from_acc(acc_s, -1)
        self.assertAlmostEqual(st_s["hit_rate"], 0.5, places=4)
        self.assertAlmostEqual(st_s["cost_adj_hit_rate"], 0.5, places=4)
        # 空样本
        self.assertEqual(sg._stat_from_acc(sg._new_acc(), 1), {"n": 0})

    def test_config_loading_and_weights(self):
        cfg = sg.SignalConfig()
        self.assertEqual(len(cfg.buy_weights), 8)
        self.assertEqual(len(cfg.sell_weights), 8)
        self.assertEqual(cfg.thresholds["strong_buy"], 20)
        # 权重为 0 的指标不参与加权（覆盖率不足则分数为 NaN）
        o, h, l, c, v = _make_series(seed=3)
        c2 = sg.SignalConfig(buy_weights={k: (1.0 if k == "trend_align" else 0.0) for k in sg.BUY_KEYS})
        sig = sg.compute_stock_signals(o, h, l, c, v, c2)
        valid = np.isfinite(sig["bs"])
        self.assertTrue(valid.any())
        idx = np.where(valid)[0][-1]
        self.assertAlmostEqual(sig["bs"][idx], 100.0 * sig["buy_ind"]["trend_align"][idx], places=6)


def _trading_days(n, start=date(2025, 1, 2)):
    out = []
    d = start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


class TestSignalScan(unittest.TestCase):
    def _build_db(self, n_days=130, n_stocks=4):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        store.init_db(conn)
        days = _trading_days(n_days)
        sec_rows = []
        bars = []
        for j in range(n_stocks):
            code = f"60000{j}"
            sec_rows.append(
                {
                    "code": code, "symbol": f"sh{code}", "name": f"测试{j}", "sec_type": "stock",
                    "board": "main", "etf_category": None, "is_st": 0, "in_pool": 1,
                }
            )
            o, h, l, c, v = _make_series(n_days, seed=100 + j, drift=0.0005 * (j + 1))
            for i, d in enumerate(days):
                bars.append((code, d, float(o[i]), float(h[i]), float(l[i]), float(c[i]), float(v[i]), float(c[i] * v[i]), 0.01))
        store.upsert_securities(conn, sec_rows)
        conn.executemany(
            "INSERT INTO daily_bars(code, trade_date, open, high, low, close, volume, amount, turnover) VALUES (?,?,?,?,?,?,?,?,?)",
            bars,
        )
        conn.executemany(
            "INSERT INTO benchmark_daily(symbol, trade_date, close) VALUES ('sh000300', ?, ?)",
            [(d, 4000.0 + i * 0.5) for i, d in enumerate(days)],
        )
        conn.executemany(
            "INSERT INTO scores(trade_date, code, pool, composite, rank, n_factors, weight_coverage, flags, eligible) VALUES (?,?,?,?,?,?,?,?,?)",
            [(days[-1], f"60000{j}", "main", 70.0 - j, j + 1, 18, 1.0, "", 1) for j in range(n_stocks)],
        )
        store.set_meta(conn, "scoring_trade_date", days[-1])
        conn.commit()
        return conn, days[-1]

    def test_scan_structure(self):
        conn, last = self._build_db()
        cfg = sg.SignalConfig(
            horizons=(5, 10),
            watchlist={"main": 2, "chinext": 0, "etf": 0, "signal_extra": 1, "signal_extra_sell": 1, "kline_bars": 60},
        )
        rep = sg.run_signal_scan(conn, cfg)
        self.assertTrue(rep["available"])
        self.assertEqual(rep["trade_date"], last)
        self.assertEqual(rep["universe"]["scanned_stocks"], 4)
        self.assertEqual(len(rep["dates"]), 60)
        self.assertGreaterEqual(len(rep["watchlist"]), 2)
        self.assertLessEqual(len(rep["stocks"]), 4)
        # 全局档位：每档 3 个周期（5/10/20 中配置的 5/10）×3 个区间
        for tier in ("strong_buy", "buy", "sell", "strong_sell"):
            t = rep["global"]["tiers"][tier]
            for period in ("full", "in_sample", "out_of_sample"):
                for h in ("5", "10"):
                    self.assertIn("n" if not t[period][h].get("n") else "hit_rate", t[period][h])
        self.assertEqual(len(rep["global"]["indicators"]), 16)
        # 观察池详情
        for code in rep["watchlist"]:
            d = rep["stocks"][code]
            self.assertIn("bars", d)
            self.assertLessEqual(len(d["bars"]), 60)
            if d["bars"]:
                self.assertEqual(len(d["bars"][0]), 12)
            self.assertEqual(set(d["ind"]["buy"].keys()), set(sg.BUY_KEYS))
            self.assertEqual(set(d["own"]["buy"].keys()), {"5", "10"})
            # K 线最后一根对应导出窗口最新交易日
            self.assertEqual(rep["dates"][d["bars"][-1][0]], last)
        # 汇总
        s = sg.signal_summary(rep)
        self.assertEqual(s["watchlist_count"], len(rep["watchlist"]))
        self.assertIn("强买", s["label_counts"])

    def test_scan_missing_benchmark(self):
        conn, _ = self._build_db()
        conn.execute("DELETE FROM benchmark_daily")
        conn.commit()
        with self.assertRaises(RuntimeError):
            sg.run_signal_scan(conn, sg.SignalConfig())


if __name__ == "__main__":
    unittest.main()
