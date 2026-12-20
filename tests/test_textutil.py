import unittest

import support  # noqa: F401  (sets sys.path)
from ui import textutil as T


class TextUtil(unittest.TestCase):
    def test_width_counts_wide_characters_twice(self):
        self.assertEqual(T.display_width("abc"), 3)
        self.assertEqual(T.display_width("加速器"), 6)
        self.assertEqual(T.display_width("a加b"), 4)

    def test_fit_never_exceeds_the_width(self):
        for w in (0, 1, 3, 4, 5, 8, 20):
            for s in ("hello world", "加速器效益模擬器", "mixed 中文 text"):
                self.assertLessEqual(T.display_width(T.fit(s, w)), w)
                if w:
                    self.assertEqual(T.display_width(T.fit(s, w, pad=True)), w)

    def test_wrap_english_and_chinese(self):
        for text in ("one two three four five six seven eight nine ten", "這是一段很長的中文說明文字，沒有空白也要能折行顯示出來。"):
            for w in (10, 17, 30):
                lines = T.wrap(text, w)
                self.assertTrue(all(T.display_width(x) <= w for x in lines), lines)
                self.assertEqual("".join(lines).replace(" ", ""), text.replace(" ", ""))

    def test_wrap_breaks_a_long_path_after_a_slash(self):
        path = "/a/very/long/directory/name/YYYYMMDD_HHMMSS_repo-loop_8/summary.txt"
        lines = T.wrap("  summary: " + path, 40)
        self.assertTrue(all(T.display_width(x) <= 40 for x in lines), lines)
        self.assertGreaterEqual(len(lines), 2)
        self.assertEqual("".join(x.strip() for x in lines).replace("summary:", "").strip(), path)     # nothing lost, nothing added
        for x in lines[:-1]:
            self.assertTrue(x.endswith("/") or x.endswith(":"), x)                          # every cut is after a slash (or after the label)

    def test_chinese_punctuation_never_starts_a_line(self):
        text = "總時間是全部題目做完所花的時間，讀入、decode、任務是把每個 agent 的時間加總（agent 秒），不是牆鐘時間。"
        for w in range(8, 40):
            for line in T.wrap(text, w):
                self.assertNotIn(line[:1], T.NO_LINE_START, (w, line))

    def test_wrap_block_keeps_paragraphs_and_indents_continuations(self):
        self.assertEqual(T.wrap_block("aa bb\n\ncc dd", 20), ["aa bb", "", "cc dd"])
        lines = T.wrap_block("one two three four five six", 12, indent="  ")
        self.assertTrue(lines[0] and not lines[0].startswith(" "))
        self.assertTrue(all(x.startswith("  ") for x in lines[1:]))

    def test_fit_exact_never_cuts_a_wide_character_in_half(self):
        for w in range(1, 9):
            piece = T.fit_exact("加速器效益", w)
            self.assertLessEqual(T.display_width(piece), max(w, 2))


if __name__ == "__main__":
    unittest.main()
