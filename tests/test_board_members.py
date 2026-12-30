"""v0.14 板块完整成分股：名称匹配、腾讯概念成分抓取、缓存/TTL/预算、失败降级与前端数据导出。"""
import json
import re
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import requests

from quantlab import board_members as bm
from quantlab import web_build
from quantlab.data import providers, store

ROOT = Path(__file__).resolve().parent.parent


def mem_conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    store.init_db(conn)
    return conn


def seed_boards(conn, trade_date, pairs):
    """pairs: [(name, rotation_rank)]；写入 concept_daily（含 board_code=None）。"""
    for name, rank in pairs:
        conn.execute(
            "INSERT OR REPLACE INTO concept_daily "
            "(trade_date,name,rotation_rank,rotation_score,pct_1d,ret_5d,net_flow_1d,special) "
            "VALUES (?,?,?,?,?,?,?,0)",
            (trade_date, name, rank, 100.0 - rank, 1.5, 2.0, 3.0),
        )
    conn.commit()


def seed_security(conn, code, name="测试股", board="main", is_st=0, trade_date="2026-12-30",
                  close=10.0, pct=1.25, amount=2.5e8, turnover=0.032):
    conn.execute(
        "INSERT OR REPLACE INTO securities "
        "(code,symbol,name,sec_type,board,etf_category,is_st,in_pool,listed_bars,latest_trade_date,"
        "latest_close,prev_close,pct_chg,volume,amount,turnover,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (code, ("sh" if code.startswith(("6", "9")) else ("bj" if code.startswith(("4", "8")) else "sz")) + code,
         name, "stock", board, None, is_st, 1 if board in ("main", "chinext") and not is_st else 0, 200,
         trade_date, close, close / (1 + pct / 100.0), pct, 1e6, amount, turnover, "2026-12-30 18:00:00"),
    )
    conn.commit()


def seed_score(conn, code, trade_date="2026-12-30", pool="main", composite=66.6, rank=12, eligible=1):
    conn.execute(
        "INSERT OR REPLACE INTO scores (trade_date,code,pool,composite,rank,n_factors,weight_coverage,flags,eligible) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (trade_date, code, pool, composite, rank, 18, 1.0, "", eligible),
    )
    conn.commit()


def qq_boards(*pairs):
    """pairs: (code, name) -> 腾讯概念板块列表（与 fetch_qq_concept_boards 返回一致）。"""
    return [{"code": c, "name": n} for c, n in pairs]


class BoardMatcherTests(unittest.TestCase):
    def test_normalize_and_base(self):
        self.assertEqual(bm.normalize_board_name(" 跨境支付（CIPS） "), "跨境支付(cips)")
        self.assertEqual(bm.normalize_board_name("Micro LED"), "microled")
        self.assertEqual(bm.normalize_board_name("短剧/互动游戏"), "短剧互动游戏")
        self.assertEqual(bm.base_board_name("CRO概念"), "cro")
        self.assertEqual(bm.base_board_name("中字头股票"), "中字头")
        self.assertEqual(bm.base_board_name("5G概念"), "5g")
        self.assertEqual(bm.base_board_name("电子纸"), "电子纸")
        self.assertEqual(bm.base_board_name("同花顺中特估100"), "中特估100")
        self.assertEqual(bm.base_board_name("跨境支付(CIPS)"), "跨境支付")
        self.assertEqual(bm.base_board_name("华为海思概念股"), "华为海思")
        self.assertEqual(bm.base_board_name("数据中心(AIDC)"), "数据中心")
        self.assertEqual(bm.base_board_name("BIPV概念(光伏建筑一体化)"), "bipv")

    def test_match_exact_base_alias_and_code(self):
        m = bm.BoardMatcher(
            qq_boards(
                ("pt02061321", "数字货币"),
                ("pt0899", "CRO"),
                ("pt02003683", "国企改革"),
                ("pt0900", "新能源车"),
                ("pt1093", "汽车压铸一体化"),
                ("pt1180", "华为海思概念"),
                ("pt9999", "无关板块"),
            )
        )
        hit = m.match("数字货币")
        self.assertEqual((hit["code"], hit["via"]), ("pt02061321", "exact"))
        hit = m.match("CRO概念")
        self.assertEqual((hit["code"], hit["via"]), ("pt0899", "base"))
        hit = m.match("央企国企改革")
        self.assertEqual((hit["code"], hit["via"], hit["name"]), ("pt02003683", "alias", "国企改革"))
        hit = m.match("新能源汽车")
        self.assertEqual((hit["code"], hit["via"], hit["name"]), ("pt0900", "alias", "新能源车"))
        hit = m.match("一体化压铸")
        self.assertEqual((hit["code"], hit["via"]), ("pt1093", "alias"))
        hit = m.match("华为海思概念股")
        self.assertEqual((hit["code"], hit["via"]), ("pt1180", "base"))
        # board_code 直接命中优先（来源板块自带 pt 代码时）
        hit = m.match("随便什么名字", "pt0899")
        self.assertEqual((hit["code"], hit["via"]), ("pt0899", "code"))
        # 无效/不存在代码回退名称匹配；都没有则 None
        self.assertIsNone(m.match("医保概念"))
        self.assertIsNone(m.match("随便什么名字", "pt0000"))
        self.assertIsNone(m.match(""))
        self.assertIsNone(m.match(None))

    def test_alias_table_is_normalized_unique_and_targets_resolvable(self):
        self.assertEqual(len(bm._ALIAS_NORM), len(bm.BOARD_ALIASES))
        self.assertEqual(bm.BOARD_ALIASES.get("央企国企改革"), "国企改革")

    def test_all_alias_targets_exist_in_tencent_board_fixture(self):
        # 离线校验：别名目标必须能被「名称匹配」在腾讯概念名集合里找到（用本地快照，若存在）
        snap = ROOT / ".workbuddy" / "qq_gn_boards.json"
        if not snap.exists():
            self.skipTest("本地无腾讯概念名快照")
        rows = json.loads(snap.read_text(encoding="utf-8"))
        matcher = bm.BoardMatcher([{"code": r["code"], "name": r["name"]} for r in rows])
        bad = [k for k, v in bm.BOARD_ALIASES.items() if not matcher._lookup_name(v)]
        self.assertEqual(bad, [], f"别名目标在腾讯概念名中找不到: {bad}")


class _FakeResp:
    def __init__(self, status_code=200, payload=None, text=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text if text is not None else json.dumps(payload or {})

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


class _FakeSession:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, **dict(params or {})})
        offset = int((params or {}).get("offset") or 0)
        item = self.pages.get(offset)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            item = item()
        return item


def qq_ok(rows, total=None):
    return _FakeResp(payload={"code": 0, "msg": "ok", "data": {"total": len(rows) if total is None else total, "rank_list": rows}})


class TencentBoardProviderTests(unittest.TestCase):
    def test_fetch_board_cons_paginates_cleans_and_dedupes(self):
        pages = {
            0: qq_ok([
                {"code": "sz300674", "name": "宇信科技", "zdf": "10.65"},
                {"code": "sz003029", "name": "吉大正元"},
                {"code": "sz003029", "name": "吉大正元"},
                {"code": "bad", "name": "无效"},
            ], total=4),
            2: qq_ok([
                {"code": "sh600570", "name": "恒生电子"},
                {"code": "bj830799", "name": "艾融软件"},
                {"code": "sz300674", "name": "宇信科技"},
            ], total=4),
        }
        fake = _FakeSession(pages)
        with patch.object(providers, "_session", return_value=fake), patch.object(providers.time, "sleep", lambda *_: None):
            rows = providers.fetch_qq_board_cons("pt02061321", page_size=2)
        self.assertEqual([r["code"] for r in rows], ["300674", "003029", "600570", "830799"])
        self.assertEqual(rows[0]["name"], "宇信科技")
        self.assertEqual(len(fake.calls), 2)
        self.assertEqual(fake.calls[0]["board_code"], "pt02061321")
        self.assertEqual(fake.calls[0]["offset"], 0)
        self.assertEqual(fake.calls[1]["offset"], 2)
        self.assertEqual(fake.calls[0]["sort_type"], "priceRatio")

    def test_fetch_board_cons_single_page_when_total_reached(self):
        fake = _FakeSession({0: qq_ok([
            {"code": "sz300674", "name": "宇信科技"}, {"code": "sz003029", "name": "吉大正元"},
        ], total=2)})
        with patch.object(providers, "_session", return_value=fake), patch.object(providers.time, "sleep", lambda *_: None):
            rows = providers.fetch_qq_board_cons("pt02061321")
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(fake.calls), 1)

    def test_fetch_board_cons_empty_first_page_is_parse_empty_not_retried(self):
        fake = _FakeSession({0: _FakeResp(payload={"code": 0, "msg": "ok", "data": {"total": 0, "rank_list": []}})})
        with patch.object(providers, "_session", return_value=fake), patch.object(providers.time, "sleep", lambda *_: None):
            with self.assertRaises(providers.ProviderError) as ctx:
                providers.fetch_qq_board_cons("pt02061321", tries=3)
        self.assertEqual(ctx.exception.kind, "parse_empty")
        self.assertEqual(len(fake.calls), 1)

    def test_fetch_board_cons_rejects_invalid_code_without_network(self):
        fake = _FakeSession({})
        with patch.object(providers, "_session", return_value=fake):
            with self.assertRaises(providers.ProviderError) as ctx:
                providers.fetch_qq_board_cons("BK0883")
        self.assertEqual(ctx.exception.kind, "parse_empty")
        self.assertEqual(len(fake.calls), 0)

    def test_network_error_maps_to_kind_network(self):
        fake = _FakeSession({0: requests.ConnectionError("boom")})
        with patch.object(providers, "_session", return_value=fake), patch.object(providers.time, "sleep", lambda *_: None):
            with self.assertRaises(providers.ProviderError) as ctx:
                providers.fetch_qq_board_cons("pt02061321", tries=2)
        self.assertEqual(ctx.exception.kind, "network")
        self.assertEqual(len(fake.calls), 2)

    def test_http_429_is_blocked_and_502_is_http(self):
        for status, kind in ((429, "blocked"), (502, "http")):
            fake = _FakeSession({0: _FakeResp(status_code=status)})
            with patch.object(providers, "_session", return_value=fake), patch.object(providers.time, "sleep", lambda *_: None):
                with self.assertRaises(providers.ProviderError) as ctx:
                    providers.fetch_qq_board_cons("pt02061321", tries=2)
            self.assertEqual(ctx.exception.kind, kind)
            self.assertEqual(len(fake.calls), 2)

    def test_business_error_code_maps_to_provider_or_blocked(self):
        fake = _FakeSession({0: _FakeResp(payload={"code": 1619377101, "msg": "参数错误:count too large"})})
        with patch.object(providers, "_session", return_value=fake), patch.object(providers.time, "sleep", lambda *_: None):
            with self.assertRaises(providers.ProviderError) as ctx:
                providers.fetch_qq_board_cons("pt02061321", tries=1)
        self.assertEqual(ctx.exception.kind, "provider")
        fake = _FakeSession({0: _FakeResp(payload={"code": 1619377101, "msg": "访问频繁，请稍后再试"})})
        with patch.object(providers, "_session", return_value=fake), patch.object(providers.time, "sleep", lambda *_: None):
            with self.assertRaises(providers.ProviderError) as ctx:
                providers.fetch_qq_board_cons("pt02061321", tries=1)
        self.assertEqual(ctx.exception.kind, "blocked")

    def test_later_page_failure_keeps_first_page(self):
        fake = _FakeSession({
            0: qq_ok([{"code": "sz300674", "name": "宇信科技"}, {"code": "sz003029", "name": "吉大正元"}], total=5),
            2: requests.ConnectionError("reset"),
        })
        with patch.object(providers, "_session", return_value=fake), patch.object(providers.time, "sleep", lambda *_: None):
            rows = providers.fetch_qq_board_cons("pt02061321", page_size=2, tries=1)
        self.assertEqual([r["code"] for r in rows], ["300674", "003029"])

    def test_fetch_concept_boards_paginates_and_returns_pairs(self):
        pages = {
            0: qq_ok([{"code": "pt02061321", "name": "数字货币"}, {"code": "pt02003683", "name": "国企改革"}], total=3),
            2: qq_ok([{"code": "pt0899", "name": "CRO"}, {"code": "pt02061321", "name": "数字货币"}], total=3),
        }
        fake = _FakeSession(pages)
        with patch.object(providers, "_session", return_value=fake), patch.object(providers.time, "sleep", lambda *_: None):
            rows = providers.fetch_qq_concept_boards(page_size=2)
        self.assertEqual(rows, [
            {"code": "pt02061321", "name": "数字货币"},
            {"code": "pt02003683", "name": "国企改革"},
            {"code": "pt0899", "name": "CRO"},
        ])
        self.assertEqual(fake.calls[0]["board_type"], "gn")
        self.assertEqual(fake.calls[0]["url"], providers.QQ_BOARD_LIST_URL)
        self.assertEqual(len(fake.calls), 2)

    def test_qq_quote_symbol_and_parser(self):
        self.assertEqual(providers.qq_quote_symbol("688001"), "sh688001")
        self.assertEqual(providers.qq_quote_symbol("600000"), "sh600000")
        self.assertEqual(providers.qq_quote_symbol("300674"), "sz300674")
        self.assertEqual(providers.qq_quote_symbol("000010"), "sz000010")
        self.assertEqual(providers.qq_quote_symbol("830799"), "bj830799")
        self.assertEqual(providers.qq_quote_symbol("920001"), "bj920001")
        parts = ["0"] * 45
        parts[1], parts[2], parts[3], parts[32], parts[37], parts[38] = "华兴源创", "688001", "29.88", "-3.58", "14972", "1.06"
        text = 'v_sh688001="' + "~".join(parts) + '";\n' + 'v_sz000010="bad~data";\n'
        q = providers.parse_qq_quotes(text)
        self.assertEqual(q["688001"], {"name": "华兴源创", "close": 29.88, "pct": -3.58, "amount": 1.5, "turnover": 1.06})
        self.assertNotIn("000010", q)
        self.assertEqual(providers.parse_qq_quotes(""), {})

    def test_fetch_tencent_quotes_batches_and_tolerates_errors(self):
        parts = ["0"] * 45
        parts[1], parts[2], parts[3], parts[32], parts[37], parts[38] = "甲", "688001", "10.5", "5.0", "20000", "2.5"
        body = 'v_sh688001="' + "~".join(parts) + '";'

        class _QSession:
            def __init__(self):
                self.urls = []

            def get(self, url, headers=None, timeout=None):
                self.urls.append(url)
                if "830799" in url:
                    raise requests.ConnectionError("boom")
                return _FakeResp(payload=None, text=body)

        sess = _QSession()
        with patch.object(providers, "_session", return_value=sess), patch.object(providers.time, "sleep", lambda *_: None):
            q = providers.fetch_tencent_quotes(["688001", "830799", "000010"], batch_size=2, tries=1)
        self.assertEqual(len(sess.urls), 2)
        self.assertTrue(sess.urls[0].startswith("https://qt.gtimg.cn/q=sh688001,"))
        # 第一批含 688001 → 成功；第二批含 830799 网络失败 → 跳过（不抛错）
        self.assertIn("688001", q)
        self.assertNotIn("830799", q)

    def test_fetch_concept_boards_empty_raises_parse_empty(self):
        fake = _FakeSession({0: _FakeResp(payload={"code": 0, "data": {"total": 0, "rank_list": []}})})
        with patch.object(providers, "_session", return_value=fake), patch.object(providers.time, "sleep", lambda *_: None):
            with self.assertRaises(providers.ProviderError) as ctx:
                providers.fetch_qq_concept_boards()
        self.assertEqual(ctx.exception.kind, "parse_empty")


class RefreshBoardMembersTests(unittest.TestCase):
    def setUp(self):
        self.conn = mem_conn()
        self.today = date(2026, 12, 30)
        seed_boards(
            self.conn,
            "2026-12-30",
            [("数字货币", 1), ("央企国企改革", 2), ("CRO概念", 3), ("华为海思概念股", 4), ("无对应概念", 5)],
        )
        self.src = qq_boards(
            ("pt02061321", "数字货币"), ("pt02003683", "国企改革"), ("pt0899", "CRO"),
            ("pt1180", "华为海思概念"), ("pt9999", "无关板块"),
        )
        self.cons = {
            "pt02061321": [{"code": "300674", "name": "宇信科技"}, {"code": "003029", "name": "吉大正元"}],
            "pt02003683": [{"code": "600000", "name": "浦发银行"}],
            "pt0899": [{"code": "603259", "name": "药明康德"}],
            "pt1180": [{"code": "002104", "name": "恒宝股份"}, {"code": "300674", "name": "宇信科技"}],
        }

    def _run(self, **kw):
        order = []

        def spy(code):
            order.append(code)
            return list(self.cons.get(code, []))

        with patch.object(bm.providers, "fetch_qq_concept_boards", return_value=self.src), \
                patch.object(bm.providers, "fetch_qq_board_cons", side_effect=spy):
            summary = bm.refresh_board_members(
                self.conn, trade_date=kw.pop("trade_date", "2026-12-30"),
                delay=0, jitter=0, today=kw.pop("today", self.today), **kw
            )
        return summary, order, order

    def test_matches_fetches_writes_and_summarizes(self):
        summary, order, _ = self._run()
        self.assertTrue(summary["available"])
        self.assertEqual(summary["boards_total"], 5)
        self.assertEqual(summary["mapped_boards"], 4)
        self.assertEqual(summary["unmatched_count"], 1)
        self.assertIn("无对应概念", summary["unmatched_boards"])
        self.assertEqual(summary["mapped_by"].get("alias"), 1)
        self.assertEqual(summary["mapped_by"].get("exact"), 1)
        self.assertEqual(summary["mapped_by"].get("base"), 2)
        self.assertEqual(summary["fetched_ok"], 4)
        self.assertEqual(summary["pending_boards"], 0)
        self.assertEqual(summary["rows_total"], 6)
        self.assertEqual(summary["boards_with_members"], 4)
        self.assertEqual(summary["unique_codes"], 5)
        self.assertEqual(summary["source"], "tencent_concept_cons")
        # 按轮动排名升序抓取：数字货币(1) → 央企国企改革(2) → CRO概念(3) → 华为海思概念股(4)
        self.assertEqual(order, ["pt02061321", "pt02003683", "pt0899", "pt1180"])
        rows = self.conn.execute(
            "SELECT board_name, src_code, src_name, code, name, snapshot_date FROM board_members ORDER BY board_name, code"
        ).fetchall()
        got = {(r["board_name"], r["code"]): (r["src_code"], r["src_name"], r["name"], r["snapshot_date"]) for r in rows}
        self.assertEqual(got[("数字货币", "300674")][:3], ("pt02061321", "数字货币", "宇信科技"))
        self.assertEqual(got[("数字货币", "003029")][3], "2026-12-30")
        self.assertEqual(got[("央企国企改革", "600000")][:2], ("pt02003683", "国企改革"))
        self.assertEqual(got[("CRO概念", "603259")][:2], ("pt0899", "CRO"))
        self.assertEqual(got[("华为海思概念股", "002104")][:2], ("pt1180", "华为海思概念"))
        saved = json.loads(store.get_meta(self.conn, "board_members_summary"))
        self.assertEqual(saved["boards_with_members"], 4)

    def test_skips_fresh_within_ttl_and_refetches_after_ttl_or_force(self):
        s1, _, _ = self._run()
        self.assertEqual(s1["fetched_ok"], 4)
        s2, calls2, _ = self._run()
        self.assertEqual(s2["fetched_ok"], 0)
        self.assertEqual(s2["fresh_skipped"], 4)
        self.assertEqual(calls2, [])
        # 超过 TTL（7 天）→ 重新抓取（新交易日同样先有概念快照）
        seed_boards(self.conn, "2027-01-08", [("数字货币", 1), ("央企国企改革", 2), ("CRO概念", 3), ("华为海思概念股", 4), ("无对应概念", 5)])
        s3, calls3, _ = self._run(trade_date="2027-01-08", today=date(2027, 1, 8))
        self.assertEqual(s3["fetched_ok"], 4)
        self.assertEqual(len(calls3), 4)
        dates = {r["snapshot_date"] for r in self.conn.execute("SELECT snapshot_date FROM board_members")}
        self.assertEqual(dates, {"2027-01-08"})
        # force 无视 TTL
        s4, calls4, _ = self._run(force=True)
        self.assertEqual(s4["fetched_ok"], 4)
        self.assertEqual(len(calls4), 4)

    def test_budget_limits_per_run_and_resumes_next_run(self):
        s1, calls1, _ = self._run(max_boards=2)
        self.assertEqual(s1["fetched_ok"], 2)
        self.assertEqual(s1["pending_boards"], 2)
        self.assertEqual(calls1, ["pt02061321", "pt02003683"])
        s2, calls2, _ = self._run(max_boards=2)
        self.assertEqual(s2["fetched_ok"], 2)
        self.assertEqual(s2["fresh_skipped"], 2)
        self.assertEqual(s2["pending_boards"], 0)
        self.assertEqual(calls2, ["pt0899", "pt1180"])

    def test_time_budget_stops_early_and_next_run_resumes(self):
        s1, calls1, _ = self._run(max_seconds=1e-6)
        self.assertEqual(s1["stopped"], "time_budget")
        self.assertEqual(s1["fetched_ok"], 1)
        self.assertEqual(s1["pending_boards"], 3)
        self.assertEqual(len(calls1), 1)
        s2, _, _ = self._run(max_seconds=0)
        self.assertEqual(s2["fetched_ok"], 3)
        self.assertEqual(s2["fresh_skipped"], 1)
        self.assertEqual(s2["pending_boards"], 0)
        self.assertEqual(s2["stopped"], "")

    def test_board_failure_keeps_old_cache_and_records_kind(self):
        self._run()
        calls = []

        def boom(code):
            calls.append(code)
            raise providers.ProviderError("腾讯板块接口 HTTP 429（限流）", kind="blocked")

        with patch.object(bm.providers, "fetch_qq_concept_boards", return_value=self.src), \
                patch.object(bm.providers, "fetch_qq_board_cons", side_effect=boom):
            s = bm.refresh_board_members(self.conn, trade_date="2026-12-30", delay=0, jitter=0, today=self.today, force=True)
        self.assertEqual(s["fetched_ok"], 0)
        self.assertEqual(s["fetched_failed"], 4)
        self.assertEqual({f["kind"] for f in s["failed"]}, {"blocked"})
        self.assertEqual(calls, ["pt02061321", "pt02003683", "pt0899", "pt1180"])
        # 旧缓存仍保留（6 行），日期未变
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM board_members").fetchone()[0], 6)
        self.assertEqual(s["available"], True)
        self.assertEqual(s["rows_total"], 6)
        # 旧缓存仍在 TTL 内 → 不算待补；本次失败明细记录在 failed 中，下次到期/强制时会重试
        self.assertEqual(s["pending_boards"], 0)
        self.assertEqual(len(s["failed"]), 4)

    def test_consecutive_failures_abort_early(self):
        seed_boards(self.conn, "2026-12-30", [(f"概念{i}", 10 + i) for i in range(6)])
        src = qq_boards(*[(f"pt10{i}", f"概念{i}") for i in range(6)])
        calls = []

        def boom(code):
            calls.append(code)
            raise providers.ProviderError("timeout", kind="network")

        with patch.object(bm.providers, "fetch_qq_concept_boards", return_value=src), \
                patch.object(bm.providers, "fetch_qq_board_cons", side_effect=boom):
            s = bm.refresh_board_members(self.conn, trade_date="2026-12-30", delay=0, jitter=0, today=self.today, max_boards=0)
        self.assertTrue(s["aborted"])
        self.assertEqual(s["stopped"], "rate_limit")
        self.assertEqual(s["fetched_failed"], bm.MAX_CONSECUTIVE_FAILS)
        self.assertEqual(len(calls), bm.MAX_CONSECUTIVE_FAILS)
        self.assertEqual(s["available"], False)
        self.assertEqual(s["pending_boards"], 6)

    def test_empty_cons_is_no_data_and_keeps_old_rows(self):
        self._run()
        with patch.object(bm.providers, "fetch_qq_concept_boards", return_value=self.src), \
                patch.object(bm.providers, "fetch_qq_board_cons", return_value=[]):
            s = bm.refresh_board_members(self.conn, trade_date="2026-12-30", delay=0, jitter=0, today=self.today, force=True)
        self.assertEqual(s["fetched_ok"], 0)
        self.assertEqual({f["kind"] for f in s["failed"]}, {"no_data"})
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM board_members").fetchone()[0], 6)

    def test_src_board_list_failure_keeps_cache(self):
        self._run()
        with patch.object(bm.providers, "fetch_qq_concept_boards", side_effect=RuntimeError("qq down")):
            s = bm.refresh_board_members(self.conn, trade_date="2026-12-30", delay=0, jitter=0, today=self.today)
        self.assertTrue(s["available"])
        self.assertEqual(s["fetched_ok"], 0)
        self.assertIn("保留已有成分缓存", s["reason"])
        self.assertIn("qq down", s["error"])
        self.assertEqual(s["rows_total"], 6)

    def test_src_board_list_failure_without_cache_unavailable(self):
        with patch.object(bm.providers, "fetch_qq_concept_boards", side_effect=RuntimeError("qq down")):
            s = bm.refresh_board_members(self.conn, trade_date="2026-12-30", delay=0, jitter=0, today=self.today)
        self.assertFalse(s["available"])
        self.assertEqual(s["rows_total"], 0)

    def test_no_concept_snapshot_returns_unavailable(self):
        conn = mem_conn()
        with patch.object(bm.providers, "fetch_qq_concept_boards") as mocked:
            s = bm.refresh_board_members(conn, trade_date="2026-12-30", delay=0, jitter=0, today=self.today)
        self.assertFalse(s["available"])
        self.assertIn("无概念板块快照", s["reason"])
        mocked.assert_not_called()

    def test_direct_board_code_from_source(self):
        conn = mem_conn()
        conn.execute(
            "INSERT INTO concept_daily (trade_date,name,board_code,rotation_rank,rotation_score,special) "
            "VALUES ('2026-12-30','来源侧自己的板块名','pt02061321',1,99.0,0)"
        )
        conn.commit()
        with patch.object(bm.providers, "fetch_qq_concept_boards", return_value=self.src), \
                patch.object(bm.providers, "fetch_qq_board_cons", return_value=[{"code": "300674", "name": "宇信科技"}]):
            s = bm.refresh_board_members(conn, trade_date="2026-12-30", delay=0, jitter=0, today=self.today)
        self.assertEqual(s["fetched_ok"], 1)
        self.assertEqual(s["mapped_by"].get("code"), 1)
        row = conn.execute("SELECT src_code, src_name FROM board_members").fetchone()
        self.assertEqual((row["src_code"], row["src_name"]), ("pt02061321", "数字货币"))


class BoardMembersPayloadTests(unittest.TestCase):
    def setUp(self):
        self.conn = mem_conn()
        self.trade_date = "2026-12-30"
        seed_boards(self.conn, self.trade_date, [("数字货币", 1), ("国企改革", 2), ("无成分板块", 3)])
        # 打分池内：300674（有 scores + securities）
        seed_security(self.conn, "300674", "宇信科技", close=22.85, pct=10.65, amount=39.28e8, turnover=0.2557)
        seed_score(self.conn, "300674", composite=88.5, rank=3)
        # 非打分池（科创板）：688001 有 securities
        seed_security(self.conn, "688001", "华兴源创", board="star", close=30.5, pct=-1.2, amount=1.2e8, turnover=0.021)
        # 非打分池（北交所）停牌/无当日行情：最新交易日不是当日 → 行情字段为 None
        seed_security(self.conn, "830799", "艾融软件", board="bj", trade_date="2026-12-29", close=12.0, pct=3.0)
        seed_security(self.conn, "600000", "浦发银行", trade_date="2026-12-29", close=9.5, pct=0.8)
        # 证券表未收录：600999
        rows = [
            ("数字货币", "pt02061321", "数字货币", "300674", "宇信科技", self.trade_date),
            ("数字货币", "pt02061321", "数字货币", "688001", "华兴源创", self.trade_date),
            ("数字货币", "pt02061321", "数字货币", "830799", "艾融软件", self.trade_date),
            ("数字货币", "pt02061321", "数字货币", "600999", "未收录股", self.trade_date),
            ("数字货币", "pt02061321", "数字货币", "300674", "宇信科技", self.trade_date),
            ("国企改革", "pt02003683", "国企改革", "600000", "浦发银行", "2026-12-29"),
            ("无成分板块", "pt9999", "无成分板块", "000001", "平安银行", self.trade_date),
            ("未在板块表的板块", "pt0001", "别的板块", "000002", "万科A", self.trade_date),
        ]
        self.conn.executemany(
            "INSERT OR REPLACE INTO board_members (board_name, src_code, src_name, code, name, snapshot_date, updated_at) "
            "VALUES (?,?,?,?,?,?,?)",
            [r + ("2026-12-30 22:00:00",) for r in rows],
        )
        self.conn.commit()

    def test_payload_only_includes_requested_boards_in_order(self):
        p = bm.build_board_members_payload(self.conn, self.trade_date, ["数字货币", "国企改革", "无成分板块", "不存在板块"])
        self.assertEqual(p["date"], self.trade_date)
        self.assertEqual(p["snapshot"], self.trade_date)
        self.assertEqual(p["src"], "tencent_concept_cons")
        self.assertEqual(list(p["boards"].keys()), ["数字货币", "国企改革", "无成分板块"])
        self.assertNotIn("未在板块表的板块", p["boards"])
        self.assertNotIn("不存在板块", p["boards"])
        self.assertEqual(p["boards"]["数字货币"]["c"], "pt02061321")
        self.assertEqual(p["boards"]["数字货币"]["e"], "数字货币")
        self.assertEqual(p["boards"]["数字货币"]["d"], self.trade_date)
        self.assertEqual(p["boards"]["数字货币"]["m"], ["300674", "600999", "688001", "830799"])
        self.assertEqual(p["boards"]["国企改革"]["e"], "国企改革")
        self.assertEqual(p["boards"]["国企改革"]["d"], "2026-12-29")
        self.assertEqual(p["meta"]["boards"], 3)
        self.assertEqual(p["meta"]["board_names_total"], 4)
        self.assertEqual(p["meta"]["rows"], 4 + 1 + 1)

    def test_extra_contains_only_non_scored_codes_with_compact_fields(self):
        p = bm.build_board_members_payload(self.conn, self.trade_date, ["数字货币", "国企改革"])
        extra = p["extra"]
        self.assertNotIn("300674", extra, "打分池个股复用 bundle 的 scores.stocks，不重复导出")
        self.assertEqual(extra["688001"], ["华兴源创", 30.5, -1.2, 1.2, 2.1, "star"])
        # 非当日行情 → 行情字段为空
        self.assertEqual(extra["830799"], ["艾融软件", None, None, None, None, "bj"])
        self.assertEqual(extra["600999"], [None, None, None, None, None, None])
        self.assertEqual(extra["600000"], ["浦发银行", None, None, None, None, "main"])
        self.assertEqual(p["meta"]["stocks"], 5)
        self.assertEqual(p["meta"]["extra"], 4)

    def test_extra_quotes_fetcher_fills_missing_fields_and_degrades_safely(self):
        seen = {}

        def fake_quotes(codes):
            seen["codes"] = list(codes)
            return {
                "688001": {"name": "华兴源创", "close": 29.88, "pct": -3.58, "amount": 1.49, "turnover": 1.06},
                "600000": {"name": "浦发银行", "close": 11.75, "pct": 3.34, "amount": 10.5, "turnover": 0.27},
            }

        p = bm.build_board_members_payload(self.conn, self.trade_date, ["数字货币", "国企改革"], quotes_fetcher=fake_quotes)
        # 仅对缺行情（close 或 pct 为空）的非打分池代码请求行情；库内已有当日行情的 688001 不重复请求
        self.assertEqual(sorted(seen["codes"]), ["600000", "600999", "830799"])
        self.assertEqual(p["extra"]["688001"], ["华兴源创", 30.5, -1.2, 1.2, 2.1, "star"])
        self.assertEqual(p["extra"]["600000"], ["浦发银行", 11.75, 3.34, 10.5, 0.27, "main"])
        # 行情里没有的代码保持空缺
        self.assertEqual(p["extra"]["830799"], ["艾融软件", None, None, None, None, "bj"])
        # 行情源异常不影响导出
        def boom(codes):
            raise RuntimeError("quote source down")
        p2 = bm.build_board_members_payload(self.conn, self.trade_date, ["数字货币"], quotes_fetcher=boom)
        self.assertEqual(p2["extra"]["688001"], ["华兴源创", 30.5, -1.2, 1.2, 2.1, "star"])
        # 未传 quotes_fetcher 时不触网，保持库内口径
        p3 = bm.build_board_members_payload(self.conn, self.trade_date, ["数字货币"])
        self.assertEqual(p3["extra"]["688001"][1], 30.5)

    def test_default_board_names_from_concept_daily(self):
        p = bm.build_board_members_payload(self.conn, self.trade_date)
        self.assertEqual(list(p["boards"].keys()), ["数字货币", "国企改革", "无成分板块"])

    def test_missing_table_and_empty_db_do_not_raise(self):
        raw = sqlite3.connect(":memory:")
        p = bm.build_board_members_payload(raw, "2026-12-30", ["数字货币"])
        self.assertEqual(p["boards"], {})
        self.assertEqual(p["extra"], {})
        self.assertEqual(p["meta"]["boards"], 0)
        conn = mem_conn()
        p2 = bm.build_board_members_payload(conn, "2026-12-30", [])
        self.assertEqual(p2["boards"], {})
        self.assertIsNone(p2["snapshot"])

    def test_legacy_em_columns_table_is_rebuilt_by_init_db(self):
        conn = sqlite3.connect(":memory:")
        conn.execute(
            "CREATE TABLE board_members (board_name TEXT NOT NULL, em_code TEXT NOT NULL, em_name TEXT, "
            "code TEXT NOT NULL, name TEXT, snapshot_date TEXT NOT NULL, updated_at TEXT, PRIMARY KEY (board_name, code))"
        )
        conn.execute(
            "INSERT INTO board_members VALUES ('X','BK1','X','000001','平安银行','2026-12-30','t')"
        )
        conn.commit()
        store.init_db(conn)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(board_members)").fetchall()]
        self.assertIn("src_code", cols)
        self.assertNotIn("em_code", cols)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM board_members").fetchone()[0], 0)


class WebBuildBoardMembersTests(unittest.TestCase):
    def test_write_bundle_writes_board_members_js(self):
        payload = {
            "meta": {"trade_date": "2026-12-30"},
            "scores": {"stocks": [{"c": "300674"}], "details": {}},
        }
        bm_payload = {
            "date": "2026-12-30", "snapshot": "2026-12-30", "src": "tencent_concept_cons",
            "boards": {"数字货币": {"c": "pt02061321", "e": "数字货币", "d": "2026-12-30", "m": ["300674", "003029"]}},
            "extra": {"688001": ["华兴源创", 30.5, -1.2, 1.2, 2.1, "star"]},
            "meta": {"boards": 1, "stocks": 2, "rows": 2, "extra": 1, "board_names_total": 1},
        }
        with tempfile.TemporaryDirectory() as td:
            with patch.object(web_build, "WEB_DATA_DIR", Path(td)):
                info = web_build.write_bundle(payload, bm_payload)
                text = (Path(td) / "board_members.js").read_text(encoding="utf-8")
                bundle_text = (Path(td) / "bundle.js").read_text(encoding="utf-8")
                latest = json.loads((Path(td) / "latest.json").read_text(encoding="utf-8"))
        self.assertTrue(text.startswith("window.QUANT_BOARD_MEMBERS = "))
        data = json.loads(text[text.index("=") + 1: text.rindex(";")].strip())
        self.assertEqual(data["boards"]["数字货币"]["m"], ["300674", "003029"])
        self.assertEqual(data["extra"]["688001"][0], "华兴源创")
        self.assertEqual(info["board_boards"], 1)
        self.assertEqual(info["board_stocks"], 2)
        self.assertEqual(info["board_members_bytes"], len(text.encode("utf-8")))
        # 主 bundle 不受影响，仍只有 QUANT_DATA
        self.assertTrue(bundle_text.startswith("window.QUANT_DATA = "))
        self.assertNotIn("QUANT_BOARD_MEMBERS", bundle_text)
        self.assertEqual(latest["meta"]["trade_date"], "2026-12-30")

    def test_write_bundle_without_board_members_is_backward_compatible(self):
        payload = {"meta": {"trade_date": "2026-12-30"}, "scores": {"stocks": [], "details": {}}}
        with tempfile.TemporaryDirectory() as td:
            with patch.object(web_build, "WEB_DATA_DIR", Path(td)):
                info = web_build.write_bundle(payload)
        self.assertNotIn("board_members", info)


class BoardMembersWiringTests(unittest.TestCase):
    def setUp(self):
        self.html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.app = (ROOT / "web" / "assets" / "app.js").read_text(encoding="utf-8")
        self.logic = (ROOT / "web" / "assets" / "board-members.js").read_text(encoding="utf-8")
        self.css = (ROOT / "web" / "assets" / "style.css").read_text(encoding="utf-8")
        self.cli = (ROOT / "quantlab" / "cli.py").read_text(encoding="utf-8")
        self.tests_yml = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
        self.gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")

    def test_logic_loaded_before_app_and_no_external_script(self):
        i_logic = self.html.index('<script src="assets/board-members.js"></script>')
        i_app = self.html.index('<script src="assets/app.js"></script>')
        self.assertLess(i_logic, i_app, "board-members.js 必须在 app.js 之前加载")
        srcs = re.findall(r'<script[^>]+src="([^"]+)"', self.html)
        self.assertTrue(all(not s.startswith("http") for s in srcs), srcs)

    def test_app_uses_board_members_logic_and_states(self):
        for token in (
            "window.BoardMembers", "window.QUANT_BOARD_MEMBERS", "data/board_members.js",
            "sectorExpandRow", "sectorToggleBoard", "sectorJumpToBoard", "bmEnsureLoaded",
            "data-bm-sort", "data-bm-dir", "data-bm-more", "data-bm-collapse", "data-bm-retry",
            "data-board-jump", "sector-row", "sector-expand-row", "bm-stock", "data-stock-detail",
            "推荐分", "高→低", "低→高", "展开更多", "暂无成分数据", "加载失败", "bm-sort-btn",
            "非打分池", "腾讯", "腾讯 qt 快照", "board_members",
            'star: "科创板"', 'bj: "北交所"',
        ):
            self.assertIn(token, self.app, f"app.js 缺少 {token}")
        self.assertNotIn("东方财富${emLabel}", self.app)

    def test_logic_defines_page_size_and_independent_sort_options(self):
        self.assertIn("PAGE_SIZE = 30", self.logic)
        # 每个维度都有 desc 与 asc 两个独立选项
        for key in ("score", "pct", "amount", "turnover", "price"):
            self.assertIn(f'key: "{key}", dir: "desc"', self.logic)
            self.assertIn(f'key: "{key}", dir: "asc"', self.logic)

    def test_html_has_expand_hint_and_styles_present(self):
        self.assertIn('id="sector-expand-hint"', self.html)
        self.assertIn("腾讯", self.html)
        for cls in (".bm-panel", ".bm-sort-btn", ".bm-table", ".bm-stock", ".bm-foot", ".sector-expand-row", ".sl-row.sl-click", ".bm-top-more"):
            self.assertIn(cls, self.css, f"style.css 缺少 {cls}")

    def test_cli_wires_board_members_into_refresh_before_build_web(self):
        self.assertIn("def cmd_board_members", self.cli)
        self.assertIn('"board-members"', self.cli)
        self.assertIn("--skip-board-members", self.cli)
        i_call = self.cli.index("cmd_board_members(args)")
        i_web = self.cli.index("cmd_build_web(args)", i_call)
        self.assertLess(i_call, i_web, "refresh 中板块成分抓取必须在 build_web 之前")
        self.assertIn("skip_board_members", self.cli)

    def test_web_build_enriches_non_pool_quotes(self):
        wb = (ROOT / "quantlab" / "web_build.py").read_text(encoding="utf-8")
        self.assertIn("quotes_fetcher=providers.fetch_tencent_quotes", wb)

    def test_refresh_does_not_skip_board_members_when_calendar_day_incomplete(self):
        # 凌晨/盘前触发时日历日行情未齐会回退上一完整交易日；板块成分基于已发布交易日的概念快照，仍应抓取
        self.assertNotIn("跳过] 板块成分", self.cli)
        self.assertIn("cmd_board_members(args)", self.cli)

    def test_ci_runs_node_test_and_gitignore_covers_generated_file(self):
        self.assertIn("node tests/test_board_members.js", self.tests_yml)
        self.assertIn("web/data/board_members.js", self.gitignore)


if __name__ == "__main__":
    unittest.main()
