"""刷新新鲜度闸门（scripts/refresh_gate.py）与工作流主备定时配置测试。"""
import contextlib
import datetime as dt
import io
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import refresh_gate as rg  # noqa: E402


def _make_db(path: Path, latest: str | None = "2026-12-25") -> None:
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE daily_bars (symbol TEXT, trade_date TEXT, close REAL)")
        if latest:
            conn.execute("INSERT INTO daily_bars VALUES ('sh600519', ?, 1.0)", (latest,))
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
        self.assertIn("today=2026-12-28", why)

    def test_skip_when_db_has_today(self):
        _make_db(self.db, "2026-12-28")
        skip, why = rg.should_skip("2026-12-28", db_path=self.db, marker=self.marker)
        self.assertTrue(skip)
        self.assertIn("daily_bars=2026-12-28", why)

    def test_skip_when_marker_is_today(self):
        _make_db(self.db, "2026-12-25")
        self.assertEqual(rg.mark_refresh(self.marker, dt.datetime(2026, 12, 28, 11, 0, tzinfo=dt.timezone.utc)), "2026-12-28")
        skip, why = rg.should_skip("2026-12-28", db_path=self.db, marker=self.marker)
        self.assertTrue(skip)
        self.assertIn("last_refresh=2026-12-28", why)

    def test_not_skip_on_new_trading_day(self):
        # 昨天已刷新（marker=12-28，db 最新 12-28），今天 12-29 的定时必须真正跑
        _make_db(self.db, "2026-12-28")
        self.marker.write_text("2026-12-28", encoding="utf-8")
        skip, _ = rg.should_skip("2026-12-29", db_path=self.db, marker=self.marker)
        self.assertFalse(skip)

    def test_marker_whitespace_tolerated(self):
        self.marker.write_text(" 2026-12-28\n", encoding="utf-8")
        self.assertEqual(rg.last_refresh_date(self.marker), "2026-12-28")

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

    def test_cli_prints_github_output_line(self):
        _make_db(self.db, "2026-12-28")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = rg.main(["--db", str(self.db), "--marker", str(self.marker)])
        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue().strip(), "skip=true")

    def test_cli_mark_then_skip(self):
        buf = io.StringIO()
        old = __import__("os").environ.pop("GITHUB_EVENT_NAME", None)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                rg.main(["--mark", "--marker", str(self.marker), "--db", str(self.db)])
            self.assertEqual(self.marker.read_text(encoding="utf-8").strip(), rg.beijing_today())
            with contextlib.redirect_stdout(buf):
                rg.main(["--db", str(self.db), "--marker", str(self.marker)])
            self.assertEqual(buf.getvalue().strip(), "skip=true")
        finally:
            if old is not None:
                __import__("os").environ["GITHUB_EVENT_NAME"] = old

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


if __name__ == "__main__":
    unittest.main()
