#!/usr/bin/env python3
"""tests/smoke.py — 公开版冒烟自检（只用标准库，全部输出写临时目录，不碰技能目录）。

跑通：品种指南查询 → 情景成本 → 预算整手试算 → 合成样例诊断 → 合成样例回放 7 规则
→ 随包请求 01–07（all 必须 7/7，未知编号必须非零），并核对笔数、净额与若干典型拒错。
只验证「程序按文档口径跑通」，不产生任何研究结论。
用法：python3 -B tests/smoke.py
"""
import csv
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SK = os.path.join(ROOT, "skill-futures-intraday-session-optimization")
DATA = os.path.join(SK, "data")
EX = os.path.join(SK, "examples")
ENV = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
PY = [sys.executable, "-B"]

# 合成样例（examples/replay_synthetic）在 7 个规则下的合计读数
REPLAY_EXPECT = {
    "原版": (4, -5437.12), "Q": (3, -5253.57), "W": (4, -2669.47), "K": (4, -3389.64),
    "F": (3, -318.43), "ALL": (2, -134.88), "D": (3, -318.43),
}
TMP = []


def sh(script, *args, expect=0):
    cmd = PY + ([os.path.join(SK, "scripts", script)] + [str(a) for a in args] if script else [str(a) for a in args])
    p = subprocess.run(cmd, capture_output=True, text=True, env=ENV, cwd=ROOT)
    assert p.returncode == expect, f"退出码 {p.returncode} != {expect}：{cmd}\n{p.stdout[-400:]}\n{p.stderr[-400:]}"
    return p


def sh_pkg(rel, *args, expect=0):
    """跑技能包里任意一个相对脚本（如 examples/run_request.py）。"""
    cmd = PY + [os.path.join(SK, rel)] + [str(a) for a in args]
    p = subprocess.run(cmd, capture_output=True, text=True, env=ENV, cwd=ROOT)
    assert p.returncode == expect, f"退出码 {p.returncode} != {expect}：{cmd}\n{p.stdout[-400:]}\n{p.stderr[-400:]}"
    return p


def sh_err(script, *args, needle=""):
    p = sh(script, *args, expect=2)
    assert needle in p.stderr, f"拒错信息缺 {needle!r}：{p.stderr[-300:]}"
    return p


def tmpdir(name):
    d = os.path.join(TMP[0], name)
    os.makedirs(d, exist_ok=True)
    return d


def check_guide():
    assert "螺纹钢" in sh("session_guide.py", "--list").stdout
    out = sh("session_guide.py", "--product", "IF", "--group", "开盘").stdout
    assert "IF 沪深300股指 · 开盘" in out and "止损率" in out
    assert "不适用" in sh("session_guide.py", "--product", "IC", "--group", "夜开").stdout
    rows = json.loads(sh("session_guide.py", "--product", "IF", "--group", "开盘", "--json").stdout)
    assert len(rows) == 1 and rows[0]["product"] == "IF" and rows[0]["group"] == "D_OPEN"
    sh_err("session_guide.py", "--product", "ZZ", needle="未知品种")


def check_cost():
    p = sh("cost.py", "--contract", "IF2609.CFE", "--date", "20260803", "--direction", "short",
           "--price", "4100", "--lots", "1", "--multiplier", "300", "--tick", "0.2",
           "--scenario", "0.23bp,2.3bp,0.23bp")
    r = json.loads(p.stdout)
    assert (r["basis"], r["evidence"]) == ("scenario", "S")
    assert r["breakeven_ticks"] == 8 and abs(r["breakeven_price"] - 4098.4) < 1e-9
    assert r["first_profit_ticks"] == 8 and r["prev_tick_ok"] is True
    assert abs(r["net_at_breakeven"] - 48.9204) < 1e-4 and abs(r["total_cost_at_breakeven"] - 431.0796) < 1e-4
    assert abs(r["open_fee"] - 28.29) < 1e-6 and abs(r["slippage"] - 120.0) < 1e-6
    # 典型拒错
    sh_err("cost.py", "--contract", "IF2609.CFE", "--date", "20260803", "--direction", "short",
           "--price", "4100", "--lots", "1", "--multiplier", "300", "--tick", "0.2",
           needle="需要费率表或全包报价")
    sh_err("cost.py", "--contract", "IF2609.CFE", "--date", "20260803", "--direction", "short",
           "--price", "4100", "--lots", "1", "--multiplier", "300", "--tick", "0.2",
           "--scenario", "1bp,1bp,1bp", "--allin", "1bp,1bp,1bp", needle="互斥")
    sh_err("cost.py", "--contract", "IF2609.CFE", "--date", "20260230", "--direction", "short",
           "--price", "4100", "--lots", "1", "--multiplier", "300", "--tick", "0.2",
           "--scenario", "0.23bp,2.3bp,0.23bp", needle="交易日不是真实日期")
    sh_err("cost.py", "--contract", "IF2609.CFE", "--date", "20260803", "--direction", "short",
           "--price", "nan", "--lots", "1", "--multiplier", "300", "--tick", "0.2",
           "--scenario", "0.23bp,2.3bp,0.23bp", needle="有限数")
    sh_err("cost.py", "--contract", "IF2609.CFE", "--date", "20260803", "--direction", "short",
           "--price", "4100", "--lots", "1", "--multiplier", "300", "--tick", "0.2",
           "--rates", os.path.join(DATA, "fees_cost_historical_if_ic.csv"), "--basis", "current_reference",
           needle="只有 historical 口径费率")
    sh_err("cost.py", "--contract", "IF2609.CFE", "--date", "20260803", "--direction", "short",
           "--price", "4100", "--lots", "1", "--multiplier", "300", "--tick", "0.2",
           "--rates", os.path.join(DATA, "fees_cost_reference_template.csv"), "--basis", "current_reference",
           needle="TBD")


def check_budget():
    base = ["--contract", "IF2609.CFE", "--date", "20260803", "--direction", "short",
            "--signal-close", "4100", "--stop-steps", "25", "--lots", "2",
            "--scenario", "0.23bp,2.3bp,0.23bp"]
    r = json.loads(sh("budget_check.py", *base, "--budget", "3000", "--json").stdout)
    v = r["variants"]
    assert [x["variant"] for x in v] == ["原距", "放宽1.5倍整步"]
    assert (v[0]["stop_steps"], v[0]["planned_lots"], v[0]["per_lot_cost"]) == (25, 1, 1931.54)
    assert (v[1]["stop_steps"], v[1]["planned_lots"], v[1]["per_lot_cost"]) == (38, 1, 2711.71)
    assert "超限" in v[0]["note"] and (r["fee_basis"], r["fee_evidence"]) == ("scenario", "S")
    z = json.loads(sh("budget_check.py", *base, "--budget", "500", "--json").stdout)["variants"]
    assert z[0]["planned_lots"] == 0 and "不是规则禁开" in z[0]["note"]
    sh_err("budget_check.py", "--contract", "IF2609.CFE", "--date", "20260803", "--direction", "short",
           "--signal-close", "4100", "--stop-steps", "25", "--lots", "2", needle="缺费率")
    sh_err("budget_check.py", *base, "--rates", os.path.join(DATA, "fees_cost_historical_if_ic.csv"),
           needle="互斥")


def check_diagnose():
    out = tmpdir("diag")
    p = sh("diagnose.py", "--input", os.path.join(EX, "diagnose_synthetic.csv"), "--outdir", out)
    res = json.loads(p.stdout)
    t = res["total"]
    assert (t["n"], t["days"], t["stops"]) == (8, 2, 3)
    assert abs(t["gross"] - 520.0) < 1e-6 and abs(t["fee"] - 1566.0) < 1e-6
    assert abs(t["slippage"] - 760.0) < 1e-6 and abs(t["net"] + 1806.0) < 1e-6
    assert t["win_rate"] == 0.25 and t["small_sample"] == "小样本" and res["anomalies"] == 0
    with open(os.path.join(out, "diag_groups.csv"), encoding="utf-8") as fh:
        labels = {r["label"] for r in csv.DictReader(fh)}
    assert labels == {"开盘", "盘中", "尾盘", "夜开", "夜续"}, labels
    assert "selftest=24 pass=24" in sh("diagnose.py", "--selftest", "--outdir", tmpdir("selftest")).stdout
    # 典型拒错：合约品种与 product 不一致、nan 金额、缺列、重复 id
    head = ["id", "product", "trading_date", "contract", "entry_time", "exit_time", "lots",
            "gross", "fee_open", "fee_close", "slippage"]
    good = ["1", "RB", "20260804", "RB2610.SHF", "21:05", "21:20", "1", "10", "3", "3", "20"]
    cases = [("bad_product", good[:3] + ["IF2609.CFE"] + good[4:], "合约品种须与 product 相同"),
             ("nan_gross", good[:7] + ["nan"] + good[8:], "非有限"),
             ("dup_id", None, "重复 id")]
    for name, row, needle in cases:
        path = os.path.join(tmpdir("diag_bad"), name + ".csv")
        with open(path, "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(head)
            w.writerows([good, good] if row is None else [row])
        sh_err("diagnose.py", "--input", path, "--outdir", tmpdir("diag_bad_out"), needle=needle)
    path = os.path.join(tmpdir("diag_bad"), "missing_col.csv")
    with open(path, "w", encoding="utf-8", newline="") as fh:
        csv.writer(fh).writerow([c for c in head if c != "gross"])
    sh_err("diagnose.py", "--input", path, "--outdir", tmpdir("diag_bad_out"), needle="缺少必填列")


def check_replay():
    out = tmpdir("replay")
    common = ["--input", os.path.join(EX, "replay_synthetic"),
              "--fees", os.path.join(DATA, "fees_replay_research_12.csv"),
              "--calibration", os.path.join(DATA, "calibration.json"),
              "--products", os.path.join(DATA, "products.csv"),
              "--clock", os.path.join(DATA, "clock_profile.csv"),
              "--out", out, "--sample", "synthetic"]
    p = sh("replay.py", *common, "--signals", os.path.join(EX, "replay_synthetic", "signals.csv"))
    res = json.loads(p.stdout)
    assert (res["info"]["signals_accepted"], res["info"]["signals_rejected"]) == (4, 0)
    assert res["info"]["rules"] == ["原版", "Q", "W", "K", "F", "ALL", "D"]
    got = {k: (v["trades"], v["net"]) for k, v in res["totals"].items()}
    assert got == REPLAY_EXPECT, got
    with open(os.path.join(out, "trades.csv"), encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 23 and sum(1 for r in rows if r["exit_reason"].startswith("stop")) == 3
    with open(os.path.join(out, "rejected.csv"), encoding="utf-8") as fh:
        assert all(r["status"] == "accepted" for r in csv.DictReader(fh))
    # 典型拒错：缺信号源、信号与策略同时给、S 级费率未显式允许
    sh_err("replay.py", *common, needle="one of the arguments")
    sh_err("replay.py", *common, "--signals", os.path.join(EX, "replay_synthetic", "signals.csv"),
           "--strategy", "B0", needle="not allowed with argument")
    s_fee = os.path.join(tmpdir("fees"), "fees_s.csv")
    with open(os.path.join(DATA, "fees_replay_research_12.csv"), encoding="utf-8-sig") as fh:
        lines = fh.read().splitlines()
    hit = [i for i, ln in enumerate(lines) if ln.startswith("IF,IF,")]
    assert len(hit) == 1, hit
    lines[hit[0]] = lines[hit[0]].rsplit(",", 1)[0] + ",S"   # 临时把 IF 行的证据级别改成 S
    with open(s_fee, "w", encoding="utf-8", newline="") as fh:
        fh.write("\n".join(lines) + "\n")
    s_common = [a if a != os.path.join(DATA, "fees_replay_research_12.csv") else s_fee for a in common]
    sh_err("replay.py", *s_common, "--signals", os.path.join(EX, "replay_synthetic", "signals.csv"),
           needle="S 级情景费率需显式允许")
    ok = json.loads(sh("replay.py", *s_common, "--signals", os.path.join(EX, "replay_synthetic", "signals.csv"),
                       "--allow-scenario").stdout)
    assert ok["info"]["allow_scenario"] is True and ok["totals"]["原版"]["trades"] == 4


def check_requests():
    """随包请求 01–07：all 必须 7/7 通过；未知编号必须非零退出。"""
    p = sh_pkg("examples/run_request.py", "all")
    assert "合计：7/7 条通过" in p.stdout, p.stdout[-400:]
    assert "✗" not in p.stdout, "有请求核对失败"
    for rid in ("01", "02", "03", "04", "05", "06", "07"):
        assert any(f.startswith(rid + "_") and f.endswith(".json")
                   for f in os.listdir(os.path.join(SK, "examples", "requests"))), f"缺请求文件：{rid}"
    bad = sh_pkg("examples/run_request.py", "08", expect=2)
    assert "未知请求编号" in bad.stderr, bad.stderr[-200:]


def check_tree_clean():
    junk = []
    for base, dirs, files in os.walk(SK):
        for d in dirs:
            if d in ("__pycache__", "output", "runs"):
                junk.append(os.path.join(base, d))
        for f in files:
            if f.endswith((".pyc", ".pyo", ".log")):
                junk.append(os.path.join(base, f))
    assert not junk, f"技能目录出现运行产物：{junk}"
    for rel in ("SKILL.md", "data/session_guide.csv", "references/session-guide.md",
                "scripts/replay.py", "examples/replay_synthetic/signals.csv",
                "examples/diagnose_synthetic.csv", "examples/run_request.py",
                "examples/requests/README.md", "examples/requests/07_replay_seven_rules.json"):
        assert os.path.isfile(os.path.join(SK, rel)), f"缺文件：{rel}"


def main():
    checks = [check_guide, check_cost, check_budget, check_diagnose, check_replay,
              check_requests, check_tree_clean]
    with tempfile.TemporaryDirectory() as td:
        TMP.append(td)
        for fn in checks:
            fn()
            print(f"PASS {fn.__name__}")
    nets = [v[1] for v in REPLAY_EXPECT.values()]
    print(f"smoke ok: {len(checks)} checks — session_guide / cost / budget_check / diagnose / replay(7 rules) / "
          f"随包请求 7 条 全部通过；合成样例 7 规则净额范围 {min(nets):.2f} 至 {max(nets):.2f} 元")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
