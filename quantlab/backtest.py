"""严谨滚动回测与历史胜率。

范围与口径（均已与用户确认按默认执行）：
- 资金：默认 50,000 元；整手 100 股；一手金额超过账户 40% 的标的不进入可执行池。
- 成交：信号在交易日收盘后生成，**下一交易日开盘**成交；T+1；停牌（当日无 K 线或成交量为 0）
  不可成交；开盘触及涨停不可买、触及跌停不可卖。
- 成本：佣金万 2.5（最低 5 元，双向）、卖出印花税 0.05%（ETF 免）、过户费 0.001%（双向）、
  单边滑点 0.1%（买入价上浮、卖出价下浮）。
- 组合：默认每月（每 20 个交易日）调仓一次，等权持有各池综合分前 5 名；调仓日卖出移出前 5 名的
  持仓，用回款等额买入新纳入标的，仍在前 5 名内的持仓继续持有（不强制卖出重买，降低无谓换手）；
  受涨跌停/停牌限制无法成交的持仓保留到下一个调仓日。
- 样本外：按调仓日时间顺序前 60% 为样本内评估区间、后 40% 为样本外评估区间；滚动 IC/IR 策略的
  权重只使用当前信号日收盘前已实现的过去收益，不做全样本拟合。
- 历史胜率：周度锚点（每 5 个交易日）各池前 5 名，信号日收盘至其后第 h 个交易日收盘的等权收益，
  减去同期沪深300收益，超额>0 记为胜；给出信号日胜率（Wilson 95% 区间）、绝对胜率、平均超额、
  非重叠子样本胜率与样本数。
- 过拟合检验：样本内/样本外对比、TopK×调仓间隔参数敏感性网格、因子 IC 衰减与 Bonferroni 多重
  检验、滚动 IC/IR 与等权对照。

已知局限（必须在报告与页面中明示）：
- 当前数据库只保留前复权价格，未保存不复权价；涨跌停判断用「开盘价相对前一可得收盘价的涨跌幅」
  近似（主板/ETF 阈值 10%、创业板 20%，容差 0.3 个百分点），不能识别除权日与精确到分的涨跌停价。
- 标的池来自当前证券列表（当前 ST/退市状态），没有历史时点 ST 状态与已退市标的，存在幸存者偏差；
  上市交易日数按库内 K 线根数近似。
- 前复权价格隐含分红再投资；回测未单独处理现金分红、配股、停牌期间估值只能用最后可得收盘价。
- 免费数据源无 SLA；所有绩效均为历史统计，不代表未来。
"""
from __future__ import annotations

import math
import sqlite3
import time
from dataclasses import asdict, dataclass
from datetime import date, datetime
from statistics import NormalDist
from typing import Callable

import numpy as np
import pandas as pd

from .config import (
    DEFAULT_CAPITAL,
    LOT_SIZE,
    MAX_LOT_PCT_OF_CAPITAL,
    MIN_FACTOR_WEIGHT_COVERAGE,
    MIN_LISTED_TRADING_DAYS,
    RISK_MA5_PRESSURE_DAYS,
    V2_WEIGHTS_PATH,
)
from .data import store
from .factor_panel import compute_factor_arrays
from .timeutil import now_str
from .factors import get_factors
from .scoring import resolve_weights

Progress = Callable[[str], None]

BENCHMARK_SYMBOL = "sh000300"
BENCHMARK_NAME = "沪深300"
TRADING_DAYS_PER_YEAR = 252
POOLS = ("main", "chinext", "etf")
POOL_LABELS = {"main": "主板", "chinext": "创业板（参考）", "etf": "ETF"}
HORIZONS = (5, 10, 20)
IC_HORIZONS = (1, 5, 10, 20)


def _noop(msg: str) -> None:
    return None


@dataclass
class BacktestConfig:
    initial_capital: float = DEFAULT_CAPITAL
    lot_size: int = LOT_SIZE
    max_lot_pct: float = MAX_LOT_PCT_OF_CAPITAL
    commission_rate: float = 0.00025
    min_commission: float = 5.0
    stamp_duty: float = 0.0005
    transfer_fee: float = 0.00001
    slippage: float = 0.001
    top_k: int = 5
    rebalance_days: int = 20
    sample_split: float = 0.60
    limit_eps: float = 0.003
    anchor_step: int = 5
    warmup_bars: int = 80
    ic_lookback: int = 12
    ic_min_periods: int = 6
    icir_equal_blend: float = 0.5
    start_date: str | None = None
    min_factor_coverage: float = MIN_FACTOR_WEIGHT_COVERAGE
    # 因子复核（v0.4）：前段判定方向、后段验证；市场状态按沪深300 60日涨跌幅划分
    review_split_date: str = "2022-12-30"
    review_horizon: int = 5
    regime_band: float = 0.08
    direction_t_threshold: float = 1.96
    factor_set: str = "v1"  # v1=24因子第一版优化基线；v2=去饱和连续化+等权（实验版）
    # v0.17 回撤控制：市场状态过滤（沪深300 收盘低于其 MA 时降低仓位）
    regime_filter: bool = True
    regime_ma_window: int = 60
    regime_position_ratio: float = 0.6  # 熊市状态下调仓日投入新买入的现金比例（1.0=不过滤）

    def meta(self) -> dict:
        d = asdict(self)
        d.update(
            {
                "benchmark": BENCHMARK_NAME,
                "benchmark_symbol": BENCHMARK_SYMBOL,
                "commission": "万2.5，最低5元，双向",
                "stamp_duty_rule": "卖出0.05%，ETF免",
                "transfer_fee_rule": "0.001%，双向",
                "slippage_rule": "单边0.1%（买入上浮/卖出下浮）",
                "execution_rule": "收盘出信号，次日开盘成交；T+1；涨跌停/停牌不可成交；整手",
                "limit_rule": "主板/ETF 10%，创业板 20%，容差0.3个百分点（用前复权开盘相对前收近似）",
                "win_rate_rule": "周度锚点各池前5名；信号日收盘至第h个交易日收盘，等权收益减同期沪深300；超额>0为胜",
                "regime_filter_rule": (
                    f"沪深300收盘（T-1日）低于其 MA{self.regime_ma_window} 时视为弱市：调仓日先全部卖出，"
                    f"再以现金的 {self.regime_position_ratio:.0%} 等权重建前5名持仓（其余留现金）"
                    if self.regime_filter
                    else "未启用市场状态过滤"
                ),
            }
        )
        return d


# ====================================================================== 交易成本
def trade_fees(gross: float, side: str, *, is_etf: bool, cfg: BacktestConfig) -> float:
    """单笔费用：佣金（最低5元）+ 印花税（仅股票卖出）+ 过户费。gross 为成交金额。"""
    if gross <= 0:
        return 0.0
    commission = max(cfg.min_commission, gross * cfg.commission_rate)
    stamp = 0.0 if (side == "buy" or is_etf) else gross * cfg.stamp_duty
    transfer = gross * cfg.transfer_fee
    return float(commission + stamp + transfer)


def limit_threshold(pool: str) -> float:
    return 0.20 if pool == "chinext" else 0.10


def wilson_interval(successes: int, n: int, z: float = 1.959963984540054) -> tuple[float, float]:
    """二项分布的 Wilson 置信区间（返回比例 0~1）。"""
    if n <= 0:
        return (float("nan"), float("nan"))
    p = successes / n
    denom = 1.0 + z * z / n
    center = (p + z * z / (2.0 * n)) / denom
    half = z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * n)) / n) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def _safe_float(v, digits: int = 4):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    return round(f, digits)


# ====================================================================== 指标
def compute_metrics(equity: np.ndarray, bench: np.ndarray) -> dict:
    """由日度净值与基准收盘计算绩效（首日归一化为 1）。"""
    eq = np.asarray(equity, dtype=float)
    bm = np.asarray(bench, dtype=float)
    if len(eq) < 2 or eq[0] <= 0 or not np.isfinite(eq).all():
        return {}
    mask = np.isfinite(bm) & (bm > 0)
    # 基准缺失时结论不可靠；要求基准在区间内完整
    if not mask.all():
        return {}
    eq = eq / eq[0]
    bm = bm / bm[0]
    rets = np.diff(eq) / eq[:-1]
    brets = np.diff(bm) / bm[:-1]
    days = len(eq) - 1
    years = days / TRADING_DAYS_PER_YEAR
    ann_ret = eq[-1] ** (1.0 / years) - 1.0 if years > 0 else 0.0
    bench_ann = bm[-1] ** (1.0 / years) - 1.0 if years > 0 else 0.0
    vol = float(np.std(rets, ddof=1) * math.sqrt(TRADING_DAYS_PER_YEAR)) if len(rets) > 1 else 0.0
    rf_daily = 0.0
    excess_daily = rets - rf_daily
    sd = float(np.std(excess_daily, ddof=1)) if len(excess_daily) > 1 else 0.0
    sharpe = float(np.mean(excess_daily) / sd * math.sqrt(TRADING_DAYS_PER_YEAR)) if sd > 1e-12 else 0.0
    active = rets - brets
    te = float(np.std(active, ddof=1) * math.sqrt(TRADING_DAYS_PER_YEAR)) if len(active) > 1 else 0.0
    info_ratio = float(np.mean(active) / np.std(active, ddof=1) * math.sqrt(TRADING_DAYS_PER_YEAR)) if len(active) > 1 and np.std(active, ddof=1) > 1e-12 else 0.0
    cummax = np.maximum.accumulate(eq)
    dd = eq / cummax - 1.0
    mdd = float(dd.min())
    # 最长回撤持续天数（按交易日）
    dd_days = 0
    cur = 0
    for v in dd:
        if v < -1e-12:
            cur += 1
            dd_days = max(dd_days, cur)
        else:
            cur = 0
    calmar = float(ann_ret / abs(mdd)) if mdd < -1e-12 else 0.0
    daily_win = float(np.mean(rets > 0)) if len(rets) else 0.0
    excess_daily_win = float(np.mean(active > 0)) if len(active) else 0.0
    return {
        "total_return": float(eq[-1] - 1.0),
        "annualized_return": float(ann_ret),
        "annualized_vol": float(vol),
        "sharpe": float(sharpe),
        "max_drawdown": mdd,
        "max_drawdown_days": int(dd_days),
        "calmar": calmar,
        "benchmark_total_return": float(bm[-1] - 1.0),
        "benchmark_annualized_return": float(bench_ann),
        "excess_annualized_return": float(ann_ret - bench_ann),
        "information_ratio": float(info_ratio),
        "tracking_error": float(te),
        "daily_win_rate": daily_win,
        "excess_daily_win_rate": excess_daily_win,
        "trading_days": int(days),
    }


def _round_metrics(m: dict) -> dict:
    if not m:
        return {}
    pct_keys = {
        "total_return",
        "annualized_return",
        "annualized_vol",
        "max_drawdown",
        "benchmark_total_return",
        "benchmark_annualized_return",
        "excess_annualized_return",
        "tracking_error",
        "daily_win_rate",
        "excess_daily_win_rate",
    }
    out = {}
    for k, v in m.items():
        if k in pct_keys:
            out[k] = _safe_float(v, 4)
        elif k in ("sharpe", "calmar", "information_ratio"):
            out[k] = _safe_float(v, 3)
        elif k == "max_drawdown_days":
            out[k] = int(v)
        elif k == "trading_days":
            out[k] = int(v)
        else:
            out[k] = _safe_float(v, 4)
    return out


# ====================================================================== 面板
@dataclass
class MarketPanel:
    calendar: list[str]
    codes: list[str]
    names: list[str]
    pools: np.ndarray            # object array of main/chinext/etf
    is_etf: np.ndarray           # bool
    limit_pct: np.ndarray        # float array
    factor_keys: list[str]
    directions: np.ndarray
    anchor_idx: np.ndarray       # calendar index for each weekly anchor
    anchor_dates: list[str]
    raw: np.ndarray              # (A, N, F) float32
    open_: np.ndarray            # (T, N) float32
    close_: np.ndarray           # (T, N) float32
    volume_: np.ndarray          # (T, N) float32
    close_ffill: np.ndarray      # (T, N) float32
    prev_close: np.ndarray       # (T, N) float32
    bench_close: np.ndarray      # (T,) float64
    bar_count_anchor: np.ndarray  # (A, N) int32
    factor_set: str = "v1"


def load_market_panel(
    conn: sqlite3.Connection,
    cfg: BacktestConfig | None = None,
    *,
    progress: Progress = _noop,
) -> MarketPanel:
    """一次性载入回测所需矩阵，并按票计算历史因子面板。"""
    cfg = cfg or BacktestConfig()
    started = time.time()
    sec = pd.read_sql_query(
        "SELECT code, name, board, sec_type FROM securities WHERE in_pool=1 "
        "AND board IN ('main','chinext','etf') ORDER BY code",
        conn,
    )
    if sec.empty:
        raise RuntimeError("证券池为空，无法回测")
    sec = sec.reset_index(drop=True)
    codes = sec["code"].tolist()
    names = sec["name"].tolist()
    pools = sec["board"].to_numpy(dtype=object)
    is_etf = (sec["sec_type"] == "etf").to_numpy(dtype=bool)
    limit_pct = np.array([limit_threshold(p) for p in pools], dtype=np.float64)

    calendar = [r["trade_date"] for r in conn.execute("SELECT DISTINCT trade_date FROM daily_bars ORDER BY trade_date")]
    if len(calendar) < cfg.warmup_bars + 30:
        raise RuntimeError(f"交易日数量不足（{len(calendar)}），无法回测")
    date_pos = {d: i for i, d in enumerate(calendar)}
    T = len(calendar)
    N = len(codes)

    anchor_idx = np.arange(min(cfg.warmup_bars, T - 1), T, cfg.anchor_step, dtype=np.int64)
    if cfg.start_date:
        anchor_idx = anchor_idx[np.array([calendar[i] >= cfg.start_date for i in anchor_idx], dtype=bool)]
    if len(anchor_idx) < 4:
        raise RuntimeError("回测锚点不足，请检查起始日期或数据区间")
    anchor_dates = [calendar[int(i)] for i in anchor_idx]
    A = len(anchor_dates)

    factor_defs = get_factors(cfg.factor_set)
    factor_keys = [f.key for f in factor_defs]
    directions = np.array([f.direction for f in factor_defs], dtype=np.int8)
    F = len(factor_keys)

    open_ = np.full((T, N), np.nan, dtype=np.float32)
    close_ = np.full((T, N), np.nan, dtype=np.float32)
    volume_ = np.full((T, N), np.nan, dtype=np.float32)
    raws = np.full((A, N, F), np.nan, dtype=np.float32)
    bar_count_anchor = np.zeros((A, N), dtype=np.int32)

    # v0.17：预载导入数据（资金流/龙虎榜/融资/财务PIT/概念历史），缺失时因子自动缺省
    from .imports import (
        finance_asof_array,
        imp_column,
        load_finance_asof,
        load_rows_presence,
        load_stock_field,
    )

    imp_plans = [
        ("moneyflow", "main_net"),
        ("moneyflow", "amount"),
        ("lhb", None),
        ("lhb", "net_buy"),
        ("margin", "margin_balance"),
    ]
    imp_data: dict[str, dict] = {}
    for ds, fk in imp_plans:
        col = imp_column(ds, fk or "__row__")
        try:
            data = (
                load_stock_field(conn, ds, fk, set(codes))
                if fk
                else load_rows_presence(conn, ds, set(codes))
            )
        except Exception:  # noqa: BLE001 - 导入数据缺失不应中断回测
            data = {}
        if data:
            imp_data[col] = data
    imp_finance: dict[str, dict] = {}
    for fk in ("profit_yoy", "roe"):
        try:
            imp_finance[fk] = load_finance_asof(conn, fk, set(codes))
        except Exception:  # noqa: BLE001
            imp_finance[fk] = {}

    progress(f"[回测] 载入 {N} 只标的并计算 {A} 个锚点的 {F} 个历史因子 ...")
    for j, code in enumerate(codes):
        rows = conn.execute(
            "SELECT trade_date, open, high, low, close, volume, amount, turnover FROM daily_bars "
            "WHERE code=? ORDER BY trade_date",
            (code,),
        ).fetchall()
        if not rows:
            continue
        n = len(rows)
        ti = np.fromiter((date_pos[r["trade_date"]] for r in rows), dtype=np.int64, count=n)
        o = np.fromiter((r["open"] for r in rows), dtype=np.float64, count=n)
        h = np.fromiter((r["high"] for r in rows), dtype=np.float64, count=n)
        l = np.fromiter((r["low"] for r in rows), dtype=np.float64, count=n)
        c = np.fromiter((r["close"] for r in rows), dtype=np.float64, count=n)
        v = np.fromiter((r["volume"] for r in rows), dtype=np.float64, count=n)
        amt = np.fromiter((r["amount"] if r["amount"] is not None else np.nan for r in rows), dtype=np.float64, count=n)
        tor = np.fromiter((r["turnover"] if r["turnover"] is not None else np.nan for r in rows), dtype=np.float64, count=n)
        open_[ti, j] = o
        close_[ti, j] = c
        volume_[ti, j] = v
        # v0.17：构建该标的的导入数据附加序列（与自身 K 线逐日对齐）
        extra: dict[str, np.ndarray] | None = None
        if imp_data:
            bar_dates = [r["trade_date"] for r in rows]
            extra = {}
            for col, data in imp_data.items():
                m = data.get(code)
                if not m:
                    continue
                a = np.full(n, np.nan, dtype=np.float64)
                hit = False
                for i, d in enumerate(bar_dates):
                    v2_ = m.get(d)
                    if v2_ is not None:
                        a[i] = v2_
                        hit = True
                if hit:
                    extra[col] = a
            if not extra:
                extra = None
        for fk, asof in imp_finance.items():
            lst = asof.get(code)
            if lst:
                extra = extra or {}
                extra[imp_column("finance", fk)] = np.array(
                    finance_asof_array(lst, [r["trade_date"] for r in rows]), dtype=np.float64
                )
        # 锚点处的上市 K 线根数（库内近似）
        pos = np.searchsorted(ti, anchor_idx)
        pos_clip = np.clip(pos, 0, max(n - 1, 0))
        valid = (pos < n) & (ti[pos_clip] == anchor_idx)
        if n:
            cnt = np.arange(1, n + 1, dtype=np.int32)
            bar_count_anchor[valid, j] = cnt[pos_clip[valid]]
        if n < 20:
            continue
        fac = compute_factor_arrays(
            o, h, l, c, v, version=cfg.factor_set, amount=amt, turnover=tor,
            extra=extra, limit_pct=float(limit_pct[j]),
        )
        if valid.any():
            sel = pos_clip[valid]
            for fi, key in enumerate(factor_keys):
                raws[valid, j, fi] = fac[key][sel]
        if (j + 1) % 1000 == 0:
            progress(f"        已处理 {j + 1}/{N} 只（{time.time() - started:.0f}s）")

    progress(f"[回测] 构建前收/停牌填充与基准序列 ...")
    close_ffill = pd.DataFrame(close_).ffill().to_numpy(dtype=np.float32)
    prev_close = np.empty_like(close_ffill)
    prev_close[0, :] = np.nan
    prev_close[1:, :] = close_ffill[:-1, :]

    bench_df = store.load_benchmark(conn, BENCHMARK_SYMBOL)
    if bench_df.empty:
        raise RuntimeError("缺少沪深300基准数据，请先运行：python -m quantlab benchmark")
    bm = bench_df.set_index("trade_date")["close"].reindex(calendar).astype(float)
    bm = bm.ffill()
    if bm.isna().any():
        first_missing = bm[bm.isna()].index[0]
        raise RuntimeError(f"沪深300基准数据在 {first_missing} 之前缺失，请先重拉 benchmark")
    bench_close = bm.to_numpy(dtype=float)

    progress(
        f"[回测] 面板就绪：{N} 只标的 × {T} 个交易日，锚点 {A} 个"
        f"（{anchor_dates[0]} ~ {anchor_dates[-1]}），耗时 {time.time() - started:.1f}s"
    )
    return MarketPanel(
        calendar=calendar,
        codes=codes,
        names=names,
        pools=pools,
        is_etf=is_etf,
        limit_pct=limit_pct,
        factor_keys=factor_keys,
        directions=directions,
        anchor_idx=anchor_idx,
        anchor_dates=anchor_dates,
        raw=raws,
        open_=open_,
        close_=close_,
        volume_=volume_,
        close_ffill=close_ffill,
        prev_close=prev_close,
        bench_close=bench_close,
        bar_count_anchor=bar_count_anchor,
        factor_set=cfg.factor_set,
    )


# ====================================================================== 截面打分
def score_cross_section(
    panel: MarketPanel,
    anchor_id: int,
    weights: dict[str, float],
    cfg: BacktestConfig,
    directions: np.ndarray | None = None,
):
    """在单个历史锚点复现现行打分：池内百分位、覆盖率门槛、风险过滤。

    directions 默认用 panel.directions；因子复核可用另一组方向做候选配置对照。
    返回 (composite, eligible) 两个长度 N 的数组。
    """
    dirs = panel.directions if directions is None else np.asarray(directions, dtype=np.int8)
    raw = panel.raw[anchor_id].astype(np.float64, copy=False)
    t = int(panel.anchor_idx[anchor_id])
    close = panel.close_[t].astype(np.float64, copy=False)
    bc = panel.bar_count_anchor[anchor_id]
    N, F = raw.shape
    keys = panel.factor_keys

    base = np.isfinite(close) & (bc >= max(MIN_LISTED_TRADING_DAYS, 62))
    stock_cand = base & (~panel.is_etf)
    etf_cand = base & panel.is_etf

    pct = np.full((N, F), np.nan, dtype=np.float64)
    for grp in (stock_cand, etf_cand):
        idx = np.flatnonzero(grp)
        if len(idx) == 0:
            continue
        df = pd.DataFrame(raw[idx], dtype="float64", columns=keys)
        r = df.rank(axis=0, pct=True, method="average").to_numpy(dtype=np.float64) * 100.0
        for fi in range(F):
            if dirs[fi] < 0:
                r[:, fi] = 100.0 - r[:, fi]
        pct[idx] = r

    pos = {k: float(w) for k, w in weights.items() if float(w) > 0 and k in keys}
    if not pos:
        pos = {k: 1.0 for k in keys}
    # v0.17：导入数据缺失的因子自动降级——截面上完全无值的因子不计入权重分母，
    # 覆盖率与综合分只相对「本截面实际可用的因子」计算，未导入数据时行为退回 v0.16。
    active = {k: w for k, w in pos.items() if np.isfinite(raw[:, keys.index(k)]).any()}
    if not active:
        active = pos
    total_w = sum(active.values()) or 1.0
    avail_w = np.zeros(N, dtype=np.float64)
    wsum = np.zeros(N, dtype=np.float64)
    cnt = np.zeros(N, dtype=np.int32)
    for key, w in active.items():
        fi = keys.index(key)
        m = np.isfinite(raw[:, fi])
        avail_w[m] += w
        wsum[m] += pct[m, fi] * w
        cnt[m] += 1
    coverage = avail_w / total_w
    composite = np.where(avail_w > 0, wsum / np.maximum(avail_w, 1e-12), np.nan)
    min_cnt = min(8, max(1, len(active)))
    ok = np.isfinite(composite) & (coverage >= cfg.min_factor_coverage) & (cnt >= min_cnt) & base

    # 风险标记（与 scoring.py 一致）
    risk = np.zeros(N, dtype=bool)
    if "ma5_pressure_days" in keys:
        fi = keys.index("ma5_pressure_days")
        risk |= np.isfinite(raw[:, fi]) & (raw[:, fi] > RISK_MA5_PRESSURE_DAYS)
    risk |= np.isfinite(close) & (close * cfg.lot_size > cfg.initial_capital * cfg.max_lot_pct)
    eligible = ok & ~risk

    composite_out = np.where(ok, composite, np.nan)
    return composite_out.astype(np.float32), eligible


def select_targets(panel: MarketPanel, comp: np.ndarray, elig: np.ndarray, pool: str, top_k: int) -> np.ndarray:
    mask = elig & (panel.pools == pool) & np.isfinite(comp)
    idx = np.flatnonzero(mask)
    if len(idx) == 0:
        return np.empty(0, dtype=np.int64)
    order = np.argsort(-comp[idx], kind="stable")  # 并列时保留代码升序（codes 已按代码排序）
    return idx[order[:top_k]].astype(np.int64)


def schedule_anchor_ids(panel: MarketPanel, rebalance_days: int, step: int = 5) -> list[int]:
    stride = max(1, int(round(rebalance_days / step)))
    return list(range(0, len(panel.anchor_dates), stride))


def _equal_weights(weights_cfg: dict[str, float], keys: list[str]) -> dict[str, float]:
    pos = {k: max(0.0, float(weights_cfg.get(k, 0.0))) for k in keys}
    s = sum(pos.values())
    if s <= 0:
        pos = {k: 1.0 for k in keys}
        s = float(len(keys))
    return {k: v / s for k, v in pos.items() if v > 0}


# ====================================================================== IC
def spearman_ic(x: np.ndarray, y: np.ndarray, min_obs: int = 50) -> tuple[float, int]:
    """截面 Spearman 秩相关；返回 (IC, 有效样本数)。"""
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    mask = np.isfinite(x) & np.isfinite(y)
    n = int(mask.sum())
    if n < min_obs:
        return float("nan"), n
    rx = pd.Series(x[mask]).rank(method="average").to_numpy(dtype=float)
    ry = pd.Series(y[mask]).rank(method="average").to_numpy(dtype=float)
    if np.std(rx) < 1e-12 or np.std(ry) < 1e-12:
        return float("nan"), n
    return float(np.corrcoef(rx, ry)[0, 1]), n


def compute_factor_ic(panel: MarketPanel, *, progress: Progress = _noop) -> dict:
    """因子 IC 衰减（1/5/10/20 日）与滚动 IC/IR 权重所需的 20 日 IC 序列。"""
    started = time.time()
    A, N, F = panel.raw.shape
    keys = panel.factor_keys
    labels = {f.key: f.label for f in get_factors(panel.factor_set)}
    stock_mask = ~panel.is_etf
    etf_mask = panel.is_etf
    T = len(panel.calendar)

    # ic20 缓存：供滚动 IC/IR 权重使用（股票池与 ETF 池分别计算）
    ic20_stock = np.full((A, F), np.nan, dtype=np.float64)
    ic20_etf = np.full((A, F), np.nan, dtype=np.float64)
    ic5_all = np.full((A, F), np.nan, dtype=np.float64)  # 供因子复核按年份/市场状态切分
    ic_lists: dict[int, dict[str, list[tuple[float, int]]]] = {
        h: {k: [] for k in keys} for h in IC_HORIZONS
    }
    ic20_lists_stock: dict[str, list[float]] = {k: [] for k in keys}
    ic20_lists_etf: dict[str, list[float]] = {k: [] for k in keys}

    progress("[回测] 计算因子 IC（股票池 1/5/10/20 日；ETF 池 20 日）...")
    for a in range(A):
        t = int(panel.anchor_idx[a])
        base_close = panel.close_[t].astype(np.float64, copy=False)
        has_bar = np.isfinite(base_close)
        raw_a = panel.raw[a]
        for h in IC_HORIZONS:
            if t + h >= T:
                continue
            fwd = panel.close_ffill[t + h].astype(np.float64) / base_close - 1.0
            valid_h = has_bar & np.isfinite(fwd)
            for fi, key in enumerate(keys):
                ic, n = spearman_ic(raw_a[stock_mask, fi], fwd[stock_mask], min_obs=80)
                if np.isfinite(ic):
                    # 方向调整：原始值乘以打分方向，统一为「数值越高代表越看多」；
                    # 这样 IC>0 表示按当前打分方向有效，IC<0 表示方向相反。
                    ic = float(ic) * float(panel.directions[fi])
                    ic_lists[h][key].append((ic, n))
                    if h == 20:
                        ic20_stock[a, fi] = ic
                        ic20_lists_stock[key].append(ic)
                    if h == 5:
                        ic5_all[a, fi] = ic
        # ETF 池 20 日 IC
        if t + 20 < T:
            fwd20 = panel.close_ffill[t + 20].astype(np.float64) / base_close - 1.0
            for fi, key in enumerate(keys):
                ic, n = spearman_ic(raw_a[etf_mask, fi], fwd20[etf_mask], min_obs=30)
                if np.isfinite(ic):
                    ic = float(ic) * float(panel.directions[fi])
                    ic20_etf[a, fi] = ic
                    ic20_lists_etf[key].append(ic)
        if (a + 1) % 40 == 0:
            progress(f"        IC 进度 {a + 1}/{A}（{time.time() - started:.0f}s）")

    # 因子统计
    n_tests = len(keys) * len(IC_HORIZONS)
    # Bonferroni 阈值：双侧 alpha=0.05 / 因子数（主检验用 5 日，因 5 日锚点不重叠）
    z_crit = NormalDist().inv_cdf(1.0 - 0.025 / len(keys))
    factor_rows = []
    for fi, key in enumerate(keys):
        row = {
            "key": key,
            "label": labels.get(key, key),
            "by_h": {},
        }
        for h in IC_HORIZONS:
            vals = np.array([v for v, _ in ic_lists[h][key]], dtype=float)
            ns = np.array([n for _, n in ic_lists[h][key]], dtype=float)
            if len(vals) == 0:
                row["by_h"][str(h)] = {
                    "mean_ic": None, "icir": None, "t_stat": None, "positive_ratio": None,
                    "n_periods": 0, "n_obs_avg": 0,
                }
                continue
            mean_ic = float(np.mean(vals))
            std_ic = float(np.std(vals, ddof=1)) if len(vals) > 1 else 0.0
            icir = float(mean_ic / std_ic) if std_ic > 1e-12 else None
            t_stat = float(icir * math.sqrt(len(vals))) if icir is not None else None
            row["by_h"][str(h)] = {
                "mean_ic": _safe_float(mean_ic, 4),
                "icir": _safe_float(icir, 3),
                "t_stat": _safe_float(t_stat, 2),
                "positive_ratio": _safe_float(float(np.mean(vals > 0)), 3),
                "n_periods": int(len(vals)),
                "n_obs_avg": int(round(float(np.mean(ns)))),
            }
        t5 = row["by_h"]["5"]["t_stat"]
        t5v = float(t5) if t5 is not None else 0.0
        row["pass_bonferroni_5d"] = bool(t5 is not None and t5v >= z_crit)
        row["wrong_direction_5d"] = bool(t5 is not None and t5v <= -z_crit)
        factor_rows.append(row)

    sig5 = [r["key"] for r in factor_rows if r["pass_bonferroni_5d"]]
    wrong5 = [r["key"] for r in factor_rows if r["wrong_direction_5d"]]
    t20 = [r["by_h"]["20"]["t_stat"] for r in factor_rows]
    sig20 = [
        r["key"]
        for r, tv in zip(factor_rows, t20)
        if tv is not None and float(tv) >= z_crit
    ]
    wrong20 = [
        r["key"]
        for r, tv in zip(factor_rows, t20)
        if tv is not None and float(tv) <= -z_crit
    ]
    multiple_testing = {
        "n_factors": len(keys),
        "n_horizons": len(IC_HORIZONS),
        "n_tests": n_tests,
        "alpha": 0.05,
        "bonferroni_alpha_per_factor": round(0.05 / len(keys), 5),
        "bonferroni_t_crit_two_sided": round(float(z_crit), 3),
        "primary_horizon": 5,
        "significant_5d_count": len(sig5),
        "significant_5d_factors": sig5,
        "wrong_direction_5d_count": len(wrong5),
        "wrong_direction_5d_factors": wrong5,
        "significant_20d_count": len(sig20),
        "significant_20d_factors": sig20,
        "wrong_direction_20d_count": len(wrong20),
        "wrong_direction_20d_factors": wrong20,
        "note": "IC 已按打分方向调整：正值=按当前打分方向有效，负值=方向相反。5 日 IC 使用每 5 个交易日锚点，前后窗口不重叠；10/20 日窗口存在重叠，t 值会被高估，仅作衰减参考。因子间高度相关且未做多重检验的独立性假设，Bonferroni 仅作参考。",
    }
    progress(
        f"[回测] 因子 IC 完成：5 日正向显著 {len(sig5)} 个、方向相反显著 {len(wrong5)} 个（|t|≥{z_crit:.2f}），"
        f"耗时 {time.time() - started:.1f}s"
    )
    return {
        "horizons": list(IC_HORIZONS),
        "factors": factor_rows,
        "multiple_testing": multiple_testing,
        "ic20_stock": ic20_stock,
        "ic20_etf": ic20_etf,
        "ic5_all": ic5_all,
    }


# ====================================================================== IC/IR 权重
def icir_weight_history(
    panel: MarketPanel,
    schedule_ids: list[int],
    group: str,
    weights_cfg: dict[str, float],
    ic20_all: np.ndarray,
    cfg: BacktestConfig,
) -> tuple[list[dict[str, float]], list[dict]]:
    """滚动 IC/IR 权重：仅使用当前信号日已实现的过去 20 日 IC；50% 收缩到等权。"""
    keys = panel.factor_keys
    F = len(keys)
    base = np.array([max(0.0, float(weights_cfg.get(k, 0.0))) for k in keys], dtype=float)
    if base.sum() <= 0:
        base = np.ones(F, dtype=float)
    base = base / base.sum()
    active = base > 0
    weights_list: list[dict[str, float]] = []
    history: list[dict] = []

    for p, aid in enumerate(schedule_ids):
        t = int(panel.anchor_idx[aid])
        train_ids = [
            int(schedule_ids[q])
            for q in range(p)
            if int(panel.anchor_idx[schedule_ids[q]]) + 20 <= t
        ]
        train_ids = train_ids[-cfg.ic_lookback :]
        fallback = False
        if len(train_ids) < cfg.ic_min_periods:
            w = base.copy()
            fallback = True
            ic_mat = None
        else:
            ic_mat = ic20_all[train_ids]  # (n_train, F)
            mean = np.nanmean(ic_mat, axis=0)
            with np.errstate(invalid="ignore", divide="ignore"):
                std = np.nanstd(ic_mat, axis=0, ddof=1)
            cnt = np.isfinite(ic_mat).sum(axis=0)
            valid_ic = (cnt >= cfg.ic_min_periods) & np.isfinite(std) & (std > 1e-12) & np.isfinite(mean)
            safe_std = np.where(valid_ic, std, 1.0)
            icir = np.where(valid_ic, mean / safe_std, 0.0)
            icir = np.where(np.isfinite(icir) & active, np.maximum(icir, 0.0), 0.0)
            if icir.sum() <= 1e-12:
                w = base.copy()
                fallback = True
            else:
                icir_norm = icir / icir.sum()
                w = cfg.icir_equal_blend * base + (1.0 - cfg.icir_equal_blend) * icir_norm
                w = np.where(active, w, 0.0)
                w = w / w.sum()
        weights_list.append({k: float(w[i]) for i, k in enumerate(keys) if w[i] > 0})
        top_i = int(np.argmax(w))
        history.append(
            {
                "date": panel.anchor_dates[aid],
                "n_train": int(len(train_ids)),
                "fallback_equal": bool(fallback),
                "active_factors": int((w > 1e-9).sum()),
                "top_factor": keys[top_i],
                "top_weight": _safe_float(float(w[top_i]), 4),
                "icir_mean": _safe_float(float(np.nanmean(icir)), 3) if ic_mat is not None else None,
            }
        )
    return weights_list, history


# ====================================================================== 组合模拟
def simulate_portfolio(
    panel: MarketPanel,
    schedule_ids: list[int],
    targets: list[np.ndarray],
    pool: str,
    cfg: BacktestConfig,
) -> dict:
    """按日模拟组合净值；targets[i] 为 schedule_ids[i] 信号日选出的代码下标。

    v0.17：可选市场状态过滤——T-1 日沪深300收盘低于其 regime_ma_window 均线时视为弱市：
    调仓日先全部卖出，再以现金的 regime_position_ratio 重建前5名持仓，其余留现金。
    """
    T = len(panel.calendar)
    anchor_cal = [int(panel.anchor_idx[i]) for i in schedule_ids]
    start_cal = anchor_cal[0]
    exec_map = {c + 1: i for i, c in enumerate(anchor_cal) if c + 1 < T}
    is_etf = panel.is_etf
    limit_pct = panel.limit_pct

    # 市场状态：bench_close[t] < MA(regime_ma_window)[t] 为弱市（用 T-1 日状态决策，避免用未来数据）
    bench_ma = (
        pd.Series(panel.bench_close, dtype=float)
        .rolling(cfg.regime_ma_window, min_periods=cfg.regime_ma_window)
        .mean()
        .to_numpy(dtype=float)
    )
    bear = panel.bench_close < bench_ma  # NaN 比较为 False，自动视为非弱市
    bear = np.where(np.isfinite(bench_ma), bear, False)
    regime_bear_days = int(bear[start_cal:T].sum())

    cash = float(cfg.initial_capital)
    holdings: dict[int, list[int]] = {}  # code_idx -> [shares, buy_calendar_idx]
    equity = np.empty(T - start_cal, dtype=float)
    costs_cum = np.empty(T - start_cal, dtype=float)  # v0.19：每日累计交易成本（供按期限窗口精确切分）
    total_costs = 0.0
    fees_total = 0.0
    slippage_total = 0.0
    gross_traded = 0.0
    trades = 0
    blocked_buys = 0
    blocked_sells = 0
    rebalance_count = 0
    skipped_afford = 0
    regime_bear_rebalances = 0

    for t in range(start_cal, T):
        if t in exec_map:
            rebalance_count += 1
            tgt = targets[exec_map[t]]
            target_set = {int(j) for j in tgt}
            # v0.17 市场状态过滤：T-1 日弱市 → 全部卖出，按比例重建
            deploy_ratio = 1.0
            if cfg.regime_filter and t >= 1 and bool(bear[t - 1]):
                deploy_ratio = float(min(1.0, max(0.0, cfg.regime_position_ratio)))
                regime_bear_rebalances += 1
            if deploy_ratio < 1.0:
                target_set = set()  # 弱市：全部卖出后再按比例重建
            open_row = panel.open_[t].astype(np.float64, copy=False)
            vol_row = panel.volume_[t].astype(np.float64, copy=False)
            prev_row = panel.prev_close[t].astype(np.float64, copy=False)

            # 1) 卖出移出目标池的持仓；仍在 TopK 中的持仓继续持有，不强制卖出重买（降低无谓换手）。
            #    受跌停/停牌限制的持仓保留到下一个调仓日再尝试卖出。
            for j in list(holdings.keys()):
                if j in target_set:
                    continue
                shares, buy_t = holdings[j]
                if t <= buy_t:  # T+1
                    continue
                px_open = open_row[j]
                ok_bar = np.isfinite(px_open) and px_open > 0 and np.isfinite(vol_row[j]) and vol_row[j] > 0
                prev = prev_row[j]
                lim_down = (
                    np.isfinite(prev) and prev > 0
                    and (px_open / prev - 1.0) <= -(limit_pct[j] - cfg.limit_eps)
                )
                if not ok_bar or lim_down:
                    blocked_sells += 1
                    continue
                exec_price = px_open * (1.0 - cfg.slippage)
                gross = shares * exec_price
                fee = trade_fees(gross, "sell", is_etf=bool(is_etf[j]), cfg=cfg)
                slip = shares * px_open - gross
                cash += gross - fee
                fees_total += fee
                slippage_total += slip
                total_costs += fee + slip
                gross_traded += gross
                trades += 1
                del holdings[j]

            # 2) 买入新纳入目标池的标的：用本次可投资金等额分配，整手；
            #    买不起/涨停/停牌则跳过，对应预算留作现金，不追高也不强制满仓。
            buyable: list[int] = []
            for j in tgt:
                j = int(j)
                if j in holdings:
                    continue
                px_open = open_row[j]
                ok_bar = np.isfinite(px_open) and px_open > 0 and np.isfinite(vol_row[j]) and vol_row[j] > 0
                prev = prev_row[j]
                lim_up = (
                    np.isfinite(prev) and prev > 0
                    and (px_open / prev - 1.0) >= (limit_pct[j] - cfg.limit_eps)
                )
                if not ok_bar or lim_up:
                    blocked_buys += 1
                    continue
                buyable.append(j)

            alloc_cash = cash * deploy_ratio
            for j in buyable:
                budget = alloc_cash / len(buyable)
                px_open = float(open_row[j])
                exec_price = px_open * (1.0 + cfg.slippage)
                lot = cfg.lot_size
                denom = exec_price * lot * (1.0 + cfg.commission_rate + cfg.transfer_fee)
                lots = int(budget // denom) if denom > 0 else 0
                shares = lots * lot
                cost = 0.0
                while shares > 0:
                    gross = shares * exec_price
                    fee = trade_fees(gross, "buy", is_etf=bool(is_etf[j]), cfg=cfg)
                    cost = gross + fee
                    if cost <= budget + 1e-9 and cost <= cash + 1e-9:
                        break
                    shares -= lot
                if shares <= 0:
                    skipped_afford += 1
                    continue
                cash -= cost
                buy_slip = shares * exec_price - shares * float(open_row[j])
                fees_total += cost - shares * exec_price
                slippage_total += buy_slip
                total_costs += (cost - shares * exec_price) + buy_slip
                gross_traded += shares * exec_price
                trades += 1
                holdings[j] = [shares, t]
                if cash < 0:
                    cash = 0.0

        # 3) 按收盘价（停牌用最后可得收盘）估值
        eq = cash
        if holdings:
            cf = panel.close_ffill[t]
            for j, (shares, _) in holdings.items():
                v = cf[j]
                if np.isfinite(v):
                    eq += shares * float(v)
        equity[t - start_cal] = eq
        costs_cum[t - start_cal] = total_costs

    dates = panel.calendar[start_cal:T]
    bench = panel.bench_close[start_cal:T].copy()
    avg_eq = float(np.mean(equity)) if len(equity) else 0.0
    return {
        "dates": dates,
        "equity": equity,
        "bench": bench,
        "costs": float(total_costs),
        "cost_series": costs_cum,
        "fees": float(fees_total),
        "slippage_cost": float(slippage_total),
        "gross_traded": float(gross_traded),
        "turnover": float(gross_traded / avg_eq) if avg_eq > 0 else 0.0,
        "trades": int(trades),
        "rebalances": int(rebalance_count),
        "blocked_buys": int(blocked_buys),
        "blocked_sells": int(blocked_sells),
        "skipped_affordability": int(skipped_afford),
        "regime_bear_days": int(regime_bear_days),
        "regime_bear_rebalances": int(regime_bear_rebalances),
        "ending_cash": float(cash),
        "start_date": dates[0] if dates else None,
        "end_date": dates[-1] if dates else None,
        "pool": pool,
    }


def _compute_targets_equal(panel: MarketPanel, comp_eq: np.ndarray, elig_eq: np.ndarray, schedule_ids: list[int], pool: str, top_k: int):
    return [select_targets(panel, comp_eq[aid], elig_eq[aid], pool, top_k) for aid in schedule_ids]


def _curve_points(dates: list[str], equity: np.ndarray, bench: np.ndarray, step: int = 5) -> list[list]:
    eq = np.asarray(equity, dtype=float)
    bm = np.asarray(bench, dtype=float)
    if len(eq) == 0:
        return []
    base = eq[0]
    b0 = bm[0] if bm[0] > 0 else 1.0
    peak = np.maximum.accumulate(eq)
    dd = eq / peak - 1.0
    idx = list(range(0, len(eq), step))
    if idx[-1] != len(eq) - 1:
        idx.append(len(eq) - 1)
    return [
        [dates[i], round(float(eq[i] / base), 4), round(float(bm[i] / b0), 4), round(float(dd[i]), 4)]
        for i in idx
    ]


def _split_positions(n_signals: int, frac: float) -> int:
    return max(1, min(n_signals - 1, int(n_signals * frac)))


def sampled_window_start(dates: list[str] | np.ndarray, years: int = 3, step: int = 5) -> str | None:
    """近 N 年窗口起点（与页面净值曲线采样网格对齐：回测末日倒推 N 年后的第一个采样点）。

    页面净值曲线从回测首日起每 `step` 个交易日采样一次；窗口首日取「最后一个采样网格中
    >= 结束日 - N 年」的第一个点，使页面 KPI 卡、调参评估表与图表窗口完全一致。
    """
    if len(dates) == 0:
        return None
    end = str(dates[-1])[:10]
    try:
        y, m, d = (int(x) for x in end.split("-"))
        yy = y - int(years)
        try:
            start = date(yy, m, d).isoformat()
        except ValueError:
            start = date(yy, m, 28).isoformat()
    except Exception:  # noqa: BLE001
        return None
    first_idx = None
    for i, x in enumerate(dates):
        if str(x) >= start:
            first_idx = i
            break
    if first_idx is None:
        return None
    step = max(1, int(step))
    # 对齐到采样网格（0, step, 2*step, ...），并保证不超过最后一天
    snapped = ((first_idx + step - 1) // step) * step
    if snapped >= len(dates):
        snapped = len(dates) - 1
    return str(dates[snapped])[:10]


def _slice_result_metrics(result: dict, start_date: str | None = None, end_date: str | None = None) -> dict:
    dates = np.array(result["dates"], dtype=object)
    mask = np.ones(len(dates), dtype=bool)
    if start_date:
        mask &= dates >= start_date
    if end_date:
        mask &= dates < end_date
    if int(mask.sum()) < 2:
        return {}
    return compute_metrics(result["equity"][mask], result["bench"][mask])


def _pack_strategy_result(result: dict, split_date: str, cfg: BacktestConfig, curve_step: int = 5) -> dict:
    full = compute_metrics(result["equity"], result["bench"])
    is_m = _slice_result_metrics(result, end_date=split_date)
    oos_m = _slice_result_metrics(result, start_date=split_date)
    # v0.21：近3年窗口指标（日频，起点与净值曲线采样网格对齐），供页面 KPI 卡与调参评估统一使用
    win_start = sampled_window_start(result["dates"], years=3, step=curve_step)
    win_m = _slice_result_metrics(result, start_date=win_start) if win_start else {}
    # v0.19：与曲线同采样步长的累计成本序列（前端按 3 年窗口取差值得到窗口成本）
    cost_curve: list[float] = []
    cs = result.get("cost_series")
    eq_arr = result["equity"]
    if cs is not None and len(cs) == len(eq_arr) and len(eq_arr) > 0:
        idx = list(range(0, len(eq_arr), curve_step))
        if idx[-1] != len(eq_arr) - 1:
            idx.append(len(eq_arr) - 1)
        cost_curve = [round(float(cs[i]), 2) for i in idx]
    return {
        "metrics": {
            "full": _round_metrics(full),
            "in_sample": _round_metrics(is_m),
            "out_of_sample": _round_metrics(oos_m),
            "window": _round_metrics(win_m),
        },
        "curve": _curve_points(result["dates"], result["equity"], result["bench"], step=curve_step),
        "cost_curve": cost_curve,
        "stats": {
            "window_start_date": win_start,
            "rebalances": result["rebalances"],
            "trades": result["trades"],
            "costs": _safe_float(result["costs"], 2),
            "costs_pct": _safe_float(result["costs"] / cfg.initial_capital, 4),
            "fees": _safe_float(result["fees"], 2),
            "slippage_cost": _safe_float(result["slippage_cost"], 2),
            "turnover": _safe_float(result["turnover"], 2),
            "blocked_buys": result["blocked_buys"],
            "blocked_sells": result["blocked_sells"],
            "skipped_affordability": result["skipped_affordability"],
            "start_date": result["start_date"],
            "end_date": result["end_date"],
            "split_date": split_date,
            "initial_capital": cfg.initial_capital,
            "ending_equity": _safe_float(float(result["equity"][-1]), 2) if len(result["equity"]) else None,
        },
    }


# ====================================================================== 历史胜率
def compute_win_rates(panel: MarketPanel, comp_eq: np.ndarray, elig_eq: np.ndarray, top_k: int, cfg: BacktestConfig) -> dict:
    """各池周度锚点 TopK 的历史胜率（信号日收盘 -> 第 h 个交易日收盘，相对沪深300）。"""
    T = len(panel.calendar)
    A = len(panel.anchor_dates)
    out: dict[str, list[dict]] = {}
    for pool in POOLS:
        pool_rows = []
        for h in HORIZONS:
            date_excess: list[float] = []
            date_abs: list[float] = []
            stock_excess: list[float] = []
            stock_ret: list[float] = []
            dates_used: list[str] = []
            for a in range(A):
                t = int(panel.anchor_idx[a])
                if t + h >= T:
                    continue
                tgt = select_targets(panel, comp_eq[a], elig_eq[a], pool, top_k)
                if len(tgt) == 0:
                    continue
                entry = panel.close_[t, tgt].astype(np.float64)
                exit_ = panel.close_ffill[t + h, tgt].astype(np.float64)
                ok = np.isfinite(entry) & np.isfinite(exit_) & (entry > 0)
                if not ok.any():
                    continue
                rets = exit_[ok] / entry[ok] - 1.0
                bench_ret = float(panel.bench_close[t + h] / panel.bench_close[t] - 1.0)
                ex = rets - bench_ret
                date_excess.append(float(np.mean(ex)))
                date_abs.append(float(np.mean(rets)))
                stock_excess.extend(ex.tolist())
                stock_ret.extend(rets.tolist())
                dates_used.append(panel.anchor_dates[a])

            n_dates = len(date_excess)
            if n_dates == 0:
                pool_rows.append({"h": h, "n_dates": 0})
                continue
            wins = sum(1 for v in date_excess if v > 0)
            abs_wins = sum(1 for v in date_abs if v > 0)
            ci_low, ci_high = wilson_interval(wins, n_dates)
            # 非重叠子样本：h=5 每周期间隔 5 日不重叠；h=10 每 2 个锚点；h=20 每 4 个锚点
            stride = max(1, int(math.ceil(h / float(cfg.anchor_step))))
            ind_ex = date_excess[::stride]
            ind_wins = sum(1 for v in ind_ex if v > 0)
            ind_ci_low, ind_ci_high = wilson_interval(ind_wins, len(ind_ex))
            n_stock = len(stock_excess)
            pool_rows.append(
                {
                    "h": h,
                    "n_dates": n_dates,
                    "n_stock_obs": n_stock,
                    "win_rate": _safe_float(wins / n_dates, 4),
                    "ci_low": _safe_float(ci_low, 4),
                    "ci_high": _safe_float(ci_high, 4),
                    "abs_win_rate": _safe_float(abs_wins / n_dates, 4),
                    "mean_excess": _safe_float(float(np.mean(date_excess)) * 100.0, 3),
                    "median_excess": _safe_float(float(np.median(date_excess)) * 100.0, 3),
                    "mean_return": _safe_float(float(np.mean(date_abs)) * 100.0, 3),
                    "stock_win_rate": _safe_float(sum(1 for v in stock_excess if v > 0) / n_stock, 4),
                    "stock_mean_excess": _safe_float(float(np.mean(stock_excess)) * 100.0, 3),
                    "ind_n_dates": len(ind_ex),
                    "ind_win_rate": _safe_float(ind_wins / len(ind_ex), 4) if ind_ex else None,
                    "ind_ci_low": _safe_float(ind_ci_low, 4),
                    "ind_ci_high": _safe_float(ind_ci_high, 4),
                    "start": dates_used[0],
                    "end": dates_used[-1],
                }
            )
        out[pool] = pool_rows
    return out


# ====================================================================== 参数敏感性
def run_sensitivity(
    panel: MarketPanel,
    comp_eq: np.ndarray,
    elig_eq: np.ndarray,
    cfg: BacktestConfig,
    *,
    progress: Progress = _noop,
) -> dict:
    """主板·等权：TopK × 调仓间隔 的样本外参数敏感性网格。"""
    top_ks = sorted(set([3, 5, 8, 10, int(cfg.top_k)]))
    intervals = sorted(set([10, 20, 40, int(cfg.rebalance_days)]))
    rows = []
    for top_k in top_ks:
        for interval in intervals:
            sched = schedule_anchor_ids(panel, interval, cfg.anchor_step)
            if len(sched) < 3:
                continue
            targets = _compute_targets_equal(panel, comp_eq, elig_eq, sched, "main", top_k)
            res = simulate_portfolio(panel, sched, targets, "main", cfg)
            split_pos = _split_positions(len(sched), cfg.sample_split)
            split_date = panel.calendar[int(panel.anchor_idx[sched[split_pos]])]
            full = compute_metrics(res["equity"], res["bench"])
            oos = _slice_result_metrics(res, start_date=split_date)
            rows.append(
                {
                    "top_k": int(top_k),
                    "rebalance_days": int(interval),
                    "n_rebalances": len(sched),
                    "is_baseline": bool(top_k == cfg.top_k and interval == cfg.rebalance_days),
                    "full": _round_metrics(full),
                    "oos": _round_metrics(oos),
                    "costs": _safe_float(res["costs"], 2),
                    "turnover": _safe_float(res["turnover"], 2),
                }
            )
    # OOS 年化超额排名
    order = sorted(
        range(len(rows)),
        key=lambda i: -(rows[i]["oos"].get("excess_annualized_return") or -9.99),
    )
    for rank, i in enumerate(order, 1):
        rows[i]["oos_rank"] = rank
    valid_oos = [r["oos"].get("excess_annualized_return") for r in rows if r["oos"].get("excess_annualized_return") is not None]
    pos_count = sum(1 for v in valid_oos if v > 0)
    base_row = next((r for r in rows if r["is_baseline"]), None)
    best = rows[order[0]] if order else None
    summary = {
        "pool": "main",
        "strategy": "equal",
        "n_combinations": len(rows),
        "oos_positive_count": int(pos_count),
        "oos_best_top_k": best["top_k"] if best else None,
        "oos_best_rebalance_days": best["rebalance_days"] if best else None,
        "oos_best_excess": best["oos"].get("excess_annualized_return") if best else None,
        "oos_worst_excess": min(valid_oos) if valid_oos else None,
        "baseline_top_k": cfg.top_k,
        "baseline_rebalance_days": cfg.rebalance_days,
        "baseline_oos_rank": base_row.get("oos_rank") if base_row else None,
        "baseline_oos_excess": base_row["oos"].get("excess_annualized_return") if base_row else None,
        "note": "网格仅用于观察参数稳健性，不用它反向挑选最优参数；样本外仍为正的组合占比与基准排名比单看最优值更重要。",
    }
    progress(
        f"[回测] 参数敏感性：{len(rows)} 组，样本外年化超额为正 {pos_count}/{len(valid_oos)}，"
        f"基准({cfg.top_k},{cfg.rebalance_days}) 排名 {summary['baseline_oos_rank']}/{len(rows)}"
    )
    return {"summary": summary, "rows": rows}


def run_phase_sensitivity(
    panel: MarketPanel,
    comp_eq: np.ndarray,
    elig_eq: np.ndarray,
    cfg: BacktestConfig,
    *,
    progress: Progress = _noop,
) -> dict:
    """调仓相位敏感性：同一策略仅平移首次调仓锚点（0..stride-1），观察结果是否依赖某一条日期路径。"""
    stride = max(1, int(round(cfg.rebalance_days / cfg.anchor_step)))
    A = len(panel.anchor_dates)
    dates = np.array(panel.anchor_dates, dtype=object)
    rows = []
    for phase in range(stride):
        sched = list(range(phase, A, stride))
        if len(sched) < 3:
            continue
        res = simulate_portfolio(
            panel, sched, _compute_targets_equal(panel, comp_eq, elig_eq, sched, "main", cfg.top_k), "main", cfg
        )
        full = compute_metrics(res["equity"], res["bench"])
        val_sched = [i for i in sched if dates[i] > cfg.review_split_date]
        val_metrics: dict = {}
        val_stats: dict = {}
        if len(val_sched) >= 2:
            res_v = simulate_portfolio(
                panel,
                val_sched,
                _compute_targets_equal(panel, comp_eq, elig_eq, val_sched, "main", cfg.top_k),
                "main",
                cfg,
            )
            val_metrics = _round_metrics(compute_metrics(res_v["equity"], res_v["bench"]))
            val_stats = {
                "start": panel.calendar[int(panel.anchor_idx[val_sched[0]])],
                "rebalances": len(val_sched),
                "costs": _safe_float(res_v["costs"], 2),
            }
        rows.append(
            {
                "phase": int(phase),
                "first_signal": panel.anchor_dates[sched[0]],
                "rebalances": len(sched),
                "full": _round_metrics(full),
                "validation": val_metrics,
                "validation_stats": val_stats,
            }
        )

    def _metric_range(field: str, metric: str):
        vals = [r[field].get(metric) for r in rows if r.get(field, {}).get(metric) is not None]
        if not vals:
            return {}
        return {
            "min": min(vals),
            "max": max(vals),
            "mean": _safe_float(float(np.mean(vals)), 4),
            "median": _safe_float(float(np.median(vals)), 4),
            "positive_count": int(sum(1 for v in vals if v > 0)),
            "n": len(vals),
        }

    val_excess = _metric_range("validation", "excess_annualized_return")
    val_ann = _metric_range("validation", "annualized_return")
    full_excess = _metric_range("full", "excess_annualized_return")
    summary = {
        "pool": "main",
        "strategy": "equal",
        "rebalance_days": cfg.rebalance_days,
        "n_phases": len(rows),
        "validation_start_rule": f"信号日 > {cfg.review_split_date}（2023-01 起）",
        "validation_excess": val_excess,
        "validation_annual": val_ann,
        "full_excess": full_excess,
        "note": "调仓相位=把每 20 个交易日一次的调仓日程在 4 个周度锚点间平移；基本面完全相同，仅首次调仓日不同。区间越宽说明结果越依赖单一路径、稳健性越差。",
    }
    progress(
        "[回测] 调仓相位敏感性：后段年化超额范围 "
        f"{(val_excess.get('min') or 0)*100:.1f}% ~ {(val_excess.get('max') or 0)*100:.1f}%，"
        f"为正 {val_excess.get('positive_count', 0)}/{val_excess.get('n', 0)} 个相位"
    )
    return {"summary": summary, "rows": rows}


# ====================================================================== 主流程
def _overfitting_summary(strategies: dict, sensitivity: dict, factor_ic: dict, phase_sens: dict | None = None) -> dict:
    rows = []
    for pool in POOLS:
        for strat in ("equal", "icir"):
            item = strategies.get(pool, {}).get(strat)
            if not item:
                continue
            m = item["metrics"]
            rows.append(
                {
                    "pool": pool,
                    "strategy": strat,
                    "is_excess": (m.get("in_sample") or {}).get("excess_annualized_return"),
                    "oos_excess": (m.get("out_of_sample") or {}).get("excess_annualized_return"),
                    "is_sharpe": (m.get("in_sample") or {}).get("sharpe"),
                    "oos_sharpe": (m.get("out_of_sample") or {}).get("sharpe"),
                    "degradation": _safe_float(
                        ((m.get("out_of_sample") or {}).get("excess_annualized_return") or 0.0)
                        - ((m.get("in_sample") or {}).get("excess_annualized_return") or 0.0),
                        4,
                    ),
                }
            )
    mt = factor_ic["multiple_testing"]
    sens = sensitivity["summary"]
    checks = [
            {
                "name": "样本外评估",
                "detail": "按调仓日时间前60%/后40%切分；全区间与样本外分别报告，IC/IR权重只用滚动历史。",
                "status": "info",
            },
            {
                "name": "参数敏感性",
                "detail": f"主板等权 TopK×调仓间隔 {sens['n_combinations']} 组中，样本外年化超额为正 {sens['oos_positive_count']} 组；基准排名 {sens['baseline_oos_rank']}/{sens['n_combinations']}。",
                "status": "good" if sens["oos_positive_count"] >= max(1, sens["n_combinations"] // 2) else "warn",
            },
            {
                "name": "多重检验",
                "detail": f"{mt.get('n_factors', '')} 因子 Bonferroni 双侧阈值 |t|≥{mt['bonferroni_t_crit_two_sided']}（5日IC，已按打分方向调整）：正向显著 {mt['significant_5d_count']} 个，方向相反显著 {mt['wrong_direction_5d_count']} 个。",
                "status": "good" if mt["significant_5d_count"] > 0 and mt["wrong_direction_5d_count"] == 0 else "warn",
            },
            {
                "name": "幸存者偏差（未消除）",
                "detail": "标的池为当前在市证券，未含已退市/历史ST状态；结果可能偏乐观。",
                "status": "warn",
            },
        ]
    if phase_sens:
        ps = phase_sens.get("summary", {})
        ve = ps.get("validation_excess", {})
        fe = ps.get("full_excess", {})
        checks.append(
            {
                "name": "调仓相位敏感性",
                "detail": (
                    f"主板等权 {ps.get('n_phases', 0)} 个调仓相位：后段（2023-01 起）年化超额范围 "
                    f"{(ve.get('min') or 0)*100:.1f}% ~ {(ve.get('max') or 0)*100:.1f}%（为正 {ve.get('positive_count', 0)}/{ve.get('n', 0)}）；"
                    f"全区间范围 {(fe.get('min') or 0)*100:.1f}% ~ {(fe.get('max') or 0)*100:.1f}%（为正 {fe.get('positive_count', 0)}/{fe.get('n', 0)}，均值 {(fe.get('mean') or 0)*100:.1f}%）。"
                ),
                "status": (
                    "good"
                    if (ve.get("positive_count", 0) >= max(1, (ve.get("n", 1) * 3) // 4)
                        and fe.get("positive_count", 0) >= max(1, (fe.get("n", 1) * 3) // 4)
                        and ((ve.get("max") or 0) - (ve.get("min") or 0)) <= 0.05)
                    else "warn"
                ),
            }
        )
    return {
        "rows": rows,
        "parameter_sensitivity": sens,
        "phase_sensitivity": phase_sens["summary"] if phase_sens else None,
        "multiple_testing": mt,
        "checks": checks,
    }


def run_backtest(
    conn: sqlite3.Connection,
    cfg: BacktestConfig | None = None,
    *,
    progress: Progress = _noop,
    store_result: bool = True,
) -> dict:
    started = time.time()
    cfg = cfg or BacktestConfig()
    panel = load_market_panel(conn, cfg, progress=progress)
    keys = panel.factor_keys
    weights_cfg, _weight_rows = resolve_weights(
        get_factors(cfg.factor_set), V2_WEIGHTS_PATH if cfg.factor_set == "v2" else None
    )

    # 1) 全锚点等权打分（现行权重）
    progress(f"[回测] 在 {len(panel.anchor_dates)} 个锚点复现截面打分 ...")
    A, N = len(panel.anchor_dates), len(panel.codes)
    comp_eq = np.full((A, N), np.nan, dtype=np.float32)
    elig_eq = np.zeros((A, N), dtype=bool)
    for a in range(A):
        comp_eq[a], elig_eq[a] = score_cross_section(panel, a, weights_cfg, cfg)

    # 2) 因子 IC / 衰减 / 多重检验
    factor_ic = compute_factor_ic(panel, progress=progress)
    ic20_stock = factor_ic.pop("ic20_stock")
    ic20_etf = factor_ic.pop("ic20_etf")
    ic5_all = factor_ic.pop("ic5_all")

    # 2.5) 因子复核：前段判方向、后段验证、年度/市场状态、定义诊断
    from .factor_review import build_factor_review  # 局部导入，避免模块循环依赖

    factor_review = build_factor_review(
        panel, ic5_all, weights_cfg, comp_eq, elig_eq, cfg, progress=progress
    )

    # 3) 默认调仓计划
    sched = schedule_anchor_ids(panel, cfg.rebalance_days, cfg.anchor_step)
    split_pos = _split_positions(len(sched), cfg.sample_split)
    split_date = panel.calendar[int(panel.anchor_idx[sched[split_pos]])]

    # 4) 滚动 IC/IR 权重（股票组：主板+创业板共用；ETF 单独）
    progress("[回测] 计算滚动 IC/IR 权重（仅用已实现历史，50% 收缩到等权）...")
    w_hist_stock, hist_stock = icir_weight_history(panel, sched, "stock", weights_cfg, ic20_stock, cfg)
    w_hist_etf, hist_etf = icir_weight_history(panel, sched, "etf", weights_cfg, ic20_etf, cfg)

    # 5) 策略回测：3 池 × 等权/ICIR
    strategies: dict[str, dict] = {}
    for pool in POOLS:
        strategies[pool] = {}
        # 等权（现行配置）
        targets = _compute_targets_equal(panel, comp_eq, elig_eq, sched, pool, cfg.top_k)
        res = simulate_portfolio(panel, sched, targets, pool, cfg)
        strategies[pool]["equal"] = _pack_strategy_result(res, split_date, cfg)
        # IC/IR
        w_hist = w_hist_etf if pool == "etf" else w_hist_stock
        targets_icir = []
        for i, aid in enumerate(sched):
            c_i, e_i = score_cross_section(panel, aid, w_hist[i], cfg)
            targets_icir.append(select_targets(panel, c_i, e_i, pool, cfg.top_k))
        res_i = simulate_portfolio(panel, sched, targets_icir, pool, cfg)
        strategies[pool]["icir"] = _pack_strategy_result(res_i, split_date, cfg)
        strategies[pool]["icir"]["weight_history"] = hist_etf if pool == "etf" else hist_stock
        progress(
            f"        {POOL_LABELS[pool]}：等权全区间收益 {strategies[pool]['equal']['metrics']['full'].get('total_return', 0) * 100:.1f}% / "
            f"ICIR {strategies[pool]['icir']['metrics']['full'].get('total_return', 0) * 100:.1f}%"
        )

    # 5.5) 市场状态过滤效果对照：仅主板等权关闭过滤重跑，用于量化过滤器对回撤/收益的贡献
    if cfg.regime_filter:
        from dataclasses import replace as _dc_replace

        cfg_nof = _dc_replace(cfg, regime_filter=False)
        targets_nof = _compute_targets_equal(panel, comp_eq, elig_eq, sched, "main", cfg.top_k)
        res_nof = simulate_portfolio(panel, sched, targets_nof, "main", cfg_nof)
        strategies["main"]["equal_nofilter"] = _pack_strategy_result(res_nof, split_date, cfg)
        progress(
            f"        [对照] 主板等权（无状态过滤）回撤 {strategies['main']['equal_nofilter']['metrics']['full'].get('max_drawdown', 0) * 100:.1f}%"
        )

    # 6) 历史胜率
    progress("[回测] 计算历史胜率（周度锚点 TopK，5/10/20 日相对沪深300）...")
    win_rate = compute_win_rates(panel, comp_eq, elig_eq, cfg.top_k, cfg)

    # 7) 参数敏感性 & 调仓相位敏感性
    sensitivity = run_sensitivity(panel, comp_eq, elig_eq, cfg, progress=progress)
    phase_sens = run_phase_sensitivity(panel, comp_eq, elig_eq, cfg, progress=progress)

    # 8) 汇总
    overfit = _overfitting_summary(strategies, sensitivity, factor_ic, phase_sens)
    main_eq_full = strategies["main"]["equal"]["metrics"]["full"]
    main_eq_oos = strategies["main"]["equal"]["metrics"]["out_of_sample"]
    report = {
        "available": True,
        "generated_at": now_str(),
        "elapsed_sec": round(time.time() - started, 1),
        "data": {
            "start": panel.calendar[0],
            "end": panel.calendar[-1],
            "backtest_start": panel.calendar[int(panel.anchor_idx[0])],
            "backtest_end": panel.calendar[-1],
            "warmup_anchors": len(panel.anchor_dates),
            "n_anchors": len(panel.anchor_dates),
            "n_codes": len(panel.codes),
            "n_main": int((panel.pools == "main").sum()),
            "n_chinext": int((panel.pools == "chinext").sum()),
            "n_etf": int((panel.pools == "etf").sum()),
            "benchmark": BENCHMARK_NAME,
            "benchmark_symbol": BENCHMARK_SYMBOL,
            "benchmark_source": "腾讯指数日线（sh000300）",
            "split_date": split_date,
            "rebalance_anchors": len(sched),
            "rebalance_dates": [panel.anchor_dates[i] for i in sched],
        },
        "config": cfg.meta(),
        "summary": {
            "pool": "main",
            "strategy": "equal",
            "full": main_eq_full,
            "out_of_sample": main_eq_oos,
            "split_date": split_date,
            "top_k": cfg.top_k,
            "rebalance_days": cfg.rebalance_days,
        },
        "strategies": strategies,
        "win_rate": win_rate,
        "parameter_sensitivity": sensitivity,
        "phase_sensitivity": phase_sens,
        "factor_ic": factor_ic,
        "factor_review": factor_review,
        "overfitting": overfit,
        "method_notes": [
            "执行：信号在交易日收盘后生成，下一交易日开盘成交；T+1；停牌（无K线或成交量为0）与开盘涨跌停不可成交；默认每20个交易日调仓，等权持有各池前5名。",
            "调仓方式：调仓日仅卖出移出前5名的持仓，用回款等额买入新纳入标的；仍在前5名内的持仓继续持有，不强制卖出重买。组合建仓后权重随价格自然漂移，不每日再平衡。",
            "市场状态过滤（v0.17）：T-1日沪深300收盘低于其60日均线时视为弱市，调仓日先全部卖出、再以现金的60%（regime_position_ratio 可调）等权重建前5名持仓（其余留现金）；报告附主板等权关闭过滤的对照路径。",
            "导入数据因子（v0.17）：资金流/龙虎榜/融资/财务/概念热度因子依赖外部导入数据，缺失时该因子在本截面缺省、其权重自动不计入分母，不影响其余因子打分；财务按公告日期+1天做 PIT 对齐。",
            "成本：佣金万2.5（最低5元，双向）、卖出印花税0.05%（ETF免）、过户费0.001%（双向）、单边滑点0.1%；均计入组合成本。",
            "样本切分：按调仓日时间前60%为样本内评估区间、后40%为样本外评估区间；滚动IC/IR权重只使用当前信号日已实现的过去20日IC，并50%收缩到等权，从未使用未来收益。",
            "历史胜率：周度锚点各池前5名，信号日收盘至第h个交易日收盘的等权收益减同期沪深300；超额>0为胜；给出信号日胜率与Wilson 95%区间，并另报非重叠子样本胜率（h=10每2个锚点、h=20每4个锚点）。胜率为信号统计、未扣交易成本，且周度信号与月度组合调仓并不相同，不能直接与组合净值收益互换。",
            "参数敏感性：主板等权，TopK∈{3,5,8,10} × 调仓间隔∈{10,20,40} 个交易日，共12组；不据此反向优选参数。",
            "调仓相位敏感性：保持每20个交易日调仓不变，仅把首次调仓锚点在 0~3 四个周度锚点间平移，重跑4条路径；若后段年化超额范围很宽，说明结果高度依赖单一路径、稳健性不足。",
            "因子复核：前段（2017-05~2022-12）判定方向、后段（2023-01起）只验证；后段曾被 v0.3 使用，不是首次盲测。IC 已按当前打分方向调整；建议方向只用于候选对照，不自动改配置。",
            f"因子IC：{len(panel.factor_keys)} 因子在股票池的1/5/10/20日截面Spearman秩相关，已乘以打分方向（正值=按当前打分方向有效，负值=当前方向相反）；多重检验用Bonferroni（{len(panel.factor_keys)} 因子，双侧α=0.05）阈值，5日IC为主检验（周度锚点不重叠）。",
            "基准：沪深300指数（sh000300）收盘价；组合首日归一化，基准同日归一化。",
        ],
        "limitations": [
            "只前复权日线：涨跌停以开盘相对前一可得收盘的涨跌幅近似判断（主板/ETF 10%、创业板 20%，容差0.3个百分点），无法精确到分、也不能识别除权日；成交约束可能偏严或偏松。",
            "幸存者偏差：标的池来自当前证券列表与当前ST状态，未包含已退市证券与历史时点ST状态；2017-2026 长样本的幸存者偏差比 2023-2026 更严重（期间退市/被并购股票不在库中），早期结果可能明显偏乐观。",
            "调仓相位高度敏感：对同一组信号，仅平移首次调仓日就可能让后段收益从显著为负变为显著为正；单一路径的回测结果不能作为有效性证据，需结合相位范围与参数网格判断。",
            "因子复核只说明历史关系与方向稳定性，不保证未来；因子 IC 改善不等于 TopK 等权组合收益改善（本次候选方向后段平均 IC 提升、但后段组合收益反而更差，见因子复核）。",
            "上市交易日数按库内K线根数近似；历史区间起始于2022-09-01，前80个交易日仅用于因子预热。",
            "免费接口无SLA；停牌期间按最后可得收盘价估值；前复权价格隐含分红再投资，未单独处理现金分红/配股。",
            "胜率统计基于周度信号，10/20日持有窗口存在重叠，普通t值与Wilson区间可能偏窄；已附非重叠子样本结果供对照。",
            "所有绩效/胜率均为历史统计与模型假设结果，不构成投资建议，不承诺未来收益。",
        ],
    }
    if store_result:
        store.set_meta(conn, "backtest_report", report)
        store.set_meta(
            conn,
            "backtest_summary",
            {
                "generated_at": report["generated_at"],
                "factor_set": cfg.factor_set,
                "data_end": panel.calendar[-1],
                "backtest_start": report["data"]["backtest_start"],
                "split_date": split_date,
                "top_k": cfg.top_k,
                "rebalance_days": cfg.rebalance_days,
                "main_equal_total": main_eq_full.get("total_return"),
                "main_equal_ann": main_eq_full.get("annualized_return"),
                "main_equal_excess": main_eq_full.get("excess_annualized_return"),
                "main_equal_mdd": main_eq_full.get("max_drawdown"),
                "main_equal_oos_excess": main_eq_oos.get("excess_annualized_return"),
            },
        )
        conn.commit()
    progress(
        f"[回测] 完成：主板等权 全区间年化 {main_eq_full.get('annualized_return', 0) * 100:.1f}% / "
        f"超额 {main_eq_full.get('excess_annualized_return', 0) * 100:.1f}%，"
        f"最大回撤 {main_eq_full.get('max_drawdown', 0) * 100:.1f}%；耗时 {report['elapsed_sec']}s"
    )
    return report
