#!/usr/bin/env python3
"""Per-agent timeline chart:
horizontal axis = real time, one row per agent, 讀入 / decode / 任務 as three colours.

  orig: from a recording (REC/requests.tsv, REC/tools.tsv, optional REC/samples.tsv; no shipped cell has samples.tsv) - the original system as measured.
        Rows: one per agent; below them the sampled rows (inference-core busy %, work-core busy %, GPU util %).
  sim:  from loopsim.py's OUT/timeline.tsv - the simulator's estimate; the same agent rows, no sampled rows.

  python3 -B -I timeline_svg.py orig --rec REC --out chart.svg [window]
  python3 -B -I timeline_svg.py sim  --timeline OUT/timeline.tsv [--rec REC] --out chart.svg [window]

window (default: the whole run, t = 0 to the last end):
  --agent A --rounds R0:R0+1   from the start of round R0's decode to the end of round R0+1's decode, i.e.
                               first inference -> task -> read the result -> second inference (the four phases are labelled)
  --t0 S --t1 S                an explicit span;  --span S  keeps the window length (use it to give the sim chart the
                               same scale as the orig chart of the same rounds)
Stdlib only; writes SVG.

samples.tsv columns: t (s since t=0, end of the interval), infer_busy_pct, work_busy_pct, gpu_util_pct (0-100).
"""
import argparse
import csv
import json
import math
import os
import sys
from xml.sax.saxutils import escape

CUT_GAP = "cut-gap"
COL = {"prefill": "#9e9e9e", "decode": "#257de0", "task": "#f47230"}
LABEL = {"prefill": "讀入", "decode": "decode", "task": "任務"}
LEGEND = [("prefill", "讀入（prefill）"), ("decode", "decode"), ("task", "任務（工具呼叫）")]
AQUA, TEXT, TEXT2, GRID, GRAY_LIGHT, BAND = "#00b894", "#191919", "#666666", "#ececec", "#d9d9d9", "#eef2f7"
FONT = "'Microsoft JhengHei','Noto Sans TC','PingFang TC',sans-serif"

W, LEFT, RIGHT = 1300, 200, 30
LANE_H, LANE_GAP = 26, 6
PANEL_H, PANEL_GAP = 56, 22


class ChartError(Exception):
    pass


def rec_path(rec, name):
    """Layout: requests/tools/samples/meta in <run>/REC/."""
    for d in (rec, os.path.join(rec, "REC")):
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return p
    return os.path.join(rec, name)


def read_rows(path, required):
    if not os.path.isfile(path):
        raise ChartError("missing file: %s" % path)
    with open(path, newline="", encoding="utf-8") as f:
        rd = csv.reader(f, delimiter="\t")
        header = [h.strip() for h in next(rd, [])]
        miss = [c for c in required if c not in header]
        if miss:
            raise ChartError("%s: missing columns %s (has %s)" % (path, miss, header))
        rows = [{h: r[i].strip() for i, h in enumerate(header)} for r in rd if r and any(x.strip() for x in r)]
    if not rows:
        raise ChartError("%s: no data rows" % path)
    return rows


def seg(agent, rnd, seq, kind, tool, t0, t1, tip, faint=False):
    return {"agent": agent, "round": rnd, "seq": seq, "kind": kind, "tool": tool, "t0": t0, "t1": t1, "tip": tip,
            "faint": faint}


def segs_from_rec(rec):
    segs = []
    for r in read_rows(rec_path(rec, "requests.tsv"), ["agent", "round", "gen_tokens", "t_sent", "t_first_token", "t_done"]):
        a, rd = int(r["agent"]), int(r["round"])
        ts, tf, td = float(r["t_sent"]), float(r["t_first_token"]), float(r["t_done"])
        segs.append(seg(a, rd, 0, "prefill", "", ts, tf, "round %d 讀入 %.3f s, prompt %s tokens" % (rd, tf - ts, r.get("prompt_tokens", "?"))))
        segs.append(seg(a, rd, 0, "decode", "", tf, td, "round %d decode %.3f s, %s tokens" % (rd, td - tf, r["gen_tokens"])))
    for r in read_rows(rec_path(rec, "tools.tsv"), ["agent", "round", "seq", "tool", "t_start", "t_end"]):
        a, rd, sq = int(r["agent"]), int(r["round"]), int(r["seq"])
        t0, t1 = float(r["t_start"]), float(r["t_end"])
        segs.append(seg(a, rd, sq, "task", r["tool"], t0, t1, "round %d %s %.3f s, exit %s" % (rd, r["tool"], t1 - t0, r.get("exit_code", "?"))))
    return segs


def segs_from_cut(path):
    """requests_cut.tsv (estimated requests of the cut last problems): prefill and decode blocks;
    the gap between two of its requests is drawn as a faint task (no tool record, same rule as loopsim.py)."""
    segs, prev = [], {}
    rows = read_rows(path, ["agent", "round", "gen_tokens", "t_sent", "t_first_token", "t_done"])
    for r in sorted(rows, key=lambda r: (int(r["agent"]), int(r["round"]))):
        a, rd = int(r["agent"]), int(r["round"])
        ts, tf, td = float(r["t_sent"]), float(r["t_first_token"]), float(r["t_done"])
        if a in prev and ts - prev[a] > 1e-9:
            segs.append(seg(a, rd - 1, 0, "task", CUT_GAP, prev[a], ts, "被截斷題目：沒有工具紀錄，空隙 %.3f s（推定）" % (ts - prev[a]), faint=True))
        segs.append(seg(a, rd, 0, "prefill", "", ts, tf, "round %d 讀入 %.3f s（被截斷題目，推定）" % (rd, tf - ts), faint=False))
        segs.append(seg(a, rd, 0, "decode", "", tf, td, "round %d decode %.3f s, %s tokens（被截斷題目，推定）" % (rd, td - tf, r["gen_tokens"]), faint=False))
        prev[a] = td
    return segs


def segs_from_timeline(path):
    segs = []
    for r in read_rows(path, ["agent", "round", "seq", "kind", "tool", "t_start", "t_end", "dur_s"]):
        if r["kind"] not in COL:
            continue
        t0, t1 = float(r["t_start"]), float(r["t_end"])
        gap = r["tool"] == CUT_GAP
        segs.append(seg(int(r["agent"]), int(r["round"]), int(r["seq"]), r["kind"], r["tool"], t0, t1,
                        ("被截斷題目：沒有工具紀錄，空隙 %.3f s（推定）" % (t1 - t0)) if gap else
                        "round %s %s %s %.3f s" % (r["round"], LABEL[r["kind"]], r["tool"], t1 - t0), faint=gap))
    return segs


def load_samples(rec):
    p = rec_path(rec, "samples.tsv")
    if not os.path.isfile(p):
        return None
    rows = read_rows(p, ["t", "infer_busy_pct", "work_busy_pct", "gpu_util_pct"])
    return [(float(r["t"]), float(r["infer_busy_pct"]), float(r["work_busy_pct"]), float(r["gpu_util_pct"])) for r in rows]


def pick(segs, agent, rnd, kind):
    m = [s for s in segs if s["agent"] == agent and s["round"] == rnd and s["kind"] == kind]
    if not m:
        raise ChartError("agent %d round %d has no %s segment" % (agent, rnd, kind))
    return m


def window(segs, a):
    """-> (t0, t1, phases or None, label)"""
    if a.agent is not None:
        if not a.rounds or ":" not in a.rounds:
            raise ChartError("--agent needs --rounds R0:R1")
        r0, r1 = (int(x) for x in a.rounds.split(":"))
        d0, d1 = pick(segs, a.agent, r0, "decode")[0], pick(segs, a.agent, r1, "decode")[0]
        t0, t1 = d0["t0"], d1["t1"]
        phases = None
        if r1 == r0 + 1:
            tasks = [s for s in segs if s["agent"] == a.agent and s["round"] == r0 and s["kind"] == "task"]
            pre = pick(segs, a.agent, r1, "prefill")[0]
            phases = [("第一次推理", d0["t0"], d0["t1"])]
            if tasks:
                phases.append(("任務執行", min(s["t0"] for s in tasks), max(s["t1"] for s in tasks)))
            phases += [("讀結果", pre["t0"], pre["t1"]), ("第二次推理", d1["t0"], d1["t1"])]
        if a.span:
            t1 = t0 + a.span
        pad = 0.02 * (t1 - t0)
        return t0 - pad, t1 + pad, phases, "agent %d 第 %d、%d 輪" % (a.agent, r0, r1)
    if a.t0 is not None or a.t1 is not None:
        t0 = a.t0 if a.t0 is not None else 0.0
        t1 = a.t1 if a.t1 is not None else t0 + (a.span or (max(s["t1"] for s in segs) - t0))
        if t1 <= t0:
            raise ChartError("empty window")
        return t0, t1, None, "%.1f–%.1f s" % (t0, t1)
    return 0.0, (a.span if a.span else max(s["t1"] for s in segs)), None, "整次 run"


def nice_step(span, target=10):
    raw = span / target
    p = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 5, 10):
        if raw <= m * p:
            return m * p
    return 10 * p


def fmt(v):
    s = ("%.3f" % v).rstrip("0").rstrip(".")
    return s if s else "0"


def text_w(s, fs):
    return sum(fs * (1.0 if ord(c) > 0x2E80 else 0.56) for c in s)


def build(segs, samples, t0, t1, phases, title, subtitle):
    has_faint = any(s.get("faint") and s["t1"] > t0 and s["t0"] < t1 for s in segs)
    agents = sorted({s["agent"] for s in segs})
    n_panel = 3 if samples else 0
    top = 78 + (40 if phases else 0)
    lanes_h = len(agents) * (LANE_H + LANE_GAP)
    panels_h = n_panel * (PANEL_H + PANEL_GAP)
    axis_y = top + lanes_h + panels_h + 6
    H = axis_y + 90
    pw = W - LEFT - RIGHT
    x = lambda t: LEFT + (t - t0) / (t1 - t0) * pw
    o = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" font-family="%s">' % (W, H, W, H, FONT),
         '<rect width="%d" height="%d" fill="#ffffff"/>' % (W, H),
         '<text x="%d" y="26" font-size="16" fill="%s">%s</text>' % (30, TEXT, escape(title)),
         '<text x="%d" y="46" font-size="12" fill="%s">%s</text>' % (30, TEXT2, escape(subtitle))]
    step = nice_step(t1 - t0)
    k = math.ceil(t0 / step)
    grid_bottom = axis_y
    while k * step <= t1 + 1e-9:
        gx = x(k * step)
        o.append('<line x1="%.1f" y1="%d" x2="%.1f" y2="%d" stroke="%s" stroke-width="0.8"/>' % (gx, top - 4, gx, grid_bottom, GRID))
        o.append('<text x="%.1f" y="%d" font-size="11" fill="%s" text-anchor="middle">%s</text>' % (gx, axis_y + 16, TEXT2, fmt(k * step)))
        k += 1
    o.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="%s"/>' % (LEFT, axis_y, LEFT + pw, axis_y, GRAY_LIGHT))
    o.append('<text x="%d" y="%d" font-size="12" fill="%s" text-anchor="middle">時間（s；0＝量測開始）</text>' % (LEFT + pw / 2, axis_y + 36, TEXT))

    if phases:   # the four phases of the chosen two rounds, above the rows
        by = 62
        for name, a, b in phases:
            xa, xb = x(max(a, t0)), x(min(b, t1))
            if xb <= xa:
                continue
            o.append('<rect x="%.1f" y="%d" width="%.1f" height="26" rx="3" fill="%s" stroke="%s" stroke-width="0.8"/>' % (xa, by, max(xb - xa, 0.8), BAND, TEXT2))
            if text_w(name, 12) + 6 <= xb - xa:
                o.append('<text x="%.1f" y="%d" font-size="12" fill="%s" text-anchor="middle">%s</text>' % ((xa + xb) / 2, by + 17, TEXT, escape(name)))
            else:
                o.append('<text x="%.1f" y="%d" font-size="11" fill="%s" text-anchor="middle">%s</text>' % ((xa + xb) / 2, by - 3, TEXT2, escape(name)))
        for t in (phases[0][1], phases[-1][2]):
            o.append('<line x1="%.1f" y1="%d" x2="%.1f" y2="%d" stroke="%s" stroke-width="0.8" stroke-dasharray="3 3"/>' % (x(t), 90, x(t), axis_y, TEXT2))

    for i, ag in enumerate(agents):
        y = top + i * (LANE_H + LANE_GAP)
        o.append('<text x="%d" y="%d" font-size="12" fill="%s" text-anchor="end">agent %d</text>' % (LEFT - 8, y + LANE_H / 2 + 4, TEXT, ag))
        mine = sorted((s for s in segs if s["agent"] == ag and s["t1"] > t0 and s["t0"] < t1), key=lambda s: (s["t0"], s["seq"]))
        for s in mine:
            xa, xb = x(max(s["t0"], t0)), x(min(s["t1"], t1))
            if xb - xa <= 0:
                continue
            w = max(xb - xa, 0.5)
            o.append('<rect x="%.2f" y="%d" width="%.2f" height="%d" fill="%s"%s stroke="#ffffff" stroke-width="0.6"><title>%s</title></rect>'
                     % (xa, y, w, LANE_H, COL[s["kind"]], ' fill-opacity="0.4"' if s.get("faint") else "", escape(s["tip"])))
            lab = s["tool"] if s["kind"] == "task" and s["tool"] else LABEL[s["kind"]]
            if s.get("faint"):
                lab = "任務（無紀錄）"
            if text_w(lab, 11) + 6 <= w:
                o.append('<text x="%.1f" y="%d" font-size="11" fill="#ffffff" text-anchor="middle" pointer-events="none">%s</text>'
                         % ((xa + xb) / 2, y + LANE_H / 2 + 4, escape(lab)))

    if samples:
        names = [("推論 8 核忙碌比例（核 0–7）", COL["decode"], 1), ("工作 8 核忙碌比例（核 8–15）", COL["task"], 2), ("GPU 使用率", AQUA, 3)]
        ts = [s[0] for s in samples]
        dt = sorted(b - a for a, b in zip(ts, ts[1:]))[len(ts) // 2] if len(ts) > 1 else 1.0
        for j, (name, colr, ci) in enumerate(names):
            py = top + lanes_h + j * (PANEL_H + PANEL_GAP) + 8
            o.append('<text x="%d" y="%d" font-size="12" fill="%s" text-anchor="end">%s</text>' % (LEFT - 8, py + PANEL_H / 2 + 4, TEXT, escape(name)))
            o.append('<rect x="%d" y="%d" width="%d" height="%d" fill="none" stroke="%s" stroke-width="0.8"/>' % (LEFT, py, pw, PANEL_H, GRAY_LIGHT))
            for v in (0, 50, 100):
                gy = py + PANEL_H - v / 100.0 * PANEL_H
                o.append('<text x="%d" y="%.1f" font-size="9" fill="%s" text-anchor="end">%d</text>' % (LEFT + 14, gy + 3, TEXT2, v))
            pts = []
            for s in samples:
                a_, b_ = s[0] - dt, s[0]
                if b_ < t0 or a_ > t1:
                    continue
                yy = py + PANEL_H - max(0.0, min(100.0, s[ci])) / 100.0 * PANEL_H
                pts.append("%.1f,%.1f %.1f,%.1f" % (x(max(a_, t0)), yy, x(min(b_, t1)), yy))
            if pts:
                o.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="1.3"/>' % (" ".join(pts), colr))
    ly = axis_y + 56
    lx = LEFT
    for kind, name in LEGEND:
        o.append('<rect x="%d" y="%d" width="14" height="14" fill="%s"/>' % (lx, ly - 11, COL[kind]))
        o.append('<text x="%d" y="%d" font-size="12" fill="%s">%s</text>' % (lx + 20, ly, TEXT, escape(name)))
        lx += 40 + text_w(name, 12)
    if has_faint:
        o.append('<rect x="%d" y="%d" width="14" height="14" fill="%s" fill-opacity="0.4"/>' % (lx, ly - 11, COL["task"]))
        o.append('<text x="%d" y="%d" font-size="12" fill="%s">%s</text>' % (lx + 20, ly, TEXT, escape("被截斷題目的任務（沒有紀錄，照請求間空隙推定）")))
    o.append("</svg>")
    return "\n".join(o)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["orig", "sim"])
    ap.add_argument("--rec", help="recording folder (orig: required; sim: only for the ratio in the subtitle)")
    ap.add_argument("--timeline", help="sim: OUT/timeline.tsv from loopsim.py")
    ap.add_argument("--out", required=True)
    ap.add_argument("--agent", type=int)
    ap.add_argument("--rounds")
    ap.add_argument("--t0", type=float)
    ap.add_argument("--t1", type=float)
    ap.add_argument("--span", type=float)
    ap.add_argument("--no-samples", action="store_true")
    ap.add_argument("--decode-source", choices=["original", "external"], help="sim: where the decode times of the simulated rows come from (subtitle only)")
    ap.add_argument("--cut", help="orig: requests_cut.tsv, also draw the requests of the cut last problems (estimated)")
    a = ap.parse_args(argv)
    try:
        if a.what == "orig":
            if not a.rec:
                raise ChartError("orig needs --rec")
            segs = segs_from_rec(a.rec)
            if a.cut:
                segs += segs_from_cut(a.cut)
            samples = None if a.no_samples else load_samples(a.rec)
            src = "原系統實測"
        else:
            if not a.timeline:
                raise ChartError("sim needs --timeline")
            segs, samples, src = segs_from_timeline(a.timeline), None, "模擬器推估"
        ratio = None
        if a.rec and os.path.isfile(rec_path(a.rec, "meta.json")):
            with open(rec_path(a.rec, "meta.json"), encoding="utf-8") as f:
                ratio = json.load(f).get("ratio")
        t0, t1, phases, what = window(segs, a)
        if phases:
            title = "一次推理 → 任務執行 → 讀結果 → 第二次推理：%s（%s）" % (what, src)
        else:
            title = "每個 agent 的時間軸：%s（%s）" % (what, src)
        sub = "每個 agent 一列；讀入、decode、任務三種色塊。" + ("伺服器參數 moe-cache-cpu-share（meta.json 的 ratio）：%s。" % ratio if ratio is not None else "")
        if a.what == "orig":
            sub += "原系統：推論和任務同時在跑。" + ("下面三列是定時取樣。" if samples else "")
            if a.cut:
                sub += "含被截斷題目的請求（推定）。"
        else:
            cfg = {}
            sp = os.path.join(os.path.dirname(os.path.abspath(a.timeline)), "summary.json")
            if os.path.isfile(sp):
                with open(sp, encoding="utf-8") as f:
                    cfg = json.load(f).get("config", {})
            if cfg.get("cut"):
                sub += "含被截斷題目的請求（推定）。"
            if cfg.get("tasks") == "original":
                sub += "任務用原系統實測時長（不乘重疊倍數）；decode 用 ms/token 表（check 時是這次紀錄自己的表）。"
            else:
                src = {"external": "decode 照外部 ms/token", "original": "decode 照原系統的 decode 表"}.get(a.decode_source, "decode 照 ms/token 表")
                sub += src + "，任務照推論不跑時的單獨時長與重疊倍數。"
        svg = build(segs, samples, t0, t1, phases, title, sub)
    except ChartError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(svg)
    print("wrote %s (window %.3f–%.3f s)" % (a.out, t0, t1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
