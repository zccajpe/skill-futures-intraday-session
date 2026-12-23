# 随包请求 01–07（可直接复制到 QuantStudio）

七条「开箱即用」请求，顺序和仓库 `README.md` 的「用中文直接问」一致。每条都：

- 是一句**完整的中文问题**，直接粘到 QuantStudio 里就能问，**不需要你上传附件**（它点名用技能包自带的文件）；
- 只用包内的合成样例与内置数据，不用行情库、不用本机私有文件，也没有 `history_npz` 这类外部依赖；
- 有一组**固定预期读数**，由 [`../run_request.py`](../run_request.py) 真正调用原版 CLI 逐项核对。

> 这里的预期值只属于包内的**合成演示**（`examples/diagnose_synthetic.csv`、`examples/replay_synthetic/`）与
> `data/session_guide.csv` 的历史研究汇总；合成样例的净额、止损率**不是研究结论**。

## 怎么跑

```sh
SK="skill-futures-intraday-session-optimization"   # 在仓库根、或 ZIP 解压后技能文件夹的上一级；路径带空格也保留引号

python3 -B "$SK/examples/run_request.py" 01        # 02 … 07 同理
python3 -B "$SK/examples/run_request.py" all       # 七条一起跑（缺任何一条都会失败，不会缩成 6/6）
```

`run_request.py` 只调用包里 5 个固定脚本（`session_guide.py` / `cost.py` / `budget_check.py` / `diagnose.py` / `replay.py`），
输出写进临时目录，包内文件只读；输入只接受包内相对路径，输出只允许落在临时目录。
实测键与 `expect` 键**双向核对**：预期缺项、或出现没写进 `expect` 的固定指标，都判不通过；
缺输入、编号未知、预期为空或预期不符都会非零退出。

## 目录

| 请求文件（本条请求的输入） | 对应问题 |
|---|---|
| [`01_if_open_vs_mid.json`](01_if_open_vs_mid.json) | IF 日开盘 vs 盘中：B0 笔数与止损率 |
| [`02_rb_thin_windows.json`](02_rb_thin_windows.json) | RB 日盘与夜盘的清淡窗和低量阈值 |
| [`03_ic_no_night.json`](03_ic_no_night.json) | IC 夜开 / 夜续：无夜盘记「不适用」 |
| [`04_if_cost_breakeven.json`](04_if_cost_breakeven.json) | IF2612.CFE 做空 4100 的保本跳与全成本（情景 S） |
| [`05_if_budget_two_tiers.json`](05_if_budget_two_tiers.json) | 2 手 / 预算 3000 / 止损 30 步：原距与放宽 1.5 倍 |
| [`06_diagnose_synthetic.json`](06_diagnose_synthetic.json) | 合成成交表按入场时段的止损率、费占正毛利与净额 |
| [`07_replay_seven_rules.json`](07_replay_seven_rules.json) | 合成回放 20260803–20260804：4 条信号对照七规则 |

每个 JSON 的字段：`id`、`title`、`question`（可复制的完整中文请求）、`inputs`（**额外**输入文件，包内相对路径）、
`runs`（脚本入口与 CLI 参数，路径都相对技能包根 —— **参数就是这条请求的输入，已写在 `runs.args` 里**）、
`expect`（固定预期值 + 单位 + 说明）、`boundary`（适用边界）。
04 / 05 的 `inputs` 为空：合约、交易日、方向、价格、手数、乘数、步长、滑点、`--scenario` 等参数全部在 `runs.args`，
不需要任何额外文件；05 可以**单独**执行，不依赖 04。

---

## 01 · IF 日开盘 vs 日盘中：B0 笔数与止损率

**请求文件（本条输入）**：[`01_if_open_vs_mid.json`](01_if_open_vs_mid.json)

**可复制的问题**

> （随包请求 01）请只用本技能包里已经带好的文件回答，我不再上传任何附件：查 data/session_guide.csv（可用 scripts/session_guide.py），把 IF（沪深300股指）「开盘」和「盘中」两个时段的原版 B0 入场笔数、止损笔数和止损率列出来，并写清样本批次与日期区间、样本量标记；最后说明能不能据此下「开盘更容易止损」的结论。

**额外输入（`inputs`）**：`data/session_guide.csv`

**本条的运行命令**

```sh
python3 -B "$SK/examples/run_request.py" 01

# 它实际调用的原 CLI（= JSON 里的 runs.args）
python3 -B "$SK/scripts/session_guide.py" --product IF --group 开盘 --json
python3 -B "$SK/scripts/session_guide.py" --product IF --group 盘中 --json
```

**验收结果**：开盘 24 笔（16 笔止损 → 止损率 66.67%，23 个交易日，标「小样本」）；盘中 962 笔（443 笔止损 → 止损率 46.05%，73 个交易日）；
样本批次 recheck，日期 20260701–20261020（已看过的旧样本，不是独立样本外）。
**边界**：24 笔是小样本、且未做品种×方向×波动档匹配，不能据此下「开盘更容易止损」。

## 02 · RB 日盘与夜盘的清淡窗和低量阈值

**请求文件（本条输入）**：[`02_rb_thin_windows.json`](02_rb_thin_windows.json)

**可复制的问题**

> （随包请求 02）请只用本技能包里的文件回答，我不再上传附件：RB（螺纹钢）日盘和夜盘各有哪些 15 分钟清淡窗？「信号前 5 根成交量和」的低量阈值分别是多少手、清淡窗校准用了多少个交易日、多少个桶？另外请说明：清淡加上低量，能不能直接当成「这个时段不要开仓」的硬规则？

**额外输入（`inputs`）**：`data/session_guide.csv`、`data/calibration.json`（校准截至 20251231）

**本条的运行命令**

```sh
python3 -B "$SK/examples/run_request.py" 02

# 原 CLI
python3 -B "$SK/scripts/session_guide.py" --product RB --group 开盘 --json
python3 -B "$SK/scripts/session_guide.py" --product RB --group 夜开 --json
```

**验收结果**：日盘清淡窗 `09:46-10:00;11:01-11:15;09:31-09:45`（3/15 桶，校准 43 个交易日），低量阈值 < 9654.0 手；
夜盘清淡窗 `22:31-22:45;22:16-22:30`（2/8 桶，校准 59 个交易日），低量阈值 < 7769.0 手。
清淡窗属于整个日盘/夜盘，不是某个分组专属。
**边界**：不能推「禁开」——低量事件内部清淡桶与非清淡桶的假突破率差三段为 +0.67 / −0.81 / −0.47 个百分点（区间全跨 0、方向相反），
禁开的净额改善还能被「等手数随机少做」解释。

## 03 · IC 夜开 / 夜续：无夜盘

**请求文件（本条输入）**：[`03_ic_no_night.json`](03_ic_no_night.json)

**可复制的问题**

> （随包请求 03）请只用本技能包里的文件回答，我不再上传附件：IC（中证500股指）的「夜开」和「夜续」两个时段，能不能给出止损率、假突破率或费用数字？如果不能，请直接写出原因，并且不要用 0% 或任何补出来的数字代替。

**额外输入（`inputs`）**：`data/session_guide.csv`

**本条的运行命令**

```sh
python3 -B "$SK/examples/run_request.py" 03

# 原 CLI（与 JSON 里 4 条 runs 一一对应）
python3 -B "$SK/scripts/session_guide.py" --product IC --group 夜开 --json
python3 -B "$SK/scripts/session_guide.py" --product IC --group 夜续 --json
python3 -B "$SK/scripts/session_guide.py" --product IC --group 夜开
python3 -B "$SK/scripts/session_guide.py" --product IC --group 夜续
```

**验收结果**：夜开、夜续都记「不适用」，原因「该品种无夜盘（时段表与诊断模板均无 21:01 后窗口）」；
`b0_n` 与止损率字段都是**空字符串**，不是 0，也不是 0%；标准输出写明「不给出任何止损/假突破/费用数字」。
**边界**：IC / IF / T 没有夜盘；「无样本（不适用）」和「样本内无成交（B0 0 笔）」是两回事，后者见 IC 日开盘。

## 04 · IF2612.CFE 做空 4100 的保本跳与全成本（情景假设 S）

**请求文件（本条输入）**：[`04_if_cost_breakeven.json`](04_if_cost_breakeven.json)

**可复制的问题**

> （随包请求 04）请用本技能包里的 scripts/cost.py 算一笔股指日内平今的平仓成本与保本跳，费率走假设报价（不是账户费率、不是现行费率）：合约 IF2612.CFE，交易日 20261021，做空 1 手，入场价 4100，乘数 300，最小变动 0.2，每边滑点 1 跳，平今，假设开仓 0.23bp、平今 2.3bp、平昨 0.23bp。请给出保本需要几跳、首个盈利跳、对应价格与该价的全成本（元），并写明这是情景假设 S。

**额外输入（`inputs`）**：无 —— 参数已全部写在 JSON 的 `runs.args` 里（合约、交易日、方向、价格、手数、乘数、步长、`--slip-ticks`、`--scenario`），费率走 `--scenario`，不读费率表

**本条的运行命令**

```sh
python3 -B "$SK/examples/run_request.py" 04

# 原 CLI（= JSON 里的 runs.args；参数自带，不需要额外输入文件）
python3 -B "$SK/scripts/cost.py" --contract IF2612.CFE --date 20261021 --direction short \
  --price 4100 --lots 1 --multiplier 300 --tick 0.2 --slip-ticks 1 \
  --scenario 0.23bp,2.3bp,0.23bp
```

**验收结果**：保本 **8 跳**（保本价 4098.4 **点**，少 1 跳仍净亏），首次盈利也是 8 跳（首次盈利价 4098.4 点）；
开仓费 28.29 **元**、平今费 282.7896 **元**、双边滑点 120.0 **元**、该价全成本 431.0796 **元**、毛额 480.0 **元**、净额 48.9204 **元**；
口径 `basis=scenario`、`evidence=S`、`close_kind=today`。
**边界**：这是假设费率的算术结果，不是现行费率、不是账户费率，也不是任何一笔实际成交；价格是股指点数，只有费用/滑点/净额才是元。

## 05 · IF2612.CFE 做空 4100：2 手 / 预算 3000 / 止损 30 步的两档试算（情景假设 S）

**请求文件（本条输入）**：[`05_if_budget_two_tiers.json`](05_if_budget_two_tiers.json)

**可复制的问题**

> （随包请求 05）请用本技能包里的 scripts/budget_check.py 做一次全成本预算试算，费率走假设报价（不是账户费率、不是现行费率）：合约 IF2612.CFE，交易日 20261021，做空，信号根收盘价 4100，乘数 300，观察步长 0.2，每边滑点 1 步，平今，假设开仓 0.23bp、平今 2.3bp、平昨 0.23bp。计划 2 手、全成本预算 3000 元、止损 30 步：请分别给出「原距（30 步）」和「放宽 1.5 倍整步（45 步）」两档的每手全成本与预算内最多手数、计划手数，并说明 0 手是预算不够、不是规则禁开。

**额外输入（`inputs`）**：无 —— 参数已全部写在 JSON 的 `runs.args` 里（合约、交易日、方向、信号价、止损步数、手数、预算、`--multiplier 300`、`--step 0.2`、`--slip-steps 1`、`--close today`、`--widen-mult 1.5`、`--scenario`、`--json`）；
**本条可以完全独立执行**：不给 `--multiplier` / `--step` 时会去读 `data/products.csv`，这里两个都显式给了，所以只复制本条 JSON、`run_request.py` 和 5 个脚本就能跑

**本条的运行命令**

```sh
python3 -B "$SK/examples/run_request.py" 05

# 原 CLI（= JSON 里的 runs.args）
python3 -B "$SK/scripts/budget_check.py" --contract IF2612.CFE --date 20261021 --direction short \
  --signal-close 4100 --stop-steps 30 --lots 2 --budget 3000 \
  --multiplier 300 --step 0.2 --slip-steps 1 --close today --widen-mult 1.5 \
  --scenario 0.23bp,2.3bp,0.23bp --json
```

**验收结果**：原距 30 步（估计止损价 4106.0 **点**）→ 每手全成本 2231.60 **元**（止损风险 1800.00 + 滑点 120.00 + 开仓 28.29 + 平今 283.31），
预算内最多 1 手、计划 1 手（请求 2 手 → 超限）；放宽 45 步（估计止损价 4109.0 **点**）→ 每手 3131.81 **元**，预算内最多 0 手、计划 0 手，
提示「0 手：每手全成本 3131.81 元 > 预算 3000.0 元（计划 0 手，不是规则禁开）」。
**边界**：止损价用信号根收盘价估计（回放里实际用次根开盘成交价），且不改动 `replay.py` 的冻结口径；0 手不代表该笔不该做。

## 06 · 合成成交表按入场时段诊断

**请求文件（本条输入）**：[`06_diagnose_synthetic.json`](06_diagnose_synthetic.json)

**可复制的问题**

> （随包请求 06）请用本技能包里自带的合成演示成交表 examples/diagnose_synthetic.csv（8 笔、sample=synthetic，不是研究样本、也不是我的真实成交），用 scripts/diagnose.py 按「入场时段」列出每个时段的笔数、止损笔数与止损率、手续费 ÷ 正毛利、净额（元），再给 8 笔的合计；手续费 ÷ 正毛利在没有正毛利（分母为 0）时请留空，不要写 0。

**额外输入（`inputs`）**：`examples/diagnose_synthetic.csv`

**本条的运行命令**

```sh
python3 -B "$SK/examples/run_request.py" 06

# 原 CLI
python3 -B "$SK/scripts/diagnose.py" --input "$SK/examples/diagnose_synthetic.csv" --outdir output/diag_case
```

**验收结果**（入场时段，各时段合计行；止损率是**比率 0–1**，手续费 ÷ 正毛利是**倍**，净额与正毛利是**元**）

| 入场时段 | 笔数 | 止损笔数 | 止损率（比率 0–1） | 正毛利（元） | 手续费 ÷ 正毛利（倍） | 净额（元） |
|---|---|---|---|---|---|---|
| 开盘 | 2 | 0 | 0.0 | 450.0 | 0.7147 | -51.6 |
| 盘中 | 2 | 0 | 0.0 | 360.0 | 2.53 | -910.8 |
| 尾盘 | 2 | 2 | 1.0 | 0.0 | （空：正毛利为 0） | -735.6 |
| 夜开 | 1 | 1 | 1.0 | 0.0 | （空：正毛利为 0） | -172.0 |
| 夜续 | 1 | 0 | 0.0 | 90.0 | 0.0667 | 64.0 |
| **合计** | **8** | **3** | **0.375（= 37.5%）** | **900.0** | **1.74** | **-1806.0** |

合计还标「小样本」（8 笔 / 2 个交易日），异常行 0。
**边界**：这是合成演示（`sample=synthetic`），净额与止损率不是研究结论；止损率＝该时段止损笔数 ÷ 该时段笔数
（分母是该时段笔数，所以盘中/夜续的 0.0 是真的 0；手续费 ÷ 正毛利的分母是正毛利，尾盘与夜开为 0 时留空、不写 0）。

## 07 · 合成回放 20260803–20260804：4 条信号对照七规则

**请求文件（本条输入）**：[`07_replay_seven_rules.json`](07_replay_seven_rules.json)

**可复制的问题**

> （随包请求 07）请用本技能包里自带的合成回放输入 examples/replay_synthetic/（合约 IF2609.CFE，交易日 20260803、20260804，6 张表：bars.csv、dominant_prev.csv、contract_meta.csv、calendar_used.csv、sessions.csv 和 signals.csv；全人工合成——其中 5 张行情/元数据表带 origin=synthetic，signals.csv 是 5 列合成信号、没有 origin 列），配合包里的 data/fees_replay_research_12.csv、data/calibration.json、data/products.csv、data/clock_profile.csv，用 scripts/replay.py 把这 4 条信号按原版 / Q / W / K / F / ALL / D 七个规则各跑一遍，给出每个规则的成交数、净额（元）、胜率和手续费 ÷ 正毛利（分母为 0 就留空，不要写 0）；并说明这些读数只是合成演示，不能和历史研究结论混在一起。

**额外输入（`inputs`）**：`examples/replay_synthetic/` 的 6 张表（`bars.csv`、`dominant_prev.csv`、`contract_meta.csv`、`calendar_used.csv`、`sessions.csv`、`signals.csv`；
其中 5 张行情/元数据表带 `origin=synthetic`，`signals.csv` 没有 `origin` 列）
＋ `data/fees_replay_research_12.csv`、`data/calibration.json`、`data/products.csv`、`data/clock_profile.csv`

**本条的运行命令**

```sh
python3 -B "$SK/examples/run_request.py" 07

# 原 CLI
python3 -B "$SK/scripts/replay.py" --input "$SK/examples/replay_synthetic" \
  --fees "$SK/data/fees_replay_research_12.csv" --calibration "$SK/data/calibration.json" \
  --products "$SK/data/products.csv" --clock "$SK/data/clock_profile.csv" \
  --signals "$SK/examples/replay_synthetic/signals.csv" --out output/replay_case --sample synthetic
```

**验收结果**：4 条信号全部接收、0 条拒收，`sample=synthetic`（胜率是**比率 0–1**，手续费 ÷ 正毛利是**倍**，净额是**元**）

| 规则 | 成交数 | 净额（元） | 胜率（比率 0–1） | 胜率（%） | 手续费 ÷ 正毛利（倍） |
|---|---|---|---|---|---|
| 原版 | 4 | -5437.12 | 0.25 | 25.00% | 1.6873 |
| Q | 3 | -5253.57 | 0.3333 | 33.33% | 1.7523 |
| W | 4 | -2669.47 | 0.25 | 25.00% | 1.3497 |
| K | 4 | -3389.64 | 0.25 | 25.00% | 1.3498 |
| F | 3 | -318.43 | 0.3333 | 33.33% | 0.8436 |
| ALL | 2 | -134.88 | 0.5 | 50.00% | 0.7788 |
| D | 3 | -318.43 | 0.3333 | 33.33% | 0.8436 |

**边界**：全部读数来自 20260803–20260804 的人工合成演示（480 根 1 分钟 K、4 条信号），只用来确认 7 个规则分支都跑到了；
不是行情、不是研究结论，不能和 `references/validation-summary.md` 的历史数字比较。
