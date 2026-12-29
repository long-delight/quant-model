"""免费数据源适配层。

首版数据来源（均无需 API Key）：
- 交易日历：新浪（经 AKShare calendar_trade_date_hist_sina）
- A 股快照 / ETF 列表：新浪（stock_zh_a_spot_sina / fund_etf_category_sina）
- 日线（前复权）：腾讯行情（直接请求，带超时/重试/分段，避免单次 640 根上限）

说明：2026-12 实测东方财富 push2 接口在共享出口 IP 上容易被限流，因此首版
主链路不依赖东财 push2；东财接口仅保留为后续概念板块/涨停池的可选增强。
"""
from __future__ import annotations

import contextlib
import io
import json
import threading
import time
from datetime import date, datetime, timedelta
from typing import Any, Callable

import pandas as pd
import requests

from ..timeutil import today_bj

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
TENCENT_KLINE_URL = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"
TENCENT_WINDOW_DAYS = 850  # 约 560 个交易日，低于单次 640 根上限


class ProviderError(RuntimeError):
    """数据源不可用或返回异常。"""


_SESSION_LOCAL = threading.local()


def _session() -> requests.Session:
    """线程内复用 Session（连接池 + TLS 复用），并发拉取时显著降低握手开销。"""
    s = getattr(_SESSION_LOCAL, "session", None)
    if s is None:
        s = requests.Session()
        s.headers.update({"User-Agent": USER_AGENT, "Connection": "keep-alive"})
        _SESSION_LOCAL.session = s
    return s


def _retry(fn: Callable[[], Any], tries: int = 4, base_delay: float = 1.0) -> Any:
    last: Exception | None = None
    for i in range(tries):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - 网络层统一重试
            last = exc
            if i < tries - 1:
                time.sleep(base_delay * (1.5**i))
    raise ProviderError(f"重试 {tries} 次失败: {type(last).__name__}: {last}")


@contextlib.contextmanager
def _quiet_akshare():
    """AKShare 部分接口会打印 tqdm 进度条，统一静默。"""
    buf_out, buf_err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
        yield


# ---------------------------------------------------------------- 交易日历
def fetch_trade_calendar() -> list[str]:
    import akshare as ak

    def _call():
        with _quiet_akshare():
            df = ak.calendar_trade_date_hist_sina()
        dates = pd.to_datetime(df["trade_date"]).dt.strftime("%Y-%m-%d")
        dates = sorted(set(dates.tolist()))
        if not dates:
            raise ProviderError("交易日历为空")
        return dates

    return _retry(_call, tries=3)


# ---------------------------------------------------------------- 快照 / 列表
def _normalize_spot(df: pd.DataFrame) -> pd.DataFrame:
    rename = {
        "代码": "symbol",
        "名称": "name",
        "最新价": "price",
        "涨跌幅": "pct_chg",
        "成交量": "volume",
        "成交额": "amount",
        "今开": "open",
        "最高": "high",
        "最低": "low",
        "昨收": "prev_close",
    }
    df = df.rename(columns=rename)
    for col in ("price", "pct_chg", "volume", "amount", "open", "high", "low", "prev_close"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    df["symbol"] = df["symbol"].astype(str).str.strip().str.lower()
    df["code"] = df["symbol"].str[-6:]
    df["name"] = df["name"].astype(str).str.strip()
    keep = [
        c
        for c in (
            "symbol",
            "code",
            "name",
            "price",
            "pct_chg",
            "volume",
            "amount",
            "open",
            "high",
            "low",
            "prev_close",
        )
        if c in df.columns
    ]
    return df[keep].dropna(subset=["code", "name"]).drop_duplicates(subset=["code"])


def fetch_stock_spot_sina() -> pd.DataFrame:
    import akshare as ak

    def _call():
        with _quiet_akshare():
            df = ak.stock_zh_a_spot_sina()
        if df is None or df.empty:
            raise ProviderError("新浪 A 股快照为空")
        return _normalize_spot(df)

    return _retry(_call, tries=3, base_delay=1.5)


def _symbol_from_code(code: str) -> str:
    code = str(code).zfill(6)
    if code.startswith("6"):
        return "sh" + code
    if code.startswith(("4", "8", "9")):
        return "bj" + code
    return "sz" + code


def fetch_stock_list() -> pd.DataFrame:
    """A 股代码/名称列表（用于标的池与名称过滤）。

    主源：AKShare stock_info_a_code_name（一次请求，名称最新，含 ST 标记）；
    备用：新浪全市场快照（分页较多、偶发失败）。
    返回列包含 symbol/code/name/price/pct_chg/volume/amount；价格等字段后续
    由本地日线刷新覆盖，不依赖快照接口。
    """
    import akshare as ak

    def _primary():
        with _quiet_akshare():
            df = ak.stock_info_a_code_name()
        if df is None or df.empty:
            raise ProviderError("stock_info_a_code_name 为空")
        out = pd.DataFrame(
            {
                "code": df["code"].astype(str).str.strip().str.zfill(6),
                "name": df["name"].astype(str).str.strip(),
            }
        )
        out["symbol"] = out["code"].map(_symbol_from_code)
        for col in ("price", "pct_chg", "volume", "amount"):
            out[col] = float("nan")
        out = out[["symbol", "code", "name", "price", "pct_chg", "volume", "amount"]]
        return out.dropna(subset=["code", "name"]).drop_duplicates(subset=["code"])

    try:
        return _retry(_primary, tries=3, base_delay=1.0)
    except Exception as exc:  # noqa: BLE001
        try:
            return fetch_stock_spot_sina()
        except Exception as exc2:  # noqa: BLE001
            raise ProviderError(f"股票列表两个来源均失败: {exc}; fallback: {exc2}") from exc2


def fetch_etf_spot_sina() -> pd.DataFrame:
    import akshare as ak

    def _call():
        with _quiet_akshare():
            df = ak.fund_etf_category_sina(symbol="ETF基金")
        if df is None or df.empty:
            raise ProviderError("新浪 ETF 列表为空")
        return _normalize_spot(df)

    return _retry(_call, tries=3, base_delay=1.5)


# ---------------------------------------------------------------- 概念板块（同花顺 / 东财降级）
def fetch_concept_flow_ths(symbol: str = "即时") -> pd.DataFrame:
    """同花顺概念板块资金流排行（symbol ∈ 即时/3日排行/5日排行/10日排行/20日排行）。

    同花顺有匿名访问频率限制；调用方需间隔请求并做失败降级。
    """
    import akshare as ak

    def _call():
        with _quiet_akshare():
            df = ak.stock_fund_flow_concept_ths(symbol=symbol)
        if df is None or df.empty or "行业" not in df.columns:
            raise ProviderError(f"同花顺概念板块 {symbol} 返回为空")
        return df.reset_index(drop=True)

    return _retry(_call, tries=2, base_delay=2.5)


def fetch_concept_index_ths() -> pd.DataFrame:
    """同花顺概念板块索引（名称 + 详情页 code），一次请求返回全部概念。"""
    import akshare as ak

    def _call():
        with _quiet_akshare():
            df = ak.stock_board_concept_name_ths()
        if df is None or df.empty or not {"name", "code"}.issubset(df.columns):
            raise ProviderError("同花顺概念索引返回为空")
        out = df[["name", "code"]].copy()
        out["name"] = out["name"].astype(str).str.strip()
        out["code"] = out["code"].astype(str).str.strip()
        return out[out["name"] != ""].drop_duplicates(subset=["name"]).reset_index(drop=True)

    return _retry(_call, tries=2, base_delay=2.0)


THS_CONCEPT_DETAIL_URL = "http://q.10jqka.com.cn/gn/detail/code/{code}/page/{page}/"


def _to_float(v: str) -> float | None:
    s = str(v or "").strip().replace("%", "").replace(",", "")
    if s in ("", "-", "--", "None"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_concept_cons_html(text: str) -> list[dict]:
    """解析同花顺概念详情页「成分股涨跌排行榜」HTML（每页 10 只）。

    列顺序：序号/代码/名称/现价/涨跌幅/涨跌/涨速/换手/量比/振幅/成交额/流通股/流通市值/市盈率。
    """
    import re

    body = re.search(r"<tbody[^>]*>(.*?)</tbody>", text, re.S)
    if not body:
        return []
    out: list[dict] = []
    for row_html in re.findall(r"<tr[^>]*>(.*?)</tr>", body.group(1), re.S):
        cells = [re.sub(r"<[^>]+>", "", c).replace("&nbsp;", " ").strip()
                 for c in re.findall(r"<td[^>]*>(.*?)</td>", row_html, re.S)]
        if len(cells) < 5 or not re.fullmatch(r"\d{6}", cells[1]):
            continue
        out.append(
            {
                "rank": int(cells[0]) if cells[0].isdigit() else None,
                "code": cells[1],
                "name": cells[2] or None,
                "price": _to_float(cells[3]),
                "pct_1d": _to_float(cells[4]),
                "amount_label": cells[10] if len(cells) > 10 else None,
            }
        )
    return out


def fetch_concept_cons_ths(code: str, page: int = 1) -> list[dict]:
    """同花顺概念详情页成分股涨跌排行榜（每页 10 只，按当日涨跌幅降序）。"""
    url = THS_CONCEPT_DETAIL_URL.format(code=code, page=page)

    def _call():
        r = _session().get(
            url,
            timeout=20,
            headers={"Referer": f"http://q.10jqka.com.cn/gn/detail/code/{code}/"},
        )
        if r.status_code != 200:
            raise ProviderError(f"同花顺概念详情 HTTP {r.status_code}")
        r.encoding = "gbk"
        rows = parse_concept_cons_html(r.text)
        if not rows:
            raise ProviderError(f"同花顺概念详情 {code} 第{page}页未解析到成分股")
        return rows

    return _retry(_call, tries=2, base_delay=1.5)


EM_CONCEPT_FIELDS = (
    "f2,f3,f8,f12,f14,f20,f24,f25,f62,f104,f105,f109,f110,f128,f136,f140,"
    "f160,f164,f174,f184,f66,f69,f72,f75,f78,f81,f84,f87"
)


def fetch_concept_boards_em() -> pd.DataFrame:
    """东方财富概念板块列表（降级源）。

    字段口径（AKShare 源码与东财接口实测）：
      f3 今日涨跌幅 / f109 5日涨跌幅 / f160 10日涨跌幅 / f24 60日涨跌幅 / f25 年初至今
      f62 今日主力净额(元) / f164 5日主力净额 / f174 10日主力净额 / f184 今日主力净占比
      f128 领涨股 / f136 领涨股涨跌幅 / f104 上涨家数 / f105 下跌家数
    注意：此源无 20 日涨跌幅与 20 日资金流；轮动强度由 concepts.py 用 10 日代理并标注。
    """
    session = _session()
    rows: list[dict] = []
    total = None
    page = 1
    last_error: Exception | None = None
    while page <= 20:
        params = {
            "pn": page,
            "pz": 100,
            "po": 1,
            "np": 1,
            "ut": "b2884a393a59ad64002292a3e90d46a5",
            "fltt": 2,
            "invt": 2,
            "fid0": "f62",
            "fs": "m:90 t:3",
            "stat": "1",
            "fields": EM_CONCEPT_FIELDS,
            "rt": "52975239",
        }

        def _call(p=params):
            resp = session.get(
                "https://push2.eastmoney.com/api/qt/clist/get",
                params=p,
                headers={"Referer": "https://quote.eastmoney.com/"},
                timeout=15,
            )
            resp.raise_for_status()
            payload = resp.json()
            data = payload.get("data") or {}
            diff = data.get("diff") or []
            if not diff:
                raise ProviderError("东财概念板块列表为空或被限流")
            return int(data.get("total") or 0), diff

        try:
            total_i, diff = _retry(_call, tries=3, base_delay=2.0)
        except ProviderError as exc:
            last_error = exc
            break
        if not isinstance(diff, list) or len(diff) == 0:
            break
        total = total_i if total is None else total
        rows.extend(diff)
        if total and len(rows) >= total:
            break
        page += 1
        time.sleep(0.45)
    df = pd.DataFrame(rows).drop_duplicates(subset=["f12"])
    if len(df) < 50:
        raise ProviderError(f"东财概念板块降级失败: {last_error or '数据不足'}")
    return df


# ---------------------------------------------------------------- 日线（腾讯）
def _parse_date(value: str | date | datetime) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    s = str(value).strip().replace("/", "-")
    if len(s) == 8 and s.isdigit():
        return datetime.strptime(s, "%Y%m%d").date()
    return datetime.strptime(s[:10], "%Y-%m-%d").date()


def _tencent_window(
    session: requests.Session,
    symbol: str,
    begin: date,
    end: date,
    timeout: float = 12.0,
) -> list[list[Any]]:
    params = {
        "_var": "kline_dayqfq",
        "param": f"{symbol},day,{begin.isoformat()},{end.isoformat()},640,qfq",
        "r": "0.8205512681390605",
    }
    resp = session.get(TENCENT_KLINE_URL, params=params, timeout=timeout)
    resp.raise_for_status()
    text = resp.text
    pos = text.find("=")
    if pos < 0:
        raise ProviderError(f"腾讯返回格式异常: {text[:80]!r}")
    payload = json.loads(text[pos + 1 :])
    data = (payload.get("data") or {}).get(symbol)
    if not data:
        return []
    rows = data.get("qfqday") or data.get("day") or []
    return rows


def _row_to_bar(row: list[Any]) -> tuple | None:
    """腾讯 K 线行 -> (trade_date, open, high, low, close, volume, amount, turnover)."""
    try:
        d = str(row[0])[:10]
        open_ = float(row[1])
        close = float(row[2])
        high = float(row[3])
        low = float(row[4])
        volume_hand = float(row[5])          # 手
        turnover_pct = float(row[7]) if row[7] not in ("", None) else 0.0  # %
        amount_wan = float(row[8]) if row[8] not in ("", None) else 0.0    # 万元
    except (ValueError, TypeError, IndexError):
        return None
    if close <= 0:
        return None
    return (
        d,
        open_,
        high,
        low,
        close,
        volume_hand * 100.0,          # 股
        amount_wan * 10000.0,         # 元
        turnover_pct / 100.0,         # 小数
    )


def fetch_tencent_daily(
    symbol: str,
    start_date: str | date,
    end_date: str | date,
    timeout: float = 12.0,
    tries: int = 4,
) -> list[tuple]:
    """拉取前复权日线，返回按日期升序的标准化行。

    失败时抛出 ProviderError；调用方按标的记录失败，不静默填充。
    """
    start_d = _parse_date(start_date)
    end_d = _parse_date(end_date)
    if start_d > end_d:
        return []
    session = _session()
    bars: dict[str, tuple] = {}
    cursor = start_d
    while cursor <= end_d:
        window_end = min(end_d, cursor + timedelta(days=TENCENT_WINDOW_DAYS - 1))

        def _call(begin=cursor, finish=window_end):
            return _tencent_window(session, symbol, begin, finish, timeout=timeout)

        try:
            rows = _retry(_call, tries=tries, base_delay=0.8)
        except ProviderError:
            raise
        for row in rows:
            bar = _row_to_bar(row)
            if bar and cursor.isoformat() <= bar[0] <= window_end.isoformat():
                bars[bar[0]] = bar
        cursor = window_end + timedelta(days=1)
    return [bars[d] for d in sorted(bars)]


def fetch_tencent_index_daily(
    symbol: str = "sh000300",
    start_date: str | date = "2022-09-01",
    end_date: str | date | None = None,
    timeout: float = 12.0,
    tries: int = 3,
) -> list[tuple[str, float]]:
    """拉取指数日线收盘价（默认沪深300 sh000300），返回 [(trade_date, close)]。

    指数不受前复权影响；沿用腾讯 K 线接口的分段窗口（≤850 日历日，规避单次 640 根上限）。
    仅用于回测/胜率的基准，不参与个股打分。
    """
    start_d = _parse_date(start_date)
    end_d = _parse_date(end_date or today_bj())
    if start_d > end_d:
        return []
    session = _session()
    rows_by_date: dict[str, float] = {}
    cursor = start_d
    while cursor <= end_d:
        window_end = min(end_d, cursor + timedelta(days=TENCENT_WINDOW_DAYS - 1))

        def _call(begin=cursor, finish=window_end):
            return _tencent_window(session, symbol, begin, finish, timeout=timeout)

        rows = _retry(_call, tries=tries, base_delay=0.8)
        for row in rows:
            try:
                d = str(row[0])[:10]
                close = float(row[2])
            except (ValueError, TypeError, IndexError):
                continue
            if close > 0 and cursor.isoformat() <= d <= window_end.isoformat():
                rows_by_date[d] = close
        cursor = window_end + timedelta(days=1)
    if not rows_by_date:
        raise ProviderError(f"指数 {symbol} 未返回数据（{start_d} ~ {end_d}）")
    return [(d, rows_by_date[d]) for d in sorted(rows_by_date)]
