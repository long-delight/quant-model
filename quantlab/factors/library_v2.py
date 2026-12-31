"""因子定义 v2（去饱和连续化 / 降低重叠）。

设计原则（基于 v0.4 因子复核）：
1. 保留 v1 的 18 个因子名称与经济含义，不覆盖 v1；v2 作为可切换的新版本。
2. 取消 0~100 硬截断与分段常数映射：原始值统一为连续量，交给截面百分位排名统一缩放。
3. 短周期动量（20日+MACD）与反转因子高度重叠（相关约 -0.96），v2 momentum 改为更经典的
   12-1 动量（跳过最近 20 个交易日，回看 120 个交易日），以降低与反转簇的重叠。
4. trend / trend_stock 改为连续均线斜率/形态变化；price_volume 改为 OBV 相对其 20 日均值的
   连续偏离；lower_shadow 改为近20日平均下影线占比；bias 取消「高于MA20恒为50」的平台。
5. v2 只改定义：方向沿用 v1（避免把方向与定义混在一起验证）；前段/后段 IC 复核另行报告。
6. 权重沿用 v1 等权（隔离定义变化的影响）；方向校准与分簇权重作为消融实验另行评估，未写入 v2 默认配置。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .registry import FactorDef


def _empty(n: int) -> np.ndarray:
    return np.full(n, np.nan, dtype=np.float64)


def _roll_mean(x: np.ndarray, w: int, min_periods: int | None = None) -> np.ndarray:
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
    out[w - 1 :] = np.lib.stride_tricks.sliding_window_view(x, w).min(axis=1)
    return out


def _roll_max(x: np.ndarray, w: int) -> np.ndarray:
    n = len(x)
    out = _empty(n)
    if n < w:
        return out
    out[w - 1 :] = np.lib.stride_tricks.sliding_window_view(x, w).max(axis=1)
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


def _v2_position(idx: int, o, h, l, c, v):
    return 1.0 - (c[idx] - np.min(l[idx - 59 : idx + 1])) / max(
        1e-12, np.max(h[idx - 59 : idx + 1]) - np.min(l[idx - 59 : idx + 1])
    )


def compute_factor_arrays_v2(
    open_: np.ndarray,
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    volume: np.ndarray,
    amount: np.ndarray | None = None,
    turnover: np.ndarray | None = None,
) -> dict[str, np.ndarray]:
    """逐日向量化计算 v2 的 18 个连续因子（按 trade_date 升序）。"""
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
        return {f.key: _empty(0) for f in V2_FACTORS}

    ma5 = _roll_mean(close, 5)
    ma10 = _roll_mean(close, 10)
    ma20 = _roll_mean(close, 20)
    ma60 = _roll_mean(close, 60)
    low20_min = _roll_min(low, 20)
    high60_max = _roll_max(high, 60)
    low60_min = _roll_min(low, 60)

    # 1) position：连续 0~1（低位置偏好由 direction 决定）
    rng60 = high60_max - low60_min
    arr = np.where(rng60 > 0, 1.0 - (close - low60_min) / np.where(rng60 > 0, rng60, 1.0), 0.5)
    arr[~np.isfinite(high60_max) | ~np.isfinite(low60_min)] = np.nan
    out["position"] = arr

    # 2) volume：log 量比（今日量 / 前5日均量），连续、不做黄金区分段
    prev5 = _shift(_roll_mean(volume, 5), 1)
    arr = _empty(n)
    ok = np.isfinite(prev5) & (prev5 > 0) & (volume > 0)
    arr[ok] = np.log(volume[ok] / prev5[ok])
    out["volume"] = arr

    # 3) momentum：12-1 动量（跳过最近20日，回看120日；连续）
    c_lag = _shift(close, 20)
    c_long = _shift(close, 120)
    arr = _empty(n)
    ok = np.isfinite(c_lag) & np.isfinite(c_long) & (c_long > 0)
    arr[ok] = c_lag[ok] / c_long[ok] - 1.0
    out["momentum"] = arr

    # 4) volatility：-ATR14/close（越高=波动越低；连续、不截断）
    prev_close = _shift(close, 1)
    tr = np.maximum.reduce(
        [high - low, np.abs(high - np.where(np.isfinite(prev_close), prev_close, high)),
         np.abs(low - np.where(np.isfinite(prev_close), prev_close, low))]
    )
    tr[0] = high[0] - low[0]
    atr = _roll_mean(tr, 14)
    arr = -atr / np.where(close != 0, close, np.nan)
    out["volatility"] = arr

    # 5) bias：MA20 负乖离（连续；高于MA20为负值，不再截成50）
    arr = (ma20 - close) / np.where(ma20 != 0, ma20, np.nan) * 100.0
    out["bias"] = arr

    # 6) oversold：100 - RSI6（自然范围 0~100，无额外截断）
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
    out["oversold"] = 100.0 - rsi

    # 7) trend：连续趋势强度（短中期均线结构 + MA20 斜率 + 收盘相对MA20）
    ma20_prev5 = _shift(ma20, 5)
    with np.errstate(invalid="ignore", divide="ignore"):
        t1 = ma5 / ma20 - 1.0
        t2 = ma20 / ma20_prev5 - 1.0
        t3 = close / ma20 - 1.0
    arr = 0.4 * t1 + 0.3 * t2 + 0.3 * t3
    out["trend"] = arr

    # 8) trend_stock：连续趋势形态（底部抬升 + 重心上移 + MA60 斜率）
    low20_prior = _shift(low20_min, 20)
    mean10 = _roll_mean(close, 10)
    mean10_prior = _shift(mean10, 10)
    ma60_prev10 = _shift(ma60, 10)
    with np.errstate(invalid="ignore", divide="ignore"):
        s1 = low20_min / low20_prior - 1.0
        s2 = mean10 / mean10_prior - 1.0
        s3 = ma60 / ma60_prev10 - 1.0
    out["trend_stock"] = 0.4 * s1 + 0.3 * s2 + 0.3 * s3

    # 9) price_volume：OBV 相对 20 日均值的连续偏离（除以20日均量归一化）
    dclose = np.zeros(n)
    if n > 1:
        dclose[1:] = np.diff(close)
    direction = np.sign(dclose)
    obv = np.cumsum(direction * volume)
    obv_ma20 = _roll_mean(obv, 20)
    vol_ma20 = _roll_mean(volume, 20)
    arr = (obv - obv_ma20) / np.where(vol_ma20 > 0, vol_ma20 * 10.0, np.nan)
    out["price_volume"] = arr

    # 10) lower_shadow：近20日平均下影线占振幅比（连续，0~1）
    rng = high - low
    lower = np.minimum(open_, close) - low
    with np.errstate(invalid="ignore", divide="ignore"):
        ratio = np.where(rng > 0, lower / rng, np.nan)
    arr = pd.Series(ratio, dtype=float).rolling(20, min_periods=1).mean().to_numpy(dtype=float).copy()
    arr[:19] = np.nan
    out["lower_shadow"] = arr

    # 11) ma5_pressure_days：连续天数计数（0~20，非截断分数；不再是0~100分）
    with np.errstate(invalid="ignore"):
        below = close < ma5
    below = np.where(np.isfinite(ma5), below, False)
    idx = np.arange(n)
    last_false = np.maximum.accumulate(np.where(~below, idx, -1))
    streak = np.minimum(idx - last_false, 20).astype(float)
    streak[~np.isfinite(ma5)] = np.nan
    out["ma5_pressure_days"] = streak

    # 12) reversion20
    out["reversion20"] = -(close / _shift(close, 20) - 1.0) * 100.0

    # 13) low_vol
    ret = _empty(n)
    if n > 1:
        ret[1:] = close[1:] / close[:-1] - 1.0
    vol20 = pd.Series(ret, dtype=float).rolling(20, min_periods=20).std(ddof=0).to_numpy(dtype=float)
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
        pd.Series(ratio, dtype=float).rolling(20, min_periods=1).mean().to_numpy(dtype=float).copy()
    )
    mean_ratio[:19] = np.nan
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

    # ======================= v0.16 新增参考因子（与 v1 相同定义） =======================
    ret = _empty(n)
    if n > 1:
        with np.errstate(invalid="ignore", divide="ignore"):
            ret[1:] = np.where(close[:-1] > 0, close[1:] / close[:-1] - 1.0, np.nan)
    vstd20 = pd.Series(volume, dtype=float).rolling(20, min_periods=20).std(ddof=0).to_numpy()
    vmean20 = _roll_mean(volume, 20)
    a = _empty(n); ok = np.isfinite(vstd20) & np.isfinite(vmean20) & (vmean20 > 0)
    a[ok] = -(vstd20[ok] / vmean20[ok]); out["vol_stability"] = a
    out["max_ret"] = -pd.Series(ret, dtype=float).rolling(20, min_periods=20).max().to_numpy()
    a = np.full(n, np.nan, dtype=float)
    if amt is not None:
        with np.errstate(invalid="ignore", divide="ignore"):
            x = np.where(np.isfinite(ret) & (amt > 0), np.abs(ret) / np.where(amt > 0, amt, np.nan) * 1e8, np.nan)
        a = pd.Series(x, dtype=float).rolling(20, min_periods=20).mean().to_numpy()
    out["amihud"] = a
    out["neg_skew"] = -pd.Series(ret, dtype=float).rolling(60, min_periods=60).skew().to_numpy()
    gap = _empty(n)
    if n > 1:
        with np.errstate(invalid="ignore", divide="ignore"):
            gap[1:] = np.where(close[:-1] > 0, open_[1:] / close[:-1] - 1.0, np.nan)
    out["overnight"] = _roll_mean(gap, 60)
    a = np.full(n, np.nan, dtype=float)
    if to is not None:
        a = -pd.Series(to, dtype=float).rolling(20, min_periods=20).mean().to_numpy()
    out["low_turnover"] = a

    # 按 min_bars 截断初始不可用段
    for f in V2_FACTORS:
        if f.key in out and f.min_bars > 1:
            arr = np.array(out[f.key], dtype=float, copy=True)
            arr[: f.min_bars - 1] = np.nan
            out[f.key] = arr
    return out


# v2 因子元数据；direction 暂按前段（2017-2022）方向校准后写死（见 build 后校准记录）
V2_FACTORS: list[FactorDef] = [
    FactorDef(
        key="position", label="60日位置(连续)", category="位置", direction=1, source="v2修订",
        description="现价在近60日高低区间中的相对位置（连续 0~1），不做截断；越高分位=越靠近区间低位。",
        formula="1 - (close - LLV(low,60)) / (HHV(high,60) - LLV(low,60))",
        provisional=True, min_bars=60, func=None,
    ),
    FactorDef(
        key="volume", label="量比(对数)", category="量能", direction=1, source="v2修订",
        description="今日成交量相对前5日均量的对数倍率，连续无分段。",
        formula="ln(volume / mean(volume, 前5日))",
        provisional=True, min_bars=8, func=None,
    ),
    FactorDef(
        key="momentum", label="12-1动量", category="动量", direction=1, source="v2修订",
        description="跳过最近20个交易日的120日动量，避免与20日反转高度重叠。",
        formula="close[t-20] / close[t-120] - 1",
        provisional=True, min_bars=121, func=None,
    ),
    FactorDef(
        key="volatility", label="低波动(ATR%)", category="波动", direction=1, source="v2修订",
        description="ATR14 占收盘价的负比例（越高=波动越低），不截断。",
        formula="-ATR14 / close",
        provisional=True, min_bars=16, func=None,
    ),
    FactorDef(
        key="bias", label="MA20乖离(连续)", category="超跌", direction=1, source="v2修订",
        description="MA20 相对收盘价的乖离率（正值=收盘低于MA20），取消高于MA20恒为50的平台。",
        formula="(MA20 - close) / MA20 × 100",
        provisional=True, min_bars=20, func=None,
    ),
    FactorDef(
        key="oversold", label="RSI6超卖", category="超跌", direction=1, source="v2保留",
        description="RSI6 越低越超卖，得分 = 100 - RSI6（自然范围 0~100，无额外截断）。",
        formula="100 - RSI6（Wilder 平滑）",
        provisional=False, min_bars=8, func=None,
    ),
    FactorDef(
        key="trend", label="趋势强度(连续)", category="趋势", direction=1, source="v2修订",
        description="短中期均线结构、MA20 斜率与收盘相对 MA20 的连续加权组合，无0~100截断。",
        formula="0.4×(MA5/MA20−1) + 0.3×(MA20/MA20[-5]−1) + 0.3×(close/MA20−1)",
        provisional=True, min_bars=25, func=None,
    ),
    FactorDef(
        key="trend_stock", label="趋势形态(连续)", category="趋势", direction=1, source="v2修订",
        description="底部抬升、重心上移与 MA60 斜率三项连续合成，不再用指标打分。",
        formula="0.4×(低点20/前20日低点−1) + 0.3×(均价10/前10日均价−1) + 0.3×(MA60/MA60[-10]−1)",
        provisional=True, min_bars=80, func=None,
    ),
    FactorDef(
        key="price_volume", label="量价配合(OBV偏离)", category="量价", direction=1, source="v2修订",
        description="OBV 相对其 20 日均值的连续偏离（除以20日均量归一化），取消 0/50/100 打分。",
        formula="(OBV − MA20(OBV)) / (MA20(volume) × 10)",
        provisional=True, min_bars=25, func=None,
    ),
    FactorDef(
        key="lower_shadow", label="探底回升(连续)", category="形态", direction=1, source="v2修订",
        description="近20日平均下影线占振幅比例（连续 0~1），取消天数×25的截断。",
        formula="mean((min(open,close) − low) / (high − low), 20)",
        provisional=True, min_bars=20, func=None,
    ),
    FactorDef(
        key="ma5_pressure_days", label="MA5压制天数", category="风险", direction=-1, source="v2修订",
        description="连续收盘跌破 MA5 的天数（0~20）；保留计数定义，方向沿用 v1（越低越好）。",
        formula="连续 close < MA5 的天数（上限20）",
        provisional=True, min_bars=6, func=None,
    ),
    FactorDef(
        key="reversion20", label="20日低位反转", category="反转", direction=1, source="v2保留",
        description="20日反转：过去20日跌幅越大，原始值越高。",
        formula="-(close/close[-20]-1)×100",
        provisional=True, min_bars=21, func=None,
    ),
    FactorDef(
        key="low_vol", label="低波动(收益标准差)", category="波动", direction=1, source="v2保留",
        description="近20日日收益率标准差越低越好（未做特质波动回归）。",
        formula="-std(ret20)×100",
        provisional=True, min_bars=21, func=None,
    ),
    FactorDef(
        key="pv_corr", label="量价低相关", category="量价", direction=1, source="v2保留",
        description="近20日收盘价与成交量的相关系数越低越好。",
        formula="-corr(close, volume, 20)",
        provisional=True, min_bars=21, func=None,
    ),
    FactorDef(
        key="vol_shrink", label="缩量蓄势", category="量能", direction=1, source="v2保留",
        description="近5日均量相对此前20日均量越低越好。",
        formula="-(mean(volume,5)/mean(volume,前20日))",
        provisional=True, min_bars=26, func=None,
    ),
    FactorDef(
        key="ret5_rev", label="5日反转", category="反转", direction=1, source="v2保留",
        description="过去5日跌幅越大，原始值越高。",
        formula="-(close/close[-5]-1)×100",
        provisional=True, min_bars=6, func=None,
    ),
    FactorDef(
        key="low_upper_shadow", label="低上影线", category="形态", direction=1, source="v2保留",
        description="近20日上影线占振幅比例均值越低越好（防冲高派发）。",
        formula="-mean(upper_shadow/range,20)×100",
        provisional=True, min_bars=20, func=None,
    ),
    FactorDef(
        key="amp_compress", label="振幅收敛", category="波动", direction=1, source="v2保留",
        description="近10日平均振幅相对近60日平均振幅越低越好（波动收敛）。",
        formula="-(mean(amp,10)/mean(amp,60))",
        provisional=True, min_bars=61, func=None,
    ),
]

V2_FACTORS += [
    FactorDef(key="vol_stability", label="量能稳定", category="量能", direction=1, source="v0.16新增（与v1相同）",
              description="近20日成交量变异系数取负，量能越稳定越好。", formula="-std(volume,20)/mean(volume,20)",
              provisional=True, min_bars=20, func=None),
    FactorDef(key="max_ret", label="最大单日涨幅", category="风险", direction=1, source="v0.16新增（与v1相同）",
              description="近20日最大单日涨幅取负，规避彩票型股票。", formula="-max(ret,20)",
              provisional=True, min_bars=21, func=None),
    FactorDef(key="amihud", label="Amihud非流动性", category="流动性", direction=1, source="v0.16新增（与v1相同）",
              description="近20日 |收益|/成交额 均值×1e8，流动性越差值越高。", formula="mean(|ret|/amount,20)×1e8",
              provisional=True, min_bars=21, func=None),
    FactorDef(key="neg_skew", label="低偏度", category="形态", direction=1, source="v0.16新增（与v1相同）",
              description="近60日日收益偏度取负，低偏度更优。", formula="-skew(ret,60)",
              provisional=True, min_bars=61, func=None),
    FactorDef(key="overnight", label="隔夜动量", category="量价", direction=1, source="v0.16新增（与v1相同）",
              description="近60日隔夜跳空收益均值。", formula="mean(open_t/close_{t-1}-1,60)",
              provisional=True, min_bars=61, func=None),
    FactorDef(key="low_turnover", label="低换手", category="流动性", direction=1, source="v0.16新增（与v1相同）",
              description="近20日平均换手率取负，低换手更优。", formula="-mean(turnover,20)",
              provisional=True, min_bars=20, func=None),
]
