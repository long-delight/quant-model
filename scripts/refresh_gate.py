#!/usr/bin/env python3
"""刷新前置「新鲜度闸门」：供 GitHub Actions 判断本次定时刷新是否可跳过。

用法：
    python scripts/refresh_gate.py           # 打印 skip=true/false（供 >> "$GITHUB_OUTPUT"）
    python scripts/refresh_gate.py --mark    # 刷新成功后写入 data/.last_refresh（北京时间日期）

判定（任一成立即 skip=true）：
1. data/.last_refresh 记录的日期 == 今天（北京时间）——今日已成功刷新过；
2. data/quant.db 的 daily_bars 最新交易日 == 今天（北京时间）——今日行情已入库。

例外：手动触发（环境变量 GITHUB_EVENT_NAME=workflow_dispatch）永不跳过。
任何异常 / 文件缺失一律 skip=false（宁可多跑一次，不可漏更）。

背景：GitHub Actions 的 schedule 是尽力而为（best-effort）：只从默认分支读取；
高负载时可能延迟数分钟到数小时，偶发被丢弃。因此工作流配了主 / 备两个定时点
（北京时间周一至周五 18:30 与 20:20）：主定时未触发或失败时备用定时补跑；
若主定时已成功，备用定时被本闸门直接跳过（不重跑 refresh，也不重复 deploy）。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import os
import sqlite3
import sys
from pathlib import Path

BJ_TZ = _dt.timezone(_dt.timedelta(hours=8), "Asia/Shanghai")
ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "quant.db"
DEFAULT_MARKER = ROOT / "data" / ".last_refresh"


def beijing_today(now: _dt.datetime | None = None) -> str:
    """返回北京时间的 YYYY-MM-DD（中国无夏令时，固定 UTC+8）。"""
    if now is None:
        now = _dt.datetime.now(_dt.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=_dt.timezone.utc)
    return now.astimezone(BJ_TZ).strftime("%Y-%m-%d")


def latest_trade_date(db_path: Path) -> str | None:
    """读取 SQLite 中 daily_bars 的最新交易日；文件缺失 / 表不存在 / 损坏时返回 None。"""
    try:
        p = Path(db_path)
        if not p.is_file():
            return None
        uri = "file:" + str(p.resolve()).replace("\\", "/") + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5)
        try:
            row = conn.execute("SELECT MAX(trade_date) FROM daily_bars").fetchone()
        finally:
            conn.close()
        return str(row[0]) if row and row[0] else None
    except Exception:
        return None


def last_refresh_date(marker: Path) -> str | None:
    try:
        text = Path(marker).read_text(encoding="utf-8").strip()
        return text or None
    except Exception:
        return None


def should_skip(
    today: str,
    *,
    db_path: Path = DEFAULT_DB,
    marker: Path = DEFAULT_MARKER,
    event_name: str = "",
) -> tuple[bool, str]:
    """是否跳过本次刷新。返回 (skip, 原因说明)。"""
    if str(event_name or "").strip() == "workflow_dispatch":
        return False, "manual dispatch"
    m = last_refresh_date(marker)
    if m == today:
        return True, f"already refreshed today (last_refresh={today})"
    d = latest_trade_date(db_path)
    if d == today:
        return True, f"today's bars already in db (daily_bars={today})"
    return False, f"last_refresh={m or '-'}, daily_bars={d or '-'}, today={today}"


def mark_refresh(marker: Path = DEFAULT_MARKER, now: _dt.datetime | None = None) -> str:
    day = beijing_today(now)
    p = Path(marker)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(day, encoding="utf-8")
    return day


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="refresh freshness gate for GitHub Actions")
    ap.add_argument("--mark", action="store_true", help="写入今日（北京时间）刷新标记后退出")
    ap.add_argument("--db", default=str(DEFAULT_DB), help="SQLite 路径")
    ap.add_argument("--marker", default=str(DEFAULT_MARKER), help="刷新标记文件路径")
    args = ap.parse_args(argv)

    if args.mark:
        day = mark_refresh(Path(args.marker))
        print(f"marked {day}")
        return 0

    skip, why = should_skip(
        beijing_today(),
        db_path=Path(args.db),
        marker=Path(args.marker),
        event_name=os.environ.get("GITHUB_EVENT_NAME", ""),
    )
    print(f"skip={'true' if skip else 'false'}")
    print(f"# {why}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
