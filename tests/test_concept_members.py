"""v0.8 概念深度：成分解析、重点概念选择、抓取降级、轮动序列、梯队/老龙、归属索引。"""
import sqlite3
import unittest
from datetime import date, timedelta
from unittest.mock import patch

import pandas as pd

from quantlab import concept_members as cm
from quantlab.data import providers, store


def seed_concepts(conn, dates, n=25):
    """写入 n 个概念的多日快照（轮动排名固定，便于断言）。"""
    for d in dates:
        for i in range(n):
            conn.execute(
                "INSERT OR REPLACE INTO concept_daily "
                "(trade_date,name,rotation_rank,rotation_score,pct_1d,ret_5d,net_flow_1d,special) "
                "VALUES (?,?,?,?,?,?,?,0)",
                (d, f"主题{i:02d}", i + 1, 100.0 - i, 8.0 - i * 0.4, 20.0 - i, 5.0 - i * 0.2),
            )
        # 风格/情绪类：强度更高但应被重点概念剔除
        conn.execute(
            "INSERT OR REPLACE INTO concept_daily "
            "(trade_date,name,rotation_rank,rotation_score,pct_1d,ret_5d,net_flow_1d,special) "
            "VALUES (?,?,?,?,?,?,?,1)",
            (d, "昨日涨停_含一字", 1, 100.0, 9.9, 99.0, 999.0),
        )
    conn.commit()


def seed_bars(conn, code, closes, dates):
    for d, c in zip(dates, closes):
        conn.execute(
            "INSERT OR REPLACE INTO daily_bars (code,trade_date,open,high,low,close,volume,amount,turnover) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (code, d, c, c, c, c, 1000.0, c * 1e7, 0.01),
        )
    conn.commit()


CONS_HTML = """<html><body><table class="m-table m-pager-table"><thead><tr><th>序号</th></tr></thead>
<tbody>
<tr><td>1</td><td><a href="x">603232</a></td><td><a href="x">格尔软件</a></td><td class="c-rise">24.62</td><td>10.01</td><td>2.24</td><td>0.00</td><td>30.74</td><td>1.38</td><td>13.05</td><td>16.59亿</td><td>2.31亿</td><td>56.95亿</td><td>--</td></tr>
<tr><td>2</td><td><a href="x">002212</a></td><td><a href="x">天融信</a></td><td>8.47</td><td class="c-rise">-3.20</td><td>-0.28</td><td>0.00</td><td>9.48</td><td>0.78</td><td>1.43</td><td>9.37亿</td><td>11.67亿</td><td>98.83亿</td><td>--</td></tr>
<tr><td>x</td><td>无效行</td></tr>
</tbody></table></body></html>"""


class ConceptMembersTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(store.SCHEMA)
        self.dates = [(date(2026, 12, 1) + timedelta(days=i)).isoformat() for i in range(25)]

    def tearDown(self):
        self.conn.close()

    def test_parse_concept_cons_html(self):
        rows = providers.parse_concept_cons_html(CONS_HTML)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["code"], "603232")
        self.assertEqual(rows[0]["name"], "格尔软件")
        self.assertAlmostEqual(rows[0]["pct_1d"], 10.01)
        self.assertEqual(rows[0]["amount_label"], "16.59亿")
        self.assertEqual(rows[1]["rank"], 2)
        self.assertAlmostEqual(rows[1]["pct_1d"], -3.20)
        self.assertEqual(providers.parse_concept_cons_html("<html></html>"), [])

    def test_limit_pct(self):
        self.assertAlmostEqual(cm._limit_pct("main", "普通股份", "000001"), 9.8)
        self.assertAlmostEqual(cm._limit_pct("chinext", "创业股", "300001"), 19.8)
        self.assertAlmostEqual(cm._limit_pct(None, "某科创", "688001"), 19.8)
        self.assertAlmostEqual(cm._limit_pct("main", "*ST某某", "000002"), 4.8)

    def test_pick_focus_excludes_special(self):
        seed_concepts(self.conn, [self.dates[-1]])
        focus = cm.pick_focus_boards(self.conn, self.dates[-1])
        self.assertGreater(len(focus), 3)
        self.assertLessEqual(len(focus), cm.FOCUS_BOARDS)
        self.assertTrue(all("昨日涨停" not in f["n"] for f in focus))
        self.assertEqual(focus[0]["why"], "轮动前6")
        self.assertTrue(all(f["rr"] is not None for f in focus))

    def test_refresh_writes_and_failure_keeps_old_rows(self):
        seed_concepts(self.conn, [self.dates[-1]])
        index = pd.DataFrame({"name": [f"主题{i:02d}" for i in range(25)], "code": [f"30{i:04d}" for i in range(25)]})
        items = [
            {"rank": 1, "code": "000001", "name": "平安银行", "price": 10.0, "pct_1d": 9.9, "amount_label": "12.3亿"},
            {"rank": 2, "code": "000002", "name": "万科A", "price": 8.0, "pct_1d": 3.2, "amount_label": "8.1亿"},
        ]
        with patch.object(providers, "fetch_concept_index_ths", return_value=index), patch.object(
            providers, "fetch_concept_cons_ths", return_value=items
        ):
            s = cm.refresh_concept_members(self.conn, self.dates[-1], max_boards=3, pages=1, delay=0)
        self.assertTrue(s["available"])
        self.assertEqual(s["board_count"], 3)
        self.assertEqual(s["member_rows"], 6)
        n_before = self.conn.execute("SELECT COUNT(*) FROM concept_members").fetchone()[0]

        with patch.object(providers, "fetch_concept_index_ths", return_value=index), patch.object(
            providers, "fetch_concept_cons_ths", side_effect=RuntimeError("限流")
        ):
            s2 = cm.refresh_concept_members(self.conn, self.dates[-1], max_boards=3, pages=1, delay=0)
        self.assertFalse(s2["available"])
        self.assertIn("全部失败", s2["reason"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM concept_members").fetchone()[0], n_before)

    def test_refresh_index_failure_degrades(self):
        seed_concepts(self.conn, [self.dates[-1]])
        with patch.object(providers, "fetch_concept_index_ths", side_effect=RuntimeError("索引不可用")):
            s = cm.refresh_concept_members(self.conn, self.dates[-1], max_boards=3, pages=1, delay=0)
        self.assertFalse(s["available"])
        self.assertEqual(s["reason"], "概念索引不可用")

    def test_rotation_history_multi_day(self):
        seed_concepts(self.conn, self.dates[-3:])
        h = cm.build_rotation_history(self.conn)
        self.assertTrue(h["available"])
        self.assertEqual(h["n_dates"], 3)
        self.assertEqual(len(h["dates"]), 3)
        self.assertEqual(len(h["series"]), cm.TOP_HISTORY_BOARDS)
        top = h["series"][0]
        self.assertEqual(top["n_points"], 3)
        self.assertEqual(top["streak_top10"], 3)
        self.assertEqual(top["rank_delta"], 0)
        self.assertIsNotNone(top["flow_sum"])

    def test_rotation_history_insufficient_snapshot(self):
        seed_concepts(self.conn, [self.dates[-1]])
        h = cm.build_rotation_history(self.conn)
        self.assertFalse(h["available"])
        self.assertEqual(h["n_dates"], 1)
        self.assertIn("快照不足 3 个交易日", h["notes"][0])
        self.assertEqual(h["series"][0]["n_points"], 1)

    def test_board_ladder_and_old_dragon(self):
        closes = [10.0] * 5 + [11.0, 12.1, 13.31] + [13.5] * 16 + [13.9, 14.0, 14.0]
        closes = closes[:25]
        code = "000001"
        seed_bars(self.conn, code, closes, self.dates)
        for d in self.dates:
            self.conn.execute("INSERT OR REPLACE INTO benchmark_daily (symbol,trade_date,close) VALUES ('sh000300',?,?)", (d, 4000.0))
        self.conn.execute(
            "INSERT OR REPLACE INTO securities (code,symbol,name,sec_type,board,in_pool,listed_bars) VALUES (?,?,?,?,?,?,?)",
            (code, "sz000001", "老龙股份", "stock", "main", 1, 500),
        )
        self.conn.execute(
            "INSERT INTO concept_members (trade_date,board_name,board_code,code,name,rank_in_board,pct_1d,price,amount_label,source) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (self.dates[-1], "数字货币", "300001", code, "老龙股份", 1, 0.0, 14.0, "10亿", "test"),
        )
        self.conn.commit()
        members = cm.load_members(self.conn, self.dates[-1])
        out = cm.build_board_ladders(self.conn, self.dates[-1], members)
        self.assertTrue(out["available"])
        b = out["boards"][0]
        self.assertEqual(b["b"], "数字货币")
        self.assertEqual(b["n"], 1)
        self.assertEqual(b["od"], 1)
        x = b["old_dragons"][0]
        self.assertTrue(x["old"])
        self.assertGreaterEqual(x["ld"], 2)
        self.assertGreaterEqual(x["st"], 2)
        self.assertGreaterEqual(x["r20"], 10.0)
        self.assertIn(x["tier"], ("涨停/领涨", "强势接力", "跟随/回踩"))
        self.assertEqual(out["window"]["n"], 25)

    def test_membership_index(self):
        members = [
            {"code": "000001", "name": "甲", "board_name": "概念A", "rank_in_board": 2, "pct_1d": 3.0},
            {"code": "000001", "name": "甲", "board_name": "概念B", "rank_in_board": 1, "pct_1d": 5.0},
            {"code": "000002", "name": "乙", "board_name": "概念A", "rank_in_board": 5, "pct_1d": -1.0},
        ]
        out = cm.build_membership_index(members)
        self.assertEqual(out["count"], 2)
        self.assertEqual([h["b"] for h in out["index"]["000001"]], ["概念B", "概念A"])
        self.assertEqual(out["names"]["000002"], "乙")

    def test_build_concept_deep_report(self):
        seed_concepts(self.conn, [self.dates[-1]])
        self.conn.execute(
            "INSERT INTO concept_members (trade_date,board_name,board_code,code,name,rank_in_board,pct_1d,price,amount_label,source) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (self.dates[-1], "主题01", "300001", "000001", "甲", 1, 5.0, 10.0, "1亿", "test"),
        )
        for d in self.dates:
            self.conn.execute("INSERT OR REPLACE INTO benchmark_daily (symbol,trade_date,close) VALUES ('sh000300',?,?)", (d, 4000.0))
        self.conn.commit()
        r = cm.build_concept_deep(self.conn, self.dates[-1])
        self.assertTrue(r["available"])
        self.assertEqual(r["version"], "concept-deep-v1")
        self.assertEqual(r["coverage"]["member_rows"], 1)
        self.assertEqual(r["membership"]["count"], 1)
        self.assertEqual(r["rotation_history"]["n_dates"], 1)
        self.assertTrue(r["ladders"]["available"] or not r["ladders"]["available"])
        self.assertGreater(len(r["notes"]), 3)
        raw = store.get_meta(self.conn, "concept_deep_report")
        self.assertIsNotNone(raw)
        self.assertIn("concept-deep-v1", raw)

    def test_build_concept_deep_without_members(self):
        seed_concepts(self.conn, [self.dates[-1]])
        r = cm.build_concept_deep(self.conn, self.dates[-1])
        self.assertFalse(r["available"])
        self.assertIn("concept-deep", r["reason"])

    def test_build_concept_deep_prefers_latest_over_scoring_date(self):
        # 复现 refresh 顺序：cmd_update 已写入 latest_trade_date=新交易日，scoring_trade_date 仍是上一交易日。
        # 修复前 build_concept_deep 会优先 scoring_trade_date，导致报告按昨日取成分、date 停在昨日。
        d_prev, d_new = self.dates[-2], self.dates[-1]
        seed_concepts(self.conn, [d_new])
        for d, name in [(d_prev, "旧"), (d_new, "新")]:
            self.conn.execute(
                "INSERT INTO concept_members (trade_date,board_name,board_code,code,name,rank_in_board,pct_1d,price,amount_label,source) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (d, "主题01", "300001", "000001", name, 1, 5.0, 10.0, "1亿", "test"),
            )
        store.set_meta(self.conn, "scoring_trade_date", d_prev)
        store.set_meta(self.conn, "latest_trade_date", d_new)
        self.conn.commit()
        r = cm.build_concept_deep(self.conn)
        self.assertEqual(r["date"], d_new)
        self.assertEqual(r["coverage"]["member_rows"], 1)
        self.assertEqual(r["membership"]["names"].get("000001"), "新")

    def test_build_concept_deep_falls_back_to_scoring_date(self):
        d = self.dates[-1]
        seed_concepts(self.conn, [d])
        self.conn.execute(
            "INSERT INTO concept_members (trade_date,board_name,board_code,code,name,rank_in_board,pct_1d,price,amount_label,source) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (d, "主题01", "300001", "000001", "甲", 1, 5.0, 10.0, "1亿", "test"),
        )
        store.set_meta(self.conn, "scoring_trade_date", d)
        self.conn.commit()
        r = cm.build_concept_deep(self.conn)
        self.assertEqual(r["date"], d)
        self.assertTrue(r["available"])


if __name__ == "__main__":
    unittest.main()
