#!/usr/bin/env -S python3 -B -I
"""stepsim 的容器分核工具進度模型：一次呼叫＝一個容器，容器之間平分核、用不完的讓給別人。

每次呼叫的量自帶（該呼叫單獨重放的值；tools 的 phases_solo）：
  rebuild：單獨牆鐘 solo_s、CPU·秒 cpu_s（需求輪廓由這兩個數算）
  ctest  ：同上，另加那次單獨重放的 ctest log（各測試的時長與起跑順序）
  serial ：其他短段（容器啟停、套補丁、存狀態、cmake 設定、單一標頭重產）：時長＝solo_s，需求＝cpu_s／solo_s
  失敗提早結束的呼叫沒有 ctest 段就是沒有。
專案層級的量測只用一項：同時幾份時 CPU·秒的膨脹（曲線）；serial 段不膨脹。

-j 小於核數的呼叫：核數上限仍是容器的 cpuset，-j 只決定重建最多幾個編譯、ctest 同時幾個測試；
膨脹按總平行度查曲線（曲線的每一份是 -j＝核數的呼叫）：等效份數＝Σ(同類呼叫的 min(-j, 核數))／核數，下限 1。
-j＝核數時兩者都和 toolmodel.py（不考慮 -j）的算法相同。-j 小於核數的情形未以實測資料核對。

模型本身讀 toolmodel.py（路徑由命令列參數給）：分段、分核、倍率與 ctest 尺度的函式都用它的；
這裡把整段模擬做成「一步一步」的介面（start／next_event／advance／finished），讓 stepsim 的閉環和 server 共用一條時間軸。

核對（把 toolmodel.py 的案例用「每次呼叫自帶」的形式餵進來，逐呼叫比「它整段跑」和「這裡一步一步跑」的結束時刻）：
  python3 -B -I toolmodel_cgroup.py TOOLMODEL_PY
"""
import importlib.util
import re
import sys

EPS = 1e-9
MIN_DEMAND = 0.01   # 幾乎不用 CPU 的段（容器啟停在等 IO）：給很小的需求，時長仍是量到的值
SHORT_TEST_S = 1.0  # 比這短的測試段當一個單執行緒測試（toolmodel.py 對 fmt 也是這樣）


def load_core(path):
    """toolmodel.py 當模組載入。"""
    spec = importlib.util.spec_from_file_location("t202_toolmodel", path)
    if spec is None:
        sys.exit("cannot load tool model: %s" % path)
    core = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(core)
    return core


def ctest_log(path):
    """單獨重放的 ctest log → 各測試時長（秒），照起跑順序。"""
    starts, dur = [], {}
    pending = None  # 結果行被 stderr 的字截成兩行時（"...Errors while running CTest" 後面一行才是 "Passed  N sec"）
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            m = re.match(r"\s+Start\s+(\d+): (\S+)", line)
            if m:
                starts.append(int(m.group(1)))
            m = re.match(r"\s*\d+/\d+ Test\s+#(\d+): .*?\s([\d.]+) sec", line)
            if m:
                dur[int(m.group(1))] = float(m.group(2))
                pending = None
                continue
            m = re.match(r"\s*\d+/\d+ Test\s+#(\d+): ", line)
            if m:
                pending = int(m.group(1))
                continue
            m = re.match(r"\s+(?:\*+)?\w[\w ]*?\s+([\d.]+) sec\s*$", line)
            if m and pending is not None:
                dur[pending] = float(m.group(1))
            pending = None
    lost = [n for n in starts if n not in dur]
    if not starts or lost:
        sys.exit("%s: cannot read the ctest log (%d started, %d without a duration)" % (path, len(starts), len(lost)))
    return [dur[n] for n in starts]


class _Alone:
    """core.rebuild_segments 只問單獨值。"""

    def __init__(self, wall, cpu):
        self.v = (wall, cpu)

    def alone(self, repo, n, phase):
        return self.v


def fit_ctest(core, raw, slots, cores, wall, cpu):
    """單獨那次的兩個數（牆鐘、CPU·秒）定 ctest log 的時間尺度 s 與每個執行中測試的核數 f；slots＝-j，cores＝cpuset。
    slots＝cores 時就是 toolmodel.py 的 fit_ctest_scale；不相等時同一個二分法，只把核數上限分開給（一個測試可以用超過 1 核）。"""
    if slots == cores:
        return core.fit_ctest_scale(raw, slots, wall, cpu)
    tot = sum(raw)
    lo, hi = 0.01 * wall / max(raw), 100.0 * wall / max(raw)
    for _ in range(200):
        s = (lo * hi) ** 0.5
        if core.ctest_alone_total([d * s for d in raw], slots, cpu / (s * tot), cores) > wall:
            hi = s
        else:
            lo = s
    s = (lo * hi) ** 0.5
    return s, cpu / (s * tot)


def _per_call_class(core):
    class PerCall(core.Call):
        """段的內容已經算好放在 phases 裡（不查專案曲線）。"""

        def enter(self, inp, cores, t, params):
            self.pi += 1
            if self.pi >= len(self.phases):
                self.done = True
                return
            ph = self.phases[self.pi]
            self.t_begin[self.pi] = t
            self.cpu[self.pi] = 0.0
            if ph["kind"] == "rebuild":
                self.segs = [list(s) for s in ph["segs"]]
                self.si = 0
            else:
                self.f, self.queue, self.running, self.slots = ph["f"], list(ph["durs"]), [], ph["slots"]
                self._fill()

    return PerCall


class CgroupModel:
    def __init__(self, core, cores):
        cfg = core.PRIMARY
        self.core, self.cores = core, cores
        self.inp = core.Inputs(ctest_mode=cfg["ctest_mode"])
        self.params = {"n_low": cfg["n_low"], "head_frac": cfg["head_frac"]}
        if cfg["mode"] != "same":   # 下面的膨脹查法是照「同類一起算」寫的
            sys.exit("cgroup tool model: expects the primary kappa mode 'same', got %r" % cfg["mode"])
        self.call_class = _per_call_class(core)
        self.calls = {}                      # agent -> (PerCall, TaskRun)
        self.over = []                       # 做完、還沒交回的 TaskRun
        self.use = []                        # (t0, t1, 用掉的核數, 在重建的容器數, 在測試的容器數)；每段內分核不變（只給報表用）
        self.phase_log = []                  # (agent, round, seq, idx, kind, t0, t1, CPU·秒)；一段做完記一列（只給報表用）

    def prepare(self, p):
        """一段的單獨量測 → 模型用的內容。p：kind、repo、jobs、solo_s、cpu_s、ctest_log。"""
        kind, repo, wall, cpu = p["kind"], p["repo"], float(p["solo_s"]), float(p["cpu_s"] or 0)
        jobs = int(p["jobs"])
        n = min(self.cores, jobs)                    # 重建最多同時用這麼多核
        if kind == "serial":
            return {"kind": kind, "repo": repo, "durs": [wall], "f": max(cpu / wall, MIN_DEMAND), "slots": 1}
        phase = "rebuild" if kind == "rebuild" else "ctest"
        if not (repo == "fmt" and phase == "ctest") and (repo, self.cores, phase, 1) not in self.inp.curve:
            sys.exit("cgroup tool model: no CPU-seconds inflation curve for project %s, %s, %d cores" % (repo, phase, self.cores))
        if kind == "rebuild":
            segs = self.core.rebuild_segments(_Alone(wall, cpu), repo, n, self.params["n_low"], self.params["head_frac"])
            return {"kind": kind, "repo": repo, "segs": segs, "share": n / self.cores}
        if wall < SHORT_TEST_S:
            return {"kind": kind, "repo": repo, "durs": [wall], "f": 1.0, "slots": jobs, "share": n / self.cores}
        if not p.get("ctest_log"):
            sys.exit("cgroup tool model: a test phase of %.1f s without its solo ctest log" % wall)
        raw = ctest_log(p["ctest_log"])
        s, f = fit_ctest(self.core, raw, jobs, self.cores, wall, cpu)
        return {"kind": kind, "repo": repo, "durs": [d * s for d in raw], "f": f, "slots": jobs, "share": n / self.cores}

    def start(self, tr, call):
        solo = call.get("phases_solo")
        if not solo:
            sys.exit("cgroup tool model: agent %d round %d call %d (%s) has no solo phases (--phases-solo)" % (tr.agent, tr.round, tr.seq, tr.tool))
        phases = [dict(self.prepare(p), idx=p.get("idx")) for p in solo if float(p["solo_s"]) > 0]
        if not phases:
            self.over.append(tr)
            return
        c = self.call_class(tr.agent, tr.t_start, phases)
        c.enter(self.inp, self.cores, tr.t_start, self.params)
        self.calls[tr.agent] = (c, tr)

    def __len__(self):
        return len(self.calls) + len(self.over)

    def _kappa(self, c, active):
        kind = c.kind()
        if kind == "serial":
            return 1.0
        repo = c.phases[c.pi]["repo"]
        if repo == "fmt" and kind == "ctest":        # fmt 的 ctest 階段很短（只有 0.1–0.2 CPU·秒），curve.tsv 的 CPU 欄位解析度不夠算膨脹倍數，所以 kappa＝1、不用曲線
            return 1.0
        k = max(1.0, sum(x.phases[x.pi]["share"] for x in active if x.kind() == kind))
        return self.core.interp_log2(self.inp.kappa_table(repo, self.cores, kind), k)

    def _rates(self):
        active = [c for c, _ in self.calls.values()]
        alloc = self.core.waterfill([c.demand() for c in active], self.cores)
        kappa = [self._kappa(c, active) for c in active]
        return zip(active, alloc, kappa)

    def next_event(self, t):
        if self.over:
            return t
        dt = float("inf")
        for c, a, k in self._rates():
            if a <= 0:
                continue
            if c.kind() == "rebuild":
                dt = min(dt, c.segs[c.si][1] * k / a)
            else:
                n = c.f * len(c.running)
                for w in c.running:
                    dt = min(dt, w * k * n / a)
        if dt == float("inf"):
            sys.exit("cgroup tool model: no call can progress at t=%.3f" % t)
        return t + max(dt, 0.0)

    def advance(self, t0, t1):
        if not self.calls:
            return
        dt = t1 - t0
        rates = list(self._rates())
        if dt > 0:
            self.use.append((t0, t1, sum(a for _, a, _ in rates), sum(c.kind() == "rebuild" for c, _, _ in rates), sum(c.kind() == "ctest" for c, _, _ in rates)))
        for c, a, k in rates:
            c.cpu[c.pi] += a * dt
            if a <= 0:
                continue
            if c.kind() == "rebuild":
                c.segs[c.si][1] -= a * dt / k
            else:
                n = c.f * len(c.running)
                c.running = [w - dt * a / (n * k) for w in c.running]
        for agent, (c, tr) in list(self.calls.items()):
            if c.kind() == "rebuild":
                while c.si < len(c.segs) and c.segs[c.si][1] <= EPS:
                    c.si += 1
                ended = c.si >= len(c.segs)
            else:
                c.running = [w for w in c.running if w > EPS]
                c._fill()
                ended = not c.running and not c.queue
            if ended:
                c.t_end[c.pi] = t1
                self.phase_log.append((tr.agent, tr.round, tr.seq, c.phases[c.pi]["idx"], c.kind(), c.t_begin[c.pi], t1, c.cpu[c.pi]))
                c.enter(self.inp, self.cores, t1, self.params)
                if c.done:
                    del self.calls[agent]
                    self.over.append(tr)

    def finished(self):
        out, self.over = sorted(self.over, key=lambda tr: tr.agent), []
        return out

    def check(self):
        pass


class _Run:
    """核對用的最小 TaskRun。"""

    def __init__(self, agent, t_start):
        self.agent, self.t_start, self.round, self.seq, self.tool = agent, t_start, 0, 0, "check"


def stepwise_ends(core, cores, specs):
    """用一步一步的介面跑 specs [(t_start, phases_solo)]，回傳各呼叫的結束時刻。"""
    model = CgroupModel(core, cores)
    pending = sorted(range(len(specs)), key=lambda i: specs[i][0])
    t, ends = 0.0, {}
    while pending or len(model):
        while pending and specs[pending[0]][0] <= t + EPS:
            i = pending.pop(0)
            model.start(_Run(i, t), {"phases_solo": specs[i][1]})
        if not len(model):
            t = specs[pending[0]][0]
            continue
        tn = model.next_event(t)
        if pending:
            tn = min(tn, specs[pending[0]][0])
        model.advance(t, tn)
        t = tn
        for tr in model.finished():
            ends[tr.agent] = t
    return ends


def main():
    core = load_core(sys.argv[1])
    inp = core.Inputs(ctest_mode=core.PRIMARY["ctest_mode"])

    def as_solo(ph, cores):
        repo, phase = ph["repo"], "rebuild" if ph["kind"] == "rebuild" else "ctest"
        wall, cpu = inp.curve[(repo, cores, phase, 1)]
        return {"kind": phase, "repo": repo, "jobs": cores, "solo_s": wall, "cpu_s": cpu,
                "ctest_log": core.T202 + "repo/%s-%d-parallel-ctest.log" % (repo, cores) if phase == "ctest" and repo != "fmt" else ""}

    worst, n = 0.0, 0
    for cores in (8, 15):
        for case, specs in core.heldout_specs(cores).items():
            whole = core.run_case(core.Inputs(ctest_mode=core.PRIMARY["ctest_mode"]), cores, specs,
                                  {"n_low": core.PRIMARY["n_low"], "head_frac": core.PRIMARY["head_frac"]}, core.PRIMARY["mode"])
            ends = stepwise_ends(core, cores, [(t0, [as_solo(p, cores) for p in phs]) for t0, phs in specs])
            for i, o in enumerate(whole):
                d = abs(ends[i] - (o["t_start"] + o["phases"][-1][2]))
                worst, n = max(worst, d), n + 1
    print("calls compared %d, largest end-time difference %.3g s" % (n, worst))
    sys.exit(0 if worst < 1e-6 else 1)


if __name__ == "__main__":
    main()
