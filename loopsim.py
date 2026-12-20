#!/usr/bin/env python3
"""Closed-loop multi-agent simulator.

Replays the recorded rounds of an original-system run. Each agent loops:
  prefill (recorded duration) -> decode (tokens x ms/token(k), k = agents decoding now)
  -> task(s) (solo duration; slowed by the per-tool overlap multiplier) -> next round.
Granularity is ms/token. No per-layer model. No parameter is fitted in this program.

Run as:  python3 -B -I loopsim.py {table|run|check} ...
Stdlib only and a single file on purpose: -I keeps the script folder off sys.path.
"""
import argparse
import csv
import json
import math
import os
import statistics
import sys
from collections import defaultdict, namedtuple

EPS_T = 1e-9          # seconds; segments finishing within this of each other finish together
TOL = 1e-6            # tolerance for input ordering checks (seconds)


class InputError(Exception):
    pass


def fail(msg):
    raise InputError(msg)


# --------------------------------------------------------------------------- reading

def read_tsv(path, required=()):
    if not os.path.isfile(path):
        fail("missing file: %s" % path)
    with open(path, newline="", encoding="utf-8") as f:
        rd = csv.reader(f, delimiter="\t")
        try:
            header = [h.strip() for h in next(rd)]
        except StopIteration:
            fail("empty file: %s" % path)
        missing = [c for c in required if c not in header]
        if missing:
            fail("%s: missing columns %s (has %s)" % (path, missing, header))
        rows = []
        for ln, rec in enumerate(rd, start=2):
            if not rec or all(not x.strip() for x in rec):
                continue
            if len(rec) < len(header):
                fail("%s:%d: %d fields, header has %d" % (path, ln, len(rec), len(header)))
            row = {h: rec[i].strip() for i, h in enumerate(header)}
            row["_ln"] = ln
            rows.append(row)
    if not rows:
        fail("%s: no data rows" % path)
    return header, rows


def _blank(v):
    return v == "" or v.lower() in ("na", "nan", "none", "null")


def num(row, col, path, blank_ok=False):
    v = row.get(col, "")
    if _blank(v):
        if blank_ok:
            return None
        fail("%s:%d: column %s is empty" % (path, row["_ln"], col))
    try:
        x = float(v)
    except ValueError:
        fail("%s:%d: column %s is not a number: %r" % (path, row["_ln"], col, v))
    if math.isnan(x) or math.isinf(x):
        fail("%s:%d: column %s is not finite: %r" % (path, row["_ln"], col, v))
    return x


def inum(row, col, path, blank_ok=False):
    x = num(row, col, path, blank_ok)
    if x is None:
        return None
    if x != int(x):
        fail("%s:%d: column %s must be an integer: %r" % (path, row["_ln"], col, row[col]))
    return int(x)


def rec_path(rec, name):
    """Layout: requests/tools/meta in <run>/REC/, steps.tsv in <run>/ (no shipped cell has steps.tsv)."""
    for d in (rec, os.path.join(rec, "REC")):
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return p
    return os.path.join(rec, name)


Req = namedtuple("Req", "agent round problem prompt gen t_sent t_first t_done cancelled", defaults=(False,))


def load_requests(rec):
    path = rec_path(rec, "requests.tsv")
    _, rows = read_tsv(path, ["agent", "round", "problem", "gen_tokens",
                              "t_sent", "t_first_token", "t_done"])
    by_agent = defaultdict(list)
    for r in rows:
        by_agent[inum(r, "agent", path)].append(Req(
            inum(r, "agent", path), inum(r, "round", path), r["problem"],
            inum(r, "prompt_tokens", path, blank_ok=True), inum(r, "gen_tokens", path),
            num(r, "t_sent", path), num(r, "t_first_token", path), num(r, "t_done", path)))
    for a, lst in by_agent.items():
        lst.sort(key=lambda q: q.round)
        if [q.round for q in lst] != list(range(len(lst))):
            fail("%s: agent %d rounds are not 0..n-1 without gaps or repeats" % (path, a))
        seen_problems = []
        for i, q in enumerate(lst):
            if q.gen < 0:
                fail("%s: agent %d round %d: gen_tokens < 0" % (path, a, q.round))
            if not (q.t_sent - TOL <= q.t_first <= q.t_done + TOL):
                fail("%s: agent %d round %d: need t_sent <= t_first_token <= t_done"
                     % (path, a, q.round))
            if i and q.t_sent < lst[i - 1].t_done - TOL:
                fail("%s: agent %d round %d is sent before round %d is done"
                     % (path, a, q.round, q.round - 1))
            if not seen_problems or seen_problems[-1] != q.problem:
                if q.problem in seen_problems:
                    fail("%s: agent %d problem %r is not contiguous" % (path, a, q.problem))
                seen_problems.append(q.problem)
    return dict(by_agent)


def load_cut(path, reqs):
    """requests_cut.tsv (the requests of each agent's cut last problem, estimated) -> {agent: [Req]}.
    Rounds must continue each agent's REC rounds. Extra load only; REC is not changed. Optional input; no shipped cell has it."""
    _, rows = read_tsv(path, ["agent", "round", "problem", "gen_tokens", "t_sent", "t_first_token", "t_done"])
    by_agent = defaultdict(list)
    for r in rows:
        a = inum(r, "agent", path)
        if a not in reqs:
            fail("%s:%d: agent %d has no requests in REC" % (path, r["_ln"], a))
        by_agent[a].append(Req(a, inum(r, "round", path), r["problem"], inum(r, "prompt_tokens", path, blank_ok=True),
                               inum(r, "gen_tokens", path), num(r, "t_sent", path), num(r, "t_first_token", path),
                               num(r, "t_done", path), r.get("finish", "") == "cut"))
    for a, lst in by_agent.items():
        lst.sort(key=lambda q: q.round)
        n0 = len(reqs[a])
        if [q.round for q in lst] != list(range(n0, n0 + len(lst))):
            fail("%s: agent %d rounds must continue REC (%d..%d)" % (path, a, n0, n0 + len(lst) - 1))
        rec_problems = {q.problem for q in reqs[a]}
        prev_done = reqs[a][-1].t_done
        for q in lst:
            if q.problem in rec_problems:
                fail("%s: agent %d round %d: problem %r is already in REC" % (path, a, q.round, q.problem))
            if q.gen < 0 or not (q.t_sent - TOL <= q.t_first <= q.t_done + TOL):
                fail("%s: agent %d round %d: need gen_tokens >= 0 and t_sent <= t_first_token <= t_done" % (path, a, q.round))
            if q.t_sent < prev_done - TOL:
                fail("%s: agent %d round %d is sent before the previous request is done" % (path, a, q.round))
            prev_done = q.t_done
        if len({q.problem for q in lst}) != 1:
            fail("%s: agent %d: the cut requests belong to more than one problem" % (path, a))
    return dict(by_agent)


def load_tools(rec, reqs):
    """-> {(agent, round): [tool dict sorted by seq]}"""
    path = rec_path(rec, "tools.tsv")
    _, rows = read_tsv(path, ["agent", "round", "seq", "tool", "t_start", "t_end"])
    out = defaultdict(list)
    for r in rows:
        a, rd = inum(r, "agent", path), inum(r, "round", path)
        if a not in reqs or rd < 0 or rd >= len(reqs[a]):
            fail("%s:%d: tool call of agent %d round %d has no matching request" % (path, r["_ln"], a, rd))
        t = {"agent": a, "round": rd, "seq": inum(r, "seq", path), "tool": r["tool"],
             "t_start": num(r, "t_start", path), "t_end": num(r, "t_end", path),
             "exit": inum(r, "exit_code", path, blank_ok=True), "_ln": r["_ln"], "solo": {}, "solo_exit": {}}
        if not t["tool"]:
            fail("%s:%d: empty tool name" % (path, r["_ln"]))
        if t["t_end"] < t["t_start"] - TOL:
            fail("%s:%d: t_end < t_start" % (path, r["_ln"]))
        for c in (15, 16):
            if "solo%d_s" % c in r:
                t["solo"][c] = num(r, "solo%d_s" % c, path, blank_ok=True)
            if "solo%d_exit" % c in r:
                t["solo_exit"][c] = inum(r, "solo%d_exit" % c, path, blank_ok=True)
        out[(a, rd)].append(t)
    for key, lst in out.items():
        lst.sort(key=lambda t: t["seq"])
        if [t["seq"] for t in lst] != list(range(len(lst))):
            fail("%s: agent %d round %d: seq is not 0..m-1" % (path, key[0], key[1]))
    return dict(out)


def load_steps(rec, until=None):
    """until: only steps that end at or before this time (s from measurement start); None = all."""
    path = rec_path(rec, "steps.tsv")
    _, rows = read_tsv(path, ["t_start", "t_end", "n_decode", "n_prompt"])
    steps = []
    for r in rows:
        t0, t1 = num(r, "t_start", path), num(r, "t_end", path)
        if t1 < t0:
            fail("%s:%d: t_end < t_start" % (path, r["_ln"]))
        if until is not None and t1 > until:
            continue
        steps.append((t1 - t0, inum(r, "n_decode", path), inum(r, "n_prompt", path)))
    if not steps:
        fail("%s: no step ends at or before --until %s" % (path, until))
    return steps


def load_ms_table(path):
    _, rows = read_tsv(path, ["k", "ms_per_token"])
    tab = {}
    for r in rows:
        k, ms = inum(r, "k", path), num(r, "ms_per_token", path)
        if k < 1 or ms <= 0:
            fail("%s:%d: need k >= 1 and ms_per_token > 0" % (path, r["_ln"]))
        if k in tab:
            fail("%s:%d: k=%d appears twice" % (path, r["_ln"], k))
        tab[k] = ms
    return tab


def load_overlap(path, allow_k1_measured=False):
    """-> {(tool, cores): {copies: mult}}. allow_k1_measured: only for the sleep-wait table: a copies=1 row whose source is measured or pooled may have a multiplier other than 1 (its denominator is the default-wait solo time); every other table needs 1 there."""
    hdr, rows = read_tsv(path, ["tool", "cores", "copies"])
    if "mult" not in hdr and "median_s" not in hdr:
        fail("%s: need a mult column (or median_s to derive it)" % path)
    raw = defaultdict(dict)
    k1_measured = set()
    for r in rows:
        key = (r["tool"], inum(r, "cores", path))
        n = inum(r, "copies", path)
        if n in raw[key]:
            fail("%s:%d: duplicate (%s, %d cores, %d copies)" % (path, r["_ln"], key[0], key[1], n))
        raw[key][n] = num(r, "mult" if "mult" in hdr else "median_s", path)
        if allow_k1_measured and n == 1 and r.get("source") in ("measured", "pooled"):   # 睡眠等待表：k＝1 是量到的（分母是預設等待的單獨時間），不一定是 1；其他表 k＝1 的 source 是 one 或沒有 source 欄，必須是 1
            k1_measured.add(key)
    tab = {}
    for key, d in raw.items():
        if 1 not in d:
            fail("%s: %s at %d cores has no copies=1 row" % (path, key[0], key[1]))
        base = d[1] if "mult" not in hdr else 1.0
        if "mult" in hdr and abs(d[1] - 1.0) > 1e-6 and key not in k1_measured:
            fail("%s: %s at %d cores: mult at copies=1 must be 1, got %r" % (path, key[0], key[1], d[1]))
        if "mult" not in hdr and d[1] <= 0:
            fail("%s: %s at %d cores: median_s at copies=1 must be > 0" % (path, key[0], key[1]))
        tab[key] = {n: (v / base if "mult" not in hdr else v) for n, v in d.items()}
        for n, m in tab[key].items():
            if m <= 0:
                fail("%s: %s at %d cores, %d copies: multiplier must be > 0" % (path, key[0], key[1], n))
    return tab


def _req_keys(rec):
    """(agent, round) -> (problem, kind, attempt) from requests.tsv"""
    path = rec_path(rec, "requests.tsv")
    _, rows = read_tsv(path, ["agent", "round", "problem", "kind", "attempt"])
    return {(inum(r, "agent", path), inum(r, "round", path)): (r["problem"], r["kind"], r["attempt"]) for r in rows}


def _req_texts(rec, keys):
    """(problem, kind, attempt) -> generated text, from llm_text.jsonl (None if the file is absent)."""
    p = rec_path(rec, "llm_text.jsonl")
    if not os.path.isfile(p):
        return None
    out = {}
    with open(p, encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            d = json.loads(line)
            k = keys.get((int(d["agent"]), int(d["round"])))
            if k is not None:
                out[k] = d["text"]
    return out


def fill_solo(tools, reqs, rec, old_rec, cores):
    """The recording has no solo times (tools.tsv solo<cores>_s blank): take them from another recording's replay.
    1) same call: same (problem, request kind, attempt, seq, tool) in old_rec and the same exit code when run
       alone -> that call's solo time. (The code the model wrote can differ from old_rec's; the text of
       the request is compared only to report how often it is the same.)
    2) otherwise: median solo time over all old_rec calls of the same tool and the same exit code.
    No other substitution; no matching call of that tool and exit code at all is an error."""
    old_reqs = load_requests(old_rec)
    old_tools = load_tools(old_rec, old_reqs)
    okeys, nkeys = _req_keys(old_rec), _req_keys(rec)
    otext, ntext = _req_texts(old_rec, okeys), _req_texts(rec, nkeys)
    idx, pool = defaultdict(list), defaultdict(list)
    for (a, rd), lst in old_tools.items():
        for t in lst:
            if t["solo"].get(cores) is None or t["solo_exit"].get(cores) is None:
                continue
            idx[okeys[(a, rd)] + (t["seq"], t["tool"])].append(t)
            pool[(t["tool"], t["solo_exit"][cores])].append(t["solo"][cores])
    stat = {"calls": 0, "same_call": 0, "same_call_same_text": 0, "median_fallback": 0,
            "recorded_s_same_call": 0.0, "recorded_s_median_fallback": 0.0, "already_had_solo": 0}
    fallback_calls = []
    for (a, rd), lst in tools.items():
        for t in lst:
            stat["calls"] += 1
            if t["solo"].get(cores) is not None:
                stat["already_had_solo"] += 1
                continue
            if t["exit"] is None:
                fail("tools.tsv line %d: exit_code is empty, cannot choose a solo time" % t["_ln"])
            key = nkeys[(a, rd)]
            cand = [o for o in idx.get(key + (t["seq"], t["tool"]), []) if o["solo_exit"][cores] == t["exit"]]
            dur = t["t_end"] - t["t_start"]
            if len(cand) == 1:
                t["solo"][cores] = cand[0]["solo"][cores]
                stat["same_call"] += 1
                stat["recorded_s_same_call"] += dur
                if otext is not None and ntext is not None and otext.get(key) is not None and otext.get(key) == ntext.get(key):
                    stat["same_call_same_text"] += 1
            elif len(cand) == 0:
                p = pool.get((t["tool"], t["exit"]))
                if not p:
                    fail("no solo time of %s with exit code %s in %s to stand in for agent %d round %d seq %d"
                         % (t["tool"], t["exit"], os.path.basename(os.path.abspath(old_rec)), a, rd, t["seq"]))
                t["solo"][cores] = statistics.median(p)
                stat["median_fallback"] += 1
                stat["recorded_s_median_fallback"] += dur
                fallback_calls.append("%s/%d/%d/%d/%s" % (key[0], a, rd, t["seq"], t["tool"]))
            else:
                fail("more than one call of %s in %s matches %s" % (os.path.basename(os.path.abspath(old_rec)), "old recording", key))
            t["solo_exit"][cores] = t["exit"]
    stat["same_call_same_text"] = stat["same_call_same_text"] if otext is not None and ntext is not None else None
    stat["from"] = os.path.basename(os.path.abspath(old_rec))
    stat["median_fallback_calls"] = fallback_calls
    return stat


# --------------------------------------------------------------------------- ms/token table from steps

def percentile(sorted_vals, p):
    pos = (len(sorted_vals) - 1) * p
    lo, hi = int(math.floor(pos)), int(math.ceil(pos))
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def build_ms_table(steps, which="pure", stat="mean"):
    """Per-agent ms/token at k agents decoding. One step gives each decoding sequence one token,
    so ms/token(k) is the duration of a step that has k decode tokens.
    which='pure': only steps with no prompt tokens; 'all': also mixed steps."""
    groups = defaultdict(list)
    for dur, n_dec, n_prompt in steps:
        if n_dec <= 0:
            continue
        if which == "pure" and n_prompt > 0:
            continue
        groups[n_dec].append(dur * 1000.0)
    if not groups:
        fail("steps.tsv: no step qualifies for the ms/token table (steps=%s)" % which)
    rows = []
    for k in sorted(groups):
        v = sorted(groups[k])
        mean = sum(v) / len(v)
        med = statistics.median(v)
        rows.append({"k": k, "ms_per_token": mean if stat == "mean" else med, "n_steps": len(v),
                     "mean_ms": mean, "median_ms": med, "p10_ms": percentile(v, 0.10),
                     "p90_ms": percentile(v, 0.90), "stat": stat, "steps": which})
    return rows


# --------------------------------------------------------------------------- scripts per agent

class Seg:
    __slots__ = ("kind", "agent", "round", "seq", "problem", "tool", "work", "mult_on", "load")

    def __init__(self, kind, agent, rnd, seq, problem, tool, work, mult_on=False, load="rec"):
        self.kind, self.agent, self.round, self.seq = kind, agent, rnd, seq
        self.problem, self.tool, self.work, self.mult_on = problem, tool, work, mult_on
        self.load = load


CUT_GAP_TOOL = "cut-gap"


def build_scripts(reqs, tools, task_mode, decode_tokens, cut=None):
    """task_mode: 'original' | 'solo15' | 'solo16'. Returns {agent: [Seg]} and the tool names used."""
    cores = None if task_mode == "original" else int(task_mode[4:])
    scripts, used, bad = {}, set(), []
    for a in sorted(reqs):
        segs = []
        for q in reqs[a]:
            segs.append(Seg("prefill", a, q.round, 0, q.problem, "", q.t_first - q.t_sent))
            n = q.gen if decode_tokens == "gen" else max(q.gen - 1, 0)
            segs.append(Seg("decode", a, q.round, 0, q.problem, "", float(n)))
            for t in tools.get((a, q.round), []):
                used.add(t["tool"])
                if cores is None:
                    segs.append(Seg("task", a, q.round, t["seq"], q.problem, t["tool"],
                                    t["t_end"] - t["t_start"], mult_on=False))
                    continue
                s = t["solo"].get(cores)
                if s is None:
                    bad.append("agent %d round %d seq %d (%s): no solo%d_s (tools.tsv line %d)"
                               % (a, q.round, t["seq"], t["tool"], cores, t["_ln"]))
                    continue
                se = t["solo_exit"].get(cores)
                if se is None or t["exit"] is None or se != t["exit"]:
                    bad.append("agent %d round %d seq %d (%s): exit code %s at %d cores vs %s recorded (line %d)"
                               % (a, q.round, t["seq"], t["tool"], se, cores, t["exit"], t["_ln"]))
                    continue
                if s < 0:
                    bad.append("agent %d round %d seq %d (%s): negative solo%d_s" % (a, q.round, t["seq"], t["tool"], cores))
                    continue
                segs.append(Seg("task", a, q.round, t["seq"], q.problem, t["tool"], s, mult_on=True))
        # load of the cut last problem (no tool records): the gap between two of its requests is the
        # unrecorded tool call, put back as a task of the measured gap length (no multiplier, no solo time);
        # the first cut request follows the last recorded tool call directly, as in REC.
        prev = None
        for q in (cut or {}).get(a, []):
            if prev is not None and q.t_sent - prev.t_done > EPS_T:
                segs.append(Seg("task", a, prev.round, 0, q.problem, CUT_GAP_TOOL, q.t_sent - prev.t_done,
                                mult_on=False, load="cut"))
            segs.append(Seg("prefill", a, q.round, 0, q.problem, "", q.t_first - q.t_sent, load="cut"))
            n = q.gen if decode_tokens == "gen" else max(q.gen - 1, 0)
            segs.append(Seg("decode", a, q.round, 0, q.problem, "", float(n), load="cut"))
            prev = q
        scripts[a] = segs
    if bad:
        fail("%d tool call(s) cannot be used at %s (not substituted):\n  %s%s"
             % (len(bad), task_mode, "\n  ".join(bad[:20]), "\n  ..." if len(bad) > 20 else ""))
    return scripts, used


# --------------------------------------------------------------------------- the closed loop

class Run:
    __slots__ = ("agent", "segs", "i", "seg", "rem", "t0", "levels", "done", "t_end")

    def __init__(self, agent, segs):
        self.agent, self.segs, self.i = agent, segs, -1
        self.seg, self.rem, self.t0, self.levels, self.done, self.t_end = None, 0.0, 0.0, {}, False, None


def simulate(scripts, starts, ms_table, mult_table, cores, overlap_count):
    """Event-driven, rates piecewise constant between events. Returns (timeline rows, agent end times).
    mult_table/cores only matter for segments with mult_on."""
    runs = []
    for a in sorted(scripts):
        segs = list(scripts[a])
        if starts[a] > 0:
            segs.insert(0, Seg("wait", a, -1, 0, "", "", starts[a]))
        runs.append(Run(a, segs))
    timeline = []

    def log(run, t_end):
        s = run.seg
        if s.kind == "wait":
            return
        dur = t_end - run.t0
        if s.kind in ("decode", "task") and run.levels:
            if abs(sum(run.levels.values()) - dur) > 1e-6 * max(1.0, dur):
                raise RuntimeError("engine: level times do not add up to the segment duration")
        row = {"agent": s.agent, "round": s.round, "seq": s.seq, "problem": s.problem, "kind": s.kind,
               "tool": s.tool, "t_start": run.t0, "t_end": t_end, "dur_s": dur,
               "work": s.work, "unit": "tokens" if s.kind == "decode" else "s",
               "ms_per_token": "", "slowdown": "",
               "levels": ";".join("%d:%.6f" % (k, v) for k, v in sorted(run.levels.items())), "load": s.load}
        if s.kind == "decode" and s.work > 0:
            row["ms_per_token"] = dur * 1000.0 / s.work
        if s.kind == "task" and s.work > 0:
            row["slowdown"] = dur / s.work
        row["_levels"] = dict(run.levels)
        timeline.append(row)

    def start_next(run, t):
        while True:
            run.i += 1
            if run.i >= len(run.segs):
                run.done, run.t_end, run.seg = True, t, None
                return
            run.seg, run.rem, run.t0, run.levels = run.segs[run.i], run.segs[run.i].work, t, {}
            if run.rem > EPS_T:
                return
            log(run, t)          # zero-length segment: record and move on

    t = 0.0
    for r in runs:
        start_next(r, 0.0)
    while True:
        live = [r for r in runs if not r.done]
        if not live:
            break
        k = sum(1 for r in live if r.seg.kind == "decode")
        n_task = sum(1 for r in live if r.seg.kind == "task")
        n_tool = defaultdict(int)
        for r in live:
            if r.seg.kind == "task":
                n_tool[r.seg.tool] += 1
        info = {}
        for r in live:
            s = r.seg
            if s.kind in ("wait", "prefill"):
                rate, lvl = 1.0, None
            elif s.kind == "decode":
                ms = ms_table.get(k)
                if ms is None:
                    fail("ms/token table has no entry for k=%d (needed at t=%.3f s)" % (k, t))
                rate, lvl = 1000.0 / ms, k
            else:
                j = n_task if overlap_count == "all" else n_tool[s.tool]
                if s.mult_on:
                    m = mult_table.get((s.tool, cores), {}).get(j)
                    if m is None:
                        fail("overlap table has no multiplier for %s at %d cores, %d copies (needed at t=%.3f s)"
                             % (s.tool, cores, j, t))
                else:
                    m = 1.0
                rate, lvl = 1.0 / m, j
            info[r.agent] = (rate, lvl, r.rem / rate)
        dt = min(v[2] for v in info.values())
        t += dt
        finished = []
        for r in live:
            rate, lvl, need = info[r.agent]
            if lvl is not None:
                r.levels[lvl] = r.levels.get(lvl, 0.0) + dt
            if need - dt <= EPS_T:
                r.rem = 0.0
                finished.append(r)
            else:
                r.rem -= rate * dt
        for r in finished:       # all transitions at this instant happen before the next rate update
            log(r, t)
            start_next(r, t)
    return timeline, {r.agent: r.t_end for r in runs}


# --------------------------------------------------------------------------- original-system measures

def orig_measures(reqs, tools):
    g0 = min(reqs[a][0].t_sent for a in reqs)
    agents, problems = {}, {}
    for a, lst in reqs.items():
        pre = sum(q.t_first - q.t_sent for q in lst)
        dec = sum(q.t_done - q.t_first for q in lst)
        tsk, end = 0.0, lst[-1].t_done
        pend = {}
        for q in lst:
            e = q.t_done
            for t in tools.get((a, q.round), []):
                tsk += t["t_end"] - t["t_start"]
                e = max(e, t["t_end"])
            end = max(end, e)
            pend[q.problem] = max(pend.get(q.problem, e), e)
        start = lst[0].t_sent
        agents[a] = {"start_s": start - g0, "end_s": end - g0, "prefill_s": pre, "decode_s": dec,
                     "task_s": tsk, "other_s": (end - start) - pre - dec - tsk, "rounds": len(lst)}
        problems[a] = [(p, e - g0) for p, e in pend.items()]
    return g0, agents, problems


# --------------------------------------------------------------------------- output

def write_tsv(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        f.write("\t".join(header) + "\n")
        for r in rows:
            f.write("\t".join(_fmt(r[h]) for h in header) + "\n")


def _fmt(v):
    if isinstance(v, float):
        return "%.6f" % v
    return str(v)


def file_sizes(rec, extra=()):
    # keys are names relative to the recording folder, never absolute paths
    out = {}
    for n in ("requests.tsv", "tools.tsv", "steps.tsv", "meta.json"):
        p = rec_path(rec, n)
        if os.path.isfile(p):
            out[os.path.relpath(p, rec)] = os.path.getsize(p)
    for p in extra:
        if p and os.path.isfile(p):
            out[os.path.basename(p)] = os.path.getsize(p)
    return out


def do_run(args, ms_table, ms_rows=None, mode_check=False):
    reqs = load_requests(args.rec)
    tools = load_tools(args.rec, reqs)
    cut = load_cut(args.cut, reqs) if getattr(args, "cut", None) else {}
    task_mode = "original" if mode_check else args.tasks
    solo_fill = None
    if task_mode != "original" and getattr(args, "solo_from", None):
        solo_fill = fill_solo(tools, reqs, args.rec, args.solo_from, int(task_mode[4:]))
    scripts, used = build_scripts(reqs, tools, task_mode, args.decode_tokens, cut)
    mult, cores = {}, None
    if task_mode != "original":
        cores = int(task_mode[4:])
        mult = load_overlap(args.overlap)
        n_agents = len(reqs)
        for tool in sorted(used):
            have = mult.get((tool, cores))
            if have is None:
                fail("overlap table %s has no rows for tool %r at %d cores" % (args.overlap, tool, cores))
            lack = [n for n in range(1, n_agents + 1) if n not in have]
            if lack:
                fail("overlap table: tool %r at %d cores lacks copies %s" % (tool, cores, lack))
    g0, o_agents, o_problems = orig_measures(reqs, tools)
    starts = {a: (o_agents[a]["start_s"] if args.start == "original" else 0.0) for a in reqs}
    timeline, ends = simulate(scripts, starts, ms_table, mult, cores, args.overlap_count)

    os.makedirs(args.out, exist_ok=True)
    thead = ["agent", "round", "seq", "problem", "kind", "tool", "t_start", "t_end", "dur_s",
             "work", "unit", "ms_per_token", "slowdown", "levels", "load"]
    write_tsv(os.path.join(args.out, "timeline.tsv"), thead,
              sorted(timeline, key=lambda r: (r["agent"], r["t_start"], r["round"], r["seq"])))
    if ms_rows:
        write_tsv(os.path.join(args.out, "ms_table.tsv"),
                  ["k", "ms_per_token", "n_steps", "mean_ms", "median_ms", "p10_ms", "p90_ms", "stat", "steps"], ms_rows)

    # Everything compared with the recording is scoped to the REC requests (load == "rec");
    # the cut-problem load (load == "cut") only occupies the server and the loop of its agent.
    rec_rows = [r for r in timeline if r["load"] == "rec"]
    cut_rows = [r for r in timeline if r["load"] == "cut"]
    rec_ends = {a: max(r["t_end"] for r in rec_rows if r["agent"] == a) for a in reqs}

    # per problem: end time, simulation vs original
    prow = []
    for a in sorted(reqs):
        for p, oe in o_problems[a]:
            se = max(r["t_end"] for r in rec_rows if r["agent"] == a and r["problem"] == p)
            n_r = len({r["round"] for r in rec_rows if r["agent"] == a and r["problem"] == p})
            prow.append({"agent": a, "problem": p, "rounds": n_r, "orig_end_s": oe, "sim_end_s": se,
                         "sim_over_orig": se / oe if oe > 0 else ""})
    write_tsv(os.path.join(args.out, "problems.tsv"),
              ["agent", "problem", "rounds", "orig_end_s", "sim_end_s", "sim_over_orig"], prow)

    sim_start = min(starts.values())
    sim_make = max(rec_ends.values()) - sim_start
    o_make = max(v["end_s"] for v in o_agents.values()) - min(v["start_s"] for v in o_agents.values())
    sim_tot = {a: defaultdict(float) for a in reqs}
    cut_tot = {a: defaultdict(float) for a in reqs}
    by_k, by_j = defaultdict(float), defaultdict(float)          # REC requests only
    all_k, all_j = defaultdict(float), defaultdict(float)        # including the cut load
    for r in timeline:
        rec = r["load"] == "rec"
        (sim_tot if rec else cut_tot)[r["agent"]][r["kind"]] += r["dur_s"]
        for lv, v in r["_levels"].items():
            (all_k if r["kind"] == "decode" else all_j)[lv] += v
            if rec:
                (by_k if r["kind"] == "decode" else by_j)[lv] += v
    tj, tk = sum(by_j.values()), sum(by_k.values())
    atj, atk = sum(all_j.values()), sum(all_k.values())
    summary = {
        "mode": "check" if mode_check else "run",
        "config": {"tasks": task_mode, "overlap_count": args.overlap_count, "decode_tokens": args.decode_tokens,
                   "start": args.start, "rec": os.path.basename(os.path.abspath(args.rec)),
                   "cut": os.path.basename(args.cut) if getattr(args, "cut", None) else None,
                   "cut_tool_gaps": ("task of the measured gap between two cut requests; no multiplier, no solo time"
                                     if cut else None),
                   "scope": "all comparisons use the REC requests only",
                   "solo_fill": solo_fill,
                   "ms_table_until_s": getattr(args, "until", None),
                   "ms_table": ms_rows if ms_rows else os.path.basename(getattr(args, "ms_table", None) or "") or None,
                   "overlap": os.path.basename(getattr(args, "overlap", None) or "") or None if task_mode != "original" else None},
        "inputs_bytes": file_sizes(args.rec, [getattr(args, "cut", None), getattr(args, "ms_table", None),
                                              getattr(args, "overlap", None) if task_mode != "original" else None]),
        "meta": _read_meta(args.rec),
        "n_agents": len(reqs),
        # which batch of problems the "all done" time covers (differs between recordings)
        "problems_covered": {str(a): [{"problem": p["problem"], "rounds": p["rounds"]} for p in prow if p["agent"] == a]
                             for a in sorted(reqs)},
        "sim": {"makespan_s": sim_make, "agent_end_s": {str(a): rec_ends[a] for a in sorted(rec_ends)},
                "agent_totals_s": {str(a): dict(sim_tot[a]) for a in sorted(sim_tot)},
                "cut_load": ({"makespan_with_cut_s": max(ends.values()) - sim_start,
                              "agent_end_with_cut_s": {str(a): ends[a] for a in sorted(ends)},
                              "agent_totals_s": {str(a): dict(cut_tot[a]) for a in sorted(cut_tot)},
                              "requests": {str(a): len(cut.get(a, [])) for a in sorted(reqs)},
                              "cancelled_requests": {str(a): sum(1 for q in cut.get(a, []) if q.cancelled) for a in sorted(reqs)}}
                             if cut else None)},
        "orig": {"makespan_s": o_make, "agents": {str(a): o_agents[a] for a in sorted(o_agents)}},
        "compare": {"sim_over_orig": sim_make / o_make if o_make > 0 else None,
                    "orig_over_sim": o_make / sim_make if sim_make > 0 else None,
                    "sim_minus_orig_s": sim_make - o_make,
                    "error_pct": (sim_make - o_make) / o_make * 100.0 if o_make > 0 else None},
        "overlap": {"decode_time_s_by_k": {str(k): by_k[k] for k in sorted(by_k)},
                    "decode_time_share_k_ge_2": (sum(v for k, v in by_k.items() if k >= 2) / tk) if tk > 0 else None,
                    "task_time_s_by_overlap": {str(j): by_j[j] for j in sorted(by_j)},
                    "task_time_share_overlap_ge_2": (sum(v for j, v in by_j.items() if j >= 2) / tj) if tj > 0 else None,
                    "decode_time_s_by_k_incl_cut": {str(k): all_k[k] for k in sorted(all_k)},
                    "task_time_s_by_overlap_incl_cut": {str(j): all_j[j] for j in sorted(all_j)}},
    }
    with open(os.path.join(args.out, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)
        f.write("\n")
    report(summary)
    return summary


def _read_meta(rec):
    p = rec_path(rec, "meta.json")
    if not os.path.isfile(p):
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def report(s):
    c = s["compare"]
    print("%s: tasks=%s overlap_count=%s decode_tokens=%s start=%s cut=%s (comparison scope: REC requests)" % (
        s["mode"], s["config"]["tasks"], s["config"]["overlap_count"], s["config"]["decode_tokens"], s["config"]["start"],
        s["config"].get("cut")))
    print("all problems done: sim %.3f s, original %.3f s; sim/orig %s, orig/sim %s, error %s%%" % (
        s["sim"]["makespan_s"], s["orig"]["makespan_s"], _g(c["sim_over_orig"]), _g(c["orig_over_sim"]), _g(c["error_pct"])))
    for a in sorted(s["sim"]["agent_end_s"], key=int):
        o = s["orig"]["agents"][a]
        t = s["sim"]["agent_totals_s"][a]
        print("  agent %s: end sim %.3f / orig %.3f s | sim prefill %.1f decode %.1f task %.1f | orig prefill %.1f decode %.1f task %.1f other %.1f" % (
            a, s["sim"]["agent_end_s"][a], o["end_s"], t.get("prefill", 0.0), t.get("decode", 0.0), t.get("task", 0.0),
            o["prefill_s"], o["decode_s"], o["task_s"], o["other_s"]))
    ov = s["overlap"]
    print("decode time with >=2 agents decoding: %s; task time with overlap >=2: %s" % (
        _g(ov["decode_time_share_k_ge_2"]), _g(ov["task_time_share_overlap_ge_2"])))


def _g(x):
    return "n/a" if x is None else "%.4g" % x


# --------------------------------------------------------------------------- commands

def cmd_table(args):
    rows = build_ms_table(load_steps(args.rec, args.until), args.steps, args.stat)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    write_tsv(args.out, ["k", "ms_per_token", "n_steps", "mean_ms", "median_ms", "p10_ms", "p90_ms", "stat", "steps"], rows)
    for r in rows:
        print("k=%d ms/token=%.3f (n=%d, mean %.3f, median %.3f)" % (r["k"], r["ms_per_token"], r["n_steps"], r["mean_ms"], r["median_ms"]))


def cmd_run(args):
    if args.tasks != "original" and not args.overlap:
        fail("--overlap is required unless --tasks original")
    do_run(args, load_ms_table(args.ms_table))


def cmd_check(args):
    rows = build_ms_table(load_steps(args.rec, args.until), args.steps, args.stat)
    args.tasks, args.overlap, args.overlap_count = "original", None, "all"
    do_run(args, {r["k"]: r["ms_per_token"] for r in rows}, ms_rows=rows, mode_check=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--rec", required=True, help="recording folder (requests.tsv, tools.tsv, ...)")
        p.add_argument("--out", required=True)

    def loop_opts(p):
        p.add_argument("--decode-tokens", choices=["gen", "gen-1"], default="gen")
        p.add_argument("--start", choices=["original", "zero"], default="original")
        p.add_argument("--cut", help="requests_cut.tsv: extra load of the cut last problems (estimated); "
                                     "comparisons stay scoped to the REC requests")

    def table_opts(p):
        p.add_argument("--steps", choices=["pure", "all"], default="pure")
        p.add_argument("--stat", choices=["mean", "median"], default="mean")
        p.add_argument("--until", type=float, help="build the ms/token table only from steps that end by this time (s)")

    t = sub.add_parser("table", help="ms/token table from the original steps")
    common(t)
    table_opts(t)
    t.set_defaults(fn=cmd_table)

    r = sub.add_parser("run", help="closed-loop simulation")
    common(r)
    loop_opts(r)
    r.add_argument("--ms-table", required=True)
    r.add_argument("--tasks", choices=["original", "solo15", "solo16"], required=True)
    r.add_argument("--overlap", help="overlap.tsv (needed for solo15/solo16)")
    r.add_argument("--overlap-count", choices=["all", "same_tool"], default="all")
    r.add_argument("--solo-from", help="another recording folder: its replayed solo times fill the blank solo15_s/solo16_s "
                                       "of this recording's tools.tsv (same call, else median of the same tool and exit code)")
    r.set_defaults(fn=cmd_run)

    c = sub.add_parser("check", help="stitching check: original table, original task and prefill times")
    common(c)
    loop_opts(c)
    table_opts(c)
    c.set_defaults(fn=cmd_check)

    args = ap.parse_args(argv)
    try:
        args.fn(args)
    except InputError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
