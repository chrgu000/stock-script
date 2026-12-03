# A股尾盘选股脚本

每个交易日 14:30 后，从涨幅榜中筛出「第一天红 + 10 分钟 MA5 刚拐头向上」的候选股，只输出候选清单，不下单。

详细规则见 [股票候选选股脚本需求说明书.md](股票候选选股脚本需求说明书.md)（「已确认口径」一节）。

## 筛选流程

1. 实时快照：沪深主板 + 创业板 + 科创板，剔除 ST、停牌、一字板
2. 涨幅在 (0%, 5%] 内，按涨幅降序取前 100 名
3. 今日红（涨幅 > 0 且阳线），前 2 个交易日都不红，非次新股（上市不足 60 个交易日）
4. 5 分钟 K 合成 10 分钟 K（只用已收盘的），MA5 在最近 2 根内拐头向上、拐头幅度 ≥ 0.05%、拐头后持续上行，且现价站上 MA5

数据来自 AKShare（免费、免 token）：东方财富为主源，被限流或失败时自动切换到新浪 / 腾讯。

## 使用

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python pick.py              # 交易日 14:30 后运行
.venv/bin/python pick.py --help       # 查看可调参数（--top、--min-turn、--pct-max 等）
.venv/bin/python -m pytest tests      # 单元测试
```

结果打印到控制台，并导出 `output/candidates_YYYYMMDD_HHMM.csv`；加 `--no-csv` 则只打印不导出。

> 仅为行情筛选结果，不构成投资建议；免费数据源有延迟，请人工复核。
