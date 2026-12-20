import os
import unittest
from unittest import mock

import support
from ui import api as api_mod
from ui import model, plain


class Scripted(object):
    def __init__(self, answers):
        self.answers = list(answers)
        self.prompts = []
        self.lines = []

    def inp(self, prompt=""):
        self.prompts.append(prompt)
        if not self.answers:
            raise EOFError()
        a = self.answers.pop(0)
        if isinstance(a, BaseException):
            raise a
        return a

    def out(self, text=""):
        self.lines.append(text)

    def text(self):
        return "\n".join(self.lines)


class Plain(unittest.TestCase):
    def make(self, answers, lang="en", api=None, out_dir=None, can_zh=True):
        patcher = mock.patch.object(plain.shutil, "get_terminal_size", lambda fallback=(80, 24): os.terminal_size((80, 24)))
        patcher.start()
        self.addCleanup(patcher.stop)                           # an 80-column terminal, whatever the one running the tests is
        s = Scripted(answers)
        api = api or support.load_api()
        p = plain.Plain(api, lang, out_dir or support.tmpdir("plain"), inp=s.inp, out=s.out, can_zh=can_zh)
        return s, p

    def fast(self):
        api = support.load_api()
        groups = model.group_cells(api.cells())
        gi = [g["workload"] for g in groups].index(support.FAST[0])
        ai = groups[gi]["agents"].index(support.FAST[1])
        nopts = len(model.normalize_options(support.cell(api, *support.FAST)["options"]))
        return [str(gi + 1), str(ai + 1)], nopts

    def answers(self, overrides=None):
        return support.plain_answers(support.load_api(), overrides)

    def test_full_run_then_recent_then_quit(self):
        sel, nopts = self.fast()
        # run, workload, agents, keep every option (Enter), run (Enter), recent, first run, back to the menu, quit
        s, p = self.make(["1"] + sel + [""] * nopts + ["", "2", "2", "5"])
        self.assertEqual(p.main(), 0)
        t = s.text()
        for needle in ("estimate", "Run folder:", "agent-seconds", "Validation error", "Overall speedup", "Added to the recent runs"):
            self.assertIn(needle, t)
        self.assertEqual(t.count("Validation error"), 2)            # once after the run, once when the stored run was opened
        self.assertTrue(all(len(line) <= 79 for line in s.lines), [x for x in s.lines if len(x) > 79])      # every printed line fits an 80-column terminal

    def test_an_option_chosen_by_value_reaches_the_simulator(self):
        sel, nopts = self.fast()
        api = support.load_api()
        before = len(api.calls)
        # task_cores: the bad answer is refused, then "8" is taken; the other options keep their default
        names = support.option_names(api)
        first = names.index("task_cores")
        ans = [""] * first + ["x", "8"] + [""] * (len(names) - first - 1)         # the bad answer is refused, then 8 is taken for task cores
        s, p = self.make(["1"] + sel + ans + ["", "q", "5"], api=api)
        p.main()
        self.assertIn("Invalid input", s.text())
        cid, opts = api.calls[before]
        self.assertEqual(cid, "%s/%d" % support.FAST)
        self.assertEqual(opts["task_cores"], 8)
        self.assertIn("no 15-core estimate", s.text())

    def test_an_option_chosen_by_number(self):
        sel, nopts = self.fast()
        dry = support.DryApi(support.load_api(), support.real_result())
        s, p = self.make(["1"] + sel + self.answers({"task_cores": "2"}) + ["", "5"], api=dry)
        p.main()
        self.assertEqual(dry.calls[0][1]["task_cores"], 15)         # 1=8, 2=15, 3=both (the numbers are the ones the screen shows)
        self.assertIn("1=8, 2=15, 3=both", "\n".join(s.prompts))

    def test_file_option_missing_then_skipped(self):
        sel, nopts = self.fast()
        dry = support.DryApi(support.load_api(), support.real_result())
        names = support.option_names(dry.real)
        ans = [""] * len(names)
        i = names.index("ext_decode_table")
        ans = ans[:i] + ["/no/such/table.tsv", ""] + ans[i + 1:]                    # a missing file is refused, then Enter keeps the default
        s, p = self.make(["1"] + sel + ans + ["", "5"], api=dry)
        p.main()
        self.assertIn("File not found", s.text())
        self.assertIsNone(dry.calls[0][1]["ext_decode_table"])

    def test_q_and_question_mark_work_at_every_question(self):
        sel, nopts = self.fast()
        dry = support.DryApi(support.load_api(), support.real_result())
        names = support.option_names(dry.real)
        # ? at the first option question shows the help and asks again; q there cancels the run and returns to the main menu
        s, p = self.make(["1"] + sel + ["?", "q", "5"], api=dry)
        p.main()
        self.assertIn("prefill", s.text())
        self.assertEqual(dry.calls, [])
        i = names.index("ext_decode_table")
        ans = [""] * i + ["q"]                                                         # q at the file question
        s, p = self.make(["1"] + sel + ans + ["5"], api=dry)
        p.main()
        self.assertEqual(dry.calls, [])
        self.assertEqual(s.text().count("Choose a workload"), 1)
        # at the run confirmation: ? helps, other text is refused, q cancels, Enter runs
        s, p = self.make(["1"] + sel + [""] * nopts + ["?", "go", "q", "5"], api=dry)
        p.main()
        self.assertEqual(dry.calls, [])
        self.assertIn("Invalid input", s.text())
        s, p = self.make(["1"] + sel + [""] * nopts + ["go", "", "5"], api=dry)
        p.main()
        self.assertEqual(len(dry.calls), 1)

    def test_option_values_can_be_typed_as_shown_in_the_chosen_language(self):
        sel, nopts = self.fast()
        dry = support.DryApi(support.load_api(), support.real_result())
        # in Chinese the inference table is shown as 開/關; both the shown word and the English one are accepted
        for typed in ("關", "off"):
            s, p = self.make(["1"] + sel + self.answers({"inference_table": typed}) + ["", "5"], api=dry, lang="zh")
            p.main()
            self.assertEqual(dry.calls[-1][1]["inference_table"], "off", typed)

    def test_help_bad_input_odd_digits_and_q(self):
        s, p = self.make(["?", "x", "9", "\u00b2", "\u0663", "q"])           # superscript two and an Arabic-Indic three are not numbers
        self.assertEqual(p.main(), 0)
        self.assertEqual(s.text().count("Invalid input"), 4)
        self.assertIn("prefill", s.text())

    def test_q_in_a_sub_menu_goes_back_not_out(self):
        s, p = self.make(["1", "q", "1", "1", "q", "5"])
        self.assertEqual(p.main(), 0)
        self.assertGreaterEqual(s.text().count("Choose a workload"), 2)

    def test_recent_when_empty(self):
        s, p = self.make(["2", "5"])
        p.main()
        self.assertIn("No runs yet", s.text())

    def test_end_of_input_and_ctrl_c_quit_quietly(self):
        s, p = self.make([])
        self.assertEqual(p.main(), 0)
        s, p = self.make(["1", KeyboardInterrupt()])
        self.assertEqual(p.main(), 0)

    def test_chinese_and_the_utf8_guard(self):
        s, p = self.make(["3", "5"], lang="zh")
        p.main()
        self.assertIn("名詞", s.text())
        s, p = self.make(["4", "5"], lang="en", can_zh=False)           # switching to Chinese on a non-UTF-8 terminal is refused
        p.main()
        self.assertIn("not UTF-8", s.text())
        self.assertNotIn("名詞", s.text())

    def test_a_failed_run_is_told(self):
        class Bad(object):
            def list_cells(self):
                return [{"workload": "w", "agents": 4, "title": "t", "options": {}}]

            def run(self, cell, options, out_dir):
                return {"ok": False, "error": "the table is missing"}
        s, p = self.make(["1", "1", "1", "", "5"], api=api_mod.Api(Bad()))
        p.main()
        self.assertIn("The run failed", s.text())
        self.assertIn("the table is missing", s.text())

    def test_unwritable_out_dir_is_a_message(self):
        d = support.tmpdir("blocked")
        blocker = os.path.join(d, "file")
        open(blocker, "w").close()
        dry = support.DryApi(support.load_api(), support.real_result())
        sel, nopts = self.fast()
        s, p = self.make(["1"] + sel + [""] * nopts + ["", "5"], api=dry, out_dir=os.path.join(blocker, "sub"))
        p.main()
        self.assertIn("Cannot create the output folder", s.text())
        self.assertEqual(dry.calls, [])


if __name__ == "__main__":
    unittest.main()
