# 期货日内分时段交易优化

[下载 v1.0.0 技能包](https://github.com/zccajpe/skill-futures-intraday-session/releases/download/v1.0.0/skill-futures-intraday-session-optimization-v1.0.0.zip) · [安装步骤](#install)

装好之后，你可以直接这样问：

> IF 开盘时段的规律是什么？止损率高不高？

**v1.0.0**（2026-12-22）· 技能名 `futures-intraday-session-optimization`，包版本写在技能声明的 `metadata.version`。
只用 Python 3 标准库，不联网、不下单、不连接交易接口、不读取账户。所有数字是**历史研究口径**，不是实时费率、不是实时规则，不构成投资建议，也不承诺盈利。

## 它做什么

把课题《期货日内分时段交易优化》已经做过区间估计、也写明了边界的三条发现做成离线工具：

- **开盘时段价格路径偏离大，但按品种×方向×波动档匹配后，止损率并不更高**；开盘入场的真实约束是「计划成本容易超预算」，
  所以本技能用全成本算整手。
- **清淡时段不能硬性禁开**：「清淡且低量」禁开的改善可以被「等手数随机少做」解释，12 月样本外的主检验区间跨 0 ——
  时段只能当提示，不是硬开关。
- **当日平仓的平今费率对 IF/IC 影响大**，但只在 IF/IC 与给定费用口径下成立，不外推到别的品种或别的费率。

研究样本：dev 20260105–20260630、recheck 20260701–20261020、new 20261021–20261130、12 月样本外 20261201–20261218，
**都已不是独立样本外**；区间跨 0 只判「证据不足」，不等于相等。

## 三种输入，决定能走到哪一步

| 你手上有什么 | 能做什么 | 入口 |
|---|---|---|
| 什么都没有，只想问规律 | 查 12 品种 × 日开/盘中/尾盘/夜开/夜续的止损率、假突破率、费用、清淡窗；做成本/保本与预算试算 | `session_guide.py` / `cost.py` / `budget_check.py` |
| 一份交易记录（成交、费用、滑点） | 按入场与出场分别打时段标签，看笔数、净额、净胜率、费/正毛利、止损样本、日回撤、月份稳定性 | `diagnose.py` |
| 完整候选信号 + 一分钟行情面板 + 费率表 | 按固定退出模型回放，对照 7 个规则（原版 / Q / W / K / F / ALL / D） | `replay.py` |

只有第三种能回放；**缺原始信号就只能停在诊断、成本、预算层面，推不出回放结果**。

回放的是**固定退出模型**，不复现用户自定义策略：信号根**下一根开盘**入场（入场根成交量为 0 → 该信号跳过，不成交也不占仓），
止损触发按低/高点或跳空开盘价成交，到期根 = 段尾与第 15 根的较早者；**只有到期根**成交量为 0 时才顺延到段内下一有量根开盘，
段内再没有有量根就记 `unfillable` 并阻断本段其后信号。用户自己的止盈、移动止损、加仓、隔夜都不在模型里。

## 支持品种

12 个品种 × 5 个时段（开盘 / 盘中 / 尾盘 / 夜开 / 夜续）：

`RB` 螺纹钢、`I` 铁矿石、`M` 豆粕、`P` 棕榈油、`TA` PTA、`CU` 铜、`AU` 黄金、`RU` 橡胶、`SC` 原油、
`IC` 中证500股指、`IF` 沪深300股指、`T` 10年期国债。

`IC` / `IF` / `T` 没有夜盘，夜开与夜续标「不适用」；`IC` 日开盘样本内无成交（不给胜率与费用占比）。

## 目录

```text
skill-futures-intraday-session-optimization/   ← Release 附件 ZIP 解压后就是这一层
├── SKILL.md                  技能声明与调用说明（入口）
├── scripts/                  5 个只读脚本，纯标准库
│   ├── session_guide.py      12 品种 × 5 时段中文指南查询
│   ├── cost.py               费用 / 保本整跳 / 给定退出价净额
│   ├── budget_check.py       用户全成本预算的整手试算
│   ├── diagnose.py           交易记录分时段诊断
│   └── replay.py             固定退出模型的 7 规则对照回放
├── data/                     8 个文件：研究汇总数据 + 4 张费率表（不是原始行情、不是现行费率）
├── references/               12 品种指南、规则与边界、验证摘要、新数据输入准备
└── examples/                 两套全人工合成的最小演示 + 说明（examples/README.md）
```

仓库里另有 `README.md`、`CHANGELOG.md`、`tests/smoke.py`（`tests/` 只在仓库里，不在 ZIP 附件内）。

<a id="install"></a>

## 安装（在 QuantStudio 工作区根执行）

以下命令都在 **QuantStudio 当前工作区的根目录** 执行，也就是能看到 `quantskills-drafts/` 的那一层。

1. 先下载 Release 附件 `skill-futures-intraday-session-optimization-v1.0.0.zip`，然后在工作区根执行：

   ```sh
   mkdir -p quantskills-drafts/skill
   test ! -e quantskills-drafts/skill/skill-futures-intraday-session-optimization \
     && unzip ~/Downloads/skill-futures-intraday-session-optimization-v1.0.0.zip -d quantskills-drafts/skill/
   ```

   ZIP 里只有一层 `skill-futures-intraday-session-optimization/`，解开后 `SKILL.md` 就在
   `quantskills-drafts/skill/skill-futures-intraday-session-optimization/SKILL.md`。
   **这个目录名不要改**：下一步的 `prepare` 就认这个路径；`test ! -e` 只是防止覆盖已经存在的同名目录。

2. 打开 **技能 → 创作**，把下面这句话粘进去，让它读取这个完整包、调用 `prepare` 并给出确认卡：

   > 请按原样导入当前工作区的 `quantskills-drafts/skill/skill-futures-intraday-session-optimization`。该目录已经是完整技能包，SKILL.md、scripts、data、references、examples 都齐全。直接用 `quantskills_asset_draft` 对这个目录执行 `prepare`，把确认卡给我看，我确认后你再生成。

3. 核对确认卡上的技能名 `futures-intraday-session-optimization`，确认无误后再让它生成。

QuantStudio 没有从 GitHub 自动拉取技能的一键导入：安装就是上面这两步 —— 先把完整包放到
`quantskills-drafts/skill/skill-futures-intraday-session-optimization/`，再在创作会话里确认生成。

## 用中文直接问

- 「IF 开盘时段的规律是什么？止损率高不高？」
- 「RB 的清淡窗是哪几个 15 分钟窗？低量阈值多少？」
- 「IC 夜盘能做吗？」
- 「假设开仓 0.23bp、平今 2.3bp，IF2612 空 4100 一手，保本要几跳？」（费率请按你当前公示的数值填）
- 「预算 3000 元，IF 空 4100、止损 30 步，原距和放宽 1.5 倍各能做几手？」
- 「这是我的成交记录（附 CSV），按入场时段看止损率、费用占比和净额。」
- 「我有 9 月的候选信号和一分钟行情（附文件），帮我按原版/Q/W/K/F/ALL/D 对照一下。」

## 从仓库根直接跑（克隆下来核对与自检，不是安装）

```sh
git clone --branch v1.0.0 --depth 1 https://github.com/zccajpe/skill-futures-intraday-session.git
cd skill-futures-intraday-session
SK=skill-futures-intraday-session-optimization
```

```sh
# 1) 查规律（不传策略也能问）
python3 -B $SK/scripts/session_guide.py --list
python3 -B $SK/scripts/session_guide.py --product IF --group 开盘

# 2) 一笔交易的成本与保本跳（示例用的是研究历史费率；换成你自己的费率表或 --scenario 假设报价）
python3 -B $SK/scripts/cost.py --contract IF2612.CFE --date 20261021 --direction short \
  --price 4100 --lots 1 --multiplier 300 --tick 0.2 \
  --rates $SK/data/fees_cost_historical_if_ic.csv --basis historical

# 3) 预算 3000 元能做几手（只试算，不改回放）
python3 -B $SK/scripts/budget_check.py --contract IF2612.CFE --date 20261021 --direction short \
  --signal-close 4100 --stop-steps 30 --lots 2 --budget 3000 \
  --rates $SK/data/fees_cost_historical_if_ic.csv --basis historical

# 4) 诊断合成样例（换成你自己的成交表也是同一条命令）
python3 -B $SK/scripts/diagnose.py --input $SK/examples/diagnose_synthetic.csv --outdir output/diag_case

# 5) 回放合成样例（换成你准备好的输入目录与费率表）
python3 -B $SK/scripts/replay.py --input $SK/examples/replay_synthetic \
  --fees $SK/data/fees_replay_research_12.csv --calibration $SK/data/calibration.json \
  --products $SK/data/products.csv --clock $SK/data/clock_profile.csv \
  --signals $SK/examples/replay_synthetic/signals.csv --out output/replay_case --sample synthetic

# 6) 自检（在临时目录里把上面几步跑一遍并核对读数）
python3 -B tests/smoke.py
```

输出默认写到当前目录的 `output/`，**不要把任何输出写进技能目录**。
`examples/` 的两套样例是全人工合成的演示数据，只用来跑通流程，演示净额不是研究结果
（详见 [`examples/README.md`](skill-futures-intraday-session-optimization/examples/README.md)）。

## 文档

- 12 品种 × 5 时段指南：[`references/session-guide.md`](skill-futures-intraday-session-optimization/references/session-guide.md)
- 规则、预算与边界：[`references/rules-and-boundaries.md`](skill-futures-intraday-session-optimization/references/rules-and-boundaries.md)
- 验证摘要（12 月样本外 + 历史示例）：[`references/validation-summary.md`](skill-futures-intraday-session-optimization/references/validation-summary.md)
- 新数据输入准备：[`references/input-prep.md`](skill-futures-intraday-session-optimization/references/input-prep.md)
- 技能声明（调用入口）：[`SKILL.md`](skill-futures-intraday-session-optimization/SKILL.md)
- 合成样例说明：[`examples/README.md`](skill-futures-intraday-session-optimization/examples/README.md)
- 变更记录：[`CHANGELOG.md`](CHANGELOG.md)

## 口径与已知限制

- **费用口径**：`data/` 里有 4 张费率表，按证据级别分开存放、分别解析，无费率就报缺项、绝不默认沿用旧费率。
  - `fees_cost_historical_if_ic.csv`：cost.py / budget_check.py 用的历史重构 **H** 口径（IF/IC，20260701–20261130）；
  - `fees_replay_research_12.csv`：replay 研究费率表（61 行，有效期都只到 20261130）——
    `IF`、`IC`、`T` 行是 **H**，`SC` 逐合约有 **H** 也有 **S**，其余品种（RB / I / M / P / TA / CU / AU / RU）行是 **S**，
    S 行要 `--allow-scenario` 才放行；
  - `fees_replay_scenario_if_ic.csv`：IF/IC 的情景假设 **S** 示例（沿用 0.23/2.3bp，有效期到 20261218，含 12 月样本外区间，
    需 `--allow-scenario`）——它比研究历史表多覆盖 12 月，但仍是情景假设，不是历史、不是现行；
  - `fees_cost_reference_template.csv`：现行参考 **R** 模板，`TBDbp` 占位，未填即拒算。
  **证据级别与有效期一律按行判断，不要按品种或日期区间整体假设**：复查段（20260701–20261020）里 IF/IC 的平今费率是 H 历史重构
  （7–11 月口径），12 月样本外（20261201–20261218）另外用的是 S 级情景沿用，同一张研究历史表里的其他品种行本来就是 S 级情景。
  这些都不是现行费率、不是实时费率、不是任何账户费率。用于今天或未来交易日，请按交易所/期货公司当前公示费率填模板副本（放工作区），
  再 `--basis current_reference`；只想试算假设价格就用 `--scenario 开,平今,平昨`，`--allin` 只给已确认的账户全包价。
- **手数口径两套，不能混用**：replay 的「原版」手数只按**价格距离预算**算
  （`min(10, floor(3000 ÷ (止损步数 × 步长 × 乘数)))`，只含止损距离风险，不含费用与滑点）；
  `budget_check.py` 的整手试算按**全成本**算（止损风险 + 双边滑点 + 开仓费 + 平今费）。
  同样预算下试算手数通常 ≤ 回放手数；试算不改动冻结回放。
- **校准**：`data/calibration.json` 截至 20251231，换到其他年份或品种要重新校准，本包不提供自动校准。
- **回放边界**：固定退出模型、只做同交易日平今、不含隔夜；持仓占用按各合约连续段各自计算，不是全局单仓；
  容量只按分钟成交量占比诊断，不模拟冲击成本；未做换月价差调整；23:00 之后的行情明确拒绝。
- **结论边界**：区间跨 0 只判「证据不足」，不做「无效」这类过度解读；样本外扣费后不显著，一律写「无显著净边际」；
  平今费率结论不外推到 IF/IC 与给定费用口径之外。

---

历史研究与方法论参考，不构成任何投资建议、交易信号或获利保证。
