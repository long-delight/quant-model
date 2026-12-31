"""首批日线量价因子（2026-12-26 首版）。

来源：
- 朋友模板截图中的因子（position/volume/momentum/.../ma5_pressure_days）
- 图 4 中只给名称的因子，按业界通用定义先行实现，统一标注 provisional=True，
  待拿到原始定义后再校准。

所有函数接收按 trade_date 升序的 DataFrame（至少含 open/high/low/close/volume/amount），
返回最新交易日的因子原始值（float 或 None）。打分阶段再做截面百分位标准化。
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from .registry import register_factor


def _num(df: pd.DataFrame) -> pd.DataFrame:
    cols = ["open", "high", "low", "close", "volume", "amount"]
    if "turnover" in df.columns:
        cols = cols + ["turnover"]
    sub = df[cols]
    if not all(pd.api.types.is_numeric_dtype(sub[c]) for c in cols):
        sub = sub.apply(pd.to_numeric, errors="coerce")
    return sub.dropna(subset=["close"])


def _last(s: pd.Series) -> float:
    v = s.iloc[-1]
    return float(v) if pd.notna(v) else float("nan")


def _clip(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return float(min(hi, max(lo, x)))


# 1. position 位置 -----------------------------------------------------------
@register_factor(
    key="position",
    label="60日位置",
    category="位置",
    direction=1,
    source="模板因子",
    description="现价在近 60 日高低区间中的位置，越靠近区间低位得分越高（越低吸）。",
    formula="100 - (close - LLV(low,60)) / (HHV(high,60) - LLV(low,60)) * 100",
    provisional=False,
    min_bars=60,
)
def factor_position(df: pd.DataFrame) -> float | None:
    d = _num(df).tail(60)
    if len(d) < 60:
        return None
    low60, high60 = float(d["low"].min()), float(d["high"].max())
    if high60 <= low60:
        return 50.0
    raw = 100.0 - (float(d["close"].iloc[-1]) - low60) / (high60 - low60) * 100.0
    return _clip(raw)


# 2. volume 量能 -------------------------------------------------------------
@register_factor(
    key="volume",
    label="量能",
    category="量能",
    direction=1,
    source="模板因子",
    description="今日量比：1 倍给 50 分、3 倍给 100 分（黄金区），缩量或放天量打折。",
    formula="量比=今日成交量/前5日均量；≤1: 50r；1~3: 50+(r-1)*25；3~5: 100-(r-3)*10；>5: 最低降至50；截断 0~100",
    provisional=True,
    min_bars=8,
)
def factor_volume(df: pd.DataFrame) -> float | None:
    d = _num(df)
    if len(d) < 7:
        return None
    prev5 = float(d["volume"].iloc[-6:-1].mean())
    today = float(d["volume"].iloc[-1])
    if prev5 <= 0 or today <= 0:
        return None
    r = today / prev5
    if r <= 1:
        raw = 50.0 * r
    elif r <= 3:
        raw = 50.0 + (r - 1.0) * 25.0
    elif r <= 5:
        raw = 100.0 - (r - 3.0) * 10.0
    else:
        raw = max(50.0, 100.0 - (r - 3.0) * 10.0)
    return _clip(raw)


# 3. momentum 动量 -----------------------------------------------------------
@register_factor(
    key="momentum",
    label="动量",
    category="动量",
    direction=1,
    source="模板因子",
    description="20 日涨幅越高得分越高；MACD 柱为正再加 10 分。",
    formula="50 + 20日涨幅(%)×5 + (MACD柱>0 ? 10 : 0)；20日涨幅=(close/close[-20]-1)*100；截断 0~100",
    provisional=True,
    min_bars=27,
)
def factor_momentum(df: pd.DataFrame) -> float | None:
    d = _num(df)
    if len(d) < 27:
        return None
    close = d["close"]
    ret20 = (float(close.iloc[-1]) / float(close.iloc[-21]) - 1.0) * 100.0
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    hist = float((dif - dea).iloc[-1])
    raw = 50.0 + ret20 * 5.0 + (10.0 if hist > 0 else 0.0)
    return _clip(raw)


# 4. volatility 波动 ---------------------------------------------------------
@register_factor(
    key="volatility",
    label="低波动",
    category="波动",
    direction=1,
    source="模板因子",
    description="ATR 占价格比越低得分越高（100 - ATR%×12）。",
    formula="ATR14(简单均值)/close*100 为 ATR%；100 - ATR%×12；截断 0~100",
    provisional=True,
    min_bars=16,
)
def factor_volatility(df: pd.DataFrame) -> float | None:
    d = _num(df)
    if len(d) < 15:
        return None
    high, low, close = d["high"], d["low"], d["close"]
    prev = close.shift(1)
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    atr = float(tr.tail(14).mean())
    c = float(close.iloc[-1])
    if c <= 0 or not math.isfinite(atr):
        return None
    atr_pct = atr / c * 100.0
    return _clip(100.0 - atr_pct * 12.0)


# 5. bias 超跌（v0.16 参数调整：MA20 截断 → MA60 连续乖离） -------------------
@register_factor(
    key="bias",
    label="MA60超跌",
    category="超跌",
    direction=1,
    source="模板因子（v0.16 参数调整）",
    description="现价低于 MA60 的幅度越大得分越高（连续乖离，取消高于均线时恒为 50 的截断）。",
    formula="(MA60 - close) / MA60 × 100",
    provisional=True,
    min_bars=60,
)
def factor_bias(df: pd.DataFrame) -> float | None:
    d = _num(df)
    if len(d) < 60:
        return None
    ma60 = float(d["close"].tail(60).mean())
    c = float(d["close"].iloc[-1])
    if ma60 <= 0:
        return None
    return float((ma60 - c) / ma60 * 100.0)


# 6. oversold 超卖 -----------------------------------------------------------
@register_factor(
    key="oversold",
    label="RSI24超卖",
    category="超跌",
    direction=1,
    source="模板因子（v0.16 参数调整）",
    description="RSI24 越低越超卖，得分 = 100 - RSI24；更长周期比 RSI6 更稳定、与短期反转重叠更低。",
    formula="RSI24 = 100 - 100/(1+平均涨幅/平均跌幅)（Wilder 平滑）；100 - RSI24",
    provisional=False,
    min_bars=26,
)
def factor_oversold(df: pd.DataFrame) -> float | None:
    d = _num(df)
    if len(d) < 26:
        return None
    close = d["close"]
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = (-delta.clip(upper=0))
    avg_gain = gain.ewm(alpha=1 / 24, adjust=False, min_periods=24).mean().iloc[-1]
    avg_loss = loss.ewm(alpha=1 / 24, adjust=False, min_periods=24).mean().iloc[-1]
    if pd.isna(avg_gain) or pd.isna(avg_loss):
        return None
    if avg_loss == 0 and avg_gain == 0:
        rsi = 50.0
    elif avg_loss == 0:
        rsi = 100.0
    else:
        rsi = 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    return _clip(100.0 - rsi)


# 7. trend 趋势 --------------------------------------------------------------
@register_factor(
    key="trend",
    label="趋势",
    category="趋势",
    direction=1,
    source="模板因子",
    description="均线多头、站上 MA20、MA20 上行、乖离健康四项合成。",
    formula="均线多头(MA5>MA10>MA20)30 + close>MA20 20 + MA20较5日前上行 30 + 0≤乖离≤8% 20；0~100",
    provisional=True,
    min_bars=25,
)
def factor_trend(df: pd.DataFrame) -> float | None:
    d = _num(df)
    if len(d) < 25:
        return None
    close = d["close"]
    ma5 = close.rolling(5).mean()
    ma10 = close.rolling(10).mean()
    ma20 = close.rolling(20).mean()
    c = float(close.iloc[-1])
    score = 0.0
    if ma5.iloc[-1] > ma10.iloc[-1] > ma20.iloc[-1]:
        score += 30.0
    if c > float(ma20.iloc[-1]):
        score += 20.0
    if float(ma20.iloc[-1]) > float(ma20.iloc[-6]):
        score += 30.0
    bias_pct = (c / float(ma20.iloc[-1]) - 1.0) * 100.0
    if 0.0 <= bias_pct <= 8.0:
        score += 20.0
    return _clip(score)


# 8. trend_stock 趋势形态 ----------------------------------------------------
@register_factor(
    key="trend_stock",
    label="趋势形态",
    category="趋势",
    direction=1,
    source="模板因子",
    description="MA20/MA60 上行 + 底部抬升 + 重心上移四项合成。",
    formula="MA20较5日前上行 25 + MA60较10日前上行 25 + 近20日最低>前20日最低 25 + 近10日均价>前10日均价 25",
    provisional=True,
    min_bars=80,
)
def factor_trend_stock(df: pd.DataFrame) -> float | None:
    d = _num(df)
    if len(d) < 80:
        return None
    close = d["close"]
    ma20 = close.rolling(20).mean()
    ma60 = close.rolling(60).mean()
    score = 0.0
    if float(ma20.iloc[-1]) > float(ma20.iloc[-6]):
        score += 25.0
    if float(ma60.iloc[-1]) > float(ma60.iloc[-11]):
        score += 25.0
    low_recent = float(d["low"].iloc[-20:].min())
    low_prior = float(d["low"].iloc[-40:-20].min())
    if low_recent > low_prior:
        score += 25.0
    if float(close.iloc[-10:].mean()) > float(close.iloc[-20:-10].mean()):
        score += 25.0
    return _clip(score)


# 9. price_volume 量价 -------------------------------------------------------
@register_factor(
    key="price_volume",
    label="量价配合",
    category="量价",
    direction=1,
    source="模板因子",
    description="OBV 站上 20 日均线、且近 5 日上涨日成交量不小于下跌日成交量。",
    formula="OBV>OBV_MA20 得 50 分；近5日上涨日成交量之和≥下跌日成交量之和 得 50 分",
    provisional=True,
    min_bars=25,
)
def factor_price_volume(df: pd.DataFrame) -> float | None:
    d = _num(df)
    if len(d) < 25:
        return None
    close, volume = d["close"], d["volume"]
    direction = np.sign(close.diff().fillna(0.0))
    obv = (direction * volume).cumsum()
    obv_ma20 = obv.rolling(20).mean()
    score = 0.0
    if float(obv.iloc[-1]) > float(obv_ma20.iloc[-1]):
        score += 50.0
    last5 = d.tail(5)
    diff = last5["close"].diff()
    up_vol = float(last5.loc[diff > 0, "volume"].sum())
    down_vol = float(last5.loc[diff < 0, "volume"].sum())
    if up_vol >= down_vol:
        score += 50.0
    return _clip(score)


# 10. lower_shadow 探底回升（v0.16 参数调整：离散计数×25 → 连续下影线占比均值）
@register_factor(
    key="lower_shadow",
    label="探底回升",
    category="形态",
    direction=1,
    source="模板因子（v0.16 参数调整）",
    description="近 20 日下影线占振幅比例的平均值（连续 0~1），越高代表承接越强；消除原 0/25/50 饱和。",
    formula="mean((min(open,close) - low) / (high - low), 20)",
    provisional=True,
    min_bars=20,
)
def factor_lower_shadow(df: pd.DataFrame) -> float | None:
    d = _num(df).tail(20)
    if len(d) < 20:
        return None
    rng = d["high"] - d["low"]
    lower = d[["open", "close"]].min(axis=1) - d["low"]
    valid = rng > 0
    if not bool(valid.any()):
        return None
    ratio = lower[valid] / rng[valid]
    return float(ratio.mean())


# 11. ma5_pressure_days ------------------------------------------------------
@register_factor(
    key="ma5_pressure_days",
    label="MA5压制天数",
    category="风险",
    direction=-1,
    source="模板因子",
    description="连续收盘跌破 MA5 的天数；>5 天视为回避信号（方向为越低越好）。",
    formula="从最新交易日向前，统计连续 close < MA5 的天数（上限 20 日）",
    provisional=False,
    min_bars=6,
)
def factor_ma5_pressure_days(df: pd.DataFrame) -> float | None:
    d = _num(df)
    if len(d) < 6:
        return None
    close = d["close"]
    ma5 = close.rolling(5).mean()
    count = 0
    for i in range(1, min(len(d), 20) + 1):
        c = close.iloc[-i]
        m = ma5.iloc[-i]
        if pd.isna(m):
            break
        if c < m:
            count += 1
        else:
            break
    return float(count)


# 12. reversion20 20日低位反转 -----------------------------------------------
@register_factor(
    key="reversion20",
    label="20日低位反转",
    category="反转",
    direction=1,
    source="图4因子（标准口径暂定）",
    description="20 日反转：过去 20 日跌幅越大，原始值越高。",
    formula="-(close/close[-20]-1)*100",
    provisional=True,
    min_bars=21,
)
def factor_reversion20(df: pd.DataFrame) -> float | None:
    d = _num(df)
    if len(d) < 21:
        return None
    close = d["close"]
    return float(-(float(close.iloc[-1]) / float(close.iloc[-21]) - 1.0) * 100.0)


# 13. low_vol 低波动 ---------------------------------------------------------
@register_factor(
    key="low_vol",
    label="低波动",
    category="波动",
    direction=1,
    source="图4因子（标准口径暂定）",
    description="近 20 日日收益率标准差越低越好（首版用总波动代理，未做特质波动回归）。",
    formula="-std(ret20) * 100",
    provisional=True,
    min_bars=21,
)
def factor_low_vol(df: pd.DataFrame) -> float | None:
    d = _num(df)
    if len(d) < 21:
        return None
    ret = d["close"].pct_change().dropna().tail(20)
    if len(ret) < 20:
        return None
    return float(-ret.std(ddof=0) * 100.0)


# 14. pv_corr 量价低相关 -----------------------------------------------------
@register_factor(
    key="pv_corr",
    label="量价低相关",
    category="量价",
    direction=1,
    source="图4因子（标准口径暂定）",
    description="近 20 日收盘价与成交量的相关系数越低越好。",
    formula="-corr(close, volume, 20)",
    provisional=True,
    min_bars=21,
)
def factor_pv_corr(df: pd.DataFrame) -> float | None:
    d = _num(df).tail(20)
    if len(d) < 20:
        return None
    x, y = d["close"].to_numpy(dtype=float), d["volume"].to_numpy(dtype=float)
    if np.std(x) == 0 or np.std(y) == 0:
        return None
    return float(-np.corrcoef(x, y)[0, 1])


# 15. vol_shrink 缩量蓄势 ----------------------------------------------------
@register_factor(
    key="vol_shrink",
    label="缩量蓄势",
    category="量能",
    direction=1,
    source="图4因子（v0.16 参数调整）",
    description="近 10 日均量相对此前 60 日均量越低越好（缩量），更长基准更稳定。",
    formula="-(mean(volume,10) / mean(volume, 前60日))",
    provisional=True,
    min_bars=70,
)
def factor_vol_shrink(df: pd.DataFrame) -> float | None:
    d = _num(df)
    if len(d) < 70:
        return None
    v = d["volume"]
    recent = float(v.iloc[-10:].mean())
    prior = float(v.iloc[-70:-10].mean())
    if prior <= 0:
        return None
    return float(-(recent / prior))


# 16. ret5_rev 5日超短线反转 -------------------------------------------------
@register_factor(
    key="ret5_rev",
    label="5日反转",
    category="反转",
    direction=1,
    source="图4因子（标准口径暂定）",
    description="过去 5 日跌幅越大，原始值越高。",
    formula="-(close/close[-5]-1)*100",
    provisional=True,
    min_bars=6,
)
def factor_ret5_rev(df: pd.DataFrame) -> float | None:
    d = _num(df)
    if len(d) < 6:
        return None
    close = d["close"]
    return float(-(float(close.iloc[-1]) / float(close.iloc[-6]) - 1.0) * 100.0)


# 17. low_upper_shadow 低上影线防派发 ---------------------------------------
@register_factor(
    key="low_upper_shadow",
    label="低上影线",
    category="形态",
    direction=1,
    source="图4因子（标准口径暂定）",
    description="近 20 日上影线占振幅比例的平均值越低越好（防冲高派发）。",
    formula="-mean(upper_shadow/range, 20) * 100；上影线=high-max(open,close)",
    provisional=True,
    min_bars=20,
)
def factor_low_upper_shadow(df: pd.DataFrame) -> float | None:
    d = _num(df).tail(20)
    if len(d) < 20:
        return None
    rng = d["high"] - d["low"]
    upper = d["high"] - d[["open", "close"]].max(axis=1)
    ratio = upper[rng > 0] / rng[rng > 0]
    if ratio.empty:
        return None
    return float(-ratio.mean() * 100.0)


# 18. amp_compress 振幅收敛蓄势 ----------------------------------------------
@register_factor(
    key="amp_compress",
    label="振幅收敛",
    category="波动",
    direction=1,
    source="图4因子（v0.16 参数调整）",
    description="近 20 日平均振幅相对近 120 日平均振幅越低越好（波动收敛），更长窗口降低噪声。",
    formula="-(mean(amp,20) / mean(amp,120))；amp=(high-low)/close",
    provisional=True,
    min_bars=120,
)
def factor_amp_compress(df: pd.DataFrame) -> float | None:
    d = _num(df)
    if len(d) < 120:
        return None
    close = d["close"].replace(0, np.nan)
    amp = (d["high"] - d["low"]) / close
    a20 = float(amp.tail(20).mean())
    a120 = float(amp.tail(120).mean())
    if not np.isfinite(a120) or a120 <= 0 or not np.isfinite(a20):
        return None
    return float(-(a20 / a120))


# ============================ v0.16 新增参考因子（6 个，全部日线可算） ============
# 19. vol_stability 量能稳定 ---------------------------------------------------
@register_factor(
    key="vol_stability",
    label="量能稳定",
    category="量能",
    direction=1,
    source="公开参考因子（Qlib Alpha158 VSTD / 量能稳定类）",
    description="近 20 日成交量变异系数越低越好：量能平稳、无脉冲放量/缩量，代表筹码与资金行为稳定。",
    formula="-std(volume,20) / mean(volume,20)",
    provisional=True,
    min_bars=20,
)
def factor_vol_stability(df: pd.DataFrame) -> float | None:
    d = _num(df)
    if len(d) < 20:
        return None
    v = d["volume"].tail(20).astype(float)
    m = float(v.mean())
    if m <= 0:
        return None
    return float(-float(np.std(v.to_numpy(), ddof=0)) / m)


# 20. max_ret 最大单日涨幅（彩票效应 / MAX） -----------------------------------
@register_factor(
    key="max_ret",
    label="最大单日涨幅",
    category="风险",
    direction=1,
    source="公开参考因子（Bali/Cakici/Whitelaw 2011 MAX；Qlib Alpha158 MAX）",
    description="近 20 日最大单日涨幅越大越差（取负）：避免彩票型/暴涨吸引散户的股票。",
    formula="-max(日收益率, 20)",
    provisional=True,
    min_bars=21,
)
def factor_max_ret(df: pd.DataFrame) -> float | None:
    d = _num(df)
    if len(d) < 21:
        return None
    ret = d["close"].pct_change().dropna().tail(20)
    if len(ret) < 20:
        return None
    return float(-float(ret.max()))


# 21. amihud Amihud 非流动性 ---------------------------------------------------
@register_factor(
    key="amihud",
    label="Amihud非流动性",
    category="流动性",
    direction=1,
    source="公开参考因子（Amihud 2002；Qlib/学术常见流动性代理）",
    description="近 20 日 |日收益|/成交额 的均值（放大 1e8 便于展示）：数值越高流动性越差；A股小盘流动性溢价下越高越好。",
    formula="mean(|ret| / amount, 20) × 1e8",
    provisional=True,
    min_bars=21,
)
def factor_amihud(df: pd.DataFrame) -> float | None:
    d = _num(df)
    if len(d) < 21:
        return None
    ret = d["close"].pct_change().dropna().tail(20).abs()
    amt = d["amount"].tail(20)
    if len(ret) < 20 or len(amt) < 20:
        return None
    a = amt.to_numpy(dtype=float)
    with np.errstate(invalid="ignore", divide="ignore"):
        x = (ret.to_numpy(dtype=float) / a) * 1e8
    if len(x) < 20 or not bool(np.all(np.isfinite(x) & (a > 0))):
        return None
    return float(np.mean(x))


# 22. neg_skew 低偏度 ----------------------------------------------------------
@register_factor(
    key="neg_skew",
    label="低偏度",
    category="形态",
    direction=1,
    source="公开参考因子（Harvey & Siddique 2000 偏度；GitHub 因子库常见）",
    description="近 60 日日收益偏度的负值：偏度越高（右偏/彩票型）越差，低偏度更优。",
    formula="-skew(ret, 60)",
    provisional=True,
    min_bars=61,
)
def factor_neg_skew(df: pd.DataFrame) -> float | None:
    d = _num(df)
    if len(d) < 61:
        return None
    ret = d["close"].pct_change().dropna().tail(60)
    if len(ret) < 60:
        return None
    s = float(ret.skew())
    if not np.isfinite(s):
        return None
    return float(-s)


# 23. overnight 隔夜动量/隔夜跳空 ----------------------------------------------
@register_factor(
    key="overnight",
    label="隔夜动量",
    category="量价",
    direction=1,
    source="公开参考因子（隔夜收益动量；Alpha158 量价/微观结构类扩展）",
    description="近 60 日隔夜跳空收益（开盘/昨收-1）的均值越高越好。",
    formula="mean(open_t / close_{t-1} - 1, 60)",
    provisional=True,
    min_bars=61,
)
def factor_overnight(df: pd.DataFrame) -> float | None:
    d = _num(df)
    if len(d) < 61:
        return None
    pc = d["close"].shift(1)
    gap = (d["open"] / pc - 1.0).tail(60)
    gap = gap[np.isfinite(gap)]
    if len(gap) < 60:
        return None
    return float(gap.mean())


# 24. low_turnover 低换手 ------------------------------------------------------
@register_factor(
    key="low_turnover",
    label="低换手",
    category="流动性",
    direction=1,
    source="公开参考因子（A股低换手/流动性溢价，研报与公开因子库常见）",
    description="近 20 日平均换手率的负值：换手越低（交易不拥挤）越好。",
    formula="-mean(turnover, 20)",
    provisional=True,
    min_bars=20,
)
def factor_low_turnover(df: pd.DataFrame) -> float | None:
    d = _num(df)
    if len(d) < 20:
        return None
    if "turnover" not in d.columns:
        return None
    to = d["turnover"].tail(20).astype(float)
    to = to[np.isfinite(to)]
    if len(to) < 20:
        return None
    return float(-float(to.mean()))


# ============================ v0.17 新增因子（涨停历史 / 下行风险：纯日线可算） ============================

# 25. limit_up_cnt 近60日涨停次数 -------------------------------------------------
def _limit_pct_of(df: pd.DataFrame) -> float:
    """板块涨停阈值（附加列 limit_pct 缺失时按主板 10% 近似）。"""
    if "limit_pct" in df.columns:
        v = df["limit_pct"].iloc[-1]
        if pd.notna(v) and float(v) > 0:
            return float(v)
    return 0.10


@register_factor(
    key="limit_up_cnt",
    label="涨停次数",
    category="短线情绪",
    direction=-1,
    source="模板因子 recognition（v0.17 实现，方向按 IC 证据设定）",
    description="近 60 日以涨停价收盘的次数（按板块涨跌幅限制阈值近似判断）；"
    "涨停频繁的股票波动大、彩票效应强，与低回撤目标方向相反。",
    formula="近60日 close/prev_close-1 ≥ 涨停阈值(主板/ETF 10%、创业板 20%，容差0.3pp) 的天数",
    provisional=True,
    min_bars=62,
)
def factor_limit_up_cnt(df: pd.DataFrame) -> float | None:
    d = _num(df)
    if len(d) < 62:
        return None
    limit = _limit_pct_of(df)
    ret = d["close"].pct_change()
    thr = limit - 0.003
    cnt = int(((ret >= thr) & np.isfinite(ret)).tail(60).sum())
    return float(cnt)


# 26. limit_streak 当前连板数 ------------------------------------------------------
@register_factor(
    key="limit_streak",
    label="当前连板数",
    category="短线情绪",
    direction=-1,
    source="模板因子 recognition（v0.17 实现，方向按 IC 证据设定）",
    description="截至最新交易日的连续涨停天数（上限 10）：连板越高投机拥挤度越高，回撤风险越大。",
    formula="从最新交易日起连续满足涨停判定的天数，上限 10",
    provisional=True,
    min_bars=20,
)
def factor_limit_streak(df: pd.DataFrame) -> float | None:
    d = _num(df)
    if len(d) < 20:
        return None
    limit = _limit_pct_of(df)
    ret = d["close"].pct_change()
    thr = limit - 0.003
    streak = 0
    for i in range(len(d) - 1, 0, -1):
        r = ret.iloc[i]
        if pd.isna(r) or r < thr:
            break
        streak += 1
        if streak >= 10:
            break
    return float(streak)


# 27. low_downside_vol 下行半方差 ---------------------------------------------------
@register_factor(
    key="low_downside_vol",
    label="下行波动",
    category="风险",
    direction=1,
    source="公开参考因子（Downside Semi-variance / Sortino 类，低下行波动保护）",
    description="近 60 日仅统计下跌日的波动（下行半标准差）取负：直接对准最大回撤目标，"
    "上行波动不影响得分。",
    formula="-std(min(ret,0), 60) × 100",
    provisional=True,
    min_bars=61,
)
def factor_low_downside_vol(df: pd.DataFrame) -> float | None:
    d = _num(df)
    if len(d) < 61:
        return None
    ret = d["close"].pct_change().dropna().tail(60)
    if len(ret) < 60:
        return None
    downside = ret.clip(upper=0.0)
    return float(-downside.std(ddof=0) * 100.0)


# ============================ v0.17 新增因子（依赖导入数据，缺失时自动缺省） ============================

# 28. fund_flow 主力资金流 ---------------------------------------------------------
@register_factor(
    key="fund_flow",
    label="主力资金流",
    category="资金",
    direction=1,
    source="模板因子 fund_flow（v0.17 实现，依赖导入数据集 moneyflow）",
    description="近 20 日主力（超大单+大单）净流入累计占同期成交额比例；需导入 moneyflow 数据集，"
    "未导入时本因子缺省且权重自动降级。",
    formula="近20日 Σ主力净流入 / Σ成交额 × 100（无成交额列时退化为 Σ主力净流入）",
    provisional=True,
    min_bars=62,
)
def factor_fund_flow(df: pd.DataFrame) -> float | None:
    net_col, amt_col = "imp_moneyflow_main_net", "imp_moneyflow_amount"
    if net_col not in df.columns:
        return None
    sub = df[[net_col] + ([amt_col] if amt_col in df.columns else [])].tail(20)
    if amt_col in sub.columns:
        pair = sub[np.isfinite(sub[net_col]) & np.isfinite(sub[amt_col]) & (sub[amt_col] > 0)]
        if len(pair) >= 10 and float(pair[amt_col].sum()) > 0:
            return float(pair[net_col].sum() / pair[amt_col].sum() * 100.0)
        return None
    net = sub[np.isfinite(sub[net_col])][net_col]
    if len(net) < 10:
        return None
    return float(net.sum())


# 29. lhb_count 龙虎榜上榜次数 ------------------------------------------------------
@register_factor(
    key="lhb_count",
    label="龙虎榜热度",
    category="资金",
    direction=-1,
    source="模板因子 dragon_tiger（v0.17 实现，依赖导入数据集 lhb）",
    description="近 120 日龙虎榜上榜次数取负：频繁上榜代表高波动与游资博弈，对低回撤组合不利。",
    formula="-近120日上榜次数",
    provisional=True,
    min_bars=62,
)
def factor_lhb_count(df: pd.DataFrame) -> float | None:
    col = "imp_lhb___row__"
    if col not in df.columns:
        return None
    cnt = int(df[col].tail(120).notna().sum())
    return float(cnt) if cnt > 0 else None


# 30. lhb_net_buy 龙虎榜净买 ---------------------------------------------------------
@register_factor(
    key="lhb_net_buy",
    label="龙虎榜净买",
    category="资金",
    direction=-1,
    source="模板因子 dragon_tiger（v0.18 按抓取数据 IC 证据定方向：-1）",
    description="近 20 日龙虎榜净买额累计（交易所前五席位口径）：IC 分析显示净买入越多的上榜股"
    "短期越易退潮（2026 下半年 5 日 IC -0.031、t=-8.5），方向取负以规避短线资金拥挤。",
    formula="近20日 Σ净买额（≥1 个有效值），方向 -1",
    provisional=True,
    min_bars=62,
)
def factor_lhb_net_buy(df: pd.DataFrame) -> float | None:
    col = "imp_lhb_net_buy"
    if col not in df.columns:
        return None
    v = df[col].tail(20)
    v = v[np.isfinite(v)]
    if len(v) < 1:
        return None
    return float(v.sum())


# 31. margin_mood 融资情绪 ------------------------------------------------------------
@register_factor(
    key="margin_mood",
    label="融资杠杆情绪",
    category="风险",
    direction=-1,
    source="模板因子 margin_risk（v0.18 自动抓取数据验证：5 日 IC +0.057、t=4.5，方向确认 -1）",
    description="融资余额 5 日变化率取负：杠杆资金快速加仓后往往伴随回调，追高杠杆对回撤不利。",
    formula="-(融资余额/5日前融资余额 - 1) × 100",
    provisional=True,
    min_bars=62,
)
def factor_margin_mood(df: pd.DataFrame) -> float | None:
    col = "imp_margin_margin_balance"
    if col not in df.columns:
        return None
    s = df[col]
    prev = s.shift(5)
    with np.errstate(invalid="ignore", divide="ignore"):
        chg = np.where(prev > 0, (s / prev - 1.0) * 100.0, np.nan)
    chg = pd.Series(chg)[np.isfinite(pd.Series(chg))]
    if len(chg) < 1:
        return None
    return float(-chg.iloc[-1])


# 32. growth 业绩增速 ------------------------------------------------------------------
@register_factor(
    key="growth",
    label="业绩增速",
    category="基本面",
    direction=1,
    source="模板因子 fundamental（v0.18 抓取数据 IC -0.022 与方向相反 → 按 v0.16 规则降权不翻转）",
    description="最近一期已披露的净利润同比增速：增速为正且更高的公司中期风险收益比更好；"
    "按公告日期对齐避免使用未来数据。",
    formula="最近一期（公告日+1天起可用）净利润同比%",
    provisional=True,
    min_bars=62,
)
def factor_growth(df: pd.DataFrame) -> float | None:
    col = "imp_finance_profit_yoy"
    if col not in df.columns:
        return None
    v = df[col].iloc[-1]
    return float(v) if pd.notna(v) else None


# 33. quality ROE ----------------------------------------------------------------------
@register_factor(
    key="quality",
    label="ROE质量",
    category="基本面",
    direction=1,
    source="模板因子 fundamental（v0.17 实现，依赖导入数据集 finance，PIT 对齐）",
    description="最近一期已披露的净资产收益率：ROE 越高盈利质量越好，熊市防御性更强。",
    formula="最近一期（公告日+1天起可用）净资产收益率%",
    provisional=True,
    min_bars=62,
)
def factor_quality(df: pd.DataFrame) -> float | None:
    col = "imp_finance_roe"
    if col not in df.columns:
        return None
    v = df[col].iloc[-1]
    return float(v) if pd.notna(v) else None


# 34. concept_heat 概念热度 ---------------------------------------------------------------
@register_factor(
    key="concept_heat",
    label="概念热度",
    category="板块",
    direction=1,
    source="图4因子 sector_catchup（v0.17 实现，依赖概念板块历史：自动积累或导入 concept_history）",
    description="个股所属概念板块近 5 日平均涨幅：跟踪主线热度；历史不足时缺省。",
    formula="所属板块（board_members 映射）5日涨幅的均值",
    provisional=True,
    min_bars=62,
)
def factor_concept_heat(df: pd.DataFrame) -> float | None:
    col = "imp_concept_history_pct_5d"
    if col not in df.columns:
        return None
    v = df[col].iloc[-1]
    return float(v) if pd.notna(v) else None


# 计划中（尚未实现）的因子元数据：用于前端“因子清单”展示与后续排期。
PLANNED_FACTORS: list[dict] = [
    {"key": "control", "label": "控盘度", "category": "资金", "source": "模板因子", "needs": "六维明细（截图缺失）", "note": "上表六维合成，待补定义"},
    {"key": "first_board", "label": "首板埋伏", "category": "短线情绪", "source": "模板因子", "needs": "涨停/连板历史", "note": "近5天无板+无连板史+低位+缩量+试盘+企稳"},
    {"key": "dragon_pullback", "label": "龙回头", "category": "短线情绪", "source": "模板因子", "needs": "涨停/连板历史", "note": "≥4连板→≥2日下跌清洗→低点不破企稳，且非A杀"},
    {"key": "size_elasticity", "label": "中小盘弹性", "category": "规模", "source": "图4因子", "needs": "市值/成交额", "note": "待定义公式"},
    {"key": "contrarian_up", "label": "阴线洗盘度", "category": "形态", "source": "图4因子", "needs": "日线（可下批）", "note": "待定义"},
    {"key": "dn_vol_absorb", "label": "阴线承接", "category": "量价", "source": "图4因子", "needs": "日线（可下批）", "note": "待定义"},
    {"key": "pos60_low", "label": "60日箱体低位", "category": "位置", "source": "图4因子", "needs": "日线", "note": "与 position 口径重叠，暂缓"},
]
