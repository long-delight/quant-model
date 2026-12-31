"""外部数据自动抓取（v0.18）：把 v0.17 的手动 CSV 导入升级为规则化自动管道。

规则（config/data_rules.json）定义每个数据集的：数据源、抓取范围、增量窗口、
频率上限、限速与失败策略。所有数据集独立抓取、任一失败保留旧缓存（keep_old）；
抓取结果写入与 CSV 导入相同的 imported_data 表，因子读取路径完全复用
（quantlab.imports.attach_imported_columns），权重按有效覆盖自动降级。

数据源与字段映射见 config/data_rules.json 的 fields_map / pit_note。
"""
from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import requests

from .data import store
from .imports import DATASET_SPECS, import_rows, imp_column  # noqa: F401 (re-export 方便外部使用)
from .timeutil import now_str

RULES_PATH = Path(__file__).resolve().parent.parent / "config" / "data_rules.json"

_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
_EM_DC = "https://datacenter-web.eastmoney.com/api/data/v1/get"


def load_rules() -> dict:
    if RULES_PATH.exists():
        try:
            return json.loads(RULES_PATH.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            pass
    return {"version": "none", "policy": {}, "datasets": {}}


def _state(conn) -> dict:
    raw = store.get_meta(conn, "autodata_state")
    try:
        return json.loads(raw) if raw else {}
    except Exception:  # noqa: BLE001
        return {}


def _save_state(conn, st: dict) -> None:
    store.set_meta(conn, "autodata_state", json.dumps(st, ensure_ascii=False))
    conn.commit()


def _should_fetch(conn, dataset: str, rules: dict) -> bool:
    """refresh_interval_hours 频率上限：距上次成功抓取不足间隔则跳过（keep_old 语义）。"""
    ds_rules = (rules.get("datasets") or {}).get(dataset) or {}
    hours = float(ds_rules.get("refresh_interval_hours") or 0)
    if hours <= 0:
        return True
    st = _state(conn)
    last = (st.get(dataset) or {}).get("last_success")
    if not last:
        return True
    try:
        dt = datetime.fromisoformat(last)
        return (datetime.now() - dt).total_seconds() >= hours * 3600
    except Exception:  # noqa: BLE001
        return True


def _em_dc_get(session: requests.Session, params: dict, policy: dict) -> dict | None:
    """东财 datacenter GET，带重试；失败返回 None（由调用方决定降级）。"""
    retries = int(policy.get("max_retries") or 2)
    timeout = float(policy.get("timeout_sec") or 15)
    for i in range(retries + 1):
        try:
            r = session.get(_EM_DC, params=params, headers=_UA, timeout=timeout)
            if r.status_code != 200:
                time.sleep(0.6 + i)
                continue
            d = r.json()
            if not d.get("success"):
                return None
            return d.get("result") or {}
        except Exception:  # noqa: BLE001
            time.sleep(0.6 + i)
    return None


def _sina_get(session: requests.Session, url: str, policy: dict) -> Any | None:
    retries = int(policy.get("max_retries") or 2)
    timeout = float(policy.get("timeout_sec") or 15)
    for i in range(retries + 1):
        try:
            r = session.get(url, headers=_UA, timeout=timeout)
            if r.status_code == 200 and r.text.strip():
                return r.json()
            time.sleep(0.6 + i)
        except Exception:  # noqa: BLE001
            time.sleep(0.6 + i)
    return None


def _trading_dates(conn, limit_days: int | None = None) -> list[str]:
    sql = "SELECT DISTINCT trade_date FROM daily_bars ORDER BY trade_date DESC"
    if limit_days:
        sql += f" LIMIT {int(limit_days)}"
    rows = conn.execute(sql).fetchall()
    return sorted(str(r[0]) for r in rows)


# ---------------------------------------------------------------------- moneyflow
def _sina_prefix(code: str) -> str | None:
    """仅股票有新浪资金流：6→sh，0/3→sz；ETF（5/1）、B股/北交所（2/4/8/9）不抓。"""
    if code.startswith("6"):
        return "sh"
    if code.startswith(("0", "3")):
        return "sz"
    return None


def fetch_moneyflow(conn, rules: dict, progress: Callable[[str], None] = print) -> dict:
    ds = (rules.get("datasets") or {}).get("moneyflow") or {}
    if not ds.get("enabled", True):
        return {"status": "disabled"}
    if not _should_fetch(conn, "moneyflow", rules):
        return {"status": "skipped_fresh"}
    policy = rules.get("policy") or {}
    interval = float(policy.get("request_interval_sec") or 0.12)
    max_symbols = int(ds.get("max_symbols") or 1000)
    history_days = int(ds.get("history_days") or 100)
    max_runtime = float(ds.get("max_runtime_sec") or 600)

    started = time.time()
    session = requests.Session()
    # 候选池：最新交易日打分池中的 A 股（按综合分降序，取前 max_symbols）
    rows = conn.execute(
        "SELECT s.code, MAX(CAST(s.composite AS REAL)) AS sc FROM scores s "
        "WHERE s.trade_date=(SELECT MAX(trade_date) FROM scores) GROUP BY s.code ORDER BY sc DESC"
    ).fetchall()
    symbols: list[str] = []
    for r in rows:
        code = str(r["code"])
        if _sina_prefix(code) and len(symbols) < max_symbols:
            symbols.append(code)
    if not symbols:
        return {"status": "no_pool"}

    # 增量：已抓到最新交易日附近的股票跳过
    latest_bar = _trading_dates(conn, 1)
    latest_bar = latest_bar[-1] if latest_bar else None
    have: dict[str, str] = {}
    if latest_bar:
        for r in conn.execute(
            "SELECT code, MAX(trade_date) AS mx FROM imported_data WHERE dataset='moneyflow' GROUP BY code"
        ):
            have[str(r["code"])] = str(r["mx"])
    stale = [c for c in symbols if have.get(c, "") < latest_bar]
    if not stale:
        st = _state(conn)
        st.setdefault("moneyflow", {})["last_success"] = now_str()
        _save_state(conn, st)
        return {"status": "up_to_date", "symbols": len(symbols)}

    n_rows = 0
    ok_codes = 0
    failed = 0
    for code in stale:
        if time.time() - started > max_runtime:
            progress(f"[moneyflow] 运行时预算用尽，本轮完成 {ok_codes}/{len(stale)}")
            break
        pref = _sina_prefix(code)
        url = (
            "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
            f"MoneyFlow.ssl_qsfx_lscjfb?page=1&num={history_days}&sort=opendate&asc=0&daima={pref}{code}"
        )
        data = _sina_get(session, url, policy)
        if not data or not isinstance(data, list):
            failed += 1
            time.sleep(interval)
            continue
        rows_out: list[dict] = []
        for item in data:
            d = str(item.get("opendate") or "")[:10]
            if not d:
                continue
            try:
                r0 = float(item.get("r0_net") or 0)
                r1 = float(item.get("r1_net") or 0)
                main = r0 + r1
                amount = sum(float(item.get(k) or 0) for k in ("r0", "r1", "r2", "r3"))
                ratio = item.get("ratioamount")
                main_pct = float(ratio) * 100 if ratio not in (None, "") else None
            except (TypeError, ValueError):
                continue
            vals: dict[str, float] = {"main_net": main, "amount": amount}
            vals["super_net"] = r0
            vals["big_net"] = r1
            if main_pct is not None:
                vals["main_pct"] = main_pct
            rows_out.append({"code": code, "trade_date": d, "values": vals})
        if rows_out:
            import_rows(conn, "moneyflow", rows_out)
            n_rows += len(rows_out)
            ok_codes += 1
        time.sleep(interval)
    st = _state(conn)
    st.setdefault("moneyflow", {}).update(
        {"last_success": now_str(), "symbols": ok_codes, "failed": failed, "rows": n_rows}
    )
    _save_state(conn, st)
    return {"status": "ok", "symbols": ok_codes, "failed": failed, "rows": n_rows}


# ---------------------------------------------------------------------- lhb / margin（EM datacenter）
def _fetch_lhb(conn, rules: dict, progress) -> dict:
    ds = (rules.get("datasets") or {}).get("lhb") or {}
    if not ds.get("enabled", True):
        return {"status": "disabled"}
    if not _should_fetch(conn, "lhb", rules):
        return {"status": "skipped_fresh"}
    policy = rules.get("policy") or {}
    session = requests.Session()
    st = _state(conn)
    last_src = (st.get("lhb") or {}).get("last_source_date")
    if last_src:
        start = datetime.fromisoformat(last_src) + timedelta(days=1)
    else:
        start = date.today() - timedelta(days=int(ds.get("backfill_days") or 250))
    end = date.today() - timedelta(days=1)  # 当日榜单盘后才完整
    n_rows = 0
    dates_done = 0
    cur = start
    while cur <= end:
        d = cur.isoformat()
        page = 1
        merged: dict[str, dict] = {}
        while True:
            res = _em_dc_get(
                session,
                {
                    "reportName": "RPT_DAILYBILLBOARD_DETAILSNEW",
                    "columns": "ALL",
                    "filter": f"(TRADE_DATE='{d}')",
                    "pageSize": 500,
                    "pageNumber": page,
                    "source": "WEB",
                    "client": "WEB",
                },
                policy,
            )
            if not res:
                break
            data = res.get("data") or []
            for item in data:
                code = str(item.get("SECURITY_CODE") or "")
                if len(code) != 6 or not code.isdigit():
                    continue
                rec = merged.setdefault(code, {"net_buy": 0.0, "buy": 0.0, "sell": 0.0, "reasons": []})
                for src, key in (("BILLBOARD_NET_AMT", "net_buy"), ("BILLBOARD_BUY_AMT", "buy"), ("BILLBOARD_SELL_AMT", "sell")):
                    v = item.get(src)
                    if isinstance(v, (int, float)):
                        rec[key] += float(v)
                why = str(item.get("EXPLANATION") or "").strip()
                if why and why not in rec["reasons"]:
                    rec["reasons"].append(why)
            if page >= (res.get("pages") or 1):
                break
            page += 1
        if merged:
            rows_out = [
                {
                    "code": code,
                    "trade_date": d,
                    "values": {
                        "net_buy": rec["net_buy"],
                        "buy": rec["buy"],
                        "sell": rec["sell"],
                        "reason": "; ".join(rec["reasons"][:3])[:200],
                    },
                }
                for code, rec in merged.items()
            ]
            import_rows(conn, "lhb", rows_out)
            n_rows += len(rows_out)
            dates_done += 1
            st.setdefault("lhb", {})["last_source_date"] = d
            _save_state(conn, st)
        cur += timedelta(days=1)
    st = _state(conn)
    st.setdefault("lhb", {}).update({"last_success": now_str(), "rows_added": n_rows, "dates": dates_done})
    _save_state(conn, st)
    return {"status": "ok", "rows": n_rows, "dates": dates_done}


def _fetch_margin(conn, rules: dict, progress) -> dict:
    ds = (rules.get("datasets") or {}).get("margin") or {}
    if not ds.get("enabled", True):
        return {"status": "disabled"}
    if not _should_fetch(conn, "margin", rules):
        return {"status": "skipped_fresh"}
    policy = rules.get("policy") or {}
    session = requests.Session()
    shift = int(ds.get("pit_shift_days") or 1)  # T 日数据 T+1 开市前公布
    st = _state(conn)
    last_src = (st.get("margin") or {}).get("last_source_date")
    if last_src:
        start = datetime.fromisoformat(last_src) + timedelta(days=1)
    else:
        start = date.today() - timedelta(days=int(ds.get("backfill_days") or 130))
    end = date.today() - timedelta(days=1)
    n_rows = 0
    dates_done = 0
    cur = start
    while cur <= end:
        d = cur.isoformat()
        page = 1
        rows_out: list[dict] = []
        while True:
            res = _em_dc_get(
                session,
                {
                    "reportName": "RPTA_WEB_RZRQ_GGMX",
                    "columns": "ALL",
                    "filter": f"(DATE='{d}')",
                    "pageSize": 5000,
                    "pageNumber": page,
                    "sortColumns": "SCODE",
                    "sortTypes": 1,
                },
                policy,
            )
            if not res:
                break
            for item in res.get("data") or []:
                code = str(item.get("SCODE") or "")
                if len(code) != 6 or not code.isdigit():
                    continue
                vals: dict[str, float] = {}
                for src, key in (("RZYE", "margin_balance"), ("RZMRE", "margin_buy"), ("RQYE", "short_balance")):
                    v = item.get(src)
                    if isinstance(v, (int, float)):
                        vals[key] = float(v)
                if vals:
                    rows_out.append({"code": code, "trade_date": d, "values": vals})
            if page >= (res.get("pages") or 1):
                break
            page += 1
        if rows_out:
            # PIT：入库日期平移 pit_shift_days（因子按"数据可用日"读取）
            shifted = (datetime.fromisoformat(d) + timedelta(days=shift)).date().isoformat()
            for r in rows_out:
                r["trade_date"] = shifted
            import_rows(conn, "margin", rows_out)
            n_rows += len(rows_out)
            dates_done += 1
            st.setdefault("margin", {})["last_source_date"] = d
            _save_state(conn, st)
        cur += timedelta(days=1)
    st = _state(conn)
    st.setdefault("margin", {}).update({"last_success": now_str(), "rows_added": n_rows, "dates": dates_done})
    _save_state(conn, st)
    return {"status": "ok", "rows": n_rows, "dates": dates_done}


# ---------------------------------------------------------------------- finance
def _quarter_ends(n: int) -> list[str]:
    """最近 n 个已结束的报告期（不含当前未披露完的季度）。"""
    out: list[str] = []
    today = date.today()
    y, m = today.year, today.month
    q_month = ((m - 1) // 3) * 3 + 3  # 当前季度的结束月
    for _ in range(n):
        q_month -= 3
        if q_month <= 0:
            q_month += 12
            y -= 1
        day = {3: 31, 6: 30, 9: 30, 12: 31}[q_month]
        out.append(f"{y}-{q_month:02d}-{day}")
    return sorted(out)


def _fetch_finance(conn, rules: dict, progress) -> dict:
    ds = (rules.get("datasets") or {}).get("finance") or {}
    if not ds.get("enabled", True):
        return {"status": "disabled"}
    if not _should_fetch(conn, "finance", rules):
        return {"status": "skipped_fresh"}
    policy = rules.get("policy") or {}
    session = requests.Session()
    quarters = _quarter_ends(int(ds.get("quarters") or 8))
    n_rows = 0
    for qd in quarters:
        page = 1
        rows_out: list[dict] = []
        while True:
            res = _em_dc_get(
                session,
                {
                    "reportName": "RPT_LICO_FN_CPD",
                    "columns": "ALL",
                    "filter": f"(REPORTDATE='{qd}')",
                    "pageSize": 500,
                    "pageNumber": page,
                },
                policy,
            )
            if not res:
                break
            for item in res.get("data") or []:
                code = str(item.get("SECURITY_CODE") or "")
                if len(code) != 6 or not code.isdigit():
                    continue
                ann = str(item.get("NOTICE_DATE") or item.get("UPDATE_DATE") or "")[:10]
                vals: dict[str, Any] = {}
                if ann:
                    vals["ann_date"] = ann
                vals["report_date"] = qd
                for src, key in (("SJLTZ", "profit_yoy"), ("YSTZ", "revenue_yoy"), ("WEIGHTAVG_ROE", "roe"), ("BASIC_EPS", "eps")):
                    v = item.get(src)
                    if isinstance(v, (int, float)):
                        vals[key] = float(v)
                if len(vals) > 1:
                    rows_out.append({"code": code, "trade_date": qd, "values": vals})
            if page >= (res.get("pages") or 1):
                break
            page += 1
        if rows_out:
            import_rows(conn, "finance", rows_out)
            n_rows += len(rows_out)
    st = _state(conn)
    st.setdefault("finance", {}).update({"last_success": now_str(), "rows_added": n_rows, "quarters": quarters})
    _save_state(conn, st)
    return {"status": "ok", "rows": n_rows, "quarters": len(quarters)}


# ---------------------------------------------------------------------- concept_history
def backfill_concept_history(conn, rules: dict, progress: Callable[[str], None] = print) -> dict:
    """离线回填概念板块历史：daily_bars 成分等权自算 1/5 日涨幅（CI 稳定、可重复）。"""
    ds = (rules.get("datasets") or {}).get("concept_history") or {}
    if not ds.get("enabled", True):
        return {"status": "disabled"}
    import pandas as pd

    backfill_days = int(ds.get("backfill_days") or 420)
    min_members = int(ds.get("min_members") or 5)
    members: dict[str, list[str]] = {}
    for r in conn.execute("SELECT board_name, code FROM board_members"):
        members.setdefault(str(r["board_name"]), []).append(str(r["code"]))
    members = {b: cs for b, cs in members.items() if len(set(cs)) >= min_members}
    if not members:
        return {"status": "no_members"}
    all_codes = sorted({c for cs in members.values() for c in cs})
    ph = ",".join("?" * len(all_codes))
    df = pd.read_sql_query(
        f"SELECT trade_date, code, close FROM daily_bars WHERE code IN ({ph}) ORDER BY trade_date",
        conn,
        params=tuple(all_codes),
    )
    if df.empty:
        return {"status": "no_bars"}
    dates = sorted(df["trade_date"].unique())[-backfill_days:]
    df = df[df["trade_date"].isin(dates)]
    pivot = df.pivot(index="trade_date", columns="code", values="close").sort_index()
    ret1 = pivot.pct_change(fill_method=None)
    ret5 = pivot / pivot.shift(5) - 1
    n_rows = 0
    rows: list[dict] = []
    for board, codes in members.items():
        cols = [c for c in dict.fromkeys(codes) if c in pivot.columns]
        if len(cols) < min_members:
            continue
        p1 = ret1[cols].mean(axis=1) * 100
        p5 = ret5[cols].mean(axis=1) * 100
        for d in dates:
            v5 = p5.get(d)
            v1 = p1.get(d)
            if pd.isna(v5) and pd.isna(v1):
                continue
            vals: dict[str, float] = {}
            if not pd.isna(v5):
                vals["pct_5d"] = round(float(v5), 4)
            if not pd.isna(v1):
                vals["pct_1d"] = round(float(v1), 4)
            if vals:
                rows.append({"code": board, "trade_date": d, "values": vals})
        if len(rows) >= 20000:
            n_rows += import_rows(conn, "concept_history", rows)
            rows = []
    if rows:
        n_rows += import_rows(conn, "concept_history", rows)
    # 真实快照镜像（覆盖同日回填值）
    mirrored = 0
    snap = conn.execute("SELECT MAX(trade_date) FROM concept_daily").fetchone()[0]
    if snap:
        mirror: list[dict] = []
        for r in conn.execute(
            "SELECT name, ret_5d, pct_1d, net_flow_5d, rank_5d FROM concept_daily WHERE trade_date=?", (snap,)
        ):
            vals: dict[str, float] = {}
            for col, key in (("ret_5d", "pct_5d"), ("pct_1d", "pct_1d"), ("net_flow_5d", "net_flow_5d"), ("rank_5d", "rank_5d")):
                v = r[col]
                if v is not None:
                    vals[key] = float(v)
            if "pct_5d" in vals:
                mirror.append({"code": str(r["name"]), "trade_date": str(snap), "values": vals})
        if mirror:
            mirrored = import_rows(conn, "concept_history", mirror)
    st = _state(conn)
    st.setdefault("concept_history", {}).update(
        {"last_success": now_str(), "backfilled": n_rows, "mirrored": mirrored, "snapshot_date": snap}
    )
    _save_state(conn, st)
    return {"status": "ok", "backfilled": n_rows, "mirrored": mirrored, "boards": len(members)}


# ---------------------------------------------------------------------- 编排
def run_autodata(conn, only: list[str] | None = None, progress: Callable[[str], None] = print) -> dict:
    """按规则抓取全部数据集；每个数据集独立、失败保留旧数据。返回摘要（并写入 meta）。"""
    rules = load_rules()
    policy = rules.get("policy") or {}
    order = [
        ("margin", _fetch_margin),
        ("lhb", _fetch_lhb),
        ("finance", _fetch_finance),
        ("moneyflow", fetch_moneyflow),
        ("concept_history", backfill_concept_history),
    ]
    summary: dict[str, dict] = {}
    for name, fn in order:
        if only and name not in only:
            continue
        t0 = time.time()
        try:
            res = fn(conn, rules, progress)
            res["elapsed_sec"] = round(time.time() - t0, 1)
            summary[name] = res
            progress(f"[autodata] {name}: {res.get('status')} {res.get('rows', res.get('backfilled', ''))} ({res['elapsed_sec']}s)")
        except Exception as exc:  # noqa: BLE001 —— 单数据集失败不阻断
            summary[name] = {"status": "error", "error": f"{type(exc).__name__}: {str(exc)[:160]}", "elapsed_sec": round(time.time() - t0, 1)}
            progress(f"[autodata] {name}: ERROR {summary[name]['error']}")
    meta = {
        "rules_version": rules.get("version"),
        "updated_at": now_str(),
        "datasets": summary,
        "degrade": policy.get("degrade", "keep_old"),
    }
    store.set_meta(conn, "autodata_summary", json.dumps(meta, ensure_ascii=False))
    conn.commit()
    return meta
