"""刷新新鲜度闸门（scripts/refresh_gate.py）与工作流主备定时配置测试。"""
import contextlib
import datetime as dt
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import refresh_gate as rg  # noqa: E402


def _make_db(
    path: Path,
    latest: str | None = "2026-12-25",
    *,
    stocks: int = 10,
    stocks_with: int = 10,
    etfs: int = 2,
    etfs_with: int = 2,
    meta: dict | None = None,
) -> None:
    """创建带 securities/daily_bars/meta 的最小数据库，可控制最新日覆盖率。"""
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("CREATE TABLE securities (code TEXT PRIMARY KEY, sec_type TEXT, in_pool INTEGER)")
        conn.execute("CREATE TABLE daily_bars (code TEXT, trade_date TEXT, close REAL)")
        for i in range(stocks):
            conn.execute("INSERT INTO securities VALUES (?,?,1)", (f"60{i:04d}", "stock"))
        for i in range(etfs):
            conn.execute("INSERT INTO securities VALUES (?,?,1)", (f"51{i:04d}", "etf"))
        if latest:
            for i in range(min(stocks_with, stocks)):
                conn.execute("INSERT INTO daily_bars VALUES (?,?,1.0)", (f"60{i:04d}", latest))
            for i in range(min(etfs_with, etfs)):
                conn.execute("INSERT INTO daily_bars VALUES (?,?,1.0)", (f"51{i:04d}", latest))
        for k, v in (meta or {}).items():
            conn.execute("INSERT INTO meta VALUES (?,?)", (k, v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)))
        conn.commit()
    finally:
        conn.close()


class RefreshGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "quant.db"
        self.marker = self.dir / ".last_refresh"

    def tearDown(self):
        self.tmp.cleanup()

    def test_beijing_today_boundary(self):
        # UTC 15:59 → 北京 23:59 同日；UTC 16:00 → 北京次日 00:00
        self.assertEqual(rg.beijing_today(dt.datetime(2026, 12, 28, 15, 59, tzinfo=dt.timezone.utc)), "2026-12-28")
        self.assertEqual(rg.beijing_today(dt.datetime(2026, 12, 28, 16, 0, tzinfo=dt.timezone.utc)), "2026-12-29")
        self.assertEqual(rg.beijing_today(dt.datetime(2026, 12, 28, 10, 30)), "2026-12-28")  # naive 视为 UTC

    def test_missing_files_do_not_skip(self):
        skip, why = rg.should_skip("2026-12-28", db_path=self.db, marker=self.marker)
        self.assertFalse(skip)
        self.assertIn("expected=2026-12-28", why)

    def test_skip_when_db_complete_today(self):
        _make_db(self.db, "2026-12-28", stocks=10, stocks_with=10, etfs=2, etfs_with=2)
        skip, why = rg.should_skip("2026-12-28", db_path=self.db, marker=self.marker)
        self.assertTrue(skip)
        self.assertIn("already complete", why)
        self.assertIn("stock 10/10", why)

    def test_not_skip_when_db_today_incomplete(self):
        # 复现 2026-12-29 事故：daily_bars 最新=今天，但股票只有 2/20（模拟 185/4424），不得跳过
        _make_db(self.db, "2026-12-29", stocks=20, stocks_with=2, etfs=2, etfs_with=2)
        skip, why = rg.should_skip("2026-12-29", db_path=self.db, marker=self.marker)
        self.assertFalse(skip)
        self.assertIn("coverage incomplete", why)
        self.assertIn("stock 2/20", why)

    def test_not_skip_when_etf_incomplete(self):
        _make_db(self.db, "2026-12-29", stocks=10, stocks_with=10, etfs=10, etfs_with=1)
        skip, why = rg.should_skip("2026-12-29", db_path=self.db, marker=self.marker)
        self.assertFalse(skip)
        self.assertIn("etf 1/10", why)

    def test_marker_today_without_complete_data_does_not_skip(self):
        # 旧 bug 复现：marker 写了今天（旧版/延迟跨午夜任务），但 DB 并没有今日完整数据 → 必须跑
        _make_db(self.db, "2026-12-25")
        self.marker.write_text("2026-12-28", encoding="utf-8")
        skip, why = rg.should_skip("2026-12-28", db_path=self.db, marker=self.marker)
        self.assertFalse(skip)
        self.assertIn("daily_bars=2026-12-25", why)

    def test_not_skip_on_new_trading_day(self):
        # 昨天已完整刷新（db 最新 12-28），今天 12-29 的定时必须真正跑
        _make_db(self.db, "2026-12-28")
        self.marker.write_text(json.dumps({"trade_date": "2026-12-28", "complete": True}), encoding="utf-8")
        skip, _ = rg.should_skip("2026-12-29", db_path=self.db, marker=self.marker)
        self.assertFalse(skip)

    def test_marker_whitespace_tolerated(self):
        self.marker.write_text(" 2026-12-28\n", encoding="utf-8")
        self.assertEqual(rg.last_refresh_date(self.marker), "2026-12-28")

    def test_marker_json_roundtrip(self):
        td = rg.mark_refresh(
            self.marker,
            dt.datetime(2026, 12, 28, 11, 0, tzinfo=dt.timezone.utc),
            trade_date="2026-12-25",
            coverage=0.98,
            complete=True,
        )
        self.assertEqual(td, "2026-12-25")
        obj = json.loads(self.marker.read_text(encoding="utf-8"))
        self.assertEqual(obj["trade_date"], "2026-12-25")
        self.assertTrue(obj["complete"])
        self.assertEqual(obj["coverage"], 0.98)
        self.assertEqual(rg.last_refresh_date(self.marker), "2026-12-25")

    def test_corrupt_db_does_not_skip_or_crash(self):
        self.db.write_bytes(b"not a sqlite file")
        self.assertIsNone(rg.latest_trade_date(self.db))
        skip, _ = rg.should_skip("2026-12-28", db_path=self.db, marker=self.marker)
        self.assertFalse(skip)

    def test_db_without_daily_bars_table(self):
        conn = sqlite3.connect(self.db)
        conn.execute("CREATE TABLE other (x INTEGER)")
        conn.commit()
        conn.close()
        self.assertIsNone(rg.latest_trade_date(self.db))
        skip, _ = rg.should_skip("2026-12-28", db_path=self.db, marker=self.marker)
        self.assertFalse(skip)

    def test_empty_daily_bars(self):
        _make_db(self.db, latest=None)
        self.assertIsNone(rg.latest_trade_date(self.db))

    def test_manual_dispatch_never_skips(self):
        _make_db(self.db, "2026-12-28")
        self.marker.write_text("2026-12-28", encoding="utf-8")
        skip, why = rg.should_skip("2026-12-28", db_path=self.db, marker=self.marker, event_name="workflow_dispatch")
        self.assertFalse(skip)
        self.assertIn("manual", why)

    def test_external_dispatch_with_respect_gate_skips_when_complete(self):
        # 外部定时器（Cloudflare Worker）传 respect_gate=true：数据已完整时应跳过，节假日/重复触发不白跑
        _make_db(self.db, "2026-12-28")
        self.marker.write_text("2026-12-28", encoding="utf-8")
        skip, why = rg.should_skip(
            "2026-12-28", db_path=self.db, marker=self.marker,
            event_name="workflow_dispatch", respect_gate=True,
        )
        self.assertTrue(skip)
        self.assertNotIn("manual", why)

    def test_external_dispatch_with_respect_gate_runs_when_stale(self):
        _make_db(self.db, "2026-12-27")
        skip, why = rg.should_skip(
            "2026-12-28", db_path=self.db, marker=self.marker,
            event_name="workflow_dispatch", respect_gate=True,
        )
        self.assertFalse(skip)
        self.assertIn("expected=2026-12-28", why)

    def test_external_dispatch_with_respect_gate_incomplete_runs(self):
        _make_db(self.db, "2026-12-28", stocks=10, stocks_with=5)
        skip, why = rg.should_skip(
            "2026-12-28", db_path=self.db, marker=self.marker,
            event_name="workflow_dispatch", respect_gate=True,
        )
        self.assertFalse(skip)
        self.assertIn("coverage incomplete", why)

    def test_expected_trade_date_rules(self):
        cal = ["2026-12-24", "2026-12-25", "2026-12-28", "2026-12-29", "2026-12-31", "2027-01-04"]
        # 交易日 15:30 前 → 上一交易日；15:30 后 → 当日
        self.assertEqual(rg.expected_trade_date(dt.datetime(2026, 12, 29, 2, 0, tzinfo=dt.timezone.utc), cal), "2026-12-28")
        self.assertEqual(rg.expected_trade_date(dt.datetime(2026, 12, 29, 10, 30, tzinfo=dt.timezone.utc), cal), "2026-12-29")
        # 日历中的休市日（12-30 不在日历）→ 上一交易日 12-29
        self.assertEqual(rg.expected_trade_date(dt.datetime(2026, 12, 30, 10, 30, tzinfo=dt.timezone.utc), cal), "2026-12-29")
        # 周末 → 日历中上一交易日 12-31
        self.assertEqual(rg.expected_trade_date(dt.datetime(2027, 1, 2, 10, 30, tzinfo=dt.timezone.utc), cal), "2026-12-31")
        # 无日历：按工作日 + 15:30 推算
        self.assertEqual(rg.expected_trade_date(dt.datetime(2026, 12, 29, 10, 30, tzinfo=dt.timezone.utc), None), "2026-12-29")
        self.assertEqual(rg.expected_trade_date(dt.datetime(2026, 12, 28, 21, 0, tzinfo=dt.timezone.utc), None), "2026-12-28")  # 北京 12-29 05:00
        self.assertEqual(rg.expected_trade_date(dt.datetime(2027, 1, 2, 10, 30, tzinfo=dt.timezone.utc), None), "2027-01-01")  # 周六→周五

    def test_delayed_midnight_run_does_not_block_next_evening(self):
        # 12-28 18:30 定时被延迟到 12-29 05:00 北京执行：数据是 12-28；12-29 20:00 的定时仍必须跑
        cal = ["2026-12-28", "2026-12-29"]
        _make_db(self.db, "2026-12-28", meta={"trade_calendar": cal})
        rg.mark_refresh(self.marker, trade_date="2026-12-28", coverage=1.0)
        now = dt.datetime(2026, 12, 29, 12, 0, tzinfo=dt.timezone.utc)  # 北京 20:00
        skip, why = rg.should_skip(None, db_path=self.db, marker=self.marker, now=now)
        self.assertFalse(skip)
        self.assertIn("expected=2026-12-29", why)

    def test_cli_prints_github_output_line(self):
        _make_db(self.db, "2026-12-29")
        fixed = rg.beijing_now(dt.datetime(2026, 12, 29, 10, 30, tzinfo=dt.timezone.utc))
        buf = io.StringIO()
        with mock.patch.object(rg, "beijing_now", return_value=fixed), mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "schedule"}):
            with contextlib.redirect_stdout(buf):
                rc = rg.main(["--db", str(self.db), "--marker", str(self.marker)])
        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue().strip(), "skip=true")

    def test_cli_respect_gate_env_for_workflow_dispatch(self):
        _make_db(self.db, "2026-12-29")
        fixed = rg.beijing_now(dt.datetime(2026, 12, 29, 10, 30, tzinfo=dt.timezone.utc))
        buf = io.StringIO()
        with mock.patch.object(rg, "beijing_now", return_value=fixed), mock.patch.dict(
            os.environ, {"GITHUB_EVENT_NAME": "workflow_dispatch", "QUANTLAB_RESPECT_GATE": "true"}
        ):
            with contextlib.redirect_stdout(buf):
                rc = rg.main(["--db", str(self.db), "--marker", str(self.marker)])
        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue().strip(), "skip=true")

        buf2 = io.StringIO()
        with mock.patch.object(rg, "beijing_now", return_value=fixed), mock.patch.dict(
            os.environ, {"GITHUB_EVENT_NAME": "workflow_dispatch"}
        ):
            os.environ.pop("QUANTLAB_RESPECT_GATE", None)
            with contextlib.redirect_stdout(buf2):
                rc2 = rg.main(["--db", str(self.db), "--marker", str(self.marker)])
        self.assertEqual(rc2, 0)
        self.assertEqual(buf2.getvalue().strip(), "skip=false")

    def test_cli_mark_then_skip(self):
        report = {
            "latest_trade_date": "2026-12-29",
            "coverage_gate": {
                "complete": True,
                "effective": {"trade_date": "2026-12-29", "complete": True, "ratio": 0.99},
            },
        }
        _make_db(self.db, "2026-12-29", meta={"coverage_report": report})
        fixed = rg.beijing_now(dt.datetime(2026, 12, 29, 10, 30, tzinfo=dt.timezone.utc))
        with mock.patch.object(rg, "beijing_now", return_value=fixed), mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "schedule"}):
            with contextlib.redirect_stdout(io.StringIO()):
                rg.main(["--mark", "--marker", str(self.marker), "--db", str(self.db)])
            marker = json.loads(self.marker.read_text(encoding="utf-8"))
            self.assertEqual(marker["trade_date"], "2026-12-29")
            self.assertTrue(marker["complete"])
            self.assertEqual(marker["coverage"], 0.99)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rg.main(["--db", str(self.db), "--marker", str(self.marker)])
            self.assertEqual(buf.getvalue().strip(), "skip=true")

    def test_workflow_has_primary_and_backup_schedule_and_gate(self):
        text = (ROOT / ".github" / "workflows" / "refresh.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "30 10 * * 1-5"', text)
        self.assertIn('cron: "20 12 * * 1-5"', text)
        self.assertIn("workflow_dispatch:", text)
        self.assertIn("scripts/refresh_gate.py >> \"$GITHUB_OUTPUT\"", text)
        self.assertIn("python scripts/refresh_gate.py --mark", text)
        self.assertIn("data/.last_refresh", text)
        self.assertIn("needs.refresh.outputs.skip != 'true'", text)
        self.assertIn("if: steps.gate.outputs.skip != 'true'", text)
        self.assertIn("respect_gate:", text)
        self.assertIn("QUANTLAB_RESPECT_GATE: ${{ inputs.respect_gate }}", text)

    def test_external_worker_cron_config_is_wired(self):
        toml = (ROOT / "ops" / "cloudflare-worker" / "wrangler.toml").read_text(encoding="utf-8")
        for cron in ('"30 10 * * 1-5"', '"20 12 * * 1-5"', '"30 13 * * 1-5"'):
            self.assertIn(cron, toml)
        self.assertIn('WORKFLOW = "refresh.yml"', toml)
        self.assertIn('RESPECT_GATE = "true"', toml)
        js = (ROOT / "ops" / "cloudflare-worker" / "src" / "index.mjs").read_text(encoding="utf-8")
        self.assertIn("respect_gate", js)
        self.assertIn("GITHUB_TOKEN", js)
        self.assertNotIn("github_pat_", js)
        self.assertNotIn("Bearer github_pat", js)


if __name__ == "__main__":
    unittest.main()
