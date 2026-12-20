#!/usr/bin/env -S python3 -B -I
"""cgroup water-filling model of heavy tool calls (rebuild then ctest).  Standard library only.

Run:  python3 -B -I toolmodel.py <command> [outdir]
Commands: see the __main__ block at the bottom (report, inputs, oracle, heldout, checks, variants; report, oracle, checks and variants also need data/curve/multi-mix.tsv, which is not in this repo (they stop with FileNotFoundError)).  Every measured input comes from files in the data/ folder next to this file (read only); the shape numbers n_low and head_frac are constants set in this file.

MODEL
  * One call = one docker container = one cgroup.  All cgroups are pinned to the same C cores and have equal
    cpu weight.  At any instant each active call i has a *demand* n_i = number of runnable threads it has.
  * Allocation = water-filling (work-conserving max-min fairness) of the C cores over the n_i:
    a_i = min(n_i, level), level chosen so that sum a_i = min(C, sum n_i).  Inside a cgroup every thread gets a_i/n_i (<= 1).
  * A call has phases.  Phase "rebuild" = a list of segments (demand n, work w in alone-CPU-seconds).
    Phase "ctest"   = the real ctest scheduler: N slots, the test list and start order of the alone ctest log,
                      each running test has demand f cores and its alone log duration times a time scale s as work (ctest_mode wall_and_cpu, the primary: f and s are fitted to the alone wall and CPU-seconds, see fit_ctest_scale; wall: f = 1, s fitted to the wall only; raw: f = 1, s = 1; fmt: f = 1, s = 1).
  * Progress of work = (a_i / n_i) / kappa per thread, kappa = interference inflation >= 1 (CPU-seconds per unit work).
    kappa depends on how many cgroups of the same class (rebuild or ctest) are active now, taken from the measured
    CPU-seconds-per-copy of the same-kind k-curve (CPU(k)/CPU(1)); mode "none" sets kappa = 1.
  * Events: start of a call, end of a rebuild segment, end of one test (which starts the next test in that call),
    end of a phase.  Between events all rates are constant, so the integration is exact.
"""
import csv, math, os, re, sys

T202 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data") + os.sep
HERE = os.path.dirname(os.path.abspath(__file__))

# ----------------------------------------------------------------------------------------------- inputs
def load_curve():
    """curve.tsv -> {(repo, cores, phase, k): (wall_median, cpu_per_copy)}"""
    out = {}
    for r in csv.DictReader(open(T202 + "curve/curve.tsv"), delimiter="\t"):
        out[(r["repo"], int(r["cores"]), r["phase"], int(r["k"]))] = (float(r["wall_s_median"]), float(r["cpu_s_per_copy"]))
    return out


def load_ctest_log(repo, cores):
    """repo/<repo>-<cores>-parallel-ctest.log -> list of (name, duration_s) in START order (ctest 'Start' lines)."""
    starts, dur = [], {}
    for ln in open(T202 + "repo/%s-%d-parallel-ctest.log" % (repo, cores)):
        m = re.match(r"\s+Start\s+(\d+): (\S+)", ln)
        if m:
            starts.append((int(m.group(1)), m.group(2)))
        m = re.match(r"\s*\d+/\d+ Test\s+#(\d+): (\S+) \.+\s+(\S+)\s+([\d.]+) sec", ln)
        if m:
            dur[int(m.group(1))] = float(m.group(4))
    return [(nm, dur[n]) for n, nm in starts]


def ctest_alone_total(durs, slots, f, cores=None):
    """Alone makespan of the ctest dispatch: `slots` test slots, each running test is one process tree that wants f cores,
       `cores` cores in total (default = slots).  Equal-share when f*running > cores.  Event simulation, kappa = 1."""
    cores = slots if cores is None else cores
    queue, run, t = list(durs), [], 0.0
    while queue or run:
        while queue and len(run) < slots:
            run.append(queue.pop(0))
        n = len(run)
        rate = min(1.0, cores / (f * n))
        dt = min(run) / rate
        t += dt
        run = [w - dt * rate for w in run]
        run = [w for w in run if w > 1e-9]
    return t


def fit_ctest_scale(raw, n, W, C):
    """Two measured numbers of the ALONE run (wall W, CPU-seconds C) fix two scales of the log profile:
       time scale s (all durations *s) and cores-per-running-test f = C / (s*sum(raw)).  Solved by bisection on s so that the
       alone makespan (including the throttling when f*running > n) equals W."""
    tot = sum(raw)
    lo, hi = 0.01 * W / max(raw), 100.0 * W / max(raw)
    for _ in range(200):
        s = math.sqrt(lo * hi)
        f = C / (s * tot)
        if ctest_alone_total([d * s for d in raw], n, f) > W:
            hi = s
        else:
            lo = s
    s = math.sqrt(lo * hi)
    return s, C / (s * tot)


class Inputs:
    """Everything the model reads, per (repo, cores)."""

    def __init__(self, ctest_mode="wall_and_cpu"):
        self.curve = load_curve()
        self.ctest = {}
        self.ctest_mode = ctest_mode
        for repo in ("json", "fmt"):
            for n in (8, 15):
                W, C = self.curve[(repo, n, "ctest", 1)]
                if repo == "fmt":                # fmt's ctest phase is modelled as one short single-thread test (f = 1): no log profile, no kappa
                    self.ctest[(repo, n)] = {"durs": [W], "f": 1.0, "scale": 1.0, "names": ["fmt-all"], "log_total": W, "sum_raw": W}
                    continue
                lg = load_ctest_log(repo, n)
                raw = [d for _, d in lg]
                if ctest_mode == "raw":          # log durations as they are, 1 core per test
                    s, f = 1.0, 1.0
                elif ctest_mode == "wall":       # time scale only: alone makespan = W
                    s, f = W / ctest_alone_total(raw, n, 1.0), 1.0
                else:                            # wall_and_cpu: time scale s and cores-per-test f: makespan = W and CPU = C
                    s, f = fit_ctest_scale(raw, n, W, C)
                self.ctest[(repo, n)] = {"durs": [d * s for d in raw], "f": f, "scale": s, "names": [nm for nm, _ in lg],
                                         "log_total": ctest_alone_total(raw, n, 1.0), "sum_raw": sum(raw)}

    def alone(self, repo, n, phase):
        return self.curve[(repo, n, phase, 1)]

    def kappa_table(self, repo, n, phase):
        """{k: CPU(k)/CPU(1)} from the same-kind k-curve (input; measured CPU-seconds per copy)."""
        ov = getattr(self, "kappa_override", {}).get((repo, n, phase))
        if ov is not None:
            return ov
        c1 = self.curve[(repo, n, phase, 1)][1]
        return {k: self.curve[(repo, n, phase, k)][1] / c1 for k in (1, 2, 4, 8, 16) if (repo, n, phase, k) in self.curve}


def interp_log2(table, k):
    ks = sorted(table)
    if k <= ks[0]:
        return table[ks[0]]
    if k >= ks[-1]:
        return table[ks[-1]]
    for a, b in zip(ks, ks[1:]):
        if a <= k <= b:
            x = (math.log2(k) - math.log2(a)) / (math.log2(b) - math.log2(a))
            return table[a] + (table[b] - table[a]) * x


# ----------------------------------------------------------------------------------------------- profiles
def rebuild_segments(inp, repo, n, n_low, head_frac):
    """Demand profile of a rebuild from its ALONE wall W and CPU-seconds Cpu (curve.tsv, k=1) and one shape number n_low.
       Low-parallelism part (head and tail together): demand n_low, duration S = (n*W - Cpu)/(n - n_low), work n_low*S.
       Body: demand n, work Cpu - n_low*S.   head_frac of S is placed before the body, the rest after it."""
    W, cpu = inp.alone(repo, n, "rebuild")
    if cpu < n_low * W:                   # average parallelism below n_low (e.g. "only a test file changed"): one segment at the average
        return [[cpu / W, cpu]]
    q = n * W - cpu                       # idle core-seconds of the alone run
    s = q / (n - n_low) if q > 0 else 0.0
    body = cpu - n_low * s
    segs = []
    if s * head_frac > 1e-12:
        segs.append([n_low, n_low * s * head_frac])
    segs.append([float(n), body])
    if s * (1 - head_frac) > 1e-12:
        segs.append([n_low, n_low * s * (1 - head_frac)])
    return segs


# ----------------------------------------------------------------------------------------------- simulation
def waterfill(demands, cap):
    order = sorted(range(len(demands)), key=lambda i: demands[i])
    alloc = [0.0] * len(demands)
    rem, left = float(cap), len(demands)
    for i in order:
        a = min(demands[i], rem / left)
        alloc[i] = a
        rem -= a
        left -= 1
    return alloc


class Call:
    def __init__(self, cid, t_start, phases):
        self.cid, self.t_start, self.phases = cid, t_start, phases   # phases: list of dict(kind='rebuild'|'ctest', repo=..)
        self.pi = -1
        self.t_begin = {}
        self.t_end = {}
        self.cpu = {}                 # phase index -> CPU-seconds consumed
        self.started = False
        self.done = False

    # --- phase entry
    def enter(self, inp, cores, t, params):
        self.pi += 1
        if self.pi >= len(self.phases):
            self.done = True
            return
        ph = self.phases[self.pi]
        self.t_begin[self.pi] = t
        self.cpu[self.pi] = 0.0
        if ph["kind"] == "rebuild":
            self.segs = rebuild_segments(inp, ph["repo"], cores, params["n_low"], params["head_frac"])
            self.si = 0
        else:
            d = inp.ctest[(ph["repo"], cores)]["durs"]
            self.f = inp.ctest[(ph["repo"], cores)]["f"]
            self.queue = list(d)
            self.running = []
            self.slots = cores
            self._fill()

    def _fill(self):
        while self.queue and len(self.running) < self.slots:
            self.running.append(self.queue.pop(0))

    def demand(self):
        ph = self.phases[self.pi]
        if ph["kind"] == "rebuild":
            return self.segs[self.si][0]
        return self.f * len(self.running)

    def kind(self):
        return self.phases[self.pi]["kind"]


def kappa_of(inp, call, cores, calls_active, mode):
    if isinstance(mode, tuple):                  # ("oracle", {"rebuild": x, "ctest": y}): DIAGNOSTIC ONLY, uses measured mixed CPU-seconds
        return mode[1][call.kind()]
    if mode == "none":
        return 1.0
    ph = call.phases[call.pi]
    tab = inp.kappa_table(ph["repo"], cores, "rebuild" if ph["kind"] == "rebuild" else "ctest")
    if ph["repo"] == "fmt" and ph["kind"] == "ctest":
        return 1.0                              # fmt's ctest phase has only 0.1-0.2 s of CPU per copy in curve.tsv (one decimal), too coarse for a CPU(k)/CPU(1) kappa; kappa = 1
    if mode == "same":
        k = sum(1 for c in calls_active if c.kind() == ph["kind"])
    elif mode == "all":
        k = len(calls_active)
    else:
        raise ValueError(mode)
    return interp_log2(tab, k)


def simulate(inp, cores, calls, params, mode="same", trace=None):
    """calls: list of Call.  Fills call.t_begin / t_end / cpu and returns the same list."""
    t = 0.0
    pending = sorted(calls, key=lambda c: c.t_start)
    active = []
    EPS = 1e-9
    guard = 0
    while pending or active:
        guard += 1
        if guard > 2_000_000:
            raise RuntimeError("too many events")
        while pending and pending[0].t_start <= t + EPS:
            c = pending.pop(0)
            c.enter(inp, cores, t, params)
            active.append(c)
        if not active:
            t = pending[0].t_start
            continue
        dem = [c.demand() for c in active]
        alloc = waterfill(dem, cores)
        kap = [kappa_of(inp, c, cores, active, mode) for c in active]
        # time to next event
        dt = pending[0].t_start - t if pending else float("inf")
        for c, a, k in zip(active, alloc, kap):
            if a <= 0:
                continue
            if c.kind() == "rebuild":
                dt = min(dt, c.segs[c.si][1] * k / a)
            else:
                n = c.f * len(c.running)
                for w in c.running:
                    dt = min(dt, w * k * n / a)
        dt = max(dt, 0.0)
        # advance
        for c, a, k in zip(active, alloc, kap):
            c.cpu[c.pi] += a * dt
            if a <= 0:
                continue
            if c.kind() == "rebuild":
                c.segs[c.si][1] -= a * dt / k
            else:
                n = c.f * len(c.running)
                c.running = [w - dt * a / (n * k) for w in c.running]
        t += dt
        # completions
        for c in list(active):
            if c.kind() == "rebuild":
                while c.si < len(c.segs) and c.segs[c.si][1] <= EPS:
                    c.si += 1
                finished = c.si >= len(c.segs)
            else:
                c.running = [w for w in c.running if w > EPS]
                c._fill()
                finished = not c.running and not c.queue
            if finished:
                c.t_end[c.pi] = t
                c.enter(inp, cores, t, params)
                if c.done:
                    active.remove(c)
        if trace is not None:
            trace.append((t, [(c.cid, c.kind(), c.demand()) for c in active]))
    return calls


def run_case(inp, cores, specs, params, mode="same"):
    """specs: list of (t_start, [phase dicts]).  Returns one dict per call: t_start and phases = [(kind, begin, end, cpu_seconds)], begin and end relative to t_start."""
    calls = [Call(i, t0, phs) for i, (t0, phs) in enumerate(specs)]
    simulate(inp, cores, calls, params, mode)
    out = []
    for c in calls:
        out.append({"t_start": c.t_start, "phases": [(c.phases[i]["kind"], c.t_begin[i] - c.t_start, c.t_end[i] - c.t_start, c.cpu[i]) for i in range(len(c.phases))]})
    return out


R = lambda repo: {"kind": "rebuild", "repo": repo}
T = lambda repo: {"kind": "ctest", "repo": repo}

DEFAULT = {"n_low": 3.0, "head_frac": 0.5}


# ----------------------------------------------------------------------------------------------- evaluation
import statistics

PRIMARY = {"n_low": 3.0, "head_frac": 0.5, "mode": "same", "ctest_mode": "wall_and_cpu"}


def same_kind_rows(inp, params, mode):
    """Same-kind curves k=1..16: k identical calls start together; predicted = mean wall over the k copies."""
    rows = []
    for repo, n, ph in (("json", 8, "rebuild"), ("json", 15, "rebuild"), ("fmt", 8, "rebuild"), ("fmt", 15, "rebuild"),
                        ("json", 8, "ctest"), ("json", 15, "ctest")):
        for k in (1, 2, 4, 8, 16):
            ph_d = R(repo) if ph == "rebuild" else T(repo)
            out = run_case(inp, n, [(0.0, [ph_d]) for _ in range(k)], params, mode)
            pred = statistics.mean(o["phases"][0][2] for o in out)
            meas = inp.curve[(repo, n, ph, k)][0]
            cpu_pred = statistics.mean(o["phases"][0][3] for o in out)
            cpu_meas = inp.curve[(repo, n, ph, k)][1]
            rows.append({"repo": repo, "cores": n, "phase": ph, "k": k, "meas": meas, "pred": pred, "err": (pred - meas) / meas,
                         "cpu_meas": cpu_meas, "cpu_pred": cpu_pred})
    return rows


def load_mix():
    """multi-mix.tsv -> {(cores, a, b, kind): [wall of each copy]}"""
    out = {}
    for r in csv.DictReader(open(T202 + "curve/multi-mix.tsv"), delimiter="\t"):
        if r["copy"] == "all":
            continue
        m = re.match(r"mix(\d+)\+(\d+)-(rebuild|ctest)", r["phase"])
        a, b, kind = int(m.group(1)), int(m.group(2)), m.group(3)
        out.setdefault((int(r["cores"]), a, b, kind), []).append((float(r["wall_s"]), float(r["cpu_s"])))
    return out


def mixed_rows(inp, params, mode):
    mix = load_mix()
    rows = []
    for (n, a, b, kind), vals in sorted(mix.items()):
        pass
    for n in (8, 15):
        for a, b in ((1, 1), (1, 3), (3, 1), (2, 2), (4, 4)):
            specs = [(0.0, [R("json")]) for _ in range(a)] + [(0.0, [T("json")]) for _ in range(b)]
            out = run_case(inp, n, specs, params, mode)
            for kind, idxs in (("rebuild", range(0, a)), ("ctest", range(a, a + b))):
                pred = statistics.mean(out[i]["phases"][0][2] for i in idxs)
                cpu_pred = statistics.mean(out[i]["phases"][0][3] for i in idxs)
                vals = mix[(n, a, b, kind)]
                w = [v[0] for v in vals]
                meas = statistics.mean(w)
                rows.append({"cores": n, "a": a, "b": b, "phase": kind, "meas": meas, "meas_min": min(w), "meas_max": max(w),
                             "pred": pred, "err": (pred - meas) / meas, "cpu_meas": statistics.mean(v[1] for v in vals), "cpu_pred": cpu_pred})
    return rows


def summarize(rows):
    e = [abs(r["err"]) for r in rows]
    return "n=%d mean|e|=%.1f%% max|e|=%.1f%%" % (len(e), 100 * statistics.mean(e), 100 * max(e))


def make_inputs(cfg):
    return Inputs(ctest_mode=cfg["ctest_mode"])


def write_tsv(path, rows, cols):
    with open(path, "w") as f:
        f.write("\t".join(cols) + "\n")
        for r in rows:
            f.write("\t".join(("%.4f" % r[c]) if isinstance(r[c], float) else str(r[c]) for c in cols) + "\n")


def cmd_report(outdir):
    cfg = dict(PRIMARY)
    inp = make_inputs(cfg)
    params = {"n_low": cfg["n_low"], "head_frac": cfg["head_frac"]}
    sk = same_kind_rows(inp, params, cfg["mode"])
    skk = [r for r in sk if r["k"] >= 2]
    mx = mixed_rows(inp, params, cfg["mode"])
    write_tsv(os.path.join(outdir, "same_kind_errors.tsv"), sk, ["repo", "cores", "phase", "k", "meas", "pred", "err", "cpu_meas", "cpu_pred"])
    write_tsv(os.path.join(outdir, "mixed_errors.tsv"), mx, ["cores", "a", "b", "phase", "meas", "meas_min", "meas_max", "pred", "err", "cpu_meas", "cpu_pred"])
    print("PRIMARY", cfg)
    print("same-kind k>=2 all:", summarize(skk))
    for ph in ("rebuild", "ctest"):
        print("  ", ph, summarize([r for r in skk if r["phase"] == ph]))
    print("mixed all:", summarize(mx))
    for ph in ("rebuild", "ctest"):
        print("  ", ph, summarize([r for r in mx if r["phase"] == ph]))
    print()
    for r in sk:
        if r["k"] >= 2:
            print("same-kind %-4s %2d %-7s k=%2d meas %7.1f pred %7.1f e %+5.1f%%" % (r["repo"], r["cores"], r["phase"], r["k"], r["meas"], r["pred"], 100 * r["err"]))
    print()
    for r in mx:
        print("mixed %2d cores %d+%d %-7s meas %6.1f [%6.1f..%6.1f] pred %6.1f e %+6.1f%%  cpu meas %6.1f pred %6.1f" % (
            r["cores"], r["a"], r["b"], r["phase"], r["meas"], r["meas_min"], r["meas_max"], r["pred"], 100 * r["err"], r["cpu_meas"], r["cpu_pred"]))


def cmd_variants(outdir):
    """Sensitivity table: every combination is reported, nothing is selected here."""
    out = []
    for ctm in ("wall_and_cpu", "wall", "raw"):
        inp = Inputs(ctest_mode=ctm)
        for mode in ("none", "same", "all"):
            for n_low in (1.0, 2.0, 3.0, 4.0):
                for hf in (0.0, 0.5, 1.0):
                    params = {"n_low": n_low, "head_frac": hf}
                    sk = [r for r in same_kind_rows(inp, params, mode) if r["k"] >= 2]
                    mx = mixed_rows(inp, params, mode)
                    row = {"ctest_mode": ctm, "kappa_mode": mode, "n_low": n_low, "head_frac": hf}
                    for tag, rows in (("sk", sk), ("mix", mx)):
                        for ph in ("rebuild", "ctest"):
                            e = [abs(r["err"]) for r in rows if r["phase"] == ph]
                            row["%s_%s_mean" % (tag, ph)] = 100 * statistics.mean(e)
                            row["%s_%s_max" % (tag, ph)] = 100 * max(e)
                        e = [abs(r["err"]) for r in rows]
                        row["%s_all_mean" % tag] = 100 * statistics.mean(e)
                        row["%s_all_max" % tag] = 100 * max(e)
                    out.append(row)
    cols = list(out[0])
    write_tsv(os.path.join(outdir, "variants.tsv"), out, cols)
    for r in out:
        print("%-13s kappa=%-4s n_low=%.0f head=%.1f | same-kind reb %.1f/%.1f ct %.1f/%.1f | mixed reb %.1f/%.1f ct %.1f/%.1f all %.1f/%.1f" % (
            r["ctest_mode"], r["kappa_mode"], r["n_low"], r["head_frac"], r["sk_rebuild_mean"], r["sk_rebuild_max"], r["sk_ctest_mean"], r["sk_ctest_max"],
            r["mix_rebuild_mean"], r["mix_rebuild_max"], r["mix_ctest_mean"], r["mix_ctest_max"], r["mix_all_mean"], r["mix_all_max"]))


SERIES_REB = (("json", 8), ("json", 15), ("fmt", 8), ("fmt", 15))
SERIES_ALL = SERIES_REB + ()


def kerr(inp, params, mode, series, phase, ks=(2, 4, 8, 16)):
    out = {}
    for repo, n in series:
        for k in ks:
            ph_d = R(repo) if phase == "rebuild" else T(repo)
            res = run_case(inp, n, [(0.0, [ph_d]) for _ in range(k)], params, mode)
            pred = statistics.mean(o["phases"][0][2] for o in res)
            meas = inp.curve[(repo, n, phase, k)][0]
            out[(repo, n, k)] = (pred - meas) / meas
    return out


def cmd_checks(outdir):
    lines = []
    P = lambda *a: (lines.append(" ".join(str(x) for x in a)), print(*a))
    inp = Inputs(ctest_mode="wall_and_cpu")
    # (1) leave-one-series-out for n_low (grid 1,2,3,4); other 3 rebuild series choose, held-out series is predicted
    P("== (1) n_low chosen on 3 rebuild series, predicted on the 4th (kappa from the 4th series' own CPU-seconds, head_frac 0.5)")
    for held in SERIES_REB:
        rest = [s_ for s_ in SERIES_REB if s_ != held]
        best = None
        for nl in (1.0, 2.0, 3.0, 4.0):
            e = kerr(inp, {"n_low": nl, "head_frac": 0.5}, "same", rest, "rebuild")
            m = statistics.mean(abs(v) for v in e.values())
            if best is None or m < best[1]:
                best = (nl, m)
        e = kerr(inp, {"n_low": best[0], "head_frac": 0.5}, "same", [held], "rebuild")
        P("held out %-5s %2d: chosen n_low=%.0f (fit mean|e| %.1f%%)  held-out errors k=2,4,8,16: %s  mean|e| %.1f%% max %.1f%%" % (
            held[0], held[1], best[0], 100 * best[1], " ".join("%+.1f%%" % (100 * v) for v in e.values()), 100 * statistics.mean(abs(v) for v in e.values()), 100 * max(abs(v) for v in e.values())))
    # (2) kappa table with one k removed (log2 interpolation between neighbours)
    P("== (2) kappa table with k removed, interpolated; wall at that k predicted (PRIMARY shape)")
    prm = {"n_low": 3.0, "head_frac": 0.5}
    for phase, series in (("rebuild", SERIES_REB), ("ctest", (("json", 8), ("json", 15)))):
        errs = []
        for repo, n in series:
            full = inp.kappa_table(repo, n, phase)
            for kk in (2, 4, 8):
                tab = {k: v for k, v in full.items() if k != kk}
                inp.kappa_override = {(repo, n, phase): tab}
                e = kerr(inp, prm, "same", [(repo, n)], phase, ks=(kk,))
                errs.append(e[(repo, n, kk)])
                P("   %-7s %-4s %2d remove k=%d: kappa interp %.3f vs measured %.3f ; wall e %+.1f%%" % (phase, repo, n, kk, interp_log2(tab, kk), full[kk], 100 * e[(repo, n, kk)]))
        inp.kappa_override = {}
        P("   %s: mean|e| %.1f%% max %.1f%%" % (phase, 100 * statistics.mean(abs(x) for x in errs), 100 * max(abs(x) for x in errs)))
    # (3) one-point kappa:  kappa(k) = 1 + a (1 - 1/k), a from ONE saturated copy count kref
    P("== (3) one-point kappa form 1 + a(1-1/k), a from CPU-seconds at kref only (PRIMARY shape); errors on all k>=2")
    for kref in (4, 8, 16):
        allerr = {"rebuild": [], "ctest": []}
        for phase, series in (("rebuild", SERIES_REB), ("ctest", (("json", 8), ("json", 15)))):
            for repo, n in series:
                full = inp.kappa_table(repo, n, phase)
                a = (full[kref] - 1.0) / (1.0 - 1.0 / kref)
                inp.kappa_override = {(repo, n, phase): {k: 1.0 + a * (1.0 - 1.0 / k) for k in (1, 2, 4, 8, 16)}}
                e = kerr(inp, prm, "same", [(repo, n)], phase)
                allerr[phase] += list(e.values())
        inp.kappa_override = {}
        P("   kref=%2d: rebuild mean|e| %.1f%% max %.1f%% ; ctest mean|e| %.1f%% max %.1f%%" % (
            kref, 100 * statistics.mean(abs(x) for x in allerr["rebuild"]), 100 * max(abs(x) for x in allerr["rebuild"]),
            100 * statistics.mean(abs(x) for x in allerr["ctest"]), 100 * max(abs(x) for x in allerr["ctest"])))
    # (4) one-point kappa (kref=4) on the mixed runs: only the kappa input changes, the shape numbers stay the same
    ov = {}
    for phase in ("rebuild", "ctest"):
        for n in (8, 15):
            full = inp.kappa_table("json", n, phase)
            a = (full[4] - 1.0) / 0.75
            ov[("json", n, phase)] = {k: 1.0 + a * (1.0 - 1.0 / k) for k in (1, 2, 4, 8, 16)}
    inp.kappa_override = ov
    P("== (4) mixed runs with the one-point kappa from k=4 copies only (a_rebuild, a_ctest per core count):", {key: round((v[4] - 1) / 0.75, 3) for key, v in ov.items()})
    mx1 = mixed_rows(inp, prm, "same")
    P("   mixed one-point kappa:", summarize(mx1), "| rebuild", summarize([r for r in mx1 if r["phase"] == "rebuild"]), "| ctest", summarize([r for r in mx1 if r["phase"] == "ctest"]))
    inp.kappa_override = {}
    sk1 = None
    open(os.path.join(outdir, "checks.txt"), "w").write("\n".join(lines) + "\n")


HELDOUT_AB = [(2, 1), (1, 2), (5, 3), (3, 5), (6, 2), (2, 6), (8, 8)]


def heldout_specs(n):
    """All held-out cases -> {case: specs}.  specs = list of (t_start, [phases])."""
    cases = {}
    for a, b in HELDOUT_AB:
        cases["a_%drebuild_%dtest" % (a, b)] = [(0.0, [R("json")]) for _ in range(a)] + [(0.0, [T("json")]) for _ in range(b)]
    for m in (2, 3, 4, 6):
        cases["b_%dfull_together" % m] = [(0.0, [R("json"), T("json")]) for _ in range(m)]
    for gap in (15, 40):
        cases["c_4full_stagger%ds" % gap] = [(float(gap * i), [R("json"), T("json")]) for i in range(4)]
    cases["d_json_full+fmt_full"] = [(0.0, [R("json"), T("json")]), (0.0, [R("fmt"), T("fmt")])]
    return cases


def heldout_rows(inp, params, mode):
    rows = []
    for n in (8, 15):
        for case, specs in heldout_specs(n).items():
            out = run_case(inp, n, specs, params, mode)
            for ci, o in enumerate(out):
                names = [("rebuild" if k == "rebuild" else "test", w) for k, b0, e0, c0 in o["phases"] for w in [e0 - b0]]
                for nm, w in names:
                    rows.append({"case": case, "cores": n, "call": ci, "phase": nm, "pred": w})
                if len(o["phases"]) == 2:
                    rows.append({"case": case, "cores": n, "call": ci, "phase": "total", "pred": o["phases"][-1][2] - o["phases"][0][1]})
                    rows.append({"case": case, "cores": n, "call": ci, "phase": "end_abs", "pred": o["t_start"] + o["phases"][-1][2]})
    return rows


def cmd_heldout(outdir):
    cfg = PRIMARY
    inp = make_inputs(cfg)
    params = {"n_low": cfg["n_low"], "head_frac": cfg["head_frac"]}
    rows = heldout_rows(inp, params, cfg["mode"])
    # predictions file: only the rebuild, test and total phases
    with open(os.path.join(outdir, "heldout_predictions.tsv"), "w") as f:
        f.write("case\tcores\tcall_index\tphase\tpredicted_wall_s\n")
        for r in rows:
            if r["phase"] != "end_abs":
                f.write("%s\t%d\t%d\t%s\t%.1f\n" % (r["case"], r["cores"], r["call"], r["phase"], r["pred"]))
    # sensitivity to every assumption that was not measured
    variants = {
        "head_frac=0": (dict(PRIMARY), {"n_low": 3.0, "head_frac": 0.0}),
        "head_frac=1": (dict(PRIMARY), {"n_low": 3.0, "head_frac": 1.0}),
        "n_low=2": (dict(PRIMARY), {"n_low": 2.0, "head_frac": 0.5}),
        "n_low=4": (dict(PRIMARY), {"n_low": 4.0, "head_frac": 0.5}),
        "kappa=none": (dict(PRIMARY, mode="none"), {"n_low": 3.0, "head_frac": 0.5}),
        "kappa=all": (dict(PRIMARY, mode="all"), {"n_low": 3.0, "head_frac": 0.5}),
    }
    allv = {}
    for name, (c, pr) in variants.items():
        iv = make_inputs(c)
        for r in heldout_rows(iv, pr, c["mode"]):
            allv.setdefault((r["case"], r["cores"], r["call"], r["phase"]), {})[name] = r["pred"]
    with open(os.path.join(outdir, "heldout_sensitivity.tsv"), "w") as f:
        f.write("case\tcores\tcall_index\tphase\tprimary\t" + "\t".join(variants) + "\tmin_over_variants\tmax_over_variants\n")
        for r in rows:
            key = (r["case"], r["cores"], r["call"], r["phase"])
            vals = [allv[key][v] for v in variants]
            f.write("%s\t%d\t%d\t%s\t%.1f\t%s\t%.1f\t%.1f\n" % (r["case"], r["cores"], r["call"], r["phase"], r["pred"], "\t".join("%.1f" % x for x in vals), min(vals + [r["pred"]]), max(vals + [r["pred"]])))
    write_tsv(os.path.join(outdir, "heldout_with_end_abs.tsv"), rows, ["case", "cores", "call", "phase", "pred"])
    print("wrote", len(rows), "rows")


def cmd_oracle(outdir):
    """DIAGNOSTIC (not a prediction): put the MEASURED CPU-seconds inflation of each mixed run into kappa (constant per class) and see
       how much of the residual is interference and how much is structure.  Uses the mixed measurements on purpose."""
    inp = Inputs(ctest_mode="wall_and_cpu")
    params = {"n_low": 3.0, "head_frac": 0.5}
    mix = load_mix()
    rows = []
    for n in (8, 15):
        c_reb = inp.alone("json", n, "rebuild")[1]
        c_ct = inp.alone("json", n, "ctest")[1]
        for a, b in ((1, 1), (1, 3), (3, 1), (2, 2), (4, 4)):
            kr = statistics.mean(v[1] for v in mix[(n, a, b, "rebuild")]) / c_reb
            kt = statistics.mean(v[1] for v in mix[(n, a, b, "ctest")]) / c_ct
            specs = [(0.0, [R("json")]) for _ in range(a)] + [(0.0, [T("json")]) for _ in range(b)]
            out = run_case(inp, n, specs, params, ("oracle", {"rebuild": kr, "ctest": kt}))
            for kind, idxs in (("rebuild", range(0, a)), ("ctest", range(a, a + b))):
                pred = statistics.mean(out[i]["phases"][0][2] for i in idxs)
                meas = statistics.mean(v[0] for v in mix[(n, a, b, kind)])
                rows.append({"cores": n, "a": a, "b": b, "phase": kind, "kappa_used": kr if kind == "rebuild" else kt, "meas": meas, "pred": pred, "err": (pred - meas) / meas})
    write_tsv(os.path.join(outdir, "diagnostic_oracle_kappa.tsv"), rows, ["cores", "a", "b", "phase", "kappa_used", "meas", "pred", "err"])
    print("ORACLE-KAPPA DIAGNOSTIC (measured mixed CPU-seconds used as kappa; not a prediction)", summarize(rows))
    for r in rows:
        print("  %2d cores %d+%d %-7s kappa %.3f meas %6.1f pred %6.1f e %+5.1f%%" % (r["cores"], r["a"], r["b"], r["phase"], r["kappa_used"], r["meas"], r["pred"], 100 * r["err"]))


def cmd_inputs(outdir):
    """Write every number the model takes from the measurements (and the derived profile) to inputs_used.tsv."""
    inp = Inputs(ctest_mode="wall_and_cpu")
    rows = []
    for repo in ("json", "fmt"):
        for n in (8, 15):
            W, C = inp.alone(repo, n, "rebuild")
            segs = rebuild_segments(inp, repo, n, PRIMARY["n_low"], PRIMARY["head_frac"])
            rows.append({"item": "rebuild_alone", "repo": repo, "cores": n, "a": W, "b": C, "c": "", "note": "wall_s, cpu_s from curve.tsv k=1 median; derived segments (demand:work) " + " ".join("%.2f:%.1f" % (d, w) for d, w in segs)})
            tab = inp.kappa_table(repo, n, "rebuild")
            rows.append({"item": "kappa_rebuild", "repo": repo, "cores": n, "a": "", "b": "", "c": "", "note": "CPU(k)/CPU(1) k=1,2,4,8,16: " + " ".join("%.3f" % tab[k] for k in sorted(tab))})
            W, C = inp.alone(repo, n, "ctest")
            c = inp.ctest[(repo, n)]
            rows.append({"item": "ctest_alone", "repo": repo, "cores": n, "a": W, "b": C, "c": "", "note": "wall_s, cpu_s from curve.tsv k=1 median; time scale %.4f, cores per running test f=%.4f; log makespan %.2f s, %d tests, sum of log durations %.1f" % (c["scale"], c["f"], c["log_total"], len(c["durs"]), c["sum_raw"])})
            if repo == "json":
                tab = inp.kappa_table(repo, n, "ctest")
                rows.append({"item": "kappa_ctest", "repo": repo, "cores": n, "a": "", "b": "", "c": "", "note": "CPU(k)/CPU(1) k=1,2,4,8,16: " + " ".join("%.3f" % tab[k] for k in sorted(tab))})
    rows.append({"item": "shape", "repo": "all", "cores": "all", "a": PRIMARY["n_low"], "b": PRIMARY["head_frac"], "c": "", "note": "a = n_low (demand of the low-parallelism head/tail part; chosen on same-kind rebuild k>=2 curves), b = head_frac (share of that part before the body; ASSUMED)"})
    write_tsv(os.path.join(outdir, "inputs_used.tsv"), rows, ["item", "repo", "cores", "a", "b", "c", "note"])
    for r in rows:
        print(r["item"], r["repo"], r["cores"], r["a"], r["b"], r["note"])


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "report"
    try:
        if cmd == "report":
            cmd_report(sys.argv[2] if len(sys.argv) > 2 else HERE)
        elif cmd == "inputs":
            cmd_inputs(sys.argv[2] if len(sys.argv) > 2 else HERE)
        elif cmd == "oracle":
            cmd_oracle(sys.argv[2] if len(sys.argv) > 2 else HERE)
        elif cmd == "heldout":
            cmd_heldout(sys.argv[2] if len(sys.argv) > 2 else HERE)
        elif cmd == "checks":
            cmd_checks(sys.argv[2] if len(sys.argv) > 2 else HERE)
        elif cmd == "variants":
            cmd_variants(sys.argv[2] if len(sys.argv) > 2 else HERE)
        else:
            print("unknown command %r; commands: report, inputs, oracle, heldout, checks, variants" % cmd, file=sys.stderr)
            sys.exit(2)
    except FileNotFoundError as e:
        msg = "file not found: %s" % e.filename
        if os.path.basename(str(e.filename)) == "multi-mix.tsv":
            msg += " (this command needs measurement data that is not in this repository)"
        sys.exit(msg)
