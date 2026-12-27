"""Tab5 盘后监控快照（monitor-v1）：异动快照 + 可监控候选池。

定位：**最近交易日收盘后的快照**，不接实时行情、不接 AI、不推送。
告警规则评估与告警记录在浏览器本地完成（`web/assets/monitor.js` + localStorage `quantlab.monitor.v1`）。

数据来源（全部本地，不发网络请求）：
1. 涨停 / 跌停 / 连板：沿用 `review.build_market_review` 的阈值估算结果（由调用方传入 market）。
2. 炸板估算：盘中最高价触及涨停阈值但收盘涨幅未达阈值（主板约 9.8%、创业板 19.8%、ST 4.8%，
   容差 0.3pct；前复权近似）。
3. 放量异动：当日成交额 / 前 20 个交易日平均成交额（不含当日）≥ 2.0 且当日成交额 ≥ 0.5 亿元；
   只统计池内股票（主板 + 创业板），不含 ETF。
4. 观察池信号档位：使用 signals 报告中观察池个股 K 线最后两根的买卖分（bs/ss）与阈值重算
   前一日档位，今日档位取信号报告的 `lab` 字段（强买/买/观望/卖/强卖）。
5. 候选池：观察池 109 只 ∪ 涨停 ∪ 跌停 ∪ 炸板 ∪ 放量异动（按代码去重）。非观察池个股不做
   买卖点计算，`lab/tier/net/bs/ss` 为空，页面明确标注。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime

import pandas as pd

from .data import store
from .review import _limit_pct

LABELS = {2: "强买", 1: "买", 0: "观望", -1: "卖", -2: "强卖"}

VERSION = "monitor-v1"
SURGE_MIN_RATIO = 2.0
SURGE_MIN_AMOUNT_YI = 0.5
SURGE_TOP = 30
BROKEN_MAX = 30
DEFAULT_THRESHOLDS = {"strong_buy": 20.0, "buy": 10.0, "sell": -10.0, "strong_sell": -20.0}


def _f(v, nd: int = 2):
    if v is None:
        return None
    try:
        if v != v:  # NaN
            return None
    except (TypeError, ValueError):
        pass
    return round(float(v), nd)


def _i(v):
    if v is None:
        return None
    try:
        if v != v:
            return None
    except (TypeError, ValueError):
        pass
    return int(v)


def _recent_trade_dates(conn: sqlite3.Connection, trade_date: str, n: int) -> list[str]:
    rows = conn.execute(
        "SELECT trade_date FROM benchmark_daily WHERE symbol='sh000300' AND trade_date<=? "
        "ORDER BY trade_date DESC LIMIT ?",
        (trade_date, n),
    ).fetchall()
    if rows:
        return sorted(r["trade_date"] for r in rows)
    rows = conn.execute(
        "SELECT DISTINCT trade_date FROM daily_bars WHERE trade_date<=? ORDER BY trade_date DESC LIMIT ?",
        (trade_date, n),
    ).fetchall()
    return sorted(r["trade_date"] for r in rows)


def _tier_from_net(net: float | None, th: dict) -> int | None:
    if net is None:
        return None
    if net >= th["strong_buy"]:
        return 2
    if net >= th["buy"]:
        return 1
    if net <= th["strong_sell"]:
        return -2
    if net <= th["sell"]:
        return -1
    return 0


def load_recent_amount(conn: sqlite3.Connection, trade_date: str, lookback: int = 20) -> dict[str, dict]:
    """最近 lookback+1 个交易日的成交额/收盘价统计：当日成交额(亿)、前 lookback 日均额(亿)、放量倍数、近5日涨幅。"""
    dates = _recent_trade_dates(conn, trade_date, lookback + 1)
    if len(dates) < 2:
        return {}
    start = dates[0]
    df = pd.read_sql_query(
        "SELECT code, trade_date, close, amount FROM daily_bars WHERE trade_date>=? AND trade_date<=? "
        "ORDER BY code, trade_date",
        conn,
        params=(start, trade_date),
    )
    if df.empty:
        return {}
    df["amount"] = pd.to_numeric(df["amount"], errors="coerce").fillna(0.0)
    df["close"] = pd.to_numeric(df["close"], errors="coerce")
    df = df[df["trade_date"] <= trade_date]

    avg = df[df["trade_date"] < trade_date].groupby("code")["amount"].mean()
    df["close_prev5"] = df.groupby("code")["close"].shift(5)
    df["n_hist"] = df.groupby("code").cumcount() + 1
    last = df[df["trade_date"] == trade_date]
    amt_now = last.set_index("code")["amount"]
    ratio = {}
    prev5 = {}
    for code, amt in amt_now.items():
        a = float(avg.get(code, 0.0) or 0.0)
        ratio[code] = (float(amt) / a) if a > 0 else None
    for r in last.itertuples(index=False):
        p5 = getattr(r, "close_prev5", None)
        if getattr(r, "n_hist", 0) >= 6 and p5 is not None and p5 == p5 and p5 > 0 and r.close == r.close:
            prev5[r.code] = (float(r.close) / float(p5) - 1.0) * 100.0
    out: dict[str, dict] = {}
    for code, amt in amt_now.items():
        out[code] = {
            "amt": float(amt) / 1e8,
            "avg": float(avg.get(code, 0.0) or 0.0) / 1e8,
            "ratio": ratio.get(code),
            "r5": prev5.get(code),
        }
    return out


def compute_broken_board(conn: sqlite3.Connection, trade_date: str) -> list[dict]:
    """炸板估算：盘中最高价触及涨停阈值、收盘涨幅未达阈值。"""
    dates = _recent_trade_dates(conn, trade_date, 2)
    if len(dates) < 2:
        return []
    prev_d, cur_d = dates[0], dates[-1]
    rows = conn.execute(
        "SELECT s.code, s.name, s.board, s.listed_bars, p.close AS prev_close, "
        "c.high AS high, c.close AS close, c.amount AS amount "
        "FROM daily_bars c JOIN daily_bars p ON p.code=c.code AND p.trade_date=? "
        "JOIN securities s ON s.code=c.code "
        "WHERE c.trade_date=? AND s.sec_type='stock' AND s.in_pool=1 AND s.board IN ('main','chinext')",
        (prev_d, cur_d),
    ).fetchall()
    out = []
    for r in rows:
        name = str(r["name"] or "")
        if name.startswith(("N", "C")) or int(r["listed_bars"] or 0) < 15:
            continue
        prev = float(r["prev_close"] or 0)
        hi = float(r["high"] or 0)
        cl = float(r["close"] or 0)
        if prev <= 0 or hi <= 0 or cl <= 0:
            continue
        hi_pct = (hi / prev - 1.0) * 100.0
        cl_pct = (cl / prev - 1.0) * 100.0
        lim = _limit_pct(r["board"], name)
        if hi_pct >= lim - 0.3 and cl_pct < lim - 0.3:
            out.append(
                {
                    "c": r["code"],
                    "n": name,
                    "b": r["board"],
                    "cl": round(cl, 2),
                    "pc": round(cl_pct, 2),
                    "hp": round(hi_pct, 2),
                    "am": round(float(r["amount"] or 0) / 1e8, 2),
                }
            )
    out.sort(key=lambda x: (-x["pc"], x["c"]))
    return out


def _watch_signal_info(signals: dict) -> tuple[dict[str, dict], dict]:
    """观察池个股的信号档位（今日 lab + 昨日由 bars 买卖分重算）。"""
    cfg = signals.get("config") or {}
    raw_th = cfg.get("thresholds") or {}
    th = {k: float(raw_th.get(k, DEFAULT_THRESHOLDS[k])) for k in DEFAULT_THRESHOLDS}
    stocks = signals.get("stocks") or {}
    info: dict[str, dict] = {}
    changes = {"new_buy": 0, "new_sell": 0, "strengthen": 0, "weaken": 0}
    for code, d in stocks.items():
        bars = d.get("bars") or []
        prev_tier = None
        prev_net = None
        if len(bars) >= 2:
            prev = bars[-2]
            if prev and len(prev) >= 12 and prev[10] is not None and prev[11] is not None:
                prev_net = round(float(prev[10]) - float(prev[11]), 1)
                prev_tier = _tier_from_net(prev_net, th)
        lab = d.get("lab")
        tier = int(lab) if isinstance(lab, (int, float)) and lab is not None and lab == lab else _tier_from_net(d.get("net"), th)
        if prev_tier is not None and tier is not None:
            if tier in (1, 2) and (prev_tier not in (1, 2) or tier > prev_tier):
                changes["new_buy"] += 1
            elif tier in (-1, -2) and (prev_tier not in (-1, -2) or tier < prev_tier):
                changes["new_sell"] += 1
            elif tier > prev_tier:
                changes["strengthen"] += 1
            elif tier < prev_tier:
                changes["weaken"] += 1
        info[code] = {
            "bs": _f(d.get("bs"), 1),
            "ss": _f(d.get("ss"), 1),
            "net": _f(d.get("net"), 1),
            "tier": tier,
            "ptier": prev_tier,
            "prev_net": prev_net,
        }
    return info, changes


def build_monitor_payload(
    conn: sqlite3.Connection,
    signals: dict | None = None,
    market: dict | None = None,
    trade_date: str | None = None,
) -> dict:
    """组装 monitor payload（纯本地计算；不写库、不发请求）。"""
    signals = signals if isinstance(signals, dict) else {}
    market = market if isinstance(market, dict) else {}
    trade_date = (
        trade_date
        or signals.get("trade_date")
        or store.get_meta(conn, "scoring_trade_date")
        or store.get_meta(conn, "latest_trade_date")
        or store.max_bar_date(conn)
    )
    if not trade_date:
        return {"available": False, "version": VERSION, "reason": "无交易日数据"}

    secs = {
        r["code"]: dict(r)
        for r in conn.execute(
            "SELECT code, name, sec_type, board, in_pool, latest_close, pct_chg, amount FROM securities"
        ).fetchall()
    }
    stats_amt = load_recent_amount(conn, trade_date, 20)

    sig_info, tier_changes = _watch_signal_info(signals)
    watch_stocks = signals.get("stocks") or {}

    lu_list = market.get("limit_up_ladder") or []
    ld_list = market.get("limit_down") or []
    broken = compute_broken_board(conn, trade_date)

    # 放量异动：池内股票（主板+创业板），放大倍数 ≥ 阈值且当日成交额 ≥ 下限
    surges = []
    for code, st in stats_amt.items():
        s = secs.get(code)
        if not s or s.get("sec_type") != "stock" or int(s.get("in_pool") or 0) != 1:
            continue
        if s.get("board") not in ("main", "chinext"):
            continue
        ratio = st.get("ratio")
        if ratio is None or ratio < SURGE_MIN_RATIO or st["amt"] < SURGE_MIN_AMOUNT_YI:
            continue
        surges.append(
            {
                "c": code,
                "n": s["name"],
                "b": s["board"],
                "cl": _f(s.get("latest_close"), 2),
                "pc": _f(s.get("pct_chg"), 2),
                "am": _f(st["amt"], 2),
                "ratio": _f(ratio, 2),
                "r5": _f(st.get("r5"), 2),
            }
        )
    surges.sort(key=lambda x: (-(x["ratio"] or 0), x["c"]))
    surges = surges[:SURGE_TOP]

    cands: dict[str, dict] = {}

    def ensure(code: str, name=None, board=None, close=None, pct=None, streak=None) -> dict:
        if code not in cands:
            sec = secs.get(code, {})
            st = stats_amt.get(code, {})
            si = sig_info.get(code, {})
            tier = si.get("tier")
            ptier = si.get("ptier")
            cands[code] = {
                "c": code,
                "n": name or sec.get("name") or code,
                "b": board or sec.get("board") or "",
                "cl": _f(close if close is not None else sec.get("latest_close"), 2),
                "pc": _f(pct if pct is not None else sec.get("pct_chg"), 2),
                "am": _f(st.get("amt") if st else (float(sec["amount"]) / 1e8 if sec.get("amount") is not None else None)),
                "amr": _f(st.get("ratio"), 2),
                "r5": _f(st.get("r5"), 2),
                "bs": si.get("bs"),
                "ss": si.get("ss"),
                "net": si.get("net"),
                "lab": tier,
                "tier": LABELS.get(tier) if tier is not None else None,
                "pt": LABELS.get(ptier) if ptier is not None else None,
                "chg": bool(ptier is not None and tier is not None and ptier != tier),
                "lu": 0,
                "ld": 0,
                "br": 0,
                "st": _i(streak),
                "src": [],
                "tags": [],
            }
        return cands[code]

    def add_tag(c: dict, tag: str) -> None:
        if tag and tag not in c["tags"]:
            c["tags"].append(tag)

    def add_src(c: dict, src: str) -> None:
        if src and src not in c["src"]:
            c["src"].append(src)

    # 1) 观察池
    for code, d in watch_stocks.items():
        c = ensure(code, d.get("n"), d.get("b"), d.get("cl"), d.get("pc"))
        add_src(c, "观察池")
        tier, ptier = c["lab"], sig_info.get(code, {}).get("ptier")
        if c["chg"] and tier is not None and ptier is not None:
            if tier in (1, 2) and (ptier not in (1, 2) or tier > ptier):
                add_tag(c, f"信号转强 {LABELS.get(ptier)}→{LABELS.get(tier)}")
            elif tier in (-1, -2) and (ptier not in (-1, -2) or tier < ptier):
                add_tag(c, f"信号转弱 {LABELS.get(ptier)}→{LABELS.get(tier)}")

    # 2) 涨停 / 连板（估算）
    for x in lu_list:
        code = x.get("code") or x.get("c")
        if not code:
            continue
        streak = x.get("streak")
        c = ensure(code, x.get("name") or x.get("n"), x.get("board") or x.get("b"), x.get("close"), x.get("pct_chg"), streak)
        c["lu"] = 1
        c["st"] = _i(streak) if streak is not None else c["st"]
        add_src(c, "涨停")
        add_tag(c, ("首板" if (c["st"] or 1) <= 1 else f"{c['st']}连板"))

    # 3) 跌停（估算）
    for x in ld_list:
        code = x.get("code") or x.get("c")
        if not code:
            continue
        c = ensure(code, x.get("name") or x.get("n"), x.get("board") or x.get("b"), x.get("close"), x.get("pct_chg"))
        c["ld"] = 1
        add_src(c, "跌停")
        add_tag(c, "跌停")

    # 4) 炸板（估算）
    for x in broken[:BROKEN_MAX]:
        c = ensure(x["c"], x["n"], x["b"], x["cl"], x["pc"])
        c["br"] = 1
        add_src(c, "炸板")
        add_tag(c, f"炸板 高+{x['hp']:.1f}%/收{x['pc']:+.1f}%")

    # 5) 放量异动
    for x in surges:
        c = ensure(x["c"], x["n"], x["b"], x["cl"], x["pc"])
        add_src(c, "放量")
        add_tag(c, f"放量 {x['ratio']:.1f}x")

    ordered = sorted(
        cands.values(),
        key=lambda x: (0 if x["chg"] else 1, -abs(x["net"] or 0), -(x["amr"] or 0), x["c"]),
    )

    max_streak = max([int(x.get("st") or 0) for x in cands.values()] + [0])
    stats = {
        "limit_up": int(market.get("limit_up_count") or len(lu_list)),
        "limit_down": int(market.get("limit_down_count") or len(ld_list)),
        "max_streak": int(market.get("max_streak") or max_streak),
        "broken": len(broken),
        "surge": len(surges),
        "candidates": len(ordered),
        "watch": len(watch_stocks),
        "tier_counts": (signals.get("universe") or {}).get("label_counts") or {},
        "tier_changes": tier_changes,
        "surge_threshold": SURGE_MIN_RATIO,
        "surge_min_amount": SURGE_MIN_AMOUNT_YI,
    }
    notes = [
        "数据为最近交易日收盘后的日线快照（非实时，盘中不更新），不接实时行情、不接 AI、不推送；页面打开时按最新数据重新评估。",
        "涨停/跌停/连板/炸板/放量均为阈值估算（前复权价近似），非交易所官方数据；炸板=盘中最高触及涨停阈值但收盘未封。",
        f"放量倍数 = 当日成交额 ÷ 前 20 个交易日平均成交额（不含当日）；仅统计池内股票（主板+创业板），样本门槛：倍数≥{SURGE_MIN_RATIO:.1f} 且成交额≥{SURGE_MIN_AMOUNT_YI:.1f} 亿；展示前 {SURGE_TOP} 只。",
        "信号档位（强买/买/观望/卖/强卖）来自 signal-v1（16 指标加权，阈值见 config/signal_weights.json）；今日档位取信号报告，昨日档位由观察池 K 线买卖分重算；观察池外个股不做买卖点计算，档位为空。",
        "监控清单、规则开关/阈值与告警记录保存在浏览器本地 localStorage（key quantlab.monitor.v1），不上传、不写库；清除站点数据会丢失；跨设备不互通。",
        "候选池：观察池 109 只 ∪ 涨停列表（最多 60 只）∪ 跌停列表（最多 40 只）∪ 炸板（最多 30 只）∪ 放量前 30 只；统计里的涨停/跌停数为全市场估算总数。",
        "告警只是按条件触发的提醒，不构成推荐或买卖指令；是否交易由你自己决定并承担风险。",
    ]
    return {
        "available": True,
        "version": VERSION,
        "date": trade_date,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "盘后快照（最近交易日收盘）· 非实时 · 不接 AI · 不推送",
        "stats": stats,
        "candidates": ordered,
        "notes": notes,
    }
