#!/usr/bin/env python3
"""刷新前置「新鲜度闸门」：供 GitHub Actions 判断本次定时刷新是否可跳过。

用法：
    python scripts/refresh_gate.py           # 打印 skip=true/false（供 >> "$GITHUB_OUTPUT"）
    python scripts/refresh_gate.py --mark    # 刷新成功后写入 data/.last_refresh（数据交易日 + 覆盖率）

判定（必须同时满足，否则不跳过、真正执行刷新）：
1. 按北京时间与交易日历推导出的「当前应已收盘的最新交易日」== 数据库 daily_bars 最新日期；
2. 数据库中该交易日的覆盖率达标（股票与 ETF 均 ≥ 90%，与 quantlab.data.pipeline 的
   MIN_DAILY_COVERAGE 一致）——只有少量股票更新（残日）不算完成；
3. 手动触发（GITHUB_EVENT_NAME=workflow_dispatch）默认永不跳过；
   但外部定时器（Cloudflare Worker 等）通过 workflow_dispatch 传入 inputs.respect_gate=true 时，
   等同于定时任务、遵守上述 1/2 判定（避免节假日/重复时段白跑一次完整刷新）。

背景：GitHub Actions 的 schedule 是尽力而为（best-effort）：只从默认分支读取；
高负载时可能延迟数分钟到数小时（实测 12-28 18:30 定时被延迟到 12-29 05:00 北京执行）、
偶发被丢弃。此前闸门用「执行日北京日期」或「MAX(daily_bars)==今天」判断，会带来两个问题：
- 延迟跨午夜的任务把 .last_refresh 写成次日，导致次日定时被误跳过；
- 收盘后数据源只更新了部分股票（残日）也会被当成「今日已刷新」。
现在改为按「数据交易日 + 覆盖率完整性」判断，数据不完整时会正常重跑。
任何异常 / 文件缺失一律 skip=false（宁可多跑一次，不可漏更）。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sqlite3
import sys
from pathlib import Path

BJ_TZ = _dt.timezone(_dt.timedelta(hours=8), "Asia/Shanghai")
DATA_READY_TIME = _dt.time(15, 30)  # 北京时间 15:30 后才认为当日收盘数据应已可得
MIN_DAILY_COVERAGE = float(os.environ.get("QUANTLAB_MIN_DAILY_COVERAGE", "0.90"))
ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "quant.db"
DEFAULT_MARKER = ROOT / "data" / ".last_refresh"


def beijing_now(now: _dt.datetime | None = None) -> _dt.datetime:
    if now is None:
        now = _dt.datetime.now(_dt.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=_dt.timezone.utc)
    return now.astimezone(BJ_TZ)


def beijing_today(now: _dt.datetime | None = None) -> str:
    """返回北京时间的 YYYY-MM-DD（中国无夏令时，固定 UTC+8）。"""
    return beijing_now(now).strftime("%Y-%m-%d")


def _open_ro(db_path: Path | str) -> sqlite3.Connection | None:
    p = Path(db_path)
    if not p.is_file():
        return None
    try:
        uri = "file:" + str(p.resolve()).replace("\\", "/") + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        return conn
    except Exception:
        return None


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        return row is not None
    except Exception:
        return False


def read_meta_value(db_path: Path | str, key: str) -> str | None:
    conn = _open_ro(db_path)
    if conn is None:
        return None
    try:
        if not _table_exists(conn, "meta"):
            return None
        row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return str(row[0]) if row and row[0] is not None else None
    except Exception:
        return None
    finally:
        conn.close()


def read_calendar(db_path: Path | str) -> list[str] | None:
    raw = read_meta_value(db_path, "trade_calendar")
    if not raw:
        return None
    try:
        cal = json.loads(raw)
        if isinstance(cal, list) and cal:
            return sorted({str(x) for x in cal if str(x).strip()})
    except Exception:
        return None
    return None


def latest_trade_date(db_path: Path | str) -> str | None:
    """读取 SQLite 中 daily_bars 的最新交易日；文件缺失 / 表不存在 / 损坏时返回 None。"""
    conn = _open_ro(db_path)
    if conn is None:
        return None
    try:
        if _table_exists(conn, "daily_bars"):
            row = conn.execute("SELECT MAX(trade_date) FROM daily_bars").fetchone()
            if row and row[0]:
                return str(row[0])
        if _table_exists(conn, "meta"):
            row = conn.execute("SELECT value FROM meta WHERE key='latest_trade_date'").fetchone()
            if row and row[0]:
                return str(row[0])
        return None
    except Exception:
        return None
    finally:
        conn.close()


def db_coverage(db_path: Path | str, day: str | None = None) -> dict:
    """计算数据库最新交易日（或指定日）的覆盖率与是否完整。"""
    latest = latest_trade_date(db_path)
    target = day or latest
    state: dict = {
        "date": target,
        "latest": latest,
        "stock_total": 0,
        "stock_with_bar": 0,
        "stock_ratio": None,
        "etf_total": 0,
        "etf_with_bar": 0,
        "etf_ratio": None,
        "complete": False,
        "legacy": False,
    }
    if not target:
        return state
    conn = _open_ro(db_path)
    if conn is None:
        return state
    try:
        has_bars = _table_exists(conn, "daily_bars")
        has_sec = _table_exists(conn, "securities")
        if not has_bars:
            return state
        if not has_sec:
            # 极简/旧库（只有 daily_bars）：无法判断覆盖率，沿用「最新日期存在即完整」旧口径
            state.update(complete=(latest == target), legacy=True)
            return state
        totals = {
            str(r["sec_type"]): int(r["n"])
            for r in conn.execute(
                "SELECT sec_type, COUNT(*) AS n FROM securities WHERE in_pool=1 GROUP BY sec_type"
            )
        }
        withs = {
            str(r["sec_type"]): int(r["n"])
            for r in conn.execute(
                "SELECT s.sec_type AS sec_type, COUNT(DISTINCT b.code) AS n FROM daily_bars b "
                "JOIN securities s ON s.code=b.code WHERE b.trade_date=? AND s.in_pool=1 GROUP BY s.sec_type",
                (target,),
            )
        }
        stock_total = int(totals.get("stock", 0))
        etf_total = int(totals.get("etf", 0))
        stock_with = int(withs.get("stock", 0))
        etf_with = int(withs.get("etf", 0))
        if stock_total == 0 and etf_total == 0:
            state.update(complete=(latest == target), legacy=True)
            return state
        stock_ratio = round(stock_with / stock_total, 4) if stock_total else None
        etf_ratio = round(etf_with / etf_total, 4) if etf_total else None
        complete = bool(stock_ratio is not None and stock_ratio >= MIN_DAILY_COVERAGE)
        if etf_total > 0:
            complete = bool(complete and etf_ratio is not None and etf_ratio >= MIN_DAILY_COVERAGE)
        state.update(
            stock_total=stock_total,
            stock_with_bar=stock_with,
            stock_ratio=stock_ratio,
            etf_total=etf_total,
            etf_with_bar=etf_with,
            etf_ratio=etf_ratio,
            complete=complete,
        )
        return state
    except Exception:
        return state
    finally:
        conn.close()


def read_marker(marker: Path | str) -> dict | None:
    """读取刷新标记；兼容旧版纯日期文本与新版 JSON。"""
    try:
        text = Path(marker).read_text(encoding="utf-8").strip()
    except Exception:
        return None
    if not text:
        return None
    if text.startswith("{"):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict) and obj.get("trade_date"):
                return obj
        except Exception:
            return None
        return None
    return {"trade_date": text.splitlines()[0].strip(), "complete": None}


def last_refresh_date(marker: Path | str) -> str | None:
    m = read_marker(marker)
    if not m:
        return None
    td = m.get("trade_date")
    return str(td) if td else None


def mark_refresh(
    marker: Path | str = DEFAULT_MARKER,
    now: _dt.datetime | None = None,
    *,
    trade_date: str | None = None,
    coverage: float | None = None,
    complete: bool = True,
) -> str:
    """写入数据交易日 + 完整性的 JSON 标记（不是执行日北京日期）。"""
    td = str(trade_date) if trade_date else beijing_today(now)
    payload: dict = {
        "trade_date": td,
        "complete": bool(complete),
        "marked_at": beijing_now(now).isoformat(timespec="seconds"),
    }
    if coverage is not None:
        payload["coverage"] = coverage
    p = Path(marker)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    return td


def mark_from_db(
    marker: Path | str = DEFAULT_MARKER,
    db_path: Path | str = DEFAULT_DB,
    now: _dt.datetime | None = None,
) -> str:
    """从数据库 coverage_report 读取本次实际发布的交易日与覆盖率并写标记。"""
    report: dict = {}
    raw = read_meta_value(db_path, "coverage_report")
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                report = parsed
        except Exception:
            report = {}
    gate = report.get("coverage_gate") if isinstance(report.get("coverage_gate"), dict) else {}
    eff = gate.get("effective") if isinstance(gate.get("effective"), dict) else {}
    td = report.get("latest_trade_date") or read_meta_value(db_path, "latest_trade_date") or latest_trade_date(db_path)
    complete = True
    if eff:
        complete = bool(eff.get("complete", True))
    elif td:
        state = db_coverage(db_path, td)
        if state.get("latest") == td and not state.get("legacy"):
            complete = bool(state.get("complete"))
    ratio = eff.get("ratio") if eff else None
    if ratio is None and td:
        ratio = db_coverage(db_path, td).get("ratio")
    return mark_refresh(marker, now, trade_date=td, coverage=ratio, complete=complete)


def expected_trade_date(now: _dt.datetime | None = None, calendar: list[str] | None = None) -> str:
    """当前应已收盘并可用的最新交易日（北京时间口径）。

    - 交易日 15:30 前 → 上一交易日（今日尚不能算完成）；
    - 交易日 15:30 后 → 今日；
    - 周末 / 交易日历中的节假日 → 日历中 <= 今天的最近交易日；
    - 无可用交易日历（缺失或已过期）→ 按工作日推算（宁可多跑，不误跳过）。
    """
    bj = beijing_now(now)
    today = bj.date()
    today_s = today.isoformat()
    cal = sorted({str(x) for x in (calendar or []) if str(x).strip()}) if calendar else []
    if cal and today_s <= cal[-1]:
        if today_s in cal:
            if bj.time() < DATA_READY_TIME:
                prev = [d for d in cal if d < today_s]
                return prev[-1] if prev else today_s
            return today_s
        prev = [d for d in cal if d <= today_s]
        if prev:
            return prev[-1]
    d = today
    if d.weekday() < 5 and bj.time() >= DATA_READY_TIME:
        return d.isoformat()
    d = d - _dt.timedelta(days=1)
    while d.weekday() >= 5:
        d -= _dt.timedelta(days=1)
    return d.isoformat()


def _pct(ratio) -> str:
    return "—" if ratio is None else f"{float(ratio) * 100:.1f}%"


def _env_truthy(value: str | None) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def should_skip(
    today: str | _dt.datetime | None = None,
    *,
    db_path: Path | str = DEFAULT_DB,
    marker: Path | str = DEFAULT_MARKER,
    event_name: str = "",
    respect_gate: bool = False,
    now: _dt.datetime | None = None,
    calendar: list[str] | None = None,
) -> tuple[bool, str]:
    """是否跳过本次刷新。返回 (skip, 原因说明)。

    `today` 可传「应已完成的交易日 YYYY-MM-DD」（显式指定），或传 datetime（按其北京
    时间推导应完成交易日），或 None（取当前北京时间 + 库内交易日历推导）。
    跳过条件：数据库最新日 == 期望交易日，且该日股票/ETF 覆盖率均达标。
    workflow_dispatch 默认强制刷新；respect_gate=True（外部定时器传入）时按定时任务判定。
    """
    if str(event_name or "").strip() == "workflow_dispatch" and not respect_gate:
        return False, "manual dispatch"
    if isinstance(today, _dt.datetime):
        now = today
        expected = expected_trade_date(now, calendar if calendar is not None else read_calendar(db_path))
    elif today is None:
        now = now or _dt.datetime.now(_dt.timezone.utc)
        expected = expected_trade_date(now, calendar if calendar is not None else read_calendar(db_path))
    else:
        expected = str(today)
    state = db_coverage(db_path, expected)
    mk = read_marker(marker)
    mk_date = mk.get("trade_date") if mk else None
    coverage_text = (
        f"stock {state['stock_with_bar']}/{state['stock_total']} ({_pct(state['stock_ratio'])}), "
        f"etf {state['etf_with_bar']}/{state['etf_total']} ({_pct(state['etf_ratio'])})"
    )
    if state.get("latest") != expected:
        return (
            False,
            f"expected={expected}, daily_bars={state.get('latest') or '-'}, marker={mk_date or '-'} (not refreshed yet)",
        )
    if not state.get("complete"):
        return (
            False,
            f"expected={expected}, daily_bars={state.get('latest')}, coverage incomplete ({coverage_text}), marker={mk_date or '-'}",
        )
    return (
        True,
        f"expected={expected} already complete (daily_bars={state.get('latest')}, coverage {coverage_text}, marker={mk_date or '-'})",
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="refresh freshness gate for GitHub Actions")
    ap.add_argument("--mark", action="store_true", help="写入数据交易日+覆盖率标记后退出")
    ap.add_argument("--db", default=str(DEFAULT_DB), help="SQLite 路径")
    ap.add_argument("--marker", default=str(DEFAULT_MARKER), help="刷新标记文件路径")
    args = ap.parse_args(argv)

    if args.mark:
        td = mark_from_db(Path(args.marker), Path(args.db))
        print(f"marked {td}")
        return 0

    expected = expected_trade_date(beijing_now(), read_calendar(Path(args.db)))
    skip, why = should_skip(
        expected,
        db_path=Path(args.db),
        marker=Path(args.marker),
        event_name=os.environ.get("GITHUB_EVENT_NAME", ""),
        respect_gate=_env_truthy(os.environ.get("QUANTLAB_RESPECT_GATE")),
    )
    print(f"skip={'true' if skip else 'false'}")
    print(f"# {why}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
