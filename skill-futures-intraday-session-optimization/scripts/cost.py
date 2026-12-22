#!/usr/bin/env python3
"""cost.py — 独立的标准库期货交易成本 / 保本计算模块（不依赖任何课题路径）。

口径（与课题已结算的成本计算与结论核对一致）：
- 费率两种：元/手（yuan）或按成交额 bp（bps = 万分之 1，乘 0.0001）；开仓、平今、平昨分别给。
- 每条费率带生效区间 [effective_from, effective_to]（YYYYMMDD，"" 表示不限），按合约代码内 YYMM 匹配
  scope（"*" 任意 / "2608-2612" 闭区间 / "2608,2610" 列举 / callable(code, date)）。
- 历史（historical）与现行参考（current_reference）分开存放、分别解析，互不回填；缺失 / 过期 / 未生效 / 重叠均拒算。
- 全成本 = 开仓费（入场价）+ 平仓费（退出价，按退出价重算比例费率）+ 双边各 slip_ticks 跳滑点
  + 可选申报费（整笔一次）+ 可选每边每手加收（开、平各一次）。
- 保本整跳 k = 最小非负整数使净额 >= 0（退出价 = 入场价 ± k×tick，按该价重算平仓费）；
  同时验证前一跳（k-1）净额 < 0；另给盈利首跳（净额 > 0 的最小 k）。
- 账户全包报价（allin = 开,平今,平昨）是整套替换：不与费率表、每边每手加收、申报费叠加（避免双计），
  只用于用户**已确认**的账户全包价，结果标 basis=account_allin / evidence=C。
- 情景假设报价（scenario = 开,平今,平昨）与 allin 用同一算法，但结果标 basis=scenario / evidence=S；
  假设性报价一律走 --scenario，不要用 --allin 冒充账户费率。
- 费率行必须显式写 basis（historical / current_reference，不默认历史）、evidence（historical→H、
  current_reference→R，混用拒算）、source（来源）与 effective_from / effective_to（生效起止；
  持续有效的现行费率把 effective_to 填成本次实际核实的截至日，后续另核）。

仅研究用，不含任何真实账户费率；CLI 输出 JSON。
"""
from __future__ import annotations

import argparse
import csv
import datetime as _dt
import json
import math
import re
import sys
from decimal import Decimal, ROUND_HALF_UP

BPS = Decimal("0.0001")
BASES = ("historical", "current_reference")
EVIDENCE_OF = {"historical": "H", "current_reference": "R"}
_CONTRACT = re.compile(r"^([A-Za-z]+)(\d{4})(?:\.[A-Za-z]+)?$")


class CostError(ValueError):
    """拒算：参数、费率、有效期或口径不满足条件。"""


def _d(x):
    return x if isinstance(x, Decimal) else Decimal(str(x))


def _date8(date):
    s = str(date).strip().replace("-", "")
    if len(s) != 8 or not s.isdigit():
        raise CostError(f"交易日需为 YYYYMMDD：{date}")
    try:
        _dt.datetime.strptime(s, "%Y%m%d")
    except ValueError:
        raise CostError(f"交易日不是真实日期：{date}")
    return s


def _finite(x, what):
    """拒绝非有限（nan/inf）参数。"""
    try:
        v = float(x)
    except Exception:
        raise CostError(f"{what} 不是数值：{x!r}")
    if not math.isfinite(v):
        raise CostError(f"{what} 必须是有限数：{x!r}")
    return v


def parse_contract(contract):
    """'IF2612.CFE' / 'IF2612' → ('IF', '2612')。"""
    m = _CONTRACT.match(str(contract).strip())
    if not m:
        raise CostError(f"合约代码不合法：{contract}（需形如 IF2612.CFE 或 IF2612）")
    return m.group(1).upper(), m.group(2)


def parse_fee(token, what="费率"):
    """('bps'|'yuan', value) / {'kind','value'} / '0.92bp' / '3yuan' / '0' → ('bps'|'yuan', Decimal)。"""
    if isinstance(token, dict):
        kind, val = token.get("kind"), token.get("value")
    elif isinstance(token, (tuple, list)) and len(token) == 2:
        kind, val = token
    elif isinstance(token, str):
        t = token.strip().lower().replace(" ", "")
        if t in ("0", "0.0"):
            return ("bps", Decimal(0))
        for suf in ("bps", "bp", "yuan", "元"):
            if t.endswith(suf):
                body = t[:-len(suf)]
                try:
                    val = Decimal(body)
                except Exception:
                    raise CostError(f"{what} 数值不合法：{token}")
                kind = "bps" if suf in ("bps", "bp") else "yuan"
                break
        else:
            raise CostError(f"{what} 需带单位（bp 或 yuan）：{token}")
    else:
        raise CostError(f"{what} 格式不合法：{token!r}")
    kind = str(kind).strip().lower()
    if kind in ("bp", "bps"):
        kind = "bps"
    elif kind in ("yuan", "元", "fixed", "per_lot"):
        kind = "yuan"
    else:
        raise CostError(f"{what} 单位只支持 bp 或 yuan：{token!r}")
    try:
        v = _d(val)
    except Exception:
        raise CostError(f"{what} 数值不合法：{token!r}")
    if not v.is_finite() or v < 0:
        raise CostError(f"{what} 必须是非负有限数：{token!r}")
    return (kind, v)


def fee_amount(spec, price, multiplier, lots=1):
    """单边手续费（Decimal）：元/手 = rate×lots；bp = price×multiplier×lots×rate×0.0001。"""
    kind, rate = parse_fee(spec)
    _finite(price, "价格")
    _finite(multiplier, "乘数")
    px, mult, lts = _d(price), _d(multiplier), _d(lots)
    if px <= 0:
        raise CostError(f"价格必须为正：{price}")
    if kind == "bps":
        return px * mult * lts * rate * BPS
    return rate * lts


def _scope_match(scope, code, date):
    if scope in (None, "", "*"):
        return True
    if callable(scope):
        return bool(scope(code, date))
    s = str(scope).strip()
    if "-" in s:
        lo, hi = s.split("-", 1)
        return lo.strip() <= code <= hi.strip()
    return code in {x.strip() for x in s.split(",") if x.strip()}


class RateBook:
    """带有效期与口径（historical / current_reference）的费率表。"""

    def __init__(self, rows):
        self.rows = []
        for i, r in enumerate(rows):
            row = dict(r)
            for k in ("product", "effective_from", "effective_to", "open", "close_today", "close_yesterday"):
                if k not in row:
                    raise CostError(f"费率行 {i} 缺字段 {k}")
            row["product"] = str(row["product"]).upper()
            cells = [str(row[k] or "") for k in ("open", "close_today", "close_yesterday")]
            if any("TBD" in c.upper() for c in cells):
                raise CostError(f"费率第 {i} 行未填（TBD 占位）：请只保留已填写费率的行，删掉未填行")
            basis = str(row.get("basis") or "").strip()
            if not basis:
                raise CostError(f"费率行 {i} 缺 basis（须显式写 historical 或 current_reference，不默认历史）")
            if basis not in BASES:
                raise CostError(f"费率行 {i} basis 只能是 {BASES}：{basis}")
            want_ev = EVIDENCE_OF[basis]
            ev = str(row.get("evidence") or "").strip().upper()
            if not ev:
                raise CostError(f"费率行 {i} 缺 evidence（{basis} 须为 {want_ev}）")
            if ev != want_ev:
                raise CostError(f"费率行 {i} basis={basis} 与 evidence={ev} 混用（{basis} 须为 {want_ev}）")
            src = str(row.get("source") or "").strip()
            if not src:
                raise CostError(f"费率行 {i} 缺来源 source（须写明费率来源/依据）")
            row["basis"], row["evidence"], row["source"] = basis, ev, src
            row["scope"] = row.get("scope") or "*"
            frm, to = str(row["effective_from"] or "").strip(), str(row["effective_to"] or "").strip()
            if not frm:
                raise CostError(f"费率行 {i} 缺 effective_from（须写明生效起，不设不限）")
            if not to:
                raise CostError(f"费率行 {i} 缺 effective_to（持续有效请填本次实际核实截至日，后续另核）")
            frm, to = _date8(frm), _date8(to)
            if frm > to:
                raise CostError(f"费率行 {i} 有效期起止颠倒：{frm}>{to}")
            row["effective_from"], row["effective_to"] = frm, to
            for k in ("open", "close_today", "close_yesterday"):
                row[k] = parse_fee(row[k], f"费率行 {i} {k}")
            self.rows.append(row)

    def resolve(self, product, contract, trading_date, basis="historical"):
        if basis not in BASES:
            raise CostError(f"basis 只能是 {BASES}：{basis}")
        product = str(product).upper()
        _, code = parse_contract(contract)
        date = _date8(trading_date)

        def active(r):
            return (not r["effective_from"] or date >= r["effective_from"]) and \
                   (not r["effective_to"] or date <= r["effective_to"])

        hits = [r for r in self.rows if r["product"] == product and r["basis"] == basis
                and _scope_match(r["scope"], code, date) and active(r)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise CostError(f"费率重叠：{product} {contract} {date} 命中 {len(hits)} 行（{basis}）")
        same = [r for r in self.rows if r["product"] == product and r["basis"] == basis
                and _scope_match(r["scope"], code, date)]
        if any(r["effective_to"] and date > r["effective_to"] for r in same):
            raise CostError(f"费率过期：{product} {contract} {date} 超出有效期（不用现行补）")
        if any(r["effective_from"] and date < r["effective_from"] for r in same):
            raise CostError(f"费率未生效：{product} {contract} {date}")
        other = [r for r in self.rows if r["product"] == product and r["basis"] != basis
                 and _scope_match(r["scope"], code, date) and active(r)]
        if other:
            raise CostError(f"只有 {other[0]['basis']} 口径费率：{product} {contract} {date}，不能用于 {basis}")
        raise CostError(f"缺少费率：{product} {contract} {date}（{basis}）")


def _check_tick_grid(px, tick, what):
    if px <= 0:
        raise CostError(f"{what} 必须为正：{px}")
    if px % tick != 0:
        raise CostError(f"{what} 不在最小变动 {tick} 的整数倍上：{px}")


def quote(contract, trading_date, direction, entry_price, lots, multiplier, tick, slip_ticks=1,
          rates=None, basis="historical", allin=None, scenario=None, declaration_fee=0.0,
          addon_per_lot=0.0, close_kind="today", exit_price=None, max_ticks=1000000):
    """全成本与保本整跳。返回 dict（金额/价格四舍五入，判定用精确 Decimal）。

    allin: None 或 (开, 平今, 平昨) —— 仅限已确认的账户全包价，标 account_allin / C。
    scenario: None 或 (开, 平今, 平昨) —— 假设性报价试算，标 scenario / S；与 rates / allin 互斥。
    exit_price: 给定则按该价重算平仓费并给 total_cost / net；不给则用保本价。
    """
    product, _ = parse_contract(contract)
    date = _date8(trading_date)
    if direction in ("long", 1, "buy"):
        dsign = 1
    elif direction in ("short", -1, "sell"):
        dsign = -1
    else:
        raise CostError(f"方向只能是 long/short：{direction}")
    if isinstance(lots, bool) or not isinstance(lots, int) or lots < 1:
        raise CostError(f"手数需为正整数：{lots!r}")
    if isinstance(slip_ticks, bool) or not isinstance(slip_ticks, int) or slip_ticks < 0:
        raise CostError(f"滑点跳数需为非负整数：{slip_ticks!r}")
    for _v, _n in ((multiplier, "乘数"), (tick, "最小变动"), (entry_price, "入场价"),
                   (declaration_fee, "申报费"), (addon_per_lot, "每边每手加收")):
        _finite(_v, _n)
    if exit_price is not None:
        _finite(exit_price, "退出价")
    mult_d, tick_d = _d(multiplier), _d(tick)
    if mult_d <= 0 or tick_d <= 0:
        raise CostError("乘数与最小变动必须为正")
    entry_d = _d(entry_price)
    _check_tick_grid(entry_d, tick_d, "入场价")
    lots_d = Decimal(lots)
    decl_d, addon_v = _d(declaration_fee), _d(addon_per_lot)
    if decl_d < 0 or addon_v < 0:
        raise CostError("申报费与每边每手加收必须非负")
    if close_kind not in ("today", "yesterday"):
        raise CostError(f"close_kind 只能是 today/yesterday：{close_kind}")

    if scenario is not None and allin is not None:
        raise CostError("情景假设与账户全包互斥（假设报价不能标成账户全包）")
    if scenario is not None:
        if rates is not None:
            raise CostError("情景假设与费率表互斥（两套费率不能混用）")
        if addon_v > 0:
            raise CostError("情景假设与每边每手加收互斥（避免双计）")
        if decl_d > 0:
            raise CostError("情景假设与申报费互斥（避免双计）")
        parts = scenario if isinstance(scenario, (list, tuple)) else str(scenario).split(",")
        if len(parts) != 3:
            raise CostError("情景假设需 3 段：开仓,平今,平昨")
        specs = [parse_fee(x, "scenario") for x in parts]
        basis_out, evidence = "scenario", "S"
    elif allin is not None:
        if rates is not None:
            raise CostError("全包报价与费率表互斥（两套费率不能混用）")
        if addon_v > 0:
            raise CostError("全包报价与每边每手加收互斥（避免双计）")
        if decl_d > 0:
            raise CostError("全包报价与申报费互斥（全包已含，避免双计）")
        parts = allin if isinstance(allin, (list, tuple)) else str(allin).split(",")
        if len(parts) != 3:
            raise CostError("全包报价需 3 段：开仓,平今,平昨")
        specs = [parse_fee(x, "allin") for x in parts]
        basis_out, evidence = "account_allin", "C"
    else:
        if rates is None:
            raise CostError("需要费率表或全包报价")
        book = rates if isinstance(rates, RateBook) else RateBook(rates)
        row = book.resolve(product, contract, date, basis)
        specs = [row["open"], row["close_today"], row["close_yesterday"]]
        basis_out, evidence = basis, str(row.get("evidence", ""))

    addon_d = addon_v * lots_d
    open_d = fee_amount(specs[0], entry_d, mult_d, lots_d) + addon_d
    close_spec = specs[1] if close_kind == "today" else specs[2]
    slip_d = Decimal(2) * Decimal(slip_ticks) * tick_d * mult_d * lots_d
    decl_total = decl_d  # 整笔往返一次，不按手、不按边重复

    def close_fee(px):
        return fee_amount(close_spec, px, mult_d, lots_d) + addon_d

    def cost_at(px):
        return open_d + close_fee(px) + slip_d + decl_total

    def net_at(px):
        return Decimal(dsign) * (px - entry_d) * mult_d * lots_d - cost_at(px)

    be_k = first_profit = None
    for k in range(0, max_ticks + 1):
        px = entry_d + dsign * Decimal(k) * tick_d
        if px <= 0:
            raise CostError(f"保本搜索退出价非正：{float(px):g}")
        nv = net_at(px)
        if be_k is None and nv >= 0:
            be_k = k
        if first_profit is None and nv > 0:
            first_profit = k
        if be_k is not None and first_profit is not None:
            break
    if be_k is None:
        raise CostError("在步数上限内找不到保本跳")
    be_px = entry_d + dsign * Decimal(be_k) * tick_d
    if be_px <= 0:
        raise CostError(f"保本价非正：{float(be_px):g}")
    prev_net = net_at(entry_d + dsign * Decimal(be_k - 1) * tick_d) if be_k > 0 else None
    if prev_net is not None and prev_net >= 0:
        raise CostError("保本跳自检失败：少 1 跳仍不亏")
    fp_px = entry_d + dsign * Decimal(first_profit) * tick_d

    if exit_price is not None:
        ex_d = _d(exit_price)
        _check_tick_grid(ex_d, tick_d, "退出价")
    else:
        ex_d = be_px
    gross_ex = Decimal(dsign) * (ex_d - entry_d) * mult_d * lots_d

    f = float
    out = dict(
        contract=str(contract).strip().upper(), product=product, trading_date=date,
        direction="long" if dsign > 0 else "short", basis=basis_out, evidence=evidence,
        entry_price=f(entry_d), exit_price=f(ex_d), lots=lots, multiplier=int(multiplier), tick=f(tick_d),
        slip_ticks=slip_ticks, close_kind=close_kind,
        open_fee=round(f(open_d), 6), close_fee=round(f(close_fee(ex_d)), 6),
        slippage=round(f(slip_d), 6), declaration_fee=round(f(decl_total), 6),
        addon_total=round(f(Decimal(2) * addon_d), 6), total_cost=round(f(cost_at(ex_d)), 6),
        gross=round(f(gross_ex), 6), net=round(f(net_at(ex_d)), 6),
        breakeven_ticks=be_k, breakeven_points=f(Decimal(be_k) * tick_d), breakeven_price=f(be_px),
        breakeven_price_dec=str(be_px),
        net_at_breakeven=round(f(net_at(be_px)), 6),
        net_at_prev_tick=(round(f(prev_net), 6) if prev_net is not None else None),
        prev_tick_ok=(bool(prev_net < 0) if prev_net is not None else True),
        first_profit_ticks=first_profit, first_profit_points=f(Decimal(first_profit) * tick_d),
        first_profit_price=f(fp_px),
        close_fee_at_breakeven=round(f(close_fee(be_px)), 6),
        total_cost_at_breakeven=round(f(cost_at(be_px)), 6),
    )
    return out


# ------------------------------------------------------------------ CLI
RATE_COLS = ["product", "scope", "effective_from", "effective_to", "open", "close_today",
             "close_yesterday", "basis", "evidence", "source"]


def load_rates_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        raise CostError(f"费率 CSV 为空：{path}")
    out = []
    for i, r in enumerate(rows):
        for k in ("product", "open", "close_today", "close_yesterday"):
            if k not in r or str(r[k] or "").strip() == "":
                raise CostError(f"费率 CSV 第 {i + 1} 行缺项：{k}")
        out.append(r)
    return RateBook(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="独立期货成本/保本计算（标准库）")
    ap.add_argument("--contract", required=True)
    ap.add_argument("--date", required=True, help="交易日 YYYYMMDD（合约交易日，非自然日）")
    ap.add_argument("--direction", required=True, choices=["long", "short"])
    ap.add_argument("--price", required=True, help="入场价")
    ap.add_argument("--lots", type=int, required=True)
    ap.add_argument("--multiplier", required=True)
    ap.add_argument("--tick", required=True, help="最小变动/观察步长")
    ap.add_argument("--slip-ticks", type=int, default=1, help="每边滑点跳数")
    ap.add_argument("--rates", help="费率 CSV（product,scope,effective_from,effective_to,open,close_today,close_yesterday,basis,...）")
    ap.add_argument("--basis", default="historical", choices=list(BASES))
    ap.add_argument("--allin", help="账户全包报价 开,平今,平昨（仅限已确认的账户全包价，标 account_allin/C）")
    ap.add_argument("--scenario", help="情景假设报价 开,平今,平昨（假设试算，标 scenario/S；与 --allin/--rates 互斥）")
    ap.add_argument("--declaration-fee", default="0", help="申报费（整笔往返一次）")
    ap.add_argument("--addon-per-lot", default="0", help="每边每手加收（元）")
    ap.add_argument("--close", default="today", choices=["today", "yesterday"])
    ap.add_argument("--exit-price", help="退出价（不给则用保本价）")
    a = ap.parse_args(argv)
    try:
        rates = load_rates_csv(a.rates) if a.rates else None
        res = quote(a.contract, a.date, a.direction, a.price, a.lots, a.multiplier, a.tick,
                    slip_ticks=a.slip_ticks, rates=rates, basis=a.basis, allin=a.allin,
                    scenario=a.scenario,
                    declaration_fee=a.declaration_fee, addon_per_lot=a.addon_per_lot,
                    close_kind=a.close, exit_price=a.exit_price)
    except CostError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
