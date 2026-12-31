"""公告/新闻聚合（quantlab/news.py + providers 新闻抓取）测试。"""
import json
import sqlite3
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quantlab import news as news_mod  # noqa: E402
from quantlab.data import providers, store  # noqa: E402
from quantlab.data.providers import ProviderError  # noqa: E402

TS = 1798704000  # 2026-12-31 16:00 北京时间附近


class _Resp:
    def __init__(self, status=200, payload=None, text=None):
        self.status_code = status
        self._payload = payload
        self.text = text if text is not None else json.dumps(payload, ensure_ascii=False)

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class _FakeSession:
    def __init__(self, resp=None, exc=None):
        self.resp = resp
        self.exc = exc
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": params})
        if self.exc:
            raise self.exc
        return self.resp

    def post(self, url, data=None, headers=None, timeout=None):
        self.calls.append({"url": url, "data": data})
        if self.exc:
            raise self.exc
        return self.resp


def ths_payload():
    return {
        "code": "200",
        "data": {"list": [
            {"id": "1", "title": "  某公司：<b>回购</b>股份公告  ", "digest": "摘要 A &amp; 更多", "url": "https://news.10jqka.com.cn/20261231/c1.shtml",
             "ctime": str(TS), "tag": "公告,A股", "stock": [{"name": "某公司", "stockCode": "600000"}]},
            {"id": "2", "title": "政策要闻：示例", "digest": "摘要 B", "url": "https://news.10jqka.com.cn/20261231/c2.shtml",
             "ctime": str(TS - 600), "tag": "A股", "stock": []},
            {"id": "3", "title": "", "digest": "无标题应跳过", "url": "https://x", "ctime": str(TS)},
            {"id": "4", "title": "坏链接应跳过", "digest": "", "url": "javascript:alert(1)", "ctime": str(TS)},
            {"id": "5", "title": "坏时间应跳过", "digest": "", "url": "https://x/5", "ctime": "not-a-ts"},
        ]},
    }


def sina_payload():
    return {"result": {"status": {"code": 0}, "data": [
        {"title": "新浪财经示例一", "intro": "摘要一", "url": "https://finance.sina.com.cn/a.shtml", "ctime": str(TS), "media_name": "新浪证券"},
        {"title": "新浪财经示例二", "intro": "", "url": "https://finance.sina.com.cn/b.shtml", "ctime": str(TS - 120), "media_name": "新浪财经"},
        {"title": "坏数据", "intro": "", "url": "ftp://x", "ctime": str(TS)},
    ]}}


def cninfo_payload():
    return {"announcements": [
        {"secCode": "300328", "secName": "宜安科技", "announcementTitle": "关于公司为控股子公司提供担保的进展公告",
         "announcementTime": TS * 1000, "adjunctUrl": "finalpage/2026-12-31/1225762672.PDF"},
        {"secCode": "600000", "secName": "浦发银行", "announcementTitle": "浦发银行关于股份回购的进展公告",
         "announcementTime": (TS - 300) * 1000, "adjunctUrl": "finalpage/2026-12-31/2.PDF"},
        {"secCode": "000001", "secName": "缺链接", "announcementTitle": "无链接跳过", "announcementTime": TS * 1000, "adjunctUrl": ""},
    ]}


def raw_item(source_id="ths", title="标题", summary="摘要", url="https://example.com/a", ts=TS, source="同花顺", category="新闻"):
    return {"source_id": source_id, "source": source, "category": category, "title": title,
            "summary": summary, "url": url, "ts": ts, "related": None}


class ParserTests(unittest.TestCase):
    def test_parse_ths(self):
        rows = providers.parse_ths_news_json(json.dumps(ths_payload(), ensure_ascii=False))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["source_id"], "ths")
        self.assertEqual(rows[0]["source"], "同花顺")
        self.assertEqual(rows[0]["category"], "公告")
        self.assertEqual(rows[0]["title"], "某公司：回购股份公告")
        self.assertEqual(rows[0]["summary"], "摘要 A & 更多")
        self.assertEqual(rows[0]["related"], "某公司(600000)")
        self.assertEqual(rows[1]["category"], "新闻")
        self.assertEqual(rows[0]["ts"], TS)
        with self.assertRaises(ProviderError) as ctx:
            providers.parse_ths_news_json("not json")
        self.assertEqual(ctx.exception.kind, "parse_empty")
        with self.assertRaises(ProviderError):
            providers.parse_ths_news_json('{"code":"500","data":{}}')
        self.assertEqual(providers.parse_ths_news_json('{"code":"200","data":{"list":[]}}'), [])

    def test_parse_sina(self):
        rows = providers.parse_sina_roll_json(json.dumps(sina_payload(), ensure_ascii=False))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["source"], "新浪财经·新浪证券")
        self.assertEqual(rows[1]["source"], "新浪财经")
        self.assertEqual(rows[0]["summary"], "摘要一")
        self.assertEqual(rows[1]["summary"], "")
        self.assertEqual(rows[0]["url"], "https://finance.sina.com.cn/a.shtml")
        with self.assertRaises(ProviderError):
            providers.parse_sina_roll_json("[]")
        with self.assertRaises(ProviderError):
            providers.parse_sina_roll_json('{"result":{}}')

    def test_parse_cninfo(self):
        rows = providers.parse_cninfo_json(json.dumps(cninfo_payload(), ensure_ascii=False))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["source"], "巨潮资讯")
        self.assertEqual(rows[0]["category"], "公告")
        self.assertIn("宜安科技", rows[0]["title"])
        self.assertIn("300328", rows[0]["title"])
        self.assertTrue(rows[0]["url"].startswith("https://static.cninfo.com.cn/finalpage/"))
        self.assertEqual(rows[0]["ts"], TS)
        self.assertEqual(rows[0]["related"], "宜安科技(300328)")
        with self.assertRaises(ProviderError):
            providers.parse_cninfo_json("<html>")
        self.assertEqual(providers.parse_cninfo_json('{"announcements":null}'), [])

    def test_fetch_error_kinds_and_retry(self):
        # 429 → blocked（不重试）；500 → http（重试 tries 次）；网络异常 → network；解析异常 → parse_empty
        for fn, kw in ((providers.fetch_ths_news, {}), (providers.fetch_sina_finance_news, {})):
            sess = _FakeSession(resp=_Resp(429, {"x": 1}))
            with patch.object(providers, "_session", return_value=sess), patch.object(providers.time, "sleep", lambda *_: None):
                with self.assertRaises(ProviderError) as ctx:
                    fn(limit=5, tries=2, **kw)
            self.assertEqual(ctx.exception.kind, "blocked")
            self.assertEqual(len(sess.calls), 2, "429/限流按既有重试策略最多尝试 tries 次后放弃")
            sess = _FakeSession(resp=_Resp(502, None, text="bad gateway"))
            with patch.object(providers, "_session", return_value=sess), patch.object(providers.time, "sleep", lambda *_: None):
                with self.assertRaises(ProviderError) as ctx:
                    fn(limit=5, tries=2, **kw)
            self.assertEqual(ctx.exception.kind, "http")
            self.assertEqual(len(sess.calls), 2)
            sess = _FakeSession(exc=providers.requests.ConnectionError("boom"))
            with patch.object(providers, "_session", return_value=sess), patch.object(providers.time, "sleep", lambda *_: None):
                with self.assertRaises(ProviderError) as ctx:
                    fn(limit=5, tries=1, **kw)
            self.assertEqual(ctx.exception.kind, "network")
            sess = _FakeSession(resp=_Resp(200, None, text="<html>not json</html>"))
            with patch.object(providers, "_session", return_value=sess), patch.object(providers.time, "sleep", lambda *_: None):
                with self.assertRaises(ProviderError) as ctx:
                    fn(limit=5, tries=2, **kw)
            self.assertEqual(ctx.exception.kind, "parse_empty")
            self.assertEqual(len(sess.calls), 1, "解析失败不重试")
        # 巨潮 post 路径
        sess = _FakeSession(resp=_Resp(200, cninfo_payload()))
        with patch.object(providers, "_session", return_value=sess):
            rows = providers.fetch_cninfo_announcements(limit=5, date_from="2026-12-30", date_to="2026-12-31")
        self.assertEqual(len(rows), 2)
        self.assertEqual(sess.calls[0]["data"]["seDate"], "2026-12-30~2026-12-31")
        sess = _FakeSession(resp=_Resp(403, None, text="forbidden"))
        with patch.object(providers, "_session", return_value=sess), patch.object(providers.time, "sleep", lambda *_: None):
            with self.assertRaises(ProviderError) as ctx:
                providers.fetch_cninfo_announcements(limit=5, tries=2)
        self.assertEqual(ctx.exception.kind, "blocked")

    def test_successful_fetch_and_bad_row_skip(self):
        sess = _FakeSession(resp=_Resp(200, ths_payload()))
        with patch.object(providers, "_session", return_value=sess):
            rows = providers.fetch_ths_news(limit=10)
        self.assertEqual(len(rows), 2)
        self.assertEqual(sess.calls[0]["params"]["pagesize"], 10)


class RefreshTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        store.init_db(self.conn)
        self.today = date(2026, 12, 31)

    def tearDown(self):
        self.conn.close()

    def _fetch(self, items, limit=40):
        return list(items)

    def test_normalize_stable_id_and_fields(self):
        a = news_mod.normalize_item(raw_item(title="标题 A"))
        b = news_mod.normalize_item(raw_item(title="标题 A 改变"))
        self.assertEqual(a["id"], b["id"], "id 应基于来源+链接+时间稳定生成")
        self.assertRegex(a["id"], r"^ths-[0-9a-f]{8}$")
        self.assertEqual(a["published_date"], "2026-12-31")
        self.assertRegex(a["published_at"], r"^2026-12-31 \d{2}:\d{2}$")
        self.assertIsNone(news_mod.normalize_item(raw_item(url="javascript:1")))
        self.assertIsNone(news_mod.normalize_item(raw_item(title="")))
        self.assertIsNone(news_mod.normalize_item(raw_item(ts="bad")))
        self.assertIsNone(news_mod.normalize_item({"source_id": "bad id!", "title": "x", "url": "https://x", "ts": TS}))

    def test_refresh_multi_source_and_payload_grouping(self):
        items = {
            "ths": [raw_item("ths", "同花顺一", "摘要 1", "https://a/1", TS), raw_item("ths", "同花顺二", "摘要 2", "https://a/2", TS - 86400)],
            "sina": [raw_item("sina", "新浪一", "摘要 3", "https://b/1", TS, source="新浪财经·新浪证券")],
            "cninfo": [raw_item("cninfo", "巨潮公告一", "公告摘要", "https://c/1", TS - 3600, source="巨潮资讯", category="公告")],
        }
        fetchers = {k: (lambda v: (lambda limit=40: list(v)))(v) for k, v in items.items()}
        s = news_mod.refresh_news(self.conn, today=self.today, fetchers=fetchers)
        self.assertTrue(s["available"])
        self.assertFalse(s["degraded"])
        self.assertEqual(s["failed_sources"], 0)
        self.assertEqual(s["total_items"], 4)
        self.assertEqual({x["id"]: (x["status"], x["count"]) for x in s["sources"]}, {"ths": ("ok", 2), "sina": ("ok", 1), "cninfo": ("ok", 1)})
        # 幂等：重复抓取不重复入库
        news_mod.refresh_news(self.conn, today=self.today, fetchers=fetchers)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM news_items").fetchone()[0], 4)
        saved = json.loads(store.get_meta(self.conn, "news_summary"))
        self.assertEqual(saved["total_items"], 4)

        payload = news_mod.build_news_payload(self.conn)
        self.assertTrue(payload["available"])
        self.assertEqual(payload["total"], 4)
        self.assertEqual([g["date"] for g in payload["by_date"]], ["2026-12-31", "2026-12-30"])
        today_items = payload["by_date"][0]["items"]
        self.assertEqual(len(today_items), 3)
        times = [it["d"] for it in today_items]
        self.assertEqual(times, sorted(times, reverse=True), "同一天应按发布时间倒序")
        keys = set(today_items[0].keys())
        self.assertTrue({"id", "t", "sm", "s", "d", "u", "c"} <= keys)
        self.assertEqual(payload["by_date"][1]["items"][0]["t"], "同花顺二")
        # 来源状态透传
        self.assertEqual([x["id"] for x in payload["sources"]], ["ths", "sina", "cninfo"])
        self.assertEqual(payload["sources"][0]["status"], "ok")
        self.assertIn("news:<id>", payload["note"])

    def test_source_failure_isolated_and_keeps_cache(self):
        good = {"ths": [raw_item("ths", "保留项", "s", "https://keep/1", TS)]}
        fetchers_ok = {"ths": lambda limit=40: list(good["ths"]), "sina": lambda limit=40: [], "cninfo": lambda limit=40: []}
        news_mod.refresh_news(self.conn, today=self.today, fetchers=fetchers_ok)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM news_items").fetchone()[0], 1)

        def boom(limit=40):
            raise ProviderError("限流 429", kind="blocked")

        def netfail(limit=40):
            raise providers.requests.ConnectionError("down")

        s = news_mod.refresh_news(self.conn, today=self.today, fetchers={"ths": boom, "sina": netfail, "cninfo": lambda limit=40: []})
        st = {x["id"]: x for x in s["sources"]}
        self.assertEqual(st["ths"]["status"], "error")
        self.assertEqual(st["ths"]["error_kind"], "blocked")
        self.assertEqual(st["sina"]["status"], "error")
        self.assertEqual(st["sina"]["error_kind"], "provider")
        self.assertEqual(st["cninfo"]["status"], "empty")
        self.assertTrue(s["available"], "旧缓存仍在 → available")
        self.assertTrue(s["degraded"])
        self.assertEqual(s["total_items"], 1)
        payload = news_mod.build_news_payload(self.conn)
        self.assertTrue(payload["available"])
        self.assertEqual(payload["total"], 1)
        src = {x["id"]: x for x in payload["sources"]}
        self.assertEqual(src["ths"]["status"], "error")
        self.assertEqual(src["ths"]["error_kind"], "blocked")
        # 单源异常（非 ProviderError）也不影响其他源
        s2 = news_mod.refresh_news(self.conn, today=self.today, fetchers={"ths": lambda limit=40: (_ for _ in ()).throw(RuntimeError("bug")), "sina": lambda limit=40: [], "cninfo": lambda limit=40: []})
        self.assertEqual({x["id"]: x for x in s2["sources"]}["ths"]["error_kind"], "provider")

    def test_all_sources_fail_without_cache(self):
        def boom(limit=40):
            raise ProviderError("down", kind="network")

        s = news_mod.refresh_news(self.conn, today=self.today, fetchers={"ths": boom, "sina": boom, "cninfo": boom})
        self.assertFalse(s["available"])
        self.assertFalse(s["degraded"])
        self.assertEqual(s["failed_sources"], 3)
        self.assertEqual(s["total_items"], 0)
        payload = news_mod.build_news_payload(self.conn)
        self.assertFalse(payload["available"])
        self.assertEqual(payload["total"], 0)
        self.assertEqual(payload["by_date"], [])
        # 来源状态仍然列出（供前端提示）
        self.assertEqual(len(payload["sources"]), 3)
        self.assertTrue(all(x["status"] == "error" for x in payload["sources"]))

    def test_old_items_pruned_and_recent_kept(self):
        old_ts = TS - 10 * 86400
        fetchers = {"ths": lambda limit=40: [raw_item("ths", "太旧", "s", "https://old/1", old_ts), raw_item("ths", "近期", "s", "https://new/1", TS)], "sina": lambda limit=40: [], "cninfo": lambda limit=40: []}
        s = news_mod.refresh_news(self.conn, today=self.today, fetchers=fetchers)
        self.assertEqual(s["total_items"], 1, "超过保留期（7 天）的旧新闻应被过滤")
        # 直接插入一条 10 天前的旧记录 → refresh 清理
        self.conn.execute(
            "INSERT INTO news_items (id, source_id, source, category, title, summary, url, related, published_at, published_date, fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("ths-oldold01", "ths", "同花顺", "新闻", "陈旧", "", "https://old/2", None, "2026-12-20 10:00", "2026-12-20", "2026-12-20 10:00:00"),
        )
        self.conn.commit()
        news_mod.refresh_news(self.conn, today=self.today, fetchers=fetchers)
        self.assertIsNone(self.conn.execute("SELECT id FROM news_items WHERE id='ths-oldold01'").fetchone())

    def test_empty_db_and_missing_table_safe(self):
        fresh = sqlite3.connect(":memory:")
        fresh.row_factory = sqlite3.Row
        p = news_mod.build_news_payload(fresh)
        self.assertFalse(p["available"])
        self.assertEqual(p["total"], 0)
        self.assertEqual(len(p["sources"]), 3)
        self.assertEqual(p["sources"][0]["status"], "empty")
        fresh.close()
        p2 = news_mod.build_news_payload(self.conn, limit=2)
        self.assertFalse(p2["available"])

    def test_payload_limit_and_compact_for_ai(self):
        rows = [raw_item("ths", f"标题{i}", "摘" * 100, f"https://x/{i}", TS - i * 60) for i in range(10)]
        fetchers = {"ths": lambda limit=40: rows, "sina": lambda limit=40: [], "cninfo": lambda limit=40: []}
        news_mod.refresh_news(self.conn, today=self.today, fetchers=fetchers)
        p = news_mod.build_news_payload(self.conn, limit=4)
        self.assertEqual(p["total"], 4)
        self.assertEqual(len(p["by_date"][0]["items"]), 4)
        full = news_mod.build_news_payload(self.conn, limit=60)
        compact = news_mod.compact_news_for_ai(full, max_dates=1, per_date=3, summary_chars=20)
        self.assertEqual(len(compact), 3)
        self.assertEqual(set(compact[0].keys()), {"id", "date", "source", "title", "summary"})
        self.assertEqual(len(compact[0]["summary"]), 20)
        self.assertEqual(news_mod.compact_news_for_ai(None), [])


class NewsWiringTests(unittest.TestCase):
    def test_store_schema_and_cli_and_build(self):
        schema = (ROOT / "quantlab" / "data" / "store.py").read_text(encoding="utf-8")
        for tok in ("CREATE TABLE IF NOT EXISTS news_items", "published_date TEXT NOT NULL", "idx_news_items_date"):
            self.assertIn(tok, schema)
        cli = (ROOT / "quantlab" / "cli.py").read_text(encoding="utf-8")
        for tok in ("def cmd_news", "refresh_news", "新闻/公告:", "--skip-news", 'add_parser("news"'):
            self.assertIn(tok, cli)
        wb = (ROOT / "quantlab" / "web_build.py").read_text(encoding="utf-8")
        self.assertIn("build_news_payload", wb)
        self.assertIn('"news": news', wb)
        # refresh 流程：新闻在 build_web 之前，且异常不阻断页面生成
        rr = cli[cli.index("def cmd_refresh"):cli.index("def cmd_status")]
        self.assertIn("cmd_news(args)", rr)
        self.assertIn("except Exception", rr)
        self.assertLess(rr.index("cmd_news(args)"), rr.index("cmd_build_web(args)"))

    def test_news_module_has_no_network_at_import_or_hardcoded_keys(self):
        text = (ROOT / "quantlab" / "news.py").read_text(encoding="utf-8")
        self.assertNotIn("api_key", text.lower())
        for bad in ("sk-", "github_pat_", "Bearer "):
            self.assertNotIn(bad, text)


if __name__ == "__main__":
    unittest.main()
