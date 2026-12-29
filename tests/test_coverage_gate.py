"""数据完整性闸门（quantlab.data.pipeline）与北京时间工具测试。

覆盖：
- 腾讯日线当日只更新少量股票（残日）→ 不落库当日、丢弃残行、回退上一完整交易日；
- 当日股票/ETF 覆盖达标 → 正常发布当日；
- 缺口小时自动重试补拉；缺口过大时不整市场重试；
- 旧库已有当日残行与派生结果 → 回退时清理干净（daily_bars/scores/factor_values/概念表）；
- 时间戳为北京时间（UTC+8），不受 GitHub runner UTC 影响。
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from collections import defaultdict
from pathlib import Path

import pandas as pd
import pytest

from quantlab import concepts, timeutil
from quantlab.data import pipeline, store

CAL = ["2026-12-24", "2026-12-25", "2026-12-28", "2026-12-29"]
CANDIDATE = "2026-12-29"
PREV = "2026-12-28"


def _stock_spot(n: int = 10) -> pd.DataFrame:
    rows = []
    for i in range(n):
        code = f"60{i:04d}"
        rows.append(
            {
                "symbol": "sh" + code,
                "code": code,
                "name": f"测试股{i}",
                "price": 10.0,
                "pct_chg": 1.0,
                "volume": 100.0,
                "amount": 1000.0,
            }
        )
    return pd.DataFrame(rows)


def _etf_spot(n: int = 2) -> pd.DataFrame:
    rows = []
    for i in range(n):
        code = f"51{i:04d}"
        rows.append(
            {
                "symbol": "sh" + code,
                "code": code,
                "name": f"测试行业主题ETF{i}",
                "price": 1.0,
                "pct_chg": 0.5,
                "volume": 100.0,
                "amount": 100.0,
            }
        )
    return pd.DataFrame(rows)


class FakeProvider:
    """可控的腾讯日线 mock：allowed 中的代码才有 candidate_date 日线；recover_after 模拟延迟补全。"""

    def __init__(self, codes: list[str]):
        self.codes = list(codes)
        self.allowed: set[str] = set()
        self.recover_after: int | None = None
        self.calls: dict[str, int] = defaultdict(int)

    def fetch(self, symbol: str, start_date: str, end_date: str) -> list[tuple]:
        code = str(symbol)[2:]
        self.calls[symbol] += 1
        bars: list[tuple] = []
        history = [("2026-12-24", 10.0), ("2026-12-25", 10.0), ("2026-12-28", 10.0)]
        for d, c in history:
            if str(start_date) <= d <= str(end_date):
                bars.append((d, c, c, c, c, 100.0, 1000.0, 0.01))
        has_candidate = code in self.allowed
        if not has_candidate and self.recover_after is not None and self.calls[symbol] > self.recover_after:
            has_candidate = True
        if has_candidate and str(start_date) <= CANDIDATE <= str(end_date):
            c = 10.5
            bars.append((CANDIDATE, c, c + 0.1, c - 0.1, c, 100.0, 1050.0, 0.01))
        return bars


def _patch_provider(monkeypatch, tmp_path, fake: FakeProvider) -> None:
    monkeypatch.setattr(pipeline, "DATA_DIR", tmp_path)
    monkeypatch.setattr(pipeline.providers, "fetch_trade_calendar", lambda: list(CAL))
    monkeypatch.setattr(pipeline.providers, "fetch_stock_list", lambda: _stock_spot(10))
    monkeypatch.setattr(pipeline.providers, "fetch_etf_spot_sina", lambda: _etf_spot(2))
    monkeypatch.setattr(pipeline.providers, "fetch_tencent_daily", fake.fetch)


def _run(tmp_path: Path, **kwargs):
    opts = dict(
        start_date="2026-12-24",
        end_date=CANDIDATE,
        workers=2,
        with_etf=True,
        with_concepts=False,
        with_benchmark=False,
        min_coverage=0.90,
        coverage_retries=0,
        coverage_retry_delay=0,
        progress=lambda _m: None,
    )
    opts.update(kwargs)
    return pipeline.update_market_data(tmp_path / "quant.db", **opts)


def _codes() -> list[str]:
    return [f"60{i:04d}" for i in range(10)] + [f"51{i:04d}" for i in range(2)]


def _count(db: Path, sql: str, params=()) -> int:
    conn = sqlite3.connect(db)
    try:
        return int(conn.execute(sql, params).fetchone()[0])
    finally:
        conn.close()


def test_partial_day_falls_back_and_discards_rows(monkeypatch, tmp_path):
    fake = FakeProvider(_codes())
    fake.allowed = {"600000", "600001"}  # 仅 2/10 股票有当日数据，ETF 0/2
    _patch_provider(monkeypatch, tmp_path, fake)
    monkeypatch.setattr(
        concepts,
        "refresh_concepts",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("数据不完整时不应刷新概念")),
    )
    report = _run(tmp_path, with_concepts=True)
    db = tmp_path / "quant.db"

    assert report["latest_trade_date"] == PREV
    assert report["calendar_trade_date"] == CANDIDATE
    assert report["data_incomplete"] is True
    assert report["pending_trade_date"] == CANDIDATE
    gate = report["coverage_gate"]
    assert gate["data_incomplete"] is True
    assert gate["complete"] is False
    assert gate["pending"]["trade_date"] == CANDIDATE
    assert gate["pending"]["stock_total"] == 10
    assert gate["pending"]["stock_with_bar"] == 2
    assert gate["pending"]["stock_ratio"] == 0.2
    assert gate["effective"]["trade_date"] == PREV
    assert gate["effective"]["complete"] is True
    assert gate["effective"]["stock_with_bar"] == 10
    assert gate["effective"]["etf_with_bar"] == 2
    assert gate["effective"]["ratio"] == 1.0
    assert report["concepts"]["skipped"] == "data_incomplete"

    # 当日残行未落库；上一交易日完整保留；证券最新日期同步回退
    assert _count(db, "SELECT COUNT(*) FROM daily_bars WHERE trade_date=?", (CANDIDATE,)) == 0
    assert _count(db, "SELECT COUNT(*) FROM daily_bars WHERE trade_date=?", (PREV,)) == 12
    assert _count(
        db, "SELECT COUNT(*) FROM securities WHERE in_pool=1 AND latest_trade_date=?", (PREV,)
    ) == 12
    conn = sqlite3.connect(db)
    try:
        meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
    finally:
        conn.close()
    assert meta["latest_trade_date"] == PREV
    assert json.loads(meta["coverage_report"])["data_incomplete"] is True
    assert json.loads(meta["trade_calendar"]) == CAL
    saved = json.loads((tmp_path / "coverage_report.json").read_text(encoding="utf-8"))
    assert saved["latest_trade_date"] == PREV


def test_full_day_publishes_candidate(monkeypatch, tmp_path):
    fake = FakeProvider(_codes())
    fake.allowed = set(_codes())
    _patch_provider(monkeypatch, tmp_path, fake)
    report = _run(tmp_path)
    db = tmp_path / "quant.db"

    assert report["latest_trade_date"] == CANDIDATE
    assert report["data_incomplete"] is False
    assert report["pending_trade_date"] is None
    gate = report["coverage_gate"]
    assert gate["complete"] is True
    assert gate["pending"] is None
    assert gate["effective"]["trade_date"] == CANDIDATE
    assert gate["effective"]["stock_with_bar"] == 10
    assert gate["effective"]["stock_total"] == 10
    assert gate["effective"]["stock_ratio"] == 1.0
    assert gate["effective"]["etf_with_bar"] == 2
    assert gate["effective"]["etf_total"] == 2
    assert gate["effective"]["ratio"] == 1.0
    assert _count(db, "SELECT COUNT(*) FROM daily_bars WHERE trade_date=?", (CANDIDATE,)) == 12
    assert _count(
        db, "SELECT COUNT(*) FROM securities WHERE in_pool=1 AND latest_trade_date=?", (CANDIDATE,)
    ) == 12
    # 北京时间校验（UTC+8）
    stamp = dt.datetime.strptime(report["updated_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timeutil.BJ_TZ)
    assert abs((timeutil.now_bj() - stamp).total_seconds()) < 120
    assert gate["checked_at"].startswith(dt.datetime.now(timeutil.BJ_TZ).strftime("%Y-%m-%d"))


def test_small_gap_retries_and_recovers(monkeypatch, tmp_path):
    fake = FakeProvider(_codes())
    fake.allowed = set()
    fake.recover_after = 1  # 第 2 次请求才返回当日数据
    _patch_provider(monkeypatch, tmp_path, fake)
    report = _run(tmp_path, coverage_retries=1)
    assert report["latest_trade_date"] == CANDIDATE
    assert report["data_incomplete"] is False
    assert report["coverage_gate"]["retries_used"] == 1
    assert report["coverage_gate"]["effective"]["ratio"] == 1.0
    # 每只至少被请求 2 次（首轮 + 重试轮）
    assert min(fake.calls.values()) >= 2


def test_stale_partial_rows_and_derived_tables_purged(monkeypatch, tmp_path):
    fake = FakeProvider(_codes())
    fake.allowed = set(_codes())
    _patch_provider(monkeypatch, tmp_path, fake)
    first = _run(tmp_path)
    assert first["latest_trade_date"] == CANDIDATE
    db = tmp_path / "quant.db"

    # 模拟旧版本残日污染：删除 9 只股票 + 2 只 ETF 的 12-29 日线，并写入 12-29 派生结果
    conn = sqlite3.connect(db)
    try:
        conn.execute(
            "DELETE FROM daily_bars WHERE trade_date=? AND code IN "
            "(SELECT code FROM securities WHERE code <> '600000')",
            (CANDIDATE,),
        )
        conn.execute(
            "INSERT INTO scores(trade_date, code, pool, composite, rank, n_factors, weight_coverage, flags, eligible) "
            "VALUES (?, '600000', 'main', 99.0, 1, 18, 1.0, '', 1)",
            (CANDIDATE,),
        )
        conn.execute(
            "INSERT INTO factor_values(trade_date, code, factor, raw, score) VALUES (?, '600000', 'momentum', 1.0, 99.0)",
            (CANDIDATE,),
        )
        conn.execute("INSERT INTO concept_daily(trade_date, name) VALUES (?, '测试概念')", (CANDIDATE,))
        conn.execute(
            "INSERT INTO concept_members(trade_date, board_name, code) VALUES (?, '测试概念', '600000')",
            (CANDIDATE,),
        )
        conn.execute(
            "INSERT INTO meta(key, value) VALUES ('scoring_trade_date', ?), ('concept_summary', ?), ('concept_deep_report', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (CANDIDATE, '{"trade_date":"2026-12-29"}', '{"date":"2026-12-29"}'),
        )
        conn.commit()
    finally:
        conn.close()

    # 数据源仍不返回 12-29（除已残存的 600000 会因 last_date>=candidate 被跳过）→ 仍需回退并清理
    fake.allowed = set()
    report = _run(tmp_path, coverage_retries=0)
    assert report["latest_trade_date"] == PREV
    assert report["data_incomplete"] is True
    assert report["coverage_gate"]["pending"]["stock_with_bar"] == 1
    assert report["coverage_gate"]["pending"]["etf_with_bar"] == 0
    assert _count(db, "SELECT COUNT(*) FROM daily_bars WHERE trade_date=?", (CANDIDATE,)) == 0
    assert _count(db, "SELECT COUNT(*) FROM scores WHERE trade_date=?", (CANDIDATE,)) == 0
    assert _count(db, "SELECT COUNT(*) FROM factor_values WHERE trade_date=?", (CANDIDATE,)) == 0
    assert _count(db, "SELECT COUNT(*) FROM concept_daily WHERE trade_date=?", (CANDIDATE,)) == 0
    assert _count(db, "SELECT COUNT(*) FROM concept_members WHERE trade_date=?", (CANDIDATE,)) == 0
    conn = sqlite3.connect(db)
    try:
        keys = {r[0] for r in conn.execute("SELECT key FROM meta")}
    finally:
        conn.close()
    assert "scoring_trade_date" not in keys
    assert "concept_summary" not in keys
    assert "concept_deep_report" not in keys
    assert _count(
        db, "SELECT COUNT(*) FROM securities WHERE in_pool=1 AND latest_trade_date=?", (PREV,)
    ) == 12
    # 概念口径对齐：不完整日（12-29）的快照/成分全部清掉，不残留任何晚于发布交易日的概念数据
    assert _count(db, "SELECT COUNT(*) FROM concept_daily WHERE trade_date > ?", (PREV,)) == 0
    assert _count(db, "SELECT COUNT(*) FROM concept_members WHERE trade_date > ?", (PREV,)) == 0


def test_rotation_history_as_of_excludes_future_concept_snapshot(tmp_path):
    from quantlab.concept_members import build_rotation_history

    db = tmp_path / "rot.db"
    conn = store.connect(db)
    store.init_db(conn)
    try:
        for d, rank in [("2026-12-25", 2), ("2026-12-28", 1), ("2026-12-29", 3)]:
            conn.execute(
                "INSERT INTO concept_daily(trade_date, name, rotation_rank, rotation_score) VALUES (?,?,?,?)",
                (d, "测试概念A", rank, 100 - rank),
            )
        conn.commit()
        h = build_rotation_history(conn, as_of=PREV)
        assert h["n_dates"] == 2
        assert h["latest"] == PREV
        assert "2026-12-29" not in h["dates"]
        h2 = build_rotation_history(conn)
        assert h2["latest"] == CANDIDATE and h2["n_dates"] == 3
    finally:
        conn.close()


def test_incremental_refresh_not_treated_as_full_backfill(monkeypatch, tmp_path):
    """起始日 12-24 与库最早 12-24 即使相差几天（类似 2017-01-01 vs 2017-01-03）也不应触发全量回补。"""
    fake = FakeProvider(_codes())
    fake.allowed = set(_codes())
    _patch_provider(monkeypatch, tmp_path, fake)
    first = _run(tmp_path)
    assert first["latest_trade_date"] == CANDIDATE
    calls_after_first = sum(fake.calls.values())
    # 第二次请求的 start_date 提前到 12-20（库最早是 12-24，相差 4 天 < 30 天）：应走增量跳过而非 full
    second = _run(tmp_path, start_date="2026-12-20")
    assert second["latest_trade_date"] == CANDIDATE
    assert second["backfill_note"] is None
    assert second["skipped_up_to_date"] == 12
    assert sum(fake.calls.values()) == calls_after_first, "已最新的标的被重新全量拉取"


def test_timeutil_beijing_offset():
    now = timeutil.now_bj()
    assert now.utcoffset() == dt.timedelta(hours=8)
    parsed = dt.datetime.strptime(timeutil.now_str(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timeutil.BJ_TZ)
    assert abs((now - parsed).total_seconds()) < 5
