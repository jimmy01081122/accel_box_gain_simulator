"""Interface logic that needs no terminal: grouping scenarios, options, result text, run history.

The simulator is reached only through boxsim_api (list_cells, run); see ui/api.py.
"""
import datetime
import json
import os

from .strings import S, option_help, option_label, tr, value_label, workload_text

ROW_KEYS = ("total_s", "prefill_s", "decode_s", "task_s")


# ----------------------------------------------------------------------------- scenarios

def group_cells(cells):
    """[{workload, agents, title, options}] -> ordered list of {workload, title, agents:[...], cells:{agents: cell}} (first appearance order)."""
    order = []
    by = {}
    for c in cells:
        if c.get("in_default_list", True) is False:      # comparison and variant cells are not offered
            continue
        w = c["workload"]
        if w not in by:
            by[w] = {"workload": w, "title": c.get("title") or w, "agents": [], "cells": {}}
            order.append(w)
        g = by[w]
        n = c["agents"]
        if n not in g["cells"]:
            g["agents"].append(n)
        g["cells"][n] = c
    for g in by.values():
        g["agents"].sort()
    return [by[w] for w in order]


def find_cell(cells, workload, agents):
    for c in cells:
        if c.get("in_default_list", True) is False:
            continue
        try:
            if c["workload"] == workload and int(c["agents"]) == int(agents):
                return c
        except (TypeError, ValueError):
            continue
    return None


def cell_arg(cell):
    """What is handed to the simulator's run(): the cell id when the simulator gives one, else the whole cell."""
    return cell.get("id") or cell


# ----------------------------------------------------------------------------- options

class Opt(object):
    """One adjustable option of a scenario. kind: 'choice' (one of `values`), 'file' (path or none)."""

    def __init__(self, name, kind, values, default, label=None, help=None):
        self.name = name
        self.kind = kind
        self.values = list(values)
        self.default = default
        self.label = label
        self.help = help

    def display_label(self, lang):
        return self.label or option_label(lang, self.name)

    def description(self, lang):
        """One sentence about the option: ours (in the interface language) for the known names, else the simulator's own help text."""
        return option_help(lang, self.name) or (self.help or "")


def normalize_options(raw):
    """Accept the shapes a simulator may give: {name: [values]}, {name: {values, default, type, label}}, or a list of such dicts with a name."""
    out = []
    if not raw:
        return out
    items = []
    if isinstance(raw, dict):
        for name, spec in raw.items():
            items.append((name, spec))
    else:
        for spec in raw:
            items.append((spec.get("name"), spec))
    for name, spec in items:
        kind = "choice"
        label = None
        default = None
        has_default = False
        help_text = None
        values = []
        if isinstance(spec, dict):
            kind = spec.get("type") or spec.get("kind") or "choice"
            label = spec.get("label")
            has_default = "default" in spec
            default = spec.get("default")
            help_text = spec.get("help")
            values = spec.get("values", spec.get("allowed", []))
            if values is None:
                values = []
        elif isinstance(spec, (list, tuple)):
            values = list(spec)
        else:
            values = [spec]
        if kind in ("path", "file", "filename"):
            kind = "file"
            values = []
        else:
            kind = "choice"
            if not has_default and values:
                default = values[0]
        out.append(Opt(name, kind, values, default, label, help_text))
    return out


def default_options(opts):
    return dict((o.name, o.default) for o in opts)


def value_text(lang, opt, value):
    """How a value is shown: on/off in the interface language, a file as its name, None as 'not used' (or 'default')."""
    if value is None or value == "":
        if opt.kind == "file":
            return tr(lang, "opt_file_none")
        return tr(lang, "opt_value_none") if (None in opt.values or not opt.values) else tr(lang, "opt_default")
    if value is True:
        return tr(lang, "opt_value_on")
    if value is False:
        return tr(lang, "opt_value_off")
    if opt.kind == "file":
        return os.path.basename(str(value)) or str(value)
    text = value_label(lang, opt.name, value)
    if text == str(value) and text.lower() in ("on", "off"):
        return tr(lang, "opt_value_" + text.lower())
    return text


def next_value(opt, current, step=1):
    """The next (step=1) or previous (step=-1) allowed value of a choice option; wraps around."""
    vals = opt.values
    if not vals:
        return current
    try:
        i = vals.index(current)
    except ValueError:
        i = -1 if step > 0 else 0
    return vals[(i + step) % len(vals)]


def parse_option_value(opt, text, lang="en"):
    """Turn typed text into an allowed value of a choice option (matches by text or by 1-based number); None when not allowed."""
    text = text.strip()
    for v in opt.values:
        if str(v).lower() == text.lower():
            return v
    for v in opt.values:                       # the text shown on the screen also works, in the interface language
        if text.lower() in (value_label("en", opt.name, v).lower(), value_text(lang, opt, v).lower()):
            return v
    if text.isascii() and text.isdigit() and 1 <= int(text) <= len(opt.values):
        return opt.values[int(text) - 1]
    return None


def check_options(lang, cell, options):
    """Error text for an option set that does not fit the scenario (unknown name, value not allowed, missing file), or None."""
    opts = dict((o.name, o) for o in normalize_options(cell.get("options")))
    for name, value in options.items():
        if name not in opts:
            return tr(lang, "err_unknown_option", name=name, allowed=", ".join(sorted(opts)) or "-")
        o = opts[name]
        if o.kind == "file":
            if value not in (None, "") and not os.path.isfile(str(value)):
                return tr(lang, "err_file_missing", path=value)
        elif o.values and value not in o.values:
            return tr(lang, "err_bad_option", name=name, value=value, allowed=", ".join(str(v) for v in o.values))
    return None


def options_summary(lang, cell, options):
    opts = dict((o.name, o) for o in normalize_options(cell.get("options"))) if cell else {}
    parts = []
    for name in sorted(options):
        o = opts.get(name) or Opt(name, "choice", [], None)
        parts.append("%s=%s" % (name, value_text(lang, o, options[name])))
    return " ".join(parts)


# ----------------------------------------------------------------------------- result text

def row_label(lang, name, label=None):
    """Localized name of a result row; a row the table does not know is shown with the simulator's own label (or its name)."""
    key = "row_" + str(name)
    if key in S["en"]:
        return tr(lang, key)
    return tr(lang, "rowx_generic", name=label or name)


def _num(x, nd=1):
    if x is None:
        return "-"
    try:
        return ("%." + str(nd) + "f") % float(x)
    except (TypeError, ValueError):
        return str(x)


def _is_num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x == x and x not in (float("inf"), float("-inf"))


SPLIT_FACTORS = (("config", "split_config"), ("release", "split_release"), ("cores", "split_cores"))


def split_lines(lang, split):
    """Lines for the optional split of the speedup. Known shape: a flat dict with <factor>_total and <factor>_tasks for the factors
    config, release and cores. Other shapes (a dict of numbers, a list of pairs or dicts, plain text) are shown as they come."""
    if not split:
        return []
    out = []
    if isinstance(split, dict):
        rest = dict(split)
        for fac, key in SPLIT_FACTORS:
            t, k = rest.get(fac + "_total"), rest.get(fac + "_tasks")
            if _is_num(t) and _is_num(k):
                out.append(tr(lang, "split_line", name=tr(lang, key), total=float(t), tasks=float(k)))
                del rest[fac + "_total"]
                del rest[fac + "_tasks"]
        for k, v in rest.items():
            out.append("%s: %s" % (k, _num(v, 3) if _is_num(v) else v))
    elif isinstance(split, (list, tuple)):
        for item in split:
            if isinstance(item, dict):
                name = item.get("name") or item.get("part") or ""
                val = item.get("value", item.get("speedup", item.get("x")))
                rest = ", ".join("%s=%s" % (k, _num(v, 3) if _is_num(v) else v)
                                 for k, v in item.items() if k not in ("name", "part", "value", "speedup", "x"))
                out.append(("%s: %s" % (name, _num(val, 3) if _is_num(val) else val)) + (" (%s)" % rest if rest else ""))
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                out.append("%s: %s" % (item[0], _num(item[1], 3) if _is_num(item[1]) else item[1]))
            else:
                out.append(str(item))
    else:
        out.append(str(split))
    return out


def _paths(value):
    """The simulator gives a path, a list of paths or a dict name -> path; -> [(name or None, path)]."""
    if not value:
        return []
    if isinstance(value, dict):
        return [(k, str(p)) for k, p in value.items() if p]
    if isinstance(value, (list, tuple)):
        return [(None, str(p)) for p in value if p]
    return [(None, str(value))]


def file_lines(lang, files, width, run_dir=None):
    """Output file paths as wrapped lines: summaries, timeline tables (grouped by folder when many), charts by name.
    Paths below `run_dir` are shown relative to it (the folder itself is shown once above them)."""
    from .textutil import wrap_block
    out = []
    base = os.path.abspath(run_dir) + os.sep if run_dir else None

    def rel(p):
        return p[len(base):] if base and p.startswith(base) else p

    def add(text):
        out.extend(wrap_block(text, width, indent="      "))
    for key, label in (("summary", "file_summary"), ("timelines", "file_timelines"), ("svg", "file_svg")):
        items = _paths(files.get(key))
        if not items:
            continue
        if key == "timelines" and len(items) > 3:          # many tables: one line per folder, with the file names after it
            add("  %s:" % tr(lang, label))
            folders = []
            for _, p in items:
                if os.path.dirname(p) not in folders:
                    folders.append(os.path.dirname(p))
            for f in folders:
                names = "  ".join(os.path.basename(p) for _, p in items if os.path.dirname(p) == f)
                add("    %s%s  %s" % (rel(f), os.sep, names))
            continue
        add("  %s:" % tr(lang, label))
        for name, p in items:
            if name is not None:
                nk = "file_svg_" + str(name)
                nm = tr(lang, nk) if nk in S["en"] else str(name)
                add("    %s: %s" % (nm, rel(p)))
            else:
                add("    %s" % rel(p))
    for key in files:
        if key not in ("summary", "timelines", "svg"):
            for _, p in _paths(files.get(key)):
                add("  %s: %s" % (key, rel(p)))
    return out


def result_lines(lang, workload, agents, result, width, wall_s=None, opts_text="", run_dir=None):
    """Result screen content as [(style, text)]; styles: title, note, head, row, dim, warn, normal."""
    from .textutil import display_width, fit, wrap_block
    L = []
    L.append(("title", tr(lang, "result_title", workload=workload, n=agents)))
    L.append(("note", ""))
    for t in wrap_block(tr(lang, "result_estimate_note"), width):
        L.append(("note", t))
    if opts_text:
        L.extend(("normal", t) for t in wrap_block(tr(lang, "result_opts", opts=opts_text), width, indent="  "))
    L.append(("normal", ""))
    rows = [r for r in (result.get("rows") or []) if isinstance(r, dict)]
    L.append(("head", tr(lang, "result_table_head")))
    names = [row_label(lang, r.get("name"), r.get("label")) for r in rows]
    cols = [tr(lang, k) for k in ("col_total", "col_prefill", "col_decode", "col_task")]
    w0 = max([display_width(tr(lang, "col_name"))] + [display_width(n) for n in names]) + 1
    cw = max(9, max(display_width(c) for c in cols) + 1)
    if w0 + 4 * cw <= width:
        head = fit(tr(lang, "col_name"), w0, pad=True) + "".join(" " * (cw - display_width(c)) + c for c in cols)
        L.append(("head", head))
        for r, n in zip(rows, names):
            line = fit(n, w0, pad=True) + "".join(" " * (cw - len(_num(r.get(k)))) + _num(r.get(k)) for k in ROW_KEYS)
            L.append(("row", line))
    else:                                          # narrow window: one block per row
        for r, n in zip(rows, names):
            L.append(("row", n))
            for k, ck in zip(ROW_KEYS, ("col_total", "col_prefill", "col_decode", "col_task")):
                L.append(("row", "  %s: %s" % (tr(lang, ck), _num(r.get(k)))))
    L.extend(("dim", t) for t in wrap_block(tr(lang, "result_parts_note"), width))
    L.append(("normal", ""))
    v = result.get("validation_error_pct")
    if _is_num(v):
        L.extend(("normal", t) for t in wrap_block(tr(lang, "result_validation", pct=float(v)), width))
    else:
        L.extend(("normal", t) for t in wrap_block(tr(lang, "result_validation_na"), width))
    order = (result.get("validation") or {}).get("order_recorded") if isinstance(result.get("validation"), dict) else None
    if isinstance(order, dict) and all(_is_num(order.get(k)) for k in ("total", "prefill", "decode", "tasks")):
        L.extend(("normal", t) for t in wrap_block(tr(lang, "result_validation_order", **dict((k, float(order[k])) for k in ("total", "prefill", "decode", "tasks"))), width, indent="  "))
    if _is_num(result.get("speedup_total")):
        L.append(("normal", tr(lang, "result_speedup_total", x=float(result["speedup_total"]))))
    if _is_num(result.get("speedup_tasks")):
        L.append(("normal", tr(lang, "result_speedup_tasks", x=float(result["speedup_tasks"]))))
    if not _is_num(result.get("speedup_total")) and not _is_num(result.get("speedup_tasks")):
        L.extend(("normal", t) for t in wrap_block(tr(lang, "result_speedup_na"), width))
    sl = split_lines(lang, result.get("split"))
    if sl:
        L.append(("normal", ""))
        L.append(("head", tr(lang, "result_split")))
        for t in sl:
            L.extend(("normal", "  " + x) for x in wrap_block(t, width - 2, indent="    "))
    files = result.get("files") if isinstance(result.get("files"), dict) else {}
    if files:
        L.append(("normal", ""))
        L.append(("head", tr(lang, "result_files")))
        if run_dir:
            L.extend(("normal", x) for x in wrap_block("  " + tr(lang, "result_run_dir", dir=os.path.abspath(run_dir)), width, indent="      "))
        L.extend(("normal", x) for x in file_lines(lang, files, width, run_dir))
    notes = [str(n) for n in (result.get("notes") or []) if n]
    if notes:
        L.append(("normal", ""))
        L.append(("head", tr(lang, "result_notes")))
        for n in notes:
            L.extend(("normal", "  " + x) for x in wrap_block("- " + n, width - 2, indent="  "))
    secs = result.get("seconds")
    if not _is_num(secs):
        secs = wall_s
    if _is_num(secs):
        L.append(("normal", ""))
        L.append(("dim", tr(lang, "result_seconds", sec=float(secs))))
    out = []
    for st, t in L:                      # every line fits the width: a longer one is wrapped (continuation lines indented)
        if display_width(t) <= width:
            out.append((st, t))
        else:
            out.extend((st, x) for x in wrap_block(t, width, indent="  "))
    return out


def validate_result(result):
    """None when the dict has the shape of the contract, else a text saying what is wrong (English, for the log of a developer)."""
    if not isinstance(result, dict):
        return "result is not a dict"
    if "ok" not in result:
        return "no 'ok' key"
    if result.get("ok"):
        rows = result.get("rows")
        if not isinstance(rows, list) or not rows:
            return "'rows' is missing or empty"
        for r in rows:
            if not isinstance(r, dict) or "name" not in r:
                return "a row is not a dict with a name: %r" % (r,)
    return None


# ----------------------------------------------------------------------------- history

def entry_ok(entry):
    """True for a stored run whose fields have the types the screens rely on (a hand-edited or foreign line is skipped)."""
    if not isinstance(entry, dict):
        return False
    if not isinstance(entry.get("workload"), str) or isinstance(entry.get("agents"), bool) or not isinstance(entry.get("agents"), int):
        return False
    if not isinstance(entry.get("options", {}), dict) or not isinstance(entry.get("when", ""), str):
        return False
    if entry.get("wall_s") is not None and not _is_num(entry.get("wall_s")):
        return False
    res = entry.get("result")
    if not isinstance(res, dict) or validate_result(res) is not None:
        return False
    if not all(isinstance(r, dict) for r in res.get("rows") or []):
        return False
    for k in ("files", "validation"):
        if res.get(k) is not None and not isinstance(res.get(k), dict):
            return False
    if res.get("validation_error_pct") is not None and not _is_num(res.get("validation_error_pct")):
        return False
    return True


class History(object):
    """Recent runs, one JSON line each in <out_dir>/history.jsonl (the file is plain text; deleting it clears the list)."""

    def __init__(self, out_dir):
        self.out_dir = out_dir
        self.path = os.path.join(out_dir, "history.jsonl")

    def add(self, workload, agents, options, result, run_dir, wall_s):
        os.makedirs(self.out_dir, exist_ok=True)
        entry = {"when": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "workload": workload, "agents": agents,
                 "options": options, "run_dir": run_dir, "wall_s": wall_s, "result": result}
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        return entry

    def recent(self, n=10):
        """The last n runs, newest first. A damaged line (cut in the middle, not an object) is skipped; an unreadable file gives no runs."""
        if not os.path.isfile(self.path):
            return []
        out = []
        try:
            with open(self.path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if entry_ok(entry):
                        out.append(entry)
        except OSError:
            return []
        return list(reversed(out[-n:]))


def entry_cell(cells, entry):
    """The scenario a stored run belongs to (None when the simulator no longer lists it)."""
    return find_cell(cells, entry.get("workload"), entry.get("agents")) if cells else None


def changed_options_text(lang, cells, entry):
    """The options of a stored run that differ from the scenario's defaults, as text ('(default)' when none differ)."""
    cell = entry_cell(cells, entry)
    opts = normalize_options(cell.get("options")) if cell else []
    defaults = default_options(opts)
    by = dict((o.name, o) for o in opts)
    parts = []
    for k, v in sorted((entry.get("options") or {}).items()):
        if cell and k in defaults and defaults[k] == v:
            continue
        if not cell and v in (None, ""):
            continue
        parts.append("%s=%s" % (k, value_text(lang, by.get(k) or Opt(k, "choice", [], None), v)))
    return ", ".join(parts) if parts else tr(lang, "opt_default")


def recent_label(lang, cells, entry):
    """One line of the recent-runs list: time, scenario, and the options that differ from the scenario's defaults."""
    return tr(lang, "recent_line", when=entry.get("when", ""), workload=entry.get("workload", ""), n=entry.get("agents", ""),
              opts=changed_options_text(lang, cells, entry))


def compare_line(lang, entry, cells=None):
    """One line per run for the comparison list: scenario, changed options, total times of the rows, validation error, speedup."""
    res = entry.get("result") or {}
    by = {}
    for r in res.get("rows") or []:
        by[r.get("name")] = r.get("total_s")
    na = tr(lang, "compare_na")
    err = res.get("validation_error_pct")
    sp = res.get("speedup_total")
    head = tr(lang, "compare_head", when=entry.get("when", ""), workload=entry.get("workload", ""), n=entry.get("agents", ""),
              opts="[%s]" % changed_options_text(lang, cells, entry))
    cols = tr(lang, "compare_cols", m=_num(by.get("measured")) if "measured" in by else na,
              s8=_num(by.get("sim8")) if "sim8" in by else na, s15=_num(by.get("sim15")) if "sim15" in by else na,
              err=("%+.2f%%" % float(err)) if err is not None else na, sp=("%.3fx" % float(sp)) if sp is not None else na)
    return head + cols


def make_run_dir(out_dir, workload, agents):
    """Create (and return) a new folder for one run: <out_dir>/<date>_<time>_<workload>_<agents>, with _2, _3 ... when it exists.
    Raises OSError when the folder cannot be created."""
    out_dir = os.path.abspath(out_dir)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    base = os.path.join(out_dir, "%s_%s_%s" % (stamp, str(workload).replace(os.sep, "_"), agents))
    path = base
    n = 1
    while True:
        try:
            os.makedirs(path)
            return path
        except FileExistsError:
            n += 1
            path = "%s_%d" % (base, n)


def describe_workload(lang, group):
    return workload_text(lang, group["workload"], group.get("title") or "")
