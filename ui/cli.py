"""Non-interactive commands for scripts and tests: `list` and `run`."""
import json
import os
import sys
import time

from . import model
from .strings import tr
from .textutil import wrap_block

# command-line flag -> option name of the simulator (one place to change when the simulator renames an option)
FLAG_TO_OPTION = {
    "cores": "task_cores",
    "config15": "config15",
    "infer_table": "inference_table",
    "ext_decode": "ext_decode_table",
}


def add_commands(sub, lang):
    p = sub.add_parser("list", help=tr(lang, "cli_h_list"))
    p.add_argument("--json", action="store_true", help=tr(lang, "cli_h_json"))
    r = sub.add_parser("run", help=tr(lang, "cli_h_run"))
    r.add_argument("--workload", required=True, help=tr(lang, "cli_h_workload"))
    r.add_argument("--agents", required=True, type=int, help=tr(lang, "cli_h_agents"))
    r.add_argument("--cores", help=tr(lang, "cli_h_cores"))
    r.add_argument("--config15", help=tr(lang, "cli_h_config15"))
    r.add_argument("--infer-table", dest="infer_table", help=tr(lang, "cli_h_infer"))
    r.add_argument("--ext-decode", dest="ext_decode", metavar="FILE", help=tr(lang, "cli_h_ext"))
    r.add_argument("--opt", action="append", default=[], metavar="NAME=VALUE", help=tr(lang, "cli_h_opt"))
    r.add_argument("--json", action="store_true", help=tr(lang, "cli_h_json"))
    return p, r


def _coerce(opt, text):
    """Typed text -> the allowed value of a choice option that prints the same (so '8' matches 8, 'on' matches True)."""
    if opt is None or opt.kind == "file":
        return text
    for v in opt.values:
        if str(v).lower() == text.lower():
            return v
    if text.lower() in ("on", "true", "yes") and True in opt.values:
        return True
    if text.lower() in ("off", "false", "no") and False in opt.values:
        return False
    return text


def cmd_list(api, lang, args, out=None):
    out = out or sys.stdout
    cells = api.cells()
    if args.json:
        out.write(json.dumps(cells, ensure_ascii=False, indent=1, default=str) + "\n")
        return 0
    out.write(tr(lang, "cli_list_head") + "\n")
    for g in model.group_cells(cells):
        out.write("%s  %s\n" % (g["workload"], tr(lang, "agents_avail", agents=" ".join(str(a) for a in g["agents"]))))
        c0 = g["cells"][g["agents"][0]]
        opts = model.normalize_options(c0.get("options"))
        if opts:
            out.write("  %s\n" % tr(lang, "cli_list_opts"))
        for o in opts:
            vals = "|".join(model.value_text("en", o, v) if v is None else str(v) for v in o.values) if o.kind == "choice" else "<file>"
            out.write("    %s = %s\n" % (o.name, vals))
    return 0


def build_options(lang, cell, args):
    """Options of a `run`: defaults of the scenario, then the flags; returns (options, error_text)."""
    opts = model.normalize_options(cell.get("options"))
    byname = dict((o.name, o) for o in opts)
    values = model.default_options(opts)
    given = {}
    for flag, name in FLAG_TO_OPTION.items():
        v = getattr(args, flag, None)
        if v is not None:
            given[name] = v
    for item in args.opt:
        if "=" not in item:
            return None, tr(lang, "err_opt_format", item=item)
        k, v = item.split("=", 1)
        given[k] = v
    for name, text in given.items():
        if name not in byname:
            return None, tr(lang, "err_unknown_option", name=name, allowed=", ".join(sorted(byname)) or "-")
        o = byname[name]
        if o.kind == "file":
            values[name] = None if text.lower() in ("", "none") else os.path.abspath(text)
        else:
            values[name] = _coerce(o, text)
    err = model.check_options(lang, cell, values)
    return (None, err) if err else (values, None)


def cmd_run(api, lang, args, out_dir, out=None, err=None):
    out = out or sys.stdout
    err = err or sys.stderr
    cell = model.find_cell(api.cells(), args.workload, args.agents)
    if cell is None:
        err.write(tr(lang, "err_unknown_cell", workload=args.workload, agents=args.agents) + "\n")
        return 2
    values, bad = build_options(lang, cell, args)
    if bad:
        err.write(bad + "\n")
        return 2
    try:
        run_dir = model.make_run_dir(out_dir, cell["workload"], cell["agents"])
    except OSError as e:
        err.write(tr(lang, "err_run_dir", detail=e) + "\n")
        return 1
    t = time.time()
    res = api.run(cell, values, run_dir)
    wall = time.time() - t
    if res.get("ok"):
        try:
            model.History(out_dir).add(cell["workload"], cell["agents"], values, res, run_dir, wall)
        except OSError as e:
            err.write(tr(lang, "warn_history", detail=e) + "\n")
    if args.json:
        out.write(json.dumps({"workload": cell["workload"], "agents": cell["agents"], "options": values, "run_dir": run_dir,
                              "wall_s": round(wall, 3), "result": res}, ensure_ascii=False, indent=1, default=str) + "\n")
        return 0 if res.get("ok") else 1
    if not res.get("ok"):
        err.write(tr(lang, "cli_exit_failed", error=res.get("error") or "?") + "\n")
        return 1
    out.write(tr(lang, "cli_run_header", workload=cell["workload"], n=cell["agents"]) + "\n")
    out.write(tr(lang, "cli_opts_line", opts=model.options_summary(lang, cell, values) or "-") + "\n")
    for _, t in model.result_lines(lang, cell["workload"], cell["agents"], res, 78, wall, run_dir=run_dir)[1:]:
        out.write(t + "\n")
    return 0
