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
import random
import re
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
    """数据源不可用或返回异常。

    kind 用于区分错误类别（便于调用方决定是否重试与前端标注）：
    parse_empty（页面正常但解析不到数据，确定性、不重试）/ blocked（限流或反爬验证页）/
    network（超时、连接失败等网络层错误）/ http（非 200 状态）/ provider（其他数据源异常）。
    """

    def __init__(self, message: str = "", *, kind: str = "provider"):
        super().__init__(message)
        self.kind = kind


_SESSION_LOCAL = threading.local()


def _session() -> requests.Session:
    """线程内复用 Session（连接池 + TLS 复用），并发拉取时显著降低握手开销。"""
    s = getattr(_SESSION_LOCAL, "session", None)
    if s is None:
        s = requests.Session()
        s.headers.update({"User-Agent": USER_AGENT, "Connection": "keep-alive"})
        _SESSION_LOCAL.session = s
    return s


_NON_RETRYABLE_KINDS = {"parse_empty", "no_data"}


def _retry(
    fn: Callable[[], Any],
    tries: int = 4,
    base_delay: float = 1.0,
    *,
    jitter: float = 0.0,
) -> Any:
    """带指数退避的通用重试。

    - 确定性错误（parse_empty / no_data，页面正常但无数据）不重试；
    - jitter > 0 时每次等待追加 [0, jitter) 随机抖动，避免固定节拍触发限流。
    """
    last: Exception | None = None
    attempts = 0
    for i in range(max(1, tries)):
        attempts += 1
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - 网络层统一重试
            last = exc
            if getattr(exc, "kind", "") in _NON_RETRYABLE_KINDS:
                break
            if i < tries - 1:
                delay = base_delay * (1.5**i)
                if jitter > 0:
                    delay += random.uniform(0.0, jitter)
                time.sleep(max(0.0, delay))
    kind = getattr(last, "kind", "") or (
        "network" if isinstance(last, requests.RequestException) else "provider"
    )
    if attempts == 1:
        raise ProviderError(f"{type(last).__name__}: {last}", kind=kind) from last
    raise ProviderError(
        f"重试 {attempts} 次失败: {type(last).__name__}: {last}", kind=kind
    ) from last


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
    """同花顺概念板块索引（名称 + 详情页 code），一次请求返回全部概念。

    注意：AKShare 该函数内部还会请求“概念时间表”分页，匿名访问偶发被反爬拦截而整体失败；
    因此概念深度抓取使用 `fetch_concept_code_map()` 做多源合并与缓存兜底。
    """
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

    return _retry(_call, tries=2, base_delay=2.0, jitter=0.5)


THS_GN_HOME_URL = "http://q.10jqka.com.cn/gn/"


def parse_concept_gn_section(html: str) -> dict[str, str]:
    """解析同花顺概念首页隐藏域 #gnSection 中的概念名称 → 详情页代码（cid）。

    该映射覆盖 AKShare 概念索引缺失的一部分概念（实测含 跨境支付(CIPS) 等），
    用于补齐名称索引缺口。
    """
    m = re.search(r"""id=["']gnSection["'][^>]*value=(['"])(.*?)\1""", html or "", re.S)
    if not m:
        return {}
    try:
        data = json.loads(m.group(2))
    except Exception:  # noqa: BLE001
        return {}
    out: dict[str, str] = {}
    if isinstance(data, dict):
        for v in data.values():
            if not isinstance(v, dict):
                continue
            name = str(v.get("platename") or "").strip()
            cid = str(v.get("cid") or "").strip()
            if name and cid:
                out[name] = cid
    return out


def fetch_concept_gn_index_ths() -> dict[str, str]:
    """同花顺概念首页（/gn/）隐藏域里的全量概念名称→代码映射（约 290+ 个）。"""

    def _call():
        try:
            r = _session().get(THS_GN_HOME_URL, timeout=20, headers={"Referer": THS_GN_HOME_URL})
        except requests.RequestException as exc:
            raise ProviderError(f"同花顺概念首页请求失败: {type(exc).__name__}: {exc}", kind="network") from exc
        if r.status_code in (403, 429):
            raise ProviderError(f"同花顺概念首页 HTTP {r.status_code}（限流/拦截）", kind="blocked")
        if r.status_code != 200:
            raise ProviderError(f"同花顺概念首页 HTTP {r.status_code}", kind="http")
        r.encoding = "gbk"
        out = parse_concept_gn_section(r.text)
        if not out:
            raise ProviderError("同花顺概念首页未找到 gnSection 名称映射", kind="parse_empty")
        return out

    return _retry(_call, tries=2, base_delay=1.5, jitter=0.5)


def normalize_concept_name(name: str) -> str:
    """概念名称归一化：去首尾空格、全角括号转半角、去空白、英文小写。"""
    s = str(name or "").strip().lower()
    s = s.replace("（", "(").replace("）", ")")
    s = re.sub(r"\s+", "", s)
    return s


def match_concept_code(name: str, code_map: dict[str, str], norm_map: dict[str, str] | None = None) -> str | None:
    """按概念名称查找同花顺详情页代码：精确 → 归一化 → 去/补括号后缀。"""
    if not name or not code_map:
        return None
    if name in code_map:
        return str(code_map[name])
    if norm_map is None:
        norm_map = {normalize_concept_name(k): str(v) for k, v in code_map.items() if k}
    n = normalize_concept_name(name)
    if not n:
        return None
    if n in norm_map:
        return norm_map[n]
    base = re.sub(r"\([^)]*\)$", "", n)
    if base and base != n and base in norm_map:
        return norm_map[base]
    if base:
        for k, v in norm_map.items():
            kb = re.sub(r"\([^)]*\)$", "", k)
            if kb and kb != k and kb == base:
                return v
    return None


def fetch_concept_code_map(cached: dict[str, str] | None = None) -> tuple[dict[str, str], dict]:
    """合并多源概念名称 → 代码映射：本地缓存 + AKShare 索引 + 同花顺首页 #gnSection。

    任一远程来源失败不阻断，另一来源和缓存仍可用；全部为空才抛错。
    """
    merged: dict[str, str] = {}
    for k, v in (cached or {}).items():
        ks, vs = str(k or "").strip(), str(v or "").strip()
        if ks and vs:
            merged[ks] = vs
    meta: dict = {"cached": len(merged), "index": 0, "gn_section": 0, "errors": [], "total": 0}

    try:
        df = fetch_concept_index_ths()
        n = 0
        for name, code in zip(df["name"].astype(str), df["code"].astype(str)):
            name, code = name.strip(), code.strip()
            if name and code:
                merged[name] = code
                n += 1
        meta["index"] = n
    except Exception as exc:  # noqa: BLE001
        meta["errors"].append({"source": "index", "error": f"{type(exc).__name__}: {exc}"[:200]})

    try:
        gn = fetch_concept_gn_index_ths()
        n = 0
        for name, code in gn.items():
            if name and code:
                # 索引已收录的名称以索引为准；缺失的用 gnSection 补齐
                merged.setdefault(name, code)
                n += 1
        meta["gn_section"] = n
    except Exception as exc:  # noqa: BLE001
        meta["errors"].append({"source": "gn_section", "error": f"{type(exc).__name__}: {exc}"[:200]})

    if not merged:
        raise ProviderError(
            "概念名称索引全部来源不可用（AKShare 索引、同花顺首页映射与本地缓存均为空）",
            kind="network",
        )
    meta["total"] = len(merged)
    return merged, meta


THS_CONCEPT_DETAIL_URL = "http://q.10jqka.com.cn/gn/detail/code/{code}/page/{page}/"


def _to_float(v: str) -> float | None:
    s = str(v or "").strip().replace("%", "").replace(",", "")
    if s in ("", "-", "--", "None"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _parse_cons_rows(table_html: str) -> list[dict]:
    out: list[dict] = []
    for tbody in re.findall(r"<tbody[^>]*>(.*?)</tbody>", table_html or "", re.S):
        for row_html in re.findall(r"<tr[^>]*>(.*?)</tr>", tbody, re.S):
            cells = [
                re.sub(r"<[^>]+>", "", c).replace("&nbsp;", " ").strip()
                for c in re.findall(r"<td[^>]*>(.*?)</td>", row_html, re.S)
            ]
            if len(cells) < 5 or not re.fullmatch(r"\d{6}", cells[1] or ""):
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


def parse_concept_cons_html(text: str) -> list[dict]:
    """解析同花顺概念详情页「成分股涨跌排行榜」HTML（每页 10 只）。

    列顺序：序号/代码/名称/现价/涨跌幅/涨跌/涨速/换手/量比/振幅/成交额/流通股/流通市值/市盈率。

    稳健性：部分概念页顶部含「产业链一览」`table.series-table`（其 tbody 在成分股表之前），
    因此不能盲取第一个 `<tbody>`；优先定位 `m-pager-table`/`m-table` 成分股表，再按合法 6 位
    股票代码行兜底遍历所有表格。无成分（页面显示「暂无成份股数据」）时返回空列表。
    """
    if not text:
        return []
    tables = re.findall(r"<table[^>]*>.*?</table>", text, re.S)
    preferred: list[str] = []
    others: list[str] = []
    for tbl in tables:
        gt = tbl.find(">")
        head = tbl[: gt + 1] if gt >= 0 else tbl[:200]
        if "m-pager-table" in head or "m-table" in head:
            preferred.append(tbl)
        else:
            others.append(tbl)
    for tbl in preferred + others:
        rows = _parse_cons_rows(tbl)
        if rows:
            return rows
    return []


def fetch_concept_cons_ths(code: str, page: int = 1) -> list[dict]:
    """同花顺概念详情页成分股涨跌排行榜（每页 10 只，按当日涨跌幅降序）。"""
    url = THS_CONCEPT_DETAIL_URL.format(code=code, page=page)

    def _call():
        try:
            r = _session().get(
                url,
                timeout=20,
                headers={"Referer": f"http://q.10jqka.com.cn/gn/detail/code/{code}/"},
            )
        except requests.RequestException as exc:
            raise ProviderError(
                f"同花顺概念详情请求失败: {type(exc).__name__}: {exc}", kind="network"
            ) from exc
        if r.status_code in (403, 429):
            raise ProviderError(f"同花顺概念详情 HTTP {r.status_code}（限流/拦截）", kind="blocked")
        if r.status_code != 200:
            raise ProviderError(f"同花顺概念详情 HTTP {r.status_code}", kind="http")
        r.encoding = "gbk"
        text = r.text or ""
        if any(k in text for k in ("访问过于频繁", "安全限制", "请完成验证", "验证码")):
            raise ProviderError("同花顺返回限流/验证页面", kind="blocked")
        if "暂无成份股数据" in text:
            return []
        rows = parse_concept_cons_html(text)
        if not rows:
            raise ProviderError(
                f"同花顺概念详情 {code} 第{page}页未解析到成分股", kind="parse_empty"
            )
        return rows

    return _retry(_call, tries=3, base_delay=1.2, jitter=0.6)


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


QQ_BOARD_LIST_URL = "https://proxy.finance.qq.com/cgi/cgi-bin/rank/pt/getRank"
QQ_BOARD_CONS_URL = "https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList"
QQ_BOARD_PAGE_SIZE = 200  # 腾讯板块榜单接口单次最大 200（超过报“count too large”）


def _qq_json_get(session: requests.Session, url: str, params: dict, timeout: float = 15.0) -> dict:
    """请求腾讯行情榜单类接口并返回 data 字段（统一错误分类：network / blocked / http / provider）。"""
    try:
        resp = session.get(url, params=params, headers={"Referer": "https://gu.qq.com/"}, timeout=timeout)
    except requests.RequestException as exc:
        raise ProviderError(f"腾讯板块接口请求失败: {type(exc).__name__}: {exc}", kind="network") from exc
    if resp.status_code in (403, 429):
        raise ProviderError(f"腾讯板块接口 HTTP {resp.status_code}（限流）", kind="blocked")
    if resp.status_code != 200:
        raise ProviderError(f"腾讯板块接口 HTTP {resp.status_code}", kind="http")
    try:
        payload = resp.json()
    except ValueError as exc:
        raise ProviderError("腾讯板块接口返回非 JSON", kind="parse_empty") from exc
    if not isinstance(payload, dict):
        raise ProviderError("腾讯板块接口返回格式异常", kind="parse_empty")
    code = payload.get("code")
    if code != 0:
        msg = str(payload.get("msg") or "")[:120]
        kind = "blocked" if any(k in msg for k in ("频繁", "限制", "拒绝")) else "provider"
        raise ProviderError(f"腾讯板块接口错误 code={code}: {msg}", kind=kind)
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ProviderError("腾讯板块接口 data 为空", kind="parse_empty")
    return data


def fetch_qq_concept_boards(page_size: int = QQ_BOARD_PAGE_SIZE, *, tries: int = 3) -> list[dict]:
    """腾讯概念板块列表（board_type=gn，约 800+ 个，分页 200/页）；返回 [{"code","name"}]。

    说明：腾讯 proxy.finance.qq.com 与本项目日线主源同域，国内外均可访问且稳定；
    东方财富 push2 在 GitHub Actions 海外 runner 上大量返回 502，故板块成分改用腾讯。
    """
    session = _session()
    pz = max(1, min(QQ_BOARD_PAGE_SIZE, int(page_size or QQ_BOARD_PAGE_SIZE)))
    out: list[dict] = []
    seen: set[str] = set()
    offset = 0
    total = 0
    for _ in range(20):
        params = {
            "board_type": "gn",
            "sort_type": "priceRatio",
            "direct": "down",
            "offset": offset,
            "count": pz,
        }
        data = _retry(lambda p=params: _qq_json_get(session, QQ_BOARD_LIST_URL, p), tries=tries, base_delay=1.5, jitter=0.5)
        rows = data.get("rank_list") or []
        try:
            total = int(data.get("total") or total or 0)
        except (TypeError, ValueError):
            total = total or 0
        if not rows:
            break
        for item in rows:
            if not isinstance(item, dict):
                continue
            code = str(item.get("code") or "").strip()
            name = str(item.get("name") or "").strip()
            if not code or not name or code in seen:
                continue
            seen.add(code)
            out.append({"code": code, "name": name})
        if total and len(out) >= total:
            break
        if len(rows) < pz:
            break
        offset += pz
        time.sleep(0.25)
    if not out:
        raise ProviderError("腾讯概念板块列表为空", kind="parse_empty")
    return out


def fetch_qq_board_cons(
    board_code: str,
    *,
    page_size: int = QQ_BOARD_PAGE_SIZE,
    max_pages: int = 40,
    tries: int = 3,
) -> list[dict]:
    """腾讯概念板块全部成分股（getBoardRankList，200 只/页，按 data.total 翻页）。

    board_code 形如 pt02061321；返回 [{"code": 6 位代码, "name": 名称}]（按接口顺序、去重）。
    若首页 rank_list 为空视为该板块无成分（parse_empty，不重试）；后续页失败保留已取到的成分。
    """
    code = str(board_code or "").strip()
    if not re.fullmatch(r"pt[0-9A-Za-z]+", code):
        raise ProviderError(f"腾讯概念板块代码非法: {board_code!r}", kind="parse_empty")
    session = _session()
    pz = max(1, min(QQ_BOARD_PAGE_SIZE, int(page_size or QQ_BOARD_PAGE_SIZE)))
    out: list[dict] = []
    seen: set[str] = set()
    total = 0
    offset = 0
    for page in range(max(1, int(max_pages))):
        params = {
            "board_code": code,
            "sort_type": "priceRatio",
            "direct": "down",
            "offset": offset,
            "count": pz,
        }
        try:
            data = _retry(lambda p=params: _qq_json_get(session, QQ_BOARD_CONS_URL, p), tries=tries, base_delay=1.5, jitter=0.5)
        except ProviderError:
            if page == 0:
                raise
            break
        rows = data.get("rank_list") or []
        try:
            total = int(data.get("total") or total or 0)
        except (TypeError, ValueError):
            total = total or 0
        if not rows:
            if page == 0:
                raise ProviderError(f"腾讯概念 {code} 成分为空", kind="parse_empty")
            break
        for item in rows:
            if not isinstance(item, dict):
                continue
            raw_code = str(item.get("code") or "").strip().lower()
            m = re.search(r"(\d{6})$", raw_code)
            if not m:
                continue
            c6 = m.group(1)
            if c6 in seen:
                continue
            seen.add(c6)
            name = str(item.get("name") or "").strip() or None
            out.append({"code": c6, "name": name})
        if total and len(out) >= total:
            break
        if len(rows) < pz:
            break
        offset += pz
        if page + 1 < max_pages:
            time.sleep(0.2)
    return out


QQ_QUOTE_URL = "https://qt.gtimg.cn/q="


def qq_quote_symbol(code: str) -> str:
    """6 位代码 -> 腾讯行情前缀代码（sh/sz/bj）。"""
    c = str(code or "").strip().zfill(6)
    if c.startswith(("4", "8")) or c.startswith("92"):
        return "bj" + c
    if c.startswith(("6", "9", "5")):
        return "sh" + c
    return "sz" + c


def parse_qq_quotes(text: str) -> dict[str, dict]:
    """解析腾讯 qt 行情文本 v_sh600000="1~浦发银行~600000~..."; 返回 代码 -> 行情。"""
    out: dict[str, dict] = {}
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line or "=" not in line:
            continue
        _, val = line.split("=", 1)
        parts = val.strip().rstrip(";").strip('"').split("~")
        if len(parts) < 39:
            continue
        code = str(parts[2] or "").strip()
        if not re.fullmatch(r"\d{6}", code):
            continue

        def _num(idx: int):
            try:
                v = parts[idx].strip()
                if v in ("", "-", "--"):
                    return None
                f = float(v)
                return f if f == f else None
            except (ValueError, IndexError, TypeError):
                return None

        close = _num(3)
        pct = _num(32)
        amount_wan = _num(37)
        turnover = _num(38)
        out[code] = {
            "name": (parts[1] or "").strip() or None,
            "close": None if close is None or close <= 0 else round(close, 2),
            "pct": None if pct is None else round(pct, 2),
            "amount": None if amount_wan is None else round(amount_wan / 10000.0, 2),
            "turnover": None if turnover is None else round(turnover, 2),
        }
    return out


def fetch_tencent_quotes(codes: list[str], *, batch_size: int = 60, tries: int = 2) -> dict[str, dict]:
    """批量拉取腾讯实时/收盘快照（qt.gtimg.cn，每批 ≤60 只），返回 代码 -> {name,close,pct,amount,turnover}。

    仅用于补充「不在打分池」的板块成分股（科创板/北交所/ST 等）行情，池内个股走库内数据；
    任何失败返回已取到的部分（不抛出），由调用方降级为字段空缺。
    """
    uniq: list[str] = []
    seen: set[str] = set()
    for c in codes or []:
        c6 = str(c or "").strip()
        if re.fullmatch(r"\d{6}", c6) and c6 not in seen:
            seen.add(c6)
            uniq.append(c6)
    if not uniq:
        return {}
    session = _session()
    out: dict[str, dict] = {}
    pz = max(1, min(80, int(batch_size or 60)))
    for i in range(0, len(uniq), pz):
        batch = uniq[i:i + pz]
        url = QQ_QUOTE_URL + ",".join(qq_quote_symbol(c) for c in batch)

        def _call(u=url):
            try:
                resp = session.get(u, headers={"Referer": "https://gu.qq.com/"}, timeout=12)
            except requests.RequestException as exc:
                raise ProviderError(f"腾讯行情请求失败: {type(exc).__name__}: {exc}", kind="network") from exc
            if resp.status_code != 200:
                raise ProviderError(f"腾讯行情 HTTP {resp.status_code}", kind="http")
            try:
                resp.encoding = "gbk"
                return resp.text
            except Exception as exc:  # noqa: BLE001
                raise ProviderError(f"腾讯行情解码失败: {exc}", kind="parse_empty") from exc

        try:
            text = _retry(_call, tries=tries, base_delay=1.0, jitter=0.2)
        except ProviderError:
            continue
        out.update(parse_qq_quotes(text))
    return out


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


# ---------------------------------------------------------------- 公告 / 新闻（公开源，带发布日）
THS_NEWS_URL = "https://news.10jqka.com.cn/tapp/news/push/stock/"
SINA_ROLL_URL = "https://feed.mix.sina.com.cn/api/roll/get"
CNINFO_ANNOUNCE_URL = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
SINA_FINANCE_LID = 2517  # 新浪财经滚动新闻（财经/A股为主）

_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")


def _clean_text(value: Any, limit: int = 120) -> str:
    """去 HTML 标签/实体、压缩空白并截断（新闻标题与摘要用）。"""
    import html as _html

    t = str(value or "")
    t = _TAG_RE.sub("", t)
    t = _html.unescape(t)
    t = _SPACE_RE.sub(" ", t).strip()
    return t[:limit]


def _news_item(
    *,
    source_id: str,
    source: str,
    title: Any,
    summary: Any,
    url: Any,
    ts: Any,
    category: str = "新闻",
    related: Any = None,
) -> dict | None:
    t = _clean_text(title, 120)
    u = str(url or "").strip()
    if not t or not re.match(r"^https?://", u):
        return None
    try:
        ts_i = int(float(ts))
    except (TypeError, ValueError):
        return None
    if ts_i <= 0:
        return None
    return {
        "source_id": source_id,
        "source": source,
        "category": category,
        "title": t,
        "summary": _clean_text(summary, 120),
        "url": u,
        "ts": ts_i,
        "related": _clean_text(related, 40) or None,
    }


def parse_ths_news_json(text: str) -> list[dict]:
    """解析同花顺财经快讯列表（news.10jqka.com.cn/tapp/news/push/stock）。"""
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise ProviderError("同花顺新闻返回非 JSON", kind="parse_empty") from exc
    if not isinstance(payload, dict) or str(payload.get("code")) not in ("200", "0"):
        raise ProviderError("同花顺新闻返回结构异常", kind="parse_empty")
    rows = ((payload.get("data") or {}).get("list")) or []
    out: list[dict] = []
    for it in rows:
        if not isinstance(it, dict):
            continue
        tag = str(it.get("tag") or "")
        cat = "公告" if "公告" in tag else "新闻"
        stocks = it.get("stock") or []
        rel = ""
        if isinstance(stocks, list) and stocks:
            first = stocks[0] if isinstance(stocks[0], dict) else {}
            fname, fcode = (first.get("name") or ""), (first.get("stockCode") or "")
            rel = f"{fname}({fcode})" if (fname or fcode) else ""
        item = _news_item(
            source_id="ths",
            source="同花顺",
            title=it.get("title"),
            summary=it.get("digest") or it.get("short") or "",
            url=it.get("url"),
            ts=it.get("ctime") or it.get("rtime"),
            category=cat,
            related=rel,
        )
        if item:
            out.append(item)
    return out


def parse_sina_roll_json(text: str) -> list[dict]:
    """解析新浪财经滚动新闻（feed.mix.sina.com.cn pageid=153&lid=2517）。"""
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise ProviderError("新浪财经新闻返回非 JSON", kind="parse_empty") from exc
    data = ((payload.get("result") or {}).get("data")) if isinstance(payload, dict) else None
    if not isinstance(data, list):
        raise ProviderError("新浪财经新闻返回结构异常", kind="parse_empty")
    out: list[dict] = []
    for it in data:
        if not isinstance(it, dict):
            continue
        media = _clean_text(it.get("media_name"), 16) or "新浪财经"
        item = _news_item(
            source_id="sina",
            source=f"新浪财经·{media}" if media and media != "新浪财经" else "新浪财经",
            title=it.get("title") or it.get("stitle"),
            summary=it.get("intro") or it.get("summary") or "",
            url=it.get("url") or it.get("wapurl"),
            ts=it.get("ctime"),
            category="新闻",
            related=media,
        )
        if item:
            out.append(item)
    return out


def parse_cninfo_json(text: str) -> list[dict]:
    """解析巨潮资讯公告查询（hisAnnouncement/query）。"""
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise ProviderError("巨潮公告返回非 JSON", kind="parse_empty") from exc
    if not isinstance(payload, dict):
        raise ProviderError("巨潮公告返回结构异常", kind="parse_empty")
    rows = payload.get("announcements")
    if rows is None:
        rows = []
    if not isinstance(rows, list):
        raise ProviderError("巨潮公告返回结构异常", kind="parse_empty")
    out: list[dict] = []
    for it in rows:
        if not isinstance(it, dict):
            continue
        sec = _clean_text(it.get("secName"), 12)
        code = str(it.get("secCode") or "").strip()
        title = _clean_text(it.get("announcementTitle"), 120)
        adj = str(it.get("adjunctUrl") or "").strip().lstrip("/")
        url = f"https://static.cninfo.com.cn/{adj}" if adj else ""
        ts_ms = it.get("announcementTime")
        try:
            ts = int(float(ts_ms) / 1000.0) if ts_ms is not None else 0
        except (TypeError, ValueError):
            ts = 0
        item = _news_item(
            source_id="cninfo",
            source="巨潮资讯",
            title=f"{sec}（{code}）{title}" if sec and code and title and not title.startswith(sec) else (title or f"{sec}公告"),
            summary=f"{sec}（{code}）公告：{title}" if sec else title,
            url=url,
            ts=ts,
            category="公告",
            related=f"{sec}({code})" if sec else None,
        )
        if item:
            out.append(item)
    return out


def fetch_ths_news(limit: int = 40, *, tries: int = 3) -> list[dict]:
    """同花顺财经新闻（A股/公告/政策快讯，JSON，无需密钥）。"""
    session = _session()
    params = {"page": 1, "tag": "", "track": "website", "pagesize": max(1, min(80, int(limit or 40)))}

    def _call():
        try:
            resp = session.get(THS_NEWS_URL, params=params, headers={"Referer": "https://news.10jqka.com.cn/"}, timeout=15)
        except requests.RequestException as exc:
            raise ProviderError(f"同花顺新闻请求失败: {type(exc).__name__}: {exc}", kind="network") from exc
        if resp.status_code in (403, 429):
            raise ProviderError(f"同花顺新闻 HTTP {resp.status_code}（限流）", kind="blocked")
        if resp.status_code != 200:
            raise ProviderError(f"同花顺新闻 HTTP {resp.status_code}", kind="http")
        return parse_ths_news_json(resp.text)

    return _retry(_call, tries=tries, base_delay=1.2, jitter=0.3) or []


def fetch_sina_finance_news(limit: int = 40, *, tries: int = 3) -> list[dict]:
    """新浪财经滚动新闻（feed.mix.sina.com.cn，JSON，无需密钥）。"""
    session = _session()
    params = {
        "pageid": 153,
        "lid": SINA_FINANCE_LID,
        "k": "",
        "num": max(1, min(50, int(limit or 40))),
        "page": 1,
    }

    def _call():
        try:
            resp = session.get(SINA_ROLL_URL, params=params, headers={"Referer": "https://finance.sina.com.cn/"}, timeout=15)
        except requests.RequestException as exc:
            raise ProviderError(f"新浪财经新闻请求失败: {type(exc).__name__}: {exc}", kind="network") from exc
        if resp.status_code in (403, 429):
            raise ProviderError(f"新浪财经新闻 HTTP {resp.status_code}（限流）", kind="blocked")
        if resp.status_code != 200:
            raise ProviderError(f"新浪财经新闻 HTTP {resp.status_code}", kind="http")
        return parse_sina_roll_json(resp.text)

    return _retry(_call, tries=tries, base_delay=1.2, jitter=0.3) or []


def fetch_cninfo_announcements(
    limit: int = 30,
    *,
    date_from: str | None = None,
    date_to: str | None = None,
    tries: int = 3,
) -> list[dict]:
    """巨潮资讯最新公告（hisAnnouncement/query，POST 表单，无需密钥）。

    date_from/date_to 为北京时间 YYYY-MM-DD（默认昨天~今天）；公告数量巨大，只取最近 limit 条。
    """
    session = _session()
    today = today_bj()
    d_to = date_to or today.isoformat()
    d_from = date_from or (today - timedelta(days=1)).isoformat()
    form = {
        "pageNum": 1,
        "pageSize": max(1, min(50, int(limit or 30))),
        "column": "szse",
        "tabName": "fulltext",
        "plate": "",
        "stock": "",
        "searchkey": "",
        "secid": "",
        "category": "",
        "trade": "",
        "seDate": f"{d_from}~{d_to}",
        "sortName": "",
        "sortType": "",
        "isHLtitle": "true",
    }

    def _call():
        try:
            resp = session.post(
                CNINFO_ANNOUNCE_URL,
                data=form,
                headers={
                    "Referer": "https://www.cninfo.com.cn/",
                    "Content-Type": "application/x-www-form-urlencoded",
                    "X-Requested-With": "XMLHttpRequest",
                },
                timeout=15,
            )
        except requests.RequestException as exc:
            raise ProviderError(f"巨潮公告请求失败: {type(exc).__name__}: {exc}", kind="network") from exc
        if resp.status_code in (403, 429):
            raise ProviderError(f"巨潮公告 HTTP {resp.status_code}（限流）", kind="blocked")
        if resp.status_code != 200:
            raise ProviderError(f"巨潮公告 HTTP {resp.status_code}", kind="http")
        return parse_cninfo_json(resp.text)

    return _retry(_call, tries=tries, base_delay=1.2, jitter=0.3) or []
