"""回测引擎基础口径测试：费用、Wilson 区间、绩效指标、成交约束与滚动权重无未来函数。"""
import unittest

import numpy as np

from quantlab.backtest import (
    BacktestConfig,
    MarketPanel,
    compute_metrics,
    icir_weight_history,
    schedule_anchor_ids,
    select_targets,
    simulate_portfolio,
    trade_fees,
    wilson_interval,
)


def _make_panel(T=10, prices=None, opens=None, volumes=None):
    """构造 1 只股票 + 1 只 ETF 的小面板；schedule 通过 anchor_idx 指定。"""
    N = 2
    close = np.full((T, N), 10.0, dtype=np.float32)
    open_ = np.full((T, N), 10.0, dtype=np.float32)
    vol = np.full((T, N), 1_000_000.0, dtype=np.float32)
    if prices is not None:
        close[:, 0] = prices
    if opens is not None:
        open_[:, 0] = opens
    if volumes is not None:
        vol[:, 0] = volumes
    # 让前收 = 前一日收盘（用 9.9 作为第 0 日前收，避免首日涨跌停误判）
    close_ffill = close.copy()
    prev_close = np.empty_like(close_ffill)
    prev_close[0, :] = 9.9
    prev_close[1:, :] = close_ffill[:-1, :]
    return MarketPanel(
        calendar=[f"2025-01-{i+2:02d}" for i in range(T)],
        codes=["600001", "510300"],
        names=["测试股票", "测试ETF"],
        pools=np.array(["main", "etf"], dtype=object),
        is_etf=np.array([False, True]),
        limit_pct=np.array([0.10, 0.10]),
        factor_keys=["position"],
        directions=np.array([1], dtype=np.int8),
        anchor_idx=np.array([1, 4], dtype=np.int64),
        anchor_dates=["2025-01-03", "2025-01-06"],
        raw=np.ones((2, N, 1), dtype=np.float32),
        open_=open_,
        close_=close,
        volume_=vol,
        close_ffill=close_ffill,
        prev_close=prev_close,
        bench_close=np.full(T, 4000.0),
        bar_count_anchor=np.full((2, N), 100, dtype=np.int32),
    )


class TestCostsAndStats(unittest.TestCase):
    def setUp(self):
        self.cfg = BacktestConfig()

    def test_trade_fees(self):
        # 股票买入 10000：佣金 max(5, 2.5)=5，过户费 0.1，无印花税
        self.assertAlmostEqual(trade_fees(10000, "buy", is_etf=False, cfg=self.cfg), 5.10, places=6)
        # 股票卖出 10000：佣金 5 + 印花税 5 + 过户费 0.1
        self.assertAlmostEqual(trade_fees(10000, "sell", is_etf=False, cfg=self.cfg), 10.10, places=6)
        # ETF 卖出免印花税
        self.assertAlmostEqual(trade_fees(10000, "sell", is_etf=True, cfg=self.cfg), 5.10, places=6)
        # 大额按费率：佣金 100000*0.00025=25，过户费 1，印花税 50
        self.assertAlmostEqual(trade_fees(100000, "sell", is_etf=False, cfg=self.cfg), 76.0, places=6)
        # 小额仍收最低佣金 5 元
        self.assertAlmostEqual(trade_fees(1000, "buy", is_etf=False, cfg=self.cfg), 5.01, places=6)

    def test_wilson_interval(self):
        lo, hi = wilson_interval(50, 100)
        self.assertLess(lo, 0.5)
        self.assertGreater(hi, 0.5)
        self.assertGreater(lo, 0.39)
        self.assertLess(hi, 0.61)
        lo2, hi2 = wilson_interval(0, 20)
        self.assertEqual(lo2, 0.0)
        self.assertGreater(hi2, 0.0)
        self.assertTrue(np.isnan(wilson_interval(0, 0)[0]))

    def test_compute_metrics(self):
        eq = np.array([100.0, 110.0, 99.0, 121.0])
        bm = np.array([100.0, 100.0, 100.0, 100.0])
        m = compute_metrics(eq, bm)
        self.assertAlmostEqual(m["total_return"], 0.21, places=6)
        self.assertAlmostEqual(m["max_drawdown"], -0.10, places=6)
        self.assertAlmostEqual(m["benchmark_total_return"], 0.0, places=6)
        self.assertGreater(m["excess_annualized_return"], 0.0)
        flat = compute_metrics(np.ones(30), np.ones(30))
        self.assertAlmostEqual(flat["total_return"], 0.0, places=9)
        self.assertAlmostEqual(flat["sharpe"], 0.0, places=9)
        self.assertEqual(flat["max_drawdown"], 0.0)

    def test_select_targets_ties_follow_code_order(self):
        panel = _make_panel(T=5, prices=[10] * 5, opens=[10] * 5)
        comp = np.array([80.0, 80.0, 80.0, np.nan], dtype=np.float32)
        # 扩展面板前的选择函数依赖 pools 长度，单独构造 4 只
        panel.codes = ["600001", "600002", "600003", "600004"]
        panel.pools = np.array(["main"] * 4, dtype=object)
        panel.is_etf = np.zeros(4, dtype=bool)
        sel = select_targets(panel, comp, np.array([True, True, True, False]), "main", 2)
        self.assertEqual(sel.tolist(), [0, 1])


class TestSimulation(unittest.TestCase):
    def setUp(self):
        self.cfg = BacktestConfig(initial_capital=100000.0, top_k=1, rebalance_days=20)
        self.sched = [0]  # anchor 0 -> calendar idx 1; execute at calendar idx 2

    def test_buy_next_open_and_equity(self):
        # t=1 信号收盘 10；t=2 开盘 10 买入；t=2 收盘 11；最后一日仍按收盘估值
        prices = [10, 10, 11, 12, 12, 12, 12, 12, 12, 12]
        opens = [10, 10, 10, 12, 12, 12, 12, 12, 12, 12]
        panel = _make_panel(T=10, prices=prices, opens=opens)
        panel = self._with_anchor([1], panel)
        res = simulate_portfolio(panel, self.sched, [np.array([0])], "main", self.cfg)
        # 手数：budget=100000，exec_price=10.01，denom=1001.25...，最多 99 手=9900 股
        exec_price = 10.0 * 1.001
        shares = int(100000 // (exec_price * 100 * (1 + 0.00025 + 0.00001))) * 100
        self.assertEqual(shares, 9900)
        gross = shares * exec_price
        fee = max(5.0, gross * 0.00025) + gross * 0.00001
        cash = 100000 - gross - fee
        expected_final = cash + shares * 12.0
        self.assertAlmostEqual(res["equity"][-1], expected_final, places=4)
        self.assertEqual(res["trades"], 1)
        self.assertAlmostEqual(res["fees"], fee, places=4)
        self.assertAlmostEqual(res["slippage_cost"], shares * exec_price - shares * 10.0, places=4)
        # 首日（信号日）净值仍为初始资金
        self.assertAlmostEqual(res["equity"][0], 100000.0, places=6)

    def test_limit_up_blocks_buy(self):
        # t=2 开盘 11 = 前收 10 的 +10%，涨停不可买
        prices = [10, 10, 11, 11, 11, 11, 11, 11, 11, 11]
        opens = [10, 10, 11, 11, 11, 11, 11, 11, 11, 11]
        panel = self._with_anchor([1], _make_panel(T=10, prices=prices, opens=opens))
        res = simulate_portfolio(panel, self.sched, [np.array([0])], "main", self.cfg)
        self.assertEqual(res["trades"], 0)
        self.assertEqual(res["blocked_buys"], 1)
        self.assertAlmostEqual(res["equity"][-1], 100000.0, places=6)

    def test_limit_down_blocks_sell_and_holds(self):
        cfg = BacktestConfig(initial_capital=100000.0, top_k=1, rebalance_days=20)
        # schedule signals at anchor 0 (cal1, exec cal2 buy) and anchor 1 (cal4, exec cal5)
        # t=5 开盘 8.8 相对 t=4 收盘 10 为 -12%（跌停附近），卖不出，继续持有
        prices = [10, 10, 10, 10, 10, 10, 10, 10, 10, 10]
        opens = [10, 10, 10, 10, 10, 8.8, 10, 10, 10, 10]
        panel = _with_two_anchors(_make_panel(T=10, prices=prices, opens=opens))
        res = simulate_portfolio(panel, [0, 1], [np.array([0]), np.array([])], "main", cfg)
        self.assertEqual(res["trades"], 1)      # 仅买入，卖出被跌停阻断
        self.assertEqual(res["blocked_sells"], 1)
        self.assertGreater(res["equity"][-1], 90000.0)  # 仍持有股票

    def test_t_plus_one_and_rotation(self):
        """标的移出目标池时才卖出；同一天卖出后买入另一只，符合 T+1（不在同日买入并卖出）。"""
        prices = [10, 10, 10, 12, 12, 12, 12, 12, 12, 12]
        opens = [10, 10, 10, 12, 12, 12, 12, 12, 12, 12]
        panel = _with_two_anchors(_make_panel(T=10, prices=prices, opens=opens))
        # 第二次调仓把目标从股票换成 ETF：卖股票 + 买 ETF，trades = 买 + 卖 + 买 = 3
        res = simulate_portfolio(panel, [0, 1], [np.array([0]), np.array([1])], "main", self.cfg)
        self.assertEqual(res["trades"], 3)
        # 若第二次目标仍相同，则继续持有，不产生无谓换手
        res_hold = simulate_portfolio(panel, [0, 1], [np.array([0]), np.array([0])], "main", self.cfg)
        self.assertEqual(res_hold["trades"], 1)

    @staticmethod
    def _with_anchor(ids, panel):
        panel.anchor_idx = np.array(ids, dtype=np.int64)
        panel.anchor_dates = [panel.calendar[i] for i in ids]
        panel.raw = np.ones((len(ids), len(panel.codes), 1), dtype=np.float32)
        panel.bar_count_anchor = np.full((len(ids), len(panel.codes)), 100, dtype=np.int32)
        return panel


def _with_two_anchors(panel):
    panel.anchor_idx = np.array([1, 4], dtype=np.int64)
    panel.anchor_dates = [panel.calendar[1], panel.calendar[4]]
    panel.raw = np.ones((2, len(panel.codes), 1), dtype=np.float32)
    panel.bar_count_anchor = np.full((2, len(panel.codes)), 100, dtype=np.int32)
    return panel


class TestRollingWeights(unittest.TestCase):
    def test_lookahead_free_weight_history(self):
        keys = [f"f{i}" for i in range(8)]
        cfg = BacktestConfig(ic_lookback=6, ic_min_periods=3)
        panel = _make_panel(T=80)
        panel.factor_keys = keys
        panel.directions = np.ones(8, dtype=np.int8)
        sched = list(range(0, 8))
        panel.anchor_idx = np.array([i * 20 for i in sched], dtype=np.int64)
        panel.anchor_dates = [f"d{i}" for i in sched]
        panel.raw = np.ones((8, len(panel.codes), 8), dtype=np.float32)
        ic = np.zeros((8, 8), dtype=np.float64)
        ic[:, 0] = 0.10
        ic[:, 1] = 0.05
        ic[:, 2] = -0.05
        # 第 6、7 个锚点（未来）给 f7 极大 IC，不应影响之前任何权重；到 p=6 时 q=3..? 已实现才可用
        ic[5:, 7] = 100.0
        w_cfg = {k: 1.0 for k in keys}
        w1, h1 = icir_weight_history(panel, sched, "stock", w_cfg, ic, cfg)
        # 前 4 个调仓日：已实现训练样本不足（q 需 cal+20 <= t；p=1 有 q=0，p=2 有 q=0? cal 20+20<=40 对 p=2 成立，q=0,1? q=1 cal20+20=40<=40 成立）
        # 至少前两个必须回退等权
        self.assertTrue(h1[0]["fallback_equal"])
        self.assertTrue(h1[1]["fallback_equal"])
        # 修改“未来”的 IC 后，早期权重应完全一致
        ic2 = ic.copy()
        ic2[6:, 3] = 999.0
        w2, _ = icir_weight_history(panel, sched, "stock", w_cfg, ic2, cfg)
        self.assertEqual(w1[:6], w2[:6])
        # 权重始终归一
        for w in w1:
            self.assertAlmostEqual(sum(w.values()), 1.0, places=9)

    def test_schedule_anchor_ids(self):
        panel = _make_panel(T=100)
        panel.anchor_dates = [f"d{i}" for i in range(12)]
        self.assertEqual(schedule_anchor_ids(panel, 20, 5), [0, 4, 8])
        self.assertEqual(schedule_anchor_ids(panel, 10, 5), [0, 2, 4, 6, 8, 10])
        self.assertEqual(schedule_anchor_ids(panel, 40, 5), [0, 8])


if __name__ == "__main__":
    unittest.main()
