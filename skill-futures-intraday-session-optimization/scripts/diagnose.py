#!/usr/bin/env python3
"""diagnose.py — 可复用的交易记录分时段诊断（纯标准库，不依赖任何课题路径）。

用途：读一份「已配对的日内往返成交」CSV，按 12 品种的实际交易时段给每笔交易的**入场**与**出场**
分别打时段标签（开盘/盘中/尾盘/夜开/夜续/未知），按组与按月汇总笔数、交易日数、毛额、费用、
滑点、净额、每笔净额、净胜率、费/正毛利、毛赢转净亏、止损样本、日净额回撤、月份稳定性，
并给出小样本提示与异常行。只凭成交流水做描述性诊断，**不做改规则回测**，也不把盈亏归到
持仓期内的某一分钟。

输入 CSV 约定（UTF-8，首行表头；金额单位：元；符号：盈利为正）
  必填列：
    product       品种代码（RB/I/M/P/TA/CU/AU/RU/SC/IC/IF/T）
    trading_date  合约交易日 YYYYMMDD（夜盘分钟归属其后的交易日，不是自然日）
    contract      合约代码（如 IF2612.CFE）
    entry_time    入场时分 HH:MM（合约交易日内的交易时间；夜盘 21:01–23:59）
    exit_time     出场时分 HH:MM（夜盘跨零点写 00:xx，如 23:00 后出场写 00:30）
    lots          手数（正整数）
    gross         毛额（元）= 方向 ×（出场价 − 入场价）× 乘数 × 手数；已扣滑点前
    fee_open      开仓手续费（元，整笔）
    fee_close     平仓手续费（元，整笔；平今或平昨按实际）
    slippage      滑点成本（元，整笔，双边合计）
  可选列：
    id            唯一编号（若有则必须唯一；无则用 合约+交易日+出入时分+方向+手数 判重）
    direction     1 / -1（或 long / short）
    exit_reason   stop / stop_gap_open / expiry 等；以 stop 开头的计为「止损样本」
    gross_raw, net_raw   研究流水表的未舍入毛额/净额：存在时以它们为
                         研究对照口径，并核对 net_raw ≈ gross_raw − fee_open − fee_close − slippage
                         （分项费只到分，单笔误差 ≤ 0.011 元）。用户成交不给这两列，净额按
                         gross − fee_open − fee_close − slippage 重算。
    sample, strategy, rule  研究批次/策略/规则列：存在且筛选后仍多于一种取值 → 拒算（防混用）。
  也接受 entry_minute / exit_minute 列名（自动映射）。

时段口径（沿用原研究 12 品种实际交易时段 + 15 分钟窗，夜盘窗只到 23:00）
  - 日盘：第一段首窗 = 开盘；最后一段末窗 = 尾盘；其余日盘窗 = 盘中。
  - 夜盘：21:01–21:15 = 夜开；21:16–23:00 = 夜续。
  - 23:00 之后（AU/CU/SC 夜盘延续）、休市缺口、15 分钟窗之外的分钟 → 标「未知」，不外推。

命令行：
  python3 diagnose.py --input FILE [--sample S] [--strategy T] [--rule R]
                      [--product P] [--contract C] [--date-from D --date-to D]
                      [--outdir DIR] [--prefix NAME]
  python3 diagnose.py --selftest [--outdir DIR]
"""
from __future__ import annotations

import argparse
import csv
import datetime as _dt
import json
import math
import os
import re
import sys
import tempfile
from collections import defaultdict

PRODUCTS = ["RB", "I", "M", "P", "TA", "CU", "AU", "RU", "SC", "IC", "IF", "T"]

_DAY_CN = (("09:01", "10:15"), ("10:31", "11:30"), ("13:31", "15:00"))
_NIGHT_2300 = ("21:01", "23:00")
PRODUCT_BLOCKS = {
    "RB": (_NIGHT_2300,) + _DAY_CN, "I": (_NIGHT_2300,) + _DAY_CN, "M": (_NIGHT_2300,) + _DAY_CN,
    "P": (_NIGHT_2300,) + _DAY_CN, "TA": (_NIGHT_2300,) + _DAY_CN, "RU": (_NIGHT_2300,) + _DAY_CN,
    "CU": (("21:01", "01:00"),) + _DAY_CN,
    "AU": (("21:01", "02:30"),) + _DAY_CN,
    "SC": (("21:01", "02:30"),) + _DAY_CN,
    "IC": (("09:31", "11:30"), ("13:01", "15:00")),
    "IF": (("09:31", "11:30"), ("13:01", "15:00")),
    "T": (("09:31", "11:30"), ("13:01", "15:15")),
}
NIGHT_START, NIGHT_CAP = 21 * 60 + 1, 23 * 60     # 夜盘窗只到 23:00（沿用原口径）
WINDOW_MIN = 15
LABEL_CN = {"D_OPEN": "开盘", "D_MID": "盘中", "D_CLOSE": "尾盘", "N_OPEN": "夜开", "N_REST": "夜续",
            "UNKNOWN": "未知"}
LABEL_ORDER = ["开盘", "盘中", "尾盘", "夜开", "夜续", "未知"]
REQ_COLS = ["product", "trading_date", "contract", "entry_time", "exit_time", "lots", "gross",
            "fee_open", "fee_close", "slippage"]
OPT_COLS = ["id", "direction", "exit_reason", "gross_raw", "net_raw", "sample", "strategy", "rule"]
ALIAS = {"entry_minute": "entry_time", "exit_minute": "exit_time", "fee_close_today": "fee_close"}
MONEY_TOL = 0.011
STOP_PREFIX = ("stop",)
_CONTRACT_CODE = re.compile(r"^([A-Za-z]+)(\d{4})(?:\.[A-Za-z]+)?$")


class DiagError(ValueError):
    """拒算：输入列、数值、时段、重复编号或混用批次不满足约定。"""


# ------------------------------------------------------------------ 时间与模板
def hhmm_to_min(text, what="时刻"):
    s = str(text).strip()
    if len(s) != 5 or s[2] != ":" or not (s[:2].isdigit() and s[3:].isdigit()):
        raise DiagError(f"{what} 需为 HH:MM：{text!r}")
    h, m = int(s[:2]), int(s[3:])
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise DiagError(f"{what} 超出 00:00–23:59：{text!r}")
    return h * 60 + m


def min_to_hhmm(v):
    v %= 24 * 60
    return f"{v // 60:02d}:{v % 60:02d}"


def _blocks(product):
    out = []
    for a, b in PRODUCT_BLOCKS[product]:
        s, e = hhmm_to_min(a), hhmm_to_min(b)
        if e <= s:
            e += 24 * 60
        out.append((s, e, s >= 20 * 60))
    return out


def build_windows(product):
    """[(start, end, 中文标签)]；日盘与 21:01–23:00 夜盘窗（15 分钟）。"""
    if product not in PRODUCT_BLOCKS:
        raise DiagError(f"未知品种（模板只有 {PRODUCTS}）：{product!r}")
    bl = _blocks(product)
    day = sorted([b for b in bl if not b[2]], key=lambda x: x[0])
    night = [b for b in bl if b[2]]
    wins = []
    for bi, (s, e, _) in enumerate(day):
        st = s
        while st + WINDOW_MIN - 1 <= e:
            group = "D_OPEN" if (bi == 0 and st == s) else \
                ("D_CLOSE" if (bi == len(day) - 1 and st + WINDOW_MIN - 1 == e) else "D_MID")
            wins.append((st, st + WINDOW_MIN - 1, LABEL_CN[group]))
            st += WINDOW_MIN
    for s, e, _ in night:
        st, e2 = max(s, NIGHT_START), min(e, NIGHT_CAP)
        first = True
        while st + WINDOW_MIN - 1 <= e2:
            wins.append((st, st + WINDOW_MIN - 1, "夜开" if first else "夜续"))
            first = False
            st += WINDOW_MIN
    return wins


_WIN_CACHE = {}


def label_at(product, minute):
    """某分钟落在哪个时段窗；不在窗内 → 未知（不外推）。"""
    if product not in _WIN_CACHE:
        _WIN_CACHE[product] = build_windows(product)
    for s, e, lab in _WIN_CACHE[product]:
        if s <= minute <= e:
            return lab
    return "未知"


def locate_session(product, entry_min, exit_min):
    """验证时段与同日顺序。返回 (session, exit_min_normalized)。

    session = 'night' / 'day'。夜盘入场时 00:xx–02:xx 的出场视为次日（+1440）。
    入场不在任何交易段、出场早于入场、或跨越已知休市/段末 → 拒算（不跨已知缺段外推）。
    """
    bl = _blocks(product)
    day = [b for b in bl if not b[2]]
    night = [b for b in bl if b[2]]
    if entry_min >= 20 * 60:
        if not night:
            raise DiagError(f"{product} 无夜盘时段，入场 {min_to_hhmm(entry_min)} 不合法")
        s, e, _ = night[0]
        ex = exit_min if exit_min >= 20 * 60 else exit_min + 24 * 60
        if not (s <= entry_min <= e):
            raise DiagError(f"夜盘入场 {min_to_hhmm(entry_min)} 不在 {product} 夜盘段 {min_to_hhmm(s)}–{min_to_hhmm(e)}")
        if ex < entry_min:
            raise DiagError(f"出场 {min_to_hhmm(exit_min)} 早于入场 {min_to_hhmm(entry_min)}")
        if ex > e:
            raise DiagError(f"出场 {min_to_hhmm(exit_min)} 越过 {product} 夜盘段末 {min_to_hhmm(e)}（跨已知缺口）")
        return "night", ex
    for s, e, _ in day:
        if s <= entry_min <= e:
            if exit_min < entry_min:
                raise DiagError(f"出场 {min_to_hhmm(exit_min)} 早于入场 {min_to_hhmm(entry_min)}")
            if exit_min > e:
                raise DiagError(f"出场 {min_to_hhmm(exit_min)} 越过 {product} 日盘段末 {min_to_hhmm(e)}（跨已知休市）")
            return "day", exit_min
    raise DiagError(f"入场 {min_to_hhmm(entry_min)} 不在 {product} 任何交易段（休市/缺口）")


# ------------------------------------------------------------------ 读入与校验
def _num(row, col, lineno, allow_neg=True):
    v = row.get(col)
    if v is None or str(v).strip() == "":
        raise DiagError(f"第 {lineno} 行 {col} 缺失")
    try:
        x = float(str(v).strip())
    except ValueError:
        raise DiagError(f"第 {lineno} 行 {col} 不是数值：{v!r}")
    if not math.isfinite(x):
        raise DiagError(f"第 {lineno} 行 {col} 非有限：{v!r}")
    if not allow_neg and x < 0:
        raise DiagError(f"第 {lineno} 行 {col} 为负：{v!r}")
    return x


def read_trades(path, filters=None):
    """读 CSV → (rows, anomalies, meta)。拒非法/重复/混用；未知时段与核对偏差记 anomalies。"""
    filters = filters or {}
    if not os.path.exists(path):
        raise DiagError(f"找不到输入：{path}")
    with open(path, encoding="utf-8-sig", newline="") as fh:
        rd = csv.DictReader(fh)
        if rd.fieldnames is None:
            raise DiagError("输入为空（无表头）")
        cols = [ALIAS.get(c.strip(), c.strip()) for c in rd.fieldnames]
        raw = []
        for r in rd:
            raw.append({ALIAS.get(k.strip(), k.strip()): v for k, v in r.items() if k is not None})
    miss = [c for c in REQ_COLS if c not in cols]
    if miss:
        raise DiagError(f"缺少必填列：{miss}（已有列：{cols}）")
    has_id = "id" in cols
    research = "gross_raw" in cols and "net_raw" in cols

    # 筛选
    def keep(r):
        for k in ("sample", "strategy", "rule", "product", "contract"):
            if filters.get(k) and str(r.get(k, "")).strip() != filters[k]:
                return False
        d = str(r.get("trading_date", "")).strip()
        if filters.get("date_from") and d < filters["date_from"]:
            return False
        if filters.get("date_to") and d > filters["date_to"]:
            return False
        return True

    rows_in = [r for r in raw if keep(r)]
    if not rows_in:
        raise DiagError("筛选后没有成交行（检查 --sample/--strategy/--rule/--product/--contract/--date-*）")

    # 拒混：筛选后仍多于一种 sample/strategy/rule 组合 → 拒算
    for k in ("sample", "strategy", "rule"):
        if k in cols:
            vals = sorted({str(r.get(k, "")).strip() for r in rows_in})
            if len(vals) > 1:
                raise DiagError(f"{k} 列有 {len(vals)} 种取值 {vals[:6]}…：请用 --{k} 指定单一取值（防混策略/规则）")

    rows, anomalies = [], []
    seen_id, seen_key = {}, {}
    for i, r in enumerate(rows_in, start=2):   # 行号：表头为 1
        product = str(r.get("product", "")).strip().upper()
        if product not in PRODUCT_BLOCKS:
            raise DiagError(f"第 {i} 行 未知品种：{r.get('product')!r}")
        date = str(r.get("trading_date", "")).strip().replace("-", "")
        try:
            _dt.datetime.strptime(date, "%Y%m%d")
        except ValueError:
            raise DiagError(f"第 {i} 行 trading_date 不是合法 YYYYMMDD：{r.get('trading_date')!r}")
        if len(date) != 8:
            raise DiagError(f"第 {i} 行 trading_date 不是 8 位：{r.get('trading_date')!r}")
        contract = str(r.get("contract", "")).strip().upper()
        if not contract:
            raise DiagError(f"第 {i} 行 contract 为空")
        m = _CONTRACT_CODE.match(contract)
        if not m:
            raise DiagError(f"第 {i} 行 contract 需形如 IF2612.CFE：{r.get('contract')!r}")
        if m.group(1).upper() != product:
            raise DiagError(f"第 {i} 行 contract {contract} 与 product {product} 不一致（合约品种须与 product 相同）")
        e_min = hhmm_to_min(r.get("entry_time"), f"第 {i} 行 entry_time")
        x_min = hhmm_to_min(r.get("exit_time"), f"第 {i} 行 exit_time")
        session, x_norm = locate_session(product, e_min, x_min)
        lots_raw = str(r.get("lots", "")).strip()
        if not lots_raw.isdigit() or int(lots_raw) < 1:
            raise DiagError(f"第 {i} 行 lots 需为正整数：{r.get('lots')!r}")
        lots = int(lots_raw)
        gross = _num(r, "gross", i)
        fo = _num(r, "fee_open", i, allow_neg=False)
        fc = _num(r, "fee_close", i, allow_neg=False)
        slip = _num(r, "slippage", i, allow_neg=False)
        direction = str(r.get("direction", "")).strip()
        if direction not in ("", "1", "-1", "long", "short"):
            raise DiagError(f"第 {i} 行 direction 只接受 1/-1/long/short：{direction!r}")
        direction = {"long": "1", "short": "-1", "": ""}.get(direction, direction)
        rid = str(r.get("id", "")).strip() if has_id else ""
        if has_id and not rid:
            raise DiagError(f"第 {i} 行 id 为空")
        key = (contract, date, min_to_hhmm(e_min), min_to_hhmm(x_norm), direction, lots)
        if rid:
            if rid in seen_id:
                raise DiagError(f"重复 id：{rid}（第 {seen_id[rid]} 与第 {i} 行）")
            seen_id[rid] = i
        if key in seen_key:
            raise DiagError(f"疑似重复成交（{contract} {date} {key[2]}→{key[3]} {lots} 手）：第 {seen_key[key]} 与第 {i} 行")
        seen_key[key] = i

        gross_used, net_used, net_err = gross, None, None
        if research:
            gr = _num(r, "gross_raw", i)
            nr = _num(r, "net_raw", i)
            gross_used, net_used = gr, nr
            net_err = nr - (gr - fo - fc - slip)
            if abs(net_err) > MONEY_TOL:
                raise DiagError(f"第 {i} 行 研究口径不自洽：net_raw − (gross_raw − 两费 − 滑点) = {net_err:.4f} > {MONEY_TOL}")
        else:
            net_used = gross - fo - fc - slip

        e_lab = label_at(product, e_min)
        x_lab = label_at(product, x_norm if x_norm < 24 * 60 else x_norm - 24 * 60)
        row = dict(sample=str(r.get("sample", "")).strip(), strategy=str(r.get("strategy", "")).strip(),
                   rule=str(r.get("rule", "")).strip(), id=rid, product=product, contract=contract,
                   trading_date=date, session=session, entry_time=min_to_hhmm(e_min),
                   exit_time=min_to_hhmm(x_norm), lots=lots, gross=gross_used, gross_col=gross,
                   fee_open=fo, fee_close=fc, fee=fo + fc, slippage=slip, net=net_used,
                   net_err=net_err, exit_reason=str(r.get("exit_reason", "")).strip(),
                   direction=direction, entry_label=e_lab, exit_label=x_lab,
                   month=date[:6], research=research)
        rows.append(row)
        if e_lab == "未知" or x_lab == "未知":
            anomalies.append(dict(lineno=i, id=rid, contract=contract, trading_date=date,
                                  entry_time=row["entry_time"], exit_time=row["exit_time"],
                                  entry_label=e_lab, exit_label=x_lab,
                                  reason="时段未知（超出原 15 分钟窗口径或落在休市/23:00 之后），已计入「未知」组，不外推"))
    meta = dict(input=os.path.abspath(path), n_rows_file=len(raw), n_rows_used=len(rows),
                has_id=has_id, research_mode=research,
                filters={k: v for k, v in filters.items() if v})
    return rows, anomalies, meta


# ------------------------------------------------------------------ 汇总
def _mdd(daily):
    cum = peak = mdd = 0.0
    for d in sorted(daily):
        cum += daily[d]
        peak = max(peak, cum)
        mdd = max(mdd, peak - cum)
    return mdd, cum


def _agg(rows, view):
    n = len(rows)
    if n == 0:
        return None
    gross = sum(r["gross"] for r in rows)
    fee = sum(r["fee"] for r in rows)
    slip = sum(r["slippage"] for r in rows)
    net = sum(r["net"] for r in rows)
    posg = sum(max(r["gross"], 0.0) for r in rows)
    daily = defaultdict(float)
    monthly = defaultdict(float)
    for r in rows:
        daily[r["trading_date"]] += r["net"]
        monthly[r["month"]] += r["net"]
    mdd, _ = _mdd(daily)
    days = len({r["trading_date"] for r in rows})
    months = sorted(monthly)
    posm = sum(1 for m in months if monthly[m] > 0)
    out = dict(view=view, n=n, days=days, lots=sum(r["lots"] for r in rows),
               gross=round(gross, 2), pos_gross=round(posg, 2), fee=round(fee, 2),
               slippage=round(slip, 2), net=round(net, 2),
               net_per_trade=round(net / n, 2),
               win_rate=round(sum(1 for r in rows if r["net"] > 0) / n, 4),
               fee_over_posgross=(round(fee / posg, 4) if posg > 0 else ""),
               n_gross_win=sum(1 for r in rows if r["gross"] > 0),
               gross_win_net_loss=sum(1 for r in rows if r["gross"] > 0 and r["net"] < 0),
               stops=sum(1 for r in rows if r["exit_reason"].startswith(STOP_PREFIX)),
               max_dd_daily=round(mdd, 2), months=len(months), pos_months=posm,
               worst_month_net=round(min(monthly.values()), 2), best_month_net=round(max(monthly.values()), 2),
               small_sample=("小样本" if (n < 30 or days < 5) else ""))
    return out


def summarize(rows, keys_extra=()):
    """按 view × (sample/strategy) × 时段 × 品种及 ALL 汇总；并出月度表。"""
    groups, monthly = [], []
    views = (("entry", "entry_label"), ("exit", "exit_label"))
    combos = sorted({(r["sample"], r["strategy"], r["rule"]) for r in rows})
    for (sa, st, ru) in combos:
        sub = [r for r in rows if (r["sample"], r["strategy"], r["rule"]) == (sa, st, ru)]
        prods = sorted({r["product"] for r in sub})
        for view, field in views:
            for lab in LABEL_ORDER:
                lx = [r for r in sub if r[field] == lab]
                if not lx:
                    continue
                for prod in prods + ["ALL"]:
                    px = lx if prod == "ALL" else [r for r in lx if r["product"] == prod]
                    a = _agg(px, view)
                    if a is None:
                        continue
                    a.update(sample=sa, strategy=st, rule=ru, label=lab, product=prod)
                    groups.append(a)
                mm = defaultdict(list)
                for r in lx:
                    mm[r["month"]].append(r)
                for m in sorted(mm):
                    a = _agg(mm[m], view)
                    a.update(sample=sa, strategy=st, rule=ru, label=lab, month=m)
                    monthly.append(a)
    return groups, monthly


GROUP_COLS = ["view", "sample", "strategy", "rule", "label", "product", "n", "days", "lots", "gross", "pos_gross", "fee",
              "slippage", "net", "net_per_trade", "win_rate", "fee_over_posgross", "n_gross_win",
              "gross_win_net_loss", "stops", "max_dd_daily", "months", "pos_months", "worst_month_net",
              "best_month_net", "small_sample"]
MONTH_COLS = ["view", "sample", "strategy", "rule", "label", "month", "n", "days", "lots", "gross", "pos_gross", "fee",
              "slippage", "net", "net_per_trade", "win_rate", "fee_over_posgross", "gross_win_net_loss",
              "stops", "max_dd_daily", "small_sample"]
ANOM_COLS = ["lineno", "id", "contract", "trading_date", "entry_time", "exit_time", "entry_label",
             "exit_label", "reason"]


def write_csv(path, rows, cols):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


# ------------------------------------------------------------------ 自检（坏输入）
def _mk(path, header, rows):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)
    return path


def selftest(outdir=None):
    H = ["id", "product", "trading_date", "contract", "entry_time", "exit_time", "lots", "gross",
         "fee_open", "fee_close", "slippage", "exit_reason", "direction"]
    ok = ["1", "RB", "20260702", "RB2610.SHF", "21:01", "21:05", "1", "-300", "3.1", "3.1", "20", "stop", "1"]
    ok2 = ["2", "RB", "20260702", "RB2610.SHF", "14:46", "15:00", "1", "120", "3.1", "3.1", "20", "expiry", "1"]
    ok3 = ["3", "IF", "20261021", "IF2612.CFE", "09:31", "09:40", "1", "-600", "11.0", "110.0", "12", "stop", "-1"]
    cases = []
    with tempfile.TemporaryDirectory() as td:
        def run(name, header, rows, expect, filt=None, check=None):
            p = _mk(os.path.join(td, name + ".csv"), header, rows)
            try:
                rr, an, meta = read_trades(p, filt or {})
                got = "ok"
                detail = f"rows={len(rr)} anom={len(an)}"
                if check:
                    detail = check(rr, an, meta) or detail
            except DiagError as exc:
                got = "error"
                detail = str(exc)[:150]
            passed = (got == expect) if expect in ("ok", "error") else (got == "ok" and expect in detail)
            cases.append(dict(test=name, expect=expect, got=got, pass_="PASS" if passed else "FAIL", detail=detail))
            return got, detail

        g, _ = run("valid_sample_labels", H, [ok, ok2, ok3], "ok",
                   check=lambda rr, an, m: f"labels={[(r['entry_label'], r['exit_label'], round(r['net'], 2)) for r in rr]}")
        run("missing_column", [c for c in H if c != "gross"], [ok[:7] + ok[8:]], "error")
        run("nan_gross", H, [ok[:7] + ["nan"] + ok[8:]], "error")
        run("inf_slippage", H, [ok[:10] + ["inf"] + ok[11:]], "error")
        run("text_lots", H, [ok[:6] + ["1.5"] + ok[7:]], "error")
        run("zero_lots", H, [ok[:6] + ["0"] + ok[7:]], "error")
        run("negative_fee", H, [ok[:8] + ["-1"] + ok[9:]], "error")
        run("dup_id", H, [ok, ok], "error")
        run("dup_key_no_id", H[1:], [ok[1:], ok[1:]], "error")
        run("unknown_product", H, [["1", "ZZ", "20260702", "ZZ2610.X", "21:01", "21:05", "1", "-300", "3", "3", "20", "stop", "1"]], "error")
        run("bad_date", H, [["1", "RB", "20260230", "RB2610.SHF", "21:01", "21:05", "1", "-300", "3", "3", "20", "stop", "1"]], "error")
        run("bad_time", H, [["1", "RB", "20260702", "RB2610.SHF", "24:10", "21:05", "1", "-300", "3", "3", "20", "stop", "1"]], "error")
        run("exit_before_entry", H, [["1", "RB", "20260702", "RB2610.SHF", "10:00", "09:40", "1", "-300", "3", "3", "20", "stop", "1"]], "error")
        run("cross_lunch_break", H, [["1", "RB", "20260702", "RB2610.SHF", "11:25", "13:35", "1", "-300", "3", "3", "20", "stop", "1"]], "error")
        run("entry_in_break", H, [["1", "RB", "20260702", "RB2610.SHF", "10:20", "10:25", "1", "-300", "3", "3", "20", "stop", "1"]], "error")
        run("night_entry_after_2300_unknown", H, [["1", "CU", "20260702", "CU2608.SHF", "23:30", "00:10", "1", "-300", "3", "3", "20", "stop", "1"]], "ok",
            check=lambda rr, an, m: f"entry={rr[0]['entry_label']} exit={rr[0]['exit_label']} anom={len(an)}")
        run("exit_after_2300_unknown", H, [["1", "CU", "20260702", "CU2608.SHF", "22:50", "23:05", "1", "-300", "3", "3", "20", "stop", "1"]], "ok",
            check=lambda rr, an, m: f"entry={rr[0]['entry_label']} exit={rr[0]['exit_label']} anom={len(an)}")
        run("night_cross_midnight_ok", H, [["1", "CU", "20260702", "CU2608.SHF", "21:01", "00:30", "1", "-300", "3", "3", "20", "expiry", "1"]], "ok",
            check=lambda rr, an, m: f"session={rr[0]['session']} exit_norm={rr[0]['exit_time']} exit_lab={rr[0]['exit_label']}")
        mixed = [ok + ["recheck", "B0", "原版"], ok2 + ["new", "B0", "原版"]]
        run("mixed_sample_refused", H + ["sample", "strategy", "rule"], mixed, "error")
        run("mixed_filtered_ok", H + ["sample", "strategy", "rule"], mixed, "ok", filt={"sample": "recheck"})
        run("filter_no_match", H + ["sample", "strategy", "rule"], mixed, "error", filt={"sample": "zzz"})
        res = [ok + ["-300", "-326.2"], ok2 + ["120", "93.8"]]
        run("research_raw_mode", H + ["gross_raw", "net_raw"], res, "ok",
            check=lambda rr, an, m: f"net={[r['net'] for r in rr]} err={[round(r['net_err'], 4) for r in rr]} research={m['research_mode']}")
        run("research_raw_inconsistent", H + ["gross_raw", "net_raw"], [ok + ["-300", "-100"]], "error")
        run("user_mode_net_recomputed", H, [ok], "ok",
            check=lambda rr, an, m: f"net={rr[0]['net']} (gross-2fee-slip=-326.2)")
    if outdir:
        os.makedirs(outdir, exist_ok=True)
        write_csv(os.path.join(outdir, "selftest.csv"), cases, ["test", "expect", "got", "pass_", "detail"])
    return cases


# ------------------------------------------------------------------ CLI
def main(argv=None):
    ap = argparse.ArgumentParser(description="交易记录分时段诊断（纯标准库，独立运行）")
    ap.add_argument("--input")
    ap.add_argument("--outdir", default=".")
    ap.add_argument("--prefix", default="diag")
    ap.add_argument("--sample")
    ap.add_argument("--strategy")
    ap.add_argument("--rule")
    ap.add_argument("--product")
    ap.add_argument("--contract")
    ap.add_argument("--date-from", dest="date_from")
    ap.add_argument("--date-to", dest="date_to")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        cases = selftest(a.outdir)
        bad = [c for c in cases if c["pass_"] != "PASS"]
        print(f"selftest={len(cases)} pass={len(cases) - len(bad)}")
        for c in bad:
            print("FAIL", c)
        return 0 if not bad else 1
    if not a.input:
        ap.error("需要 --input 或 --selftest")
    filt = dict(sample=a.sample, strategy=a.strategy, rule=a.rule, product=a.product, contract=a.contract,
                date_from=a.date_from, date_to=a.date_to)
    try:
        rows, anom, meta = read_trades(a.input, filt)
    except DiagError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    groups, monthly = summarize(rows)
    os.makedirs(a.outdir, exist_ok=True)
    write_csv(os.path.join(a.outdir, a.prefix + "_groups.csv"), groups, GROUP_COLS)
    write_csv(os.path.join(a.outdir, a.prefix + "_monthly.csv"), monthly, MONTH_COLS)
    write_csv(os.path.join(a.outdir, a.prefix + "_anomalies.csv"), anom, ANOM_COLS)
    tot = _agg(rows, "entry")
    print(json.dumps(dict(meta=meta, total=tot, anomalies=len(anom)), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
