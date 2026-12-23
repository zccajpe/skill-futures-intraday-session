# examples/ 两套合成演示数据（synthetic）

这里的两个样例是**为了跑通流程而人工编造的极小数据**，不是行情、不是研究样本、不是任何真实账户的成交。
它们的作用只有一个：让 `diagnose.py` 和 `replay.py` 能在离线状态下被完整执行一遍、把字段和表头看清楚。

- 研究结论与全部研究数字只在 `data/` 与 `references/` 里，与这两个样例的演示输出**没有任何关系**；
- 不要把下面的演示净额当成研究结果或业绩，它们只是「程序跑通了」的读数。

## 0. 开箱即用的七条中文请求（`examples/requests/`）

想直接看「复制一句话就能跑」的用法，去 [`requests/README.md`](requests/README.md)：
七个小 JSON（01–07）按仓库 `README.md`「用中文直接问」的顺序排好，每条都带完整的中文问题、包内相对路径、
CLI 参数与固定预期读数；`examples/run_request.py` 会真正调用原版 CLI 并逐项核对：

```sh
SK="skill-futures-intraday-session-optimization"    # 在仓库根、或 ZIP 解压后技能文件夹的上一级；路径带空格保留引号
python3 -B "$SK/examples/run_request.py" 01        # 02 … 07 同理；all 跑完七条
```

`requests/` 里的预期值只属于本目录的合成演示与 `data/session_guide.csv` 的历史研究汇总，
不产生新的研究结论。

## 1. `diagnose_synthetic.csv`（交易记录诊断样例）

8 笔人工往返成交（`id` 1–8），覆盖 5 个时段标签：开盘（2 笔）、盘中（2 笔）、尾盘（2 笔）、夜开（1 笔）、夜续（1 笔）。

| 列 | 用途 |
|---|---|
| `id` | 唯一编号 |
| `product` / `contract` / `trading_date` | 品种、合约、合约交易日（`20260803`、`20260804` 均为真实日历日） |
| `entry_time` / `exit_time` | 入场/出场 `HH:MM`；RB 夜盘按「21:01–23:00 归其后交易日」的约定写 `20260804` + `21:xx` |
| `direction` / `lots` | 方向 `1` / `-1`，手数 |
| `gross` | 毛额（元），已按「方向 × 价差 × 乘数 × 手数」自洽取整（RB 步长 1、乘数 10；IF 步长 0.2、乘数 300） |
| `fee_open` / `fee_close` / `slippage` | 开仓费、平仓费、双边滑点（元），按 1bp（RB）/ 0.23bp+2.3bp（IF）、每边 1 步滑点的量级编造 |
| `exit_reason` | `stop` / `stop_gap_open` / `expiry`（以 `stop` 开头计为止损样本） |
| `sample` | 全部为 `synthetic`，标明这是合成演示 |

运行与预期读数（8 笔、2 个交易日）：

```bash
python3 -B "$SK/scripts/diagnose.py" --input "$SK/examples/diagnose_synthetic.csv" --outdir output/diag_case
```

```text
毛额 520.00、手续费 1566.00、滑点 760.00、净额 -1806.00；净额 > 0 的两笔 → 净胜率 0.25；
止损样本 3 笔；异常（未知时段）0 行；n = 8 < 30 且 days = 2 < 5 → 自动标「小样本」。
```

## 2. `replay_synthetic/`（固定模型回放样例）

IF2609.CFE，2026-08-03 与 2026-08-04 两个交易日，每个交易日 09:31–11:30 与 13:01–15:00 两段（各 120 根，共 480 根），
5 张行情/元数据表（`bars`、`dominant_prev`、`contract_meta`、`calendar_used`、`sessions`）每行都带 `origin=synthetic`；
`signals.csv` 只有 5 列（`trading_date,contract,signal_minute,direction,stop_distance`），**没有 `origin` 列**。

| 文件 | 内容 |
|---|---|
| `bars.csv` | 1 分钟 K，价格 = `4000.0 + 0.2 × k`（k 为整数步偏移）；开盘价取上一根收盘价，`high = max(open, close)`、`low = min(open, close)`；成交量为 `100 + 10 × (段内下标 mod 5)` 手。唯一样例外：`20260804 09:43` 的下影线人为放到 `3999.2`，用来让 `--strategy R0` 也能生成候选 |
| `dominant_prev.csv` | 两个交易日都用 IF2609.CFE（D 日交易用 D−1 日主力） |
| `contract_meta.csv` | 简化自拟的合约元数据：乘数 300、`trading_hours = 09:31-11:30,13:01-15:00`、`is_trading = 1`（保证金率 0.12 只是占位） |
| `calendar_used.csv` | 简化日历：`20260803 ← 20260731`、`20260804 ← 20260803` |
| `sessions.csv` | 4 段完整分钟（120/120，`missing_minutes = 0`） |
| `signals.csv` | 4 条外部信号，分别落在开盘、盘中、清淡窗（14:16–14:30）、尾盘 |

4 条信号与探测意图（演示用，不是策略）：

| 信号 | 方向 | 止损距离 | 落在哪个窗 | 为什么放在这里 |
|---|---|---|---|---|
| `20260803 09:40` | -1 | 2.0（10 步） | 09:31–09:45 = 开盘组 | 止损距离小 → `F` 规则（平今费−平昨费 ≥ 每手止损风险 25%）会禁开；同时在开盘组 → `W`/`K` 缩手、`D` 跳过 |
| `20260803 10:31` | 1 | 5.0（25 步） | 10:31–10:45 = 盘中 | 任何规则都不禁开，是各规则的共同基准笔 |
| `20260803 14:20` | -1 | 6.0（30 步） | 14:16–14:30 = 清淡桶且前 5 根量低 | 只触发 `Q`（清淡且低量禁开） |
| `20260804 14:47` | 1 | 4.0（20 步） | 14:46–15:00 = 尾盘 | 段尾到期出场（15:00 收盘） |

运行与预期读数：

```bash
python3 -B "$SK/scripts/replay.py" --input "$SK/examples/replay_synthetic" \
  --fees "$SK/data/fees_replay_research_12.csv" --calibration "$SK/data/calibration.json" \
  --products "$SK/data/products.csv" --clock "$SK/data/clock_profile.csv" \
  --signals "$SK/examples/replay_synthetic/signals.csv" --out output/replay_case --sample synthetic
```

| 规则 | 成交笔数 | 净额（元） | 说明 |
|---|---|---|---|
| 原版 | 4 | -5437.12 | 09:40 那笔以 5 手触发止损 |
| Q | 3 | -5253.57 | 少掉清淡窗那笔 |
| W | 4 | -2669.47 | 开盘组放宽到 15 步并缩到 3 手，止损未触发、改到期出场 |
| K | 4 | -3389.64 | 开盘组只缩到 3 手，止损仍触发 |
| F | 3 | -318.43 | 少掉小止损那笔 |
| ALL | 2 | -134.88 | Q 与 F 都生效 |
| D | 3 | -318.43 | 跳过开盘组 |

- 上表是**合成样例**的读数，只用来确认 7 个规则分支都跑到了；它不是研究结论，也不能与 `references/validation-summary.md` 的数字比较。
- 该样例也可以换输入方式：`--strategy B0`（59 条候选）或 `--strategy R0`（1 条候选）都能跑通；`--signals` 与 `--strategy` 必须二选一。
- 样例的费率用的是本 Skill 打包的**研究费率表**：样例命中的 IF 行是 H 历史重构口径、有效期 20260701–20261130；
  这张表（`data/fees_replay_research_12.csv`）逐行按 `evidence` 与有效期判断（`IF`/`IC`/`T` 为 H，`SC` 逐合约 H 与 S 都有，其余品种为 S）。
  它**不是现行费率、不是实时费率、不是账户费率**；换成真实日期前，请按 `references/input-prep.md` 自己填费率表。
