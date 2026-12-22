# 变更记录

## v1.0.0 — 2026-12-22

首个公开版本：把课题《期货日内分时段交易优化》已结算的研究结果，做成可查询、可试算、可诊断、可回放的离线技能，只用 Python 3 标准库。

**包含**

- `scripts/`：`session_guide.py`（12 品种 × 5 时段指南查询）、`cost.py`（费用/保本整跳）、`budget_check.py`（全成本预算整手试算）、
  `diagnose.py`（交易记录分时段诊断，含 `--selftest`）、`replay.py`（固定退出模型的 7 规则对照回放）。5 个脚本随包原样发布。
- `data/`：8 个文件 —— `session_guide.csv`（60 行指南）、`calibration.json`、`clock_profile.csv`、`products.csv`，
  加 **4 张费率表**：`fees_cost_historical_if_ic.csv`（历史重构 H，IF/IC 20260701–20261130）、
  `fees_replay_research_12.csv`（replay 研究费率，61 行、有效期都只到 20261130：`IF`/`IC`/`T` 为 H，`SC` 逐合约 H 与 S 都有，
  其余品种为 S）、`fees_replay_scenario_if_ic.csv`（IF/IC 的情景假设 S 示例，有效期到 20261218，含 12 月样本外区间）、
  `fees_cost_reference_template.csv`（现行参考 R 模板，`TBDbp` 占位，未填即拒算）。
  **证据级别与有效期都是逐行判断**，不按品种或日期区间整体假设。
- `references/`：12 品种指南、规则与边界、验证摘要、新数据输入准备。
- `examples/`：两套**全人工合成**的最小演示（`replay_synthetic/` 与 `diagnose_synthetic.csv`）加一份 `examples/README.md` 说明，
  只用于离线跑通流程；本版不含任何真实成交、真实信号或真实行情片段。
- 仓库根 `README.md`（下载、安装、三种输入与可直接复制的命令）与只在仓库里（不在 ZIP 附件内）的 `tests/smoke.py`。

**保留**

- 三条已实证发现及其区间估计、样本日期与适用限制，逐条沿用原研究，未做改写或加强。
- 费用口径纪律（H / S / R / C 分开解析，无费率即拒算，混合口径拒算）、固定退出模型与互斥边界、不下单声明。

**文档修订（不改研究结论）**

- `SKILL.md` 增加 `metadata.version: "1.0.0"`；示例路径改为本版的两套合成样例，回放示例的 `--sample` 标为 `synthetic`；
  `SK` 变量改为包目录名，并说明安装/草稿时按实际目录调整。
- `references/input-prep.md` 的样例说明同步为新目录名与合成数据标注。
- `references/rules-and-boundaries.md` 的 `budget_check.py` 举例读数更正为当前脚本实际输出（IF2612.CFE 空 4100、止损 25 步：
  每手全成本 1931.54 = 止损风险 1500.00 + 双边滑点 120.00 + 开仓费 28.29 + 平今费 283.25，仍是 1 手）。

**已知限制（同研究口径）**

- 打包的研究历史费率表有效期只到 20261130，另有 IF/IC 的 S 级情景假设示例 `fees_replay_scenario_if_ic.csv` 到 20261218；
  两者都不是现行费率、不是账户费率，逐行按 `evidence` 与有效期判断。`calibration.json` 截至 20251231，本包不做自动校准。
- 历史研究样本都已不是独立样本外；区间跨 0 只判「证据不足」，结论不外推到未验证的品种与费用口径。
