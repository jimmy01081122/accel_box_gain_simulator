import json
import os
import unittest

import support
from ui import model
from ui.textutil import display_width


class Options(unittest.TestCase):
    def test_group_cells_orders_sorts_and_skips_variants(self):
        cells = [{"workload": "b", "agents": 8}, {"workload": "a", "agents": 32}, {"workload": "a", "agents": 4},
                 {"workload": "b", "agents": 4}, {"workload": "c", "agents": 4, "in_default_list": False}]
        g = model.group_cells(cells)
        self.assertEqual([x["workload"] for x in g], ["b", "a"])
        self.assertEqual(g[0]["agents"], [4, 8])
        self.assertEqual(g[1]["agents"], [4, 32])
        self.assertIs(g[0]["cells"][8], cells[0])
        self.assertIsNone(model.find_cell(cells, "c", 4))

    def test_options_of_every_real_scenario(self):
        api = support.load_api()
        for c in api.cells():
            opts = model.normalize_options(c["options"])
            self.assertEqual(sorted(o.name for o in opts), sorted(c["options"]))
            defaults = model.default_options(opts)
            for o in opts:
                spec = c["options"][o.name]
                self.assertEqual(defaults[o.name], spec["default"], (c["id"], o.name))      # the simulator's default, not the first value
                if o.kind == "choice":
                    self.assertIn(defaults[o.name], o.values)
                    self.assertEqual(o.values, list(spec["values"]))
                else:
                    self.assertEqual(o.kind, "file")
            self.assertIsNone(model.check_options("en", c, defaults), c["id"])

    def test_a_none_value_is_a_real_choice(self):
        api = support.load_api()
        c = support.cell(api, "omp-loop", 4)
        o = [x for x in model.normalize_options(c["options"]) if x.name == "infer_slow"][0]
        self.assertEqual(o.values, [None, 1.21])
        self.assertIsNone(o.default)
        self.assertEqual(model.next_value(o, None, 1), 1.21)
        self.assertEqual(model.next_value(o, 1.21, 1), None)
        self.assertEqual(model.parse_option_value(o, "none"), None)
        self.assertEqual(model.parse_option_value(o, "1.21"), 1.21)
        self.assertEqual(model.value_text("en", o, None), "none")
        self.assertEqual(model.value_text("zh", o, 1.21), "1.21")

    def test_other_option_shapes(self):
        a = model.normalize_options({"x": [1, 2], "f": {"type": "file"}, "y": {"values": ["p", "q"], "default": "q"}})
        by = dict((o.name, o) for o in a)
        self.assertEqual(by["x"].values, [1, 2])
        self.assertEqual(by["x"].default, 1)
        self.assertEqual(by["f"].kind, "file")
        self.assertEqual(by["y"].default, "q")
        b = model.normalize_options([{"name": "z", "values": [True, False]}])
        self.assertEqual(b[0].default, True)
        self.assertEqual(model.normalize_options(None), [])

    def test_next_value_wraps_both_ways(self):
        o = model.Opt("x", "choice", [8, 15], 8)
        self.assertEqual(model.next_value(o, 8, 1), 15)
        self.assertEqual(model.next_value(o, 15, 1), 8)
        self.assertEqual(model.next_value(o, 8, -1), 15)

    def test_parse_option_value(self):
        o = model.Opt("task_cores", "choice", [8, 15, "both"], "both")
        self.assertEqual(model.parse_option_value(o, "15"), 15)
        self.assertEqual(model.parse_option_value(o, "both"), "both")
        self.assertEqual(model.parse_option_value(o, "BOTH"), "both")
        self.assertEqual(model.parse_option_value(o, "3"), "both")          # a 1-based number when it is not a value itself
        self.assertIsNone(model.parse_option_value(o, "99"))
        self.assertIsNone(model.parse_option_value(o, "\u00b2"))            # a digit-like character is not a number
        self.assertIsNone(model.parse_option_value(o, ""))

    def test_values_are_shown_in_the_interface_language(self):
        o = model.Opt("inference_table", "choice", ["on", "off"], "on")
        self.assertEqual(model.value_text("zh", o, "on"), "開")
        self.assertEqual(model.value_text("en", o, "off"), "off")
        c = model.Opt("task_cores", "choice", [8, 15, "both"], "both")
        self.assertIn("8", model.value_text("zh", c, "both"))

    def test_check_options(self):
        api = support.load_api()
        c = support.cell(api, *support.FAST)
        self.assertIsNone(model.check_options("en", c, {"task_cores": 15}))
        self.assertIn("task_cores", model.check_options("en", c, {"task_cores": 3}))
        self.assertIn("nope", model.check_options("en", c, {"nope": 1}))
        self.assertIn("missing.tsv", model.check_options("en", c, {"ext_decode_table": "missing.tsv"}))


class Results(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = support.load_api()
        cls.cell = support.cell(cls.api, *support.FAST)
        cls.dir = support.tmpdir("res")
        cls.res = cls.api.run(cls.cell, model.default_options(model.normalize_options(cls.cell["options"])), cls.dir)

    def test_the_real_result_is_valid(self):
        self.assertTrue(self.res["ok"], self.res.get("error"))
        self.assertIsNone(model.validate_result(self.res))
        self.assertEqual([r["name"] for r in self.res["rows"]][:3], ["measured", "sim8", "sim15"])

    def test_result_lines_fit_every_width_in_both_languages(self):
        for lang in ("zh", "en"):
            for w in (40, 59, 60, 80, 120):
                lines = model.result_lines(lang, "wl", 4, self.res, w, run_dir=self.dir)
                over = [t for _, t in lines if display_width(t) > w]
                self.assertEqual(over, [], (lang, w))

    def test_result_text_has_every_part_of_the_result_screen(self):
        text = "\n".join(t for _, t in model.result_lines("en", "wl", 4, self.res, 100, run_dir=self.dir))
        for needle in ("measured", "simulated 8-core", "simulated 15-core", "Prefill", "Decode", "Tasks", "Total",
                       "estimate", "Validation error", "%+.2f%%" % self.res["validation_error_pct"],
                       "Overall speedup", "tasks only", "Split", "15-thread layout", "agent-seconds", "closed_summary.txt", "chart_sim15.svg"):
            self.assertIn(needle, text)
        # the numbers shown are the numbers of the result
        for r in self.res["rows"]:
            self.assertIn("%.1f" % r["total_s"], text)
        self.assertIn("%.3fx" % self.res["speedup_total"], text)

    def test_files_are_listed_relative_to_the_run_folder(self):
        run = os.path.join(os.sep, "r", "run_1")                           # a short folder: no wrapping, exact lines
        files = {"summary": [os.path.join(run, "a", "s.txt")], "timelines": [os.path.join(run, "a", "t%d.tsv" % i) for i in range(4)] + [os.path.join(run, "b", "u.tsv")],
                 "svg": {"original": os.path.join(run, "o.svg"), "sim15": os.path.join(run, "s15.svg")}}
        res = dict(self.res, files=files)
        lines = [t for _, t in model.result_lines("en", "wl", 4, res, 100, run_dir=run)]
        self.assertIn("  Run folder: " + run, lines)
        self.assertIn("    a/s.txt", lines)
        self.assertIn("    a/  t0.tsv  t1.tsv  t2.tsv  t3.tsv", lines)           # many tables: one line per folder
        self.assertIn("    b/  u.tsv", lines)
        self.assertIn("    original system: o.svg", lines)
        self.assertIn("    simulated 15-core: s15.svg", lines)
        self.assertFalse([t for t in lines if run + os.sep in t and not t.strip().startswith("Run folder")])
        # a file outside the run folder keeps its whole path
        res = dict(self.res, files={"summary": [os.path.join(os.sep, "elsewhere", "s.txt")]})
        self.assertIn("    " + os.path.join(os.sep, "elsewhere", "s.txt"), [t for _, t in model.result_lines("en", "wl", 4, res, 100, run_dir=run)])

    def test_chinese_result_names_the_rows_in_chinese(self):
        text = "\n".join(t for _, t in model.result_lines("zh", "wl", 4, self.res, 100))
        for needle in ("實測", "模擬 8 核", "模擬 15 核", "推估", "agent 秒"):
            self.assertIn(needle, text)

    def test_eight_core_only_has_no_speedup_and_says_so(self):
        o = model.default_options(model.normalize_options(self.cell["options"]))
        o["task_cores"] = 8
        res = self.api.run(self.cell, o, support.tmpdir("c8"))
        self.assertTrue(res["ok"], res.get("error"))
        self.assertIsNone(res["speedup_total"])
        text = "\n".join(t for _, t in model.result_lines("en", "wl", 4, res, 100))
        self.assertIn("no 15-core estimate", text)
        self.assertNotIn("simulated 15-core", text)

    def test_missing_and_odd_fields_do_not_break_the_text(self):
        odd = {"ok": True, "rows": [{"name": "measured", "total_s": 1.0}, {"name": "brand_new_row", "label": "A new row", "total_s": None,
                                                                         "prefill_s": None, "decode_s": 2, "task_s": "x"}],
               "validation_error_pct": None, "speedup_total": None, "speedup_tasks": None, "split": None, "files": None, "notes": None,
               "validation": None}
        for lang in ("zh", "en"):
            lines = model.result_lines(lang, "wl", 4, odd, 60)
            self.assertTrue(all(display_width(t) <= 60 for _, t in lines))
        self.assertIn("A new row", "\n".join(t for _, t in model.result_lines("en", "wl", 4, odd, 80)))
        # a row called 'other' is just a row (it must not pick up a template from the table)
        t = "\n".join(t for _, t in model.result_lines("en", "wl", 4, {"ok": True, "rows": [{"name": "other", "total_s": 5.0}]}, 80))
        self.assertIn("other", t)

    def test_split_shapes(self):
        flat = {"config_total": 1.06, "config_tasks": 1.56, "release_total": 0.999, "release_tasks": 1.037, "cores_total": 1.053, "cores_tasks": 1.835}
        lines = model.split_lines("en", flat)
        self.assertEqual(len(lines), 3)
        self.assertIn("1.060x", lines[0])
        self.assertEqual(model.split_lines("en", None), [])
        self.assertEqual(model.split_lines("en", {"a": 1.0}), ["a: 1.000"])
        self.assertEqual(model.split_lines("en", [("a", 1.5)]), ["a: 1.500"])

    def test_validate_result(self):
        self.assertIsNotNone(model.validate_result({"ok": True, "rows": []}))
        self.assertIsNotNone(model.validate_result({"ok": True, "rows": [3]}))
        self.assertIsNotNone(model.validate_result([]))
        self.assertIsNone(model.validate_result({"ok": False, "error": "x"}))

    def test_compare_line_content(self):
        entry = {"when": "2000-01-01 00:00:00", "workload": "wl", "agents": 4, "result": self.res}
        line = model.compare_line("en", entry)
        c = support.cell(self.api, *support.FAST)
        e2 = dict(entry, workload=support.FAST[0], agents=support.FAST[1], options={"task_cores": 8, "config15": "shared"})
        self.assertIn("[task_cores=8]", model.compare_line("en", e2, self.api.cells()))        # what differs from the defaults is named
        self.assertIn("[(default)]", model.compare_line("en", dict(e2, options=model.default_options(model.normalize_options(c["options"]))), self.api.cells()))
        by = dict((r["name"], r["total_s"]) for r in self.res["rows"])
        self.assertIn("measured %.1f" % by["measured"], line)
        self.assertIn("sim15 %.1f" % by["sim15"], line)
        self.assertIn("%+.2f%%" % self.res["validation_error_pct"], line)
        self.assertIn("%.3fx" % self.res["speedup_total"], line)


class Entries(unittest.TestCase):
    def test_entry_ok_accepts_what_the_program_writes_and_refuses_the_rest(self):
        res = support.real_result()
        good = {"when": "2000-01-01 00:00:00", "workload": "omp8comp-loop", "agents": 4, "options": {"task_cores": 8}, "run_dir": "r", "wall_s": 1.5, "result": res}
        self.assertTrue(model.entry_ok(good))
        self.assertTrue(model.entry_ok(dict(good, wall_s=None)))
        for bad in ([], "x", dict(good, agents="4"), dict(good, agents=True), dict(good, workload=3), dict(good, options=["a"]), dict(good, wall_s="x"),
                    dict(good, result="x"), dict(good, result={}), dict(good, result=dict(res, rows=[1])), dict(good, result=dict(res, files=["a"])),
                    dict(good, result=dict(res, validation_error_pct="n/a")), dict(good, result=dict(res, validation=[1]))):
            self.assertFalse(model.entry_ok(bad), bad if not isinstance(bad, dict) else {k: v for k, v in bad.items() if k != "result"})


class History(unittest.TestCase):
    def test_newest_first_and_survives_damage(self):
        d = support.tmpdir("hist")
        h = model.History(d)
        res = {"ok": True, "rows": [{"name": "measured", "total_s": 1.0}]}
        for i in range(3):
            h.add("wl", 4 + i, {"a": i}, res, os.path.join(d, "r%d" % i), 1.0)
        with open(h.path, "ab") as f:
            f.write(b"not json\n")
            f.write(b"[1, 2, 3]\n")                                     # valid JSON that is not an entry
            f.write('{"when": "x", "workload": "cut \u52a0'.encode("utf-8")[:-1] + b"\n")      # cut in the middle of a character
            f.write(b"\xff\xfe\n")                                      # not UTF-8 at all
        r = h.recent(10)
        self.assertEqual([e["agents"] for e in r], [6, 5, 4])
        self.assertEqual(len(h.recent(2)), 2)
        self.assertEqual(model.History(os.path.join(d, "none")).recent(), [])

    def test_unwritable_folder_raises_oserror(self):
        d = support.tmpdir("hist2")
        blocker = os.path.join(d, "file")
        open(blocker, "w").close()
        with self.assertRaises(OSError):
            model.History(os.path.join(blocker, "sub")).add("wl", 4, {}, {"ok": True}, "r", 1.0)

    def test_run_dirs_never_collide(self):
        d = support.tmpdir("dirs")
        made = [model.make_run_dir(d, "wl", 4) for _ in range(5)]
        self.assertEqual(len(set(made)), 5)
        self.assertTrue(all(os.path.isdir(p) and os.path.isabs(p) for p in made))
        with self.assertRaises(OSError):
            blocker = os.path.join(d, "file")
            open(blocker, "w").close()
            model.make_run_dir(os.path.join(blocker, "sub"), "wl", 4)


if __name__ == "__main__":
    unittest.main()
