"""The real terminal: curses (standard library). Used on Linux, macOS and WSL; Windows without curses falls back to ui/plain.py."""
import os
import sys
import time

try:
    import curses
except ImportError:          # Windows native Python has no curses module
    curses = None

SLICE_MS = 200               # a blocking read is done in slices of this length (see get_key)
LOST_AFTER = 5               # this many read failures in a row that return at once mean the terminal is gone


def available():
    return curses is not None


class CursesTerminal(object):
    """A terminal for ui.app.App: size(), draw(rows), get_key(timeout_ms)."""

    def __init__(self, stdscr):
        self.scr = stdscr
        self.attr = {}
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        self.scr.keypad(True)
        self.attr = {
            "normal": curses.A_NORMAL,
            "row": curses.A_NORMAL,
            "title": curses.A_REVERSE | curses.A_BOLD,
            "head": curses.A_BOLD,
            "sel": curses.A_REVERSE,
            "dim": curses.A_DIM,
            "note": curses.A_BOLD,
            "hint": curses.A_REVERSE,
            "warn": curses.A_BOLD,
        }

    def size(self):
        h, w = self.scr.getmaxyx()
        return h, w

    def draw(self, rows):
        h, w = self.scr.getmaxyx()
        self.scr.erase()
        for y, (style, text) in enumerate(rows[:h]):
            try:
                # Full width on every row. Writing the last cell of the last row makes curses raise an error after the
                # character is already in place, so that error is ignored.
                self.scr.addstr(y, 0, _clip(text, w), self.attr.get(style, curses.A_NORMAL))
            except curses.error:
                pass
        self.scr.refresh()

    def get_key(self, timeout_ms=None):
        """One key name (see ui.app). With a timeout: 'TIMEOUT' when none arrives. Without: waits, but in short slices, because a
        blocking read never returns after a byte that is not valid UTF-8. 'INTERRUPT' for Ctrl-C, 'EOF' when the terminal is gone."""
        slice_ms = SLICE_MS if timeout_ms is None else int(timeout_ms)
        quick_failures = 0
        while True:
            self.scr.timeout(slice_ms)
            t0 = time.monotonic()
            try:
                ch = self.scr.get_wch()
            except curses.error:
                if timeout_ms is not None:
                    return "TIMEOUT"
                if (time.monotonic() - t0) * 1000 < slice_ms / 2:       # failed at once instead of waiting: no input device left
                    quick_failures += 1
                    if quick_failures >= LOST_AFTER:
                        return "EOF"
                else:
                    quick_failures = 0
                continue
            except KeyboardInterrupt:
                return "INTERRUPT"
            return _name(ch)


def _clip(text, width):
    from .textutil import fit_exact, display_width
    if width <= 0:
        return ""
    if display_width(text) <= width:
        return text
    return fit_exact(text, width)


def _name(ch):
    if isinstance(ch, str):
        if ch in ("\n", "\r"):
            return "ENTER"
        if ch == "\x1b":
            return "ESC"
        if ch in ("\x7f", "\b"):
            return "BACKSPACE"
        return ch
    table = {
        curses.KEY_UP: "UP", curses.KEY_DOWN: "DOWN", curses.KEY_LEFT: "LEFT", curses.KEY_RIGHT: "RIGHT",
        curses.KEY_ENTER: "ENTER", curses.KEY_BACKSPACE: "BACKSPACE", curses.KEY_NPAGE: "PGDN", curses.KEY_PPAGE: "PGUP",
        curses.KEY_HOME: "HOME", curses.KEY_END: "END", curses.KEY_RESIZE: "RESIZE",
        # the corners and middle of a numeric keypad (when a terminal sends them as such)
        curses.KEY_A1: "HOME", curses.KEY_A3: "PGUP", curses.KEY_C1: "END", curses.KEY_C3: "PGDN",
        curses.KEY_B2: "OTHER",
    }
    return table.get(ch, "OTHER")


def run(app_factory):
    """Start curses, build the App with the terminal and run its loop; returns the loop's value. Raises curses.error when the terminal cannot do it.
    Ctrl-C anywhere leaves the program cleanly (the terminal is restored by curses.wrapper)."""
    os.environ.setdefault("ESCDELAY", "25")

    def main(stdscr):
        app = app_factory(CursesTerminal(stdscr))
        try:
            return app.loop()
        except KeyboardInterrupt:
            return 130
    return curses.wrapper(main)


def usable():
    """True when stdin and stdout are terminals that can address the screen, and curses exists."""
    if curses is None or not (sys.stdin.isatty() and sys.stdout.isatty()):
        return False
    return os.environ.get("TERM", "") not in ("", "dumb", "unknown")
