#!/usr/bin/env python3
"""budget_check.py — 轻量全成本预算试算（只试算，不改冻结回放、不下单）。

给定合约、交易日、方向、信号价（信号根收盘）、止损距离（观察步数）与预算，
按「原距」与「放宽 1.5 倍整步」两档，从信号价估计：
  止损平今价 = 信号价 − 方向 × 止损步数 × 观察步长
  每手全成本 = 止损距离×步长×乘数 + 双边各 slip_steps 步滑点 + 开仓费（信号价）+ 平今费（止损价）
  预算内整手数 = min(请求手数, floor(预算 ÷ 每手全成本))
并给出 0 手 / 超限 / 预算内提示。只作试算：不写成交、不改 replay.py 的冻结口径、不构成建议。

与回放原规则的区别：replay.py 的「原版」手数 b0_lots = min(10, floor(3000 ÷ 止损距离×步长×乘数))，
只算止损距离风险，不含费用与滑点；本试算把开/平今费用与双边滑点计入每手全成本（与 26 方案的全成本
计划限 3000 同口径），因此同样预算下本试算的手数通常 ≤ 回放手数。两者不可混用。

费率必须显式给出，三选一、互斥：
  --rates（历史 historical / 现行参考 current_reference 的 CSV）、
  --allin 开,平今,平昨（仅限已确认的账户全包价，标 account_allin / C）、
  --scenario 开,平今,平昨（假设性报价试算，标 scenario / S）。
没有费率直接拒算，不默认沿用旧费率；假设性报价一律用 --scenario，不要用 --allin 冒充账户费率。
"""
import argparse
import json
import math
import os
import sys
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cost as C  # noqa: E402

DEFAULT_PRODUCTS = os.path.normpath(os.path.join(HERE, "..", "data", "products.csv"))
DEFAULT_BUDGET = Decimal("3000")
DEFAULT_WIDEN = Decimal("1.5")


class BudgetError(ValueError):
    """拒算：参数、费率或步长不满足条件。"""


def _finite(x, what):
    try:
        v = float(x)
    except Exception:
        raise BudgetError(f"{what} 不是数值：{x!r}")
    if not math.isfinite(v):
        raise BudgetError(f"{what} 必须是有限数：{x!r}")
    return v


def _int(x, what, lo):
    try:
        v = int(str(x).strip())
    except Exception:
        raise BudgetError(f"{what} 需为整数：{x!r}")
    if v < lo:
        raise BudgetError(f"{what} 不能小于 {lo}：{v}")
    return v


def load_products(path=None):
    path = path or DEFAULT_PRODUCTS
    if not os.path.exists(path):
        raise BudgetError(f"找不到品种步长表：{path}")
    import csv
    with open(path, encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    out = {}
    for r in rows:
        try:
            out[r["product"].upper()] = (int(float(r["contract_multiplier"])),
                                         Decimal(str(r["observed_price_step_not_official_tick"])))
        except Exception:
            raise BudgetError(f"品种表 {r.get('product')!r} 乘数/步长非法")
    return out


def _specs(contract, date, rates, basis, allin, scenario=None):
    given = [x for x in (rates, allin, scenario) if x is not None]
    if len(given) > 1:
        raise BudgetError("--rates / --allin / --scenario 互斥（三套费率不能混用）")
    if not given:
        raise BudgetError("缺费率：请给 --rates（历史/现行参考 CSV）、--allin 开,平今,平昨（已确认的账户全包）"
                          "或 --scenario 开,平今,平昨（假设试算）")
    if scenario is not None:
        parts = scenario if isinstance(scenario, (list, tuple)) else str(scenario).split(",")
        if len(parts) != 3:
            raise BudgetError("情景假设需 3 段：开仓,平今,平昨")
        specs = [C.parse_fee(x, "scenario") for x in parts]
        return specs, "scenario", "S"
    if allin is not None:
        parts = allin if isinstance(allin, (list, tuple)) else str(allin).split(",")
        if len(parts) != 3:
            raise BudgetError("全包报价需 3 段：开仓,平今,平昨")
        specs = [C.parse_fee(x, "allin") for x in parts]
        return specs, "account_allin", "C"
    book = rates if isinstance(rates, C.RateBook) else C.load_rates_csv(rates)
    product, _ = C.parse_contract(contract)
    row = book.resolve(product, contract, date, basis)
    return [row["open"], row["close_today"], row["close_yesterday"]], basis, str(row.get("evidence", ""))


def _variant(name, steps, dsign, signal_d, step, mult, slip_steps, budget, lots,
             open_spec, close_spec, close_kind, fee_basis, fee_evidence):
    stop_d = signal_d - Decimal(dsign) * Decimal(steps) * step
    if stop_d <= 0:
        raise BudgetError(f"{name}：估计止损价非正（{stop_d}），检查方向/止损步数")
    if stop_d % step != 0:
        raise BudgetError(f"{name}：估计止损价 {stop_d} 不在步长 {step} 的整数倍上")
    risk = Decimal(steps) * step * mult
    slip = Decimal(2) * Decimal(slip_steps) * step * mult
    open_fee = C.fee_amount(open_spec, signal_d, mult, 1)
    close_fee = C.fee_amount(close_spec, stop_d, mult, 1)
    per_lot = risk + slip + open_fee + close_fee
    cap = int((budget / per_lot).to_integral_value(rounding=ROUND_FLOOR)) if per_lot > 0 else 0
    planned = min(lots, cap)
    plan_cost = per_lot * Decimal(planned)
    if cap == 0:
        note = f"0 手：每手全成本 {per_lot:.2f} 元 > 预算 {budget} 元（计划 0 手，不是规则禁开）"
    elif planned < lots:
        note = f"超限：请求 {lots} 手 > 预算内最多 {cap} 手，按 {cap} 手计划（少 {lots - cap} 手）"
    else:
        note = f"预算内：{planned} 手计划成本 {plan_cost:.2f} 元，剩余 {budget - plan_cost:.2f} 元"
    f = float
    return dict(variant=name, stop_steps=steps, stop_price=f(stop_d), risk_per_lot=round(f(risk), 2),
                slip_per_lot=round(f(slip), 2), open_fee_per_lot=round(f(open_fee), 2),
                close_fee_per_lot=round(f(close_fee), 2), per_lot_cost=round(f(per_lot), 2),
                budget=f(budget), cap_lots=cap, lots_requested=lots, planned_lots=planned,
                plan_cost=round(f(plan_cost), 2), remaining=round(f(budget - plan_cost), 2),
                close_kind=close_kind, fee_basis=fee_basis, fee_evidence=fee_evidence, note=note)


def plan(contract, trading_date, direction, signal_close, stop_steps, budget=DEFAULT_BUDGET,
         lots=1, multiplier=None, step=None, rates=None, basis="historical", allin=None,
         scenario=None, close_kind="today", slip_steps=1, widen_mult=DEFAULT_WIDEN, products=None,
         products_path=None):
    """全成本预算试算（原距 + 放宽整步两档）。返回 dict；参数或费率不合格即抛 BudgetError/CostError。"""
    product, _ = C.parse_contract(contract)
    date = C._date8(trading_date)
    dsign = 1 if direction in ("long", 1, "buy", "多") else -1 if direction in ("short", -1, "sell", "空") \
        else None
    if dsign is None:
        raise BudgetError(f"方向只能是 long/short：{direction!r}")
    sig = Decimal(str(_finite(signal_close, "信号价")))
    if sig <= 0:
        raise BudgetError(f"信号价必须为正：{signal_close}")
    budget_d = Decimal(str(_finite(budget, "预算")))
    if budget_d <= 0:
        raise BudgetError(f"预算必须为正：{budget}")
    lots = _int(lots, "请求手数", 1)
    slip_steps = _int(slip_steps, "滑点步数", 0)
    stop_steps = _int(stop_steps, "止损步数", 1)
    wm = Decimal(str(_finite(widen_mult, "放宽倍数")))
    if wm <= 0:
        raise BudgetError(f"放宽倍数必须为正：{widen_mult}")
    if close_kind not in ("today", "yesterday"):
        raise BudgetError(f"--close 只能是 today/yesterday：{close_kind}")
    if multiplier is None or step is None:
        table = products or load_products(products_path)
        if product not in table:
            raise BudgetError(f"品种表无 {product}：请用 --multiplier/--step 显式给出")
        m, s = table[product]
        multiplier = multiplier if multiplier is not None else m
        step = step if step is not None else s
    mult = Decimal(str(_finite(multiplier, "乘数")))
    step_d = Decimal(str(_finite(step, "步长")))
    if mult <= 0 or step_d <= 0:
        raise BudgetError("乘数与步长必须为正")
    if sig % step_d != 0:
        raise BudgetError(f"信号价 {sig} 不在观察步长 {step_d} 的整数倍上")
    specs, fee_basis, fee_evidence = _specs(contract, date, rates, basis, allin, scenario)
    open_spec = specs[0]
    close_spec = specs[1] if close_kind == "today" else specs[2]
    wide_steps = int((wm * Decimal(stop_steps)).to_integral_value(rounding=ROUND_CEILING))
    base = _variant("原距", stop_steps, dsign, sig, step_d, mult, slip_steps, budget_d, lots,
                    open_spec, close_spec, close_kind, fee_basis, fee_evidence)
    wide = _variant(f"放宽{wm}倍整步", wide_steps, dsign, sig, step_d, mult, slip_steps, budget_d,
                    lots, open_spec, close_spec, close_kind, fee_basis, fee_evidence)
    return dict(contract=contract.upper(), product=product, trading_date=date,
                direction="long" if dsign > 0 else "short", signal_close=float(sig),
                multiplier=int(mult), step=float(step_d), slip_steps=slip_steps,
                close_kind=close_kind, fee_basis=fee_basis, fee_evidence=fee_evidence,
                budget=float(budget_d), lots_requested=lots, widen_mult=float(wm),
                variants=[base, wide],
                disclaimer="试算：仅按信号价、止损价与给定费率估算；未计跳空、申报费、每边每手加收；"
                           "不改冻结回放、不下单、不构成投资建议")


def render(res):
    L = [f"全成本预算试算（只试算，不下单）：{res['contract']} {res['trading_date']} "
         f"{'多' if res['direction'] == 'long' else '空'} 信号价 {res['signal_close']:g}，"
         f"乘数 {res['multiplier']}，观察步长 {res['step']:g}（非官方 tick），"
         f"费率口径 {res['fee_basis']}（证据 {res['fee_evidence']}），预算 {res['budget']:g} 元，"
         f"请求 {res['lots_requested']} 手，滑点每边 {res['slip_steps']} 步"]
    for v in res["variants"]:
        L.append(f"- {v['variant']}（止损 {v['stop_steps']} 步）：估计止损价 {v['stop_price']:g}；"
                 f"每手 = 止损风险 {v['risk_per_lot']:.2f} + 滑点 {v['slip_per_lot']:.2f} + "
                 f"开仓费 {v['open_fee_per_lot']:.2f} + 平仓费 {v['close_fee_per_lot']:.2f} "
                 f"= {v['per_lot_cost']:.2f} 元；预算内最多 {v['cap_lots']} 手 → 计划 "
                 f"{v['planned_lots']} 手，计划成本 {v['plan_cost']:.2f} 元。{v['note']}")
    L.append(f"- 说明：{res['disclaimer']}")
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description="全成本预算试算（只试算，不改冻结回放、不下单）")
    ap.add_argument("--contract", required=True, help="合约，如 IF2612.CFE")
    ap.add_argument("--date", required=True, help="交易日 YYYYMMDD（合约交易日，夜盘归下一交易日）")
    ap.add_argument("--direction", required=True, help="long/short（或 多/空）")
    ap.add_argument("--signal-close", required=True, help="信号根收盘价")
    ap.add_argument("--stop-steps", required=True, help="止损距离（观察步数，正整数）")
    ap.add_argument("--budget", default="3000", help="全成本预算（元，默认 3000，仅默认值不是规则）")
    ap.add_argument("--lots", default="1", help="请求手数（正整数，默认 1）")
    ap.add_argument("--multiplier", help="合约乘数（不给则按品种查 data/products.csv）")
    ap.add_argument("--step", help="观察步长（不给则按品种查 data/products.csv）")
    ap.add_argument("--products", default=DEFAULT_PRODUCTS, help="品种乘数/步长表")
    ap.add_argument("--rates", help="费率 CSV（cost.py 格式：product,scope,effective_from,effective_to,...）")
    ap.add_argument("--basis", default="historical", choices=list(C.BASES))
    ap.add_argument("--allin", help="账户全包报价 开,平今,平昨（仅限已确认的账户全包价，标 account_allin/C）")
    ap.add_argument("--scenario", help="情景假设报价 开,平今,平昨（假设试算，标 scenario/S；与 --allin/--rates 互斥）")
    ap.add_argument("--close", default="today", choices=["today", "yesterday"])
    ap.add_argument("--slip-steps", default="1", help="单边滑点观察步数（非负整数，默认 1）")
    ap.add_argument("--widen-mult", default="1.5", help="放宽档倍数（默认 1.5，向上取整步）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        res = plan(a.contract, a.date, a.direction, a.signal_close, a.stop_steps, budget=a.budget,
                   lots=a.lots, multiplier=a.multiplier, step=a.step, rates=a.rates, basis=a.basis,
                   allin=a.allin, scenario=a.scenario, close_kind=a.close, slip_steps=a.slip_steps,
                   widen_mult=a.widen_mult, products_path=a.products)
    except (BudgetError, C.CostError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=1) if a.json else render(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
