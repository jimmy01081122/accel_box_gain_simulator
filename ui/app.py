"""The full-screen interface as a small state machine over screens.

The App never touches curses: it draws by handing a list of (style, text) rows to a terminal object and reads normalised keys
from it (see term_curses.py for the real terminal and term_virtual.py for the scripted one used by the tests).

Keys: 'UP' 'DOWN' 'LEFT' 'RIGHT' 'ENTER' 'ESC' 'BACKSPACE' 'PGUP' 'PGDN' 'HOME' 'END' 'RESIZE' 'TIMEOUT' 'INTERRUPT' (Ctrl-C)
'EOF' (the terminal is gone), or one printable character.
Styles: title head sel dim note hint normal row warn.
"""
import os
import threading
import time

from . import model
from .strings import tr, workload_text, S
from .textutil import fit, wrap_block, display_width

MIN_W = 60
MIN_H = 16


class EndOfInput(Exception):
    """A scripted terminal ran out of keys."""


class Item(object):
    def __init__(self, label, detail=None):
        self.label = label
        self.detail = detail or []   # plain text paragraphs under the label (wrapped when drawn)


# ----------------------------------------------------------------------------- screens

class Screen(object):
    hint_key = "hint_back"

    def title(self, app):
        return ""

    def body(self, app, w, h):
        """-> list of (style, text) body rows (at most as many as it likes; the App scrolls what the screen reports)."""
        return []

    def on_key(self, app, key):
        if key == "q":
            app.pop()


class MenuScreen(Screen):
    """A numbered list of items; digits jump to the item and select it."""
    jump_selects = True

    def __init__(self):
        self.sel = 0
        self.top = 0

    def intro(self, app, w):
        return []

    def items(self, app, w):
        return []

    def activate(self, app, i):
        pass

    def extra_key(self, app, key):
        return False

    def body(self, app, w, h):
        intro = self.intro(app, w)
        items = self.items(app, w)
        starts = []
        blocks = []
        for i, it in enumerate(items):
            blk = [("sel" if i == self.sel else "normal", fit("%2d. %s" % (i + 1, it.label), w, pad=(i == self.sel)))]
            for para in it.detail:
                for t in wrap_block(para, w - 5):
                    blk.append(("sel" if i == self.sel else "dim", fit("    " + t, w, pad=(i == self.sel))))
            blocks.append(blk)
        if blocks:                                  # the selected item has priority over the intro text: cut the intro (or the block) to fit
            sel_h = min(len(blocks[self.sel]), h)
            intro = intro[:max(0, h - sel_h)]
            blocks[self.sel] = blocks[self.sel][:max(1, h - len(intro))]
        rows = [("normal", fit(t, w)) for t in intro]
        # keep the selected block inside the window: drop whole blocks from the top while it does not fit
        room = h - len(rows)
        first = min(self.top, max(0, len(blocks) - 1))
        if self.sel < first:
            first = self.sel

        def used(a, b):
            return sum(len(x) for x in blocks[a:b + 1])
        while first < self.sel and used(first, self.sel) > room:
            first += 1
        self.top = first
        for blk in blocks[first:]:
            if len(rows) + len(blk) > h and rows:
                break
            rows.extend(blk)
        return rows

    def on_key(self, app, key):
        n = len(self.items(app, app.width))
        if self.extra_key(app, key):
            return
        if key == "UP":
            self.sel = (self.sel - 1) % max(1, n)
        elif key == "DOWN":
            self.sel = (self.sel + 1) % max(1, n)
        elif key == "HOME":
            self.sel = 0
        elif key == "END":
            self.sel = max(0, n - 1)
        elif key == "ENTER":
            if n:
                self.activate(app, self.sel)
        elif len(key) == 1 and key in "123456789" and int(key) <= n:      # not str.isdigit(): it is true for characters int() rejects
            self.sel = int(key) - 1
            if self.jump_selects:
                self.activate(app, self.sel)
        elif key == "q":
            app.pop()


class MainMenu(MenuScreen):
    hint_key = "hint_menu"

    def __init__(self):
        MenuScreen.__init__(self)
        self.message = ""

    def title(self, app):
        return tr(app.lang, "app_sub")

    def intro(self, app, w):
        return wrap_block(self.message, w) + [""] if self.message else []

    def items(self, app, w):
        return [Item(tr(app.lang, "menu_run")), Item(tr(app.lang, "menu_recent")), Item(tr(app.lang, "menu_help")),
                Item(tr(app.lang, "menu_lang")), Item(tr(app.lang, "menu_quit"))]

    def activate(self, app, i):
        self.message = ""
        if i == 0:
            app.push(WorkloadMenu())
        elif i == 1:
            app.push(RecentMenu(app))
        elif i == 2:
            app.push(HelpScreen())
        elif i == 3:
            if app.lang == "zh":
                app.set_lang("en")
            elif app.can_zh:
                app.set_lang("zh")
            else:
                self.message = tr(app.lang, "warn_lang_utf8")
        elif i == 4:
            app.quit()

    def on_key(self, app, key):
        if key == "q":
            app.quit()
        else:
            MenuScreen.on_key(self, app, key)


class WorkloadMenu(MenuScreen):
    def title(self, app):
        return tr(app.lang, "pick_workload")

    def items(self, app, w):
        out = []
        for g in app.groups():
            desc = workload_text(app.lang, g["workload"], g["title"])
            out.append(Item("%s    %s" % (g["workload"], tr(app.lang, "agents_avail", agents=" ".join(str(a) for a in g["agents"]))), [desc]))
        return out

    def activate(self, app, i):
        app.push(AgentsMenu(app.groups()[i]))


class AgentsMenu(MenuScreen):
    def __init__(self, group):
        MenuScreen.__init__(self)
        self.group = group

    def title(self, app):
        return tr(app.lang, "pick_agents", workload=self.group["workload"])

    def intro(self, app, w):
        return wrap_block(workload_text(app.lang, self.group["workload"], self.group["title"]), w) + [""]

    def items(self, app, w):
        return [Item(tr(app.lang, "agents_item", n=n)) for n in self.group["agents"]]

    def activate(self, app, i):
        n = self.group["agents"][i]
        app.push(OptionsScreen(self.group["cells"][n]))


class OptionsScreen(MenuScreen):
    hint_key = "hint_options"
    jump_selects = False

    def __init__(self, cell):
        MenuScreen.__init__(self)
        self.cell = cell
        self.opts = model.normalize_options(cell.get("options"))
        self.values = model.default_options(self.opts)
        self.message = ""

    def title(self, app):
        return tr(app.lang, "pick_options", workload=self.cell["workload"], n=self.cell["agents"])

    def intro(self, app, w):
        lines = wrap_block(workload_text(app.lang, self.cell["workload"], self.cell.get("title") or ""), w) + [""]
        if not self.opts:
            lines.append(tr(app.lang, "opt_none"))
            lines.append("")
        if self.message:
            lines.extend(wrap_block(self.message, w))
            lines.append("")
        return lines

    def items(self, app, w):
        its = []
        for i, o in enumerate(self.opts):
            desc = o.description(app.lang) if i == self.sel else ""        # the sentence about the option shows under the selected one only
            label = o.display_label(app.lang)
            val = model.value_text(app.lang, o, self.values.get(o.name))
            room = w - 5 - display_width("%s: [  ]" % label)
            if o.kind == "file" and display_width(val) > room > 6:         # a long file name loses its beginning, not its end
                while display_width(val) > room - 2:
                    val = val[1:]
                val = ".." + val
            its.append(Item("%s: [ %s ]" % (label, val), [desc] if desc else []))
        its.append(Item(tr(app.lang, "opt_run")))
        its.append(Item(tr(app.lang, "opt_back")))
        return its

    def activate(self, app, i):
        self.message = ""
        if i == len(self.opts):
            app.start_run(self.cell, dict(self.values))
        elif i == len(self.opts) + 1:
            app.pop()
        else:
            o = self.opts[i]
            if o.kind == "file":
                app.push(TextInput(tr(app.lang, "opt_file_prompt", cur=model.value_text(app.lang, o, self.values.get(o.name))),
                                   lambda text, o=o: self.set_file(app, o, text)))
            else:
                self.values[o.name] = model.next_value(o, self.values.get(o.name), 1)

    def set_file(self, app, o, text):
        text = text.strip()
        if not text:
            self.values[o.name] = None
        elif os.path.isfile(text):
            self.values[o.name] = os.path.abspath(text)
        else:
            self.message = tr(app.lang, "opt_file_missing", path=text)

    def extra_key(self, app, key):
        n = len(self.opts)
        if key in ("LEFT", "RIGHT") and self.sel < n and self.opts[self.sel].kind == "choice":
            o = self.opts[self.sel]
            self.values[o.name] = model.next_value(o, self.values.get(o.name), 1 if key == "RIGHT" else -1)
            return True
        return False


class TextInput(Screen):
    hint_key = "hint_text"

    def __init__(self, prompt, done):
        self.prompt = prompt
        self.done = done
        self.buf = ""

    def title(self, app):
        return self.prompt

    def body(self, app, w, h):
        tail = self.buf
        if display_width("> " + tail + "_") > w:                  # a long line shows its end, where the typing happens
            while tail and display_width("> .." + tail + "_") > w:
                tail = tail[1:]
            tail = ".." + tail
        return [("normal", ""), ("sel", fit("> " + tail + "_", w, pad=True))]

    def on_key(self, app, key):
        if key == "ENTER":
            app.pop()
            self.done(self.buf)
        elif key == "ESC":
            app.pop()
        elif key == "BACKSPACE":
            self.buf = self.buf[:-1]
        elif len(key) == 1 and key.isprintable():
            self.buf += key


class ScrollText(Screen):
    """Scrollable lines; subclasses give `lines(app, w)` as [(style, text)]."""
    hint_key = "hint_scroll"

    def __init__(self):
        self.top = 0

    def lines(self, app, w):
        return []

    def body(self, app, w, h):
        lines = self.lines(app, w)
        self.top = max(0, min(self.top, len(lines) - h)) if len(lines) > h else 0
        return [(st, fit(t, w)) for st, t in lines[self.top:self.top + h]]

    def on_key(self, app, key):
        page = max(1, app.body_h - 1)
        if key == "UP":
            self.top = max(0, self.top - 1)
        elif key == "DOWN":
            self.top += 1
        elif key == "PGUP":
            self.top = max(0, self.top - page)
        elif key == "PGDN":
            self.top += page
        elif key == "HOME":
            self.top = 0
        elif key == "END":
            self.top = 10 ** 6
        elif key == "q":
            app.pop()


class HelpScreen(ScrollText):
    def title(self, app):
        return tr(app.lang, "help_title")

    def lines(self, app, w):
        out = []
        for para in tr(app.lang, "help_body").split("\n"):
            if not para.strip():
                out.append(("normal", ""))
                continue
            style = "head" if para in ("名詞", "Terms") else "normal"
            for t in wrap_block(para, w, indent="  " if style == "normal" else ""):
                out.append((style, t))
        return out


class ResultScreen(ScrollText):
    hint_key = "hint_result"

    def __init__(self, workload, agents, result, wall_s=None, note="", opts_text="", run_dir=None):
        ScrollText.__init__(self)
        self.run_dir = run_dir
        self.workload = workload
        self.agents = agents
        self.result = result
        self.wall_s = wall_s
        self.note = note
        self.opts_text = opts_text

    def title(self, app):
        return tr(app.lang, "result_title", workload=self.workload, n=self.agents)

    def lines(self, app, w):
        if not self.result.get("ok"):
            out = [("warn", tr(app.lang, "run_failed")), ("normal", "")]
            out.extend(("normal", t) for t in wrap_block(tr(app.lang, "run_failed_detail", error=self.result.get("error") or "?"), w))
            return out
        out = model.result_lines(app.lang, self.workload, self.agents, self.result, w, self.wall_s, self.opts_text, self.run_dir)[2:]   # the screen title is already shown above
        if self.note:
            out.append(("normal", ""))
            out.extend(("dim", t) for t in wrap_block(self.note, w))
        return out

    def on_key(self, app, key):
        if key == "m":
            app.pop_to_main()
        else:
            ScrollText.on_key(self, app, key)


class RecentMenu(MenuScreen):
    def __init__(self, app):
        MenuScreen.__init__(self)
        self._entries = app.history.recent(10)       # read once when the screen opens, not at every redraw

    def title(self, app):
        return tr(app.lang, "recent_title")

    def entries(self, app):
        return self._entries

    def intro(self, app, w):
        return [tr(app.lang, "recent_empty"), ""] if not self.entries(app) else []

    def items(self, app, w):
        es = self.entries(app)
        its = []
        if es:
            its.append(Item(tr(app.lang, "recent_compare", k=len(es))))
        for e in es:
            its.append(Item(model.recent_label(app.lang, app.api.cells(), e)))
        return its

    def activate(self, app, i):
        es = self.entries(app)
        if i == 0:
            app.push(CompareScreen(es, app.api.cells()))
            return
        e = es[i - 1]
        note = ""
        res = e.get("result") or {}
        paths = [p for _, p in (q for v in (res.get("files") or {}).values() for q in model._paths(v))]
        if paths and not all(os.path.exists(p) for p in paths):
            note = tr(app.lang, "recent_old_missing")
        opts_text = model.options_summary(app.lang, model.entry_cell(app.api.cells(), e), e.get("options") or {})
        app.push(ResultScreen(e.get("workload", ""), e.get("agents", ""), res, e.get("wall_s"), note, opts_text, e.get("run_dir")))


class CompareScreen(ScrollText):
    def __init__(self, entries, cells=None):
        ScrollText.__init__(self)
        self.entries = entries
        self.cells = cells

    def title(self, app):
        return tr(app.lang, "recent_compare", k=len(self.entries))

    def lines(self, app, w):
        out = [("note", t) for t in wrap_block(tr(app.lang, "result_estimate_note"), w)] + [("normal", "")]
        for e in self.entries:
            for t in wrap_block(model.compare_line(app.lang, e, self.cells), w, indent="    "):
                out.append(("normal", t))
            out.append(("normal", ""))
        return out


class RunningScreen(Screen):
    hint_key = "hint_running"

    def __init__(self, workload, agents):
        self.workload = workload
        self.agents = agents
        self.note = False

    def title(self, app):
        return tr(app.lang, "running_title")

    def body(self, app, w, h):
        spin = "|/-\\"[int(app.elapsed() * 4) % 4]
        rows = [("normal", ""), ("normal", tr(app.lang, "running_what", workload=self.workload, n=self.agents)),
                ("normal", ""), ("normal", "%s %s" % (spin, tr(app.lang, "running_elapsed", sec=app.elapsed()))), ("normal", "")]
        rows.extend(("dim", t) for t in wrap_block(tr(app.lang, "running_wait"), w))
        if self.note:
            rows.append(("normal", ""))
            rows.extend(("warn", t) for t in wrap_block(tr(app.lang, "running_noquit"), w))
        return rows

    def on_key(self, app, key):
        if key == "q":                            # a run cannot be cancelled (the simulator runs as a child process); say so
            self.note = True


# ----------------------------------------------------------------------------- the app

class App(object):
    def __init__(self, api, lang, out_dir, term, history=None, can_zh=True):
        self.api = api
        self.lang = lang
        self.can_zh = can_zh
        self.set_lang(lang)
        self.out_dir = out_dir
        self.term = term
        self.history = history or model.History(out_dir)
        self.stack = []
        self.done = False
        self.width = 80
        self.height = 24
        self.body_h = 20
        self._groups = None
        self._job = None
        self._t0 = None
        self._job_out = None

    # state helpers
    def set_lang(self, lang):
        self.lang = lang
        try:
            self.api.lang = lang                    # messages the api wrapper makes itself follow the interface language
        except AttributeError:
            pass

    def groups(self):
        if self._groups is None:
            self._groups = model.group_cells(self.api.cells())
        return self._groups

    def push(self, screen):
        self.stack.append(screen)

    def pop(self):
        if len(self.stack) > 1:
            self.stack.pop()
        else:
            self.quit()

    def pop_to_main(self):
        del self.stack[1:]

    def quit(self):
        self.done = True

    def running(self):
        return self._job is not None and self._job.is_alive()

    def busy(self):
        """True from the start of a run until its result screen is pushed (a scripted terminal waits while this is true)."""
        return self._job is not None

    def elapsed(self):
        return 0.0 if self._t0 is None else time.time() - self._t0

    # running a scenario
    def start_run(self, cell, options):
        try:
            run_dir = model.make_run_dir(self.out_dir, cell["workload"], cell["agents"])
        except OSError as e:
            self.push(ResultScreen(cell["workload"], cell["agents"], {"ok": False, "error": tr(self.lang, "err_run_dir", detail=e)}))
            return
        out = {}

        def job():
            t = time.time()
            out["result"] = self.api.run(cell, options, run_dir)
            out["wall"] = time.time() - t
        self._job_out = (cell, options, run_dir, out)
        self._t0 = time.time()
        self._job = threading.Thread(target=job)
        self._job.daemon = True
        self.push(RunningScreen(cell["workload"], cell["agents"]))
        self._job.start()

    def _poll_job(self):
        if self._job is not None and not self._job.is_alive():
            cell, options, run_dir, out = self._job_out
            self._job = None
            res = out.get("result") or {"ok": False, "error": "no result"}
            if self.stack and isinstance(self.stack[-1], RunningScreen):
                self.stack.pop()
            note = ""
            if res.get("ok"):
                try:
                    self.history.add(cell["workload"], cell["agents"], options, res, run_dir, out.get("wall"))
                    note = tr(self.lang, "result_saved")
                except OSError as e:                  # the result is still shown; only the list of recent runs misses it
                    note = tr(self.lang, "warn_history", detail=e)
            self.push(ResultScreen(cell["workload"], cell["agents"], res, out.get("wall"), note, model.options_summary(self.lang, cell, options), run_dir))

    # drawing
    def frame(self):
        h, w = self.term.size()
        self.height, self.width = h, w
        if h < MIN_H or w < MIN_W:
            msg = tr(self.lang, "too_small", w=w, h=h, minw=MIN_W, minh=MIN_H)
            rows = [("warn", t) for t in wrap_block(msg, max(1, w - 1))]
            return (rows + [("normal", "")] * h)[:h]
        scr = self.stack[-1]
        self.body_h = h - 3
        rows = [("title", fit(" " + tr(self.lang, "app_title"), w, pad=True)), ("head", fit(" " + scr.title(self), w, pad=True))]
        body = [(st, " " + t if st != "sel" else fit(" " + t, w, pad=True)) for st, t in scr.body(self, w - 1, self.body_h)]
        rows.extend(body[:self.body_h])
        rows.extend([("normal", "")] * (self.body_h - len(body[:self.body_h])))
        rows.append(("hint", fit(" " + tr(self.lang, scr.hint_key), w, pad=True)))
        return rows

    def draw(self):
        self.term.draw(self.frame())

    # one key
    def handle(self, key):
        if key in ("RESIZE", "TIMEOUT"):
            return
        if key in ("INTERRUPT", "EOF"):               # Ctrl-C or a vanished terminal leaves the program from any screen
            self.quit()
            return
        h, w = self.term.size()
        if h < MIN_H or w < MIN_W:
            if key == "q":
                self.quit()
            return
        scr = self.stack[-1]
        if key == "ESC" and not isinstance(scr, TextInput):     # Esc means the same as q everywhere except while typing
            key = "q"
        if key == "?" and not isinstance(scr, (HelpScreen, TextInput, RunningScreen)):
            self.push(HelpScreen())
            return
        scr.on_key(self, key)

    def loop(self):
        self.push(MainMenu())
        while not self.done:
            self._poll_job()
            self.draw()
            key = self.term.get_key(200 if self.busy() else None)
            self.handle(key)
        return 0
