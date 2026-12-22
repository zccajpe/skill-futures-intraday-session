#!/usr/bin/env python3
"""session_guide.py — 12 品种 × 5 时段中文指南查询（只读打包数据，纯标准库）。

数据：data/session_guide.csv（由已结算研究结果整理；recheck 20260701–20261020，12 品种）。
用法：
  python3 -B scripts/session_guide.py --list
  python3 -B scripts/session_guide.py --product IF
  python3 -B scripts/session_guide.py --product IF --group 开盘
  python3 -B scripts/session_guide.py --product RB --group 夜续 --json
  python3 -B scripts/session_guide.py --all --md
本脚本只读资产、不联网、不写文件；需要落盘时把标准输出重定向到 output/<新任务>/。
"""
import argparse
import csv
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT = os.path.normpath(os.path.join(HERE, "..", "data", "session_guide.csv"))
GROUPS = ["D_OPEN", "D_MID", "D_CLOSE", "N_OPEN", "N_REST"]
ALIAS = {"D_OPEN": "D_OPEN", "开盘": "D_OPEN", "D_MID": "D_MID", "盘中": "D_MID",
         "D_CLOSE": "D_CLOSE", "尾盘": "D_CLOSE", "N_OPEN": "N_OPEN", "夜开": "N_OPEN",
         "N_REST": "N_REST", "夜续": "N_REST"}


class GuideError(ValueError):
    pass


def load(path):
    if not os.path.exists(path):
        raise GuideError(f"找不到指南数据：{path}")
    with open(path, encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        raise GuideError(f"指南数据为空：{path}")
    for c in ("product", "group", "status"):
        if c not in rows[0]:
            raise GuideError(f"指南数据缺列：{c}")
    return rows


def num(v, nd=2):
    if v is None or str(v).strip() == "":
        return "—"
    try:
        x = float(v)
    except ValueError:
        return str(v)
    return f"{x:,.{nd}f}"


def pct(v):
    if v is None or str(v).strip() == "":
        return "—"
    return f"{float(v):.2f}%"


def rate_pct(v):
    """0-1 比例 → 「0.2083（20.83%）」。"""
    if v is None or str(v).strip() == "":
        return "—"
    x = float(v)
    return f"{x:.4f}（{100 * x:.2f}%）"


HORIZON_CN = {"main15": "主窗 15 根首触", "tail5": "尾盘独立 5 根首触"}


def frac(num_s, den_s):
    """给「分子/分母」文本；分母缺失返回 —。"""
    if str(den_s).strip() in ("", "0"):
        return "—"
    return f"{num_s}/{den_s}"


def render(r):
    L = []
    head = f"### {r['product']} {r['product_cn']} · {r['group_cn']}（{r['group']}）— {r['status']}"
    L.append(head)
    if r.get("status_note"):
        L.append(f"- 适用性说明：{r['status_note']}")
    if r["status"] == "不适用":
        L.append("- 该品种此时段无样本，不给出任何止损/假突破/费用数字。")
        return "\n".join(L)
    L.append(f"- 样本：{r['sample_primary']} {r['dates_primary']}（已看旧样本，非独立样本外；"
             f"数字是历史研究示例，不是实时规则）")
    n = r.get("b0_n", "")
    if str(n).strip() not in ("", "0"):
        L.append(f"- 原版 B0 入场笔数：{n} 笔（分母） / {r['b0_days']} 个交易日 / {r['b0_lots']} 手；"
                 f"止损 {r['b0_stops']} 笔 → 止损率 {pct(r['b0_stop_rate_pct'])}"
                 f"（{frac(r['b0_stops'], n)}，exit_reason 以 stop 开头，含跳空开盘 stop_gap_open）")
        L.append(f"- 原版 B0 胜率：{rate_pct(r['b0_win_rate'])}，净额>0 的笔数 ÷ {n} 笔")
        L.append(f"- 原版 B0 净额：{num(r['b0_net'])} 元（分母 {n} 笔；每笔 {num(r['b0_net_per_trade'])} 元）；"
                 f"毛额 {num(r['b0_gross'])} 元、正毛利 {num(r['b0_pos_gross'])} 元、"
                 f"手续费 {num(r['b0_fee'])} 元、滑点 {num(r['b0_slippage'])} 元")
        L.append(f"- 手续费÷正毛利：{r['b0_fee_over_posgross']}"
                 f"（分母：正毛利合计 {num(r['b0_pos_gross'])} 元）")
        nh, ns = str(r.get("n_H") or "0"), str(r.get("n_S") or "0")
        L.append(f"- 原版 B0 费用口径（分母 {n} 笔）：历史重构 H {nh} 笔、情景假设 S {ns} 笔"
                 f"（H = 历史重构证据，S = 情景假设；都不是现行费率、不是账户费率）")
        L.append(f"- 平今−平昨（同路径）：{num(r['ct_minus_cy'])} 元；同路径平昨净额 {num(r['net_cy_samepath'])} 元"
                 f"（分母 {n} 笔；只换平仓费、不改路径）；触保本 {r['n_touch_be']} 笔 → "
                 f"{pct(r['touch_be_rate_pct'])}（{frac(r['n_touch_be'], n)}）")
        L.append(f"- 日净额最大回撤：{num(r['b0_max_dd_daily'])} 元；月数 {r['b0_months']}，"
                 f"最差月 {num(r['b0_worst_month_net'])} 元、最好月 {num(r['b0_best_month_net'])} 元"
                 f"{'；标记：' + r['b0_small_sample'] if r.get('b0_small_sample') else ''}")
        if str(r.get("r0_n", "")).strip() not in ("", "0"):
            L.append(f"- 原版 R0（对照）：{r['r0_n']} 笔（分母），止损 {r['r0_stops']} 笔 → "
                     f"{pct(r['r0_stop_rate_pct'])}（{frac(r['r0_stops'], r['r0_n'])}）；"
                     f"胜率 {rate_pct(r['r0_win_rate'])}；净额 {num(r['r0_net'])} 元；"
                     f"手续费÷正毛利 {r['r0_fee_over_posgross']}")
    else:
        L.append(f"- 原版 B0：0 笔成交（分母 0，不给胜率与费用占比）；"
                 f"原版 R0：{r.get('r0_n') or '0'} 笔")
    if str(r.get("fb_n_events", "")).strip() not in ("", "0"):
        L.append(f"- 假突破率（{r['sample_primary']}，{HORIZON_CN.get(r['fb_horizon'], r['fb_horizon'])}，"
                 f"路径标签不含费用）：事件 {r['fb_n_events']} 个；"
                 f"真 {r['fb_n_true']} / 假 {r['fb_n_false']} / 不明 {r['fb_n_ambiguous']} / "
                 f"未达 {r['fb_n_untriggered']}；触发内假率 {pct(r['fb_rate_false_tf_pct'])}"
                 f"（假 ÷（真+假））；全事件假率 {pct(r['fb_rate_false_n_pct'])}（假 ÷ 事件数）")
    else:
        L.append("- 假突破率：此时段事件数为 0，不给比率。")
    if str(r.get("thin_windows", "")).strip():
        L.append(f"- 清淡窗（校准截至 20251231 的 15 分钟低量桶，属于整个日盘/夜盘，不是本分组专属清淡）："
                 f"{r['thin_windows']}（{r['thin_count']}/{r['bucket_count']} 个桶，校准 {r['calib_days']} 个交易日）")
        L.append(f"- 低量阈值：信号前 5 根成交量和 < {num(r['thin_median_prior5_volume'], 1)} 手（校准中位数）；"
                 f"高波动档阈值 p75 = {r['thin_p75_range_steps']} 个观察步（步长非官方 tick，见 data/products.csv）")
    L.append(f"- 证据限制：{r['limits']}")
    return "\n".join(L)


def render_list(rows):
    prods, seen = [], set()
    for r in rows:
        if r["product"] not in seen:
            seen.add(r["product"])
            prods.append(r["product"])
    idx = {(r["product"], r["group"]): r for r in rows}
    L = ["| 品种 | 名称 | 开盘 | 盘中 | 尾盘 | 夜开 | 夜续 |",
         "|---|---|---|---|---|---|---|"]
    for p in prods:
        cn = idx[(p, "D_OPEN")]["product_cn"] if (p, "D_OPEN") in idx else ""
        cells = []
        for g in GROUPS:
            r = idx.get((p, g))
            if r is None:
                cells.append("无数据")
            elif r["status"] == "不适用":
                cells.append("不适用")
            elif r["status"].startswith("样本内无成交"):
                cells.append("B0 0 笔")
            else:
                cells.append(f"{num(r['b0_net'], 0)} 元 / {r['b0_n']} 笔")
        L.append(f"| {p} | {cn} | " + " | ".join(cells) + " |")
    L.append("")
    L.append("单元格 = 原版 B0 净额（元）/ 入场笔数（分母），recheck 20260701–20261020；"
             "「不适用」= 该品种无夜盘；「B0 0 笔」= 样本内无成交（见 --product 说明）。")
    return "\n".join(L)


def render_md(rows):
    cols = [("product", "品种"), ("group", "时段"), ("status", "适用性"), ("b0_n", "B0 笔数"),
            ("b0_stops", "B0 止损"), ("b0_stop_rate_pct", "B0 止损率%"), ("b0_win_rate", "B0 胜率"),
            ("b0_net", "B0 净额"), ("b0_fee_over_posgross", "B0 费/正毛利"),
            ("ct_minus_cy", "平今−平昨"), ("fb_horizon", "假突破窗口"),
            ("fb_n_events", "事件数"), ("fb_rate_false_tf_pct", "触发内假率%"),
            ("fb_rate_false_n_pct", "全事件假率%"), ("thin_count", "清淡桶"), ("bucket_count", "总桶")]
    L = ["| " + " | ".join(c[1] for c in cols) + " |",
         "|" + "---|" * len(cols)]
    for r in rows:
        L.append("| " + " | ".join(str(r.get(k, "")) if str(r.get(k, "")) != "" else "—"
                                   for k, _ in cols) + " |")
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description="12 品种 × 5 时段中文指南查询（只读打包数据）")
    ap.add_argument("--data", default=DEFAULT, help="指南 CSV 路径（默认打包的 data/session_guide.csv）")
    ap.add_argument("--product", help="品种代码（RB/I/M/P/TA/CU/AU/RU/SC/IC/IF/T）或中文名")
    ap.add_argument("--group", help="时段：D_OPEN/D_MID/D_CLOSE/N_OPEN/N_REST 或 开盘/盘中/尾盘/夜开/夜续")
    ap.add_argument("--list", action="store_true", help="按品种索引（净额 / 笔数）")
    ap.add_argument("--all", action="store_true", help="全部 60 行（Markdown 表）")
    ap.add_argument("--md", action="store_true", help="配合 --all 输出 Markdown 表")
    ap.add_argument("--json", action="store_true", help="输出原始行 JSON")
    a = ap.parse_args(argv)
    try:
        rows = load(a.data)
    except GuideError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    prods = sorted({r["product"] for r in rows})
    cn2code = {r["product_cn"]: r["product"] for r in rows}
    if a.list:
        print(render_list(rows))
        return 0
    if a.all:
        print(render_md(rows) if a.md else "\n\n".join(render(r) for r in rows))
        return 0
    if not a.product:
        ap.error("需要 --product 或 --list 或 --all")
    p = a.product.strip().upper()
    if p in cn2code:
        p = cn2code[p]
    if p not in prods:
        print(f"ERROR: 未知品种 {a.product!r}（可选：{', '.join(prods)}）", file=sys.stderr)
        return 2
    if a.group:
        g = ALIAS.get(a.group.strip().upper(), ALIAS.get(a.group.strip()))
        if g is None:
            print(f"ERROR: 未知时段 {a.group!r}（可选：{', '.join(GROUPS)} 或 开盘/盘中/尾盘/夜开/夜续）",
                  file=sys.stderr)
            return 2
        sel = [r for r in rows if r["product"] == p and r["group"] == g]
    else:
        sel = [r for r in rows if r["product"] == p]
    if a.json:
        print(json.dumps(sel, ensure_ascii=False, indent=1))
    else:
        print("\n\n".join(render(r) for r in sel))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
