"""选股流程：涨幅榜粗筛 → 日K「第一天红」 → 10分钟 MA5 刚上扬。"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime

import pandas as pd

from . import datasource as ds
from .rules import aggregate_bars, board_of, closed_bars, first_red_check, is_red, is_st, ma5_turning_up

log = logging.getLogger(__name__)


@dataclass
class Params:
    pct_min: float = 0.0          # 涨幅下限（不含）
    pct_max: float = 5.0          # 涨幅上限（含）
    top_n: int = 100              # 只看区间内涨幅榜前 N 名
    min_turn_pct: float = 0.05    # MA5 拐头幅度下限（%）
    prior_days: int = 2           # 今日红之前需连续不红的天数
    turn_window: int = 2          # MA5 拐头允许出现在最近几根已收盘 10 分钟K内
    new_stock_days: int = 60      # 上市不足多少交易日视为次新
    boards: tuple[str, ...] = ("main", "cyb", "kcb")
    period: int = 10              # 聚合后的分钟周期
    workers: int = 4


@dataclass
class Report:
    candidates: pd.DataFrame
    funnel: list[tuple[str, int]] = field(default_factory=list)
    rejects: list[tuple[str, str, str]] = field(default_factory=list)  # code, name, reason
    errors: list[tuple[str, str]] = field(default_factory=list)


def rough_screen(spot: pd.DataFrame, p: Params, funnel: list) -> pd.DataFrame:
    df = spot.copy()
    funnel.append(("全市场快照", len(df)))
    df["board"] = df["code"].map(board_of)
    df = df[df["board"].isin(p.boards)]
    funnel.append((f"板块({'/'.join(p.boards)})", len(df)))
    df = df[~df["name"].map(is_st)]
    funnel.append(("剔除ST", len(df)))
    df = df[(df["volume"] > 0) & (df["price"] > 0) & (df["open"] > 0)]
    funnel.append(("剔除停牌", len(df)))
    df = df[df["high"] > df["low"]]
    funnel.append(("剔除一字板", len(df)))
    df = df[(df["pct"] > p.pct_min) & (df["pct"] <= p.pct_max)]
    funnel.append((f"涨幅({p.pct_min}%,{p.pct_max}%]", len(df)))
    df = df.sort_values("pct", ascending=False).head(p.top_n)
    funnel.append((f"涨幅榜前{p.top_n}名", len(df)))
    df = df[[is_red(r.price, r.prev_close, r.open) for r in df.itertuples()]]
    funnel.append(("今日红(涨+阳线)", len(df)))
    return df.sort_values("pct", ascending=False).reset_index(drop=True)


def _check_daily(row, today: date, p: Params):
    """返回 (通过?, 理由)。"""
    new_cut = ds.prev_trade_day(today, p.new_stock_days)
    start = ds.prev_trade_day(today, p.new_stock_days + 10)
    d = ds.daily(row.code, start, today)
    if d.empty or d["date"].iloc[0] > new_cut:
        return False, f"次新股(上市不足{p.new_stock_days}个交易日)"
    return first_red_check(d[d["date"] < today], p.prior_days)


def _check_minute(row, today: date, asof: datetime, p: Params):
    m5 = ds.minute5(row.code, ds.prev_trade_day(today, 2), today)
    bars = closed_bars(aggregate_bars(m5, p.period), asof)
    return ma5_turning_up(bars, row.price, p.turn_window, min_turn_pct=p.min_turn_pct)


def _parallel(fn, rows, workers, errors):
    def safe(r):
        try:
            return r, fn(r)
        except Exception as e:  # noqa: BLE001 — 单只股票失败不影响整体
            errors.append((r.code, f"{type(e).__name__}: {str(e)[:150]}"))
            return r, None

    with ThreadPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(safe, rows))


def run(p: Params, today: date, asof: datetime) -> Report:
    rep = Report(pd.DataFrame())
    rough = rough_screen(ds.spot(), p, rep.funnel)
    log.info("粗筛剩 %d 只，开始拉取日K判定「第一天红」", len(rough))

    rows = list(rough.itertuples())
    passed = []
    for r, res in _parallel(lambda r: _check_daily(r, today, p), rows, p.workers, rep.errors):
        if res is None:
            continue
        ok, why = res
        if ok:
            passed.append((r, why))
        else:
            rep.rejects.append((r.code, r.name, why))
    rep.funnel.append((f"第一天红(前{p.prior_days}日不红,非次新)", len(passed)))
    log.info("日K精筛剩 %d 只，开始拉取5分钟K判定MA5", len(passed))

    why_daily = {r.code: why for r, why in passed}
    out = []
    for r, res in _parallel(lambda r: _check_minute(r, today, asof, p), [r for r, _ in passed], p.workers,
                            rep.errors):
        if res is None:
            continue
        if res.ok:
            out.append({
                "代码": r.code, "名称": r.name, "现价": r.price, "涨幅%": round(r.pct, 2),
                "MA5": round(res.ma5, 3), "MA5状态": "刚拐头上扬",
                "入选理由": f"今日首红；{why_daily[r.code]}；{res.reason}",
            })
        else:
            rep.rejects.append((r.code, r.name, res.reason))
    rep.funnel.append((f"{p.period}分钟MA5刚上扬(幅度≥{p.min_turn_pct}%)", len(out)))
    rep.candidates = pd.DataFrame(out, columns=["代码", "名称", "现价", "涨幅%", "MA5", "MA5状态", "入选理由"])
    if not rep.candidates.empty:
        rep.candidates = rep.candidates.sort_values("涨幅%", ascending=False).reset_index(drop=True)
    return rep
