#!/usr/bin/env python3
"""A 股尾盘候选选股脚本（仅输出候选，不下单）。

用法:
    python pick.py                 # 交易日 14:30 后运行
    python pick.py --force         # 忽略交易日/时间检查（调试用）
    python pick.py --asof 14:30    # 以 14:30 为截止判定已收盘的 10 分钟K（快照仍为当前行情，仅供调试）
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import warnings
from datetime import datetime, time
from pathlib import Path

import pandas as pd

os.environ.setdefault("TQDM_DISABLE", "1")  # akshare 部分接口每次调用都会刷进度条

from stock_picker import datasource as ds
from stock_picker.screener import Params, run

START, CLOSE = time(14, 30), time(15, 0)


def main() -> int:
    ap = argparse.ArgumentParser(description="A股尾盘「第一天红 + 10分钟MA5刚上扬」选股")
    ap.add_argument("--pct-min", type=float, default=0.0, help="涨幅下限%%（不含），默认 0")
    ap.add_argument("--pct-max", type=float, default=5.0, help="涨幅上限%%（含），默认 5")
    ap.add_argument("--top", type=int, default=100, help="只看区间内涨幅榜前 N 名，默认 100")
    ap.add_argument("--min-turn", type=float, default=0.05, help="MA5 拐头幅度下限%%，默认 0.05")
    ap.add_argument("--prior-days", type=int, default=2, help="今日红之前需连续不红的交易日数，默认 2")
    ap.add_argument("--turn-window", type=int, default=2, help="MA5 拐头允许出现在最近几根10分钟K内，默认 2")
    ap.add_argument("--new-stock-days", type=int, default=60, help="上市不足多少交易日视为次新，默认 60")
    ap.add_argument("--boards", default="main,cyb,kcb", help="板块: main 主板, cyb 创业板, kcb 科创板")
    ap.add_argument("--workers", type=int, default=4, help="并发拉取线程数，默认 4（过大易被限流）")
    ap.add_argument("--asof", help="HH:MM，只使用该时刻前已收盘的 10 分钟K（调试用）")
    ap.add_argument("--force", action="store_true", help="跳过交易日与运行时间检查")
    ap.add_argument("--no-csv", action="store_true", help="不导出 CSV，只打印到控制台")
    ap.add_argument("--out-dir", default="output", help="CSV 输出目录，默认 output/")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()

    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    for noisy in ("urllib3", "requests"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    warnings.filterwarnings("ignore")

    now = ds.now()
    today = now.date()
    if not ds.is_trade_day(today):
        if not a.force:
            print(f"{today} 不是交易日，不执行选股（--force 可强制运行）")
            return 0
        logging.warning("%s 不是交易日，--force 强制运行", today)
    if now.time() < START and not a.force:
        print(f"当前 {now:%H:%M} 早于 14:30，不执行选股（--force 可强制运行）")
        return 0

    if a.asof:
        asof = datetime.combine(today, datetime.strptime(a.asof, "%H:%M").time())
    else:
        asof = min(now, datetime.combine(today, CLOSE))
    if now.time() > CLOSE:
        logging.info("已收盘，使用收盘数据")

    p = Params(pct_min=a.pct_min, pct_max=a.pct_max, top_n=a.top, min_turn_pct=a.min_turn, prior_days=a.prior_days, turn_window=a.turn_window,
               new_stock_days=a.new_stock_days, boards=tuple(a.boards.split(",")), workers=a.workers)
    rep = run(p, today, asof)

    pd.set_option("display.unicode.east_asian_width", True)
    pd.set_option("display.width", 250)
    pd.set_option("display.max_colwidth", 120)
    print(f"\n===== 筛选漏斗（截止 {asof:%Y-%m-%d %H:%M} 已收盘的 {p.period} 分钟K） =====")
    for step, n in rep.funnel:
        print(f"  {step:<28}{n:>6}")
    if rep.errors:
        print(f"\n  ⚠ {len(rep.errors)} 只股票数据获取失败（已跳过），例如: {rep.errors[0][0]} {rep.errors[0][1]}")

    print(f"\n===== 候选清单（{len(rep.candidates)} 只）=====")
    if rep.candidates.empty:
        print("  无符合条件的候选")
    else:
        print(rep.candidates.to_string(index=False))
    if not rep.candidates.empty and not a.no_csv:
        out = Path(a.out_dir)
        out.mkdir(parents=True, exist_ok=True)
        f = out / f"candidates_{asof:%Y%m%d_%H%M}.csv"
        rep.candidates.to_csv(f, index=False, encoding="utf-8-sig")
        print(f"\n已导出: {f}")
    print("\n仅为行情筛选结果，不构成投资建议；免费数据源有延迟，请人工复核。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
