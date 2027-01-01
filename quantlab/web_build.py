"""把 SQLite 中的最新结果导出为静态站点可直接加载的数据包。

关键点：生成 `web/data/bundle.js`（`window.QUANT_DATA = {...}`），使用 <script> 加载，
因此本地 `file://` 双击 `web/index.html` 也能正常显示，不需要起服务器。
同时输出 `web/data/latest.json` 便于排查与二次使用。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta

import pandas as pd

from . import __version__
from .config import (
    TOP_CHINEXT,
    TOP_ETF,
    TOP_MAIN,
    WEB_DATA_DIR,
)
from .data import store
from .timeutil import now_str, today_bj
from .factors.library import PLANNED_FACTORS
from .paper import build_paper_payload
from .review import build_market_review
from .scoring import resolve_weights


def _jloads(value, default):
    if value is None:
        return default
    try:
        return json.loads(value)
    except Exception:  # noqa: BLE001
        return default


def build_tuning_payload(weight_history: dict | None) -> dict:
    """合并调参台账（config/tuning_rounds.json）与 weight_history 评估结果，供页面展示调参评估表与最终执行参数。"""
    from . import tuning as T

    try:
        ledger = T.load_ledger()
    except Exception as exc:  # noqa: BLE001 - 台账不可用不影响主构建
        return {"available": False, "reason": f"读取调参台账失败：{exc}", "rounds": []}
    wh = weight_history if isinstance(weight_history, dict) else {}
    ev = wh.get("evaluation") if isinstance(wh.get("evaluation"), dict) else {}
    wh_rows = {str(r.get("key")): r for r in (ev.get("rows") or []) if isinstance(r, dict)}
    wh_versions = {str(v.get("key")): v for v in (wh.get("versions") or []) if isinstance(v, dict)}
    rounds_out = []
    for row in sorted(ledger.get("rounds") or [], key=lambda x: int(x.get("round") or 0)):
        key = str(row.get("key"))
        wrow = wh_rows.get(key) or {}
        ver = wh_versions.get(key) or {}
        metrics = row.get("metrics") or wrow.get("metrics") or ver.get("window_metrics") or None
        full = row.get("full_metrics") or (ver.get("metrics") if ver.get("metrics") else None)
        score = row.get("score") if row.get("score") is not None else wrow.get("score")
        rank = row.get("rank") if row.get("rank") is not None else wrow.get("rank")
        ai = row.get("ai") if isinstance(row.get("ai"), dict) else None
        rounds_out.append({
            "round": row.get("round"), "key": key, "label": row.get("label") or key,
            "date": row.get("date") or "", "note": row.get("note") or "",
            "source": row.get("source") or "manual", "regime": bool(row.get("regime", True)),
            "weights": row.get("weights") or {},
            "metrics": metrics, "full_metrics": full,
            "score": score, "rank": rank,
            "evaluated_at": row.get("evaluated_at") or None,
            "degraded_eval": bool(row.get("degraded_eval")),
            "eval_note": row.get("eval_note") or "",
            "ai": ai,
        })
    best_key = ledger.get("best_key") or ev.get("best_key")
    best_row = next((r for r in rounds_out if r["key"] == str(best_key)), None)
    if best_row is not None:
        for r in rounds_out:
            r["is_best"] = r["key"] == str(best_key)
    else:
        for r in rounds_out:
            r["is_best"] = False
    final = wh.get("final") if isinstance(wh.get("final"), dict) else {}
    matches_cfg = final.get("matches_config") if "matches_config" in final else None
    final_weights = {}
    try:
        final_weights = T._all_factor_weights(best_row.get("weights") or {}) if best_row else {}
        if best_row is not None and matches_cfg is None:
            matches_cfg = T.weights_match(best_row.get("weights") or {})
    except Exception:  # noqa: BLE001
        pass
    return {
        "available": bool(rounds_out),
        "version": ledger.get("version") or "tuning-v1",
        "updated_at": ledger.get("updated_at") or None,
        "rule": ledger.get("rule") or T.DEFAULT_RULE,
        "best_key": str(best_key) if best_key else None,
        "best_round": best_row.get("round") if best_row else None,
        "final_key": str(best_key) if best_key else None,
        "final": {
            "key": str(best_key) if best_key else None,
            "round": best_row.get("round") if best_row else None,
            "label": best_row.get("label") if best_row else None,
            "score": best_row.get("score") if best_row else None,
            "weights": final_weights,
            "matches_config": matches_cfg,
            "config_version": final.get("config_version") or None,
        },
        "rounds": rounds_out,
    }



def build_bundle(conn: sqlite3.Connection) -> dict:
    trade_date = store.get_meta(conn, "scoring_trade_date") or store.get_meta(conn, "latest_trade_date")
    if not trade_date:
        raise RuntimeError("数据库为空：请先执行 refresh（更新数据并打分）")

    coverage = _jloads(store.get_meta(conn, "coverage_report"), {})
    scoring = _jloads(store.get_meta(conn, "scoring_summary"), {})
    weights, weight_rows = resolve_weights()
    weight_map = {r["key"]: r for r in weight_rows}

    # 近 45 天 + 后续交易日的交易日历窗口（供前端判断“今天是否已是最新交易日”/提示 18:30 后再更新）
    cal_raw = store.get_meta(conn, "trade_calendar")
    cal_window: list[str] = []
    if cal_raw:
        try:
            cal_all = [str(x) for x in json.loads(cal_raw)]
            cutoff = (today_bj() - timedelta(days=45)).isoformat()
            cal_window = sorted({d for d in cal_all if d >= cutoff})
        except Exception:  # noqa: BLE001
            cal_window = []

    meta_factors = []
    from .imports import FACTOR_DATA_REQUIREMENTS, import_status

    for f in scoring.get("factor_metadata") or []:
        item = dict(f)
        w = weight_map.get(f["key"], {"weight": 1.0, "weight_norm": 1.0})
        item["weight"] = round(float(w["weight"]), 4)
        item["weight_norm"] = round(float(w["weight_norm"]), 6)
        req = FACTOR_DATA_REQUIREMENTS.get(f["key"])
        if req:
            item["requires"] = dict(req)
        meta_factors.append(item)

    # 全量打分（紧凑字段）+ 明细（仅各池头部 eligible 标的）
    q = """
    SELECT sc.code, s.name, sc.pool, s.board, s.etf_category, s.latest_close AS close,
           s.pct_chg, s.amount, s.turnover, sc.composite, sc.rank, sc.n_factors,
           sc.weight_coverage, sc.flags, sc.eligible
    FROM scores sc JOIN securities s ON s.code = sc.code
    WHERE sc.trade_date = ?
    ORDER BY CASE sc.pool WHEN 'main' THEN 0 WHEN 'chinext' THEN 1 ELSE 2 END, sc.rank
    """
    df = pd.read_sql_query(q, conn, params=(trade_date,))
    stocks = []
    for r in df.itertuples(index=False):
        stocks.append(
            {
                "c": r.code,
                "n": r.name,
                "p": r.pool,
                "b": r.board,
                "ec": r.etf_category if pd.notna(r.etf_category) else None,
                "cl": round(float(r.close), 3) if pd.notna(r.close) else None,
                "pc": round(float(r.pct_chg), 2) if pd.notna(r.pct_chg) else None,
                "am": round(float(r.amount) / 1e8, 2) if pd.notna(r.amount) else None,
                "to": round(float(r.turnover) * 100, 2) if pd.notna(r.turnover) else None,
                "sc": round(float(r.composite), 2),
                "rk": int(r.rank),
                "nf": int(r.n_factors),
                "wc": round(float(r.weight_coverage), 3),
                "el": int(r.eligible),
                "fl": r.flags or "",
            }
        )

    limits = {"main": TOP_MAIN, "chinext": TOP_CHINEXT, "etf": TOP_ETF}
    detail_codes: list[str] = []
    for pool, n in limits.items():
        top = df[(df["pool"] == pool) & (df["eligible"] == 1)].sort_values("rank").head(n)
        detail_codes.extend(top["code"].tolist())

    details: dict[str, dict] = {}
    if detail_codes:
        ph = ",".join(["?"] * len(detail_codes))
        fv = conn.execute(
            f"SELECT code, factor, raw, score FROM factor_values WHERE trade_date=? AND code IN ({ph})",
            (trade_date, *detail_codes),
        ).fetchall()
        for r in fv:
            if r["raw"] is None and r["score"] is None:
                continue
            d = details.setdefault(r["code"], {})
            d[r["factor"]] = {
                "raw": None if r["raw"] is None else round(float(r["raw"]), 4),
                "score": None if r["score"] is None else round(float(r["score"]), 2),
            }

    market = build_market_review(conn, trade_date)
    concept_deep = _jloads(store.get_meta(conn, "concept_deep_report"), None)
    # 概念深度必须与发布日期对齐：若缓存报告的日期不是当前交易日（例如行情回退上一交易日），
    # 不用旧日/超前日的报告，改为按当前交易日从库内成分重建（无当日成分则 available=False）。
    if not concept_deep or str(concept_deep.get("date") or "") != str(trade_date):
        from .concept_members import build_concept_deep

        concept_deep = build_concept_deep(conn, trade_date)
    market["concept_deep"] = concept_deep
    backtest = _jloads(store.get_meta(conn, "backtest_report"), {"available": False, "reason": "尚未运行回测"})
    weight_history = _jloads(store.get_meta(conn, "weight_history"), None)
    if weight_history and weight_history.get("available"):
        backtest["weight_history"] = weight_history
    tuning_payload = build_tuning_payload(weight_history)
    factor_v2 = _jloads(store.get_meta(conn, "factor_v2_report"), {"available": False, "reason": "尚未运行 v2 定义验证"})
    signals = _jloads(store.get_meta(conn, "signal_report"), {"available": False, "reason": "尚未运行个股 K 线与买卖点扫描"})
    paper = build_paper_payload(conn, signals)
    from .monitor import build_monitor_payload

    monitor = build_monitor_payload(conn, signals, market, trade_date)
    from .news import build_news_payload

    news = build_news_payload(conn)
    top_main = [s for s in stocks if s["p"] == "main" and s["el"] == 1][:10]
    top_chinext = [s for s in stocks if s["p"] == "chinext" and s["el"] == 1][:5]
    top_etf = [s for s in stocks if s["p"] == "etf" and s["el"] == 1][:5]

    flag_labels = {
        "ma5_pressure_gt5": "MA5压制>5天（模板回避信号）",
        "lot_over_40pct": "一手金额超过账户40%（5万元账户）",
    }

    try:
        imports = import_status(conn)
    except Exception:  # noqa: BLE001
        imports = {}
    from .autodata import load_rules

    try:
        autodata_rules = load_rules()
        autodata_summary = _jloads(store.get_meta(conn, "autodata_summary"), None)
    except Exception:  # noqa: BLE001
        autodata_rules, autodata_summary = None, None
    # v0.19：昨日排名 Top30 快照（缓存于 meta，按最新交易日失效；只读回溯，不写当日打分）
    yt = _jloads(store.get_meta(conn, "yesterday_top"), None)
    if not yt or not yt.get("available") or yt.get("latest_date") != trade_date:
        try:
            from .yesterday_top import build_yesterday_top

            yt = build_yesterday_top(conn, top_n=30)
            store.set_meta(conn, "yesterday_top", yt)
            conn.commit()
        except Exception as exc:  # noqa: BLE001 - 昨日快照失败不影响主构建
            yt = {"available": False, "reason": f"昨日排名计算失败：{exc}"}

    payload = {
        "meta": {
            "title": "大A个人量化工作台",
            "subtitle": "多因子打分 · 复盘 · 概念板块 · 回测/因子复核 · 个股K线买卖点 · 离线模拟盘 · 离线优先",
            "version": __version__,
            "generated_at": now_str(),
            "trade_date": trade_date,
            "mode": "本地离线 · 未接入 AI / 实盘",
            "disclaimer": "仅用于个人量化研究与学习，不构成投资建议，不荐股、不代下单、不承诺收益。历史统计不代表未来表现。",
            "flag_labels": flag_labels,
            "coverage": coverage,
            "trade_calendar": cal_window,
            "scoring": {
                k: v for k, v in scoring.items() if k not in ("factor_metadata", "planned_factors")
            },
        },
        "factors": {"implemented": meta_factors, "planned": PLANNED_FACTORS},
        "imports": imports,
        "autodata": {"rules": autodata_rules, "summary": autodata_summary},
        "scores": {
            "date": trade_date,
            "weights": weight_rows,
            "top": {"main": TOP_MAIN, "chinext": TOP_CHINEXT, "etf": TOP_ETF},
            "stocks": stocks,
            "details": details,
            "yesterday_top": yt,
        },
        "market": market,
        "backtest": backtest,
        "tuning": tuning_payload,
        "factor_v2": factor_v2,
        "signals": signals,
        "paper": paper,
        "monitor": monitor,
        "news": news,
        "review": {
            "date": trade_date,
            "generated_at": now_str(),
            "top_main": top_main,
            "top_chinext": top_chinext,
            "top_etf": top_etf,
            "notes": [
                "首版复盘覆盖：行情广度、涨停/跌停与连板梯队（估算）、多因子选股名单。",
                "概念板块复盘：资金流、5/10/20日涨跌幅排名、轮动强度、板块领涨股（同花顺主源，东财降级）。",
                "外部数据管道（v0.18）：资金流/龙虎榜/融资/财务/概念历史按 config/data_rules.json 规则自动抓取，单数据集失败保留旧缓存，因子按有效覆盖自动降级（见「08 数据管道」）。",
                "滚动回测：样本外切分、交易成本、T+1/涨跌停/停牌/整手约束、历史胜率与Wilson区间、参数敏感性、因子IC衰减与多重检验。",
                "个人交易日志复盘：按用户确认暂不做（仅市场每日复盘）。",
            ],
        },
    }
    return payload


def write_bundle(payload: dict, board_members: dict | None = None) -> dict:
    WEB_DATA_DIR.mkdir(parents=True, exist_ok=True)
    json_text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    bundle = "window.QUANT_DATA = " + json_text + ";\n"
    (WEB_DATA_DIR / "bundle.js").write_text(bundle, encoding="utf-8")
    (WEB_DATA_DIR / "latest.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    info = {
        "bundle": str(WEB_DATA_DIR / "bundle.js"),
        "latest_json": str(WEB_DATA_DIR / "latest.json"),
        "bundle_bytes": len(bundle.encode("utf-8")),
        "stocks": len(payload["scores"]["stocks"]),
        "details": len(payload["scores"]["details"]),
        "trade_date": payload["meta"]["trade_date"],
    }
    # 板块完整成分（懒加载）：单独文件，不增加首屏 bundle 体积；file:// 直接打开也可用
    if board_members is not None:
        bm_text = (
            "window.QUANT_BOARD_MEMBERS = "
            + json.dumps(board_members, ensure_ascii=False, separators=(",", ":"))
            + ";\n"
        )
        bm_path = WEB_DATA_DIR / "board_members.js"
        bm_path.write_text(bm_text, encoding="utf-8")
        bm_meta = board_members.get("meta") or {}
        info["board_members"] = str(bm_path)
        info["board_members_bytes"] = len(bm_text.encode("utf-8"))
        info["board_boards"] = int(bm_meta.get("boards") or 0)
        info["board_stocks"] = int(bm_meta.get("stocks") or 0)
    return info


def build_web(conn: sqlite3.Connection) -> dict:
    payload = build_bundle(conn)
    from .ai.protocol import write_protocol_assets
    from .board_members import build_board_members_payload
    from .data import providers

    sectors = (payload.get("market") or {}).get("sectors") or {}
    board_names = [str(b.get("n")) for b in (sectors.get("boards") or []) if b.get("n")]
    # 非打分池成分股（科创板/北交所/ST）库内无当日行情，用腾讯 qt 快照补齐（失败静默降级）
    board_members = build_board_members_payload(
        conn, payload["meta"]["trade_date"], board_names, quotes_fetcher=providers.fetch_tencent_quotes
    )
    info = write_bundle(payload, board_members)
    # AI 协议静态资产（window.QUANT_AI_PROTOCOL + ai_protocol.json），供页面 AI 与外部 AI 读取
    info.update(write_protocol_assets(WEB_DATA_DIR))
    news = payload.get("news") or {}
    info["news_items"] = int(news.get("total") or 0)
    info["news_dates"] = len(news.get("by_date") or [])
    return info
