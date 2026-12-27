"""行情数据更新流水线：列表/快照 -> 过滤 -> 日线 -> SQLite -> 覆盖报告。"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable

import pandas as pd

from ..config import (
    DATA_DIR,
    DB_PATH,
    HISTORY_START,
    INCREMENTAL_LOOKBACK_DAYS,
)
from . import providers, store, universe

Progress = Callable[[str], None]


def _noop(msg: str) -> None:
    return None


def latest_calendar_date(calendar: list[str], today: date | None = None) -> str:
    today = today or date.today()
    today_s = today.isoformat()
    eligible = [d for d in calendar if d <= today_s]
    if not eligible:
        raise RuntimeError("交易日历中没有可用日期")
    return eligible[-1]


def update_market_data(
    db_path: Path | str = DB_PATH,
    start_date: str = HISTORY_START,
    end_date: str | None = None,
    *,
    full: bool = False,
    limit_stocks: int = 0,
    limit_etfs: int = 0,
    workers: int = 6,
    with_etf: bool = True,
    progress: Progress = _noop,
) -> dict:
    """更新 A 股 + ETF 池的日线数据。

    - 支持中断后续跑：已有最新日线的标的跳过，缺失/落后标的按需拉取。
    - full=True 时对池内标的重新拉取完整区间（用于复权修正）。
    """
    started = time.time()
    conn = store.connect(db_path)
    store.init_db(conn)

    progress("[1/5] 获取交易日历与快照 ...")
    calendar = providers.fetch_trade_calendar()
    trade_date = latest_calendar_date(calendar, _parse_end(end_date))
    progress(f"      最新交易日: {trade_date}")

    stock_spot = providers.fetch_stock_list()
    stock_records, stock_stats = universe.build_stock_records(stock_spot)
    store.upsert_securities(conn, stock_records)
    progress(
        f"      股票快照 {stock_stats['total']} 只 -> 入池 主板 {stock_stats['main']} / 创业板 {stock_stats['chinext']}"
        f"（剔除 科创 {stock_stats['star_excluded']} / 北交所 {stock_stats['bj_excluded']} / ST等 {stock_stats['st_excluded']}）"
    )

    etf_stats: dict = {}
    if with_etf:
        etf_spot = providers.fetch_etf_spot_sina()
        etf_records, etf_stats = universe.build_etf_records(etf_spot)
        store.upsert_securities(conn, etf_records)
        progress(
            f"      ETF 列表 {etf_stats['total']} 只 -> 入池 {etf_stats['in_pool']} "
            f"（宽基 {etf_stats['broad']} / 行业主题 {etf_stats['industry_theme']} / 跨境 {etf_stats['cross_border']}；剔除 {etf_stats['excluded']}）"
        )

    # 目标池
    targets = [
        dict(r)
        for r in conn.execute(
            "SELECT code, symbol, board, sec_type, etf_category FROM securities "
            "WHERE in_pool=1 ORDER BY CASE board WHEN 'main' THEN 0 WHEN 'chinext' THEN 1 ELSE 2 END, code"
        )
    ]
    if limit_stocks and limit_stocks > 0:
        targets = [t for t in targets if t["sec_type"] == "etf"] + [
            t for t in targets if t["sec_type"] == "stock"
        ][:limit_stocks]
    if limit_etfs and limit_etfs > 0:
        etfs_t = [t for t in targets if t["sec_type"] == "etf"][:limit_etfs]
        targets = [t for t in targets if t["sec_type"] != "etf"] + etfs_t

    existing = store.existing_codes(conn)
    tasks: list[tuple[dict, str, str]] = []
    skipped = 0
    for sec in targets:
        code = sec["code"]
        info = existing.get(code)
        if info is None or full:
            fetch_start = start_date
        else:
            last_date = str(info["last_date"])
            if last_date >= trade_date:
                skipped += 1
                continue
            last_d = date.fromisoformat(last_date)
            fetch_start = max(
                date.fromisoformat(start_date),
                last_d - timedelta(days=INCREMENTAL_LOOKBACK_DAYS),
            ).isoformat()
        tasks.append((sec, fetch_start, trade_date))

    progress(
        f"[2/5] 待拉取 {len(tasks)} 只（跳过已最新 {skipped} 只；并发 {workers}），区间 {start_date} ~ {trade_date} ..."
    )

    failures: list[dict] = []
    flush_buf: list[tuple] = []
    done = 0
    fetched_ok = 0

    def _work(sec: dict, fetch_start: str) -> tuple[str, list[tuple], str | None]:
        try:
            bars = providers.fetch_tencent_daily(sec["symbol"], fetch_start, trade_date)
            return sec["code"], bars, None
        except Exception as exc:  # noqa: BLE001
            return sec["code"], [], f"{type(exc).__name__}: {exc}"

    if tasks:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            future_map = {
                pool.submit(_work, sec, fs): (sec, fs) for sec, fs, _ in tasks
            }
            for fut in as_completed(future_map):
                sec, fs = future_map[fut]
                code, bars, err = fut.result()
                done += 1
                if err:
                    failures.append({"code": code, "symbol": sec["symbol"], "name": sec.get("name"), "error": err[:240]})
                elif bars:
                    fetched_ok += 1
                    flush_buf.extend((code, *b) for b in bars)
                else:
                    failures.append({"code": code, "symbol": sec["symbol"], "name": sec.get("name"), "error": "无返回数据"})
                if len(flush_buf) >= 60000:
                    store.upsert_bars(conn, flush_buf)
                    flush_buf = []
                if done % 200 == 0 or done == len(tasks):
                    progress(
                        f"      进度 {done}/{len(tasks)} 成功 {fetched_ok} 失败 {len(failures)} "
                        f"({time.time() - started:.0f}s)"
                    )
        if flush_buf:
            store.upsert_bars(conn, flush_buf)

    progress("[3/5] 刷新证券统计字段 ...")
    store.refresh_security_stats(conn)

    # 覆盖报告
    counts = {
        r["sec_type"] + ":" + r["board"]: int(r["n"])
        for r in conn.execute(
            "SELECT sec_type, board, COUNT(*) AS n FROM securities WHERE in_pool=1 GROUP BY sec_type, board"
        )
    }
    bar_overview = conn.execute(
        "SELECT COUNT(*) AS rows, COUNT(DISTINCT trade_date) AS dates, MIN(trade_date) AS dmin, MAX(trade_date) AS dmax FROM daily_bars"
    ).fetchone()
    latest_codes = conn.execute(
        "SELECT COUNT(DISTINCT code) AS n FROM daily_bars WHERE trade_date=?", (trade_date,)
    ).fetchone()["n"]
    ready = conn.execute(
        "SELECT COUNT(*) AS n FROM securities WHERE in_pool=1 AND listed_bars>=? AND latest_trade_date=?",
        (60, trade_date),
    ).fetchone()["n"]
    listed_dist = conn.execute(
        "SELECT MIN(listed_bars) AS mn, MAX(listed_bars) AS mx, AVG(listed_bars) AS avg FROM securities WHERE in_pool=1"
    ).fetchone()

    report = {
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "latest_trade_date": trade_date,
        "requested_start": start_date,
        "bar_rows": int(bar_overview["rows"] or 0),
        "bar_dates": int(bar_overview["dates"] or 0),
        "bar_min_date": bar_overview["dmin"],
        "bar_max_date": bar_overview["dmax"],
        "codes_with_latest_bar": int(latest_codes),
        "ready_for_scoring": int(ready),
        "pool_counts": counts,
        "stock_stats": stock_stats,
        "etf_stats": etf_stats,
        "listed_bars": {
            "min": int(listed_dist["mn"] or 0),
            "max": int(listed_dist["mx"] or 0),
            "avg": round(float(listed_dist["avg"] or 0), 1),
        },
        "fetched_ok": fetched_ok,
        "skipped_up_to_date": skipped,
        "failed_count": len(failures),
        "failures_sample": failures[:40],
        "elapsed_sec": round(time.time() - started, 1),
        "sources": {
            "calendar": "Sina (AKShare calendar_trade_date_hist_sina)",
            "stock_list": "AKShare stock_info_a_code_name（备用：新浪 stock_zh_a_spot_sina）",
            "etf_list": "Sina (AKShare fund_etf_category_sina)",
            "daily_bars": "Tencent qfq kline (direct HTTP, 前复权)",
        },
        "notes": [
            "日线为前复权价格；涨跌幅由相邻前复权收盘价计算。",
            "停牌/无当日数据的标的不会进入当日打分，但保留在库中。",
            "首版未接入：概念板块、龙虎榜、资金流、融资余额、财务等因子（下阶段验证后接入）。",
        ],
    }
    (DATA_DIR / "coverage_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    store.set_meta(conn, "latest_trade_date", trade_date)
    store.set_meta(conn, "last_update", report["updated_at"])
    store.set_meta(conn, "coverage_report", report)
    store.set_meta(conn, "sources", report["sources"])
    conn.commit()
    conn.close()

    progress(
        f"[完成] 交易日 {trade_date}，日线 {report['bar_rows']} 行 / {report['bar_dates']} 个交易日，"
        f"可打分 {report['ready_for_scoring']} 只，失败 {report['failed_count']} 只，耗时 {report['elapsed_sec']}s"
    )
    return report


def _parse_end(end_date: str | None) -> date:
    if not end_date:
        return date.today()
    s = str(end_date)[:10]
    try:
        return date.fromisoformat(s)
    except ValueError:
        return datetime.strptime(s.replace("/", "-"), "%Y-%m-%d").date()


def load_coverage_report() -> dict:
    path = DATA_DIR / "coverage_report.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}
