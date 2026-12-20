"""The usage document (docs/UI.md) must say what the program does: every flag, key and file name it names has to exist."""
import contextlib
import io
import os
import re
import unittest
from unittest import mock

from ui import model


def model_defaults(api):
    c = support.cell(api, *support.FAST)
    return model.default_options(model.normalize_options(c["options"]))

import support
import boxsim
from ui import strings

DOC = os.path.join(support.ROOT, "docs", "UI.md")


def help_text(argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), mock.patch.object(boxsim, "utf8_ok", lambda: True):
        try:
            boxsim.main(argv, api_root=support.ROOT)
        except SystemExit:
            pass
    return out.getvalue()


class Docs(unittest.TestCase):
    def setUp(self):
        self.text = open(DOC, encoding="utf-8").read()

    def test_every_flag_named_in_the_doc_exists(self):
        known = " ".join(help_text(a) for a in (["--lang", "en", "--help"], ["--lang", "en", "list", "--help"], ["--lang", "en", "run", "--help"]))
        for flag in sorted(set(re.findall(r"(?<![\w-])--[a-z][a-z0-9-]*", self.text))):
            self.assertIn(flag, known, flag)

    def test_every_flag_of_the_program_is_in_the_doc(self):
        known = " ".join(help_text(a) for a in (["--lang", "en", "--help"], ["--lang", "en", "list", "--help"], ["--lang", "en", "run", "--help"]))
        for flag in sorted(set(re.findall(r"(?<![\w-])--[a-z][a-z0-9-]*", known))):
            if flag != "--help":
                self.assertIn(flag, self.text, flag)

    def test_exit_codes_and_environment_names(self):
        for needle in ("BOXSIM_API_ROOT", "LANG", "LC_ALL", "boxsim_runs", "history.jsonl", "boxsim_api.py", "run_tests.py"):
            self.assertIn(needle, self.text, needle)
        self.assertTrue(os.path.isfile(os.path.join(support.HERE, "run_tests.py")))

    def test_the_language_order_in_the_doc_matches_the_code(self):
        # the doc says LC_ALL is looked at before LC_MESSAGES and LANG
        self.assertLess(self.text.index("LC_ALL"), self.text.index("LC_MESSAGES"))
        self.assertEqual(strings.detect_lang({"LC_ALL": "zh_TW.UTF-8", "LC_MESSAGES": "en_US.UTF-8", "LANG": "en_US.UTF-8"}), "zh")

    def test_every_key_in_the_key_table_does_what_the_doc_says(self):
        api = support.load_api()
        dry = support.DryApi(api, support.real_result(api))
        sel = support.select_keys(api, *support.FAST)
        top = lambda app: app.stack[-1]
        # Up / Down / Home / End move the selection (the main menu has 5 items)
        term, app, ended = support.run_script(["DOWN", "DOWN"], api=api)
        self.assertEqual(top(app).sel, 2)
        term, app, ended = support.run_script(["UP"], api=api)
        self.assertEqual(top(app).sel, 4)                                       # wraps to the last item
        term, app, ended = support.run_script(["END"], api=api)
        self.assertEqual(top(app).sel, 4)
        term, app, ended = support.run_script(["END", "HOME"], api=api)
        self.assertEqual(top(app).sel, 0)
        # Enter selects; digits select and open an item in a menu
        term, app, ended = support.run_script(["ENTER"], api=api)
        self.assertEqual(type(top(app)).__name__, "WorkloadMenu")
        term, app, ended = support.run_script(["3"], api=api)
        self.assertEqual(type(top(app)).__name__, "HelpScreen")
        # on the options screen a digit only moves, Left/Right change the value
        term, app, ended = support.run_script(sel + ["3"], api=dry)
        self.assertEqual(top(app).sel, 2)
        self.assertEqual(type(top(app)).__name__, "OptionsScreen")
        term, app, ended = support.run_script(sel + ["RIGHT"], api=dry)
        self.assertNotEqual(top(app).values, model_defaults(api))
        # PgUp / PgDn scroll a long text; q and Esc go back; ? opens help; m returns to the main menu from a result
        term, app, ended = support.run_script(["3", "PGDN"], api=api, height=16, width=60)
        self.assertGreater(top(app).top, 0)
        term, app, ended = support.run_script(["3", "PGDN", "PGUP", "HOME"], api=api, height=16, width=60)
        self.assertEqual(top(app).top, 0)
        term, app, ended = support.run_script(["1", "ESC"], api=api)
        self.assertEqual(len(app.stack), 1)
        term, app, ended = support.run_script(["1", "q"], api=api)
        self.assertEqual(len(app.stack), 1)
        term, app, ended = support.run_script(["?"], api=api)
        self.assertEqual(type(top(app)).__name__, "HelpScreen")
        term, app, ended = support.run_script(sel + support.RUN_KEYS + ["m"], api=dry)
        self.assertEqual(len(app.stack), 1)
        # Ctrl-C leaves
        term, app, ended = support.run_script(["NOW:INTERRUPT"], api=api)
        self.assertTrue(app.done)


if __name__ == "__main__":
    unittest.main()
