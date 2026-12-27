"""离线模拟盘（Tab6）数据与配置。

设计边界（与用户确认一致）：
- 模拟盘完全在浏览器本地运行（localStorage），不接券商、不接实盘、不向服务器上传任何账户/委托；
- 后端只负责导出：模拟规则配置、冻结的模拟标的池、最近 140 个交易日的日线（复用信号观察池 K 线，
  标的池中不在观察池的代码补导出精简日线）、沪深300同期基准；
- 成交口径与回测默认参数一致：佣金万2.5（最低5元）、卖出印花税0.05%（ETF免）、过户费0.001%、
  单边滑点0.1%；T+1；涨跌停/停牌不可成交；买入整手100股；一手金额≤账户40%、单票市值≤总资产40%
  （均可在 config/paper_config.json 调整）；
- 市价单：按最新交易日收盘价模拟成交（含滑点）——离线体验用；限价单：下一交易日有效，按次日
  开盘/最高/最低价判断，未触及则失效；停牌/涨跌停拒单或失效并在委托记录写明原因。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from .config import PAPER_CONFIG_PATH, PAPER_UNIVERSE_PATH
from .data import store

BENCHMARK_SYMBOL = "sh000300"

DEFAULT_PAPER_CONFIG = {
    "version": "paper-v1",
    "initial_capital": 50000.0,
    "lot_size": 100,
    "commission_rate": 0.00025,
    "min_commission": 5.0,
    "stamp_duty": 0.0005,
    "transfer_fee": 0.00001,
    "slippage": 0.001,
    "max_single_position_pct": 0.40,
    "max_lot_pct_of_asset": 0.40,
    "limit_pct": {"main": 0.10, "chinext": 0.20, "etf": 0.10},
    "limit_eps": 0.003,
    "kline_bars": 140,
}


def load_paper_config(path: Path | None = None) -> dict:
    p = Path(path) if path is not None else PAPER_CONFIG_PATH
    cfg = dict(DEFAULT_PAPER_CONFIG)
    cfg["limit_pct"] = dict(DEFAULT_PAPER_CONFIG["limit_pct"])
    if p.exists():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            raw = {}
        if isinstance(raw, dict):
            for k in ("initial_capital", "lot_size", "commission_rate", "min_commission",
                      "stamp_duty", "transfer_fee", "slippage", "max_single_position_pct",
                      "max_lot_pct_of_asset", "limit_eps", "kline_bars"):
                if k in raw:
                    try:
                        cfg[k] = int(raw[k]) if k in ("lot_size", "kline_bars") else float(raw[k])
                    except (TypeError, ValueError):
                        pass
            if isinstance(raw.get("limit_pct"), dict):
                for k, v in raw["limit_pct"].items():
                    try:
                        cfg["limit_pct"][str(k)] = float(v)
                    except (TypeError, ValueError):
                        pass
            if raw.get("version"):
                cfg["version"] = str(raw["version"])
    return cfg


def load_paper_universe(path: Path | None = None) -> dict:
    p = Path(path) if path is not None else PAPER_UNIVERSE_PATH
    if not p.exists():
        return {"codes": [], "source": "未配置", "version": "paper-universe-v1"}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"codes": [], "source": "配置解析失败", "version": "paper-universe-v1"}
    codes = [str(x).strip() for x in (raw.get("codes") or []) if str(x).strip()]
    seen = set()
    uniq = []
    for c in codes:
        if c not in seen:
            seen.add(c)
            uniq.append(c)
    return {
        "codes": uniq,
        "source": raw.get("source") or "",
        "version": raw.get("version") or "paper-universe-v1",
        "count": len(uniq),
    }


def generate_universe(conn: sqlite3.Connection, *, from_signals: bool = True, path: Path | None = None) -> dict:
    """生成/重置冻结的模拟标的池（写入 config/paper_universe.json）。

    默认取当前信号观察池（各池头部 + 近期多空信号股）；若无信号报告，则按最新综合分取
    主板前 50 / 创业板前 15 / ETF 前 10。
    """
    codes: list[str] = []
    source = ""
    if from_signals:
        raw = store.get_meta(conn, "signal_report")
        if raw:
            try:
                rep = json.loads(raw)
                codes = [str(x) for x in (rep.get("watchlist") or [])]
                source = "v0.6 信号观察池（signals.watchlist）"
            except Exception:  # noqa: BLE001
                codes = []
    if not codes:
        trade_date = store.get_meta(conn, "scoring_trade_date") or store.max_bar_date(conn)
        for pool, n_take in (("main", 50), ("chinext", 15), ("etf", 10)):
            rows = conn.execute(
                "SELECT code FROM scores WHERE trade_date=? AND pool=? AND eligible=1 ORDER BY rank LIMIT ?",
                (trade_date, pool, n_take),
            ).fetchall()
            codes.extend(r["code"] for r in rows)
        source = "打分前列（主板50/创业板15/ETF10；无信号报告时的后备）"
    seen = set()
    uniq = [c for c in codes if not (c in seen or seen.add(c))]
    doc = {
        "_comment": "离线模拟盘可选标的池（冻结自信号观察池，当前 109 只：主板/创业板/ETF 头部 + 近期多空信号股）。"
                    "可自行增删 codes 后运行 python -m quantlab build-web（需本地库有该标的日线）。"
                    "仅作模拟演练，不代表推荐；标的不构成投资建议。",
        "version": "paper-universe-v1",
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": source,
        "count": len(uniq),
        "codes": uniq,
    }
    out_path = Path(path) if path is not None else PAPER_UNIVERSE_PATH
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"codes": uniq, "count": len(uniq), "source": source, "path": str(out_path)}


def _calendar(conn: sqlite3.Connection) -> list[str]:
    return [r["trade_date"] for r in conn.execute("SELECT DISTINCT trade_date FROM daily_bars ORDER BY trade_date")]


def _compact_bars(conn: sqlite3.Connection, code: str, dates: list[str]) -> list[list]:
    """导出与 dates 对齐的精简日线 [di, o, h, l, c, v(万股)]。"""
    if not dates:
        return []
    pos = {d: i for i, d in enumerate(dates)}
    rows = conn.execute(
        "SELECT trade_date, open, high, low, close, volume FROM daily_bars "
        "WHERE code=? AND trade_date>=? AND trade_date<=? ORDER BY trade_date",
        (code, dates[0], dates[-1]),
    ).fetchall()
    out = []
    for r in rows:
        di = pos.get(r["trade_date"])
        if di is None:
            continue
        out.append([
            int(di),
            round(float(r["open"]), 3),
            round(float(r["high"]), 3),
            round(float(r["low"]), 3),
            round(float(r["close"]), 3),
            round(float(r["volume"] or 0) / 1e4, 2),
        ])
    return out


def build_paper_payload(
    conn: sqlite3.Connection,
    signal_payload: dict | None = None,
    *,
    config_path: Path | None = None,
    universe_path: Path | None = None,
) -> dict:
    """构造静态包中的 paper 段：配置 + 冻结标的池 + 日线引用 + 沪深300基准。"""
    cfg = load_paper_config(config_path)
    uni = load_paper_universe(universe_path)
    trade_date = store.get_meta(conn, "scoring_trade_date") or store.max_bar_date(conn)
    calendar = _calendar(conn)
    if not calendar:
        return {"available": False, "reason": "数据库为空，请先运行 refresh"}

    signal_payload = signal_payload or {}
    sig_stocks = signal_payload.get("stocks") if signal_payload.get("available") else {}
    sig_stocks = sig_stocks or {}
    dates = list(signal_payload.get("dates") or []) if signal_payload.get("available") else []
    if len(dates) < 20:
        n = max(20, int(cfg.get("kline_bars", 140)))
        dates = calendar[-n:]

    codes = uni["codes"]
    universe = []
    extra_bars: dict[str, list] = {}
    missing: list[str] = []
    reused = 0
    for code in codes:
        sec = conn.execute(
            "SELECT code, name, board, sec_type, etf_category FROM securities WHERE code=?", (code,)
        ).fetchone()
        if sec is None:
            missing.append(code)
            continue
        pool = "etf" if sec["sec_type"] == "etf" else (sec["board"] if sec["board"] in ("main", "chinext") else "main")
        meta = {
            "c": code,
            "n": sec["name"],
            "p": pool,
            "b": sec["board"],
            "ec": sec["etf_category"],
        }
        item_ok = False
        sig_item = sig_stocks.get(code)
        if sig_item and sig_item.get("bars"):
            reused += 1
            item_ok = True
        else:
            bars = _compact_bars(conn, code, dates)
            if bars:
                extra_bars[code] = bars
                item_ok = True
        if item_ok:
            universe.append(meta)
        else:
            missing.append(code)

    # 沪深300基准（与 dates 对齐，缺失前向填充；完全没有则空数组）
    bench: list[float] = []
    try:
        df = store.load_benchmark(conn, BENCHMARK_SYMBOL)
    except Exception:  # noqa: BLE001
        df = None
    if df is not None and not df.empty:
        series = df.set_index("trade_date")["close"].astype(float)
        vals = series.reindex(dates).ffill()
        if vals.notna().all():
            bench = [round(float(x), 3) for x in vals.tolist()]
    available = bool(universe) and bool(dates)
    return {
        "available": available,
        "version": cfg.get("version", "paper-v1"),
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "trade_date": trade_date,
        "config": cfg,
        "universe": universe,
        "universe_source": uni.get("source") or "",
        "universe_version": uni.get("version") or "",
        "dates": dates,
        "extra_bars": extra_bars,
        "reused_from_signals": reused,
        "missing_codes": missing,
        "benchmark": bench,
        "benchmark_name": "沪深300",
        "notes": [
            "离线模拟盘：账户、委托与成交记录只保存在当前浏览器 localStorage，不上传服务器、不接券商、不接实盘；换设备/清缓存会丢失，可用导出/导入 JSON 备份。",
            "市价单按最新交易日收盘价模拟成交（买入上浮/卖出下浮 0.1% 滑点）；限价单挂到下一交易日有效，按次日开盘/最高/最低判断，未触及则失效。",
            "T+1：当日买入股份当日不可卖出（可委托次日限价卖单）；停牌（当日无K线/成交量为0）不可成交；开盘/收盘触及涨跌停按前复权近似判断（主板/ETF 10%、创业板 20%，容差0.3个百分点），涨停不可买、跌停不可卖。",
            "费用：佣金万2.5（最低5元，双向）、卖出印花税0.05%（ETF免）、过户费0.001%（双向）；买入必须为100股整数倍；一手金额>账户40%不可买、单票市值>总资产40%不可加仓（config/paper_config.json 可调）。",
            "初始资金 50,000 元（可配置）；模拟标的池为冻结的 109 只（config/paper_universe.json，来自 v0.6 信号观察池，可自行增删后重新 build-web）。",
            "模拟结果仅用于个人研究与演练，历史/模拟收益不代表未来，不构成投资建议；数据更新后（本地 refresh 或云端 Actions）打开页面会自动用新交易日K线撮合挂单并更新净值。",
        ],
    }
