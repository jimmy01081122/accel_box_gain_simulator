"""The real thing under a pseudo terminal with real curses: start boxsim.py, press keys, look at what is drawn, check that it exits cleanly.
(Linux, macOS, WSL; skipped where curses or pty are missing.)"""
import os
import select
import signal
import sys
import time
import unittest

import support

try:
    import curses
    import fcntl
    import pty
    import struct
    import termios
    HAVE = True
except ImportError:
    HAVE = False


class Session(object):
    """boxsim.py in a pty: send keys, wait for text on the screen, collect the exit code."""

    def __init__(self, rows, cols, extra_args=(), env_extra=None):
        self.buf = b""
        self.out = support.tmpdir("pty")
        env = dict(os.environ, TERM="xterm", LANG="C.UTF-8", LC_ALL="C.UTF-8")
        env.update(env_extra or {})
        env.pop("BOXSIM_API_ROOT", None)
        if support.API_ROOT:
            env["BOXSIM_API_ROOT"] = support.API_ROOT
        self.alive = True
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.chdir(support.tmpdir("cwd"))
            os.execvpe(sys.executable, [sys.executable, "-B", "-I", os.path.join(support.ROOT, "boxsim.py"), "--out-dir", self.out] + list(extra_args), env)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def send(self, data, pause=0.3):
        os.write(self.fd, data)
        time.sleep(pause)

    def expect(self, needle, timeout=20):
        end = time.time() + timeout
        while time.time() < end:
            if needle in self.buf:
                return True
            r, _, _ = select.select([self.fd], [], [], 0.2)
            if r:
                try:
                    data = os.read(self.fd, 65536)
                except OSError:
                    return needle in self.buf
                if not data:
                    return needle in self.buf
                self.buf += data
        return needle in self.buf

    def forget(self):
        self.buf = b""

    def close(self):
        """Kill and reap the child if it is still there (called by the test's cleanup, so a failed test leaves nothing running)."""
        if self.alive:
            self.alive = False
            try:
                os.kill(self.pid, signal.SIGKILL)
                os.waitpid(self.pid, 0)
            except (OSError, ChildProcessError):
                pass
            try:
                os.close(self.fd)
            except OSError:
                pass

    def wait_exit(self, timeout=15):
        """The exit code (waits up to `timeout` s, then kills the child and returns None)."""
        end = time.time() + timeout
        while time.time() < end:
            try:
                p, st = os.waitpid(self.pid, os.WNOHANG)
            except ChildProcessError:
                return None
            if p:
                self.alive = False
                os.close(self.fd)
                return os.WEXITSTATUS(st) if os.WIFEXITED(st) else -os.WTERMSIG(st)
            time.sleep(0.1)
            try:                          # drain the output so the child never blocks on a full pty
                r, _, _ = select.select([self.fd], [], [], 0)
                if r:
                    os.read(self.fd, 65536)
            except OSError:
                pass
        self.close()
        return None


def cap(name, default):
    try:
        curses.setupterm("xterm")
        got = curses.tigetstr(name)
        return got if got else default
    except curses.error:
        return default


@unittest.skipUnless(HAVE, "needs curses and pty (Linux, macOS, WSL)")
class PtySmoke(unittest.TestCase):
    def setUp(self):
        support.need_api()

    def session(self, *a, **kw):
        s = Session(*a, **kw)
        self.addCleanup(s.close)
        return s

    def test_english_80x24_full_run_and_clean_exit(self):
        s = self.session(24, 80, ("--lang", "en"))
        self.assertTrue(s.expect(b"Run a simulation"), s.buf[-300:])
        sel = support.select_keys(support.load_api(), *support.FAST)
        for k in sel:
            s.send(k.encode())
        s.send(cap("kend", b"\x1bOF"))                   # End: the last item (Back); the key codes come from the terminfo entry
        s.send(cap("kcuu1", b"\x1bOA"))                  # Up: Run
        s.forget()                                       # what was drawn before the run must not count
        s.send(b"\r", 0.1)
        # curses sends only the cells that changed, so a needle is one word (the blanks between words are skipped with cursor moves)
        self.assertTrue(s.expect(b"Validation", 90), "no result screen; output tail: %r" % s.buf[-300:])
        self.assertTrue(s.expect(b"Overall", 5))
        for _ in range(5):                               # result -> options -> agents -> workloads -> main menu -> quit
            s.send(b"q", 0.2)
        self.assertEqual(s.wait_exit(), 0)

    def test_chinese_120x40_menu_and_help(self):
        s = self.session(40, 120, ("--lang", "zh"))
        self.assertTrue(s.expect("執行模擬".encode("utf-8")), s.buf[-300:])
        s.send(b"3")
        self.assertTrue(s.expect("名詞".encode("utf-8")), s.buf[-300:])
        s.send(b"q")
        s.send(b"q")
        self.assertEqual(s.wait_exit(), 0)

    def test_minimum_window_60x16(self):
        s = self.session(16, 60, ("--lang", "en"))
        self.assertTrue(s.expect(b"Run a simulation"), s.buf[-300:])
        s.send(b"1")
        self.assertTrue(s.expect(b"Choose a workload"), s.buf[-300:])
        s.send(b"q")
        s.send(b"q")
        self.assertEqual(s.wait_exit(), 0)

    def test_a_byte_that_is_not_utf8_does_not_freeze_the_keyboard(self):
        s = self.session(24, 80, ("--lang", "en"))
        self.assertTrue(s.expect(b"Run a simulation"))
        s.send(b"\xe4", 0.5)                             # what a Latin-1 or Big5 keyboard sends
        s.forget()
        s.send(b"?")
        self.assertTrue(s.expect(b"glossary", 10), "the keyboard is dead after the bad byte: %r" % s.buf[-200:])
        s.send(b"q")
        s.send(b"q")
        self.assertEqual(s.wait_exit(), 0)

    def test_ctrl_c_leaves_cleanly(self):
        s = self.session(24, 80, ("--lang", "en"))
        self.assertTrue(s.expect(b"Run a simulation"))
        s.send(b"\x03", 0.5)
        code = s.wait_exit()
        self.assertIn(code, (0, 130), code)
        self.assertNotIn(b"Traceback", s.buf)

    def test_a_dumb_terminal_gets_the_step_by_step_mode(self):
        s = self.session(24, 80, ("--lang", "en"), env_extra={"TERM": "dumb"})
        self.assertTrue(s.expect(b"step-by-step", 10), s.buf[-300:])
        s.send(b"q\r")
        self.assertEqual(s.wait_exit(), 0)

    def test_plain_option_in_a_real_terminal(self):
        s = self.session(24, 80, ("--plain", "--lang", "en"))
        self.assertTrue(s.expect(b"Enter a number", 10), s.buf[-300:])
        s.send(b"3\r")
        self.assertTrue(s.expect(b"prefill", 10))
        s.send(b"q\r")
        self.assertEqual(s.wait_exit(), 0)


if __name__ == "__main__":
    unittest.main()
