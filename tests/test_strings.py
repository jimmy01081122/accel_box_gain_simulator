import os
import re
import string
import unicodedata
import unittest

import support
from ui import strings
from ui.textutil import display_width


def placeholders(text):
    return sorted(set(x[1] for x in string.Formatter().parse(text) if x[1] is not None))


class Strings(unittest.TestCase):
    def test_both_languages_have_the_same_keys(self):
        self.assertEqual(sorted(strings.S["zh"]), sorted(strings.S["en"]))

    def test_same_placeholders_in_both_languages(self):
        for k in strings.S["zh"]:
            self.assertEqual(placeholders(strings.S["zh"][k]), placeholders(strings.S["en"][k]), k)

    def test_every_text_formats(self):
        for lang in strings.LANGS:
            for k, t in strings.S[lang].items():
                vals = dict((n, 1) for n in placeholders(t))
                t.format(**vals)

    def test_every_language_listed_has_every_table(self):
        for lang in strings.LANGS:
            self.assertIn(lang, strings.S)
            self.assertIn(lang, strings.WORKLOAD_TEXT)

    def test_workload_texts_cover_the_same_workloads(self):
        self.assertEqual(sorted(strings.WORKLOAD_TEXT["zh"]), sorted(strings.WORKLOAD_TEXT["en"]))

    def test_every_workload_of_the_simulator_has_a_sentence(self):
        api = support.load_api()
        for c in api.cells():
            self.assertIn(c["workload"], strings.WORKLOAD_TEXT["en"], c["workload"])

    def test_every_option_of_the_simulator_has_a_name_and_a_description_in_both_languages(self):
        from ui import model
        api = support.load_api()
        seen = set()
        for c in api.cells():
            for o in model.normalize_options(c.get("options")):
                seen.add(o.name)
        for name in seen:
            for lang in strings.LANGS:
                self.assertIn("optname_" + name, strings.S[lang], name)
                self.assertIn("optdesc_" + name, strings.S[lang], name)

    def test_hints_and_title_fit_the_minimum_window(self):
        for lang in strings.LANGS:
            for k, t in strings.S[lang].items():
                if k.startswith("hint_"):
                    self.assertLessEqual(display_width(t), 58, (lang, k))
            self.assertLessEqual(display_width(strings.S[lang]["app_sub"]), 56, lang)
            self.assertLessEqual(display_width(strings.S[lang]["app_title"]), 56, lang)

    def test_language_from_environment(self):
        d = strings.detect_lang
        self.assertEqual(d({"LANG": "zh_TW.UTF-8"}), "zh")
        self.assertEqual(d({"LANG": "zh_CN.UTF-8"}), "zh")
        self.assertEqual(d({"LANG": "zh_HK.UTF-8"}), "zh")
        self.assertEqual(d({"LANG": "en_US.UTF-8"}), "en")
        self.assertEqual(d({"LC_ALL": "C", "LANG": "zh_TW.UTF-8"}), "en")          # LC_ALL wins
        self.assertEqual(d({"LC_MESSAGES": "zh_TW.UTF-8", "LANG": "en_US.UTF-8"}), "zh")
        self.assertEqual(d({"LC_ALL": "zh_TW.UTF-8", "LC_MESSAGES": "en_US.UTF-8"}), "zh")
        self.assertEqual(d({"LANG": "C"}), "en")
        self.assertEqual(d({}), "en")

    def test_value_label_and_option_help(self):
        self.assertEqual(strings.value_label("en", "task_cores", "both"), "both (8 and 15)")
        self.assertEqual(strings.value_label("en", "task_cores", 8), "8")
        self.assertTrue(strings.option_help("zh", "task_cores"))
        self.assertEqual(strings.option_help("en", "no_such_option"), "")


# Generic patterns only.
PATTERNS = (
    ("home folder of a person", re.compile("/ho" + "me/(?!USER\\b)")),       # /home/USER/ is the masked form and is allowed
    ("mounted drive path", re.compile("/m" + "nt/")),
    ("windows user path", re.compile("[a-zA-Z]:\\\\u" + "sers", re.I)),
    ("local install path", re.compile("/u" + "sr/local")),
    ("e-mail address", re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")),
)


def is_emoji_like(ch):
    """Emoji and pictographs: the emoji blocks, the symbol blocks that hold pictographs, and any other 'symbol, other' character."""
    cp = ord(ch)
    if 0x1F000 <= cp <= 0x1FAFF or 0x2600 <= cp <= 0x27BF or 0x2300 <= cp <= 0x23FF or 0x2B00 <= cp <= 0x2BFF or 0x25A0 <= cp <= 0x25FF:
        return True
    if cp in (0xFE0F, 0x200D, 0x20E3):
        return True
    return unicodedata.category(ch) == "So"


class Hygiene(unittest.TestCase):
    """No local absolute paths, no e-mail addresses and no emoji in boxsim.py, ui/, tests/ (with the saved screens) and docs/UI.md."""

    OWN = ("boxsim.py", "ui", "tests", os.path.join("docs", "UI.md"))

    def files(self):
        for own in self.OWN:
            path = os.path.join(support.ROOT, own)
            if os.path.isfile(path):
                yield path
                continue
            for base, dirs, names in os.walk(path):
                dirs[:] = [d for d in dirs if d not in ("__pycache__", "boxsim_runs")]
                for n in names:
                    if n.endswith((".py", ".md", ".txt", ".json", ".tsv")):
                        yield os.path.join(base, n)

    def test_scan(self):
        bad = []
        count = 0
        for p in self.files():
            count += 1
            text = open(p, encoding="utf-8").read()
            rel = os.path.relpath(p, support.ROOT)
            for label, pat in PATTERNS:
                if pat.search(text):
                    bad.append((rel, label))
            if any(is_emoji_like(c) for c in text):
                bad.append((rel, "emoji"))
        self.assertGreater(count, 10, "the scan found too few files: it is not looking at the right folder")
        self.assertEqual(bad, [])

    def test_the_patterns_do_catch_what_they_are_for(self):
        samples = {"home folder of a person": "/ho" + "me/someone/x", "mounted drive path": "/m" + "nt/c/x", "windows user path": "C:\\u" + "sers\\x",
                   "local install path": "/u" + "sr/local/bin", "e-mail address": "name" + "@" + "example.org"}
        for label, pat in PATTERNS:
            self.assertTrue(pat.search(samples[label]), label)
        self.assertFalse(PATTERNS[0][1].search("/ho" + "me/USER/data"))


if __name__ == "__main__":
    unittest.main()
