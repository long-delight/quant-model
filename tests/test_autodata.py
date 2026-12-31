"""v0.18 自动抓取管道测试：规则加载、状态、数据集抓取（mock HTTP）、概念离线回填。"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from quantlab import autodata as ad
from quantlab.data import store


class _ConnCase(unittest.TestCase):
    """统一管理临时目录与 SQLite 连接（Windows 需先关连接再删目录）。"""

    def _conn(self) -> sqlite3.Connection:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        conn = store.connect(str(Path(td.name) / "t.db"))
        store.init_db(conn)
        self.addCleanup(conn.close)
        return conn


def _seed_bars_and_members(conn: sqlite3.Connection) -> None:
    dates = [f"2026-01-{d:02d}" for d in range(1, 16)] + [f"2026-02-{d:02d}" for d in range(1, 11)]
    rows = []
    for code in ("600000", "000001", "300750"):
        px = 10.0
        for d in dates:
            px *= 1.01 if code != "300750" else 0.99
            rows.append((code, d, round(px, 4)))
    conn.executemany(
        "INSERT INTO daily_bars(code, trade_date, close, volume, amount, open, high, low) VALUES(?,?,?,?,?,?,?,?)",
        [(c, d, p, 1000.0, 10000.0, p, p, p) for c, d, p in rows],
    )
    for code in ("600000", "000001", "300750"):
        conn.execute(
            "INSERT INTO board_members(board_name, src_code, code, name, snapshot_date) VALUES('测试概念','pt1',?,?, '2026-01-01')",
            (code, code),
        )
    conn.commit()


class HelperTests(_ConnCase):
    def test_quarter_ends(self):
        qs = ad._quarter_ends(4)
        self.assertEqual(len(qs), 4)
        self.assertTrue(all(q in ("03-31", "06-30", "09-30", "12-31") for q in (x[5:] for x in qs)))
        self.assertEqual(sorted(qs), qs)

    def test_sina_prefix(self):
        self.assertEqual(ad._sina_prefix("600000"), "sh")
        self.assertEqual(ad._sina_prefix("000001"), "sz")
        self.assertEqual(ad._sina_prefix("300750"), "sz")
        self.assertIsNone(ad._sina_prefix("830799"))
        self.assertIsNone(ad._sina_prefix("510300"))

    def test_state_roundtrip(self):
        conn = self._conn()
        ad._save_state(conn, {"lhb": {"last_source_date": "2026-12-30"}})
        self.assertEqual(ad._state(conn).get("lhb", {}).get("last_source_date"), "2026-12-30")

    def test_should_fetch_interval(self):
        conn = self._conn()
        rules = {"datasets": {"lhb": {"refresh_interval_hours": 20}}}
        self.assertTrue(ad._should_fetch(conn, "lhb", rules))
        ad._save_state(conn, {"lhb": {"last_success": ad.now_str()}})
        self.assertFalse(ad._should_fetch(conn, "lhb", rules))

    def test_rules_file_loads(self):
        rules = ad.load_rules()
        self.assertIn("policy", rules)
        for name in ("moneyflow", "lhb", "margin", "finance", "concept_history"):
            self.assertIn(name, rules["datasets"])
            self.assertIn("enabled", rules["datasets"][name])


class MarginFetchTests(_ConnCase):
    def test_margin_rows_pit_shift(self):
        conn = self._conn()
        rules = {
            "policy": {"max_retries": 0},
            "datasets": {"margin": {"enabled": True, "backfill_days": 1, "pit_shift_days": 1}},
        }

        def fake_dc_get(session, params, policy):
            return {
                "data": [
                    {"SCODE": "600000", "RZYE": 1.0e8, "RZMRE": 2.0e6, "RQYE": 5e4},
                    {"SCODE": "000001", "RZYE": 2.0e8},
                    {"SCODE": "bad", "RZYE": 9},
                ],
                "pages": 1,
            }

        orig = ad._em_dc_get
        ad._em_dc_get = fake_dc_get
        try:
            res = ad._fetch_margin(conn, rules, print)
        finally:
            ad._em_dc_get = orig
        self.assertEqual(res["status"], "ok")
        self.assertGreater(res["rows"], 0)
        sample = conn.execute(
            "SELECT code, trade_date, values_json FROM imported_data WHERE dataset='margin' AND code='600000' LIMIT 1"
        ).fetchone()
        vals = json.loads(sample["values_json"])
        self.assertEqual(vals.get("margin_balance"), 1.0e8)


class LhbFetchTests(_ConnCase):
    def test_lhb_merge_same_day_reasons(self):
        conn = self._conn()
        rules = {"policy": {"max_retries": 0}, "datasets": {"lhb": {"enabled": True, "backfill_days": 1}}}

        def fake_dc_get(session, params, policy):
            return {
                "data": [
                    {"SECURITY_CODE": "600000", "BILLBOARD_NET_AMT": 100.0, "BILLBOARD_BUY_AMT": 500.0, "BILLBOARD_SELL_AMT": 400.0, "EXPLANATION": "日涨幅偏离"},
                    {"SECURITY_CODE": "600000", "BILLBOARD_NET_AMT": 50.0, "EXPLANATION": "换手率达20%"},
                    {"SECURITY_CODE": "000001", "BILLBOARD_NET_AMT": -30.0, "EXPLANATION": "跌幅偏离"},
                ],
                "pages": 1,
            }

        orig = ad._em_dc_get
        ad._em_dc_get = fake_dc_get
        try:
            res = ad._fetch_lhb(conn, rules, print)
        finally:
            ad._em_dc_get = orig
        self.assertEqual(res["status"], "ok")
        rows = conn.execute("SELECT code, values_json FROM imported_data WHERE dataset='lhb'").fetchall()
        by_code = {r["code"]: json.loads(r["values_json"]) for r in rows}
        self.assertEqual(by_code["600000"]["net_buy"], 150.0)
        self.assertIn("日涨幅偏离", by_code["600000"]["reason"])
        self.assertIn("换手率", by_code["600000"]["reason"])
        self.assertEqual(by_code["000001"]["net_buy"], -30.0)


class ConceptBackfillTests(_ConnCase):
    def test_backfill_computes_board_history(self):
        conn = self._conn()
        _seed_bars_and_members(conn)
        rules = {
            "policy": {},
            "datasets": {"concept_history": {"enabled": True, "backfill_days": 100, "min_members": 2}},
        }
        res = ad.backfill_concept_history(conn, rules, print)
        self.assertEqual(res["status"], "ok")
        self.assertGreater(res["backfilled"], 0)
        rows = conn.execute(
            "SELECT trade_date, values_json FROM imported_data WHERE dataset='concept_history' AND code='测试概念'"
        ).fetchall()
        self.assertGreater(len(rows), 5)
        v = json.loads(rows[-1]["values_json"])
        self.assertIn("pct_5d", v)
        # 等权两股上涨 → 板块 pct_5d 为正
        self.assertGreater(v["pct_5d"], 0)


class RunAutodataTests(_ConnCase):
    def test_error_keeps_old_and_summary_written(self):
        conn = self._conn()
        orig = ad._fetch_margin
        ad._fetch_margin = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
        try:
            meta = ad.run_autodata(conn, only=["margin"], progress=lambda *_: None)
        finally:
            ad._fetch_margin = orig
        self.assertEqual(meta["datasets"]["margin"]["status"], "error")
        self.assertIn("boom", meta["datasets"]["margin"]["error"])
        st = json.loads(store.get_meta(conn, "autodata_summary"))
        self.assertEqual(st["datasets"]["margin"]["status"], "error")

    def test_run_writes_state(self):
        conn = self._conn()
        orig = ad._fetch_margin
        ad._fetch_margin = lambda *a, **k: {"status": "ok", "rows": 3}
        try:
            ad.run_autodata(conn, only=["margin"], progress=lambda *_: None)
        finally:
            ad._fetch_margin = orig
        st = json.loads(store.get_meta(conn, "autodata_summary"))
        self.assertEqual(st["datasets"]["margin"]["rows"], 3)
        self.assertEqual(st["degrade"], "keep_old")


if __name__ == "__main__":
    unittest.main()
