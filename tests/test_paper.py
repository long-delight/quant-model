"""离线模拟盘后端数据导出测试：配置、冻结标的池、复用观察池K线/补齐额外K线、基准对齐与生成。"""
import json
import sqlite3
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from quantlab import paper
from quantlab.data import store


def _days(n, start=date(2025, 1, 2)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


class TestPaperPayload(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        store.init_db(self.conn)
        self.days = _days(30)
        secs = [
            {"code": "600001", "symbol": "sh600001", "name": "主板样本", "sec_type": "stock", "board": "main", "etf_category": None, "is_st": 0, "in_pool": 1},
            {"code": "300001", "symbol": "sz300001", "name": "创业板样本", "sec_type": "stock", "board": "chinext", "etf_category": None, "is_st": 0, "in_pool": 1},
            {"code": "510001", "symbol": "sh510001", "name": "ETF样本", "sec_type": "etf", "board": "etf", "etf_category": "broad", "is_st": 0, "in_pool": 1},
        ]
        store.upsert_securities(self.conn, secs)
        bars = []
        for j, s in enumerate(secs):
            for i, d in enumerate(self.days):
                px = 10 + j + i * 0.1
                bars.append((s["code"], d, px, px + 0.2, px - 0.1, px + 0.05, 1e6, 1e7, 0.01))
        self.conn.executemany(
            "INSERT INTO daily_bars(code, trade_date, open, high, low, close, volume, amount, turnover) VALUES (?,?,?,?,?,?,?,?,?)",
            bars,
        )
        self.conn.executemany(
            "INSERT INTO benchmark_daily(symbol, trade_date, close) VALUES ('sh000300', ?, ?)",
            [(d, 4000 + i) for i, d in enumerate(self.days)],
        )
        store.set_meta(self.conn, "scoring_trade_date", self.days[-1])
        store.set_meta(self.conn, "latest_trade_date", self.days[-1])
        self.conn.commit()
        self.tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self.tmp.name)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _write_universe(self, codes):
        p = self.tmpdir / "universe.json"
        p.write_text(json.dumps({"version": "paper-universe-v1", "source": "测试池", "codes": codes}, ensure_ascii=False), encoding="utf-8")
        return p

    def test_payload_reuse_extra_and_benchmark(self):
        up = self._write_universe(["600001", "300001", "510001", "999999"])
        dates = self.days[-20:]
        sig = {
            "available": True,
            "dates": dates,
            "stocks": {
                "600001": {"c": "600001", "n": "主板样本", "p": "main", "b": "main", "bars": [[i, 10.0, 10.1, 9.9, 10.0, 100.0] for i in range(len(dates))]},
            },
        }
        cfgp = self.tmpdir / "cfg.json"
        cfgp.write_text(json.dumps({"initial_capital": 60000, "max_single_position_pct": 0.5, "limit_pct": {"main": 0.05}}), encoding="utf-8")
        out = paper.build_paper_payload(self.conn, sig, config_path=cfgp, universe_path=up)
        self.assertTrue(out["available"])
        self.assertEqual([u["c"] for u in out["universe"]], ["600001", "300001", "510001"])
        self.assertEqual(out["missing_codes"], ["999999"])
        self.assertEqual(out["reused_from_signals"], 1)
        self.assertIn("300001", out["extra_bars"])
        self.assertIn("510001", out["extra_bars"])
        self.assertNotIn("600001", out["extra_bars"])
        # 额外K线按 dates 窗口对齐，量单位为万股
        b = out["extra_bars"]["300001"]
        self.assertEqual(len(b), len(dates))
        self.assertEqual(b[0][0], 0)
        self.assertAlmostEqual(b[-1][5], 100.0, places=1)
        self.assertGreater(b[-1][4], b[0][4])
        # 基准与日期等长
        self.assertEqual(len(out["benchmark"]), len(dates))
        self.assertEqual(out["benchmark"], [4000 + self.days.index(d) for d in dates])
        # 配置覆盖
        self.assertEqual(out["config"]["initial_capital"], 60000.0)
        self.assertEqual(out["config"]["max_single_position_pct"], 0.5)
        self.assertAlmostEqual(out["config"]["limit_pct"]["main"], 0.05)
        self.assertAlmostEqual(out["config"]["limit_pct"]["chinext"], 0.20)  # 未覆盖时沿用默认
        # 元数据板块映射
        pools = {u["c"]: u["p"] for u in out["universe"]}
        self.assertEqual(pools, {"600001": "main", "300001": "chinext", "510001": "etf"})

    def test_payload_without_signals_builds_all_extra(self):
        up = self._write_universe(["600001", "300001"])
        out = paper.build_paper_payload(self.conn, None, universe_path=up)
        self.assertTrue(out["available"])
        self.assertEqual(out["reused_from_signals"], 0)
        self.assertEqual(set(out["extra_bars"].keys()), {"600001", "300001"})
        # 无 signals 时 dates 取最近 kline_bars（默认140，但库仅30天）
        self.assertEqual(len(out["dates"]), 30)
        self.assertEqual(len(out["extra_bars"]["600001"]), 30)

    def test_empty_universe_unavailable(self):
        up = self._write_universe([])
        out = paper.build_paper_payload(self.conn, None, universe_path=up)
        self.assertFalse(out["available"])

    def test_generate_universe_signals_and_fallback(self):
        out_path = self.tmpdir / "gen.json"
        store.set_meta(self.conn, "signal_report", {"watchlist": ["300001", "600001", "300001"], "stocks": {}})
        info = paper.generate_universe(self.conn, from_signals=True, path=out_path)
        self.assertEqual(info["codes"], ["300001", "600001"])
        self.assertEqual(info["count"], 2)
        doc = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertEqual(doc["source"], "v0.6 信号观察池（signals.watchlist）")
        # 无信号报告时按池排名取前列
        store.set_meta(self.conn, "signal_report", {"watchlist": []})
        for code, pool, rank in (("600001", "main", 1), ("300001", "chinext", 1), ("510001", "etf", 1)):
            self.conn.execute(
                "INSERT INTO scores(trade_date, code, pool, composite, rank, n_factors, weight_coverage, flags, eligible) VALUES (?,?,?,?,?,?,?,?,?)",
                (self.days[-1], code, pool, 70.0, rank, 18, 1.0, "", 1),
            )
        self.conn.commit()
        info2 = paper.generate_universe(self.conn, from_signals=True, path=out_path)
        self.assertEqual(set(info2["codes"]), {"600001", "300001", "510001"})
        self.assertIn("打分前列", info2["source"])


if __name__ == "__main__":
    unittest.main()
