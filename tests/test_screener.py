import pandas as pd

from stock_picker.screener import Params, rough_screen


def _spot(rows):
    cols = ["code", "name", "price", "pct", "prev_close", "open", "high", "low", "volume", "amount"]
    return pd.DataFrame(rows, columns=cols)


def test_rough_screen_takes_top_n_within_range():
    rows = [(f"600{i:03d}", f"股{i}", 10 + i * 0.01, i * 0.05, 10, 10, 11, 9, 100, 1000) for i in range(1, 140)]
    rows += [("600999", "涨停", 11, 10.0, 10, 10, 11, 9.9, 100, 1000),      # 超出区间
             ("300001", "*ST某", 10.3, 3.0, 10, 10, 11, 9, 100, 1000),      # ST
             ("830001", "北交", 10.3, 3.0, 10, 10, 11, 9, 100, 1000)]       # 北交所
    funnel = []
    df = rough_screen(_spot(rows), Params(top_n=100), funnel)
    steps = dict(funnel)
    assert steps["涨幅榜前100名"] == 100
    assert df["pct"].min() > 0 and df["pct"].max() <= 5
    # 取的是区间内涨幅最高的 100 只
    assert df["pct"].min() == sorted(r[3] for r in rows[:139] if 0 < r[3] <= 5)[-100]
