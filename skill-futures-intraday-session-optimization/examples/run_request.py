#!/usr/bin/env python3
"""examples/run_request.py — 逐条跑通「随包请求」01–07 并核对固定预期（只用标准库，只读包）。

用法（在任何目录执行都可以；$SK 指向技能包根）：
  python3 -B "$SK/examples/run_request.py" 01
  python3 -B "$SK/examples/run_request.py" 02      # … 03 … 07 同理
  python3 -B "$SK/examples/run_request.py" all

它读 examples/requests/0N_*.json（可复制的中文问题 + 输入相对路径 + CLI 参数 + 固定预期），
真正调用包里 5 个固定脚本（scripts/ 下 5 个），输出写进临时目录，包内文件只读。

纪律：`all` 必须 01–07 七条齐全（缺一条直接报错，不会缩成 N/N 通过）；每条的实测键与 `expect` 键双向核对，
预期缺项或出现未验收的固定指标都不通过；输入/输出只接受包内相对路径与临时目录，拒绝绝对路径与 `..`；
缺输入、编号未知、预期为空或预期不符都会非零退出。预期常量只是合成演示口径的验收读数。
"""
import csv
import glob
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SK = os.path.dirname(HERE)
REQ_DIR = os.path.join(HERE, "requests")
ALLOWED = ("session_guide.py", "cost.py", "budget_check.py", "diagnose.py", "replay.py")
PY = [sys.executable, "-B"]
ENV = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
RULE_NAMES = ["原版", "Q", "W", "K", "F", "ALL", "D"]
LABELS = ["开盘", "盘中", "尾盘", "夜开", "夜续"]
REQUIRED_IDS = ("01", "02", "03", "04", "05", "06", "07")


class RequestError(Exception):
    """缺输入、预期为空或不符、编号未知：都要非零退出。"""


# ------------------------------------------------------------------ 基础工具
def csv_rows(path):
    if not os.path.isfile(path):
        raise RequestError(f"缺少输出文件：{path}")
    with open(path, encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def check_rel(text, what):
    """只接受包内相对路径：拒绝绝对路径、家目录与上跳目录。"""
    t = str(text)
    if os.path.isabs(t) or t.startswith("~") or t.startswith("/"):
        raise RequestError(f"{what} 不接受绝对路径：{text!r}")
    if ".." in t.replace("\\", "/").split("/"):
        raise RequestError(f"{what} 不接受上跳路径（..）：{text!r}")
    return t


def resolve_arg(a, outdir):
    if a.startswith("{out}"):
        rest = a[len("{out}"):].lstrip("/")
        if rest:
            check_rel(rest, "输出路径")
        target = os.path.join(outdir, rest) if rest else outdir
        base, want = os.path.abspath(outdir), os.path.abspath(target)
        if os.path.commonpath([base, want]) != base:
            raise RequestError(f"输出路径必须落在临时目录内：{a!r}")
        return target
    if a.startswith("-"):
        return a
    check_rel(a, "路径参数（输入/输出）")
    cand = os.path.join(SK, a)
    return cand if os.path.exists(cand) else a


def display_cmd(script, args):
    """显示可复制的等价命令：包内路径写 $SK/…，临时输出写 output/…，两类路径一律加双引号。"""
    parts = []
    for a in args:
        quote = False
        if a.startswith("{out}"):
            a, quote = "output" + a[len("{out}"):], True
        elif not a.startswith("-") and os.path.exists(os.path.join(SK, a)):
            a, quote = "$SK/" + a, True
        elif not a.startswith("-") and " " in a:
            quote = True
        parts.append(f'"{a}"' if quote else a)
    return f'python3 -B "$SK/{script}" ' + " ".join(parts)


def run_cli(script, args, outdir):
    name = os.path.basename(str(script))
    if name not in ALLOWED or script != "scripts/" + name:
        raise RequestError(f"只允许调用包里 5 个固定脚本，收到：{script!r}")
    path = os.path.join(SK, script)
    if not os.path.isfile(path):
        raise RequestError(f"找不到脚本：{path}")
    argv = PY + [path] + [resolve_arg(a, outdir) for a in args]
    p = subprocess.run(argv, capture_output=True, text=True, cwd=outdir, env=ENV)
    if p.returncode != 0:
        raise RequestError(f"脚本失败（exit {p.returncode}）：{display_cmd(script, args)}；"
                           f"stderr={p.stderr.strip()[:300]}")
    return p.stdout


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _show(actual):
    """把多行/超长实测值压成一行显示；空字符串单独说明。"""
    if str(actual) == "":
        return "（空：无分母，不给比率）"
    text = str(actual).replace("\n", " ⏎ ")
    return text if len(text) <= 96 else text[:96] + "…"


def _rel(path):
    """技能包内的路径显示成包内相对路径，避免打印本机绝对路径。"""
    if path.startswith(SK + os.sep):
        return path[len(SK) + 1:].replace(os.sep, "/")
    return path


class Checker:
    def __init__(self, req):
        self.expect = req.get("expect")
        if not isinstance(self.expect, dict) or not self.expect:
            raise RequestError(f"请求 {req.get('id')} 的 expect 为空：不允许空预期过关")
        self.lines, self.bad = [], []

    def check(self, name, actual):
        item = self.expect[name]
        exp, unit = item.get("value"), item.get("unit", "")
        if item.get("match", "equals") == "contains":
            ok = str(exp) in str(actual)
        elif isinstance(exp, bool) or isinstance(actual, bool):
            ok = exp is actual or str(exp).lower() == str(actual).lower()
        else:
            a, b = _num(exp), _num(actual)
            ok = abs(a - b) <= 1e-9 if (a is not None and b is not None) else str(exp) == str(actual)
        shown = _show(actual)
        self.lines.append((ok, f"{name} = {shown}{(' ' + unit) if unit else ''}"))
        if not ok:
            self.bad.append(f"{name}：实际 {actual!r}，预期 {exp!r}")

    def structural(self, ok, text):
        self.lines.append((bool(ok), "结构：" + text))
        if not ok:
            self.bad.append("结构检查未通过：" + text)


# ------------------------------------------------------------------ 逐条核对
def v01(req, out, tmp):
    op = json.loads(out["open"])[0]
    md = json.loads(out["mid"])[0]
    a = {"开盘 B0 入场笔数": op["b0_n"], "开盘 止损笔数": op["b0_stops"], "开盘 止损率": op["b0_stop_rate_pct"],
         "盘中 B0 入场笔数": md["b0_n"], "盘中 止损笔数": md["b0_stops"], "盘中 止损率": md["b0_stop_rate_pct"],
         "样本批次": op["sample_primary"], "样本日期区间": op["dates_primary"],
         "开盘 交易日数": op["b0_days"], "盘中 交易日数": md["b0_days"],
         "开盘 样本量标记": op["b0_small_sample"], "证据限制（随包原文）": op["limits"]}
    st = [(op["sample_primary"] == md["sample_primary"] == "recheck", "开盘与盘中同属 recheck 同一批次"),
          (op["b0_small_sample"] == "小样本", "开盘 24 笔带「小样本」标记")]
    notes = [f"样本 {op['sample_primary']} {op['dates_primary']}：已看过的旧样本，不是独立样本外；",
             f"开盘 {op['b0_n']} 笔 / {op['b0_days']} 个交易日（{op['b0_small_sample'] or '—'}），"
             f"盘中 {md['b0_n']} 笔 / {md['b0_days']} 个交易日；两个止损率都未做品种×方向×波动档匹配。"]
    return a, st, notes


def v02(req, out, tmp):
    d = json.loads(out["day"])[0]
    n = json.loads(out["night"])[0]
    a = {"日盘 清淡窗": d["thin_windows"], "日盘 清淡桶数": d["thin_count"], "日盘 总桶数": d["bucket_count"],
         "日盘 校准交易日": d["calib_days"], "日盘 前5根低量阈值": d["thin_median_prior5_volume"],
         "夜盘 清淡窗": n["thin_windows"], "夜盘 清淡桶数": n["thin_count"], "夜盘 总桶数": n["bucket_count"],
         "夜盘 校准交易日": n["calib_days"], "夜盘 前5根低量阈值": n["thin_median_prior5_volume"],
         "证据限制（随包原文）": d["limits"]}
    with open(os.path.join(SK, "data", "calibration.json"), encoding="utf-8") as fh:
        cal_end = json.load(fh).get("calibration_end", "")
    st = [(cal_end == "20251231", f"data/calibration.json 校准截至日 = {cal_end}"),
          (d["thin_count"] != "0" and n["thin_count"] != "0", "日盘与夜盘都确有清淡桶")]
    notes = [f"清淡窗属于整个日盘/夜盘（日盘 {d['thin_count']}/{d['bucket_count']} 桶、夜盘 {n['thin_count']}/{n['bucket_count']} 桶），"
             "不是某个分组专属；",
             f"低量阈值＝信号前 5 根成交量和 < {d['thin_median_prior5_volume']} 手（日盘）/ "
             f"{n['thin_median_prior5_volume']} 手（夜盘）；",
             "清淡＋低量不能当禁开规则：假突破率差三段全跨 0，禁开的净额改善可由等手数随机少做解释。"]
    return a, st, notes


def v03(req, out, tmp):
    op = json.loads(out["open_json"])[0]
    rs = json.loads(out["rest_json"])[0]
    a = {"夜开 适用性": op["status"], "夜续 适用性": rs["status"],
         "夜开 适用性说明": op["status_note"], "夜续 适用性说明": rs["status_note"],
         "夜开 B0 入场笔数（应为空）": op["b0_n"], "夜开 止损率（应为空）": op["b0_stop_rate_pct"],
         "夜续 B0 入场笔数（应为空）": rs["b0_n"], "夜续 止损率（应为空）": rs["b0_stop_rate_pct"],
         "夜开 文字说明": out["open_text"], "夜续 文字说明": out["rest_text"]}
    st = [(op["b0_n"] != "0" and rs["b0_n"] != "0", "无样本不写 0 笔 / 0%（不伪造比率）"),
          ("不给出任何止损/假突破/费用数字" in out["open_text"], "标准输出明确拒绝给数字")]
    notes = [f"IC 夜开/夜续 =「{op['status']}」，原因：{op['status_note']}；",
             "这里不给 0% 也不给 0 笔：无夜盘时段只有「不适用」，与「样本内无成交」不是一回事。"]
    return a, st, notes


def v04(req, out, tmp):
    r = json.loads(out["cost"])
    a = {"费率口径": r["basis"], "证据级别": r["evidence"], "平仓方式": r["close_kind"],
         "每边滑点跳数": r["slip_ticks"], "保本跳数": r["breakeven_ticks"], "前一跳仍亏": r["prev_tick_ok"],
         "保本价": r["breakeven_price"], "首次盈利跳": r["first_profit_ticks"],
         "首次盈利价": r["first_profit_price"], "开仓手续费": r["open_fee"],
         "平今手续费（保本价）": r["close_fee_at_breakeven"], "双边滑点": r["slippage"],
         "保本价全成本": r["total_cost_at_breakeven"], "保本价毛额": r["gross"],
         "保本价净额": r["net_at_breakeven"]}
    st = [(r["basis"] == "scenario" and r["evidence"] == "S", "费率走 --scenario（假设报价 S），不是账户或现行费率"),
          (r["close_kind"] == "today", "平今（close_kind=today）"),
          (r["prev_tick_ok"] is True, f"少 1 跳（{r['breakeven_ticks'] - 1} 跳）仍为净亏")]
    notes = [f"{r['contract']} {r['trading_date']} {'空' if r['direction'] == 'short' else '多'} {r['lots']} 手 @ "
             f"{r['entry_price']:g}，乘数 {r['multiplier']}、步长 {r['tick']:g}、每边滑 {r['slip_ticks']} 跳：",
             f"保本 {r['breakeven_ticks']} 跳 → {r['breakeven_price']:g}，该价全成本 {r['total_cost_at_breakeven']:.4f} 元、"
             f"净额 {r['net_at_breakeven']:.4f} 元；"]
    return a, st, notes


def v05(req, out, tmp):
    r = json.loads(out["budget"])
    base, wide = r["variants"][0], r["variants"][1]
    a = {"费率口径": r["fee_basis"], "证据级别": r["fee_evidence"], "请求手数": r["lots_requested"],
         "全成本预算": r["budget"],
         "原距 止损步数": base["stop_steps"], "原距 估计止损价": base["stop_price"],
         "原距 每手止损风险": base["risk_per_lot"], "原距 每手平今费": base["close_fee_per_lot"],
         "原距 每手全成本": base["per_lot_cost"], "原距 预算内最多手数": base["cap_lots"],
         "原距 计划手数": base["planned_lots"], "原距 提示": base["note"],
         "放宽 止损步数": wide["stop_steps"], "放宽 估计止损价": wide["stop_price"],
         "放宽 每手止损风险": wide["risk_per_lot"], "放宽 每手全成本": wide["per_lot_cost"],
         "放宽 预算内最多手数": wide["cap_lots"], "放宽 计划手数": wide["planned_lots"],
         "放宽 提示": wide["note"]}
    st = [(base["variant"] == "原距" and wide["variant"].startswith("放宽"), "两档顺序：原距 → 放宽 1.5 倍整步"),
          (float(wide["per_lot_cost"]) > float(base["per_lot_cost"]), "放宽档每手全成本更高"),
          ("不是规则禁开" in wide["note"], "0 手只是预算试算结果，不是规则禁开")]
    notes = [f"{r['contract']} {r['trading_date']} {'空' if r['direction'] == 'short' else '多'}，信号价 "
             f"{r['signal_close']:g}，预算 {r['budget']:g} 元，请求 {r['lots_requested']} 手：",
             f"原距 {base['stop_steps']} 步（止损价 {base['stop_price']:g}）→ 每手 {base['per_lot_cost']:.2f} 元、计划 {base['planned_lots']} 手；",
             f"放宽 {wide['stop_steps']} 步（止损价 {wide['stop_price']:g}）→ 每手 {wide['per_lot_cost']:.2f} 元、计划 {wide['planned_lots']} 手。"]
    return a, st, notes


def v06(req, out, tmp):
    res = json.loads(out["diag"])
    total = res["total"]
    rows = csv_rows(os.path.join(tmp, "diag_case", "diag_groups.csv"))
    ent = {r["label"]: r for r in rows if r["view"] == "entry" and r["product"] == "ALL"}
    miss = [l for l in LABELS if l not in ent]
    if miss:
        raise RequestError(f"diag_groups.csv 缺入场时段行：{miss}")
    a, st = {}, []
    for lab in LABELS:
        r = ent[lab]
        n, stops = int(r["n"]), int(r["stops"])
        a[f"{lab} 笔数"] = n
        a[f"{lab} 止损笔数"] = stops
        a[f"{lab} 止损率"] = round(stops / n, 4) if n else ""
        a[f"{lab} 费占正毛利"] = r["fee_over_posgross"]
        a[f"{lab} 正毛利"] = r["pos_gross"]
        a[f"{lab} 净额"] = r["net"]
        if float(r["pos_gross"]) == 0:
            st.append((r["fee_over_posgross"] == "", f"{lab}：正毛利为 0 → 费占正毛利留空（不写 0）"))
    n, stops = total["n"], total["stops"]
    a.update({"合计 笔数": n, "合计 止损笔数": stops,
              "合计 止损率": round(stops / n, 4) if n else "",
              "合计 净额": total["net"], "合计 费占正毛利": total["fee_over_posgross"],
              "合计 样本量标记": total["small_sample"], "异常行数": res["anomalies"]})
    st.append((res["anomalies"] == 0, "没有未知时段异常行"))
    st.append((total["small_sample"] == "小样本", f"8 笔/2 个交易日 → {total['small_sample']}"))
    notes = [f"样例 {res['meta']['n_rows_used']} 笔、{total['days']} 个交易日（sample=synthetic，合成演示，不是研究样本）：",
             "止损率 = 止损笔数 ÷ 该时段笔数；费占正毛利 = 手续费 ÷ 正毛利，分母为 0 时留空。"]
    return a, st, notes


def v07(req, out, tmp):
    res = json.loads(out["replay"])
    info, totals = res["info"], res["totals"]
    rows = csv_rows(os.path.join(tmp, "replay_case", "summary.csv"))
    tot = {r["rule"]: r for r in rows if r["scope"] == "合计"}
    miss = [r for r in RULE_NAMES if r not in tot]
    if miss:
        raise RequestError(f"summary.csv 缺规则合计行：{miss}")
    a = {"样本标记": info["sample"], "信号接收条数": info["signals_accepted"],
         "信号拒收条数": info["signals_rejected"], "规则个数": len(info["rules"]),
         "模型说明": info["model"]}
    st = [(info["sample"] == "synthetic", f"sample={info['sample']}（与 recheck/new/样本外分开）"),
          (info["rules"] == RULE_NAMES, "规则顺序 = " + "/".join(RULE_NAMES))]
    for rule in RULE_NAMES:
        row = tot[rule]
        a[f"{rule} 成交数"] = int(row["trades"])
        a[f"{rule} 净额"] = row["net"]
        a[f"{rule} 胜率"] = row["win_rate"]
        a[f"{rule} 费占正毛利"] = row["fee_over_positive_gross"]
        pg, fee = float(row["positive_gross"]), row["fee_over_positive_gross"]
        if pg == 0:
            st.append((fee == "", f"{rule}：正毛利为 0 → 费占正毛利留空（不写 0）"))
        else:
            st.append((fee != "" and abs(float(fee) - float(row["fee"]) / pg) < 1e-4,
                       f"{rule}：费占正毛利 {fee} = 手续费 {row['fee']} ÷ 正毛利 {row['positive_gross']}"))
        st.append((abs(float(row["net"]) - float(totals[rule]["net"])) < 1e-9,
                   f"{rule}：summary.csv 合计净额与标准输出 totals 一致"))
    with open(os.path.join(tmp, "replay_case", "meta.json"), encoding="utf-8") as fh:
        meta = json.load(fh)
    st.append((meta.get("sample") == "synthetic", f"meta.json sample={meta.get('sample')}"))
    notes = [f"输入 examples/replay_synthetic/（6 张表，全人工合成），信号源 {_rel(info['signal_source'])}；",
             "以上 7 个规则的读数只属于这份合成演示，不能与 references/validation-summary.md 的历史研究数字比较。"]
    return a, st, notes


VERIFIERS = {"01": v01, "02": v02, "03": v03, "04": v04, "05": v05, "06": v06, "07": v07}


# ------------------------------------------------------------------ 入口
def load_requests():
    out = {}
    for path in sorted(glob.glob(os.path.join(REQ_DIR, "*.json"))):
        with open(path, encoding="utf-8") as fh:
            req = json.load(fh)
        rid = str(req.get("id", "")).strip()
        if rid not in VERIFIERS:
            raise RequestError(f"请求编号未知：{os.path.basename(path)} → {rid!r}")
        if rid in out:
            raise RequestError(f"请求编号重复：{rid}")
        out[rid] = req
        out[rid]["_path"] = path
    if not out:
        raise RequestError(f"没有找到任何请求文件：{REQ_DIR}")
    return out


def run_one(req, req_path=None):
    rid = req["id"]
    for rel in req.get("inputs", []):
        check_rel(rel, "inputs 路径")
        if not os.path.exists(os.path.join(SK, rel)):
            raise RequestError(f"缺输入文件：{rel}（技能包里应有这个文件）")
    runs = req.get("runs") or []
    if not runs:
        raise RequestError("没有声明要运行的 CLI")
    q = req.get("question", "")
    if not str(q).strip():
        raise RequestError("question 为空：请求文件必须带可直接复制的中文问题")
    print(f"== 请求 {rid} · {req.get('title', '')}")
    if req_path:
        print(f'   请求文件：{_rel(req_path)}   （可直接复制："{(os.path.abspath(req_path))}"）')
    print("   问题（可复制）：" + q)
    if req.get("inputs"):
        print("   额外输入（inputs，包内相对路径）：" + "、".join(req["inputs"]))
    else:
        print("   额外输入（inputs）：无 —— 参数已全部写在 runs.args 里")
    with tempfile.TemporaryDirectory() as tmp:
        out = {}
        for run in runs:
            print("   命令：" + display_cmd(run["script"], run["args"]))
            out[run["tag"]] = run_cli(run["script"], run["args"], tmp)
        actuals, structural, notes = VERIFIERS[rid](req, out, tmp)
    ck = Checker(req)
    missing = [k for k in ck.expect if k not in actuals]
    if missing:
        raise RequestError(f"这些预期没有实测值：{missing}")
    unverified = [k for k in actuals if k not in ck.expect]
    if unverified:
        raise RequestError(f"这些固定指标没有写进 expect（必须全部验收）：{unverified}")
    for name in ck.expect:
        ck.check(name, actuals[name])
    for ok, text in structural:
        ck.structural(ok, text)
    print("   结果（实测）：")
    for ok, line in ck.lines:
        print(f"     {'✓' if ok else '✗'} {line}")
    for line in notes:
        print("   说明：" + line)
    print("   边界：" + req.get("boundary", ""))
    for b in ck.bad:
        print("   失败：" + b)
    print("   状态：" + ("通过" if not ck.bad else "不通过"))
    return not ck.bad


def main(argv):
    try:
        reqs = load_requests()
    except RequestError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if len(argv) != 1:
        print(f"用法：run_request.py <{'|'.join(sorted(VERIFIERS))}|all>", file=sys.stderr)
        return 2
    sel = argv[0].strip().lower()
    if sel == "all":
        missing = [i for i in REQUIRED_IDS if i not in reqs]
        if missing:
            print(f"ERROR: all 需要 {REQUIRED_IDS[0]}–{REQUIRED_IDS[-1]} 七条齐全，缺：{'、'.join(missing)}"
                  f"（不会缩成 {len(reqs)}/{len(reqs)} 通过）", file=sys.stderr)
            return 2
        ids = list(REQUIRED_IDS)
    else:
        sel = sel.zfill(2) if sel.isdigit() else sel
        if sel not in reqs:
            print(f"ERROR: 未知请求编号 {argv[0]!r}（可选：{', '.join(sorted(reqs))} 或 all）", file=sys.stderr)
            return 2
        ids = [sel]
    failed = 0
    for rid in ids:
        try:
            ok = run_one(reqs[rid], reqs[rid].get("_path"))
        except RequestError as exc:
            print(f"== 请求 {rid} · {reqs[rid].get('title', '')}\n   失败：{exc}\n   状态：不通过")
            ok = False
        failed += 0 if ok else 1
    print(f"\n合计：{len(ids) - failed}/{len(ids)} 条通过")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
