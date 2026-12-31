# -*- coding: utf-8 -*-
"""昨日排名 Top30 快照（yesterday_top）集成测试：合成行情 -> 回溯打分 -> Top 列表与今日涨跌幅。"""
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from quantlab.data import store
from quantlab.yesterday_top import build_yesterday_top


def _bars(code, dates, start_price, drift, volume_base=1_000_000.0):
    rows = []
    price = start_price
    for i, d in enumerate(dates):
        price = price * (1 + drift + 0.002 * np.sin(i / 3.0))
        close = price
        rows.append(
            (code, d, round(close * 0.998, 3), round(close * 1.01, 3), round(close * 0.99, 3),
             round(close, 3), volume_base * (1 + 0.08 * np.sin(i / 4.0)),
             round(close * volume_base, 2), 0.01)
        )
    return rows


class TestYesterdayTop(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "test.db"
        self.conn = store.connect(self.db)
        store.init_db(self.conn)
        dates = pd.bdate_range("2025-01-02", periods=110).strftime("%Y-%m-%d").tolist()
        self.dates = dates
        self.latest = dates[-1]
        self.prev = dates[-2]

        securities = [
            ("600001", "sh600001", "测试主板一", "stock", "main", None, 0, 1, 110),
            ("600002", "sh600002", "测试主板二", "stock", "main", None, 0, 1, 110),
            ("600005", "sh600005", "测试主板三", "stock", "main", None, 0, 1, 110),
            ("300001", "sz300001", "测试创业板", "stock", "chinext", None, 0, 1, 110),
            ("510300", "sh510300", "沪深300ETF", "etf", "etf", "broad", 0, 1, 110),
        ]
        rows = []
        for code, symbol, name, stype, board, cat, is_st, in_pool, listed in securities:
            rows.append({
                "code": code, "symbol": symbol, "name": name, "sec_type": stype,
                "board": board, "etf_category": cat, "is_st": is_st, "in_pool": in_pool,
            })
        store.upsert_securities(self.conn, rows)

        bars = []
        bars += _bars("600001", dates, 20.0, 0.004)
        bars += _bars("600002", dates, 30.0, 0.002)
        bars += _bars("600005", dates, 12.0, -0.001)
        bars += _bars("300001", dates, 10.0, 0.006)
        bars += _bars("510300", dates, 4.0, 0.002)
        store.upsert_bars(self.conn, bars)
        store.refresh_security_stats(self.conn)
        store.set_meta(self.conn, "latest_trade_date", self.latest)
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_prev_date_top_and_today_pct(self):
        res = build_yesterday_top(self.conn, top_n=30)
        self.assertTrue(res["available"], res.get("reason"))
        self.assertEqual(res["latest_date"], self.latest)
        self.assertEqual(res["prev_date"], self.prev)
        self.assertEqual(res["pool"], "main")
        rows = res["rows"]
        self.assertGreater(len(rows), 0)
        # 仅主板池
        self.assertTrue(all(r["c"] in {"600001", "600002", "600005"} for r in rows))
        # 排名从 1 连续递增
        self.assertEqual([r["rk"] for r in rows], list(range(1, len(rows) + 1)))
        for r in rows:
            self.assertIn("pc_t", r)
            self.assertIn("pc_y", r)
            self.assertIsNotNone(r["pc_t"])  # 最新交易日有行情 -> 今日涨跌幅可算
        # 未跑当日打分时 today_rk/today_sc 为空
        self.assertTrue(all(r["today_rk"] is None for r in rows))

    def test_top_n_limit(self):
        res = build_yesterday_top(self.conn, top_n=1)
        self.assertTrue(res["available"])
        self.assertEqual(len(res["rows"]), 1)
        self.assertEqual(res["rows"][0]["rk"], 1)


if __name__ == "__main__":
    unittest.main()
