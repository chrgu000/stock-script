"""纯计算逻辑：不做任何网络请求，便于单元测试。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta

import pandas as pd

# ---------------------------------------------------------------- 板块 / 异常标的

BOARD_PREFIXES = {
    "main": ("600", "601", "603", "605", "000", "001", "002", "003"),
    "cyb": ("300", "301", "302"),
    "kcb": ("688", "689"),
}


def board_of(code: str) -> str | None:
    for board, prefixes in BOARD_PREFIXES.items():
        if code.startswith(prefixes):
            return board
    return None


def is_st(name: str) -> bool:
    return "ST" in name.upper().replace(" ", "")


# ---------------------------------------------------------------- 「红」与「第一天红」

def is_red(close: float, prev_close: float, open_: float) -> bool:
    """红 = 涨幅 > 0 且 阳线。"""
    return close > prev_close and close > open_


def first_red_check(daily_before_today: pd.DataFrame, prior_days: int = 2) -> tuple[bool, str]:
    """今日已确认为红的前提下，检查前 prior_days 个交易日是否都不红。

    daily_before_today: 列 date/open/close，按日期升序，**不含今天**。
    需要 prior_days + 1 行（最早一行只为提供昨收）。
    """
    if len(daily_before_today) < prior_days + 1:
        return False, f"日K不足{prior_days + 1}根"
    tail = daily_before_today.tail(prior_days + 1).reset_index(drop=True)
    for i in range(1, prior_days + 1):
        row, prev = tail.iloc[i], tail.iloc[i - 1]
        if is_red(row["close"], prev["close"], row["open"]):
            return False, f"{row['date']} 已是红K（连涨）"
    return True, f"前{prior_days}日均未收红"


# ---------------------------------------------------------------- 5 分钟 → 10 分钟

_SESSIONS = ((time(9, 30), time(11, 30)), (time(13, 0), time(15, 0)))


def bucket_end(ts: pd.Timestamp, period: int = 10) -> pd.Timestamp:
    """把一根小周期 K 线（时间戳为该 K 线的结束时间）映射到所属大周期 K 线的结束时间。

    以 9:30 / 13:00 为每个交易时段的起点切分，9:30 的集合竞价 bar（若存在）并入第一根。
    """
    t = ts.time()
    for start, end in _SESSIONS:
        if start <= t <= end:
            s = datetime.combine(ts.date(), start)
            mins = (ts.to_pydatetime() - s).total_seconds() / 60
            n = max(1, -(-int(mins) // period))  # ceil, 最少为第 1 根
            e = s + timedelta(minutes=n * period)
            return pd.Timestamp(min(e, datetime.combine(ts.date(), end)))
    raise ValueError(f"非交易时段的时间戳: {ts}")


def aggregate_bars(df: pd.DataFrame, period: int = 10, base_period: int = 5) -> pd.DataFrame:
    """把 base_period 分钟 K 聚合为 period 分钟 K。

    输入列: time(结束时间)/open/high/low/close/volume，升序。
    输出额外列 n: 实际合并的小 K 线根数，complete: 是否凑齐 period/base_period 根。
    """
    if df.empty:
        return df.assign(n=[], complete=[])
    d = df.copy()
    d["bucket"] = d["time"].map(lambda x: bucket_end(x, period))
    out = d.groupby("bucket", sort=True).agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
        n=("close", "size"),
    )
    out = out.reset_index().rename(columns={"bucket": "time"})
    # 9:30 竞价 bar 会让第一根多出 1 根，用 >= 判断
    out["complete"] = out["n"] >= period // base_period
    return out


def closed_bars(bars: pd.DataFrame, asof: datetime) -> pd.DataFrame:
    """只保留在 asof 时刻已经走完的 K 线。"""
    return bars[(bars["time"] <= pd.Timestamp(asof)) & bars["complete"]].reset_index(drop=True)


# ---------------------------------------------------------------- MA5 刚上扬

@dataclass
class Ma5Result:
    ok: bool
    reason: str
    ma5: float | None = None
    turn_at: pd.Timestamp | None = None


def ma5_turning_up(bars: pd.DataFrame, price: float, window: int = 2, ma: int = 5,
                   min_turn_pct: float = 0.0) -> Ma5Result:
    """bars: 已收盘的 10 分钟 K（升序）。price: 现价。

    条件：
      1. 存在 j ∈ 最近 window 根，使 MA(j) > MA(j-1) 且 MA(j-1) ≤ MA(j-2)（由平/跌转涨）；
      2. 拐头幅度 (MA(j)-MA(j-1))/MA(j-1) ≥ min_turn_pct%，过滤价格最小跳动造成的伪拐头；
      3. j 之后 MA 持续上行；
      4. 现价 > 最新 MA。
    """
    need = ma + 2 + (window - 1)
    if len(bars) < need:
        return Ma5Result(False, f"10分钟K不足{need}根")
    m = bars["close"].rolling(ma).mean().round(6).tolist()
    n = len(m)
    last = m[-1]
    for back in range(window):  # back=0 表示最新一根
        j = n - 1 - back
        if not (m[j] > m[j - 1] and m[j - 1] <= m[j - 2]):
            continue
        turn = (m[j] - m[j - 1]) / m[j - 1] * 100
        if turn < min_turn_pct:
            return Ma5Result(False, f"MA5拐头幅度{turn:.3f}%<{min_turn_pct}%（太弱）", last)
        if any(m[k] <= m[k - 1] for k in range(j + 1, n)):
            continue
        if price <= last:
            return Ma5Result(False, f"MA5已拐头但现价{price:.2f}未站上MA5({last:.2f})", last)
        where = "最新一根" if back == 0 else f"前{back}根"
        t = bars["time"].iloc[j]
        return Ma5Result(
            True,
            f"MA5于{t:%H:%M}({where})拐头 {m[j - 1]:.3f}→{m[j]:.3f}(+{turn:.3f}%)，现价站上MA5({last:.3f})",
            last,
            t,
        )
    trend = "上行" if m[-1] > m[-2] else "走平/下行"
    return Ma5Result(False, f"最近{window}根内无拐头（MA5{trend}）", last)
