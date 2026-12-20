"""Step-by-step question and answer mode for terminals without curses (Windows native Python) or with --plain.

All input and output goes through two functions (default input and print) so the tests can script it.
"""
import os
import shutil
import time

from . import model
from .strings import tr, workload_text


class Quit(Exception):
    pass


class Plain(object):
    def __init__(self, api, lang, out_dir, inp=input, out=print, history=None, can_zh=True):
        self.api = api
        self.can_zh = can_zh
        self.set_lang(lang)
        self.out_dir = out_dir
        self.inp = inp
        self._out = out
        self.history = history or model.History(out_dir)

    # ---------------------------------------------------------------- low level
    def set_lang(self, lang):
        self.lang = lang
        try:
            self.api.lang = lang
        except AttributeError:
            pass

    def out(self, text=""):
        """Print one text, folded to the terminal width (continuation lines indented)."""
        from .textutil import display_width, wrap_block
        text = str(text)
        if display_width(text) <= self.width():
            self._out(text)
        else:
            for line in wrap_block(text, self.width(), indent="      "):
                self._out(line)

    def width(self):
        try:
            return max(40, min(100, shutil.get_terminal_size((80, 24)).columns - 1))
        except Exception:
            return 79

    def ask(self, prompt):
        try:
            return self.inp(prompt).strip()
        except EOFError:
            raise Quit()

    def help(self):
        from .textutil import wrap_block
        for line in wrap_block(tr(self.lang, "help_body"), self.width()):
            self.out(line)

    def choose(self, title, labels, back=False):
        """Numbered list; returns the 0-based index, or None for q when back is true (q without back quits the program)."""
        self.out("")
        self.out(title)
        for i, lab in enumerate(labels):
            self.out("  %d. %s" % (i + 1, lab))
        while True:
            txt = self.ask(tr(self.lang, "plain_pick_back" if back else "plain_pick"))
            if txt.lower() == "q":
                if back:
                    return None
                raise Quit()
            if txt == "?":
                self.help()
                continue
            if txt.isascii() and txt.isdigit() and 1 <= int(txt) <= len(labels):
                return int(txt) - 1
            self.out(tr(self.lang, "plain_bad"))

    # ---------------------------------------------------------------- flow
    def main(self):
        self.out(tr(self.lang, "app_title"))
        self.out(tr(self.lang, "plain_intro"))
        try:
            while True:
                i = self.choose(tr(self.lang, "app_sub"), [tr(self.lang, k) for k in ("menu_run", "menu_recent", "menu_help", "menu_lang", "menu_quit")])
                if i == 0:
                    self.run_flow()
                elif i == 1:
                    self.recent()
                elif i == 2:
                    self.help()
                elif i == 3:
                    if self.lang == "zh":
                        self.set_lang("en")
                    elif self.can_zh:
                        self.set_lang("zh")
                    else:
                        self.out(tr(self.lang, "warn_lang_utf8"))
                else:
                    return 0
        except (Quit, KeyboardInterrupt):
            return 0

    def run_flow(self):
        groups = model.group_cells(self.api.cells())
        labels = []
        for g in groups:
            desc = workload_text(self.lang, g["workload"], g["title"])
            labels.append("%s  (%s)  %s" % (g["workload"], tr(self.lang, "agents_avail", agents=" ".join(str(a) for a in g["agents"])), desc))
        gi = self.choose(tr(self.lang, "pick_workload"), labels, back=True)
        if gi is None:
            return
        g = groups[gi]
        ai = self.choose(tr(self.lang, "pick_agents", workload=g["workload"]), [tr(self.lang, "agents_item", n=n) for n in g["agents"]], back=True)
        if ai is None:
            return
        cell = g["cells"][g["agents"][ai]]
        opts = model.normalize_options(cell.get("options"))
        values = model.default_options(opts)
        if opts:
            self.out("")
            self.out(tr(self.lang, "pick_options", workload=cell["workload"], n=cell["agents"]))
        for o in opts:
            if not self.ask_option(o, values):
                return
        while True:
            txt = self.ask(tr(self.lang, "plain_run_ask"))
            if txt.lower() == "q":
                return
            if txt == "?":
                self.help()
            elif txt == "":
                break
            else:
                self.out(tr(self.lang, "plain_bad"))
        self.execute(cell, values)

    def ask_option(self, o, values):
        """Ask for one option; returns False when the user typed q (the whole run is cancelled)."""
        cur = model.value_text(self.lang, o, values.get(o.name))
        desc = o.description(self.lang)
        if desc:
            from .textutil import wrap_block
            for line in wrap_block(desc, self.width(), indent="    "):
                self.out("  " + line)
        if o.kind == "file":
            while True:
                txt = self.ask("%s [%s] %s " % (o.display_label(self.lang), cur, tr(self.lang, "opt_file_prompt", cur=cur)))
                if not txt:
                    return True
                if txt.lower() == "q":
                    return False
                if txt == "?":
                    self.help()
                    continue
                if os.path.isfile(txt):
                    values[o.name] = os.path.abspath(txt)
                    return True
                self.out(tr(self.lang, "opt_file_missing", path=txt))
        allowed = ", ".join("%d=%s" % (i + 1, model.value_text(self.lang, o, v)) for i, v in enumerate(o.values))
        while True:
            txt = self.ask(tr(self.lang, "plain_option_keep", label=o.display_label(self.lang), cur=cur, allowed=allowed))
            if not txt:
                return True
            if txt.lower() == "q":
                return False
            if txt == "?":
                self.help()
                continue
            v = model.parse_option_value(o, txt, self.lang)
            if v is None:
                self.out(tr(self.lang, "plain_bad"))
                continue
            values[o.name] = v
            return True

    def execute(self, cell, options):
        try:
            run_dir = model.make_run_dir(self.out_dir, cell["workload"], cell["agents"])
        except OSError as e:
            self.out(tr(self.lang, "err_run_dir", detail=e))
            return
        self.out(tr(self.lang, "plain_running"))
        self.out(tr(self.lang, "running_wait"))
        t = time.time()
        res = self.api.run(cell, options, run_dir)
        wall = time.time() - t
        self.out(tr(self.lang, "plain_done"))
        self.show_result(cell["workload"], cell["agents"], res, wall, run_dir, model.options_summary(self.lang, cell, options))
        if res.get("ok"):
            try:
                self.history.add(cell["workload"], cell["agents"], options, res, run_dir, wall)
                self.out(tr(self.lang, "result_saved"))
            except OSError as e:
                self.out(tr(self.lang, "warn_history", detail=e))

    def show_result(self, workload, agents, res, wall, run_dir=None, opts_text=""):
        from .textutil import wrap_block
        self.out("")
        if not res.get("ok"):
            self.out(tr(self.lang, "run_failed"))
            for t in wrap_block(tr(self.lang, "run_failed_detail", error=res.get("error") or "?"), self.width()):
                self.out(t)
            return
        for _, t in model.result_lines(self.lang, workload, agents, res, self.width(), wall, opts_text, run_dir):
            self.out(t)

    def recent(self):
        es = self.history.recent(10)
        if not es:
            self.out("")
            self.out(tr(self.lang, "recent_empty"))
            return
        labels = [tr(self.lang, "recent_compare", k=len(es))]
        for e in es:
            labels.append(model.recent_label(self.lang, self.api.cells(), e))
        i = self.choose(tr(self.lang, "recent_title"), labels, back=True)
        if i is None:
            return
        if i == 0:
            self.out(tr(self.lang, "result_estimate_note"))
            for e in es:
                self.out(model.compare_line(self.lang, e, self.api.cells()))
            return
        e = es[i - 1]
        self.show_result(e.get("workload", ""), e.get("agents", ""), e.get("result") or {}, e.get("wall_s"), e.get("run_dir"),
                         model.options_summary(self.lang, model.entry_cell(self.api.cells(), e), e.get("options") or {}))
