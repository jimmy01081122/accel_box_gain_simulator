#!/usr/bin/env python3
"""Accelerator box gain simulator: terminal interface.

  python3 boxsim.py                   interactive (full screen where curses exists, step-by-step questions otherwise)
  python3 boxsim.py list [--json]     the scenarios that can be run
  python3 boxsim.py run --workload W --agents N [--cores 8|15|both] [--ext-decode FILE] [--json]

Standard library only; no network. The simulator is reached only through boxsim_api.py (next to this file).
"""
import argparse
import locale
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from ui import api as api_mod          # noqa: E402
from ui import cli, plain, term_curses  # noqa: E402
from ui.strings import LANGS, detect_lang, tr  # noqa: E402


def parse_args(argv, lang):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--lang", choices=LANGS, help=tr(lang, "cli_h_lang"))
    common.add_argument("--out-dir", dest="out_dir", help=tr(lang, "cli_h_outdir"))
    ap = argparse.ArgumentParser(prog="boxsim.py", parents=[common], description=tr(lang, "cli_help_desc"))
    ap.add_argument("--plain", action="store_true", help=tr(lang, "cli_h_plain"))
    sub = ap.add_subparsers(dest="cmd")
    p_list, p_run = cli.add_commands(sub, lang)
    for p in (p_list, p_run):
        p.add_argument("--lang", choices=LANGS, default=argparse.SUPPRESS, help=tr(lang, "cli_h_lang"))
        p.add_argument("--out-dir", dest="out_dir", default=argparse.SUPPRESS, help=tr(lang, "cli_h_outdir"))
    return ap.parse_args(argv)


def utf8_ok():
    """True when both Python's output and the locale that curses draws with are UTF-8 (Chinese text needs both)."""
    enc = (getattr(sys.stdout, "encoding", None) or "").lower().replace("-", "").replace("_", "")
    try:
        code = locale.nl_langinfo(locale.CODESET).lower().replace("-", "").replace("_", "")
    except (AttributeError, ValueError):            # no nl_langinfo (native Windows): trust the output encoding
        code = enc
    return enc.startswith("utf8") and code.startswith("utf8")


def default_out_dir():
    """Where runs and the history go when --out-dir is not given: ./boxsim_runs in the folder the program is started from."""
    return os.path.join(os.getcwd(), "boxsim_runs")


def prescan_lang(argv):
    """The language named on the command line, found before the real parse so that the help text itself comes out in it."""
    for i, a in enumerate(argv):
        if a == "--lang" and i + 1 < len(argv) and argv[i + 1] in LANGS:
            return argv[i + 1]
        if a.startswith("--lang=") and a[7:] in LANGS:
            return a[7:]
    return None


def main(argv=None, api_root=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        pass
    can_zh = utf8_ok()
    wanted = prescan_lang(argv) or detect_lang()
    lang = "en" if (wanted == "zh" and not can_zh) else wanted
    args = parse_args(argv, lang)
    if args.lang and args.lang != wanted:                  # a --lang the pre-scan did not see (for example given after a sub-command)
        wanted = args.lang
        lang = "en" if (wanted == "zh" and not can_zh) else wanted
    if wanted == "zh" and lang == "en":
        sys.stderr.write(tr("en", "warn_utf8") + "\n")
    out_dir = os.path.abspath(getattr(args, "out_dir", None) or default_out_dir())
    interactive_mode = args.cmd is None
    sink = open(os.devnull, "w") if (interactive_mode and not args.plain) else None    # the simulator must not print into the screen
    try:
        api = api_mod.load(api_root or os.environ.get("BOXSIM_API_ROOT") or HERE, sink=sink)
        api.lang = lang
        if args.cmd == "list":
            return cli.cmd_list(api, lang, args)
        if args.cmd == "run":
            return cli.cmd_run(api, lang, args, out_dir)
        return interactive(api, lang, out_dir, args.plain, can_zh)
    except api_mod.ApiError as e:
        sys.stderr.write(tr(lang, e.key, detail=e.detail) + "\n")
        return 3


def interactive(api, lang, out_dir, force_plain, can_zh=True):
    from ui.app import App
    if not force_plain and term_curses.usable():
        try:
            return term_curses.run(lambda term: App(api, lang, out_dir, term, can_zh=can_zh))
        except term_curses.curses.error as e:
            sys.stderr.write(tr(lang, "err_curses", detail=e) + "\n")
    elif not force_plain and not (sys.stdin.isatty() and sys.stdout.isatty()):
        sys.stderr.write(tr(lang, "err_not_tty") + "\n")
        return 2
    api.sink = None                                     # the step-by-step mode prints to a plain terminal: stderr is fine
    return plain.Plain(api, lang, out_dir, can_zh=can_zh).main()


if __name__ == "__main__":
    sys.exit(main())
