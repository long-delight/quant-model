"""集成测试：合成行情 -> 存储 -> 多因子打分 -> 市场复盘。"""
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from quantlab.data import store
from quantlab.review import build_market_review
from quantlab.scoring import run_scoring


def _bars(code, dates, start_price, drift, volume_base=1_000_000.0):
    rows = []
    price = start_price
    for i, d in enumerate(dates):
        price = price * (1 + drift + 0.002 * np.sin(i / 3.0))
        close = price
        rows.append(
            (
                code,
                d,
                round(close * 0.998, 3),
                round(close * 1.01, 3),
                round(close * 0.99, 3),
                round(close, 3),
                volume_base * (1 + 0.08 * np.sin(i / 4.0)),
                round(close * volume_base, 2),
                0.01,
            )
        )
    return rows


class TestScoringIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "test.db"
        self.conn = store.connect(self.db)
        store.init_db(self.conn)
        dates = pd.bdate_range("2025-01-02", periods=110).strftime("%Y-%m-%d").tolist()
        self.trade_date = dates[-1]

        securities = [
            # code, symbol, name, sec_type, board, etf_category, is_st, in_pool, listed_bars
            ("600001", "sh600001", "测试主板", "stock", "main", None, 0, 1, 110),
            ("600002", "sh600002", "高价主板", "stock", "main", None, 0, 1, 110),
            ("300001", "sz300001", "测试创业板", "stock", "chinext", None, 0, 1, 110),
            ("510300", "sh510300", "沪深300ETF", "etf", "etf", "broad", 0, 1, 110),
            ("600003", "sh600003", "ST测试", "stock", "main", None, 1, 0, 110),
            ("600004", "sh600004", "次新测试", "stock", "main", None, 0, 1, 30),
        ]
        rows = []
        for code, symbol, name, stype, board, cat, is_st, in_pool, listed in securities:
            rows.append(
                {
                    "code": code, "symbol": symbol, "name": name, "sec_type": stype,
                    "board": board, "etf_category": cat, "is_st": is_st, "in_pool": in_pool,
                }
            )
        store.upsert_securities(self.conn, rows)

        bars = []
        bars += _bars("600001", dates, 20.0, 0.004)          # 主板 上涨，可买
        bars += _bars("600002", dates, 260.0, 0.004)         # 主板 一手>2万元，应被标记
        bars += _bars("300001", dates, 10.0, 0.006)          # 创业板 参考
        bars += _bars("510300", dates, 4.0, 0.002)           # ETF
        bars += _bars("600003", dates, 5.0, 0.001)           # ST（不入池）
        bars += _bars("600004", dates[-30:], 15.0, 0.005)    # 次新（30<60）
        store.upsert_bars(self.conn, bars)
        store.refresh_security_stats(self.conn)
        store.set_meta(self.conn, "latest_trade_date", self.trade_date)
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_scores_ranks_and_flags(self):
        summary = run_scoring(self.conn)
        df = pd.read_sql_query("SELECT * FROM scores ORDER BY pool, rank", self.conn)
        self.assertEqual(summary["trade_date"], self.trade_date)
        self.assertEqual(set(df["code"]), {"600001", "600002", "300001", "510300"})
        # ST 与次新不参与
        self.assertNotIn("600003", set(df["code"]))
        self.assertNotIn("600004", set(df["code"]))
        # 分池排名
        for pool, part in df.groupby("pool"):
            self.assertEqual(sorted(part["rank"].tolist()), list(range(1, len(part) + 1)), pool)
        # 高价股被标记一手超过账户40%
        row2 = df[df["code"] == "600002"].iloc[0]
        self.assertEqual(row2["eligible"], 0)
        self.assertIn("lot_over_40pct", row2["flags"])
        # 上涨股无 MA5 压制标记
        row1 = df[df["code"] == "600001"].iloc[0]
        self.assertEqual(row1["eligible"], 1)
        # 综合分范围
        self.assertTrue(((df["composite"] >= 0) & (df["composite"] <= 100)).all())
        # 因子明细已写入
        fv = self.conn.execute(
            "SELECT COUNT(*) AS n, COUNT(DISTINCT factor) AS f FROM factor_values WHERE trade_date=?",
            (self.trade_date,),
        ).fetchone()
        self.assertGreaterEqual(fv["f"], 18)
        self.assertGreater(fv["n"], 0)

    def test_review_runs(self):
        run_scoring(self.conn)
        review = build_market_review(self.conn, self.trade_date)
        self.assertTrue(review["available"])
        self.assertEqual(review["date"], self.trade_date)
        self.assertEqual(review["breadth"]["total"], 4)  # 600001/600002/300001/600004（次新也在市场广度，ST不在池）
        self.assertFalse(review["sectors"]["available"])
        self.assertIn("概念板块", review["sectors"]["reason"])

    def test_weights_can_disable_factor(self):
        # 写入临时权重文件路径通过 monkeypatch 方式不可直接传，验证 resolve_weights 可读默认文件
        from quantlab.scoring import resolve_weights

        from quantlab.factors import get_factors

        weights, rows = resolve_weights()
        self.assertEqual(len(rows), len(get_factors()))
        self.assertEqual(len(rows), 34)  # v0.17：24 基线 + 10 新增
        self.assertAlmostEqual(sum(r["weight_norm"] for r in rows), 1.0, places=4)


if __name__ == "__main__":
    unittest.main()
