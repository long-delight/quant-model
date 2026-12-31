"""历史因子面板：把已注册的 24 个日线因子按「逐日全历史」方式向量化计算。

为什么需要它：
- 打分模块的 `compute_factors(df)` 只计算最新一天，适合每日选股；
- 严谨回测需要在许多历史截面上复算同一批因子，逐日逐股调用会非常慢；
- 本模块对单只标的的价格序列一次性算出每个交易日的因子值，公式与
  `quantlab/factors/library.py` 保持一致（测试中逐项对比）。

约定：
- 输入为按 trade_date 升序的单只标的 OHLCV 数组；
- 输出 dict[factor_key] -> np.ndarray（长度与输入一致，不可用日为 NaN）；
- 个股在某日的历史长度不足 `FactorDef.min_bars` 时该因子为 NaN。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .factors import get_factors


def _empty(n: int) -> np.ndarray:
    return np.full(n, np.nan, dtype=np.float64)


def _clip_arr(x: np.ndarray, lo: float = 0.0, hi: float = 100.0) -> np.ndarray:
    return np.clip(x, lo, hi)


def _roll_mean(x: np.ndarray, w: int, min_periods: int | None = None) -> np.ndarray:
    """尾随滚动均值；默认要求满窗口。"""
    n = len(x)
    out = _empty(n)
    if n < w:
        return out
    if not np.isnan(x).any():
        cs = np.concatenate(([0.0], np.cumsum(x, dtype=np.float64)))
        out[w - 1 :] = (cs[w:] - cs[:-w]) / float(w)
        return out
    mp = w if min_periods is None else min_periods
    return pd.Series(x, dtype=float).rolling(w, min_periods=mp).mean().to_numpy(dtype=float)


def _roll_sum(x: np.ndarray, w: int) -> np.ndarray:
    n = len(x)
    out = _empty(n)
    if n < w:
        return out
    cs = np.concatenate(([0.0], np.cumsum(x, dtype=np.float64)))
    out[w - 1 :] = cs[w:] - cs[:-w]
    return out


def _roll_min(x: np.ndarray, w: int) -> np.ndarray:
    n = len(x)
    out = _empty(n)
    if n < w:
        return out
    win = np.lib.stride_tricks.sliding_window_view(x, w)
    out[w - 1 :] = win.min(axis=1)
    return out


def _roll_max(x: np.ndarray, w: int) -> np.ndarray:
    n = len(x)
    out = _empty(n)
    if n < w:
        return out
    win = np.lib.stride_tricks.sliding_window_view(x, w)
    out[w - 1 :] = win.max(axis=1)
    return out


def _shift(x: np.ndarray, k: int) -> np.ndarray:
    n = len(x)
    out = _empty(n)
    if k < n:
        out[k:] = x[: n - k]
    return out


def _wild_ewm(x: np.ndarray, alpha: float, min_periods: int) -> np.ndarray:
    return (
        pd.Series(x, dtype=float)
        .ewm(alpha=alpha, adjust=False, min_periods=min_periods)
        .mean()
        .to_numpy(dtype=float)
    )


def compute_factor_arrays(
    open_: np.ndarray,
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    volume: np.ndarray,
    version: str = "v1",
    amount: np.ndarray | None = None,
    turnover: np.ndarray | None = None,
    extra: dict[str, np.ndarray | None] | None = None,
    limit_pct: float = 0.10,
) -> dict[str, np.ndarray]:
    """对单只标的逐日计算全部已注册因子。version='v2' 时计算去饱和连续化的 v2 定义。

    extra：v0.17 导入数据因子所需的附加序列（键为 imp_<dataset>_<field>，与个股 K 线逐日对齐），
    缺失的键视为全 NaN（对应因子缺省）。limit_pct：该标的涨停阈值（创业板 0.20）。
    """
    if str(version).lower() in ("v2", "2"):
        from .factors.library_v2 import compute_factor_arrays_v2

        return compute_factor_arrays_v2(open_, high, low, close, volume)
    open_ = np.asarray(open_, dtype=np.float64)
    high = np.asarray(high, dtype=np.float64)
    low = np.asarray(low, dtype=np.float64)
    close = np.asarray(close, dtype=np.float64)
    volume = np.asarray(volume, dtype=np.float64)
    amt = np.asarray(amount, dtype=np.float64) if amount is not None else None
    to = np.asarray(turnover, dtype=np.float64) if turnover is not None else None
    n = len(close)
    out: dict[str, np.ndarray] = {}
    if n == 0:
        return {f.key: _empty(0) for f in get_factors()}

    # ---- 共用中间量 ----
    ma5 = _roll_mean(close, 5)
    ma10 = _roll_mean(close, 10)
    ma20 = _roll_mean(close, 20)
    ma60 = _roll_mean(close, 60)
    low20_min = _roll_min(low, 20)
    high60_max = _roll_max(high, 60)
    low60_min = _roll_min(low, 60)

    # 1) position
    arr = _empty(n)
    valid = high60_max > low60_min
    arr[valid] = 100.0 - (close[valid] - low60_min[valid]) / (high60_max[valid] - low60_min[valid]) * 100.0
    eq = np.isfinite(high60_max) & np.isfinite(low60_min) & (high60_max <= low60_min)
    arr[eq] = 50.0
    out["position"] = _clip_arr(arr)

    # 2) volume
    prev5 = _shift(_roll_mean(volume, 5), 1)
    arr = _empty(n)
    ok = np.isfinite(prev5) & (prev5 > 0) & (volume > 0)
    r = np.divide(volume, prev5, out=np.full(n, np.nan), where=ok)
    with np.errstate(invalid="ignore"):
        seg1 = ok & (r <= 1)
        seg2 = ok & (r > 1) & (r <= 3)
        seg3 = ok & (r > 3) & (r <= 5)
        seg4 = ok & (r > 5)
        arr[seg1] = 50.0 * r[seg1]
        arr[seg2] = 50.0 + (r[seg2] - 1.0) * 25.0
        arr[seg3] = 100.0 - (r[seg3] - 3.0) * 10.0
        arr[seg4] = np.maximum(50.0, 100.0 - (r[seg4] - 3.0) * 10.0)
    out["volume"] = _clip_arr(arr)

    # 3) momentum
    ret20 = (close / _shift(close, 20) - 1.0) * 100.0
    ema12 = pd.Series(close).ewm(span=12, adjust=False).mean().to_numpy()
    ema26 = pd.Series(close).ewm(span=26, adjust=False).mean().to_numpy()
    dif = ema12 - ema26
    dea = pd.Series(dif).ewm(span=9, adjust=False).mean().to_numpy()
    hist = dif - dea
    arr = 50.0 + ret20 * 5.0 + np.where(hist > 0, 10.0, 0.0)
    out["momentum"] = _clip_arr(arr)

    # 4) volatility
    prev_close = _shift(close, 1)
    with np.errstate(invalid="ignore"):
        tr = np.maximum.reduce(
            [
                high - low,
                np.abs(high - prev_close),
                np.abs(low - prev_close),
            ]
        )
    # 首日 prev_close 为 NaN：abs 结果为 NaN；用 high-low 兜底（与 pandas max(skipna=True) 一致）
    tr[0] = high[0] - low[0]
    atr = _roll_mean(tr, 14)
    arr = 100.0 - (atr / close) * 100.0 * 12.0
    out["volatility"] = _clip_arr(arr)

    # 5) bias（v0.16：MA60 连续乖离 (MA60-close)/MA60×100，不再截断）
    with np.errstate(invalid="ignore", divide="ignore"):
        out["bias"] = np.where(ma60 > 0, (ma60 - close) / ma60 * 100.0, np.nan)

    # 6) oversold
    delta = _empty(n)
    if n > 1:
        delta[1:] = np.diff(close)
    gain = np.where(np.isnan(delta), np.nan, np.maximum(delta, 0.0))
    loss = np.where(np.isnan(delta), np.nan, np.maximum(-delta, 0.0))
    avg_gain = _wild_ewm(gain, 1.0 / 24.0, 24)
    avg_loss = _wild_ewm(loss, 1.0 / 24.0, 24)
    rsi = _empty(n)
    ok = np.isfinite(avg_gain) & np.isfinite(avg_loss)
    both_zero = ok & (avg_loss == 0) & (avg_gain == 0)
    loss_zero = ok & (avg_loss == 0) & (avg_gain != 0)
    normal = ok & (avg_loss > 0)
    rsi[both_zero] = 50.0
    rsi[loss_zero] = 100.0
    rsi[normal] = 100.0 - 100.0 / (1.0 + avg_gain[normal] / avg_loss[normal])
    out["oversold"] = _clip_arr(100.0 - rsi)

    # 7) trend
    arr = np.zeros(n)
    arr = np.where(np.isfinite(ma5) & np.isfinite(ma10) & np.isfinite(ma20), arr, np.nan)
    ok = np.isfinite(arr)
    arr[ok & (ma5 > ma10) & (ma10 > ma20)] += 30.0
    arr[ok & (close > ma20)] += 20.0
    ma20_prev5 = _shift(ma20, 5)
    arr[ok & (ma20 > ma20_prev5)] += 30.0
    bias_pct = (close / ma20 - 1.0) * 100.0
    arr[ok & (bias_pct >= 0.0) & (bias_pct <= 8.0)] += 20.0
    out["trend"] = _clip_arr(arr)

    # 8) trend_stock
    ma20_prev5 = _shift(ma20, 5)
    ma60_prev10 = _shift(ma60, 10)
    low20_recent = low20_min
    low20_prior = _shift(low20_min, 20)
    mean10 = _roll_mean(close, 10)
    mean10_prior = _shift(mean10, 10)
    arr = np.zeros(n)
    ok = np.isfinite(ma20_prev5) & np.isfinite(ma60_prev10) & np.isfinite(low20_prior) & np.isfinite(mean10_prior)
    arr[~ok] = np.nan
    arr[ok & (ma20 > ma20_prev5)] += 25.0
    arr[ok & (ma60 > ma60_prev10)] += 25.0
    arr[ok & (low20_recent > low20_prior)] += 25.0
    arr[ok & (mean10 > mean10_prior)] += 25.0
    out["trend_stock"] = _clip_arr(arr)

    # 9) price_volume
    dclose = np.zeros(n)
    if n > 1:
        dclose[1:] = np.diff(close)
    direction = np.sign(dclose)
    obv = np.cumsum(direction * volume)
    obv_ma20 = _roll_mean(obv, 20)
    up_contrib = np.where(dclose > 0, volume, 0.0)
    down_contrib = np.where(dclose < 0, volume, 0.0)
    # 只统计当前日在内最近 4 个「收益日」（对应 library 中 last5 的 diff 后 4 个有效差值）
    up4 = _roll_sum(up_contrib, 4)
    dn4 = _roll_sum(down_contrib, 4)
    arr = np.zeros(n)
    ok = np.isfinite(obv_ma20) & np.isfinite(up4) & np.isfinite(dn4)
    arr[~ok] = np.nan
    arr[ok & (obv > obv_ma20)] += 50.0
    arr[ok & (up4 >= dn4)] += 50.0
    out["price_volume"] = _clip_arr(arr)

    # 10) lower_shadow（v0.16：近20日下影线占振幅比例的均值，连续 0~1）
    rng = high - low
    lower = np.minimum(open_, close) - low
    valid = rng > 0
    with np.errstate(invalid="ignore", divide="ignore"):
        ratio = np.where(valid, lower / np.where(valid, rng, 1.0), 0.0)
    s_sum = _roll_sum(np.where(valid, ratio, 0.0), 20)
    s_cnt = _roll_sum(valid.astype(float), 20)
    with np.errstate(invalid="ignore", divide="ignore"):
        out["lower_shadow"] = np.where(s_cnt > 0, s_sum / np.where(s_cnt > 0, s_cnt, np.nan), np.nan)

    # 11) ma5_pressure_days
    with np.errstate(invalid="ignore"):
        below = close < ma5
    below = np.where(np.isfinite(ma5), below, False)
    idx = np.arange(n)
    last_false = np.maximum.accumulate(np.where(~below, idx, -1))
    streak = idx - last_false
    streak = np.minimum(streak, 20).astype(float)
    streak[~np.isfinite(ma5)] = np.nan
    out["ma5_pressure_days"] = streak

    # 12) reversion20
    out["reversion20"] = -(close / _shift(close, 20) - 1.0) * 100.0

    # 13) low_vol
    ret = _empty(n)
    if n > 1:
        ret[1:] = close[1:] / close[:-1] - 1.0
    vol20 = (
        pd.Series(ret, dtype=float)
        .rolling(20, min_periods=20)
        .std(ddof=0)
        .to_numpy(dtype=float)
    )
    out["low_vol"] = -vol20 * 100.0

    # 14) pv_corr
    corr20 = (
        pd.Series(close, dtype=float)
        .rolling(20, min_periods=20)
        .corr(pd.Series(volume, dtype=float))
        .to_numpy(dtype=float)
    )
    out["pv_corr"] = np.where(np.isfinite(corr20), -corr20, np.nan)

    # 15) vol_shrink（v0.16：近10日均量 / 前60日均量）
    recent10 = _roll_mean(volume, 10)
    prior60 = _shift(_roll_mean(volume, 60), 10)
    arr = _empty(n)
    ok = np.isfinite(prior60) & (prior60 > 0) & np.isfinite(recent10)
    arr[ok] = -(recent10[ok] / prior60[ok])
    out["vol_shrink"] = arr

    # 16) ret5_rev
    out["ret5_rev"] = -(close / _shift(close, 5) - 1.0) * 100.0

    # 17) low_upper_shadow
    upper = high - np.maximum(open_, close)
    with np.errstate(invalid="ignore", divide="ignore"):
        ratio = np.where(rng > 0, upper / rng, np.nan)
    mean_ratio = (
        pd.Series(ratio, dtype=float)
        .rolling(20, min_periods=1)
        .mean()
        .to_numpy(dtype=float)
        .copy()
    )
    mean_ratio[:19] = np.nan
    # 当窗口内 rng 全为 0 时 pandas 返回 NaN
    out["low_upper_shadow"] = -mean_ratio * 100.0

    # 18) amp_compress（v0.16：近20日平均振幅 / 近120日平均振幅）
    with np.errstate(invalid="ignore", divide="ignore"):
        amp = np.where(close != 0, (high - low) / close, np.nan)
    amp20 = _roll_mean(amp, 20)
    amp120 = _roll_mean(amp, 120)
    arr = _empty(n)
    ok = np.isfinite(amp20) & np.isfinite(amp120) & (amp120 > 0)
    arr[ok] = -(amp20[ok] / amp120[ok])
    out["amp_compress"] = arr

    # ======================= v0.16 新增参考因子 =======================
    # 19) vol_stability：近20日量能变异系数（std ddof=0 / mean）取负
    vol_std20 = pd.Series(volume, dtype=float).rolling(20, min_periods=20).std(ddof=0).to_numpy()
    vol_mean20 = _roll_mean(volume, 20)
    arr = _empty(n)
    ok = np.isfinite(vol_std20) & np.isfinite(vol_mean20) & (vol_mean20 > 0)
    arr[ok] = -(vol_std20[ok] / vol_mean20[ok])
    out["vol_stability"] = arr

    # 20) max_ret：近20日最大单日涨幅（日收益率）取负
    ret = _empty(n)
    if n > 1:
        with np.errstate(invalid="ignore", divide="ignore"):
            ret[1:] = np.where(close[:-1] > 0, close[1:] / close[:-1] - 1.0, np.nan)
    max20 = pd.Series(ret, dtype=float).rolling(20, min_periods=20).max().to_numpy()
    out["max_ret"] = -max20

    # 21) amihud：mean(|ret| / amount, 20) × 1e8
    arr = np.full(n, np.nan, dtype=float)
    if amt is not None:
        with np.errstate(invalid="ignore", divide="ignore"):
            x = np.where(np.isfinite(ret) & (amt > 0), np.abs(ret) / np.where(amt > 0, amt, np.nan) * 1e8, np.nan)
        arr = pd.Series(x, dtype=float).rolling(20, min_periods=20).mean().to_numpy()
    out["amihud"] = arr

    # 22) neg_skew：近60日日收益偏度取负
    sk60 = pd.Series(ret, dtype=float).rolling(60, min_periods=60).skew().to_numpy()
    out["neg_skew"] = -sk60

    # 23) overnight：近60日隔夜跳空均值
    gap = _empty(n)
    if n > 1:
        with np.errstate(invalid="ignore", divide="ignore"):
            gap[1:] = np.where(close[:-1] > 0, open_[1:] / close[:-1] - 1.0, np.nan)
    out["overnight"] = _roll_mean(gap, 60)

    # 24) low_turnover：近20日平均换手率取负
    arr = np.full(n, np.nan, dtype=float)
    if to is not None:
        m20 = pd.Series(to, dtype=float).rolling(20, min_periods=20).mean().to_numpy()
        arr = -m20
    out["low_turnover"] = arr

    # ======================= v0.17 新增因子 =======================
    # 25) limit_up_cnt：近60日涨停收盘次数（按板块阈值近似）
    ret = _empty(n)
    if n > 1:
        with np.errstate(invalid="ignore", divide="ignore"):
            ret[1:] = np.where(close[:-1] > 0, close[1:] / close[:-1] - 1.0, np.nan)
    thr = float(limit_pct) - 0.003
    lu = np.isfinite(ret) & (ret >= thr)
    lu_cnt = _roll_sum(lu.astype(float), 60)
    out["limit_up_cnt"] = np.where(np.isfinite(lu_cnt), lu_cnt, np.nan)

    # 26) limit_streak：当前连续涨停天数（上限10）
    idx = np.arange(n)
    last_not_lu = np.maximum.accumulate(np.where(~lu, idx, -1))
    streak = np.minimum(idx - last_not_lu, 10).astype(float)
    if n:
        streak[np.isnan(ret)] = np.nan
        streak[0] = np.nan
    out["limit_streak"] = streak

    # 27) low_downside_vol：近60日下行半标准差取负
    downside = np.where(np.isfinite(ret), np.minimum(ret, 0.0), np.nan)
    dvol = (
        pd.Series(downside, dtype=float)
        .rolling(60, min_periods=60)
        .std(ddof=0)
        .to_numpy(dtype=float)
    )
    out["low_downside_vol"] = -dvol * 100.0

    # ---- 导入数据因子（extra 缺失时保持全 NaN，权重自动降级） ----
    ex = extra or {}

    def _ex(key: str) -> np.ndarray:
        a = ex.get(key)
        if a is None:
            return _empty(n)
        a = np.asarray(a, dtype=np.float64)
        return a if len(a) == n else _empty(n)

    def _roll_valid(x: np.ndarray, w: int, min_valid: int) -> np.ndarray:
        """滚动窗口内有限值求和，有限值个数 < min_valid 时为 NaN。"""
        fin = np.isfinite(x)
        s = _roll_sum(np.where(fin, x, 0.0), w)
        c = _roll_sum(fin.astype(float), w)
        return np.where(np.isfinite(s) & (c >= min_valid), s, np.nan)

    # 28) fund_flow：近20日 Σ主力净流入 / Σ成交额 ×100（无成交额时 Σ净流入）
    net = _ex("imp_moneyflow_main_net")
    amt_i = _ex("imp_moneyflow_amount")
    has_amt = np.isfinite(amt_i).any()
    if has_amt:
        pair = np.isfinite(net) & np.isfinite(amt_i) & (amt_i > 0)
        s_net = _roll_sum(np.where(pair, net, 0.0), 20)
        s_amt = _roll_sum(np.where(pair, amt_i, 0.0), 20)
        c = _roll_sum(pair.astype(float), 20)
        with np.errstate(invalid="ignore", divide="ignore"):
            out["fund_flow"] = np.where(
                np.isfinite(s_net) & np.isfinite(s_amt) & (c >= 10) & (s_amt > 0),
                s_net / s_amt * 100.0,
                np.nan,
            )
    else:
        out["fund_flow"] = _roll_valid(net, 20, 10)

    # 29) lhb_count：近120日上榜次数取负方向由打分处理（raw=次数）
    lhb_row = _ex("imp_lhb___row__")
    c120 = _roll_sum(np.isfinite(lhb_row).astype(float), 120)
    out["lhb_count"] = np.where(np.isfinite(c120) & (c120 > 0), c120, np.nan)

    # 30) lhb_net_buy：近20日累计净买额（≥1 个有效值）
    lhb_nb = _ex("imp_lhb_net_buy")
    out["lhb_net_buy"] = _roll_valid(lhb_nb, 20, 1)

    # 31) margin_mood：融资余额5日前变化率取负（最近一个有效值前向填充）
    mg = _ex("imp_margin_margin_balance")
    prev5 = _shift(mg, 5)
    with np.errstate(invalid="ignore", divide="ignore"):
        chg = np.where(np.isfinite(mg) & np.isfinite(prev5) & (prev5 > 0), (mg / prev5 - 1.0) * 100.0, np.nan)
    out["margin_mood"] = -pd.Series(chg, dtype=float).ffill().to_numpy(dtype=float)

    # 32/33) growth / quality：PIT as-of 最新披露值（extra 已按 as-of 对齐）
    for key, exkey in (("growth", "imp_finance_profit_yoy"), ("quality", "imp_finance_roe")):
        a = _ex(exkey)
        out[key] = a.copy()

    # 34) concept_heat：所属概念板块近5日涨幅均值（最近一个有效值）
    ch = _ex("imp_concept_history_pct_5d")
    out["concept_heat"] = ch.copy()

    # 按各因子声明的 min_bars 截断（与 compute_factors 的 len(df) < min_bars 一致）
    for f in get_factors():
        if f.key in out:
            m = int(f.min_bars)
            if m > 1:
                arr = np.array(out[f.key], dtype=float, copy=True)
                arr[: m - 1] = np.nan
                out[f.key] = arr
    return out
