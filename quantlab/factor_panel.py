"""历史因子面板：把已注册的 18 个日线因子按「逐日全历史」方式向量化计算。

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
) -> dict[str, np.ndarray]:
    """对单只标的逐日计算全部已注册因子。version='v2' 时计算去饱和连续化的 v2 定义。"""
    if str(version).lower() in ("v2", "2"):
        from .factors.library_v2 import compute_factor_arrays_v2

        return compute_factor_arrays_v2(open_, high, low, close, volume)
    open_ = np.asarray(open_, dtype=np.float64)
    high = np.asarray(high, dtype=np.float64)
    low = np.asarray(low, dtype=np.float64)
    close = np.asarray(close, dtype=np.float64)
    volume = np.asarray(volume, dtype=np.float64)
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

    # 5) bias
    arr = 50.0 + np.maximum(0.0, (ma20 - close) / ma20 * 100.0) * 8.0
    out["bias"] = _clip_arr(arr)

    # 6) oversold
    delta = _empty(n)
    if n > 1:
        delta[1:] = np.diff(close)
    gain = np.where(np.isnan(delta), np.nan, np.maximum(delta, 0.0))
    loss = np.where(np.isnan(delta), np.nan, np.maximum(-delta, 0.0))
    avg_gain = _wild_ewm(gain, 1.0 / 6.0, 6)
    avg_loss = _wild_ewm(loss, 1.0 / 6.0, 6)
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

    # 10) lower_shadow
    rng = high - low
    lower = np.minimum(open_, close) - low
    with np.errstate(invalid="ignore", divide="ignore"):
        cond = (rng > 0) & (lower / rng >= 0.45) & (close >= open_)
    cnt20 = _roll_sum(cond.astype(float), 20)
    out["lower_shadow"] = _clip_arr(cnt20 * 25.0)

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

    # 15) vol_shrink
    recent5 = _roll_mean(volume, 5)
    prior20 = _shift(_roll_mean(volume, 20), 5)
    arr = _empty(n)
    ok = np.isfinite(prior20) & (prior20 > 0)
    arr[ok] = -(recent5[ok] / prior20[ok])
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

    # 18) amp_compress
    with np.errstate(invalid="ignore", divide="ignore"):
        amp = np.where(close != 0, (high - low) / close, np.nan)
    amp10 = _roll_mean(amp, 10)
    amp60 = _roll_mean(amp, 60)
    arr = _empty(n)
    ok = np.isfinite(amp10) & np.isfinite(amp60) & (amp60 > 0)
    arr[ok] = -(amp10[ok] / amp60[ok])
    out["amp_compress"] = arr

    # 按各因子声明的 min_bars 截断（与 compute_factors 的 len(df) < min_bars 一致）
    for f in get_factors():
        if f.key in out:
            m = int(f.min_bars)
            if m > 1:
                out[f.key][: m - 1] = np.nan
    return out
