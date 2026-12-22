#!/usr/bin/env python3
"""replay.py — 离线回放器（纯标准库，工作区外可独立运行；固定退出模型，不是任意用户策略复现）。

来源：费用/信号接入/决策/退出路径/成交构建/顺序回放/指标沿用课题已核验的适配逻辑，
改为读显式输入目录 + 费率 CSV + 校准 JSON + 乘数步长表 + 时段画像表（都在本 Skill 的 data/ 或用户目录）。
规则逻辑（原版/Q/W/K/F/ALL/D）与课题冻结版本完全一致，不新增策略；
退出为固定模型（信号次根开盘入场，止损或 15 根到期，零量顺延下一根开盘），
**不能**用来复现任意用户自定义策略。

显式输入（--input 目录，均 UTF-8 CSV）：
  bars.csv          product,trading_date,contract,natural_date,minute,datetime,open,high,low,close,volume
                    （可含 session,window；minute 为 HHMMSS 或 HH:MM）
  dominant_prev.csv product,trading_date,prev_trading_date,contract
  contract_meta.csv product,trading_date,contract,underlying_symbol,contract_multiplier,trading_hours,is_trading
  calendar_used.csv trading_date,prev_trading_date,is_trade
  sessions.csv      product,trading_date,contract,session,window,start,end,natural_date,expected_minutes,
                    got_minutes,missing_minutes
另需显式给出：
  --fees        费率 CSV（contract,effective_from,effective_to,open,close_today,close_yesterday,
                source,evidence）；S 级（情景区间）须显式 --allow-scenario 才允许
  --calibration 校准 JSON（需含 products[品种][day|night]，可用 data/calibration.json）
  --products    乘数步长表（如 data/products.csv：contract_multiplier、observed_price_step_not_official_tick）
  --clock       时段画像（如 data/clock_profile.csv：15 分钟窗 → 标签/组；只覆盖到 23:00，之后明确拒绝）
信号：--signals FILE（信号契约：trading_date,contract,signal_minute,direction,stop_distance[,max_lots]，
未筛选，本脚本按合约/主力/时段/校准校验，坏行记录拒收原因）或 --strategy B0|R0（从完整段按
冻结候选规则精确生成）。

用法：
  python3 -B replay.py --input DIR --fees F --calibration C --products P --clock K \\
      (--signals S | --strategy B0|R0) --out OUTDIR [--sample new] [--allow-scenario] [--slip-steps 1]
输出：trades.csv（完整成交清单，兼容 diagnose.py）、summary.csv（规则×策略×品种/合计）、
      daily.csv（日净额）、counts.csv（跳过原因）、rejected.csv（信号拒收）、meta.json。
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
from collections import Counter, defaultdict
from decimal import Decimal, ROUND_HALF_UP

BPS = Decimal("0.0001")
SIGNAL_LOOKBACK = 5
MAX_HOLD = 15
WIDE_MULT = 1.5
FEE_SHARE = 0.25
RISK_BUDGET = Decimal(3000)
MAX_LOTS = 10
RULES_13 = ["原版", "Q", "W", "K", "F", "ALL", "D"]
OPEN_GROUPS = ("D_OPEN", "N_OPEN")
GROUPS = ("D_OPEN", "D_MID", "D_CLOSE", "N_OPEN", "N_REST")
REQUIRED = ["trading_date", "contract", "signal_minute", "direction", "stop_distance"]
OPTIONAL = ["max_lots"]
MIN_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
TOKEN_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*(bp|bps|yuan)\s*$", re.I)
NIGHT_START = 20 * 60


class ReplayError(Exception):
    pass


class SignalError(ReplayError):
    pass


class FeeError(ReplayError):
    pass


class CalibrationError(ReplayError):
    pass


class InputError(ReplayError):
    pass


# ---------------------------------------------------------------- 基础工具
def hhmm(minute):
    minute %= 24 * 60
    return f"{minute // 60:02d}:{minute % 60:02d}"


def parse_minute(text):
    m = MIN_RE.match(str(text).strip())
    if not m:
        return None
    hh, mm = int(m.group(1)), int(m.group(2))
    if hh > 23 or mm > 59:
        return None
    return hh * 60 + mm


def to_int(price, step):
    return int((Decimal(str(price)) / step).to_integral_value(rounding=ROUND_HALF_UP))


def vol_of(bar):
    return float(bar.get("volume") or 0)


def _read_csv(path, need, what):
    if not os.path.exists(path):
        raise InputError(f"找不到{what}：{path}")
    with open(path, encoding="utf-8-sig", newline="") as fh:
        rd = csv.DictReader(fh)
        cols = [c.strip() for c in (rd.fieldnames or [])]
        if not cols:
            raise InputError(f"{what}为空：{path}")
        miss = [c for c in need if c not in cols]
        if miss:
            raise InputError(f"{what}缺列 {miss}（{path}）")
        return [{k.strip(): (v.strip() if isinstance(v, str) else v) for k, v in r.items() if k is not None}
                for r in rd]


def _date8(text, what):
    s = str(text).strip().replace("-", "")
    if len(s) != 8 or not s.isdigit():
        raise InputError(f"{what} 不是 8 位日期：{text!r}")
    try:
        _dt.datetime.strptime(s, "%Y%m%d")
    except ValueError:
        raise InputError(f"{what} 非法日期：{text!r}")
    return s


def _parse_hhmmss(text, what):
    s = str(text).strip()
    if ":" in s:
        m = parse_minute(s)
        if m is None:
            raise InputError(f"{what} 时刻非法：{text!r}")
        return m
    if len(s) != 6 or not s.isdigit():
        raise InputError(f"{what} 时刻非法：{text!r}")
    hh, mm, ss = int(s[:2]), int(s[2:4]), int(s[4:])
    if hh > 23 or mm > 59 or ss != 0:
        raise InputError(f"{what} 时刻非法：{text!r}")
    return hh * 60 + mm


# ---------------------------------------------------------------- 显式外部表
def load_products(path):
    """乘数步长表（products.csv）：乘数 + 观测步长（非官方 tick）。"""
    rows = _read_csv(path, ["product", "contract_multiplier",
                            "observed_price_step_not_official_tick"], "乘数步长表")
    out = {}
    for i, r in enumerate(rows, start=2):
        p = r["product"].upper()
        if p in out:
            raise InputError(f"乘数步长表重复品种：{p}")
        try:
            mult = int(float(r["contract_multiplier"]))
            step = Decimal(str(r["observed_price_step_not_official_tick"]))
        except Exception:
            raise InputError(f"乘数步长表第 {i} 行乘数/步长非法")
        if mult <= 0 or step <= 0:
            raise InputError(f"乘数步长表第 {i} 行乘数/步长非正")
        out[p] = dict(multiplier=mult, step=step)
    if not out:
        raise InputError("乘数步长表为空")
    return out


def load_clock(path):
    """时段画像（clock_profile.csv）→ 标签/组 + 时段窗。"""
    rows = _read_csv(path, ["product", "clock_window", "group", "start_minute", "end_minute"], "时段表")
    labels, wins = defaultdict(dict), defaultdict(list)
    for i, r in enumerate(rows, start=2):
        p = r["product"].upper()
        g = r["group"]
        if g not in GROUPS:
            raise InputError(f"时段表第 {i} 行组标签非法：{g!r}")
        try:
            s, e = int(r["start_minute"]), int(r["end_minute"])
        except ValueError:
            raise InputError(f"时段表第 {i} 行 start/end 非整数")
        if e - s + 1 != 15:
            raise InputError(f"时段表第 {i} 行窗口不是 15 分钟：{s}-{e}")
        lab = f"{hhmm(s)}-{hhmm(e)}"
        if r["clock_window"] != lab:
            raise InputError(f"时段表第 {i} 行窗口名与起止不符：{r['clock_window']} vs {lab}")
        if any(s <= x <= e for x, _, _ in wins[p]):
            raise InputError(f"时段表 {p} 窗口重叠：{lab}")
        wins[p].append((s, e, g))
        for m in range(s, e + 1):
            labels[p][m] = (lab, g)
    if not labels:
        raise InputError("时段表为空")
    for p in wins:
        wins[p].sort()
    return labels, wins


def load_calibration(path):
    if not os.path.exists(path):
        raise CalibrationError(f"找不到校准文件：{path}")
    with open(path, encoding="utf-8") as fh:
        cal = json.load(fh)
    prods = cal.get("products")
    if not isinstance(prods, dict) or not prods:
        raise CalibrationError("校准文件缺 products")
    for p, v in prods.items():
        if not isinstance(v, dict) or not v:
            raise CalibrationError(f"校准文件 {p} 为空")
        for sess, cs in v.items():
            for k in ("thin_buckets", "median_prior5_volume", "p75_prior5_range_steps"):
                if k not in cs:
                    raise CalibrationError(f"校准文件缺 {p}/{sess}/{k}")
    return cal


# ---------------------------------------------------------------- 费率表
def parse_token(text, field):
    m = TOKEN_RE.match(str(text))
    if not m:
        raise FeeError(f"费率字段 {field} 无法解析：{text!r}")
    return ("bps" if m.group(2).lower() in ("bp", "bps") else "yuan", float(m.group(1)))


def load_fees(path):
    if not os.path.exists(path):
        raise FeeError(f"找不到费率表：{path}")
    with open(path, encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    out = []
    for i, r in enumerate(rows, start=2):
        for k in ("contract", "effective_from", "effective_to", "open", "close_today",
                  "close_yesterday", "source", "evidence"):
            if r.get(k) is None or str(r[k]).strip() == "":
                raise FeeError(f"费率表第 {i} 行缺项：{k}")
        frm, to = r["effective_from"].replace("-", ""), r["effective_to"].replace("-", "")
        for d in (frm, to):
            if len(d) != 8 or not d.isdigit():
                raise FeeError(f"费率表第 {i} 行有效期不是 8 位日期：{d}")
            try:
                _dt.datetime.strptime(d, "%Y%m%d")
            except ValueError:
                raise FeeError(f"费率表第 {i} 行有效期非法：{d}")
        if frm > to:
            raise FeeError(f"费率表第 {i} 行有效期逆序：{frm}>{to}")
        if r["evidence"] not in ("H", "S", "C"):
            raise FeeError(f"费率表第 {i} 行证据级别非法：{r['evidence']}")
        out.append(dict(contract=r["contract"].strip().upper(), frm=frm, to=to,
                        open=parse_token(r["open"], "open"),
                        close_today=parse_token(r["close_today"], "close_today"),
                        close_yesterday=parse_token(r["close_yesterday"], "close_yesterday"),
                        source=r["source"], evidence=r["evidence"]))
    if not out:
        raise FeeError("费率表为空")
    return out


def resolve_fee(table, prod, contract, date, allow_scenario=False):
    hits = [r for r in table
            if r["contract"] in (contract.upper(), prod) and r["frm"] <= date <= r["to"]]
    if not hits:
        raise FeeError(f"无生效费率：{contract} {date}（缺项或超期，不沿用现行）")
    if len(hits) > 1:
        raise FeeError(f"费率表冲突：{contract} {date} 命中 {len(hits)} 行")
    r = hits[0]
    if r["evidence"] == "S" and not allow_scenario:
        raise FeeError(f"S 级情景费率需显式允许：{contract} {date}")
    return r


def fee_amount(spec, price, mult, lots):
    kind, rate = spec
    if kind == "bps":
        return float(Decimal(str(price)) * Decimal(mult) * Decimal(lots)
                     * Decimal(str(rate)) * BPS)
    return float(Decimal(str(rate)) * Decimal(lots))


# ---------------------------------------------------------------- 上下文加载（替换 04 的 load_context）
def load_context(indir, fees_path, cal_path, products_path, clock_path, allow_scenario=False):
    products = load_products(products_path)
    labels, wins = load_clock(clock_path)
    cal = load_calibration(cal_path)

    # 合约表
    meta, meta_rows, meta_keys = {}, [], set()
    for i, r in enumerate(_read_csv(os.path.join(indir, "contract_meta.csv"),
                                    ["product", "trading_date", "contract", "underlying_symbol",
                                     "contract_multiplier", "trading_hours", "is_trading"],
                                    "合约表"), start=2):
        p = r["product"].upper()
        td = _date8(r["trading_date"], f"合约表第 {i} 行 trading_date")
        c = r["contract"].upper()
        if p not in products:
            raise InputError(f"合约表第 {i} 行品种无乘数步长：{p}")
        if r["underlying_symbol"].upper() != p:
            raise InputError(f"合约表第 {i} 行 underlying_symbol 与 product 不符：{r['underlying_symbol']}")
        if str(r["is_trading"]).strip() not in ("1", "True", "true"):
            raise InputError(f"合约表第 {i} 行 is_trading 非 1：{r['is_trading']}")
        try:
            mult = int(float(r["contract_multiplier"]))
        except Exception:
            raise InputError(f"合约表第 {i} 行 contract_multiplier 非法")
        if mult != products[p]["multiplier"]:
            raise InputError(f"合约表第 {i} 行乘数 {mult} 与乘数步长表 {products[p]['multiplier']} 不符：{c}")
        blocks = _blocks(r["trading_hours"], f"合约表第 {i} 行 trading_hours")
        cmins = set()
        for s, e, _ in blocks:
            cmins.update(m % 1440 for m in range(s, e + 1))
        miss = [m for m in labels[p] if m not in cmins]
        if miss:
            raise InputError(f"合约表第 {i} 行交易时段未覆盖时段表窗（首缺 {hhmm(miss[0])}）：{c}")
        key = (p, td, c)
        if key in meta_keys:
            raise InputError(f"合约表重复行：{key}")
        meta_keys.add(key)
        meta[c] = dict(symbol=c, underlying_symbol=p, contract_multiplier=mult,
                       trading_hours=r["trading_hours"], is_trading=1,
                       margin_rate=r.get("margin_rate", ""), product=p, trading_date=td)
        meta_rows.append(key)
    if not meta:
        raise InputError("合约表为空")

    # 交易日历
    cal_rows = _read_csv(os.path.join(indir, "calendar_used.csv"),
                         ["trading_date", "prev_trading_date", "is_trade"], "交易日历")
    calendar = {}
    for i, r in enumerate(cal_rows, start=2):
        td = _date8(r["trading_date"], f"日历第 {i} 行 trading_date")
        pv = _date8(r["prev_trading_date"], f"日历第 {i} 行 prev_trading_date")
        if str(r["is_trade"]).strip() not in ("1", "True", "true"):
            raise InputError(f"日历第 {i} 行 is_trade 非 1：{td}")
        if not (pv < td):
            raise InputError(f"日历第 {i} 行前一交易日不早于交易日：{pv}/{td}")
        if td in calendar:
            raise InputError(f"日历重复交易日：{td}")
        calendar[td] = pv
    if not calendar:
        raise InputError("交易日历为空")

    # 前交易日主力
    dom_rows = _read_csv(os.path.join(indir, "dominant_prev.csv"),
                         ["product", "trading_date", "prev_trading_date", "contract"], "主力映射")
    dominant = {}
    for i, r in enumerate(dom_rows, start=2):
        p = r["product"].upper()
        td = _date8(r["trading_date"], f"主力表第 {i} 行 trading_date")
        pv = _date8(r["prev_trading_date"], f"主力表第 {i} 行 prev_trading_date")
        c = r["contract"].upper()
        if p not in products:
            raise InputError(f"主力表第 {i} 行品种无乘数步长表：{p}")
        if td not in calendar:
            raise InputError(f"主力表第 {i} 行交易日不在日历：{td}")
        if calendar[td] != pv:
            raise InputError(f"主力表第 {i} 行 prev_trading_date {pv} 与日历 {calendar[td]} 不符")
        if (p, td, c) not in meta_keys:
            raise InputError(f"主力表第 {i} 行合约不在该交易日合约表：{p} {td} {c}")
        if meta[c]["underlying_symbol"] != p:
            raise InputError(f"主力表第 {i} 行合约品种不符：{c}")
        if (p, td) in dominant:
            raise InputError(f"主力表重复 品种×交易日：{(p, td)}")
        dominant[(p, td)] = c
    if not dominant:
        raise InputError("主力映射为空")
    rolls = 0
    by_prod = defaultdict(dict)
    for (p, td), c in dominant.items():
        by_prod[p][td] = c
    for p, m in by_prod.items():
        for td in sorted(m):
            prev_td = calendar[td]
            if prev_td in m and m[prev_td] != m[td]:
                rolls += 1

    # 会话表（段清单）
    sess_rows = _read_csv(os.path.join(indir, "sessions.csv"),
                          ["product", "trading_date", "contract", "session", "window", "start", "end",
                           "natural_date", "expected_minutes", "got_minutes", "missing_minutes"], "会话表")
    sess = defaultdict(list)
    for i, r in enumerate(sess_rows, start=2):
        p = r["product"].upper()
        td = _date8(r["trading_date"], f"会话表第 {i} 行 trading_date")
        c = r["contract"].upper()
        if (p, td, c) not in meta_keys:
            raise InputError(f"会话表第 {i} 行合约不在合约表：{p} {td} {c}")
        s, e = parse_minute(r["start"]), parse_minute(r["end"])
        if s is None or e is None or e < s:
            raise InputError(f"会话表第 {i} 行起止非法：{r['start']}-{r['end']}")
        nd = _date8(r["natural_date"], f"会话表第 {i} 行 natural_date")
        if r["session"] not in ("day", "night"):
            raise InputError(f"会话表第 {i} 行 session 非法：{r['session']}")
        want_nd = calendar[td] if (r["session"] == "night" and s >= NIGHT_START) else td
        if nd != want_nd:
            raise InputError(f"会话表第 {i} 行 natural_date 与交易日不符（夜盘归前一交易日）：{nd} 应={want_nd}")
        try:
            exp, got, mis = int(r["expected_minutes"]), int(r["got_minutes"]), int(r["missing_minutes"])
        except ValueError:
            raise InputError(f"会话表第 {i} 行分钟数非整数")
        if exp != got or mis != 0 or exp != e - s + 1:
            raise InputError(f"会话表第 {i} 行分钟数不完整：expected={exp} got={got} missing={mis}")
        if not str(r["window"]).strip():
            raise InputError(f"会话表第 {i} 行 window 为空")
        if s not in labels[p] or labels[p][s][0].split("-")[0] != hhmm(s):
            raise InputError(f"会话表第 {i} 行起点 {hhmm(s)} 不是时段表窗起点")
        if e not in labels[p] or labels[p][e][0].split("-")[1] != hhmm(e):
            raise InputError(f"会话表第 {i} 行终点 {hhmm(e)} 不是时段表窗终点")
        for m in range(s, e + 1):
            if m not in labels[p]:
                raise InputError(f"会话表第 {i} 行 {hhmm(m)} 不在时段表（休市/缺口）")
        if r["session"] != ("night" if labels[p][s][1].startswith("N") else "day"):
            raise InputError(f"会话表第 {i} 行 session 与时段表组不符")
        sess[(p, td, c)].append((s, e, str(r["window"]).strip()))

    # 分钟数据
    bars_rows = _read_csv(os.path.join(indir, "bars.csv"),
                          ["product", "trading_date", "contract", "natural_date", "minute", "datetime",
                           "open", "high", "low", "close", "volume"], "分钟数据")
    panel = defaultdict(dict)
    for i, r in enumerate(bars_rows, start=2):
        p = r["product"].upper()
        td = _date8(r["trading_date"], f"分钟数据第 {i} 行 trading_date")
        c = r["contract"].upper()
        if p not in products:
            raise InputError(f"分钟数据第 {i} 行品种无乘数步长表：{p}")
        if (p, td, c) not in meta_keys:
            raise InputError(f"分钟数据第 {i} 行合约不在该交易日合约表：{p} {td} {c}")
        if dominant.get((p, td)) != c:
            raise InputError(f"分钟数据第 {i} 行合约不是该交易日前交易日主力："
                             f"{p} {td} 应为 {dominant.get((p, td))}")
        m = _parse_hhmmss(r["minute"], f"分钟数据第 {i} 行 minute")
        nd = _date8(r["natural_date"], f"分钟数据第 {i} 行 natural_date")
        exp_nd = calendar[td] if m >= NIGHT_START else td
        if nd != exp_nd:
            raise InputError(f"分钟数据第 {i} 行自然日与交易日不符（含夜盘归属）：{c} {td} "
                             f"{hhmm(m)} natural={nd} 应={exp_nd}")
        dt = r["datetime"]
        if len(dt) < 16 or dt[10] not in (" ", "T") or dt[13] != ":":
            raise InputError(f"分钟数据第 {i} 行 datetime 非法：{dt!r}")
        if dt[:10].replace("-", "") != nd or dt[11:16] != hhmm(m):
            raise InputError(f"分钟数据第 {i} 行 datetime 与自然日/时刻不符：{dt}")
        lab = labels[p].get(m)
        if lab is None:
            if m > 23 * 60:
                raise InputError(f"分钟数据第 {i} 行 {hhmm(m)} 超出 23:00 时段表覆盖（明确拒绝）：{c} {td}")
            raise InputError(f"分钟数据第 {i} 行 {hhmm(m)} 不在时段表（休市/缺口）：{c} {td}")
        if r.get("session") and r["session"] != ("night" if lab[1].startswith("N") else "day"):
            raise InputError(f"分钟数据第 {i} 行 session 与时段组不符：{r['session']} vs {lab}")
        if r.get("window") and r["window"] != lab[0]:
            raise InputError(f"分钟数据第 {i} 行 window 与时段表不符：{r['window']} vs {lab[0]}")
        vals = {}
        for k in ("open", "high", "low", "close", "volume"):
            try:
                x = float(r[k])
            except Exception:
                raise InputError(f"分钟数据第 {i} 行 {k} 非数值：{r[k]!r}")
            if not math.isfinite(x):
                raise InputError(f"分钟数据第 {i} 行 {k} 非有限")
            vals[k] = x
        if vals["volume"] < 0:
            raise InputError(f"分钟数据第 {i} 行 volume 为负")
        for k in ("open", "high", "low", "close"):
            if vals[k] <= 0:
                raise InputError(f"分钟数据第 {i} 行 {k} 非正")
            q = Decimal(str(r[k])) / products[p]["step"]
            if q != q.to_integral_value():
                raise InputError(f"分钟数据第 {i} 行 {k}={r[k]} 不在步长 {products[p]['step']} 整数倍上")
        if vals["low"] > min(vals["open"], vals["close"]) or vals["high"] < max(vals["open"], vals["close"]) \
                or vals["high"] < vals["low"]:
            raise InputError(f"分钟数据第 {i} 行 OHLC 不自洽：{c} {td} {hhmm(m)}")
        cell = panel[(c, td)]
        if m in cell:
            raise InputError(f"分钟数据重复：{c} {td} {hhmm(m)}")
        cell[m] = dict(vals, datetime=dt, natural_date=nd, trading_date=td, symbol=c)

    # 段完整性：bars 的分钟集合 == 会话表窗口集合，且每窗连续 15 分钟
    want_keys = {(c, td) for (p, td), c in dominant.items()}
    got_keys = set(panel)
    if got_keys - want_keys:
        raise InputError(f"分钟数据出现主力映射之外的合约×交易日：{sorted(got_keys - want_keys)[:3]}")
    if want_keys - got_keys:
        raise InputError(f"主力映射的合约×交易日缺分钟数据：{sorted(want_keys - got_keys)[:3]}")
    for (c, td), cell in sorted(panel.items()):
        p = meta[c]["underlying_symbol"]
        key = (p, td, c)
        if key not in sess:
            raise InputError(f"缺会话表行（无法确认完整段）：{key}")
        need = set()
        for s, e, lab in sess[key]:
            w = set(range(s, e + 1))
            if w & need:
                raise InputError(f"会话表窗口重叠：{key} {lab}")
            need |= w
        got = set(cell)
        if got != need:
            miss = sorted(need - got)
            extra = sorted(got - need)
            raise InputError(f"分钟不完整：{c} {td} 缺 {len(miss)}"
                             f"（首 {hhmm(miss[0]) if miss else '-'}），多 {len(extra)}"
                             f"（首 {hhmm(extra[0]) if extra else '-'}）")
    # 会话表里不应有多余的 (product, td, contract)
    for key in sess:
        if (key[2], key[1]) not in panel:
            raise InputError(f"会话表有分钟数据不存在的键：{key}")

    segments = build_segments(panel, products, {c: meta[c]["underlying_symbol"] for c in meta})
    dom_by_pd = {(seg["product"], seg["trading_date"]): seg["contract"] for seg in segments}
    if dom_by_pd != dominant:
        for k in sorted(set(dom_by_pd) | set(dominant)):
            if dom_by_pd.get(k) != dominant.get(k):
                raise InputError(f"主力映射与分钟段不符：{k} 映射={dominant.get(k)} 段={dom_by_pd.get(k)}")
    index = {}
    for si, seg in enumerate(segments):
        for i, m in enumerate(seg["minutes"]):
            index[(seg["contract"], seg["trading_date"], m)] = (si, i)
    vol_map = {}
    for seg in segments:
        for m, b in zip(seg["minutes"], seg["bars"]):
            vol_map[(seg["contract"], seg["trading_date"], hhmm(m))] = vol_of(b)
    th = {}
    for c, m in meta.items():
        th.setdefault(m["underlying_symbol"], m["trading_hours"])
    ctx = dict(meta=meta, products={p: dict(step=v["step"], multiplier=v["multiplier"],
                                            trading_hours=th.get(p, ""))
                                    for p, v in products.items()},
               steps={p: v["step"] for p, v in products.items()},
               labels=labels, cal=cal, segments=segments, index=index, dominant=dominant,
               vol_map=vol_map, rolls=rolls, calendar=calendar, windows=wins)
    # 费率表先行整体校验（格式），并在回放中逐笔解析有效期
    ctx["fee_table"] = load_fees(fees_path)
    return ctx


def _blocks(text, what):
    out = []
    for block in str(text or "").split(","):
        block = block.strip()
        if "-" not in block:
            raise InputError(f"{what} 含非法段：{block!r}")
        a, b = block.split("-", 1)
        s, e = parse_minute(a), parse_minute(b)
        if s is None or e is None:
            raise InputError(f"{what} 时段非法：{block!r}")
        if e <= s:
            e += 24 * 60
        out.append((s, e, s >= NIGHT_START))
    if not out:
        raise InputError(f"{what} 为空")
    return out


def build_segments(panel, products, prod_of=None):
    def sess_key(m):
        return (0 if m >= NIGHT_START else 1, m)
    segs = []
    order = list(products.keys())
    for (sym, td), by_min in panel.items():
        prod = (prod_of or {}).get(sym) or sym[:2]
        cur = []
        for m in sorted(by_min, key=sess_key):
            if cur and m != cur[-1] + 1:
                segs.append(_seg(prod, td, sym, cur, by_min))
                cur = []
            cur.append(m)
        if cur:
            segs.append(_seg(prod, td, sym, cur, by_min))
    segs.sort(key=lambda s: (order.index(s["product"]) if s["product"] in order else 99,
                             s["trading_date"], s["start"]))
    return segs


def _seg(prod, td, sym, minutes, by_min):
    bars = [by_min[m] for m in minutes]
    return dict(product=prod, trading_date=td, contract=sym, minutes=list(minutes),
                bars=bars, n=len(bars), start=minutes[0], end=minutes[-1])


# ---------------------------------------------------------------- 信号读取 + 冻结候选
def read_signal_rows(path):
    if not os.path.exists(path):
        raise SignalError(f"找不到信号文件：{path}")
    with open(path, encoding="utf-8-sig", newline="") as fh:
        rd = csv.reader(fh)
        header = next(rd, None)
        if header is None or not any(h.strip() for h in header):
            raise SignalError("信号文件为空（没有表头）")
        cols = [c.strip() for c in header]
        if len(set(cols)) != len(cols):
            raise SignalError(f"表头有重复列名：{cols}")
        miss = [c for c in REQUIRED if c not in cols]
        if miss:
            raise SignalError(f"缺少必需列：{miss}")
        extra = [c for c in cols if c not in REQUIRED + OPTIONAL]
        if extra:
            raise SignalError(f"出现未定义列：{extra}")
        rows = []
        for ln, fields in enumerate(rd, start=2):
            if not fields or all(not f.strip() for f in fields):
                continue
            if [f.strip() for f in fields] == cols:
                raise SignalError(f"第 {ln} 行是重复表头")
            if len(fields) != len(cols):
                raise SignalError(f"第 {ln} 行字段数 {len(fields)} != {len(cols)}")
            rows.append((ln, dict(zip(cols, [f.strip() for f in fields]))))
    if not rows:
        raise SignalError("信号文件只有表头")
    return rows


def iter_candidates(seg, strategy):
    """冻结候选规则（B0 收盘严格破前 5 根；R0 破一边后收回区间内）。"""
    bars, n = seg["bars"], seg["n"]
    for i in range(5, n - 1):
        prev = bars[i - 5:i]
        hi = max(float(b["high"]) for b in prev)
        lo = min(float(b["low"]) for b in prev)
        if hi <= lo:
            continue
        cl = float(bars[i]["close"])
        if strategy == "B0":
            if cl > hi:
                d = 1
            elif cl < lo:
                d = -1
            else:
                continue
        elif strategy == "R0":
            if not (lo < cl < hi):
                continue
            broke_lo = float(bars[i]["low"]) < lo
            broke_hi = float(bars[i]["high"]) > hi
            if broke_lo == broke_hi:
                continue
            d = 1 if broke_lo else -1
        else:
            raise SignalError(f"未知冻结策略：{strategy}")
        yield dict(signal_index=i, direction=d, prior5_high=hi, prior5_low=lo)


def gen_signal_rows(ctx, strategy):
    rows = []
    for seg in ctx["segments"]:
        step = ctx["steps"][seg["product"]]
        for c in iter_candidates(seg, strategy):
            dist_i = to_int(c["prior5_high"], step) - to_int(c["prior5_low"], step)
            rows.append((len(rows) + 2, dict(
                trading_date=seg["trading_date"], contract=seg["contract"],
                signal_minute=hhmm(seg["minutes"][c["signal_index"]]),
                direction=str(c["direction"]), stop_distance=str(Decimal(dist_i) * step))))
    if not rows:
        raise SignalError("完整段上没有生成任何候选信号")
    return rows


def ingest_rows(rows, ctx, allow_scenario=False):
    parsed, decisions = {}, []
    for ln, raw in rows:
        reason, info = field_check(raw, ctx)
        decisions.append(dict(line=ln, status="rejected" if reason else "accepted", reason=reason))
        if not reason:
            parsed[ln] = info
    groups = defaultdict(list)
    for ln, info in parsed.items():
        groups[(info["td"], info["contract"], info["minute"])].append(ln)
    for key, lns in groups.items():
        lns.sort()
        sigs = {(parsed[x]["direction"], parsed[x]["dist_i"], parsed[x]["max_lots"]) for x in lns}
        if len(sigs) > 1:
            for x in lns:
                parsed.pop(x, None)
                mark(decisions, x, "冲突信号组：整组拒收")
        elif len(lns) > 1:
            for x in lns[1:]:
                parsed.pop(x, None)
                mark(decisions, x, "重复信号：保留首行")
    accepted = []
    for ln in sorted(parsed):
        info = parsed[ln]
        hit = ctx["index"].get((info["contract"], info["td"], info["minute"]))
        if hit is None:
            mark(decisions, ln, "信号时点不在该合约当日的交易段内（分钟缺失）")
            continue
        si, i = hit
        seg = ctx["segments"][si]
        if i < SIGNAL_LOOKBACK:
            mark(decisions, ln, f"前 {SIGNAL_LOOKBACK} 根不足")
            continue
        if i + 1 >= seg["n"]:
            mark(decisions, ln, "段内无下一根，无法次根开盘入场")
            continue
        accepted.append(build_record(ctx, si, i, info["direction"], info["dist_i"],
                                     info["max_lots"], rid=ln, allow_scenario=allow_scenario))
    accepted.sort(key=lambda r: (r["seg_idx"], r["c"]["signal_index"]))
    return accepted, decisions


def ingest(path, ctx, allow_scenario=False):
    return ingest_rows(read_signal_rows(path), ctx, allow_scenario)


def mark(decisions, ln, reason):
    for d in decisions:
        if d["line"] == ln:
            d["status"], d["reason"] = "rejected", reason


def field_check(raw, ctx):
    td = str(raw.get("trading_date", "")).replace("-", "")
    if len(td) != 8 or not td.isdigit():
        return "trading_date 不是 8 位日期", None
    try:
        _dt.datetime.strptime(td, "%Y%m%d")
    except ValueError:
        return f"trading_date 不是合法日期：{raw.get('trading_date')!r}", None
    contract = str(raw.get("contract", "")).upper()
    if contract not in ctx["meta"]:
        return f"未知合约：{contract}（不在合约表）", None
    prod = ctx["meta"][contract].get("underlying_symbol") or contract[:2]
    if prod not in ctx["products"]:
        return f"未知品种：{prod}（无步长/乘数元数据）", None
    expected = ctx["dominant"].get((prod, td))
    if expected is None:
        return f"该合约当日不在样本内：{prod} {td} 无行情段/主力映射", None
    if contract != expected:
        return f"非该交易日前一交易日主力：应为 {expected}", None
    minute = parse_minute(raw.get("signal_minute", ""))
    if minute is None:
        return "signal_minute 不是 HH:MM", None
    if str(raw.get("direction", "")).strip() not in ("1", "-1"):
        return "direction 只能是 1 或 -1", None
    direction = int(str(raw["direction"]).strip())
    try:
        dist_dec = Decimal(str(raw.get("stop_distance", "")).strip())
    except Exception:
        return "stop_distance 不是数字", None
    if not dist_dec.is_finite() or dist_dec <= 0:
        return "stop_distance 必须 > 0", None
    step = ctx["steps"][prod]
    q = dist_dec / step
    if q != q.to_integral_value():
        return f"stop_distance 不是观察步长 {step} 的整数倍", None
    max_lots = None
    ml = str(raw.get("max_lots", "")).strip()
    if ml:
        if not ml.isdigit() or int(ml) < 1:
            return "max_lots 必须是 ≥1 的整数", None
        max_lots = int(ml)
    return "", dict(td=td, contract=contract, prod=prod, minute=minute, direction=direction,
                    dist_i=int(q), max_lots=max_lots)


def build_record(ctx, seg_idx, i, direction, dist_i, max_lots, rid, allow_scenario=False):
    seg = ctx["segments"][seg_idx]
    prod = seg["product"]
    step = ctx["steps"][prod]
    mult = int(ctx["meta"][seg["contract"]]["contract_multiplier"])
    bars, n = seg["bars"], seg["n"]
    e = i + 1
    prev = bars[i - SIGNAL_LOOKBACK:i]
    hi = max(float(b["high"]) for b in prev)
    lo = min(float(b["low"]) for b in prev)
    entry_vol = vol_of(bars[e])
    entry_int = to_int(bars[e]["open"], step)
    lab = ctx["labels"].get(prod, {}).get(seg["minutes"][e])
    if lab is None:
        raise InputError(f"窗口标签缺失：{prod} {hhmm(seg['minutes'][e])}")
    label, group = lab
    session = "night" if group.startswith("N") else "day"
    cal_p = ctx["cal"].get("products", {}).get(prod)
    if cal_p is None or session not in cal_p:
        raise CalibrationError(f"缺品种/时段校准：{prod}/{session}（拒绝静默放行）")
    c = dict(product=prod, trading_date=seg["trading_date"], contract=seg["contract"],
             signal_index=i, entry_index=e, prior5_high=hi, prior5_low=lo,
             prior5_range=hi - lo,
             prior5_volume_sum=sum(float(b.get("volume") or 0) for b in prev),
             close=float(bars[i]["close"]), direction=direction, remaining_bars=n - e,
             entry_window=label, entry_group=group)
    risk = Decimal(dist_i) * step * Decimal(mult)
    b0_lots = min(MAX_LOTS, int(RISK_BUDGET / risk)) if risk > 0 else 0
    if max_lots is not None:
        b0_lots = min(b0_lots, max_lots)
    new_steps = int(math.ceil(WIDE_MULT * dist_i))
    w_lots = (b0_lots * dist_i) // new_steps if new_steps else 0
    rec = dict(seg_idx=seg_idx, seg=seg, prod=prod, c=c, e=e, step=step, mult=mult,
               entry_vol=int(round(entry_vol)), entry_int=entry_int, dist_i=dist_i,
               b0_lots=b0_lots, new_steps=new_steps, w_lots=w_lots, session=session,
               seg_start=hhmm(seg["minutes"][0]), rid=rid, max_lots=max_lots)
    if entry_vol > 0:
        rec["exit_norm"] = exit_path(seg, e, entry_int, direction, dist_i, step)
        rec["exit_wide"] = exit_path(seg, e, entry_int, direction, new_steps, step)
    else:
        rec["exit_norm"] = rec["exit_wide"] = None
    return rec


def exit_path(seg, e, entry_int, direction, dist_int, step):
    bars, n = seg["bars"], seg["n"]
    expiry = min(e + MAX_HOLD - 1, n - 1)
    stop = entry_int - direction * dist_int
    for i in range(e, n):
        if vol_of(bars[i]) <= 0:
            if i >= expiry:
                nxt = next((j for j in range(i + 1, n) if vol_of(bars[j]) > 0), None)
                if nxt is None:
                    return {"fail": "到期零量且段内无后续有成交根"}
                return {"index": nxt, "price_int": to_int(bars[nxt]["open"], step),
                        "reason": "expiry_zero_vol_next_open"}
            continue
        o = to_int(bars[i]["open"], step)
        h = to_int(bars[i]["high"], step)
        lo = to_int(bars[i]["low"], step)
        if direction > 0:
            if o <= stop:
                return {"index": i, "price_int": o, "reason": "stop_gap_open"}
            if lo <= stop:
                return {"index": i, "price_int": stop, "reason": "stop"}
        else:
            if o >= stop:
                return {"index": i, "price_int": o, "reason": "stop_gap_open"}
            if h >= stop:
                return {"index": i, "price_int": stop, "reason": "stop"}
        if i >= expiry:
            return {"index": i, "price_int": to_int(bars[i]["close"], step), "reason": "expiry"}
    return {"fail": "段内无退出"}


# ---------------------------------------------------------------- 规则
def fee_specs(ctx, table, prod, contract, date, allow_scenario=False):
    r = resolve_fee(table, prod, contract, date, allow_scenario)
    return (r["open"], r["close_today"], r["close_yesterday"], r["evidence"])


def decide(rule, r, cal, ctx, table, allow_scenario=False):
    prod = r["prod"]
    cs = cal["products"][prod].get(r["session"])
    if cs is None:
        raise CalibrationError(f"缺品种/时段校准：{prod}/{r['session']}")
    vol = r["c"]["prior5_volume_sum"]
    thin_hit = (r["c"]["entry_window"] in cs["thin_buckets"]
                and vol < cs["median_prior5_volume"])
    v_ban = vol < cs["median_prior5_volume"]
    o_spec, c_spec, cy_spec, _ = fee_specs(ctx, table, r["prod"], r["seg"]["contract"],
                                           r["seg"]["trading_date"], allow_scenario)
    sc = r["c"]["close"]
    diff = fee_amount(c_spec, sc, r["mult"], 1) - fee_amount(cy_spec, sc, r["mult"], 1)
    risk_pl = float(Decimal(r["dist_i"]) * r["step"] * Decimal(r["mult"]))
    f_ban = diff >= FEE_SHARE * risk_pl
    open_group = r["c"]["entry_group"] in OPEN_GROUPS
    high_range = r["dist_i"] >= cs["p75_prior5_range_steps"]
    if rule == "原版" or rule == "B0":
        return True, r["b0_lots"], r["dist_i"]
    if rule == "Q":
        return (not thin_hit), r["b0_lots"], r["dist_i"]
    if rule == "V":
        return (not v_ban), r["b0_lots"], r["dist_i"]
    if rule == "F":
        return (not f_ban), r["b0_lots"], r["dist_i"]
    if rule == "W":
        return (True, r["w_lots"], r["new_steps"]) if open_group else \
            (True, r["b0_lots"], r["dist_i"])
    if rule == "K":
        return (True, r["w_lots"], r["dist_i"]) if open_group else \
            (True, r["b0_lots"], r["dist_i"])
    if rule == "ALL":
        if thin_hit or f_ban:
            return False, 0, r["dist_i"]
        return (True, r["w_lots"], r["new_steps"]) if open_group else \
            (True, r["b0_lots"], r["dist_i"])
    if rule == "STATE":
        if v_ban or f_ban:
            return False, 0, r["dist_i"]
        return (True, r["w_lots"], r["new_steps"]) if high_range else \
            (True, r["b0_lots"], r["dist_i"])
    if rule == "D":
        if open_group:
            return False, 0, r["dist_i"]
        return True, r["b0_lots"], r["dist_i"]
    raise ReplayError(f"未知规则：{rule}")


def build_trade(r, ex, lots, dist_i, ctx, table, slip_steps=1, allow_scenario=False):
    seg = r["seg"]
    e, x = r["e"], ex["index"]
    entry_int, exit_int = r["entry_int"], ex["price_int"]
    d, mult, step = r["c"]["direction"], r["mult"], r["step"]
    entry_price = float(Decimal(entry_int) * step)
    exit_price = float(Decimal(exit_int) * step)
    gross = (exit_int - entry_int) * d * float(step) * mult * lots
    slippage = 2.0 * slip_steps * float(step) * mult * lots
    o_spec, c_spec, cy_spec, ev = fee_specs(ctx, table, r["prod"], seg["contract"],
                                            seg["trading_date"], allow_scenario)
    fo = fee_amount(o_spec, entry_price, mult, lots)
    fc = fee_amount(c_spec, exit_price, mult, lots)
    net = gross - slippage - fo - fc
    return dict(product=r["prod"], trading_date=seg["trading_date"], contract=seg["contract"],
                seg_start=r["seg_start"], signal_minute=hhmm(seg["minutes"][r["c"]["signal_index"]]),
                entry_minute=hhmm(seg["minutes"][e]), exit_minute=hhmm(seg["minutes"][x]),
                direction=d, entry_window=r["c"]["entry_window"],
                entry_group=r["c"]["entry_group"], signal_close=r["c"]["close"],
                prior5_high=r["c"]["prior5_high"], prior5_low=r["c"]["prior5_low"],
                prior5_volume_sum=r["c"]["prior5_volume_sum"],
                stop_distance=float(Decimal(dist_i) * step), remaining_bars=r["c"]["remaining_bars"],
                entry_price=entry_price, exit_price=exit_price, lots=lots, multiplier=mult,
                exit_reason=ex["reason"], bars_held=x - e + 1,
                gross=round(gross, 2), slippage=round(slippage, 2),
                fee_open=round(fo, 2), fee_close_today=round(fc, 2), net=round(net, 2),
                fee_evidence=ev, _entry_index=e, _exit_index=x, _n=seg["n"], _step=step,
                _gross=gross, _slip=slippage, _fo=fo, _fc=fc, _net=net)


def replay(rule, records, ctx, table, allow_scenario=False, slip_steps=1, lot_fn=None):
    trades, counts = [], Counter()
    cur_seg, last_exit = None, -1
    for r in records:
        if r["seg_idx"] != cur_seg:
            cur_seg, last_exit = r["seg_idx"], -1
        i = r["c"]["signal_index"]
        allow, lots, dist_i = decide(rule, r, ctx["cal"], ctx, table, allow_scenario)
        if i < last_exit:
            counts["in_position"] += 1
            continue
        if not allow:
            counts["rule_ban"] += 1
            continue
        if r["entry_vol"] <= 0:
            counts["zero_volume_entry"] += 1
            continue
        if lots < 1:
            counts["insufficient_lots"] += 1
            continue
        if lot_fn is not None:
            lots = lot_fn(r, lots, dist_i)
            if lots < 1:
                counts["budget_zero_lots"] += 1
                continue
        ex = r["exit_norm"] if dist_i == r["dist_i"] else r["exit_wide"]
        if ex is None or "fail" in ex:
            counts["unfillable"] += 1
            last_exit = 10 ** 9
            continue
        tr = build_trade(r, ex, lots, dist_i, ctx, table, slip_steps, allow_scenario)
        tr["rule"] = rule
        tr["session"] = r["session"]
        trades.append(tr)
        last_exit = ex["index"]
    return trades, counts


# ---------------------------------------------------------------- 指标
def metrics(ts, vol_map=None):
    if not ts:
        return dict(trades=0, lots=0, gross=0.0, positive_gross=0.0, slippage=0.0, fee=0.0,
                    net=0.0, net_per_trade="", win_rate="", fee_over_positive_gross="",
                    max_drawdown=0.0, net_slip0=0.0, actual_over3000=0, max_actual_loss="",
                    planned_over3000=0, max_planned_risk="", capacity_minutes_over=0,
                    capacity_max_share="")
    gross = sum(t["_gross"] for t in ts)
    posg = sum(max(t["_gross"], 0.0) for t in ts)
    slip = sum(t["_slip"] for t in ts)
    fee = sum(t["_fo"] + t["_fc"] for t in ts)
    net = sum(t["_net"] for t in ts)
    daily = defaultdict(float)
    for t in ts:
        daily[t["trading_date"]] += t["_net"]
    cum = peak = mdd = 0.0
    for d in sorted(daily):
        cum += daily[d]
        peak = max(peak, cum)
        mdd = max(mdd, peak - cum)
    losses = [-t["_net"] for t in ts]
    risks = [t["stop_distance"] * t["multiplier"] * t["lots"] for t in ts]
    share = ""
    if vol_map is not None:
        per = defaultdict(float)
        for t in ts:
            for mm in (t["entry_minute"], t["exit_minute"]):
                k = (t["contract"], t["trading_date"], mm)
                if k not in vol_map:
                    raise ReplayError(f"容量核对缺分钟成交量键：{k}")
                per[k] += float(t["lots"])
        share = max(per[k] / vol_map[k] for k in per if vol_map[k] > 0) if per else ""
    return dict(trades=len(ts), lots=sum(t["lots"] for t in ts), gross=round(gross, 2),
                positive_gross=round(posg, 2), slippage=round(slip, 2), fee=round(fee, 2),
                net=round(net, 2), net_per_trade=round(net / len(ts), 2),
                win_rate=round(sum(1 for t in ts if t["_net"] > 0) / len(ts), 4),
                fee_over_positive_gross=round(fee / posg, 4) if posg > 0 else "",
                max_drawdown=round(mdd, 2), net_slip0=round(gross - fee, 2),
                actual_over3000=sum(1 for x in losses if x > 3000.0 + 1e-6),
                max_actual_loss=round(max(losses), 2),
                planned_over3000=sum(1 for x in risks if x > 3000.0 + 1e-6),
                max_planned_risk=round(max(risks), 2),
                capacity_minutes_over=(sum(1 for k, v in per.items() if v > vol_map[k])
                                       if vol_map is not None else 0),
                capacity_max_share=(round(share, 6) if share != "" else ""))


def capacity_over(trades, vol_map):
    per = defaultdict(float)
    for t in trades:
        for mm in (t["entry_minute"], t["exit_minute"]):
            k = (t["contract"], t["trading_date"], mm)
            if k not in vol_map:
                raise ReplayError(f"容量核对缺分钟成交量键：{k}")
            per[k] += float(t["lots"])
    return sum(1 for k, v in per.items() if v > vol_map[k])


# ---------------------------------------------------------------- 输出
TRADE_COLS = ["sample", "strategy", "rule", "trading_date", "contract", "product", "seg_start",
              "signal_minute", "entry_minute", "exit_minute", "direction", "lots", "entry_price",
              "exit_price", "stop_distance", "remaining_bars", "exit_reason", "bars_held",
              "fee_open", "fee_close", "fee_close_today", "slippage", "gross", "net", "gross_raw",
              "net_raw", "entry_group", "entry_window", "session", "signal_close", "prior5_high",
              "prior5_low", "prior5_volume_sum", "multiplier", "entry_index", "exit_index",
              "seg_bars", "step", "fee_evidence", "signal_line"]
SUMMARY_COLS = ["sample", "strategy", "rule", "scope", "trades", "lots", "gross", "positive_gross",
                "slippage", "fee", "net", "win_rate", "fee_over_positive_gross", "max_drawdown",
                "net_per_trade", "net_slip0", "actual_over3000", "max_actual_loss",
                "planned_over3000", "max_planned_risk", "capacity_minutes_over",
                "capacity_max_share"]


def trade_row(sample, strategy, rule, t):
    return dict(sample=sample, strategy=strategy, rule=rule,
                trading_date=t["trading_date"], contract=t["contract"], product=t["product"],
                seg_start=t["seg_start"], signal_minute=t["signal_minute"],
                entry_minute=t["entry_minute"], exit_minute=t["exit_minute"],
                direction=t["direction"], lots=t["lots"], entry_price=t["entry_price"],
                exit_price=t["exit_price"], stop_distance=t["stop_distance"],
                remaining_bars=t["remaining_bars"], exit_reason=t["exit_reason"],
                bars_held=t["bars_held"], fee_open=t["fee_open"], fee_close=t["fee_close_today"],
                fee_close_today=t["fee_close_today"], slippage=t["slippage"], gross=t["gross"],
                net=t["net"], gross_raw=round(t["_gross"], 4), net_raw=round(t["_net"], 4),
                entry_group=t["entry_group"], entry_window=t["entry_window"],
                session=t["session"], signal_close=t["signal_close"],
                prior5_high=t["prior5_high"], prior5_low=t["prior5_low"],
                prior5_volume_sum=t["prior5_volume_sum"], multiplier=t["multiplier"],
                entry_index=t["_entry_index"], exit_index=t["_exit_index"],
                seg_bars=t["_n"], step=t["_step"], fee_evidence=t["fee_evidence"],
                signal_line="")


def write_rows(path, rows, cols):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def run(indir, fees, cal_path, products_path, clock_path, outdir, signals=None,
        strategy=None, sample="user", allow_scenario=False, slip_steps=1, rules=None):
    """统一入口：加载上下文 → 接入信号 → 7 规则独立顺序回放 → 写成交/汇总/日净额。"""
    if bool(signals) == bool(strategy):
        raise SignalError("必须且只能给 --signals 或 --strategy 之一（防止把用户信号误贴成 B0/R0 策略名）")
    ctx = load_context(indir, fees, cal_path, products_path, clock_path, allow_scenario)
    if signals:
        records, decisions = ingest(signals, ctx, allow_scenario)
        strat_name = "user"
    else:
        records, decisions = ingest_rows(gen_signal_rows(ctx, strategy), ctx, allow_scenario)
        strat_name = strategy
    rules = rules or RULES_13
    os.makedirs(outdir, exist_ok=True)
    trade_rows, summary, daily, counts_rows = [], [], [], []
    for rule in rules:
        trades, counts = replay(rule, records, ctx, ctx["fee_table"], allow_scenario, slip_steps)
        trade_rows.extend(trade_row(sample, strat_name, rule, t) for t in trades)
        counts_rows.append(dict(sample=sample, strategy=strat_name, rule=rule, signals=len(records),
                                **{k: counts.get(k, 0) for k in
                                   ("in_position", "rule_ban", "zero_volume_entry",
                                    "insufficient_lots", "unfillable")}))
        by_prod = defaultdict(list)
        for t in trades:
            by_prod[t["product"]].append(t)
        for sc in sorted(by_prod) + ["合计"]:
            ts = trades if sc == "合计" else by_prod[sc]
            m = metrics(ts, ctx["vol_map"] if ts else None)
            summary.append(dict(sample=sample, strategy=strat_name, rule=rule, scope=sc, **m))
        dm = defaultdict(lambda: [0, 0.0, 0.0])
        for t in trades:
            d = dm[t["trading_date"]]
            d[0] += 1
            d[1] += t["_net"]
            d[2] += t["_gross"]
        cum = 0.0
        for d in sorted(dm):
            cum += dm[d][1]
            daily.append(dict(sample=sample, strategy=strat_name, rule=rule, trading_date=d,
                              trades=dm[d][0], gross=round(dm[d][2], 2),
                              net=round(dm[d][1], 2), cum_net=round(cum, 2)))
    write_rows(os.path.join(outdir, "trades.csv"), trade_rows, TRADE_COLS)
    write_rows(os.path.join(outdir, "summary.csv"), summary, SUMMARY_COLS)
    write_rows(os.path.join(outdir, "daily.csv"), daily,
               ["sample", "strategy", "rule", "trading_date", "trades", "gross", "net", "cum_net"])
    write_rows(os.path.join(outdir, "counts.csv"), counts_rows,
               ["sample", "strategy", "rule", "signals", "in_position", "rule_ban",
                "zero_volume_entry", "insufficient_lots", "unfillable"])
    write_rows(os.path.join(outdir, "rejected.csv"), decisions,
               ["line", "status", "reason"])
    info = dict(sample=sample, strategy=strat_name, signal_source=signals or f"generated:{strategy}",
                signals_accepted=len(records), signals_rejected=sum(1 for d in decisions if d["status"] != "accepted"),
                rules=rules, segments=len(ctx["segments"]), contracts=sorted({s["contract"] for s in ctx["segments"]}),
                dates=[min(s["trading_date"] for s in ctx["segments"]),
                       max(s["trading_date"] for s in ctx["segments"])],
                dominant_rolls=ctx["rolls"], allow_scenario=allow_scenario, slip_steps=slip_steps,
                model="固定退出模型（次根开盘入场；止损或 15 根到期；零量顺延），非任意用户策略复现")
    with open(os.path.join(outdir, "meta.json"), "w", encoding="utf-8") as fh:
        json.dump(info, fh, ensure_ascii=False, indent=1)
    return dict(info=info, trades=trade_rows, summary=summary)


def _slip_steps(text):
    try:
        v = int(str(text).strip())
    except ValueError:
        raise argparse.ArgumentTypeError(f"滑点步数需为非负整数：{text!r}")
    if v < 0:
        raise argparse.ArgumentTypeError(f"滑点步数不能为负：{v}")
    return v


def main(argv=None):
    ap = argparse.ArgumentParser(description="离线回放器（固定退出模型；纯标准库，可独立运行）")
    ap.add_argument("--input", required=True, help="显式输入目录（bars/dominant_prev/contract_meta/calendar_used/sessions）")
    ap.add_argument("--fees", required=True, help="费率 CSV（contract,effective_from,effective_to,open,close_today,close_yesterday,source,evidence）")
    ap.add_argument("--calibration", required=True, help="校准 JSON（如 data/calibration.json）")
    ap.add_argument("--products", required=True, help="乘数步长表（如 data/products.csv）")
    ap.add_argument("--clock", required=True, help="时段画像（如 data/clock_profile.csv）")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--signals", help="用户未筛选信号 CSV（契约：trading_date,contract,signal_minute,direction,stop_distance[,max_lots]）")
    src.add_argument("--strategy", choices=["B0", "R0"], help="从完整段生成冻结候选")
    ap.add_argument("--out", required=True)
    ap.add_argument("--sample", default="user")
    ap.add_argument("--allow-scenario", action="store_true")
    ap.add_argument("--slip-steps", type=_slip_steps, default=1, help="单边滑点观察步数（非负整数，默认 1）")
    a = ap.parse_args(argv)
    try:
        res = run(a.input, a.fees, a.calibration, a.products, a.clock, a.out,
                  signals=a.signals, strategy=a.strategy, sample=a.sample,
                  allow_scenario=a.allow_scenario, slip_steps=a.slip_steps)
    except ReplayError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    tot = [s for s in res["summary"] if s["scope"] == "合计"]
    print(json.dumps(dict(info=res["info"], totals={s["rule"]: dict(trades=s["trades"], net=s["net"])
                                                     for s in tot}), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
