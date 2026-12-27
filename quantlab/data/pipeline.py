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
    with_concepts: bool = True,
    force_concepts: bool = False,
    with_benchmark: bool = True,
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
    # 自动回补：本地库最早日期晚于目标起始日时，说明历史样本不足（例如 v0.3 的库只从 2022-09 开始），
    # 本次对全部标的按目标起始日重拉一次；之后日常增量不再触发。
    min_row = conn.execute("SELECT MIN(trade_date) AS d FROM daily_bars").fetchone()
    db_min = min_row["d"] if min_row and min_row["d"] else None
    backfill_note = None
    if not full and not limit_stocks and not limit_etfs and db_min and db_min > start_date:
        full = True
        backfill_note = f"本地库起始 {db_min} 晚于目标 {start_date}，自动全量回补历史"
        progress(f"      [回补] {backfill_note}")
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

    concept_report: dict = {"skipped": True}
    if with_concepts:
        prev = None
        prev_raw = store.get_meta(conn, "concept_summary")
        if prev_raw:
            try:
                prev = json.loads(prev_raw)
            except Exception:  # noqa: BLE001
                prev = None
        if (
            not force_concepts
            and prev
            and prev.get("trade_date") == trade_date
            and not prev.get("error")
            and int(prev.get("board_count") or 0) > 0
        ):
            concept_report = dict(prev)
            concept_report["skipped"] = "same_trade_date"
            progress(f"[4/5] 概念板块 {trade_date} 已更新，跳过重拉（需强制刷新用 --force-concepts）")
        else:
            progress("[4/5] 拉取概念板块（同花顺主源 / 东财降级）...")
            try:
                from .. import concepts  # 局部导入，避免 data 子包反向依赖

                concept_report = concepts.refresh_concepts(conn, trade_date, progress=progress)
            except Exception as exc:  # noqa: BLE001
                concept_report = {
                    "trade_date": trade_date,
                    "error": f"{type(exc).__name__}: {exc}",
                    "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                }
                store.set_meta(conn, "concept_error", concept_report)
                progress(f"[警告] 概念板块抓取失败：{str(exc)[:160]}（不影响行情与打分，页面将标注板块不可用）")

    benchmark_report: dict = {"skipped": True}
    if with_benchmark:
        progress("[5/6] 更新回测基准（沪深300 sh000300）...")
        try:
            bench_rows = providers.fetch_tencent_index_daily("sh000300", start_date, trade_date)
            n_bench = store.upsert_benchmark(conn, "sh000300", bench_rows)
            benchmark_report = {
                "symbol": "sh000300",
                "name": "沪深300",
                "rows": n_bench,
                "last_date": bench_rows[-1][0] if bench_rows else None,
                "source": "Tencent index kline (sh000300)",
            }
            store.set_meta(conn, "benchmark_summary", benchmark_report)
            progress(f"      沪深300基准 {n_bench} 行，最新 {benchmark_report['last_date']}")
        except Exception as exc:  # noqa: BLE001
            benchmark_report = {
                "symbol": "sh000300",
                "error": f"{type(exc).__name__}: {exc}",
            }
            store.set_meta(conn, "benchmark_error", benchmark_report)
            progress(f"[警告] 基准指数抓取失败：{str(exc)[:160]}（回测将不可用，其余功能不受影响）")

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
        "backfill_note": backfill_note,
        "failed_count": len(failures),
        "failures_sample": failures[:40],
        "concepts": concept_report,
        "benchmark": benchmark_report,
        "elapsed_sec": round(time.time() - started, 1),
        "sources": {
            "calendar": "Sina (AKShare calendar_trade_date_hist_sina)",
            "stock_list": "AKShare stock_info_a_code_name（备用：新浪 stock_zh_a_spot_sina）",
            "etf_list": "Sina (AKShare fund_etf_category_sina)",
            "daily_bars": "Tencent qfq kline (direct HTTP, 前复权)",
            "concepts": "同花顺概念资金流排行（AKShare stock_fund_flow_concept_ths，主源）；东方财富概念板块列表（push2 直连，降级源）",
            "benchmark": "Tencent index kline (sh000300 沪深300，仅作回测/胜率基准)",
        },
        "notes": [
            "日线为前复权价格；涨跌幅由相邻前复权收盘价计算。",
            "停牌/无当日数据的标的不会进入当日打分，但保留在库中。",
            "概念板块：资金流/涨跌幅排名/轮动强度按当日快照入库；同花顺不可用时自动降级东财（无20日数据，轮动以10日代理）。",
            "尚未接入：龙虎榜、融资余额、财务、分钟线等（相关因子列在规划中）。",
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
