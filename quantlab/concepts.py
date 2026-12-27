"""概念板块指标：资金流、涨跌幅排名、轮动强度与每日复盘数据。

数据源：
1. 主源：同花顺概念资金流排行（AKShare stock_fund_flow_concept_ths，即时/5日/10日/20日）
   覆盖约 387 个概念板块；提供 1/5/10/20 日涨跌幅、净额（亿元）、领涨股。
2. 降级：东方财富概念板块列表（push2 clist，576 个板块）
   提供 1/5/10 日涨跌幅、60 日、年初至今、今日/5日/10日主力净额、领涨股；
   无 20 日涨跌幅与 20 日资金流（此时轮动强度以 10 日代理并在摘要/页面标注）。

轮动强度（0~100，越高越强；截面百分位）：
    35% × 5日涨幅分位
  + 25% × 10日涨幅分位
  + 15% × 20日涨幅分位
  + 15% × 加速度分位（= 50 + (5日分位 - 20日分位) / 2）
  + 10% × 当日涨幅分位
名次变化（5→20日）= 20日涨幅排名 - 5日涨幅排名（正值表示短周期名次提升）。
降级源无 20 日时：20日分位用 10日分位代理，名次变化用 10日排名 - 5日排名。

说明：概念板块成分重叠、同花顺/东财概念口径不同；该数据为研究参考，不构成推荐。
"""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime
from typing import Callable

import numpy as np
import pandas as pd

from .data import providers, store

Progress = Callable[[str], None]

THS_SYMBOLS = ("即时", "5日排行", "10日排行", "20日排行")
THS_SOURCE_LABEL = "同花顺概念资金流排行（AKShare stock_fund_flow_concept_ths）"
EM_SOURCE_LABEL = "东方财富概念板块列表（push2 直连，降级源）"

# 风格/情绪/事件类板块：默认从“主线/轮动”榜单中剔除，可在页面勾选查看
SPECIAL_KEYWORDS = (
    "昨日",
    "连板",
    "涨停",
    "首板",
    "炸板",
    "跌停",
    "高股息",
    "破净",
    "送转",
    "填权",
    "摘帽",
    "次新",
    "壳资源",
    "证金持股",
    "汇金持股",
    "基金重仓",
    "机构重仓",
    "社保重仓",
    "QFII",
    "预增",
    "预减",
    "预盈",
    "预亏",
    "ST股",
    "低价股",
    "百元股",
    "微盘股",
    "融资融券",
    "沪股通",
    "深股通",
    "MSCI",
    "富时罗素",
    "标普",
    "同花顺",
)

CONCEPT_DB_COLUMNS = (
    "name",
    "board_code",
    "pct_1d",
    "ret_5d",
    "ret_10d",
    "ret_20d",
    "ret_60d",
    "rank_1d",
    "rank_5d",
    "rank_10d",
    "rank_20d",
    "net_flow_1d",
    "net_flow_5d",
    "net_flow_10d",
    "net_flow_20d",
    "flow_rank_1d",
    "flow_rank_5d",
    "flow_rank_10d",
    "inflow_1d",
    "outflow_1d",
    "index_value",
    "company_count",
    "up_count",
    "down_count",
    "turnover",
    "leader",
    "leader_pct",
    "rotation_score",
    "rotation_rank",
    "rotation_delta",
    "special",
)


def _noop(msg: str) -> None:
    return None


def _is_special(name: str) -> bool:
    n = str(name or "")
    return any(k in n for k in SPECIAL_KEYWORDS)


def _pct(v) -> float:
    """'3.03%' / 3.03 / '-' -> float(nan allowed)."""
    if v is None:
        return float("nan")
    if isinstance(v, str):
        s = v.strip().replace("%", "").replace(",", "")
        if s in ("", "-", "--", "None"):
            return float("nan")
        try:
            return float(s)
        except ValueError:
            return float("nan")
    try:
        return float(v)
    except (TypeError, ValueError):
        return float("nan")


def _num(v) -> float:
    if v is None:
        return float("nan")
    if isinstance(v, str):
        s = v.strip().replace(",", "")
        if s in ("", "-", "--"):
            return float("nan")
        try:
            return float(s)
        except ValueError:
            return float("nan")
    try:
        return float(v)
    except (TypeError, ValueError):
        return float("nan")


def normalize_ths(frames: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """同花顺 4 个周期表 -> 统一宽表（name / pct_1d / ret_5d / ... / net_flow_*）。"""
    if "即时" not in frames:
        raise ValueError("缺少同花顺即时概念资金流数据")
    base = frames["即时"].copy()
    need = ["行业", "行业指数", "行业-涨跌幅", "流入资金", "流出资金", "净额", "公司家数", "领涨股", "领涨股-涨跌幅"]
    for c in need:
        if c not in base.columns:
            base[c] = np.nan
    out = pd.DataFrame(
        {
            "name": base["行业"].astype(str).str.strip(),
            "board_code": None,
            "pct_1d": base["行业-涨跌幅"].map(_pct),
            "index_value": base["行业指数"].map(_num),
            "inflow_1d": base["流入资金"].map(_num),
            "outflow_1d": base["流出资金"].map(_num),
            "net_flow_1d": base["净额"].map(_num),
            "company_count": base["公司家数"].map(_num),
            "leader": base["领涨股"].astype(str).replace({"nan": None, "None": None}),
            "leader_pct": base["领涨股-涨跌幅"].map(_pct),
        }
    )
    out = out[out["name"] != ""].drop_duplicates(subset=["name"])

    period_cols = {
        "5日排行": ("ret_5d", "net_flow_5d"),
        "10日排行": ("ret_10d", "net_flow_10d"),
        "20日排行": ("ret_20d", "net_flow_20d"),
    }
    for symbol, (ret_col, flow_col) in period_cols.items():
        part = frames.get(symbol)
        if part is None or part.empty or "行业" not in part.columns:
            out[ret_col] = float("nan")
            out[flow_col] = float("nan")
            continue
        p = part.copy()
        p["name"] = p["行业"].astype(str).str.strip()
        p[ret_col] = p.get("阶段涨跌幅", pd.Series(dtype=object)).map(_pct)
        p[flow_col] = p.get("净额", pd.Series(dtype=object)).map(_num)
        p = p[["name", ret_col, flow_col]].drop_duplicates(subset=["name"])
        out = out.merge(p, on="name", how="left")
    return out


def normalize_em(df: pd.DataFrame) -> pd.DataFrame:
    """东方财富概念板块列表 -> 统一宽表（东财降级源，无20日数据）。"""
    if df is None or df.empty:
        raise ValueError("东财概念板块数据为空")
    d = df.copy()
    out = pd.DataFrame(
        {
            "name": d.get("f14", pd.Series(dtype=object)).astype(str).str.strip(),
            "board_code": d.get("f12", pd.Series(dtype=object)).astype(str),
            "pct_1d": d.get("f3", pd.Series(dtype=object)).map(_pct),
            "ret_5d": d.get("f109", pd.Series(dtype=object)).map(_pct),
            "ret_10d": d.get("f160", pd.Series(dtype=object)).map(_pct),
            "ret_20d": np.nan,
            "index_value": d.get("f2", pd.Series(dtype=object)).map(_num),
            "net_flow_1d": d.get("f62", pd.Series(dtype=object)).map(_num) / 1e8,
            "net_flow_5d": d.get("f164", pd.Series(dtype=object)).map(_num) / 1e8,
            "net_flow_10d": d.get("f174", pd.Series(dtype=object)).map(_num) / 1e8,
            "net_flow_20d": np.nan,
            "inflow_1d": np.nan,
            "outflow_1d": np.nan,
            "company_count": np.nan,
            "up_count": d.get("f104", pd.Series(dtype=object)).map(_num),
            "down_count": d.get("f105", pd.Series(dtype=object)).map(_num),
            "turnover": d.get("f8", pd.Series(dtype=object)).map(_num),
            "leader": d.get("f128", pd.Series(dtype=object)).astype(str).replace({"nan": None, "None": None}),
            "leader_pct": d.get("f136", pd.Series(dtype=object)).map(_pct),
        }
    )
    out = out[out["name"] != ""].drop_duplicates(subset=["name"])
    return out


def compute_concept_metrics(raw: pd.DataFrame, source: str = "ths") -> pd.DataFrame:
    """原始宽表 -> 排名、百分位、轮动强度。返回按轮动排名升序的 DataFrame。"""
    df = raw.copy()
    num_cols = [
        "pct_1d", "ret_5d", "ret_10d", "ret_20d", "net_flow_1d", "net_flow_5d",
        "net_flow_10d", "net_flow_20d", "inflow_1d", "outflow_1d", "index_value",
        "company_count", "up_count", "down_count", "turnover", "leader_pct",
    ]
    for c in num_cols:
        if c not in df.columns:
            df[c] = np.nan
        df[c] = pd.to_numeric(df[c], errors="coerce")
    if "board_code" not in df.columns:
        df["board_code"] = None
    if "leader" not in df.columns:
        df["leader"] = None
    df = df[df["name"].notna() & (df["name"].astype(str).str.len() > 0)].copy()
    df = df.drop_duplicates(subset=["name"]).reset_index(drop=True)
    if len(df) < 20:
        raise ValueError(f"概念板块数量不足（{len(df)}）")

    df["special"] = df["name"].map(lambda n: 1 if _is_special(n) else 0).astype(int)

    def pct_rank(s: pd.Series) -> pd.Series:
        return s.rank(pct=True, method="average") * 100.0

    def min_rank(s: pd.Series) -> pd.Series:
        return s.rank(ascending=False, method="min")

    has20 = bool(df["ret_20d"].notna().sum() >= max(10, int(0.5 * len(df))))
    p1 = pct_rank(df["pct_1d"])
    p5 = pct_rank(df["ret_5d"])
    p10 = pct_rank(df["ret_10d"])
    p20 = pct_rank(df["ret_20d"]) if has20 else p10.copy()

    df["rank_1d"] = min_rank(df["pct_1d"])
    df["rank_5d"] = min_rank(df["ret_5d"])
    df["rank_10d"] = min_rank(df["ret_10d"])
    df["rank_20d"] = min_rank(df["ret_20d"]) if has20 else np.nan

    df["flow_rank_1d"] = min_rank(df["net_flow_1d"])
    df["flow_rank_5d"] = min_rank(df["net_flow_5d"])
    df["flow_rank_10d"] = min_rank(df["net_flow_10d"])

    accel = 50.0 + (p5 - p20) / 2.0
    df["rotation_score"] = (0.35 * p5 + 0.25 * p10 + 0.15 * p20 + 0.15 * accel + 0.10 * p1).round(2)
    df["rotation_rank"] = min_rank(df["rotation_score"])

    if has20:
        df["rotation_delta"] = df["rank_20d"] - df["rank_5d"]
    else:
        df["rotation_delta"] = df["rank_10d"] - df["rank_5d"]

    # 整数列：避免 float 排名写入；缺失保持 None
    for col in ("rank_1d", "rank_5d", "rank_10d", "rank_20d", "flow_rank_1d", "flow_rank_5d", "flow_rank_10d", "rotation_rank", "rotation_delta"):
        df[col] = df[col].round().astype("Int64")

    out = df.reindex(columns=list(CONCEPT_DB_COLUMNS))
    out = out.sort_values(["rotation_rank", "name"]).reset_index(drop=True)
    out.attrs["has20"] = has20
    out.attrs["source"] = source
    return out


def save_concepts(conn: sqlite3.Connection, trade_date: str, metrics: pd.DataFrame) -> int:
    cols = list(CONCEPT_DB_COLUMNS)
    sql = (
        f"INSERT OR REPLACE INTO concept_daily (trade_date, {','.join(cols)}, updated_at) "
        f"VALUES ({','.join(['?'] * (len(cols) + 2))})"
    )
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rows = []
    for rec in metrics.to_dict("records"):
        vals = [trade_date]
        for c in cols:
            v = rec.get(c)
            if c in ("rank_1d", "rank_5d", "rank_10d", "rank_20d", "flow_rank_1d", "flow_rank_5d", "flow_rank_10d", "rotation_rank", "rotation_delta"):
                vals.append(None if pd.isna(v) else int(v))
            elif c == "special":
                vals.append(int(v or 0))
            elif c in ("name", "board_code", "leader"):
                vals.append(None if (v is None or (isinstance(v, float) and np.isnan(v))) else str(v))
            else:
                vals.append(None if pd.isna(v) else float(v))
        vals.append(now)
        rows.append(tuple(vals))
    conn.execute("DELETE FROM concept_daily WHERE trade_date=?", (trade_date,))
    conn.executemany(sql, rows)
    conn.commit()
    return len(rows)


def refresh_concepts(
    conn: sqlite3.Connection,
    trade_date: str | None = None,
    *,
    progress: Progress = _noop,
) -> dict:
    """抓取并保存指定交易日概念板块快照。THS 主源 + 东财降级源。"""
    started = time.time()
    trade_date = trade_date or store.get_meta(conn, "latest_trade_date") or store.max_bar_date(conn)
    if not trade_date:
        raise RuntimeError("缺少交易日，请先更新行情")

    ths_error: str | None = None
    raw: pd.DataFrame | None = None
    source = "ths"
    try:
        frames: dict[str, pd.DataFrame] = {}
        for i, sym in enumerate(THS_SYMBOLS):
            if i:
                time.sleep(1.0)  # 对同花顺匿名访问限频
            frames[sym] = providers.fetch_concept_flow_ths(sym)
        raw = normalize_ths(frames)
        if len(raw) < 50:
            raise ValueError(f"同花顺概念条数不足({len(raw)})")
    except Exception as exc:  # noqa: BLE001
        ths_error = f"{type(exc).__name__}: {exc}"
        progress(f"      同花顺概念板块抓取失败，降级东财：{ths_error[:110]}")
        source = "eastmoney_fallback"
        raw = normalize_em(providers.fetch_concept_boards_em())

    metrics = compute_concept_metrics(raw, source=source)
    n = save_concepts(conn, trade_date, metrics)
    has20 = bool(metrics.attrs.get("has20", False))
    summary = {
        "trade_date": trade_date,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": source,
        "source_label": THS_SOURCE_LABEL if source == "ths" else EM_SOURCE_LABEL,
        "board_count": int(n),
        "theme_count": int((metrics["special"] == 0).sum()),
        "special_count": int((metrics["special"] == 1).sum()),
        "ret20_available": has20,
        "rotation_formula": "35%×5日涨幅分位 + 25%×10日涨幅分位 + 15%×20日涨幅分位 + 15%×加速度分位(50+(5日分位-20日分位)/2) + 10%×当日涨幅分位"
        if has20
        else "降级源无20日：20日分位以10日分位代理（35%×5日 + 25%×10日 + 15%×10日 + 15%加速度(5日vs10日) + 10%当日）",
        "ths_error": ths_error,
        "elapsed_sec": round(time.time() - started, 1),
    }
    store.set_meta(conn, "concept_summary", summary)
    store.set_meta(conn, "concept_trade_date", trade_date)
    conn.commit()
    progress(
        f"      概念板块 {n} 个（主题 {summary['theme_count']} / 风格情绪 {summary['special_count']}），"
        f"来源={source}，20日={'可用' if has20 else '缺失(10日代理)'}，耗时 {summary['elapsed_sec']}s"
    )
    return summary


def load_concepts(conn: sqlite3.Connection, trade_date: str) -> pd.DataFrame:
    return pd.read_sql_query(
        "SELECT * FROM concept_daily WHERE trade_date=? ORDER BY rotation_rank", conn, params=(trade_date,)
    )


def _f(v, nd: int = 2):
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    return round(float(v), nd)


def _i(v):
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    return int(v)


def _board_record(row: pd.Series) -> dict:
    """前端紧凑字段（与 review/build_web 一致）。"""
    leader = row.get("leader")
    if leader is None or (isinstance(leader, float) and np.isnan(leader)) or str(leader) in ("", "nan", "None"):
        leader = None
    code = row.get("board_code")
    if code is None or (isinstance(code, float) and np.isnan(code)) or str(code) in ("", "nan", "None"):
        code = None
    return {
        "n": str(row["name"]),
        "c": None if code is None else str(code),
        "p1": _f(row.get("pct_1d"), 2),
        "r5": _f(row.get("ret_5d"), 2),
        "r10": _f(row.get("ret_10d"), 2),
        "r20": _f(row.get("ret_20d"), 2),
        "k1": _i(row.get("rank_1d")),
        "k5": _i(row.get("rank_5d")),
        "k10": _i(row.get("rank_10d")),
        "k20": _i(row.get("rank_20d")),
        "nf1": _f(row.get("net_flow_1d"), 2),
        "nf5": _f(row.get("net_flow_5d"), 2),
        "nf10": _f(row.get("net_flow_10d"), 2),
        "nf20": _f(row.get("net_flow_20d"), 2),
        "fk1": _i(row.get("flow_rank_1d")),
        "fk5": _i(row.get("flow_rank_5d")),
        "fk10": _i(row.get("flow_rank_10d")),
        "rot": _f(row.get("rotation_score"), 1),
        "rr": _i(row.get("rotation_rank")),
        "dlt": _i(row.get("rotation_delta")),
        "idx": _f(row.get("index_value"), 2),
        "cnt": _i(row.get("company_count")),
        "up": _i(row.get("up_count")),
        "dn": _i(row.get("down_count")),
        "to": _f(row.get("turnover"), 2),
        "ld": leader,
        "lp": _f(row.get("leader_pct"), 2),
        "sp": bool(int(row.get("special") or 0)),
    }


def _top(records: list[dict], key: str, *, reverse: bool = True, n: int = 8) -> list[dict]:
    def val(x):
        v = x.get(key)
        return -1e18 if v is None else v
    return sorted([r for r in records if r.get(key) is not None], key=val, reverse=reverse)[:n]


def build_sector_review(conn: sqlite3.Connection, trade_date: str | None = None) -> dict:
    trade_date = trade_date or store.get_meta(conn, "latest_trade_date") or store.max_bar_date(conn)
    if not trade_date:
        return {"available": False, "reason": "无交易日数据"}
    df = load_concepts(conn, trade_date)
    if df.empty:
        raw_err = store.get_meta(conn, "concept_summary")
        hint = ""
        if raw_err:
            try:
                j = json.loads(raw_err)
                if j.get("ths_error"):
                    hint = f"（同花顺异常：{j['ths_error'][:120]}）"
            except Exception:  # noqa: BLE001
                pass
        return {
            "available": False,
            "date": trade_date,
            "reason": "当日概念板块数据尚未生成或抓取失败，下个刷新周期会重试。" + hint,
        }
    summary = {}
    raw = store.get_meta(conn, "concept_summary")
    if raw:
        try:
            summary = json.loads(raw)
        except Exception:  # noqa: BLE001
            summary = {}

    records = [_board_record(row) for _, row in df.iterrows()]
    theme = [r for r in records if not r["sp"]]
    base = theme if len(theme) >= 10 else records
    has20 = bool(df["ret_20d"].notna().sum() >= max(10, int(0.5 * len(df))))
    source = summary.get("source") or ("ths" if has20 else "eastmoney_fallback")
    source_label = summary.get("source_label") or (THS_SOURCE_LABEL if source == "ths" else EM_SOURCE_LABEL)

    top_gainers = _top(base, "p1", n=8)
    top_fund_flow = _top(base, "nf1", n=8)
    top_fund_flow_5d = _top(base, "nf5", n=8)
    top_rotation = sorted([r for r in base if r.get("rr") is not None], key=lambda r: r["rr"])[:8]
    top_acceleration = _top(base, "dlt", n=8)

    notes = [
        f"数据源：{source_label}；数据日 {trade_date}。",
        "轮动强度（0~100）：35%×5日涨幅分位 + 25%×10日涨幅分位 + 15%×20日涨幅分位 + 15%×加速度分位 + 10%×当日涨幅分位；加速度分位=50+(5日分位-20日分位)/2。",
        "名次变化（5→20日）= 20日涨幅名次 − 5日涨幅名次，正数表示短周期名次提升。",
        "资金净额口径：同花顺“资金净额”（亿元）；降级源为东财“主力净额”（亿元）。不同数据源概念划分与口径不同，不直接混比。",
        "风格/情绪/事件类板块（昨日涨停、连板、高股息、融资融券等）默认从榜单剔除，可在下方勾选查看。",
        "概念板块成分重叠，排名与资金流仅为研究参考，不构成推荐或买卖建议。",
    ]
    if not has20:
        notes.insert(3, "本次为东财降级源：无 20 日涨跌幅与 20 日资金流，轮动强度以 10 日分位代理，20日列显示为空。")
        notes.append("东财降级源不含“20日涨跌幅”，页面“20日”列为空，名次变化为 10日名次−5日名次。")

    return {
        "available": True,
        "date": trade_date,
        "source": source,
        "source_label": source_label,
        "board_count": int(len(records)),
        "theme_count": int(len(theme)),
        "special_count": int(len(records) - len(theme)),
        "ret20_available": has20,
        "rotation_formula": summary.get("rotation_formula") or "",
        "top_gainers": top_gainers,
        "top_fund_flow": top_fund_flow,
        "top_fund_flow_5d": top_fund_flow_5d,
        "top_rotation": top_rotation,
        "top_acceleration": top_acceleration,
        "boards": records,
        "notes": notes,
    }
