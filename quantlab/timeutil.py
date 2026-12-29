"""北京时间工具。

GitHub Actions runner 默认使用 UTC；本项目的交易日、数据生成时间、刷新闸门统一按
北京时间（中国无夏令时，固定 UTC+8）口径，避免页面把 16:38 显示成 08:38。
"""
from __future__ import annotations

import datetime as _dt

BJ_TZ = _dt.timezone(_dt.timedelta(hours=8), "Asia/Shanghai")


def now_bj() -> _dt.datetime:
    """当前北京时间（带时区）。"""
    return _dt.datetime.now(BJ_TZ)


def now_str(fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    return now_bj().strftime(fmt)


def today_bj() -> _dt.date:
    return now_bj().date()
