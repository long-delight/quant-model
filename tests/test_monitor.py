"""Tab5 盘后监控快照（monitor-v1）：炸板、放量、观察池档位变化、候选合并与降级。"""
import sqlite3
import unittest
from datetime import date, timedelta

from quantlab import monitor
from quantlab.data import store


def _dates(n=25):
    d0 = date(2026, 12, 1)
    return [(d0 + timedelta(days=i)).isoformat() for i in range(n)]


def _bars(bs_now, ss_now, bs_prev=None, ss_prev=None):
    """两行 bars：[idx,o,h,l,c,vol,ma5,ma10,ma20,ma60,bs,ss]。"""
    prev = [0, 1, 1, 1, 1, 1.0, 1, 1, 1, 1, bs_prev if bs_prev is not None else 0, ss_prev if ss_prev is not None else 0]
    now = [1, 1, 1, 1, 1, 1.0, 1, 1, 1, 1, bs_now, ss_now]
    return [prev, now]


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(store.SCHEMA)
        self.dates = _dates()
        self.td = self.dates[-1]
        for d in self.dates:
            self.conn.execute(
                "INSERT OR REPLACE INTO benchmark_daily (symbol,trade_date,close) VALUES ('sh000300',?,?)", (d, 4000.0)
            )

    def tearDown(self):
        self.conn.close()

    def _sec(self, code, name, board="main", close=10.0, pct=0.0, amount=1e8, listed=500):
        self.conn.execute(
            "INSERT OR REPLACE INTO securities (code,symbol,name,sec_type,board,is_st,in_pool,listed_bars,latest_close,pct_chg,amount) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (code, "sz" + code, name, "stock", board, 0, 1, listed, close, pct, amount),
        )

    def _bars(self, code, closes, amounts, highs=None, lows=None):
        for i, d in enumerate(self.dates):
            c = closes[i]
            hi = highs[i] if highs else c
            lo = lows[i] if lows else c
            self.conn.execute(
                "INSERT OR REPLACE INTO daily_bars (code,trade_date,open,high,low,close,volume,amount,turnover) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (code, d, c, hi, lo, c, 1000.0, amounts[i], 0.01),
            )

    def _seed(self):
        # A：涨停(2连板) + 放量 3.2x + 观察池；B：炸板；C：创业板跌停 + 放量 4.0x + 观察池；
        # D：普通；E：次新炸板应剔除
        self._sec("000001", "甲股份", close=11.0, pct=10.0, amount=3.2e8)
        self._bars("000001", [10.0] * 24 + [11.0], [1e8] * 24 + [3.2e8], highs=[10.0] * 24 + [11.0], lows=[10.0] * 24 + [11.0])
        self._sec("000002", "乙科技", close=10.5, pct=5.0)
        self._bars("000002", [10.0] * 24 + [10.5], [1e8] * 25, highs=[10.0] * 24 + [11.0], lows=[10.0] * 24 + [10.2])
        self._sec("000003", "丙实业", board="chinext", close=8.0, pct=-20.0, amount=0.8e8)
        self._bars("000003", [10.0] * 24 + [8.0], [0.2e8] * 24 + [0.8e8], highs=[10.0] * 24 + [8.0], lows=[10.0] * 24 + [8.0])
        self._sec("000004", "丁普通", close=10.1, pct=1.0)
        self._bars("000004", [10.0] * 24 + [10.1], [0.5e8] * 25)
        self._sec("000005", "N新股", close=10.5, pct=5.0, listed=30)
        self._bars("000005", [10.0] * 24 + [10.5], [0.5e8] * 25, highs=[10.0] * 24 + [11.0])
        self.conn.commit()

    def _signals(self):
        return {
            "available": True,
            "trade_date": self.td,
            "config": {"thresholds": {"strong_buy": 20.0, "buy": 10.0, "sell": -10.0, "strong_sell": -20.0}},
            "stocks": {
                "000001": {"c": "000001", "n": "甲股份", "b": "main", "cl": 11.0, "pc": 10.0, "am": 3.2,
                           "bs": 46.0, "ss": 16.0, "net": 30.0, "lab": 2, "bars": _bars(46, 16, 20, 30)},
                "000003": {"c": "000003", "n": "丙实业", "b": "chinext", "cl": 8.0, "pc": -20.0, "am": 0.8,
                           "bs": 30.0, "ss": 55.0, "net": -25.0, "lab": -2, "bars": _bars(30, 55, 25, 35)},
            },
            "universe": {"label_counts": {"强买": 32, "买": 574, "观望": 2681, "卖": 2061, "强卖": 421}},
        }

    def _market(self):
        return {
            "limit_up_count": 1,
            "limit_down_count": 2,
            "max_streak": 2,
            "limit_up_ladder": [
                {"code": "000001", "name": "甲股份", "board": "main", "close": 11.0, "pct_chg": 10.0, "streak": 2, "amount": 3.2, "turnover": 5.0}
            ],
            "limit_down": [{"code": "000003", "name": "丙实业", "board": "chinext", "close": 8.0, "pct_chg": -20.0}],
        }

    def test_broken_board(self):
        self._seed()
        rows = monitor.compute_broken_board(self.conn, self.td)
        codes = [x["c"] for x in rows]
        self.assertEqual(codes, ["000002"])
        self.assertAlmostEqual(rows[0]["pc"], 5.0, places=1)
        self.assertAlmostEqual(rows[0]["hp"], 10.0, places=1)

    def test_load_recent_amount(self):
        self._seed()
        st = monitor.load_recent_amount(self.conn, self.td, 20)
        self.assertAlmostEqual(st["000001"]["ratio"], 3.2, places=2)
        self.assertAlmostEqual(st["000001"]["amt"], 3.2, places=2)
        self.assertAlmostEqual(st["000001"]["r5"], 10.0, places=1)
        self.assertAlmostEqual(st["000003"]["ratio"], 4.0, places=2)
        self.assertAlmostEqual(st["000004"]["ratio"], 1.0, places=2)

    def test_watch_signal_info(self):
        info, changes = monitor._watch_signal_info(self._signals())
        self.assertEqual(info["000001"]["tier"], 2)
        self.assertEqual(info["000001"]["ptier"], -1)
        self.assertEqual(info["000003"]["tier"], -2)
        self.assertEqual(info["000003"]["ptier"], -1)
        self.assertEqual(changes["new_buy"], 1)
        self.assertEqual(changes["new_sell"], 1)

    def test_build_payload(self):
        self._seed()
        p = monitor.build_monitor_payload(self.conn, self._signals(), self._market(), self.td)
        self.assertTrue(p["available"])
        self.assertEqual(p["version"], "monitor-v1")
        self.assertEqual(p["date"], self.td)
        st = p["stats"]
        self.assertEqual(st["limit_up"], 1)
        self.assertEqual(st["limit_down"], 2)
        self.assertEqual(st["max_streak"], 2)
        self.assertEqual(st["broken"], 1)
        self.assertEqual(st["surge"], 2)
        self.assertEqual(st["watch"], 2)
        self.assertEqual(st["tier_changes"]["new_buy"], 1)
        self.assertEqual(st["tier_changes"]["new_sell"], 1)
        self.assertEqual(st["candidates"], 3)

        by = {x["c"]: x for x in p["candidates"]}
        self.assertEqual(set(by), {"000001", "000002", "000003"})
        a = by["000001"]
        self.assertEqual(a["lu"], 1)
        self.assertEqual(a["ld"], 0)
        self.assertEqual(a["br"], 0)
        self.assertEqual(a["st"], 2)
        self.assertEqual(a["lab"], 2)
        self.assertEqual(a["tier"], "强买")
        self.assertEqual(a["pt"], "卖")
        self.assertTrue(a["chg"])
        self.assertIn("观察池", a["src"])
        self.assertIn("涨停", a["src"])
        self.assertIn("2连板", a["tags"])
        self.assertTrue(any("信号转强" in t for t in a["tags"]))
        self.assertAlmostEqual(a["amr"], 3.2, places=1)

        b = by["000002"]
        self.assertEqual(b["br"], 1)
        self.assertEqual(b["lu"], 0)
        self.assertIsNone(b["lab"])
        self.assertIsNone(b["tier"])
        self.assertIn("炸板", b["src"])

        c = by["000003"]
        self.assertEqual(c["ld"], 1)
        self.assertEqual(c["tier"], "强卖")
        self.assertEqual(c["pt"], "卖")
        self.assertIn("观察池", c["src"])
        self.assertIn("跌停", c["src"])
        self.assertIn("放量", c["src"])
        self.assertAlmostEqual(c["amr"], 4.0, places=1)
        self.assertIn("跌停", c["tags"])
        self.assertTrue(any("信号转弱" in t for t in c["tags"]))

        # 排序：档位变化/净分为先的候选在前
        self.assertEqual(p["candidates"][0]["c"], "000001")
        text = " ".join(p["notes"])
        for kw in ("非实时", "localStorage", "不构成"):
            self.assertIn(kw, text)
        self.assertIn("盘后快照", p["mode"])

    def test_payload_without_any_data(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(store.SCHEMA)
        p = monitor.build_monitor_payload(conn, {"available": False}, {})
        self.assertFalse(p["available"])
        self.assertIn("reason", p)
        conn.close()

    def test_payload_no_watch_but_market(self):
        self._seed()
        sig = {"available": True, "trade_date": self.td, "config": {}, "stocks": {}, "universe": {}}
        p = monitor.build_monitor_payload(self.conn, sig, self._market(), self.td)
        self.assertTrue(p["available"])
        self.assertEqual(p["stats"]["watch"], 0)
        by = {x["c"]: x for x in p["candidates"]}
        self.assertIn("000001", by)
        self.assertIsNone(by["000001"]["lab"])
        self.assertIn("涨停", by["000001"]["src"])


if __name__ == "__main__":
    unittest.main()
