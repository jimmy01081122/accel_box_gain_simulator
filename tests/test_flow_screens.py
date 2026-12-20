"""Scripted key presses against the full-screen interface in a virtual terminal. The flows at 80x24 and 120x40 save their screen texts
in tests/screens/ and compare them with the committed ones (numbers masked); the other tests check behaviour: what is on the screen,
what reaches the simulator, what happens on odd input."""
import os
import re
import threading
import unittest

import support
from ui import api as api_mod
from ui import model
from ui.textutil import display_width


def flow(api):
    """The whole round trip: main menu, workload, agents, options (change one and change it back), run, result (scroll), recent, compare,
    open a stored run, help (by menu and by ?), switch language, quit."""
    sel = support.select_keys(api, *support.FAST)
    to15 = support.down_to(api, "config15")
    return (["SNAP:main", sel[0], "SNAP:workloads", sel[1], "SNAP:agents", sel[2], "SNAP:options"] + to15 + ["SNAP:options_selected"] +
            support.cycle_keys(api, "config15", "sleep") + ["SNAP:options_changed"] + ["RIGHT"] + support.RUN_KEYS +      # two values: Right again is back to the default
            ["SNAP:result", "DOWN", "DOWN", "SNAP:result_scrolled", "PGDN", "SNAP:result_end", "PGUP", "HOME", "q",
             "SNAP:back_to_options", "q", "q", "q", "SNAP:main_again",
             "2", "SNAP:recent", "ENTER", "SNAP:compare", "q", "DOWN", "ENTER", "SNAP:recent_open", "q", "q",
             "3", "SNAP:help", "PGDN", "SNAP:help_page2", "q",
             "?", "SNAP:help_by_question_mark", "q",
             "4", "SNAP:main_other_language", "5"])


def line_with(text, start):
    """The first screen line that starts (after the margin) with `start`."""
    for line in text.splitlines():
        if line.strip().startswith(start):
            return line
    raise AssertionError("no line starts with %r in:\n%s" % (start, text))


class Flow(unittest.TestCase):
    def go(self, lang, h, w, prefix):
        api = support.load_api(fresh=True)          # a real run of its own, so that the run folder and the files belong together
        term, app, ended = support.run_script(flow(api), lang=lang, height=h, width=w, snap_prefix=prefix, api=api)
        self.assertFalse(ended, "the script did not reach the last key: the interface did not follow it")
        self.assertEqual(api.real_runs, 1)
        self.assertEqual(term.overflow, [], "the App drew rows that do not fit the window")
        self.assertEqual(term.screen_diffs, [])
        # the option changed on the options screen and changed back: the simulator got the defaults
        defaults = model.default_options(model.normalize_options(support.cell(api, *support.FAST)["options"]))
        self.assertEqual(api.calls, [("%s/%d" % support.FAST, defaults)])
        return dict(term.snaps)

    def test_flow_80x24_english(self):
        s = self.go("en", 24, 80, "en_80x24")
        self.assertIn("Run a simulation", s["main"])
        self.assertIn("omp8comp-loop", s["workloads"])
        self.assertIn("agents: 4 8 16 32", s["workloads"])
        self.assertIn("4 agents", s["agents"])
        self.assertIn("Task cores: [ both (8 and 15) ]", s["options"])
        self.assertIn("15-core layout: [ shared ]", s["options_selected"])
        self.assertIn("15-core layout: [ sleep ]", s["options_changed"])
        self.assertNotIn("sleep ]", s["options_selected"])
        for needle in ("estimate", "measured", "simulated 8-core", "simulated 15-core", "Prefill", "Decode", "Tasks",
                       "Validation error", "Overall speedup", "tasks only", "agent-seconds", "Split", "Run folder"):
            self.assertIn(needle, s["result"] + s["result_scrolled"] + s["result_end"], needle)
        self.assertIn("Recent runs", s["recent"])
        self.assertIn("Compare", s["recent"])
        self.assertIn("measured", s["compare"])
        self.assertIn("estimates", s["compare"])
        self.assertIn("Result:", s["recent_open"])
        self.assertIn("glossary", s["help"].lower())
        self.assertIn("prefill", s["help"])
        self.assertIn("prefill", s["help_by_question_mark"])
        self.assertIn("執行模擬", s["main_other_language"])

    def test_flow_120x40_english(self):
        s = self.go("en", 40, 120, "en_120x40")
        text = s["result"]
        for needle in ("estimate", "simulated 15-core", "Validation error", "Overall speedup", "closed_summary.txt", "timeline_E15s.tsv", "chart_sim15.svg"):
            self.assertIn(needle, text)         # everything fits on one 40-row screen: no scrolling needed
        self.assertNotIn("sleep ]", s["options"])

    def test_flow_120x40_chinese(self):
        s = self.go("zh", 40, 120, "zh_120x40")
        self.assertIn("執行模擬", s["main"])
        for needle in ("推估", "驗證誤差", "整體加速比", "模擬 15 核", "agent 秒", "拆分"):
            self.assertIn(needle, s["result"])
        self.assertIn("最近的執行", s["recent"])
        self.assertIn("名詞", s["help"])
        self.assertIn("Run a simulation", s["main_other_language"])

    def test_flow_80x24_chinese(self):
        s = self.go("zh", 24, 80, "zh_80x24")
        self.assertIn("推估", s["result"])
        self.assertIn("任務核數", s["options"])

    def test_no_saved_chinese_screen_starts_a_line_with_closing_punctuation(self):
        bad = []
        for name in sorted(os.listdir(support.SCREENS)):
            if name.startswith("zh_"):
                for n, line in enumerate(open(os.path.join(support.SCREENS, name), encoding="utf-8").read().splitlines(), 1):
                    if line.strip()[:1] and line.strip()[0] in "，。、；：！？）」』》】":
                        bad.append((name, n, line))
        self.assertEqual(bad, [])

    def test_result_numbers_sit_in_their_own_row_and_column(self):
        api = support.load_api()
        res = support.real_result(api)
        term, app, ended = support.run_script(support.select_keys(api, *support.FAST) + support.RUN_KEYS + ["SNAP:r"], api=api, height=60, width=120)
        text = dict(term.snaps)["r"]
        for r in res["rows"]:
            label = {"measured": "measured (original system)", "sim8": "simulated 8-core (validation)", "sim15": "simulated 15-core (estimate)"}.get(r["name"])
            if label:
                nums = re.findall(r"\d+\.\d", line_with(text, label)[len(label) + 1:])
                self.assertEqual(nums, ["%.1f" % r[k] for k in ("total_s", "prefill_s", "decode_s", "task_s")], r["name"])
        self.assertIn("%+.2f%%" % res["validation_error_pct"], line_with(text, "Validation error"))
        self.assertIn("%.3fx" % res["speedup_total"], line_with(text, "Overall speedup"))
        self.assertIn("%.3fx" % res["speedup_tasks"], line_with(text, "Speedup of the tasks only"))
        for fac in ("config", "release", "cores"):
            self.assertIn("%.3fx" % res["split"][fac + "_total"], text)
            self.assertIn("%.3fx" % res["split"][fac + "_tasks"], text)


class Minimum(unittest.TestCase):
    def test_every_screen_fits_the_60x16_minimum(self):
        api = support.load_api()
        for lang in ("en", "zh"):
            keys = (["SNAP:main", "?", "SNAP:help", "PGDN", "SNAP:help2", "q", "1", "SNAP:workloads", "END", "SNAP:workloads_end"] +
                    ["HOME", "q"] + support.select_keys(api, *support.FAST) + ["SNAP:options"] + support.down_to(api, "config15") + ["SNAP:options_config15"] +
                    ["END", "SNAP:options_last", "UP", "UP", "SNAP:options_up"] + support.RUN_KEYS +
                    ["SNAP:result", "PGDN", "SNAP:result_2", "PGDN", "SNAP:result_3", "END", "SNAP:result_end", "q", "q", "q", "q", "2", "SNAP:recent", "q", "5"])
            term, app, ended = support.run_script(keys, lang=lang, height=16, width=60, api=api)
            self.assertFalse(ended, lang)
            self.assertEqual(term.overflow, [], lang)                       # measured on what the App drew, before any clipping
            for name, body in term.snaps:
                self.assertEqual(len(body.splitlines()) - 1, 16, (lang, name))
            s = dict(term.snaps)
            for name in ("workloads", "options", "result", "help"):
                self.assertIn("q", s[name].splitlines()[-1], (lang, name))       # the hint row is complete: it names the q key
            self.assertIn("[", s["options_config15"])                            # the selected option row is drawn

    def test_a_long_message_never_hides_the_selected_option(self):
        api = support.load_api()
        keys = (support.select_keys(api, *support.FAST) + support.down_to(api, "ext_decode_table") + ["ENTER"] + list("/no/such/" + "d" * 300 + ".tsv") +
                ["ENTER", "SNAP:msg"])
        term, app, ended = support.run_script(keys, api=api, height=16, width=60)
        body = dict(term.snaps)["msg"]
        self.assertIn("File not found", body)
        self.assertRegex(body, r"External decode table: \[")           # the selected row is still on the screen
        self.assertEqual(term.overflow, [])


class Behaviour(unittest.TestCase):
    def test_every_workload_and_every_agent_count_can_be_chosen_by_digits(self):
        api = support.load_api()
        dry = support.DryApi(api, support.real_result(api))
        groups = model.group_cells(api.cells())
        for gi, g in enumerate(groups):
            for ai, n in enumerate(g["agents"]):
                keys = ["1", str(gi + 1), str(ai + 1), "SNAP:options"] + support.RUN_KEYS
                term, app, ended = support.run_script(keys, api=dry, height=30, width=100)
                self.assertIn("%s, %d agents" % (g["workload"], n), dict(term.snaps)["options"])
                self.assertEqual(dry.calls[-1][0], "%s/%d" % (g["workload"], n))

    def test_the_agent_count_menu_also_moves_with_the_arrow_keys(self):
        api = support.load_api()
        dry = support.DryApi(api, support.real_result(api))
        groups = model.group_cells(api.cells())
        gi = [i for i, g in enumerate(groups) if len(g["agents"]) >= 3][0]
        keys = ["1", str(gi + 1), "DOWN", "DOWN", "ENTER"] + support.RUN_KEYS
        term, app, ended = support.run_script(keys, api=dry, height=30, width=100)
        self.assertEqual(dry.calls[-1][0], "%s/%d" % (groups[gi]["workload"], groups[gi]["agents"][2]))

    def test_small_window_does_not_break_and_q_leaves(self):
        term, app, ended = support.run_script(["SNAP:small", "1", "q"], height=10, width=30, api=support.load_api())
        self.assertFalse(ended)
        self.assertIn("too small", dict(term.snaps)["small"].lower())
        self.assertTrue(app.done)

    def test_resize_in_the_middle(self):
        keys = ["1", "SIZE:12x40", "SNAP:tiny", "SIZE:24x80", "SNAP:restored", "q", "5"]
        term, app, ended = support.run_script(keys, api=support.load_api())
        self.assertFalse(ended)
        s = dict(term.snaps)
        self.assertIn("too small", s["tiny"].lower())
        self.assertIn("Choose a workload", s["restored"])

    def test_options_chosen_on_the_screen_reach_the_simulator(self):
        api = support.load_api()
        before = len(api.calls)
        keys = support.select_keys(api, *support.FAST) + support.cycle_keys(api, "task_cores", 8) + ["SNAP:opt"] + support.RUN_KEYS + ["SNAP:result"]
        term, app, ended = support.run_script(keys, api=api, height=40, width=120)
        s = dict(term.snaps)
        self.assertIn("Task cores: [ 8 ]", s["opt"])
        cid, opts = api.calls[before]
        self.assertEqual(cid, "%s/%d" % support.FAST)
        self.assertEqual(opts["task_cores"], 8)
        self.assertEqual(opts["config15"], "shared")
        self.assertIn("no 15-core estimate", s["result"])
        self.assertNotIn("simulated 15-core", s["result"])

    def test_file_option_typed_path_tail_cancel_and_set(self):
        api = support.load_api()
        dry = support.DryApi(api, support.real_result(api))
        d = support.tmpdir("tsv")
        long_dir = os.path.join(d, "a_directory_with_a_rather_long_name_to_make_the_path_longer_than_the_window", "and_another_one_below_it")
        os.makedirs(long_dir)
        f = os.path.join(long_dir, "decode_table_with_a_name_that_ends_here.tsv")
        with open(f, "w") as fh:
            fh.write("k\tms\n1\t10\n")
        typed = list(f)
        to_file = support.down_to(api, "ext_decode_table")
        keys = (support.select_keys(api, *support.FAST) + to_file + ["ENTER", "SNAP:prompt"] + typed + ["SNAP:typed", "BACKSPACE", "BACKSPACE", "SNAP:backspaced",
                "ESC", "SNAP:after_escape", "ENTER"] + list("/no/such/file.tsv") + ["ENTER", "SNAP:missing", "ENTER"] + typed + ["ENTER", "SNAP:set"] + support.RUN_KEYS)
        term, app, ended = support.run_script(keys, api=dry, height=24, width=60)
        s = dict(term.snaps)
        self.assertIn("Enter a file path", s["prompt"])
        typed_line = [x for x in s["typed"].splitlines() if x.startswith(" > ")][0]
        self.assertTrue(typed_line.rstrip().endswith("ends_here.tsv_"), typed_line)       # the end of what is typed is visible
        self.assertTrue(display_width(typed_line) <= 60)
        backspaced = [x for x in s["backspaced"].splitlines() if x.startswith(" > ")][0]
        self.assertTrue(backspaced.rstrip().endswith("ends_here.t_"), backspaced)
        self.assertIn("(not used)", s["after_escape"])                                  # Esc cancelled the typing
        self.assertIn("File not found", s["missing"])
        self.assertIn("[ ..a_name_that_ends_here.tsv ]", s["set"])        # at 60 columns the long name loses its beginning, not its end
        self.assertEqual(dry.calls[0][1]["ext_decode_table"], os.path.abspath(f))

    def test_failed_runs_are_shown_not_raised(self):
        class Bad(object):
            def list_cells(self):
                return [{"workload": "w", "agents": 4, "title": "t", "options": {}}]

            def run(self, cell, options, out_dir):
                raise RuntimeError("boom")

        class Refused(Bad):
            def run(self, cell, options, out_dir):
                return {"ok": False, "error": "the decode table has no column ms"}
        for module, needle in ((Bad(), "boom"), (Refused(), "no column ms")):
            api = api_mod.Api(module)
            term, app, ended = support.run_script(["1", "1", "1", "END", "UP", "ENTER", "SNAP:failed", "q", "q", "q", "q", "5"], api=api)
            self.assertFalse(ended)
            s = dict(term.snaps)["failed"]
            self.assertIn(needle, s)
            self.assertIn("failed", s.lower())

    def test_a_run_that_returns_the_wrong_shape_is_a_failure_screen(self):
        class Odd(object):
            def list_cells(self):
                return [{"workload": "w", "agents": 4, "title": "t", "options": {}}]

            def run(self, cell, options, out_dir):
                return {"ok": True, "rows": [5]}
        term, app, ended = support.run_script(["1", "1", "1", "END", "UP", "ENTER", "SNAP:odd", "q", "q", "q", "q", "5"], api=api_mod.Api(Odd()))
        self.assertFalse(ended)
        self.assertIn("unexpected shape", dict(term.snaps)["odd"])

    def test_ctrl_c_leaves_from_every_kind_of_screen(self):
        api = support.load_api()
        for keys in (["NOW:INTERRUPT"], ["1", "NOW:INTERRUPT"], ["?", "NOW:INTERRUPT"],
                     support.select_keys(api, *support.FAST) + ["DOWN", "ENTER", "a", "NOW:INTERRUPT"],       # while typing a file name
                     ["NOW:EOF"]):
            term, app, ended = support.run_script(keys, api=api)
            self.assertFalse(ended, keys)
            self.assertTrue(app.done, keys)

    def test_a_run_screen_shows_progress_and_q_explains_instead_of_leaving(self):
        release = threading.Event()

        class Hang(object):
            def list_cells(self):
                return [{"workload": "w", "agents": 4, "title": "t", "options": {}}]

            def run(self, cell, options, out_dir):
                release.wait(20)
                return {"ok": False, "error": "released"}
        try:
            term, app, ended = support.run_script(["1", "1", "1", "END", "UP", "ENTER", "NOW:SNAP:running", "NOW:q", "NOW:SNAP:after_q", "NOW:?",
                                                   "NOW:SNAP:after_help_key", "NOW:INTERRUPT"], api=api_mod.Api(Hang()))
        finally:
            release.set()
        self.assertFalse(ended)
        self.assertTrue(app.done)
        s = dict(term.snaps)
        self.assertIn("Running", s["running"])
        self.assertRegex(s["running"], r"\d+ s elapsed")                       # elapsed time
        self.assertIn("several minutes", s["running"])                         # how long a run can take
        self.assertNotIn("cannot be cancelled", s["running"])                  # the explanation appears only after q
        self.assertIn("cannot be cancelled", s["after_q"])                     # q is answered, not ignored
        self.assertIn("Running", s["after_help_key"])                          # ? does not open help over a run

    def test_help_by_question_mark_on_every_screen_but_typing_and_running(self):
        api = support.load_api()
        res = support.real_result(api)
        dry = support.DryApi(api, res)
        for name, keys in (("main", []), ("workloads", ["1"]), ("agents", ["1", "1"]),
                           ("options", support.select_keys(api, *support.FAST)),
                           ("result", support.select_keys(api, *support.FAST) + support.RUN_KEYS)):
            term, app, ended = support.run_script(keys + ["?", "SNAP:h"], api=dry, height=30, width=100)
            self.assertIn("glossary", dict(term.snaps)["h"].lower(), name)

    def test_esc_acts_like_q_and_odd_digit_keys_do_nothing(self):
        api = support.load_api()
        term, app, ended = support.run_script(["1", "ESC", "SNAP:main", "\u00b2", "\u2460", "\u0663", "SNAP:still_main", "ESC"], api=api)
        self.assertFalse(ended)
        s = dict(term.snaps)
        self.assertIn("Run a simulation", s["main"])
        self.assertIn("Run a simulation", s["still_main"])
        self.assertTrue(app.done)

    def test_unwritable_out_dir_shows_a_failure_screen(self):
        d = support.tmpdir("blocked")
        blocker = os.path.join(d, "file")
        open(blocker, "w").close()
        api = support.load_api()
        dry = support.DryApi(api, support.real_result(api))
        keys = support.select_keys(api, *support.FAST) + support.RUN_KEYS + ["SNAP:r"]
        term, app, ended = support.run_script(keys, api=dry, out_dir=os.path.join(blocker, "sub"), height=30, width=100)
        self.assertIn("Cannot create the output folder", dict(term.snaps)["r"])
        self.assertEqual(dry.calls, [])

    def test_history_that_cannot_be_written_is_a_note_not_a_crash(self):
        d = support.tmpdir("nohist")
        os.mkdir(os.path.join(d, "history.jsonl"))
        api = support.load_api()
        dry = support.DryApi(api, support.real_result(api))
        keys = support.select_keys(api, *support.FAST) + support.RUN_KEYS + ["END", "SNAP:r"]
        term, app, ended = support.run_script(keys, api=dry, out_dir=d, height=60, width=100)
        self.assertIn("history could not be written", dict(term.snaps)["r"])

    def test_a_damaged_history_file_still_opens_the_recent_screen(self):
        d = support.tmpdir("badhist")
        h = model.History(d)
        stale = dict(support.real_result(), files={"summary": [os.path.join(d, "no_such_run", "summary.txt")]})      # a stored run whose files were deleted
        h.add("omp8comp-loop", 4, {"task_cores": 8}, stale, os.path.join(d, "r1"), 1.0)
        res = support.real_result()
        with open(h.path, "ab") as f:
            f.write(b"\xff\xfe broken \xe5\n{\n")
            for odd in ({"workload": "omp8comp-loop", "agents": "\u00b2", "options": {}, "result": {}},         # a line a person or another tool wrote
                        {"workload": "omp8comp-loop", "agents": 4, "options": ["a"], "result": res},
                        {"workload": "omp8comp-loop", "agents": 4, "options": {}, "result": "x"},
                        {"workload": "omp8comp-loop", "agents": 4, "options": {}, "result": dict(res, rows=[1, 2])},
                        {"workload": "omp8comp-loop", "agents": 4, "options": {}, "result": dict(res, validation_error_pct="n/a")},
                        {"workload": "omp8comp-loop", "agents": 4, "options": {}, "result": dict(res, files=["a"])}):
                import json
                f.write(json.dumps(odd).encode("utf-8") + b"\n")
        term, app, ended = support.run_script(["2", "SNAP:recent", "ENTER", "SNAP:compare", "q", "DOWN", "ENTER", "SNAP:open", "END", "SNAP:open_end"], api=support.load_api(),
                                              out_dir=d, height=30, width=100)
        s = dict(term.snaps)
        self.assertIn("omp8comp-loop", s["recent"])
        self.assertEqual(s["recent"].count("omp8comp-loop"), 1)                 # only the one good line is listed
        self.assertIn("measured", s["compare"])
        self.assertIn("Result:", s["open"])
        self.assertIn("files of this run are gone", s["open_end"])
        self.assertIn("task_cores=8", s["recent"])                             # only what differs from the defaults is listed

    def test_language_switch_is_refused_without_utf8(self):
        term, app, ended = support.run_script(["4", "SNAP:x", "5"], api=support.load_api(), can_zh=False)
        s = dict(term.snaps)["x"]
        self.assertIn("not UTF-8", s)
        self.assertIn("Run a simulation", s)

    def test_runs_appear_newest_first_with_their_options_and_open_in_the_right_order(self):
        api = support.load_api()
        dry = support.DryApi(api, support.real_result(api))
        d = support.tmpdir("three")
        one = support.select_keys(api, *support.FAST)
        keys = []
        for extra in (support.cycle_keys(api, "task_cores", 8), support.cycle_keys(api, "task_cores", 15), []):
            keys += one + extra + support.RUN_KEYS + ["m"]
        keys += ["2", "SNAP:recent", "ENTER", "SNAP:compare", "q", "DOWN", "DOWN", "DOWN", "ENTER", "SNAP:third", "q", "q", "q"]
        term, app, ended = support.run_script(keys, api=dry, out_dir=d, height=40, width=120)
        s = dict(term.snaps)
        lines = [x for x in s["recent"].splitlines() if "omp8comp-loop" in x]
        self.assertEqual(len(lines), 3)
        self.assertIn("(default)", lines[0])                                       # newest first: the run with the defaults, then 15, then 8
        self.assertIn("task_cores=15", lines[1])
        self.assertIn("task_cores=8", lines[2])
        self.assertEqual(len(re.findall(r"measured \d", s["compare"])), 3)         # one line per run
        self.assertIn("task_cores=8", s["third"])                                  # the third entry is the oldest run: the options show on its result screen

    def test_only_the_last_ten_runs_are_listed(self):
        api = support.load_api()
        d = support.tmpdir("many")
        h = model.History(d)
        res = support.real_result(api)
        for i in range(13):
            h.add("omp8comp-loop", 4, {"task_cores": 8 if i % 2 else 15}, res, os.path.join(d, "r%d" % i), float(i))
        term, app, ended = support.run_script(["2", "SNAP:recent"], api=api, out_dir=d, height=40, width=120)
        self.assertEqual(len([x for x in dict(term.snaps)["recent"].splitlines() if "omp8comp-loop" in x]), 10)
        self.assertEqual(len(h.recent(10)), 10)
        self.assertEqual(h.recent(10)[0]["wall_s"], 12.0)

    def test_a_run_appears_in_the_recent_list_and_opens_with_its_files(self):
        api = support.load_api()
        keys = support.select_keys(api, *support.FAST) + support.RUN_KEYS + ["m", "2", "SNAP:recent", "DOWN", "ENTER", "SNAP:open"]
        term, app, ended = support.run_script(keys, api=api, height=60, width=120)
        s = dict(term.snaps)
        self.assertIn("omp8comp-loop", s["recent"])
        self.assertIn("(default)", s["recent"])
        self.assertNotIn("task_cores=both", s["recent"])
        self.assertIn("Run folder", s["open"])
        self.assertNotIn("files of this run are gone", s["open"])

    def test_a_stored_run_shows_the_same_options_line_as_the_fresh_one(self):
        api = support.load_api()
        keys = support.select_keys(api, *support.FAST) + support.RUN_KEYS + ["SNAP:fresh", "m", "2", "DOWN", "ENTER", "SNAP:stored"]
        term, app, ended = support.run_script(keys, api=api, height=60, width=160)
        s = dict(term.snaps)
        pick = lambda text: re.sub(r"\s+", " ", " ".join(x for x in text.splitlines() if "Options:" in x or "inference_table" in x))
        self.assertTrue(pick(s["fresh"]))
        self.assertEqual(pick(s["fresh"]), pick(s["stored"]))


if __name__ == "__main__":
    unittest.main()
