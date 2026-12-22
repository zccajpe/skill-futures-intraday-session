# 新数据输入准备（QuantStudio 已配置的 PandaData 三接口）

> 本文件只说明**如何为 `replay.py` 准备一份新的输入目录**。本 Skill 不附带任何原始行情、不联网取数；
> 取数发生在 QuantStudio 会话里（用已配置的 PandaData 与本地 Database），本 Skill 只消费准备好的 CSV。
> 接口名以 QuantStudio 已配置的三个为准：`get_future_dominant`、`get_future_detail`、`get_future_min`，
> 交易日历用本地 Database 里已缓存的 `get_trade_cal`。

## 1. 目标：5 张输入表 + 1 张信号表 + 1 份费率表

`replay.py --input DIR` 需要目录里至少有这 5 个文件（UTF-8 CSV，表头必须含下列列）：

| 文件 | 必需列 | 说明 |
|---|---|---|
| `bars.csv` | `product, trading_date, contract, natural_date, minute, datetime, open, high, low, close, volume` | 1 分钟 K；`minute` 为 `HHMMSS` 或 `HH:MM`；夜盘（分钟 ≥ 20:00）的 `natural_date` = **交易日历的前一交易日**（`calendar_used.prev_trading_date`）、`trading_date` 是归属交易日；可多含 `session, window, origin` |
| `dominant_prev.csv` | `product, trading_date, prev_trading_date, contract` | **D 日交易用 D−1 日的主力合约**（见 §3） |
| `contract_meta.csv` | `product, trading_date, contract, underlying_symbol, contract_multiplier, trading_hours, is_trading` | 来自 `get_future_detail`；乘数必须与 `data/products.csv` 一致；`trading_hours` 必须覆盖 `data/clock_profile.csv` 的时段窗（示例里另有 `symbol, margin_rate, origin` 等附加列，允许但非必需） |
| `calendar_used.csv` | `trading_date, prev_trading_date, is_trade` | 来自 `get_trade_cal`；`prev_trading_date < trading_date`；每交易日一行 |
| `sessions.csv` | `product, trading_date, contract, session, window, start, end, natural_date, expected_minutes, got_minutes, missing_minutes` | 逐段模板与实得根数；`missing_minutes` 必须为 0 |

信号表（`--signals FILE`，独立文件，可放输入目录里也可不放）：

| 列 | 必填 | 说明 |
|---|---|---|
| `trading_date` | 是 | 8 位真实日期 |
| `contract` | 是 | 必须等于该交易日 D−1 日主力（`dominant_prev`） |
| `signal_minute` | 是 | `HH:MM`，必须落在该合约当日某个连续段内 |
| `direction` | 是 | `1`（多）或 `-1`（空） |
| `stop_distance` | 是 | 价格距离，必须 > 0 且是观察步长的整数倍 |
| `max_lots` | 否 | ≥1 整数，给出则手数不超过它（`b0_lots = min(10, floor(3000/(止损步数×步长×乘数)), max_lots)`） |

费率表（`--fees FILE`）：`contract,effective_from,effective_to,open,close_today,close_yesterday,source,evidence`；
`open/close_*` 写成 `0.23bp` 或 `3yuan`；`evidence ∈ {H, S, C}`，`S` 需 `--allow-scenario`。
**新日期的费率必须自己按交易所/期货公司当前公示填**，不能沿用本 Skill 打包的研究费率：
`fees_replay_research_12.csv` 是研究历史表，有效期只到 20261130（其中 `IF`/`IC`/`T` 行是 H，`SC` 逐合约 H 与 S 都有，其余品种行是 S）；
另有 IF/IC 的 S 级情景假设示例 `fees_replay_scenario_if_ic.csv`，有效期到 20261218（需 `--allow-scenario`，不是历史、不是现行）。
**证据级别与有效期都按行判断**（`evidence` + `effective_from`/`effective_to`），不要按品种或日期区间整体假设。
费率行须显式写 `basis`（`historical` 或 `current_reference`）、`evidence`（H / R，混用拒算）、`source`、`effective_from` 与 `effective_to`；
现行费率持续有效时把 `effective_to` 填成本次实际核实截至日，之后另核；模板 `TBDbp` 行只保留已填写的行。
只想拿假设费率试算（不落盘为历史/现行），用 `cost.py` / `budget_check.py` 的 `--scenario 开,平今,平昨`（标 scenario/S），不要用 `--allin`。

## 2. 取数优先级：缓存优先，缺口才补

1. **先扫 QuantStudio 本地 Database 缓存**：按官方 method + 参数（品种、合约、交易日、1 分钟频率）查已有批次；
   同一分钟跨批**完全相同**的行才可合并；`params.frequency` 必须是 `1m` 且 `params.symbol` 等于目标合约。
2. **缺口**再经同一原生配置、同三官方接口小批补取：单窗 ≤ 20 根，遇截断自动切半；
   每窗落库后再按 `batchID` 汇总，校验整日根数。
3. **仅缓存模式**（如果 QuantStudio 提供 `--cache-only`）：任何缺口直接拒绝，不补取。
4. 每一行的 `origin` 标 `cache` 或 `fetch`，`batch_id` 记来源；`manifest.json` 记调用计数与各文件 sha256。
5. 交易日历只用本地 Database 已有的 `get_trade_cal` 批次，标来源与 `calendar_batch`。

## 3. 关键口径：D 日交易用 D−1 日的主力

- 对每个交易日 D，取**前一交易日** D−1 的主力合约作为 D 的 `contract`（`dominant_prev.contract`），
  并记 `dominant_date = prev_trading_date`。首日的前一交易日要单独查（可能不在样本区间内）。
- 换月发生在相邻交易日主力不同时，逐日换合约、按合约各自价格回放，**不做价差调整**（与课题口径一致）。
- 合约元数据（`get_future_detail`）按（合约, 交易日）取；乘数、`trading_hours`、`is_trading` 必须来自接口，**不能手填**。
  `get_future_detail` 没有手续费/平今费率字段，费用必须另建费率表。

## 4. 时段与分钟口径（与 `data/clock_profile.csv` 对齐）

- 1 分钟 K 的 `minute` 按**区间结束时刻**打标：09:30–09:35 的 5 根是 `09:31`–`09:35`；夜盘 `datetime` 是前一交易日 21:01 起，`trading_date` 是归属交易日。
- **夜盘的 `natural_date` 用交易日历的前一交易日**（不是「前一自然日」）：周五夜盘归下周一交易日，其 `natural_date` 是周五（上一交易日）；
  遇节假日（如长假前夜盘）以 `calendar_used.prev_trading_date` 为准，并按 `sessions.csv` 实际会话逐段核对（夜盘是否开、开到几点）。
- 日盘时段窗按 `clock_profile.csv` 的 15 分钟窗（如 IF/IC/T 09:31 起、商品 09:01 起；午休后 13:01 / 13:31 为复盘）；
  夜盘只覆盖 21:01–23:00 的 8 个窗，**23:00 之后无标签、回放明确拒绝**。
- 完整日根数参考：IF/IC 日盘 240 根；RB 日盘 225 + 夜盘 120 = 345 根。根数不足或缺窗即拒绝。
- **23:00 之后**的分钟：时段表只覆盖到 23:00（夜盘 8 个 15 分钟窗），超出即明确拒绝（`超出 23:00 时段表覆盖`）；不要为 23:00 后补标签。
- 价格必须落在 `data/products.csv` 的**观察步长**（研究用步长，**不是官方 tick**）整数倍上；OHLC 自洽（low ≤ open/close ≤ high，量 ≥ 0）。
- 交易日与自然日归属：夜盘 `natural_date` = `calendar_used.prev_trading_date`（交易日历的前一交易日），不是自然日减一；节假日按会话实际核对。

## 5. 禁止伪造缺项（硬规则）

| 缺什么 | 必须怎么做 |
|---|---|
| 缺某分钟 | 不补 0、不插值、不前值填充；`sessions.csv` 记 `missing_minutes > 0` → 该日该合约**不进入回放** |
| 缺主力映射 | 拒绝该（品种, 交易日），不猜合约、不用当前主力回填历史 |
| 缺合约元数据 | 拒绝，不手填乘数或时段 |
| 缺交易日历 | 拒绝，不用自然日近似交易日 |
| 缺费率 / 费率过期 / 费率冲突 | 拒绝，不沿用旧费率、不用「最接近的一条」 |
| 缺信号 | 不做回放；只做诊断 / 成本 / 预算 |
| 缺前一日数据算前 5 根 | 该信号拒收「前 5 根不足」，不缩短回看窗口 |
| 数据与元数据矛盾（乘数、时段、品种、合约） | 直接拒算并报出具体行号/合约 |

## 6. 最小检查清单（准备完输入后自己先跑一遍）

```bash
# 在工作区根目录执行；SK 指向本 Skill 目录（解压/克隆后即包目录名，安装或草稿按实际位置调整）
SK=skill-futures-intraday-session-optimization

# 1) 指南/成本/预算不依赖输入目录，可先独立试算
python3 -B $SK/scripts/budget_check.py --contract IF2612.CFE --date 20261021 --direction short \
  --signal-close 4100 --stop-steps 30 --budget 3000 \
  --rates $SK/data/fees_cost_historical_if_ic.csv --basis historical

# 2) 回放（把 DIR 换成你准备好的输入目录，F 换成新日期对应的费率表）
python3 -B $SK/scripts/replay.py --input DIR \
  --fees F --calibration $SK/data/calibration.json \
  --products $SK/data/products.csv --clock $SK/data/clock_profile.csv \
  --signals DIR/signals.csv --out output/<新任务>/replay --sample user

# 3) 看拒绝原因（先看 rejected.csv 再看净额；有拒收先修输入）
head -20 output/<新任务>/replay/rejected.csv
```

- 输入目录的最小可用范例见 `examples/replay_synthetic/`（**全人工合成**：IF2609.CFE、20260803–20260804 两个交易日、5 张表 + `signals.csv`，
  每行 `origin=synthetic`，只用于跑通流程与核对表头，不是行情、不是研究样本；说明见 `examples/README.md`）。
  各表字段以该范例的表头为准（`bars.csv` 含 `session, window, origin`；`contract_meta.csv` 含 `symbol, underlying_symbol, margin_rate, origin`；
  `calendar_used.csv` 含 `origin`；`sessions.csv` 含 `origin`），自建输入缺必需列会被拒算并报出行号。
- 新日期的**费率**与**校准**（`data/calibration.json` 截至 20251231）都是研究期产物；换到 2027 年或别的品种，校准也要用新数据重做，
  本 Skill 不提供自动校准。

## 7. 常见拒绝信息与含义

| 报错（节选） | 含义 | 处理 |
|---|---|---|
| `无生效费率：IF2612.CFE 20261021（缺项或超期，不沿用现行）` | 费率表没覆盖该合约该日 | 补费率行，或换正确日期的表 |
| `S 级（情景）费率需 --allow-scenario` | 费率证据是情景假设 | 确认情景合理后加 `--allow-scenario` |
| `费率表冲突：… 命中 2 行` | 同合约同日命中多条费率 | 修表（合并区间或删重叠） |
| `合约表第 N 行乘数 X 与乘数步长表 Y 不符` | 元数据与 `data/products.csv` 不一致 | 核对 `get_future_detail` 返回 |
| `合约表第 N 行交易时段未覆盖时段表窗` | `trading_hours` 与 `clock_profile` 窗不匹配 | 核对合约实际时段，或确认是否新品种需新时段表 |
| `缺 sessions.csv` / `缺 bars.csv` | 输入目录不完整 | 补齐 5 张表 |
| `信号…不在该合约当日的交易段内（分钟缺失）` | 信号分钟不在段内 | 检查信号分钟与时段 |
| `非该交易日前一交易日主力：应为 X` | 信号用了错合约 | 用 D−1 日主力 |
| `窗口标签缺失：IF 09:31` | 时段表缺窗 | 检查 `clock_profile` 与交易日 |
