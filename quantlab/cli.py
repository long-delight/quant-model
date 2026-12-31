"""命令行入口：python -m quantlab <command>。"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from . import __version__
from .config import DB_PATH, HISTORY_START, ROOT, WEB_DIR, WEIGHTS_PATH, load_weights
from .data import store
from .data.pipeline import load_coverage_report, update_market_data
from .factors import get_factors
from .scoring import run_scoring
from .timeutil import now_str, today_bj
from .web_build import build_web


def _p(msg: str) -> None:
    print(msg, flush=True)


def cmd_init_weights(args: argparse.Namespace) -> int:
    if WEIGHTS_PATH.exists() and not args.force:
        _p(f"权重文件已存在：{WEIGHTS_PATH}（使用 --force 覆盖）")
        return 0
    factors = get_factors()
    payload = {
        "_comment": "因子权重（首版等权起步）。weight=0 可暂时关闭某因子；新增因子默认权重 1.0。修改后重新运行 python -m quantlab score && python -m quantlab build-web。",
        "updated_at": now_str(),
        "factors": {f.key: 1.0 for f in factors},
    }
    WEIGHTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    WEIGHTS_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    _p(f"已写入 {WEIGHTS_PATH}（{len(factors)} 个因子，等权=1.0）")
    return 0


def cmd_update(args: argparse.Namespace) -> int:
    report = update_market_data(
        DB_PATH,
        start_date=args.start,
        end_date=args.end,
        full=args.full,
        limit_stocks=args.limit_stocks,
        limit_etfs=args.limit_etfs,
        workers=args.workers,
        with_etf=not args.no_etf,
        with_concepts=not getattr(args, "no_concepts", False),
        force_concepts=getattr(args, "force_concepts", False),
        with_benchmark=not getattr(args, "no_benchmark", False),
        progress=_p,
    )
    if report.get("failed_count"):
        _p(f"[提示] {report['failed_count']} 只标的拉取失败，重跑 update 会自动重试。")
    return 0


def cmd_concepts(args: argparse.Namespace) -> int:
    from .concepts import refresh_concepts

    conn = store.connect(DB_PATH)
    try:
        store.init_db(conn)
        summary = refresh_concepts(conn, trade_date=args.trade_date, progress=_p)
        _p(json.dumps(summary, ensure_ascii=False))
    finally:
        conn.close()
    return 0


def cmd_concept_deep(args: argparse.Namespace) -> int:
    """抓取重点概念成分并生成概念深度报告（归属/轮动序列/梯队/老龙）。"""
    from .concept_members import build_concept_deep, refresh_concept_members

    conn = store.connect(DB_PATH)
    try:
        store.init_db(conn)
        summary = refresh_concept_members(
            conn,
            trade_date=getattr(args, "trade_date", None),
            max_boards=int(getattr(args, "max_boards", 12)),
            pages=int(getattr(args, "pages", 2)),
            progress=_p,
        )
        _p(json.dumps({k: v for k, v in summary.items() if k != "errors"}, ensure_ascii=False))
        report = build_concept_deep(conn, trade_date=getattr(args, "trade_date", None))
        _p(
            f"概念深度报告：成分 {report['coverage']['member_rows']} 行 / "
            f"{report['coverage']['unique_codes']} 只，板块梯队 {len(report['ladders'].get('boards', []))} 个，"
            f"轮动快照 {report['rotation_history']['n_dates']} 日"
        )
    finally:
        conn.close()
    return 0


def cmd_board_members(args: argparse.Namespace) -> int:
    """分批抓取/刷新板块完整成分（东财同名概念），供 Tab2 板块展开全部个股使用。"""
    from .board_members import refresh_board_members

    conn = store.connect(DB_PATH)
    try:
        store.init_db(conn)
        summary = refresh_board_members(
            conn,
            trade_date=getattr(args, "trade_date", None),
            force=bool(getattr(args, "force", False)),
            max_boards=getattr(args, "max_boards", None),
            progress=_p,
        )
        _p(
            json.dumps(
                {k: v for k, v in summary.items() if k not in ("unmatched_boards", "pending_sample", "failed")},
                ensure_ascii=False,
            )
        )
    finally:
        conn.close()
    return 0


def cmd_news(args: argparse.Namespace) -> int:
    """抓取公开新闻/公告（带发布日期）并入库，供页面 AI 分析引用；单源失败不影响其他源。"""
    from .news import refresh_news

    conn = store.connect(DB_PATH)
    try:
        summary = refresh_news(conn, per_source=int(getattr(args, "per_source", None) or 40), progress=_p)
        _p(
            "新闻/公告: "
            + "，".join(
                f"{s['name']} {s['status']}({s['count']})" + (f"[{s.get('error_kind')}]" if s.get("error_kind") else "")
                for s in summary.get("sources", [])
            )
            + f"；库内 {summary.get('total_items', 0)} 条，最近新闻日 {summary.get('latest_news_date')}，"
            f"{'有可用缓存' if summary.get('available') else '暂无数据'}"
            + ("，部分来源失败（已保留旧数据）" if summary.get("degraded") else "")
        )
    finally:
        conn.close()
    return 0


def cmd_import_csv(args: argparse.Namespace) -> int:
    """导入外部 CSV 数据（资金流/龙虎榜/融资/财务/概念历史）到 imported_data 表。"""
    from .imports import DATASET_SPECS, import_rows, parse_import_csv

    dataset = args.dataset
    if dataset not in DATASET_SPECS:
        _p(f"未知数据集: {dataset}；可选: {', '.join(DATASET_SPECS)}")
        return 2
    field_map = {}
    for item in args.map or []:
        if "=" not in item:
            _p(f"--map 格式应为 字段=CSV列名，收到: {item}")
            return 2
        k, v = item.split("=", 1)
        field_map[k.strip()] = v.strip()

    files: list = []
    if args.file:
        files.extend(args.file)
    if args.dir:
        d = Path(args.dir)
        if d.exists():
            files.extend(sorted(p for p in d.glob("*.csv")))
    if not files:
        _p("请通过 --file 或 --dir 指定要导入的 CSV 文件")
        return 2

    conn = store.connect(DB_PATH)
    try:
        store.init_db(conn)
        total = 0
        for fp in files:
            path = Path(fp)
            if not path.exists():
                _p(f"[跳过] 文件不存在: {path}")
                continue
            text = path.read_text(encoding="utf-8-sig", errors="replace")
            try:
                parsed = parse_import_csv(DATASET_SPECS[dataset], text, field_map or None)
            except ValueError as e:
                _p(f"[失败] {path.name}: {e}")
                continue
            if args.dry_run:
                _p(
                    f"[dry-run] {path.name}: 校验通过 {parsed['stats']['imported']} 行"
                    f"（CSV {parsed['stats']['csv_rows']} 行，缺代码 {parsed['stats']['skipped_code']}，"
                    f"缺日期 {parsed['stats']['skipped_date']}，缺必需列值 {parsed['stats']['skipped_required']}）；"
                    f"列映射: {parsed['mapping']}"
                )
                if parsed["errors"]:
                    _p("  警告: " + "; ".join(parsed["errors"][:5]))
                total += parsed["stats"]["imported"]
                continue
            n = import_rows(conn, dataset, parsed["rows"])
            total += n
            _p(f"[导入] {path.name}: {n} 行入库（数据集 {dataset}）")
            if parsed["errors"]:
                _p("  警告: " + "; ".join(parsed["errors"][:5]))
        st = store.get_meta(conn, "import_status")
        _p(f"完成：共 {total} 行（{'dry-run 未入库' if args.dry_run else '已入库'}）")
        return 0
    finally:
        conn.close()


def cmd_autodata(args: argparse.Namespace) -> int:
    """按 config/data_rules.json 规则自动抓取外部数据（资金流/龙虎榜/融资/财务/概念历史）。"""
    from .autodata import load_rules, run_autodata

    conn = store.connect(DB_PATH)
    try:
        rules = load_rules()
        _p(f"外部数据自动抓取（规则 {rules.get('version')}，策略 {rules.get('policy', {}).get('degrade', 'keep_old')}）")
        meta = run_autodata(conn, only=list(args.only) if args.only else None, progress=_p)
        for name, res in meta.get("datasets", {}).items():
            if res.get("status") == "error":
                _p(f"  {name}: 失败（保留旧数据）{res.get('error')}")
            else:
                extra = {k: v for k, v in res.items() if k not in ("status",)}
                _p(f"  {name}: {res.get('status')} {extra}")
        _p(f"摘要已写入 meta.autodata_summary（{meta.get('updated_at')}）")
    finally:
        conn.close()
    return 0


def cmd_import_status(args: argparse.Namespace) -> int:
    """查看导入数据集覆盖状态。"""
    from .imports import import_status

    conn = store.connect(DB_PATH)
    try:
        st = import_status(conn)
        for name, s in st.items():
            _p(
                f"{name}（{s['label']}）: {s['rows']} 行, 日期 {s['date_min'] or '-'} ~ {s['date_max'] or '-'}"
                f"；因子 {','.join(s['factors']) or '-'}"
            )
            for f in s["fields"]:
                _p(f"  - {f['key']} ({f['label']}): {f['rows']} 行{' [必需]' if f['required'] else ''}")
        _p(json.dumps({k: {kk: vv for kk, vv in v.items() if kk != "sources"} for k, v in st.items()}, ensure_ascii=False, default=str))
    finally:
        conn.close()
    return 0


def cmd_score(args: argparse.Namespace) -> int:
    conn = store.connect(DB_PATH)
    try:
        summary = run_scoring(conn, progress=_p)
        _p(json.dumps({k: summary[k] for k in ("trade_date", "scored_count", "pool_counts", "elapsed_sec")}, ensure_ascii=False))
    finally:
        conn.close()
    return 0


def cmd_benchmark(args: argparse.Namespace) -> int:
    """仅抓取回测基准（沪深300）日线，不重拉个股行情。"""
    from .data import providers

    conn = store.connect(DB_PATH)
    try:
        store.init_db(conn)
        end_date = args.end or store.max_bar_date(conn) or today_bj().isoformat()
        rows = providers.fetch_tencent_index_daily("sh000300", args.start, end_date)
        n = store.upsert_benchmark(conn, "sh000300", rows)
        summary = {
            "symbol": "sh000300",
            "name": "沪深300",
            "rows": n,
            "start": rows[0][0] if rows else None,
            "last_date": rows[-1][0] if rows else None,
            "last_close": rows[-1][1] if rows else None,
            "source": "Tencent index kline (sh000300)",
        }
        store.set_meta(conn, "benchmark_summary", summary)
        conn.commit()
        _p(json.dumps(summary, ensure_ascii=False))
    finally:
        conn.close()
    return 0


def cmd_backtest(args: argparse.Namespace) -> int:
    from .backtest import BacktestConfig, run_backtest

    conn = store.connect(DB_PATH)
    try:
        store.init_db(conn)
        cfg = BacktestConfig(
            top_k=int(getattr(args, "top_k", 5)),
            rebalance_days=int(getattr(args, "rebalance", 20)),
            start_date=getattr(args, "backtest_start", None),
        )
        report = run_backtest(conn, cfg, progress=_p)
    finally:
        conn.close()
    _p(
        json.dumps(
            {
                "start": report["data"]["backtest_start"],
                "end": report["data"]["backtest_end"],
                "split_date": report["data"]["split_date"],
                "summary": report["summary"]["full"],
                "sample_out": report["summary"]["out_of_sample"],
                "elapsed_sec": report["elapsed_sec"],
            },
            ensure_ascii=False,
        )
    )
    return 0


def cmd_factor_v2(args: argparse.Namespace) -> int:
    from .factor_v2_eval import run_v2_evaluation

    conn = store.connect(DB_PATH)
    try:
        store.init_db(conn)
        report = run_v2_evaluation(conn, progress=_p)
    finally:
        conn.close()
    _p(
        json.dumps(
            {
                "result": report["verdict"]["result"],
                "label": report["verdict"]["label"],
                "checks": report["verdict"]["checks"],
                "v1_default_excess": report["comparison"]["default"]["v1"]["full"]["excess_annualized_return"],
                "v2_default_excess": report["comparison"]["default"]["v2"]["full"]["excess_annualized_return"],
                "v1_phase_full_mean": report["comparison"]["phase"]["v1"]["full"].get("mean"),
                "v2_phase_full_mean": report["comparison"]["phase"]["v2"]["full"].get("mean"),
            },
            ensure_ascii=False,
        )
    )
    return 0


def cmd_signals(args: argparse.Namespace) -> int:
    from .signals import run_signals, signal_summary

    conn = store.connect(DB_PATH)
    try:
        store.init_db(conn)
        report = run_signals(conn, progress=_p)
    finally:
        conn.close()
    _p(json.dumps(signal_summary(report), ensure_ascii=False))
    return 0


def cmd_paper_universe(args: argparse.Namespace) -> int:
    from .paper import generate_universe

    conn = store.connect(DB_PATH)
    try:
        store.init_db(conn)
        info = generate_universe(conn, from_signals=not getattr(args, "ranking", False))
        _p(f"模拟标的池已写入 {info['path']}：{info['count']} 只（来源：{info['source']}）")
        _p("接着运行：python -m quantlab build-web 重新生成页面数据")
    finally:
        conn.close()
    return 0


def cmd_build_web(args: argparse.Namespace) -> int:
    conn = store.connect(DB_PATH)
    try:
        info = build_web(conn)
    finally:
        conn.close()
    _p(
        f"静态数据已生成：{info['bundle']}（{info['bundle_bytes']/1024:.0f} KB），"
        f"交易日 {info['trade_date']}，标的 {info['stocks']} 只，明细 {info['details']} 只。"
    )
    if info.get("board_members"):
        _p(
            f"板块成分数据：{info['board_members']}（{info['board_members_bytes']/1024:.0f} KB），"
            f"{info.get('board_boards', 0)} 个板块 / {info.get('board_stocks', 0)} 只成分股。"
        )
    _p(f"双击打开：{WEB_DIR / 'index.html'}")
    return 0


def cmd_refresh(args: argparse.Namespace) -> int:
    if not args.skip_fetch:
        cmd_update(args)
    if not getattr(args, "skip_autodata", False):
        # 外部数据自动抓取（规则见 config/data_rules.json）：按交易日增量，单数据集失败
        # 保留旧缓存（keep_old），依赖数据集的因子按有效覆盖自动降级；放在打分前执行
        try:
            cmd_autodata(args)
        except Exception as exc:  # noqa: BLE001 - 抓取失败不阻断刷新与页面生成
            _p(f"[警告] 外部数据自动抓取异常（继续刷新，沿用已有缓存）：{type(exc).__name__}: {str(exc)[:120]}")
    report = load_coverage_report()
    incomplete = bool((report.get("coverage_gate") or {}).get("data_incomplete"))
    if not getattr(args, "skip_concept_deep", False):
        if incomplete:
            _p(
                f"[跳过] 概念深度：日历交易日 {report.get('calendar_trade_date')} 行情数据不完整，"
                f"本次回退 {report.get('latest_trade_date')} 发布，保留原概念深度报告"
            )
        else:
            cmd_concept_deep(args)
    if not args.skip_score:
        # 刷新后旧回测结果对应的交易日可能已变化；本次若跳过回测，仍保留旧报告供页面查看
        cmd_score(args)
    if not getattr(args, "skip_backtest", False):
        cmd_backtest(args)
        if not getattr(args, "skip_v2", False):
            cmd_factor_v2(args)
    if not getattr(args, "skip_signals", False):
        cmd_signals(args)
    if not getattr(args, "skip_board_members", False):
        # 板块成分基于「已发布交易日」的概念快照（latest_trade_date）：即使日历日行情未齐而回退上一完整交易日，
        # 该交易日的 concept_daily 已存在，仍可正常抓取/续抓（不再因 data_incomplete 跳过，避免首次永远抓不到）
        cmd_board_members(args)
    if not getattr(args, "skip_news", False):
        # 公开新闻/公告（带发布日期）：多源独立抓取，单源失败保留旧缓存，供页面 AI 分析引用
        try:
            cmd_news(args)
        except Exception as exc:  # noqa: BLE001 - 新闻失败不阻断刷新与页面生成
            _p(f"[警告] 新闻/公告抓取异常（继续生成页面，沿用已有缓存）：{type(exc).__name__}: {str(exc)[:120]}")
    if not args.skip_web:
        cmd_build_web(args)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    _p(f"quantlab {__version__} | 数据文件 {DB_PATH}")
    if not DB_PATH.exists():
        _p("数据库不存在，请先运行：python -m quantlab refresh")
        return 0
    report = load_coverage_report()
    if report:
        gate = report.get("coverage_gate") or {}
        cov = gate.get("effective") or {}
        _p(
            "行情覆盖: "
            f"最新交易日 {report.get('latest_trade_date')}，日线 {report.get('bar_rows', 0)} 行 / "
            f"{report.get('bar_dates', 0)} 个交易日，可打分 {report.get('ready_for_scoring', 0)} 只，"
            f"拉取失败 {report.get('failed_count', 0)} 只"
        )
        if cov:
            _p(
                "股票覆盖率: "
                f"股票 {cov.get('stock_with_bar')}/{cov.get('stock_total')}"
                f"（{float(cov.get('stock_ratio') or 0) * 100:.1f}%），ETF "
                f"{cov.get('etf_with_bar')}/{cov.get('etf_total')}"
                f"（{float(cov.get('etf_ratio') or 0) * 100:.1f}%），"
                f"门槛 {float(cov.get('min_required') or 0) * 100:.0f}%，"
                f"{'当日数据完整' if gate.get('complete') else '当日数据未齐，已回退 ' + str(report.get('latest_trade_date'))}"
            )
    conn = store.connect(DB_PATH)
    try:
        summary_raw = store.get_meta(conn, "scoring_summary")
        if summary_raw:
            s = json.loads(summary_raw)
            _p(
                f"最新打分: 交易日 {s.get('trade_date')}，标的 {s.get('scored_count')} 只，"
                f"因子 {s.get('factor_count')} 个，耗时 {s.get('elapsed_sec')}s，分池 {s.get('pool_counts')}"
            )
        else:
            _p("尚未打分，请运行：python -m quantlab score")
        concept_raw = store.get_meta(conn, "concept_summary")
        if concept_raw:
            cs = json.loads(concept_raw)
            _p(
                f"概念板块: 交易日 {cs.get('trade_date')}，{cs.get('board_count')} 个"
                f"（主题 {cs.get('theme_count')} / 风格情绪 {cs.get('special_count')}），"
                f"来源={cs.get('source')}，20日={'可用' if cs.get('ret20_available') else '10日代理'}，"
                f"更新 {cs.get('updated_at')}"
            )
        else:
            _p("概念板块: 尚未抓取，请运行：python -m quantlab concepts 或 refresh")
        deep_raw = store.get_meta(conn, "concept_deep_report")
        if deep_raw:
            dr = json.loads(deep_raw)
            cv = dr.get("coverage", {})
            _p(
                f"概念深度: 重点概念 {cv.get('grabbed_boards', 0)}/{cv.get('focus_boards', 0)} 个，"
                f"成分 {cv.get('member_rows', 0)} 行 / {cv.get('unique_codes', 0)} 只，"
                f"梯队 {len(dr.get('ladders', {}).get('boards', []))} 个板块，"
                f"轮动快照 {dr.get('rotation_history', {}).get('n_dates', 0)} 日，"
                f"更新 {cv.get('updated_at')}"
            )
        else:
            _p("概念深度: 尚未生成，请运行：python -m quantlab concept-deep")
        bm_raw = store.get_meta(conn, "board_members_summary")
        if bm_raw:
            try:
                bms = json.loads(bm_raw)
            except Exception:  # noqa: BLE001
                bms = {}
            _p(
                f"板块成分: {bms.get('boards_with_members', 0)}/{bms.get('boards_total', 0)} 个板块有完整成分"
                f"（{bms.get('rows_total', 0)} 行 / {bms.get('unique_codes', 0)} 只；"
                f"匹配东财 {bms.get('mapped_boards', 0)} 个、未匹配 {bms.get('unmatched_count', 0)} 个、"
                f"待补抓 {bms.get('pending_boards', 0)} 个），来源=东财同名概念，更新 {bms.get('updated_at')}"
            )
        else:
            _p("板块成分: 尚未抓取，请运行：python -m quantlab board-members（或 refresh 自动分批补齐）")
        news_raw = store.get_meta(conn, "news_summary")
        if news_raw:
            try:
                ns = json.loads(news_raw)
            except Exception:  # noqa: BLE001
                ns = {}
            srcs = "，".join(
                f"{s.get('name')} {s.get('status')}({s.get('count', 0)})"
                + (f"[{s.get('error_kind')}]" if s.get("error_kind") else "")
                for s in (ns.get("sources") or [])
            )
            _p(
                f"新闻/公告: 库内 {ns.get('total_items', 0)} 条，最近新闻日 {ns.get('latest_news_date')}；"
                f"{srcs or '无来源记录'}；更新 {ns.get('updated_at')}"
                + ("（部分来源失败，沿用旧缓存）" if ns.get("degraded") else "")
            )
        else:
            _p("新闻/公告: 尚未抓取，请运行：python -m quantlab news（或 refresh 自动抓取）")
        proto_path = ROOT / "config" / "ai_protocol.json"
        if proto_path.exists():
            try:
                proto = json.loads(proto_path.read_text(encoding="utf-8"))
                _p(f"AI 协议: {proto.get('id')} v{proto.get('version')}（{proto_path}）")
            except Exception:  # noqa: BLE001
                pass
        bt_raw = store.get_meta(conn, "backtest_summary")
        if bt_raw:
            b = json.loads(bt_raw)
            _p(
                f"回测: {b.get('backtest_start')} ~ {b.get('data_end')}（样本外起点 {b.get('split_date')}），"
                f"主板等权年化 {float(b.get('main_equal_ann') or 0)*100:.1f}% / 超额 "
                f"{float(b.get('main_equal_excess') or 0)*100:.1f}% / 最大回撤 {float(b.get('main_equal_mdd') or 0)*100:.1f}%，"
                f"生成于 {b.get('generated_at')}"
            )
        else:
            _p("回测: 尚未运行，请运行：python -m quantlab backtest 或 refresh")
        v2_raw = store.get_meta(conn, "factor_v2_summary")
        if v2_raw:
            v2s = json.loads(v2_raw)
            _p(
                f"v2因子定义: {v2s.get('label')}（默认路径超额 v1 {float(v2s.get('v1_full_excess') or 0)*100:+.2f}% → "
                f"v2 {float(v2s.get('v2_full_excess') or 0)*100:+.2f}%；全区间相位均值 v1 "
                f"{float(v2s.get('v1_phase_full_mean') or 0)*100:+.2f}% → v2 {float(v2s.get('v2_phase_full_mean') or 0)*100:+.2f}%）"
            )
        else:
            _p("v2因子定义: 尚未验证，请运行：python -m quantlab factor-v2")
        from .paper import load_paper_config, load_paper_universe

        pcfg = load_paper_config(); puni = load_paper_universe()
        _p(
            f"模拟盘: 标的池 {puni.get('count', 0)} 只（{puni.get('source') or '配置'}），"
            f"初始资金 ¥{float(pcfg.get('initial_capital', 50000)):,.0f}，"
            f"市价单按最新收盘模拟/限价单次日撮合，账户状态保存在浏览器本地"
        )
        sig_raw = store.get_meta(conn, "signal_summary")
        if sig_raw:
            ss = json.loads(sig_raw)
            _p(
                f"买卖点: 交易日 {ss.get('trade_date')}，扫描 {ss.get('scanned_stocks')} 只，"
                f"观察池 {ss.get('watchlist_count')} 只，最新信号分布 {ss.get('label_counts')}，"
                f"买点5日历史命中率 {float(ss.get('buy_5d_hit') or 0)*100:.1f}%（后段 "
                f"{float(ss.get('buy_oos_5d_hit') or 0)*100:.1f}%），更新 {ss.get('generated_at')}"
            )
        else:
            _p("买卖点: 尚未运行，请运行：python -m quantlab signals")
    finally:
        conn.close()
    try:
        from .ai import is_available, load_config, mask_secret

        acfg = load_config()
        if is_available(acfg):
            _p(
                f"AI 模块: 已配置（provider={acfg.provider}，model={acfg.model}，密钥 {mask_secret(acfg.api_key)}，"
                f"来源 {acfg.key_source}；仅本地 CLI 入口，不参与打分/页面/回测/定时任务）"
            )
        else:
            _p("AI 模块: 未配置密钥（仅预留统一调用入口，不参与打分/页面/回测/定时任务；配置见 docs/AI_MODULE.md）")
    except Exception as exc:  # noqa: BLE001
        _p(f"AI 模块: 配置有误（{type(exc).__name__}；详见 docs/AI_MODULE.md）")
    weights = load_weights()
    _p(f"权重文件: {WEIGHTS_PATH}（{len(weights)} 个因子）")
    return 0


def _load_ai_payload(args: argparse.Namespace):
    """从 --input / --input-json 读取 AI 任务输入（JSON）。"""
    inline = getattr(args, "input_json", None)
    if inline:
        return json.loads(inline)
    path = getattr(args, "input", None)
    if path == "-":
        return json.loads(sys.stdin.read() or "{}")
    if path:
        p = Path(path)
        return json.loads(p.read_text(encoding="utf-8-sig"))
    return {}


def _ai_exit_code(exc) -> int:
    return {"config_error": 2, "auth_error": 3, "rate_limit": 4, "task_error": 5}.get(getattr(exc, "code", ""), 1)


def cmd_ai_status(args: argparse.Namespace) -> int:
    """查看 AI 接入模块配置状态（只显示掩码；不发请求；不输出完整密钥）。"""
    from .ai import AIConfigError, load_config, status_summary

    try:
        cfg = load_config()
    except AIConfigError as exc:
        _p(f"AI 配置错误：{exc}")
        return 2
    _p(json.dumps(status_summary(cfg), ensure_ascii=False, indent=2))
    return 0


def cmd_ai_run(args: argparse.Namespace) -> int:
    """通过统一入口运行一个 AI 任务。--dry-run 只打印请求摘要（不发请求、不需要密钥）。"""
    from .ai import AIError, AIClient, list_tasks, load_config, prepare_task, run_task

    if getattr(args, "list_tasks", False):
        _p(json.dumps(list_tasks(), ensure_ascii=False, indent=2))
        return 0
    if not getattr(args, "task", None):
        _p("请指定 --task（或使用 --list-tasks 查看可用任务）")
        return 2
    try:
        payload = _load_ai_payload(args)
    except Exception as exc:  # noqa: BLE001
        _p(f"输入解析失败：{type(exc).__name__}: {exc}")
        return 2
    try:
        cfg = load_config()
        task, req = prepare_task(args.task, payload, config=cfg)
    except AIError as exc:
        _p(f"[AI 错误 {exc.code}] {exc}")
        return _ai_exit_code(exc)
    except Exception as exc:  # noqa: BLE001
        _p(f"任务准备失败：{type(exc).__name__}: {exc}")
        return 2
    if getattr(args, "dry_run", False):
        sys_msg = req.messages[0].content if req.messages else ""
        user_msg = req.messages[-1].content if req.messages else ""
        _p(
            json.dumps(
                {
                    "dry_run": True,
                    "task": task.name,
                    "task_version": task.version,
                    "provider": cfg.provider,
                    "model": req.model or cfg.model,
                    "json_mode": req.json_mode,
                    "temperature": req.temperature,
                    "max_tokens": req.max_tokens,
                    "system_chars": len(sys_msg),
                    "user_chars": len(user_msg),
                    "system_preview": sys_msg[:160] + ("…" if len(sys_msg) > 160 else ""),
                    "user_preview": user_msg[:400] + ("…" if len(user_msg) > 400 else ""),
                    "api_key": cfg.masked_key(),
                    "note": "dry-run 未发起网络请求；预览不含密钥。",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    try:
        resp = run_task(args.task, payload, client=AIClient(cfg))
    except AIError as exc:
        _p(f"[AI 错误 {exc.code}] {exc}")
        return _ai_exit_code(exc)
    if getattr(args, "json", False):
        _p(json.dumps(resp.to_dict(), ensure_ascii=False, indent=2))
        return 0
    if resp.parsed is not None:
        _p(json.dumps(resp.parsed, ensure_ascii=False, indent=2))
    else:
        _p(resp.text)
    _p(
        f"\n[用量] task={resp.task} provider={resp.provider} model={resp.model} attempts={resp.attempts} "
        f"latency={resp.latency_ms}ms tokens={resp.usage.total_tokens} cost_est={resp.usage.cost_estimate}"
    )
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import http.server
    import socketserver

    directory = str(WEB_DIR)
    handler = lambda *a, **k: http.server.SimpleHTTPRequestHandler(*a, directory=directory, **k)  # noqa: E731
    with socketserver.TCPServer((args.host, args.port), handler) as httpd:
        _p(f"本地预览: http://127.0.0.1:{args.port}  (Ctrl+C 退出)")
        if args.host == "0.0.0.0":
            _p("已监听 0.0.0.0：同一 Wi-Fi 下的手机可用电脑局域网 IP + 端口访问（注意防火墙）。")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            _p("已退出")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="quantlab", description="个人 A 股量化工作台 CLI（首版）")
    parser.add_argument("--version", action="version", version=f"quantlab {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init-weights", help="生成默认因子权重文件（等权）")
    p.add_argument("--force", action="store_true", help="覆盖已有权重文件")
    p.set_defaults(func=cmd_init_weights)

    def add_update_args(p: argparse.ArgumentParser, allow_skip: bool = False):
        p.add_argument("--start", default=HISTORY_START, help=f"历史起始日期（默认 {HISTORY_START}，含因子预热）")
        p.add_argument("--end", default=None, help="截止日期（默认今天/最新交易日）")
        p.add_argument("--full", action="store_true", help="重新拉取完整区间（复权修正时用）")
        p.add_argument("--limit-stocks", type=int, default=0, help="仅拉取前 N 只股票（联调/试跑；0=全部）")
        p.add_argument("--limit-etfs", type=int, default=0, help="仅拉取前 N 只 ETF（0=全部）")
        p.add_argument("--workers", type=int, default=6, help="并发线程数（默认 6，礼貌请求）")
        p.add_argument("--no-etf", action="store_true", help="跳过 ETF 列表与行情")
        p.add_argument("--no-concepts", action="store_true", help="跳过概念板块抓取")
        p.add_argument("--force-concepts", action="store_true", help="同一交易日已抓过概念板块时仍强制重拉")
        p.add_argument("--no-benchmark", action="store_true", help="跳过沪深300回测基准更新")
        if allow_skip:
            p.add_argument("--skip-fetch", action="store_true", help="跳过行情拉取，直接用本地库打分/生成页面")
            p.add_argument("--skip-score", action="store_true", help="跳过打分")
            p.add_argument("--skip-backtest", action="store_true", help="跳过滚动回测（保留上一份回测报告）")
            p.add_argument("--skip-v2", action="store_true", help="跳过 v2 因子定义验证（保留上一份 v2 对照）")
            p.add_argument("--skip-signals", action="store_true", help="跳过个股 K 线与买卖点扫描（保留上一份结果）")
            p.add_argument("--skip-concept-deep", action="store_true", help="跳过重点概念成分抓取与深度报告（保留上一份结果）")
            p.add_argument("--skip-board-members", action="store_true", help="跳过板块完整成分抓取（保留已有缓存，页面仍用缓存导出）")
            p.add_argument("--skip-news", action="store_true", help="跳过公开新闻/公告抓取（保留已有缓存，页面仍用缓存导出）")
            p.add_argument("--skip-autodata", action="store_true", help="跳过外部数据自动抓取（资金流/龙虎榜/融资/财务/概念历史）")
            p.add_argument("--skip-web", action="store_true", help="跳过静态数据生成")

    p = sub.add_parser("update", help="仅更新行情数据（支持中断续跑）")
    add_update_args(p)
    p.set_defaults(func=cmd_update)

    p = sub.add_parser("import-csv", help="导入外部 CSV 数据（资金流/龙虎榜/融资/财务/概念历史）供因子使用")
    p.add_argument("--dataset", required=True, help="数据集: moneyflow / lhb / margin / finance / concept_history")
    p.add_argument("--file", action="append", help="CSV 文件路径（可重复）")
    p.add_argument("--dir", help="扫描目录下全部 *.csv")
    p.add_argument("--map", action="append", help="字段=CSV列名 映射（可重复，覆盖内置别名）")
    p.add_argument("--dry-run", action="store_true", help="只校验不入库")
    p.set_defaults(func=cmd_import_csv)

    p = sub.add_parser("import-status", help="查看导入数据集覆盖状态")
    p.set_defaults(func=cmd_import_status)

    p = sub.add_parser("autodata", help="按规则自动抓取外部数据（资金流/龙虎榜/融资/财务/概念历史）")
    p.add_argument("--only", action="append", help="仅抓取指定数据集（可重复：moneyflow/lhb/margin/finance/concept_history）")
    p.set_defaults(func=cmd_autodata)

    p = sub.add_parser("score", help="仅运行多因子打分")
    p.set_defaults(func=cmd_score)

    p = sub.add_parser("concepts", help="仅更新概念板块（资金流/涨跌幅排名/轮动强度）")
    p.add_argument("--trade-date", default=None, help="指定交易日（默认取本地最新交易日）")
    p.set_defaults(func=cmd_concepts)

    p = sub.add_parser("benchmark", help="仅更新回测基准（沪深300指数日线）")
    p.add_argument("--start", default=HISTORY_START, help=f"起始日期（默认 {HISTORY_START}）")
    p.add_argument("--end", default=None, help="截止日期（默认库内最新交易日）")
    p.set_defaults(func=cmd_benchmark)

    p = sub.add_parser("backtest", help="运行严谨滚动回测与历史胜率")
    p.add_argument("--top-k", type=int, default=5, help="各池等权持有前 K 名（默认 5）")
    p.add_argument("--rebalance", type=int, default=20, help="调仓间隔（交易日，默认 20）")
    p.add_argument("--backtest-start", default=None, help="回测起始日期（默认预热后第一个锚点）")
    p.set_defaults(func=cmd_backtest)

    p = sub.add_parser("factor-v2", help="运行因子定义 v2 的独立验证（不覆盖 v1 基线）")
    p.set_defaults(func=cmd_factor_v2)

    p = sub.add_parser("signals", help="运行个股 K 线与多指标加权买卖点扫描（含历史胜率）")
    p.set_defaults(func=cmd_signals)

    p = sub.add_parser("concept-deep", help="抓取重点概念成分并生成归属/轮动序列/梯队/老龙报告")
    p.add_argument("--trade-date", default=None, help="指定交易日（默认取本地最新交易日）")
    p.add_argument("--max-boards", type=int, default=12, help="重点概念数量上限（默认 12）")
    p.add_argument("--pages", type=int, default=2, help="每个概念抓取的详情页页数（默认 2 页 = 20 只）")
    p.set_defaults(func=cmd_concept_deep)

    p = sub.add_parser("board-members", help="抓取/刷新板块完整成分股（东财同名概念，供板块展开全部个股）")
    p.add_argument("--trade-date", default=None, help="指定交易日（默认取本地最新交易日）")
    p.add_argument("--force", action="store_true", help="忽略 TTL 缓存，强制重抓（仍受 --max-boards 限制）")
    p.add_argument("--max-boards", type=int, default=None, help="本次最多抓取的板块数（默认 0=不限制，单次抓取时间上限 300 秒）")
    p.set_defaults(func=cmd_board_members)

    p = sub.add_parser("news", help="抓取公开新闻/公告（同花顺/新浪财经/巨潮，带发布日期），供页面 AI 分析引用")
    p.add_argument("--per-source", type=int, default=40, help="每个来源抓取条数上限（默认 40，最大 50）")
    p.set_defaults(func=cmd_news)

    p = sub.add_parser("paper-universe", help="生成/重置离线模拟盘标的池配置（默认取信号观察池）")
    p.add_argument("--ranking", action="store_true", help="改为按最新打分前列生成（主板50/创业板15/ETF10）")
    p.set_defaults(func=cmd_paper_universe)

    p = sub.add_parser("ai-status", help="查看 AI 接入模块配置状态（只显示密钥掩码，不发请求）")
    p.set_defaults(func=cmd_ai_status)

    p = sub.add_parser("ai-run", help="通过统一入口运行一个 AI 分析任务（--dry-run 不发请求；真实调用需本地配置密钥）")
    p.add_argument("--task", default=None, help="任务名（内置：daily_review / factor_proposal / factor_explain / freeform；输出按 AI 协议校验）")
    p.add_argument("--list-tasks", action="store_true", help="列出已注册任务")
    p.add_argument("--input", default=None, help="输入 JSON 文件路径；- 表示从标准输入读取")
    p.add_argument("--input-json", default=None, help="直接以内联 JSON 字符串作为输入")
    p.add_argument("--dry-run", action="store_true", help="只打印将发送的请求摘要，不发起网络请求（不需要密钥）")
    p.add_argument("--json", action="store_true", help="以 JSON 输出完整响应（含 parsed/usage/attempts）")
    p.set_defaults(func=cmd_ai_run)

    p = sub.add_parser("build-web", help="仅生成静态站点数据 bundle.js")
    p.set_defaults(func=cmd_build_web)

    p = sub.add_parser("refresh", help="一键：更新行情 -> 多因子打分 -> 生成静态站点数据")
    add_update_args(p, allow_skip=True)
    p.add_argument("--force-board-members", action="store_true", help="忽略板块成分 TTL 缓存强制重抓")
    p.add_argument("--max-board-members", type=int, default=None, help="本次最多抓取的板块成分数（默认不限，单次抓取时间上限 300 秒）")
    p.set_defaults(func=cmd_refresh)

    p = sub.add_parser("status", help="查看数据覆盖与打分状态")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("serve", help="本地 HTTP 预览 web/（手机同 Wi-Fi 可访问）")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.set_defaults(func=cmd_serve)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
