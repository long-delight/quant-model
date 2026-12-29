"""行情数据更新流水线：列表/快照 -> 过滤 -> 日线 -> 完整性闸门 -> SQLite -> 覆盖报告。"""
from __future__ import annotations

import json
import os
import sqlite3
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
from ..timeutil import now_str, today_bj
from . import providers, store, universe

Progress = Callable[[str], None]

# 数据完整性闸门：交易日当日股票 / ETF 覆盖率均需达到阈值，才作为完整交易日发布。
MIN_DAILY_COVERAGE = float(os.environ.get("QUANTLAB_MIN_DAILY_COVERAGE", "0.90"))
COVERAGE_RETRIES = int(os.environ.get("QUANTLAB_COVERAGE_RETRIES", "2"))
COVERAGE_RETRY_DELAY = float(os.environ.get("QUANTLAB_COVERAGE_RETRY_DELAY", "25"))
# 覆盖缺口过大时直接回退上一完整交易日，不做无意义的整市场重试（避免把刷新拖超时）。
MAX_COVERAGE_RETRY_CODES = int(os.environ.get("QUANTLAB_MAX_COVERAGE_RETRY_CODES", "300"))


def _noop(msg: str) -> None:
    return None


def _pct(ratio: float | None) -> str:
    return "—" if ratio is None else f"{ratio * 100:.1f}%"


def _pool_totals(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute(
        "SELECT sec_type, COUNT(*) AS n FROM securities WHERE in_pool=1 GROUP BY sec_type"
    ).fetchall()
    return {str(r["sec_type"]): int(r["n"]) for r in rows}


def _covered_codes(conn: sqlite3.Connection, trade_date: str, sec_type: str) -> set[str]:
    rows = conn.execute(
        "SELECT DISTINCT b.code FROM daily_bars b JOIN securities s ON s.code=b.code "
        "WHERE b.trade_date=? AND s.in_pool=1 AND s.sec_type=?",
        (trade_date, sec_type),
    ).fetchall()
    return {str(r["code"]) for r in rows}


def coverage_stats(
    conn: sqlite3.Connection,
    trade_date: str,
    *,
    min_ratio: float = MIN_DAILY_COVERAGE,
    check_etf: bool = True,
    extra_codes: set[str] | None = None,
    extra_types: dict[str, str] | None = None,
) -> dict:
    """计算指定交易日的入池证券覆盖率（含尚未落库的 pending 代码）。"""
    totals = _pool_totals(conn)
    stock_total = int(totals.get("stock", 0))
    etf_total = int(totals.get("etf", 0))
    covered = {"stock": _covered_codes(conn, trade_date, "stock"), "etf": _covered_codes(conn, trade_date, "etf")}
    if extra_codes:
        for code in extra_codes:
            typ = (extra_types or {}).get(code, "stock")
            if typ in covered:
                covered[typ].add(code)
    stock_with = len(covered["stock"])
    etf_with = len(covered["etf"]) if check_etf else 0
    stock_ratio = round(stock_with / stock_total, 4) if stock_total else None
    etf_ratio = round(etf_with / etf_total, 4) if etf_total else None
    total = stock_total + (etf_total if check_etf else 0)
    with_bar = stock_with + (etf_with if check_etf else 0)
    ratio = round(with_bar / total, 4) if total else None
    complete = bool(stock_total > 0 and stock_ratio is not None and stock_ratio >= min_ratio)
    if check_etf and etf_total > 0:
        complete = bool(complete and etf_ratio is not None and etf_ratio >= min_ratio)
    return {
        "trade_date": trade_date,
        "stock_total": stock_total,
        "stock_with_bar": stock_with,
        "stock_ratio": stock_ratio,
        "etf_total": etf_total,
        "etf_with_bar": etf_with,
        "etf_ratio": etf_ratio,
        "total": total,
        "with_bar": with_bar,
        "ratio": ratio,
        "min_required": min_ratio,
        "complete": complete,
    }


def _latest_complete_date(
    conn: sqlite3.Connection,
    before_date: str,
    *,
    min_ratio: float,
    check_etf: bool,
    max_lookback: int = 30,
) -> tuple[str | None, dict | None]:
    dates = [
        str(r["trade_date"])
        for r in conn.execute(
            "SELECT DISTINCT trade_date FROM daily_bars WHERE trade_date < ? "
            "ORDER BY trade_date DESC LIMIT ?",
            (before_date, max_lookback),
        )
    ]
    for d in dates:
        cov = coverage_stats(conn, d, min_ratio=min_ratio, check_etf=check_etf)
        if cov["complete"]:
            return d, cov
    return None, None


def _purge_incomplete_day(conn: sqlite3.Connection, day: str) -> None:
    """丢弃不完整交易日的残行与派生结果，避免回退上一完整交易日时被残行污染。"""
    for tbl in ("daily_bars", "scores", "factor_values", "concept_daily", "concept_members"):
        try:
            conn.execute(f"DELETE FROM {tbl} WHERE trade_date=?", (day,))
        except sqlite3.OperationalError:
            pass
    conn.execute(
        "DELETE FROM meta WHERE key IN "
        "('concept_summary','concept_trade_date','concept_error','concept_deep_report')"
    )
    conn.execute("DELETE FROM meta WHERE key='scoring_trade_date' AND value=?", (day,))
    conn.commit()


def latest_calendar_date(calendar: list[str], today: date | None = None) -> str:
    today = today or today_bj()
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
    min_coverage: float | None = None,
    coverage_retries: int | None = None,
    coverage_retry_delay: float | None = None,
    progress: Progress = _noop,
) -> dict:
    """更新 A 股 + ETF 池的日线数据。

    - 支持中断后续跑：已有最新日线的标的跳过，缺失/落后标的按需拉取。
    - full=True 时对池内标的重新拉取完整区间（用于复权修正）。
    - 数据完整性闸门：当日股票 / ETF 覆盖率均达到 min_coverage 才作为交易日发布；
      不足时丢弃当日残行与派生结果，回退到上一完整交易日，并在报告中标注当日覆盖率。
    """
    started = time.time()
    min_cov = MIN_DAILY_COVERAGE if min_coverage is None else float(min_coverage)
    max_retries = COVERAGE_RETRIES if coverage_retries is None else max(0, int(coverage_retries))
    retry_delay = COVERAGE_RETRY_DELAY if coverage_retry_delay is None else max(0.0, float(coverage_retry_delay))
    conn = store.connect(db_path)
    store.init_db(conn)

    progress("[1/6] 获取交易日历与快照 ...")
    calendar = providers.fetch_trade_calendar()
    candidate_date = latest_calendar_date(calendar, _parse_end(end_date))
    progress(f"      最新交易日（日历）: {candidate_date}，覆盖率门槛 {min_cov:.0%}")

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
    existing_before = {code: str(info["last_date"]) for code, info in existing.items()}
    sec_type_by_code = {t["code"]: t["sec_type"] for t in targets}
    # 自动回补：本地库最早日期晚于目标起始日时，说明历史样本不足（例如 v0.3 的库只从 2022-09 开始），
    # 本次对全部标的按目标起始日重拉一次；之后日常增量不再触发。
    min_row = conn.execute("SELECT MIN(trade_date) AS d FROM daily_bars").fetchone()
    db_min = min_row["d"] if min_row and min_row["d"] else None
    backfill_note = None
    # 仅在旧库起点明显晚于目标起始日（>30 个自然日）时才全量回补；
    # 目标起始日 2017-01-01 的实际首个交易日是 2017-01-03（仅 2 天差），此前会被误判为
    # “历史不足”导致每次刷新都全量重拉 5893 只、耗时 ~20 分钟。
    backfill_cutoff = (date.fromisoformat(start_date) + timedelta(days=30)).isoformat()
    if not full and not limit_stocks and not limit_etfs and db_min and db_min > backfill_cutoff:
        full = True
        backfill_note = f"本地库起始 {db_min} 晚于目标 {start_date}（超过 30 天），自动全量回补历史"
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
            if last_date >= candidate_date:
                skipped += 1
                continue
            last_d = date.fromisoformat(last_date)
            fetch_start = max(
                date.fromisoformat(start_date),
                last_d - timedelta(days=INCREMENTAL_LOOKBACK_DAYS),
            ).isoformat()
        tasks.append((sec, fetch_start, candidate_date))

    progress(
        f"[2/6] 待拉取 {len(tasks)} 只（跳过已最新 {skipped} 只；并发 {workers}），区间 {start_date} ~ {candidate_date} ..."
    )

    failures: list[dict] = []
    flush_buf: list[tuple] = []
    pending_latest: dict[str, tuple] = {}
    done = 0
    fetched_ok = 0

    def _absorb(code: str, bars: list[tuple]) -> None:
        """当日候选 bar 暂存到 pending（待覆盖率判定后再决定落库或丢弃），更早历史直接落库。"""
        for b in bars:
            row = (code, *b)
            if b[0] == candidate_date:
                pending_latest[code] = row
            else:
                flush_buf.append(row)

    def _flush_old() -> None:
        nonlocal flush_buf
        if flush_buf:
            store.upsert_bars(conn, flush_buf)
            flush_buf = []

    def _work(sec: dict, fetch_start: str) -> tuple[str, list[tuple], str | None]:
        try:
            bars = providers.fetch_tencent_daily(sec["symbol"], fetch_start, candidate_date)
            return sec["code"], bars, None
        except Exception as exc:  # noqa: BLE001
            return sec["code"], [], f"{type(exc).__name__}: {exc}"

    if tasks:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            future_map = {pool.submit(_work, sec, fs): (sec, fs) for sec, fs, _ in tasks}
            for fut in as_completed(future_map):
                sec, fs = future_map[fut]
                code, bars, err = fut.result()
                done += 1
                if err:
                    failures.append({"code": code, "symbol": sec["symbol"], "name": sec.get("name"), "error": err[:240]})
                elif bars:
                    fetched_ok += 1
                    _absorb(code, bars)
                else:
                    failures.append({"code": code, "symbol": sec["symbol"], "name": sec.get("name"), "error": "无返回数据"})
                if len(flush_buf) >= 60000:
                    _flush_old()
                if done % 200 == 0 or done == len(tasks):
                    progress(
                        f"      进度 {done}/{len(tasks)} 成功 {fetched_ok} 失败 {len(failures)} "
                        f"({time.time() - started:.0f}s)"
                    )
        _flush_old()

    def _eval_candidate() -> tuple[dict, list[dict]]:
        cov = coverage_stats(
            conn,
            candidate_date,
            min_ratio=min_cov,
            check_etf=with_etf,
            extra_codes=set(pending_latest),
            extra_types=sec_type_by_code,
        )
        covered = (
            _covered_codes(conn, candidate_date, "stock")
            | _covered_codes(conn, candidate_date, "etf")
            | set(pending_latest)
        )
        missing = [sec for sec in targets if sec["code"] not in covered]
        return cov, missing

    cov_candidate, missing_targets = _eval_candidate()
    retries_used = 0
    while (not cov_candidate["complete"]) and retries_used < max_retries and missing_targets:
        if len(missing_targets) > MAX_COVERAGE_RETRY_CODES:
            progress(
                f"      [覆盖率] {candidate_date} 股票 {cov_candidate['stock_with_bar']}/{cov_candidate['stock_total']}"
                f"（{_pct(cov_candidate['stock_ratio'])}）不足 {min_cov:.0%}，缺口 {len(missing_targets)} 只过大，"
                "跳过重试并回退上一完整交易日"
            )
            break
        retries_used += 1
        progress(
            f"      [覆盖率] {candidate_date} 股票 {cov_candidate['stock_with_bar']}/{cov_candidate['stock_total']}"
            f"（{_pct(cov_candidate['stock_ratio'])}）不足 {min_cov:.0%}，"
            f"{retry_delay:.0f}s 后重试缺口 {len(missing_targets)} 只（第 {retries_used}/{max_retries} 轮）..."
        )
        if retry_delay > 0:
            time.sleep(retry_delay)
        retry_tasks: list[tuple[dict, str]] = []
        for sec in missing_targets:
            last = existing_before.get(sec["code"])
            if last is None or full:
                fs = start_date
            else:
                last_d = date.fromisoformat(last)
                fs = max(
                    date.fromisoformat(start_date),
                    last_d - timedelta(days=INCREMENTAL_LOOKBACK_DAYS),
                ).isoformat()
            retry_tasks.append((sec, fs))
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            fmap = {pool.submit(_work, sec, fs): sec for sec, fs in retry_tasks}
            for fut in as_completed(fmap):
                sec = fmap[fut]
                code, bars, err = fut.result()
                if err or not bars:
                    continue
                fetched_ok += 1
                _absorb(code, bars)
        _flush_old()
        cov_candidate, missing_targets = _eval_candidate()

    # 完整性判定：完整 -> 写入当日；不足 -> 丢弃当日残行并回退上一完整交易日
    observed_bad = None
    if cov_candidate["complete"]:
        if pending_latest:
            store.upsert_bars(conn, list(pending_latest.values()))
        effective_date = candidate_date
        data_incomplete = False
    else:
        data_incomplete = True
        observed_bad = dict(cov_candidate)
        progress(
            f"      [覆盖率] {candidate_date} 数据不完整：股票 {cov_candidate['stock_with_bar']}/{cov_candidate['stock_total']}"
            f"（{_pct(cov_candidate['stock_ratio'])}）、ETF {cov_candidate['etf_with_bar']}/{cov_candidate['etf_total']}"
            f"（{_pct(cov_candidate['etf_ratio'])}），门槛 {min_cov:.0%}；丢弃当日残行并回退上一完整交易日 ..."
        )
        _purge_incomplete_day(conn, candidate_date)
        effective_date, eff_cov = _latest_complete_date(
            conn, candidate_date, min_ratio=min_cov, check_etf=with_etf
        )
        if not effective_date or eff_cov is None:
            raise RuntimeError(
                f"交易日 {candidate_date} 行情覆盖率不足（股票 {cov_candidate['stock_with_bar']}/{cov_candidate['stock_total']}，"
                f"ETF {cov_candidate['etf_with_bar']}/{cov_candidate['etf_total']}），且找不到上一完整交易日，已中止发布"
            )
        progress(
            f"      [覆盖率] 回退到上一完整交易日 {effective_date}（股票 {eff_cov['stock_with_bar']}/{eff_cov['stock_total']}，"
            f"ETF {eff_cov['etf_with_bar']}/{eff_cov['etf_total']}）"
        )

    progress("[3/6] 刷新证券统计字段 ...")
    store.refresh_security_stats(conn)
    effective_coverage = coverage_stats(conn, effective_date, min_ratio=min_cov, check_etf=with_etf)
    coverage_gate = {
        "status": "incomplete_fallback" if data_incomplete else "complete",
        "calendar_trade_date": candidate_date,
        "effective_trade_date": effective_date,
        "complete": not data_incomplete,
        "data_incomplete": data_incomplete,
        "min_required": min_cov,
        "retries_used": retries_used,
        "effective": effective_coverage,
        "pending": observed_bad,
        "checked_at": now_str(),
    }

    concept_report: dict = {"skipped": True}
    if with_concepts:
        if data_incomplete:
            concept_report = {
                "skipped": "data_incomplete",
                "trade_date": candidate_date,
                "reason": (
                    f"当日行情覆盖率不足（股票 {observed_bad['stock_with_bar']}/{observed_bad['stock_total']}，"
                    f"ETF {observed_bad['etf_with_bar']}/{observed_bad['etf_total']}），"
                    f"已回退 {effective_date} 发布，跳过概念刷新"
                ),
                "updated_at": now_str(),
            }
            progress(f"[4/6] 行情数据不完整（回退 {effective_date}），跳过概念板块刷新")
        else:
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
                and prev.get("trade_date") == effective_date
                and not prev.get("error")
                and int(prev.get("board_count") or 0) > 0
            ):
                concept_report = dict(prev)
                concept_report["skipped"] = "same_trade_date"
                progress(f"[4/6] 概念板块 {effective_date} 已更新，跳过重拉（需强制刷新用 --force-concepts）")
            else:
                progress("[4/6] 拉取概念板块（同花顺主源 / 东财降级）...")
                try:
                    from .. import concepts  # 局部导入，避免 data 子包反向依赖

                    concept_report = concepts.refresh_concepts(conn, effective_date, progress=progress)
                except Exception as exc:  # noqa: BLE001
                    concept_report = {
                        "trade_date": effective_date,
                        "error": f"{type(exc).__name__}: {exc}",
                        "updated_at": now_str(),
                    }
                    store.set_meta(conn, "concept_error", concept_report)
                    progress(f"[警告] 概念板块抓取失败：{str(exc)[:160]}（不影响行情与打分，页面将标注板块不可用）")

    benchmark_report: dict = {"skipped": True}
    if with_benchmark:
        progress("[5/6] 更新回测基准（沪深300 sh000300）...")
        try:
            bench_rows = providers.fetch_tencent_index_daily("sh000300", start_date, effective_date)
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
        "SELECT COUNT(DISTINCT code) AS n FROM daily_bars WHERE trade_date=?", (effective_date,)
    ).fetchone()["n"]
    ready = conn.execute(
        "SELECT COUNT(*) AS n FROM securities WHERE in_pool=1 AND listed_bars>=? AND latest_trade_date=?",
        (60, effective_date),
    ).fetchone()["n"]
    listed_dist = conn.execute(
        "SELECT MIN(listed_bars) AS mn, MAX(listed_bars) AS mx, AVG(listed_bars) AS avg FROM securities WHERE in_pool=1"
    ).fetchone()

    report = {
        "updated_at": now_str(),
        "latest_trade_date": effective_date,
        "calendar_trade_date": candidate_date,
        "data_incomplete": data_incomplete,
        "pending_trade_date": candidate_date if data_incomplete else None,
        "coverage_gate": coverage_gate,
        "coverage": effective_coverage,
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
            "数据完整性闸门：当日股票与 ETF 覆盖率均需达到门槛（默认 90%）才作为完整交易日发布；不足时丢弃当日残行并回退上一完整交易日，报告中保留当日覆盖率与回退信息。",
            "停牌/无当日数据的标的不会进入当日打分，但保留在库中。",
            "概念板块：资金流/涨跌幅排名/轮动强度按当日快照入库；同花顺不可用时自动降级东财（无20日数据，轮动以10日代理）。",
            "尚未接入：龙虎榜、融资余额、财务、分钟线等（相关因子列在规划中）。",
        ],
    }
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "coverage_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    store.set_meta(conn, "latest_trade_date", effective_date)
    store.set_meta(conn, "last_update", report["updated_at"])
    store.set_meta(conn, "coverage_report", report)
    store.set_meta(conn, "sources", report["sources"])
    store.set_meta(conn, "trade_calendar", json.dumps(calendar, ensure_ascii=False))
    conn.commit()
    conn.close()

    cov_text = (
        f"股票覆盖 {effective_coverage['stock_with_bar']}/{effective_coverage['stock_total']}"
        f"（{_pct(effective_coverage['stock_ratio'])}），"
        f"ETF {effective_coverage['etf_with_bar']}/{effective_coverage['etf_total']}"
        f"（{_pct(effective_coverage['etf_ratio'])}）"
    )
    pending_text = ""
    if data_incomplete and observed_bad:
        pending_text = (
            f"；日历交易日 {candidate_date} 数据未齐（股票 {observed_bad['stock_with_bar']}/{observed_bad['stock_total']}"
            f" {_pct(observed_bad['stock_ratio'])}），已回退"
        )
    progress(
        f"[完成] 交易日 {effective_date}，{cov_text}{pending_text}；日线 {report['bar_rows']} 行 / {report['bar_dates']} 个交易日，"
        f"可打分 {report['ready_for_scoring']} 只，失败 {report['failed_count']} 只，耗时 {report['elapsed_sec']}s"
    )
    return report


def _parse_end(end_date: str | None) -> date:
    if not end_date:
        return today_bj()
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
