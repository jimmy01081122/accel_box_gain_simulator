"""The real terminal class (ui/term_curses.py) driven through a stand-in for the curses window: what it draws, how it reads keys."""
import os
import time
import unittest
from unittest import mock

import support  # noqa: F401  (sets sys.path)
from ui import term_curses
from ui.textutil import display_width

try:
    import curses
except ImportError:
    curses = None


class FakeWindow(object):
    def __init__(self, h=24, w=80, script=None):
        self.h, self.w = h, w
        self.cells = {}
        self.script = list(script or [])        # items: a key, an Exception, or ("wait", seconds) then a curses.error
        self.timeouts = []

    def getmaxyx(self):
        return self.h, self.w

    def erase(self):
        self.cells = {}

    def refresh(self):
        pass

    def keypad(self, flag):
        pass

    def timeout(self, ms):
        self.timeouts.append(ms)

    def addstr(self, y, x, text, attr=0):
        used = display_width(text)
        if y >= self.h or x + used > self.w + (1 if y == self.h - 1 else 0):
            raise curses.error("addstr() returned ERR")
        self.cells[y] = text
        if y == self.h - 1 and x + used == self.w:
            raise curses.error("addstr() returned ERR")       # what real curses does after writing the last cell of the window

    def get_wch(self):
        item = self.script.pop(0) if self.script else curses.error("no input")
        if isinstance(item, tuple):
            time.sleep(item[1])
            raise curses.error("timeout")
        if isinstance(item, BaseException):
            raise item
        return item


@unittest.skipIf(curses is None, "no curses on this platform")
class Terminal(unittest.TestCase):
    def make(self, **kw):
        win = FakeWindow(**kw)
        with mock.patch.object(curses, "curs_set", lambda n: None):
            return term_curses.CursesTerminal(win), win

    def test_every_row_is_drawn_to_the_full_width_including_the_last_cell(self):
        term, win = self.make(h=5, w=60)
        rows = [("title", "x" * 60), ("normal", "加" * 30), ("normal", "short"), ("normal", ""), ("hint", "y" * 60)]
        term.draw(rows)
        self.assertEqual(win.cells[0], "x" * 60)
        self.assertEqual(win.cells[1], "加" * 30)
        self.assertEqual(win.cells[4], "y" * 60)                 # the last cell of the last row is written (curses complains afterwards, which is ignored)

    def test_longer_rows_are_clipped_to_the_width(self):
        term, win = self.make(h=3, w=20)
        term.draw([("normal", "z" * 50), ("normal", "加速器" * 10), ("normal", "a")])
        self.assertLessEqual(display_width(win.cells[0]), 20)
        self.assertLessEqual(display_width(win.cells[1]), 20)

    def test_a_key_is_never_waited_for_forever(self):
        term, win = self.make(script=[("wait", 0.1), ("wait", 0.1), "x"])
        key = term.get_key(None)
        self.assertEqual(key, "x")
        self.assertTrue(win.timeouts and all(t > 0 for t in win.timeouts), win.timeouts)        # never timeout(-1): a bad byte would hang it

    def test_timeout_with_a_limit(self):
        term, win = self.make(script=[curses.error("no input")])
        self.assertEqual(term.get_key(50), "TIMEOUT")
        self.assertEqual(win.timeouts[-1], 50)

    def test_ctrl_c_is_a_key_of_its_own(self):
        term, win = self.make(script=[KeyboardInterrupt()])
        self.assertEqual(term.get_key(None), "INTERRUPT")

    def test_a_vanished_terminal_ends_the_input(self):
        term, win = self.make(script=[curses.error("input failed")] * 20)
        self.assertEqual(term.get_key(None), "EOF")

    def test_key_names(self):
        n = term_curses._name
        self.assertEqual(n("\n"), "ENTER")
        self.assertEqual(n("\x1b"), "ESC")
        self.assertEqual(n("\x7f"), "BACKSPACE")
        self.assertEqual(n("加"), "加")
        self.assertEqual(n(curses.KEY_UP), "UP")
        self.assertEqual(n(curses.KEY_C1), "END")
        self.assertEqual(n(curses.KEY_RESIZE), "RESIZE")
        self.assertEqual(n(curses.KEY_F1), "OTHER")

    def test_usable_needs_a_real_terminal_type(self):
        with mock.patch.object(term_curses.sys.stdin, "isatty", lambda: True, create=True), \
                mock.patch.object(term_curses.sys.stdout, "isatty", lambda: True, create=True):
            for term_type, expect in (("xterm", True), ("dumb", False), ("", False), ("unknown", False)):
                with mock.patch.dict(os.environ, {"TERM": term_type}):
                    self.assertEqual(term_curses.usable(), expect, term_type)


if __name__ == "__main__":
    unittest.main()
