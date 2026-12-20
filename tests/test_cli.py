import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import support
import boxsim
from ui import api as api_mod
from ui import cli, model


def call(argv, api_root=None, utf8=True):
    """boxsim.main() with its output captured; loads the simulator module afresh, like a real start."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.object(boxsim, "utf8_ok", lambda: utf8):
        code = boxsim.main(argv, api_root=api_root or support.API_ROOT)
    return code, out.getvalue(), err.getvalue()


def cmd(api, argv, lang="en"):
    """The run/list sub-command on a given api object (no module load); -> (exit code, stdout, stderr)."""
    args = boxsim.parse_args(argv, lang)
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err):
        if args.cmd == "list":
            code = cli.cmd_list(api, lang, args, out)
        else:
            code = cli.cmd_run(api, lang, args, getattr(args, "out_dir", None) or support.tmpdir("cli"), out, err)
    return code, out.getvalue(), err.getvalue()


class List(unittest.TestCase):
    def setUp(self):
        support.need_api()

    def test_list_text_json_and_chinese(self):
        api = support.load_api()
        code, out, _ = call(["list", "--lang", "en"])
        self.assertEqual(code, 0)
        for g in model.group_cells(api.cells()):
            self.assertIn(g["workload"], out)
        self.assertIn("task_cores = 8|15|both", out)
        self.assertIn("infer_slow = none|1.21", out)
        code, out, _ = call(["list", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(out)), len(api.cells()))
        self.assertEqual(len(api.cells()), 26)                         # the default list of the simulator
        code, out, _ = call(["--lang=zh", "list"])                     # the --lang=zh spelling works too
        self.assertIn("可執行的情境", out)

    def test_help_comes_out_in_the_chosen_language(self):
        for argv, needle in ((["--lang=zh", "--help"], "介面語言"), (["--lang", "en", "--help"], "interface language"),
                             (["--lang", "zh", "run", "--help"], "任務核數")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), mock.patch.object(boxsim, "utf8_ok", lambda: True), self.assertRaises(SystemExit) as cm:
                boxsim.main(argv, api_root=support.API_ROOT)
            self.assertEqual(cm.exception.code, 0)
            self.assertIn(needle, out.getvalue())


class Run(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        support.need_api()
        cls.api = support.load_api()
        cls.wl, cls.n = support.FAST
        cls.base = ["run", "--workload", cls.wl, "--agents", str(cls.n)]

    def test_run_json_through_main_has_the_contract_fields(self):
        tmp = support.tmpdir("cli")
        code, out, err = call(self.base + ["--json", "--out-dir", tmp])
        self.assertEqual(code, 0, err)
        d = json.loads(out)
        r = d["result"]
        self.assertTrue(r["ok"])
        for k in ("rows", "validation_error_pct", "speedup_total", "speedup_tasks", "files", "seconds", "split", "notes"):
            self.assertIn(k, r)
        for row in r["rows"]:
            for k in ("name", "total_s", "prefill_s", "decode_s", "task_s"):
                self.assertIn(k, row)
        self.assertTrue(os.path.isdir(d["run_dir"]))
        self.assertTrue(d["run_dir"].startswith(tmp))
        for path in r["files"]["summary"] + list(r["files"]["svg"].values()):
            self.assertTrue(os.path.isfile(path), path)
        self.assertTrue(os.path.isfile(os.path.join(tmp, "history.jsonl")))

    def test_every_flag_reaches_the_simulator(self):
        api = support.load_api()
        before = len(api.calls)
        code, out, err = cmd(api, self.base + ["--cores", "15", "--config15", "sleep", "--infer-table", "off", "--opt", "infer_segments=on"])
        self.assertEqual(code, 0, err)
        cid, opts = api.calls[before]
        self.assertEqual(cid, "%s/%d" % (self.wl, self.n))
        self.assertEqual(opts["task_cores"], 15)
        self.assertEqual(opts["config15"], "sleep")
        self.assertEqual(opts["inference_table"], "off")
        self.assertEqual(opts["infer_segments"], "on")
        self.assertIsNone(opts["ext_decode_table"])
        self.assertIn("estimate", out)

    def test_ext_decode_file_reaches_the_simulator_as_an_absolute_path(self):
        api = support.load_api()
        dry = support.DryApi(api, support.real_result(api))
        folder = support.tmpdir("ext")
        f = os.path.join(folder, "table.tsv")
        with open(f, "w") as fh:
            fh.write("k\tms\n1\t10\n")
        code, out, err = cmd(dry, self.base + ["--ext-decode", f])
        self.assertEqual(code, 0, err)
        self.assertEqual(dry.calls[0][1]["ext_decode_table"], os.path.abspath(f))
        # a relative path is made absolute against the folder the program was started in (the simulator runs from its own folder)
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(folder)
        code, out, err = cmd(dry, self.base + ["--ext-decode", "table.tsv"])
        self.assertEqual(code, 0, err)
        self.assertEqual(dry.calls[1][1]["ext_decode_table"], os.path.join(os.path.realpath(folder), "table.tsv"))
        self.assertTrue(os.path.isabs(dry.calls[1][1]["ext_decode_table"]))
        code, out, err = cmd(dry, self.base + ["--ext-decode", "none"])
        self.assertIsNone(dry.calls[-1][1]["ext_decode_table"])

    def test_text_output_in_both_languages(self):
        api = support.load_api()
        code, out, err = cmd(api, self.base, "en")
        self.assertEqual(code, 0, err)
        for needle in ("estimate", "Validation error", "Overall speedup", "Run folder:", "agent-seconds"):
            self.assertIn(needle, out)
        code, out, err = cmd(api, self.base, "zh")
        for needle in ("推估", "驗證誤差", "整體加速比", "執行資料夾"):
            self.assertIn(needle, out)

    def test_eight_core_run_says_there_is_no_speedup(self):
        api = support.load_api()
        code, out, err = cmd(api, self.base + ["--cores", "8"])
        self.assertEqual(code, 0, err)
        self.assertIn("no 15-core estimate", out)

    def test_wrong_arguments_exit_2_with_a_reason(self):
        api = support.load_api()
        for argv, needle in ((["run", "--workload", "no-such", "--agents", "4"], "no-such"),
                             (self.base[:4] + ["5"], "agents=5"),                                    # a real workload, an agent count it does not have
                             (self.base + ["--opt", "nope=1"], "nope"),
                             (self.base + ["--opt", "infer_slow=1.21"], "infer_slow"),              # an option of another workload
                             (self.base + ["--cores", "3"], "task_cores"),
                             (self.base + ["--opt", "noequals"], "NAME=VALUE"),
                             (self.base + ["--ext-decode", "/no/such/file.tsv"], "/no/such/file.tsv")):
            code, _, err = cmd(api, argv)
            self.assertEqual(code, 2, argv)
            self.assertIn(needle, err, argv)
        self.assertEqual(len([c for c in api.calls if c[0] == "no-such/4"]), 0)

    def test_a_failed_run_exits_1_and_json_says_so(self):
        class Bad(object):
            def list_cells(self):
                return [{"workload": "w", "agents": 4, "title": "t", "options": {}}]

            def run(self, cell, options, out_dir):
                raise RuntimeError("boom")
        api = api_mod.Api(Bad())
        code, out, err = cmd(api, ["run", "--workload", "w", "--agents", "4"])
        self.assertEqual(code, 1)
        self.assertIn("boom", err)
        code, out, err = cmd(api, ["run", "--workload", "w", "--agents", "4", "--json"])
        self.assertEqual(code, 1)
        d = json.loads(out)
        self.assertFalse(d["result"]["ok"])
        self.assertIn("boom", d["result"]["error"])

    def test_json_stays_valid_when_the_simulator_prints(self):
        real = support.real_result()

        class Noisy(object):
            def list_cells(self):
                print("noise while listing")
                return support.load_api().cells()

            def run(self, cell, options, out_dir):
                print("noise while running")
                return real
        api = api_mod.Api(Noisy())
        code, out, err = cmd(api, self.base + ["--json"])
        self.assertEqual(code, 0, err)
        self.assertTrue(json.loads(out)["result"]["ok"])
        self.assertIn("noise while running", err)
        self.assertNotIn("noise", out)

    def test_unwritable_out_dir_is_a_message_not_a_traceback(self):
        d = support.tmpdir("blocked")
        blocker = os.path.join(d, "file")
        open(blocker, "w").close()
        api = support.DryApi(support.load_api(), support.real_result())
        code, out, err = cmd(api, self.base + ["--out-dir", os.path.join(blocker, "sub")])
        self.assertEqual(code, 1)
        self.assertIn("--out-dir", err)
        self.assertEqual(api.calls, [])

    def test_unwritable_history_is_a_warning_and_the_result_is_still_printed(self):
        d = support.tmpdir("nohist")
        os.mkdir(os.path.join(d, "history.jsonl"))              # a folder where the history file should be
        api = support.DryApi(support.load_api(), support.real_result())
        code, out, err = cmd(api, self.base + ["--out-dir", d])
        self.assertEqual(code, 0)
        self.assertIn("history", err)
        self.assertIn("estimate", out)


class Start(unittest.TestCase):
    def test_missing_or_broken_api_gives_a_clear_message(self):
        saved_path, saved_module = list(sys.path), sys.modules.get("boxsim_api")

        def restore():
            sys.path[:] = saved_path
            sys.modules.pop("boxsim_api", None)
            if saved_module is not None:
                sys.modules["boxsim_api"] = saved_module
        self.addCleanup(restore)
        empty = support.tmpdir("noapi")
        code, _, err = call(["list", "--lang", "en"], api_root=empty)
        self.assertEqual(code, 3)
        self.assertIn("boxsim_api.py", err)
        self.assertIn(empty, err)                                  # the message names the folder that was searched
        d = support.tmpdir("brokenapi")
        with open(os.path.join(d, "boxsim_api.py"), "w") as f:
            f.write("import no_such_module_anywhere\n")
        code, _, err = call(["list", "--lang", "en"], api_root=d)
        self.assertEqual(code, 3)
        self.assertIn("could not be loaded", err)
        with open(os.path.join(d, "boxsim_api.py"), "w") as f:
            f.write("raise RuntimeError('data file missing')\n")
        code, _, err = call(["list", "--lang", "en"], api_root=d)
        self.assertEqual(code, 3)
        self.assertIn("data file missing", err)
        with open(os.path.join(d, "boxsim_api.py"), "w") as f:
            f.write("def list_cells():\n    return []\n")
        code, _, err = call(["list", "--lang", "en"], api_root=d)
        self.assertEqual(code, 3)

    def test_not_a_terminal_and_not_plain_exits_2(self):
        support.need_api()
        with mock.patch.object(sys, "stdin", io.StringIO("")):
            code, _, err = call(["--lang", "en"])
        self.assertEqual(code, 2)
        self.assertIn("not an interactive terminal", err)

    def test_plain_option_uses_questions(self):
        support.need_api()
        with mock.patch.object(sys, "stdin", io.StringIO("q\n")):
            code, out, err = call(["--plain", "--lang", "en"])
        self.assertEqual(code, 0)
        self.assertIn("step-by-step", out)

    def test_curses_failure_falls_back_to_questions(self):
        support.need_api()
        from ui import term_curses
        if term_curses.curses is None:
            self.skipTest("no curses here")
        with mock.patch.object(sys, "stdin", io.StringIO("q\n")), mock.patch.object(term_curses, "usable", lambda: True), \
                mock.patch.object(term_curses, "run", mock.Mock(side_effect=term_curses.curses.error("no terminal"))):
            code, out, err = call(["--lang", "en"])
        self.assertEqual(code, 0)
        self.assertIn("step-by-step", out)
        self.assertIn("cannot start", err)

    def test_chinese_needs_utf8_and_the_warning_comes_once(self):
        support.need_api()
        for argv in (["list", "--lang", "zh"], ["--lang=zh", "list"], ["list", "--lang=zh"]):
            code, out, err = call(argv, utf8=False)
            self.assertEqual(code, 0)
            self.assertEqual(err.count("UTF-8"), 1, (argv, err))
            self.assertIn("Scenarios you can run", out)

    def test_utf8_check_looks_at_the_output_and_at_the_locale_of_curses(self):
        class Out(object):
            def __init__(self, enc):
                self.encoding = enc
        for out_enc, codeset, expect in (("utf-8", "UTF-8", True), ("UTF-8", "utf8", True), ("utf-8", "ANSI_X3.4-1968", False),
                                         ("ascii", "UTF-8", False), (None, "UTF-8", False)):
            with mock.patch.object(sys, "stdout", Out(out_enc)), mock.patch.object(boxsim.locale, "nl_langinfo", lambda item: codeset):
                self.assertEqual(boxsim.utf8_ok(), expect, (out_enc, codeset))

    def test_language_follows_the_environment_when_not_given(self):
        support.need_api()
        env = {k: v for k, v in os.environ.items() if k not in ("LC_ALL", "LC_MESSAGES", "LANG")}
        with mock.patch.dict(os.environ, dict(env, LANG="zh_TW.UTF-8"), clear=True):
            code, out, err = call(["list"])
            self.assertIn("可執行的情境", out)
        with mock.patch.dict(os.environ, dict(env, LANG="zh_TW.UTF-8", LC_ALL="en_US.UTF-8"), clear=True):
            code, out, err = call(["list"])
            self.assertIn("Scenarios you can run", out)
        with mock.patch.dict(os.environ, env, clear=True):
            code, out, err = call(["list"])
            self.assertIn("Scenarios you can run", out)

    def test_default_output_folder_is_boxsim_runs_in_the_start_folder(self):
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        d = support.tmpdir("start")
        os.chdir(d)
        self.assertEqual(os.path.realpath(boxsim.default_out_dir()), os.path.join(os.path.realpath(d), "boxsim_runs"))


if __name__ == "__main__":
    unittest.main()
