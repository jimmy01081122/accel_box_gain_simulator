"""A scripted terminal for tests: feeds keys to ui.app.App and keeps the last drawn frame as text.

Script tokens: a key name or one character ('DOWN', 'ENTER', 'q', '1', ...), 'SNAP:name' (save the current screen text under that name),
'SIZE:HxW' (change the terminal size, then deliver a RESIZE key). While the App has a run in progress (busy()), the terminal answers
TIMEOUT instead of the next key, so a script can press Enter on Run and go on with the result screen; the token 'NOW:<key>' is
delivered even then (for example 'NOW:INTERRUPT' to press Ctrl-C during a run). Every drawn row is clipped to the window width, as the
real terminal does.
"""
import os
import time

from .app import EndOfInput
from .textutil import display_width, fit_exact


class VirtualTerminal(object):
    def __init__(self, keys, height=24, width=80, busy=None, snap_dir=None):
        self.keys = list(keys)
        self.h = height
        self.w = width
        self.busy = busy or (lambda: False)
        self.snap_dir = snap_dir
        self.rows = []
        self.snaps = []          # [(name, text)]
        self.frames = 0
        self.overflow = []       # [(frame number, row text)] every row the App drew that was wider than the window or more rows than it has

    def size(self):
        return self.h, self.w

    def draw(self, rows):
        self.frames += 1
        if len(rows) > self.h:
            self.overflow.append((self.frames, "%d rows for a window of %d" % (len(rows), self.h)))
        for st, t in rows[:self.h]:
            if display_width(t) > self.w:
                self.overflow.append((self.frames, t))
        self.rows = [(st, t if display_width(t) <= self.w else fit_exact(t, self.w)) for st, t in rows[:self.h]]

    def text(self):
        return "\n".join(t.rstrip() for _, t in self.rows)

    def styles(self):
        return [s for s, _ in self.rows]

    def snapshot(self, name):
        body = "=== %s (%d columns x %d rows) ===\n%s\n" % (name, self.w, self.h, self.text())
        self.snaps.append((name, body))
        if self.snap_dir:
            os.makedirs(self.snap_dir, exist_ok=True)
        return body

    def get_key(self, timeout_ms=None):
        while True:
            if self.keys and self.keys[0].startswith("NOW:"):
                tok = self.keys.pop(0)[4:]
                if tok.startswith("SNAP:"):                 # 'NOW:SNAP:name' takes the snapshot even while a run is in progress
                    self.snapshot(tok[5:])
                    continue
                return tok
            if self.busy():
                time.sleep(0.02)
                return "TIMEOUT"
            if not self.keys:
                raise EndOfInput()
            tok = self.keys.pop(0)
            if tok.startswith("SNAP:"):
                self.snapshot(tok[5:])
                continue
            if tok.startswith("SIZE:"):
                h, w = tok[5:].split("x")
                self.h, self.w = int(h), int(w)
                return "RESIZE"
            return tok
