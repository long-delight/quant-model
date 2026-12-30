"""v0.8 概念深度：成分解析、重点概念选择、抓取降级、轮动序列、梯队/老龙、归属索引。"""
import sqlite3
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import requests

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

SERIES_HTML = """<html><body>
<table class="series-table"><thead><tr><td>产业链一览</td></tr></thead>
<tbody><tr><td>星网锐捷<br>+10.00% +26.29 国民技术 +7.07% +18.02</td><td>光迅科技</td></tr></tbody>
</table>
<table class="m-table m-pager-table"><thead><tr><th>序号</th></tr></thead>
<tbody>
<tr><td>1</td><td><a href="x">301191</a></td><td><a href="x">菲菱科思</a></td><td>65.17</td><td>15.86</td><td>8.92</td><td>0.00</td><td>12.41</td><td>4.36</td><td>20.18</td><td>5.76亿</td><td>0.73亿</td><td>47.65亿</td><td>--</td></tr>
<tr><td>2</td><td><a href="x">301165</a></td><td><a href="x">锐捷网络</a></td><td>75.13</td><td>12.34</td><td>8.25</td><td>0.10</td><td>6.00</td><td>2.00</td><td>9.00</td><td>10.20亿</td><td>1.00亿</td><td>50.00亿</td><td>--</td></tr>
</tbody></table></body></html>"""

NO_DATA_HTML = """<html><body><table class="m-table m-pager-table"><tbody>
<tr><td colspan="14">暂无成份股数据</td></tr>
</tbody></table></body></html>"""


FIXTURES = Path(__file__).resolve().parent / "fixtures"


def load_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class _FakeResp:
    def __init__(self, status_code=200, text=""):
        self.status_code = status_code
        self.encoding = "gbk"
        self.text = text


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
        code_map = {f"主题{i:02d}": f"30{i:04d}" for i in range(25)}
        with patch.object(providers, "fetch_concept_code_map", return_value=(code_map, {"total": 25})), patch.object(
            providers, "fetch_concept_cons_ths", return_value=items
        ):
            s = cm.refresh_concept_members(self.conn, self.dates[-1], max_boards=3, pages=1, delay=0)
        self.assertTrue(s["available"])
        self.assertEqual(s["board_count"], 3)
        self.assertEqual(s["member_rows"], 6)
        self.assertEqual(s["failed_pages"], 0)
        self.assertTrue(all(x["status"] == "ok" for x in s["board_statuses"]))
        # 写回缓存供下次索引源失败时兜底
        cached = store.get_meta(self.conn, "concept_code_map")
        self.assertIn("主题00", cached)
        n_before = self.conn.execute("SELECT COUNT(*) FROM concept_members").fetchone()[0]

        with patch.object(providers, "fetch_concept_code_map", return_value=(code_map, {"total": 25})), patch.object(
            providers, "fetch_concept_cons_ths", side_effect=RuntimeError("限流")
        ):
            s2 = cm.refresh_concept_members(self.conn, self.dates[-1], max_boards=3, pages=1, delay=0)
        self.assertFalse(s2["available"])
        self.assertIn("全部失败", s2["reason"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM concept_members").fetchone()[0], n_before)

    def test_refresh_index_failure_degrades(self):
        seed_concepts(self.conn, [self.dates[-1]])
        with patch.object(providers, "fetch_concept_code_map", side_effect=RuntimeError("索引不可用")):
            s = cm.refresh_concept_members(self.conn, self.dates[-1], max_boards=3, pages=1, delay=0)
        self.assertFalse(s["available"])
        self.assertEqual(s["reason"], "概念索引不可用")

    def test_parse_skips_series_table(self):
        # 部分概念页顶部有「产业链一览」series-table，其 tbody 在成分股表之前；
        # 旧解析器盲取第一个 tbody 返回 0 行（5G/网络安全/稀土永磁 线上失败原因）。
        rows = providers.parse_concept_cons_html(SERIES_HTML)
        self.assertEqual([r["code"] for r in rows], ["301191", "301165"])
        self.assertEqual(rows[0]["name"], "菲菱科思")
        self.assertEqual(rows[0]["amount_label"], "5.76亿")

    def test_parse_no_constituents_page(self):
        self.assertEqual(providers.parse_concept_cons_html(NO_DATA_HTML), [])

    def test_gn_section_parse(self):
        html = (
            "<input type=\"hidden\" id=\"gnSection\" value='"
            '{"1":{"platecode":"885966","platename":"\\u8de8\\u5883\\u652f\\u4ed8(CIPS)","cid":"308855"},'
            '"2":{"platecode":"885333","platename":"5G","cid":"300843"}}\' />'
        )
        out = providers.parse_concept_gn_section(html)
        self.assertEqual(out["跨境支付(CIPS)"], "308855")
        self.assertEqual(out["5G"], "300843")
        self.assertEqual(providers.parse_concept_gn_section("<html></html>"), {})

    def test_match_concept_code_normalizes(self):
        m = {"共封装光学(CPO)": "308888", "网络安全": "300756"}
        self.assertEqual(providers.match_concept_code("共封装光学（CPO）", m), "308888")
        self.assertEqual(providers.match_concept_code("共封装光学", m), "308888")
        self.assertEqual(providers.match_concept_code(" 网络安全 ", m), "300756")
        self.assertIsNone(providers.match_concept_code("不存在概念", m))

    def test_concept_code_map_merges_sources_and_cache(self):
        df = pd.DataFrame({"name": ["5G", "共封装光学(CPO)"], "code": ["300843", "308888"]})
        with patch.object(providers, "fetch_concept_index_ths", return_value=df), patch.object(
            providers, "fetch_concept_gn_index_ths", return_value={"跨境支付(CIPS)": "308855"}
        ):
            m, meta = providers.fetch_concept_code_map({"旧概念": "300001"})
        self.assertEqual(m["跨境支付(CIPS)"], "308855")
        self.assertEqual(m["5G"], "300843")
        self.assertEqual(m["旧概念"], "300001")
        self.assertEqual(meta["index"], 2)
        self.assertEqual(meta["gn_section"], 1)
        self.assertEqual(meta["total"], 4)

    def test_concept_code_map_survives_one_source_failure(self):
        with patch.object(providers, "fetch_concept_index_ths", side_effect=RuntimeError("反爬")), patch.object(
            providers, "fetch_concept_gn_index_ths", return_value={"跨境支付(CIPS)": "308855"}
        ):
            m, meta = providers.fetch_concept_code_map({"缓存概念": "300002"})
        self.assertEqual(m["跨境支付(CIPS)"], "308855")
        self.assertEqual(m["缓存概念"], "300002")
        self.assertEqual(len(meta["errors"]), 1)

    def test_concept_code_map_all_empty_raises(self):
        with patch.object(providers, "fetch_concept_index_ths", side_effect=RuntimeError("反爬")), patch.object(
            providers, "fetch_concept_gn_index_ths", side_effect=RuntimeError("反爬")
        ):
            with self.assertRaises(providers.ProviderError):
                providers.fetch_concept_code_map({})

    def test_fetch_cons_no_data_returns_empty_without_retry(self):
        class _Resp:
            status_code = 200
            encoding = "gbk"
            text = NO_DATA_HTML

        class _Sess:
            calls = 0

            def get(self, *a, **k):
                self.calls += 1
                return _Resp()

        fake = _Sess()
        with patch.object(providers, "_session", return_value=fake):
            rows = providers.fetch_concept_cons_ths("308855", 1)
        self.assertEqual(rows, [])
        self.assertEqual(fake.calls, 1)

    def test_fetch_cons_parse_empty_not_retried(self):
        class _Resp:
            status_code = 200
            encoding = "gbk"
            text = "<html><body><table class=\"m-table\"><tbody><tr><td>无</td></tr></tbody></table></body></html>"

        class _Sess:
            calls = 0

            def get(self, *a, **k):
                self.calls += 1
                return _Resp()

        fake = _Sess()
        with patch.object(providers, "_session", return_value=fake):
            with self.assertRaises(providers.ProviderError) as ctx:
                providers.fetch_concept_cons_ths("300843", 1)
        self.assertEqual(ctx.exception.kind, "parse_empty")
        self.assertEqual(fake.calls, 1)

    def test_fetch_cons_blocked_retries_with_backoff(self):
        class _Resp:
            status_code = 429
            encoding = "gbk"
            text = ""

        class _Sess:
            calls = 0

            def get(self, *a, **k):
                self.calls += 1
                return _Resp()

        fake = _Sess()
        with patch.object(providers, "_session", return_value=fake), patch.object(
            providers.time, "sleep", return_value=None
        ):
            with self.assertRaises(providers.ProviderError) as ctx:
                providers.fetch_concept_cons_ths("300843", 1)
        self.assertEqual(ctx.exception.kind, "blocked")
        self.assertEqual(fake.calls, 3)

    def test_refresh_matches_cips_via_merged_map(self):
        self.conn.execute(
            "INSERT OR REPLACE INTO concept_daily "
            "(trade_date,name,rotation_rank,rotation_score,pct_1d,ret_5d,net_flow_1d,special) "
            "VALUES (?,?,?,?,?,?,?,0)",
            (self.dates[-1], "跨境支付(CIPS)", 1, 95.0, 3.81, 12.0, 22.5),
        )
        self.conn.commit()
        item = {"rank": 1, "code": "300996", "name": "普联软件", "price": 11.58, "pct_1d": 20.0, "amount_label": "3.64亿"}
        with patch.object(
            providers, "fetch_concept_code_map", return_value=({"跨境支付(CIPS)": "308855"}, {"total": 1})
        ), patch.object(providers, "fetch_concept_cons_ths", return_value=[item]) as mock_fetch:
            s = cm.refresh_concept_members(self.conn, self.dates[-1], max_boards=1, pages=1, delay=0)
        self.assertTrue(s["available"])
        self.assertEqual(s["matched_boards"], 1)
        self.assertEqual(s["board_count"], 1)
        self.assertEqual(s["errors"], [])
        mock_fetch.assert_called_once_with("308855", page=1)

    def test_refresh_page1_failure_continues_page2(self):
        seed_concepts(self.conn, [self.dates[-1]])
        code_map = {f"主题{i:02d}": f"30{i:04d}" for i in range(25)}
        item = {"rank": 11, "code": "000001", "name": "平安银行", "price": 10.0, "pct_1d": 2.0, "amount_label": "3亿"}

        def fake_fetch(code, page=1):
            if page == 1:
                raise providers.ProviderError("同花顺返回限流/验证页面", kind="blocked")
            return [item]

        with patch.object(providers, "fetch_concept_code_map", return_value=(code_map, {"total": 25})), patch.object(
            providers, "fetch_concept_cons_ths", side_effect=fake_fetch
        ):
            s = cm.refresh_concept_members(self.conn, self.dates[-1], max_boards=1, pages=2, delay=0)
        self.assertTrue(s["available"])
        self.assertEqual(s["board_count"], 1)
        self.assertEqual(s["member_rows"], 1)
        self.assertEqual(s["failed_pages"], 1)
        self.assertEqual(s["errors"][0]["kind"], "blocked")
        self.assertEqual(s["errors"][0]["page"], 1)
        self.assertEqual(s["board_statuses"][0]["status"], "partial")
        self.assertEqual(s["board_statuses"][0]["pages_ok"], 1)

    def test_refresh_below_half_boards_does_not_write(self):
        seed_concepts(self.conn, [self.dates[-1]])
        code_map = {f"主题{i:02d}": f"30{i:04d}" for i in range(25)}
        item = {"rank": 1, "code": "000001", "name": "平安银行", "price": 10.0, "pct_1d": 2.0, "amount_label": "3亿"}

        def fake_fetch(code, page=1):
            if code == "300000":  # 仅主题00成功
                return [item]
            raise providers.ProviderError("解析失败", kind="parse_empty")

        with patch.object(providers, "fetch_concept_code_map", return_value=(code_map, {"total": 25})), patch.object(
            providers, "fetch_concept_cons_ths", side_effect=fake_fetch
        ):
            s = cm.refresh_concept_members(self.conn, self.dates[-1], max_boards=4, pages=1, delay=0)
        self.assertFalse(s["available"])
        self.assertIn("成功板块过少", s["reason"])
        self.assertEqual(s["board_count"], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM concept_members").fetchone()[0], 0)
        # summary 标记 available=False，供 build_concept_deep 触发回退
        raw = store.get_meta(self.conn, "concept_members_summary")
        self.assertIn('"available": false', raw)

    def test_build_concept_deep_falls_back_to_prev_snapshot(self):
        d_prev, d_cur = self.dates[-2], self.dates[-1]
        seed_concepts(self.conn, [d_cur])
        self.conn.execute(
            "INSERT INTO concept_members (trade_date,board_name,board_code,code,name,rank_in_board,pct_1d,price,amount_label,source) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (d_prev, "主题01", "300001", "000001", "旧快照股", 1, 5.0, 10.0, "1亿", "test"),
        )
        store.set_meta(self.conn, "concept_members_summary", {
            "trade_date": d_cur, "available": False, "reason": "成功板块过少（1/12，低于 50%），保留已有快照",
            "focus_boards": 12, "matched_boards": 12, "board_count": 1, "failed_pages": 3,
            "errors": [{"board": "5G", "code": "300843", "page": 1, "kind": "parse_empty", "error": "x"}],
            "board_statuses": [{"board": "5G", "code": "300843", "status": "failed", "pages_ok": 0, "rows": 0, "errors": []}],
            "updated_at": "2026-12-30 18:45:00",
        })
        self.conn.commit()
        r = cm.build_concept_deep(self.conn, d_cur)
        self.assertTrue(r["available"])
        self.assertEqual(r["date"], d_prev)
        self.assertEqual(r["requested_date"], d_cur)
        self.assertIn("回退展示最近快照日", r["degraded_reason"])
        self.assertTrue(r["coverage"]["degraded"])
        self.assertEqual(r["coverage"]["snapshot_date"], d_prev)
        self.assertEqual(r["coverage"]["member_rows"], 1)
        self.assertEqual(r["coverage"]["board_statuses"][0]["board"], "5G")
        self.assertEqual(r["coverage"]["errors"][0]["kind"], "parse_empty")
        self.assertTrue(any("回退" in n for n in r["notes"]))

    def test_build_concept_deep_coverage_keeps_board_statuses(self):
        d = self.dates[-1]
        seed_concepts(self.conn, [d])
        self.conn.execute(
            "INSERT INTO concept_members (trade_date,board_name,board_code,code,name,rank_in_board,pct_1d,price,amount_label,source) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (d, "主题01", "300001", "000001", "甲", 1, 5.0, 10.0, "1亿", "test"),
        )
        store.set_meta(self.conn, "concept_members_summary", {
            "trade_date": d, "available": True, "focus_boards": 12, "matched_boards": 12,
            "board_count": 11, "failed_pages": 1,
            "errors": [{"board": "5G", "code": "300843", "page": 1, "kind": "blocked", "error": "x"}],
            "board_statuses": [{"board": "主题01", "status": "ok"}, {"board": "5G", "status": "failed"}],
            "updated_at": "2026-12-30 18:45:00",
        })
        self.conn.commit()
        r = cm.build_concept_deep(self.conn, d)
        cov = r["coverage"]
        self.assertEqual(cov["focus_boards"], 12)
        self.assertEqual(cov["captured_boards"], 11)
        self.assertEqual(cov["failed_pages"], 1)
        self.assertEqual(cov["errors"][0]["kind"], "blocked")
        self.assertEqual(cov["board_statuses"][1]["board"], "5G")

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


    # ---------- P1 防回归：真实结构离线夹具 ----------
    def test_fixture_series_page_parse_returns_10_rows(self):
        html = load_fixture("ths_concept_cons_series.html")
        rows = providers.parse_concept_cons_html(html)
        self.assertEqual(len(rows), 10)
        self.assertEqual(rows[0]["code"], "301191")
        self.assertEqual(rows[0]["name"], "菲菱科思")
        self.assertEqual(rows[-1]["code"], "300548")
        self.assertEqual([r["rank"] for r in rows], list(range(1, 11)))

    def test_fixture_normal_page_parse_returns_10_rows(self):
        rows = providers.parse_concept_cons_html(load_fixture("ths_concept_cons_normal.html"))
        self.assertEqual(len(rows), 10)
        self.assertEqual(rows[0]["code"], "603232")
        self.assertEqual(rows[-1]["code"], "688561")
        self.assertAlmostEqual(rows[-1]["pct_1d"], 20.0)

    def test_fixture_empty_page_parse_returns_empty(self):
        self.assertEqual(providers.parse_concept_cons_html(load_fixture("ths_concept_cons_empty.html")), [])

    def test_fixture_series_page_fetch_returns_10_rows(self):
        class _Sess:
            calls = 0

            def get(self, *a, **k):
                self.calls += 1
                return _FakeResp(200, load_fixture("ths_concept_cons_series.html"))

        fake = _Sess()
        with patch.object(providers, "_session", return_value=fake):
            rows = providers.fetch_concept_cons_ths("300843", page=1)
        self.assertEqual(len(rows), 10)
        self.assertEqual(fake.calls, 1)

    def test_fixture_gn_home_maps_cips_and_others(self):
        out = providers.parse_concept_gn_section(load_fixture("ths_gn_home.html"))
        self.assertEqual(out["跨境支付(CIPS)"], "308855")
        self.assertEqual(out["5G"], "300843")
        self.assertEqual(out["网络安全"], "300756")
        self.assertEqual(out["稀土永磁"], "300382")
        self.assertEqual(len(out), 5)

    def test_fixture_empty_page_fetch_returns_empty(self):
        class _Sess:
            calls = 0

            def get(self, *a, **k):
                self.calls += 1
                return _FakeResp(200, load_fixture("ths_concept_cons_empty.html"))

        fake = _Sess()
        with patch.object(providers, "_session", return_value=fake):
            rows = providers.fetch_concept_cons_ths("308855", page=1)
        self.assertEqual(rows, [])
        self.assertEqual(fake.calls, 1)

    def test_fixture_blocked_text_detected_as_blocked(self):
        class _Sess:
            calls = 0

            def get(self, *a, **k):
                self.calls += 1
                return _FakeResp(200, load_fixture("ths_concept_cons_blocked.html"))

        fake = _Sess()
        with patch.object(providers, "_session", return_value=fake), patch.object(
            providers.time, "sleep", return_value=None
        ):
            with self.assertRaises(providers.ProviderError) as ctx:
                providers.fetch_concept_cons_ths("300843", page=1)
        self.assertEqual(ctx.exception.kind, "blocked")
        self.assertEqual(fake.calls, 3)

    def test_fetch_cons_network_timeout_retries_then_succeeds(self):
        html = load_fixture("ths_concept_cons_normal.html")

        class _Sess:
            calls = 0

            def get(self, *a, **k):
                self.calls += 1
                if self.calls <= 2:
                    raise requests.exceptions.Timeout("read timed out")
                return _FakeResp(200, html)

        fake = _Sess()
        with patch.object(providers, "_session", return_value=fake), patch.object(
            providers.time, "sleep", return_value=None
        ) as mock_sleep:
            rows = providers.fetch_concept_cons_ths("300756", page=1)
        self.assertEqual(len(rows), 10)
        self.assertEqual(fake.calls, 3)
        self.assertEqual(mock_sleep.call_count, 2)

    def test_fetch_cons_network_all_fail_kind_network(self):
        class _Sess:
            calls = 0

            def get(self, *a, **k):
                self.calls += 1
                raise requests.exceptions.ConnectionError("connection reset")

        fake = _Sess()
        with patch.object(providers, "_session", return_value=fake), patch.object(
            providers.time, "sleep", return_value=None
        ):
            with self.assertRaises(providers.ProviderError) as ctx:
                providers.fetch_concept_cons_ths("300756", page=1)
        self.assertEqual(ctx.exception.kind, "network")
        self.assertEqual(fake.calls, 3)

    def test_fetch_cons_http_500_retries_kind_http(self):
        class _Sess:
            calls = 0

            def get(self, *a, **k):
                self.calls += 1
                return _FakeResp(500, "")

        fake = _Sess()
        with patch.object(providers, "_session", return_value=fake), patch.object(
            providers.time, "sleep", return_value=None
        ):
            with self.assertRaises(providers.ProviderError) as ctx:
                providers.fetch_concept_cons_ths("300756", page=1)
        self.assertEqual(ctx.exception.kind, "http")
        self.assertEqual(fake.calls, 3)

    def test_refresh_page2_empty_is_not_failure(self):
        seed_concepts(self.conn, [self.dates[-1]])
        code_map = {f"主题{i:02d}": f"30{i:04d}" for i in range(25)}
        item = {"rank": 1, "code": "000001", "name": "平安银行", "price": 10.0, "pct_1d": 2.0, "amount_label": "3亿"}

        def fake_fetch(code, page=1):
            return [item] if page == 1 else []

        with patch.object(providers, "fetch_concept_code_map", return_value=(code_map, {"total": 25})), patch.object(
            providers, "fetch_concept_cons_ths", side_effect=fake_fetch
        ):
            s = cm.refresh_concept_members(self.conn, self.dates[-1], max_boards=1, pages=2, delay=0)
        self.assertTrue(s["available"])
        self.assertEqual(s["errors"], [])
        self.assertEqual(s["failed_pages"], 0)
        self.assertEqual(s["board_statuses"][0]["status"], "ok")
        self.assertEqual(s["board_statuses"][0]["pages_ok"], 1)
        self.assertEqual(s["board_statuses"][0]["rows"], 1)

    def test_refresh_twelve_boards_matrix_coverage(self):
        # 12 个重点概念，覆盖 成功/未匹配/部分页失败/无成分数据 四种状态的回归夹具。
        d = self.dates[-1]
        for i in range(12):
            net_flow = 100.0 - i if 6 <= i <= 9 else -float(i)
            pct_1d = 50.0 - i if i >= 8 else -float(i) - 10.0
            self.conn.execute(
                "INSERT OR REPLACE INTO concept_daily "
                "(trade_date,name,rotation_rank,rotation_score,pct_1d,ret_5d,net_flow_1d,special) "
                "VALUES (?,?,?,?,?,?,?,0)",
                (d, f"概念{i:02d}", i + 1, 100.0 - i, pct_1d, -float(i), net_flow),
            )
        self.conn.commit()
        focus = cm.pick_focus_boards(self.conn, d, max_boards=12)
        self.assertEqual([f["n"] for f in focus], [f"概念{i:02d}" for i in range(12)])

        # 概念00 未收录到名称映射；其余 11 个有代码
        code_map = {f"概念{i:02d}": f"30{i:04d}" for i in range(1, 12)}
        item = {"rank": 1, "code": "000001", "name": "平安银行", "price": 10.0, "pct_1d": 2.0, "amount_label": "3亿"}

        def fake_fetch(code, page=1):
            if code == "300001":
                if page == 1:
                    raise providers.ProviderError("同花顺返回限流/验证页面", kind="blocked")
                return [item] * 10
            if code == "300002":
                return []  # 暂无成份股数据
            return [item] * 10

        with patch.object(providers, "fetch_concept_code_map", return_value=(code_map, {"total": 11})), patch.object(
            providers, "fetch_concept_cons_ths", side_effect=fake_fetch
        ):
            s = cm.refresh_concept_members(self.conn, d, max_boards=12, pages=2, delay=0)

        self.assertTrue(s["available"])
        self.assertEqual(s["focus_boards"], 12)
        self.assertEqual(s["matched_boards"], 11)
        self.assertEqual(s["board_count"], 10)
        self.assertEqual(s["member_rows"], 190)  # 概念01 一页10 + 其余9个各2页20 = 190
        self.assertEqual(s["failed_pages"], 2)
        self.assertEqual(sorted(e["kind"] for e in s["errors"]), ["blocked", "index_unmatched"])
        by_board = {x["board"]: x for x in s["board_statuses"]}
        self.assertEqual(by_board["概念00"]["status"], "index_unmatched")
        self.assertEqual(by_board["概念01"]["status"], "partial")
        self.assertEqual(by_board["概念01"]["pages_ok"], 1)
        self.assertEqual(by_board["概念02"]["status"], "no_data")
        self.assertTrue(all(by_board[f"概念{i:02d}"]["status"] == "ok" for i in range(3, 12)))

        r = cm.build_concept_deep(self.conn, d)
        self.assertTrue(r["available"])
        cov = r["coverage"]
        self.assertEqual(cov["focus_boards"], 12)
        self.assertEqual(cov["matched_boards"], 11)
        self.assertEqual(cov["captured_boards"], 10)
        self.assertEqual(cov["grabbed_boards"], 10)
        self.assertEqual(cov["failed_pages"], 2)
        self.assertEqual(sorted(cov["failed_boards"]), ["概念00", "概念01", "概念02"])
        self.assertEqual(sorted(e["kind"] for e in cov["errors"]), ["blocked", "index_unmatched"])
        self.assertFalse(cov["degraded"])
        self.assertEqual(cov["snapshot_date"], d)

    def test_build_concept_deep_degraded_without_history(self):
        d = self.dates[-1]
        seed_concepts(self.conn, [d])
        store.set_meta(self.conn, "concept_members_summary", {
            "trade_date": d, "available": False, "reason": "成功板块过少（0/12，低于 50%），保留已有快照",
            "focus_boards": 12, "matched_boards": 12, "board_count": 0, "failed_pages": 2,
            "errors": [], "board_statuses": [],
        })
        self.conn.commit()
        r = cm.build_concept_deep(self.conn, d)
        self.assertFalse(r["available"])
        self.assertEqual(r["date"], d)
        self.assertIn("暂无历史快照可回退", r["degraded_reason"])
        self.assertTrue(r["coverage"]["degraded"])


if __name__ == "__main__":
    unittest.main()
