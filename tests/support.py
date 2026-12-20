"""Shared helpers for the tests: the simulator module to test against, a recording wrapper around it, a scripted run of the interface.

The tests use the real simulator module (boxsim_api.py) and its stored tables. Where it is looked for:
  1. the folder named by BOXSIM_TEST_API_ROOT, else
  2. the folder of boxsim.py (the layout of the published repository).
When neither has a boxsim_api.py the tests that need it are skipped with a message that says so.

A run of one scenario takes seconds, so a RecordingApi answers a repeated identical run from memory (the first one is real).
"""
import atexit
import os
import re
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCREENS = os.path.join(HERE, "screens")

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from ui import api as api_mod          # noqa: E402
from ui import app as app_mod          # noqa: E402
from ui import model                   # noqa: E402
from ui import term_virtual            # noqa: E402


def _find_api_root():
    env = os.environ.get("BOXSIM_TEST_API_ROOT")
    if env:
        return env
    if os.path.isfile(os.path.join(ROOT, "boxsim_api.py")):
        return ROOT
    return None


API_ROOT = _find_api_root()

# one scratch folder for the whole test process, removed at exit
SESSION = tempfile.mkdtemp(prefix="boxsim_tests_")
atexit.register(shutil.rmtree, SESSION, True)

FAST = ("omp8comp-loop", 4)       # a scenario that takes a few seconds and has every kind of option and a split


def tmpdir(prefix="t"):
    return tempfile.mkdtemp(prefix=prefix + "_", dir=SESSION)


def need_api():
    if not API_ROOT:
        raise unittest.SkipTest("no boxsim_api.py: put it next to boxsim.py or set BOXSIM_TEST_API_ROOT")


class RecordingApi(api_mod.Api):
    """The real simulator behind ui.api.Api; remembers what reaches run() and answers an identical repeated run from memory."""

    def __init__(self, module, **kw):
        api_mod.Api.__init__(self, module, **kw)
        self.calls = []          # [(cell id, options dict)] of every call of run()
        self.real_runs = 0
        self._memo = {}

    def run(self, cell, options, out_dir):
        cid = model.cell_arg(cell)
        cid = cid if isinstance(cid, str) else "%s/%s" % (cell["workload"], cell["agents"])
        self.calls.append((cid, dict(options)))
        key = (cid, tuple(sorted((k, repr(v)) for k, v in options.items())))
        if key in self._memo:
            return self._memo[key]
        res = api_mod.Api.run(self, cell, options, out_dir)
        self.real_runs += 1
        if res.get("ok"):
            self._memo[key] = res
        return res


class DryApi(object):
    """Records what reaches run() and answers with a real result taken from a real earlier run (nothing is simulated again).
    For tests of what the interface hands to the simulator, where the numbers do not matter."""

    def __init__(self, real, result):
        self.real = real
        self.result = result
        self.calls = []
        self.lang = "en"

    def cells(self):
        return self.real.cells()

    def run(self, cell, options, out_dir):
        cid = model.cell_arg(cell)
        self.calls.append((cid if isinstance(cid, str) else "%s/%s" % (cell["workload"], cell["agents"]), dict(options)))
        return self.result


_shared = {}


def load_api(fresh=False):
    """The real simulator wrapped in a RecordingApi (one shared instance, so repeated runs are answered from memory)."""
    need_api()
    if fresh:
        return RecordingApi(api_mod.load(API_ROOT).module)
    if "api" not in _shared:
        _shared["api"] = RecordingApi(api_mod.load(API_ROOT).module)
    return _shared["api"]


def cell(api, workload, agents):
    c = model.find_cell(api.cells(), workload, agents)
    assert c is not None, (workload, agents)
    return c


def select_keys(api, workload, agents):
    """Keys that go from the main menu to the options screen of one scenario."""
    groups = model.group_cells(api.cells())
    gi = [g["workload"] for g in groups].index(workload)
    ai = groups[gi]["agents"].index(agents)
    return ["1", str(gi + 1), str(ai + 1)]


RUN_KEYS = ["END", "UP", "ENTER"]          # on the options screen: the last item is Back, the one before it is Run


def sanitize(text, *paths):
    """Make a screen text the same on every machine and run: a path cut at a slash is joined again, the scratch folder becomes '.',
    time stamps and the duration of the run become fixed words. The number of lines is kept (blank lines are added before the last one)."""
    n_lines = len(text.split("\n"))
    text = re.sub(r"((?:Run folder: |\u57f7\u884c\u8cc7\u6599\u593e\uff1a)\S*/)\n {2,}(?=[\w.])", r"\1", text)      # only the run folder line is joined again
    for p in paths + (SESSION,):
        if p:
            text = text.replace(p, ".")
    text = re.sub(r"\d{8}_\d{6}", "YYYYMMDD_HHMMSS", text)
    text = re.sub(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", "YYYY-MM-DD HH:MM:SS", text)
    text = re.sub(r"(took|\u82b1\u4e86) \d+\.\d", r"\1 N.N", text)
    lines = text.split("\n")
    while len(lines) < n_lines:
        lines.insert(len(lines) - 2, "")
    return "\n".join(lines)


def masked(text):
    """The text with every decimal number replaced, so that a golden comparison checks the screen layout and wording,
    not the numbers the simulator happens to give."""
    return re.sub(r"\d+\.\d+", "N", text)


UPDATE = os.environ.get("BOXSIM_UPDATE_SCREENS") == "1"


def check_saved_screen(path, text):
    """Compare a screen text with the committed one (numbers masked); write it when it is new or BOXSIM_UPDATE_SCREENS=1.
    Returns None when equal, else a description of the difference."""
    if UPDATE or not os.path.isfile(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return None
    old = open(path, encoding="utf-8").read()
    if masked(old) == masked(text):
        return None
    import difflib
    diff = "\n".join(list(difflib.unified_diff(masked(old).split("\n"), masked(text).split("\n"), "saved", "now", lineterm=""))[:12])
    return "%s differs from what the program draws now (run with BOXSIM_UPDATE_SCREENS=1 to update):\n%s" % (os.path.basename(path), diff)


# keys and answers by option NAME, so that a reordering of the simulator's options does not break a test

def option_names(api, workload=None, agents=None):
    c = cell(api, workload or FAST[0], agents or FAST[1])
    return [o.name for o in model.normalize_options(c["options"])]


def down_to(api, name, workload=None, agents=None):
    return ["DOWN"] * option_names(api, workload, agents).index(name)


def cycle_keys(api, name, target, workload=None, agents=None):
    """Right/Left presses that take the option `name` from its default value to `target` (the shortest way; ties go right)."""
    c = cell(api, workload or FAST[0], agents or FAST[1])
    o = [x for x in model.normalize_options(c["options"]) if x.name == name][0]
    i, j, n = o.values.index(o.default), o.values.index(target), len(o.values)
    right = (j - i) % n
    left = (i - j) % n
    return ["RIGHT"] * right if right <= left else ["LEFT"] * left


def plain_answers(api, overrides=None, workload=None, agents=None):
    """The answers to the step-by-step option questions of a scenario: an Enter for every option, the given text for those named."""
    overrides = overrides or {}
    return [overrides.get(n, "") for n in option_names(api, workload, agents)]


def run_script(keys, lang="en", height=24, width=80, out_dir=None, snap_prefix=None, api=None, can_zh=True):
    """Run the full-screen App against a scripted terminal; returns (term, app, ended_early).
    With snap_prefix the SNAP: screens are also saved to tests/screens/<prefix>_<name>.txt."""
    api = api or load_api()
    out_dir = out_dir or tmpdir("out")
    holder = {}
    term = term_virtual.VirtualTerminal(keys, height, width, busy=lambda: holder["app"].busy())
    app = app_mod.App(api, lang, out_dir, term, can_zh=can_zh)
    holder["app"] = app
    ended = False
    try:
        app.loop()
    except app_mod.EndOfInput:
        ended = True
    term.screen_diffs = []
    if snap_prefix:
        for name, body in term.snaps:
            diff = check_saved_screen(os.path.join(SCREENS, "%s_%s.txt" % (snap_prefix, name)), sanitize(body, out_dir))
            if diff:
                term.screen_diffs.append(diff)
    return term, app, ended


def real_result(api=None):
    """A real result of the FAST scenario with its default options (run once, then remembered)."""
    api = api or load_api()
    c = cell(api, *FAST)
    return api.run(c, model.default_options(model.normalize_options(c["options"])), tmpdir("real"))
