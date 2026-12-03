from datetime import date, datetime

import pandas as pd
import pytest

from stock_picker.rules import (aggregate_bars, board_of, bucket_end, closed_bars, first_red_check, is_red, is_st,
                                ma5_turning_up)

T = pd.Timestamp


# ---------------------------------------------------------------- 板块 / ST

@pytest.mark.parametrize("code,board", [
    ("600000", "main"), ("000001", "main"), ("002594", "main"), ("300750", "cyb"), ("301718", "cyb"),
    ("688981", "kcb"), ("920000", None), ("830799", None), ("430047", None),
])
def test_board_of(code, board):
    assert board_of(code) == board


@pytest.mark.parametrize("name,st", [("*ST海越", True), ("ST 中equal", True), ("平安银行", False), ("st康美", True)])
def test_is_st(name, st):
    assert is_st(name) == st


# ---------------------------------------------------------------- 红 / 第一天红

def test_is_red_requires_both_up_and_yang():
    assert is_red(10.5, 10.0, 10.2)            # 涨 + 阳线
    assert not is_red(10.5, 10.0, 10.8)        # 高开低走：涨但收阴
    assert not is_red(9.9, 10.0, 9.5)          # 低开高走：阳线但下跌
    assert not is_red(10.0, 10.0, 9.9)         # 平盘不算涨


def _daily(rows):
    return pd.DataFrame(rows, columns=["date", "open", "close"])


def test_first_red_ok():
    d = _daily([("d0", 10, 10), ("d1", 10, 9.8), ("d2", 9.8, 9.7)])  # 前两日都跌
    ok, _ = first_red_check(d, 2)
    assert ok


def test_first_red_rejects_red_yesterday():
    d = _daily([("d0", 10, 10), ("d1", 10, 9.8), ("d2", 9.7, 9.9)])  # 昨日涨且阳线
    ok, why = first_red_check(d, 2)
    assert not ok and "d2" in why


def test_first_red_rejects_red_two_days_ago():
    d = _daily([("d0", 10, 10), ("d1", 10, 10.3), ("d2", 10.3, 10.1)])
    ok, why = first_red_check(d, 2)
    assert not ok and "d1" in why


def test_first_red_up_but_yin_counts_as_not_red():
    # 昨日涨了但高开低走收阴，不算红
    d = _daily([("d0", 10, 10), ("d1", 10, 9.9), ("d2", 10.3, 10.1)])
    assert first_red_check(d, 2)[0]


def test_first_red_insufficient_data():
    assert not first_red_check(_daily([("d1", 10, 10), ("d2", 10, 9)]), 2)[0]


# ---------------------------------------------------------------- 5 → 10 分钟聚合

@pytest.mark.parametrize("ts,end", [
    ("2026-12-03 09:30", "2026-12-03 09:40"),   # 集合竞价 bar 并入第一根
    ("2026-12-03 09:35", "2026-12-03 09:40"),
    ("2026-12-03 09:40", "2026-12-03 09:40"),
    ("2026-12-03 09:45", "2026-12-03 09:50"),
    ("2026-12-03 11:30", "2026-12-03 11:30"),
    ("2026-12-03 13:05", "2026-12-03 13:10"),
    ("2026-12-03 14:35", "2026-12-03 14:40"),
    ("2026-12-03 15:00", "2026-12-03 15:00"),
])
def test_bucket_end(ts, end):
    assert bucket_end(T(ts)) == T(end)


def _five_min_day(day: str):
    times = list(pd.date_range(f"{day} 09:35", f"{day} 11:30", freq="5min")) + \
            list(pd.date_range(f"{day} 13:05", f"{day} 15:00", freq="5min"))
    n = len(times)
    return pd.DataFrame({"time": times, "open": range(n), "high": [x + 1 for x in range(n)],
                         "low": [x - 1 for x in range(n)], "close": [x + 0.5 for x in range(n)],
                         "volume": [100] * n})


def test_aggregate_full_day():
    agg = aggregate_bars(_five_min_day("2026-12-03"))
    assert len(agg) == 24 and agg["complete"].all()
    first = agg.iloc[0]
    assert first["time"] == T("2026-12-03 09:40")
    assert (first["open"], first["close"], first["high"], first["low"], first["volume"]) == (0, 1.5, 2, -1, 200)
    assert agg.iloc[12]["time"] == T("2026-12-03 13:10")    # 午后第一根不跨午休
    assert agg.iloc[-1]["time"] == T("2026-12-03 15:00")


def test_closed_bars_drops_unfinished():
    m5 = _five_min_day("2026-12-03")
    m5 = m5[m5["time"] <= T("2026-12-03 14:35")]          # 14:35 运行，14:40 那根只有半根
    agg = aggregate_bars(m5)
    assert agg.iloc[-1]["time"] == T("2026-12-03 14:40") and not agg.iloc[-1]["complete"]
    closed = closed_bars(agg, datetime(2026, 12, 3, 14, 35))
    assert closed.iloc[-1]["time"] == T("2026-12-03 14:30")


def test_closed_bars_respects_asof_even_if_data_complete():
    agg = aggregate_bars(_five_min_day("2026-12-03"))
    closed = closed_bars(agg, datetime(2026, 12, 3, 14, 30))
    assert closed.iloc[-1]["time"] == T("2026-12-03 14:30")


# ---------------------------------------------------------------- MA5 刚上扬

def _bars(closes):
    return pd.DataFrame({"time": pd.date_range("2026-12-03 09:40", periods=len(closes), freq="10min"),
                         "close": closes})


def test_ma5_turn_on_latest_bar():
    # 下跌后最后一根大涨 → MA5 最新一根拐头
    closes = [10, 9.9, 9.8, 9.7, 9.6, 9.5, 9.4, 9.3, 9.9]
    r = ma5_turning_up(_bars(closes), price=10.0)
    assert r.ok and "最新一根" in r.reason


def test_ma5_turn_one_bar_ago_still_rising():
    closes = [10, 9.9, 9.8, 9.7, 9.6, 9.5, 9.4, 9.3, 9.9, 10.0]
    r = ma5_turning_up(_bars(closes), price=10.1)
    assert r.ok and "前1根" in r.reason


def test_ma5_turn_too_old_rejected():
    closes = [10, 9.9, 9.8, 9.7, 9.6, 9.5, 9.4, 9.3, 9.9, 10.0, 10.1]
    assert not ma5_turning_up(_bars(closes), price=10.2).ok
    assert ma5_turning_up(_bars(closes), price=10.2, window=3).ok


def test_ma5_turn_then_down_rejected():
    closes = [10, 9.9, 9.8, 9.7, 9.6, 9.5, 9.4, 9.3, 9.9, 9.0]
    assert not ma5_turning_up(_bars(closes), price=10.0).ok


def test_ma5_flat_then_up_counts():
    # MA5(t-1) == MA5(t-2)（走平）后上行也算拐头
    closes = [10] * 8 + [10.5]
    assert ma5_turning_up(_bars(closes), price=10.6).ok


def test_ma5_price_below_ma_rejected():
    closes = [10, 9.9, 9.8, 9.7, 9.6, 9.5, 9.4, 9.3, 9.9]
    r = ma5_turning_up(_bars(closes), price=9.5)
    assert not r.ok and "未站上" in r.reason


def test_ma5_steady_uptrend_is_not_a_turn():
    assert not ma5_turning_up(_bars([10 + 0.1 * i for i in range(12)]), price=12).ok


def test_ma5_insufficient_bars():
    assert not ma5_turning_up(_bars([10, 11, 12]), price=12).ok


def test_ma5_weak_turn_rejected_by_threshold():
    # 拐头幅度约 0.02%：默认不过滤时入选，门槛 0.05% 时剔除
    closes = [10.0] * 8 + [10.01]
    assert ma5_turning_up(_bars(closes), price=10.02).ok
    r = ma5_turning_up(_bars(closes), price=10.02, min_turn_pct=0.05)
    assert not r.ok and "太弱" in r.reason


def test_ma5_strong_turn_passes_threshold():
    closes = [10, 9.9, 9.8, 9.7, 9.6, 9.5, 9.4, 9.3, 9.9]   # 9.5→9.54, 约 +0.42%
    r = ma5_turning_up(_bars(closes), price=10.0, min_turn_pct=0.05)
    assert r.ok and "+0.42" in r.reason
