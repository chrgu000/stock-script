"""行情数据接入：每类数据有主源与备用源，统一返回英文列名的 DataFrame。

- 实时快照：东方财富 → 新浪
- 日 K（前复权）：东方财富 → 腾讯 → 新浪
- 5 分钟 K（前复权）：东方财富 → 新浪
- 交易日历：新浪 → 退化为「周一至周五」

某个源出现限流/连接错误累计达到阈值后，本次运行内熔断该源，后续请求直接走备用源，
避免反复打一个已限流的源而延长封禁。
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import date, datetime, timedelta
from typing import Callable

import pandas as pd

log = logging.getLogger(__name__)

RETRIES = 2
BREAKER_THRESHOLD = 3


class _Breaker:
    def __init__(self) -> None:
        self._fails: dict[str, int] = {}
        self._lock = threading.Lock()

    def open(self, source: str) -> bool:
        return self._fails.get(source, 0) >= BREAKER_THRESHOLD

    def fail(self, source: str, fatal: bool) -> None:
        with self._lock:
            self._fails[source] = BREAKER_THRESHOLD if fatal else self._fails.get(source, 0) + 1
            if self.open(source):
                log.warning("数据源 %s 已熔断，本次运行改用备用源", source)

    def ok(self, source: str) -> None:
        with self._lock:
            self._fails[source] = 0


breaker = _Breaker()


def _is_rate_limit(e: Exception) -> bool:
    return "RateLimit" in type(e).__name__ or "限流" in str(e)


def _fetch(what: str, sources: list[tuple[str, Callable[[], pd.DataFrame]]]) -> pd.DataFrame:
    errors = []
    for name, fn in sources:
        if breaker.open(name):
            continue
        for attempt in range(RETRIES):
            try:
                df = fn()
                if df is None or df.empty:
                    raise ValueError("返回空数据")
                breaker.ok(name)
                return df
            except Exception as e:  # noqa: BLE001 — 数据源异常种类繁杂，统一兜底
                rl = _is_rate_limit(e)
                errors.append(f"{name}: {type(e).__name__}: {str(e)[:120]}")
                log.debug("%s 来自 %s 第%d次失败: %s", what, name, attempt + 1, e)
                if rl or isinstance(e, ValueError):
                    # 限流不要重试（会延长封禁）；空数据重试也没意义
                    breaker.fail(name, fatal=rl)
                    break
                breaker.fail(name, fatal=False)
                time.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"{what} 全部数据源失败: " + " | ".join(errors[-3:]))


def _ak():
    import akshare as ak  # 延迟导入：akshare 导入较慢，单测不需要

    return ak


def market_prefix(code: str) -> str:
    return "sh" if code.startswith("6") else "sz"


# ---------------------------------------------------------------- 实时快照

SPOT_COLS = ["code", "name", "price", "pct", "prev_close", "open", "high", "low", "volume", "amount"]


def _spot_em() -> pd.DataFrame:
    df = _ak().stock_zh_a_spot_em()
    df = df.rename(columns={"代码": "code", "名称": "name", "最新价": "price", "涨跌幅": "pct", "昨收": "prev_close",
                            "今开": "open", "最高": "high", "最低": "low", "成交量": "volume", "成交额": "amount"})
    return df[SPOT_COLS]


def _spot_sina() -> pd.DataFrame:
    df = _ak().stock_zh_a_spot_sina()
    df = df.rename(columns={"代码": "code", "名称": "name", "最新价": "price", "涨跌幅": "pct", "昨收": "prev_close",
                            "今开": "open", "最高": "high", "最低": "low", "成交量": "volume", "成交额": "amount"})
    df["code"] = df["code"].str[-6:]
    return df[SPOT_COLS]


def spot() -> pd.DataFrame:
    df = _fetch("实时行情", [("eastmoney", _spot_em), ("sina", _spot_sina)])
    df["code"] = df["code"].astype(str).str.zfill(6)
    for c in SPOT_COLS[2:]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


# ---------------------------------------------------------------- 日 K（前复权）

def daily(code: str, start: date, end: date) -> pd.DataFrame:
    s, e = start.strftime("%Y%m%d"), end.strftime("%Y%m%d")
    sym = market_prefix(code) + code

    def em():
        df = _ak().stock_zh_a_hist_em(symbol=code, period="daily", start_date=s, end_date=e, adjust="qfq")
        return df.rename(columns={"日期": "date", "开盘": "open", "收盘": "close", "最高": "high", "最低": "low",
                                  "成交量": "volume"})

    def tx():
        return _ak().stock_zh_a_hist_tx(symbol=sym, start_date=s, end_date=e, adjust="qfq")

    def sina():
        return _ak().stock_zh_a_hist_sina(symbol=sym, start_date=s, end_date=e, adjust="qfq")

    df = _fetch(f"{code} 日K", [("eastmoney", em), ("tencent", tx), ("sina", sina)])
    df = df[["date", "open", "close", "high", "low"]].copy()
    df["date"] = pd.to_datetime(df["date"]).dt.date
    return df.sort_values("date").reset_index(drop=True)


# ---------------------------------------------------------------- 5 分钟 K（前复权）

def minute5(code: str, start: date, end: date) -> pd.DataFrame:
    def em():
        df = _ak().stock_zh_a_hist_min_em(symbol=code, period="5", adjust="qfq",
                                          start_date=f"{start} 09:30:00", end_date=f"{end} 15:00:00")
        return df.rename(columns={"时间": "time", "开盘": "open", "收盘": "close", "最高": "high", "最低": "low",
                                  "成交量": "volume"})

    def sina():
        df = _ak().stock_zh_a_hist_min_sina(symbol=market_prefix(code) + code, period="5", adjust="qfq")
        return df.rename(columns={"day": "time"})

    df = _fetch(f"{code} 5分钟K", [("eastmoney", em), ("sina", sina)])
    df = df[["time", "open", "high", "low", "close", "volume"]].copy()
    df["time"] = pd.to_datetime(df["time"])
    for c in ["open", "high", "low", "close", "volume"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df[(df["time"].dt.date >= start) & (df["time"].dt.date <= end)]
    return df.sort_values("time").reset_index(drop=True)


# ---------------------------------------------------------------- 交易日历

_cal: list[date] | None = None


def trade_dates() -> list[date]:
    global _cal
    if _cal is None:
        try:
            df = _fetch("交易日历", [("sina-calendar", lambda: _ak().calendar_trade_date_hist_sina())])
            _cal = sorted(pd.to_datetime(df["trade_date"]).dt.date.tolist())
        except RuntimeError as e:
            log.warning("交易日历获取失败，退化为工作日判断（节假日可能误判）: %s", e)
            today = date.today()
            _cal = [d for d in (today - timedelta(days=i) for i in range(400, -30, -1)) if d.weekday() < 5]
    return _cal


def is_trade_day(d: date) -> bool:
    return d in set(trade_dates())


def prev_trade_day(d: date, n: int = 1) -> date:
    """d 之前第 n 个交易日。"""
    past = [x for x in trade_dates() if x < d]
    return past[-n]


def now() -> datetime:
    return datetime.now()
