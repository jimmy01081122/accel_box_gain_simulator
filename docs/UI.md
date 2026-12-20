# Terminal interface

`boxsim.py` is the terminal front end of the simulator. It needs only Python 3 and its standard
library, runs entirely on your own machine, and never opens a network connection. It reaches the
simulator only through `boxsim_api.py` (see `docs/API.md`).

## Start

```
python3 boxsim.py                  # interactive
python3 boxsim.py --lang en        # force English (zh = Traditional Chinese)
python3 boxsim.py --plain          # step-by-step questions instead of the full-screen menu
python3 boxsim.py --out-dir DIR    # where runs and the run history are written
```

* Linux, macOS, WSL: a full-screen menu (curses).
* Native Windows, any Python without curses, a terminal of type `dumb`, or a failed start of
  curses: the same flow as numbered questions; type a number and press Enter. `--plain` forces
  this mode anywhere. When there is no terminal at all (a pipe), use `run` and `list` below.
* The interface language follows the environment: `LC_ALL`, then `LC_MESSAGES`, then `LANG`; the
  first one that is set decides (a Chinese locale gives Traditional Chinese, anything else English).
  `--lang zh|en` overrides it. Chinese needs a UTF-8 terminal; otherwise English is used.
* Minimum window: 60 columns by 16 rows. A smaller window shows a short message that the window is too small
  and recovers as soon as it is enlarged.
* Ctrl-C leaves the program from any screen, also while a run is in progress (a run cannot be
  cancelled by q: the simulator runs as a separate process and Ctrl-C stops it together with the program).

## Screens

1. **Main menu**: run a simulation, recent runs, help, switch language, quit.
2. **Workload**: one plain sentence per workload and the agent counts available for it.
3. **Agent count**: how many agents work at the same time.
4. **Scenario options**: only the options the simulator offers for that scenario are shown, with
   their defaults preselected and a sentence about the selected one:
   task cores (8 = validation only, 15 = estimate only, both), external decode table (a file, or
   none = the table of the original system), 15-core layout (shared or sleep), inference slowdown
   table (on or off), and two comparison-only options (slowdown also on the compile and check
   segments, a fixed slowdown factor).
5. **Run**: a spinner and the elapsed time. A run takes from a few seconds to several minutes,
   depending on the machine and the scenario (the real-project workload is the slowest).
6. **Result**: measured, simulated 8-core and simulated 15-core total time with its parts
   (prefill, decode, tasks) in seconds, validation error, overall speedup and speedup of the
   tasks only, the split of the speedup when the scenario has one, notes from the simulator, and
   the output files (summaries, timeline tables, timeline charts as SVG; paths relative to the
   run folder, which is shown once). A note above the table says that rows marked simulated are
   estimates, not measurements, and that only the measured row was measured.
7. **Recent runs**: the last runs of this output folder, newest first, with the options that
   differ from the defaults. The first line opens a comparison list of them (the three total
   times, validation error and overall speedup side by side); Enter on a run opens its stored result.
8. **Help**: keys and a glossary of the terms.

## Keys

| Key | Action |
| --- | --- |
| Up / Down, Home / End | move |
| Enter | select, or accept the value being typed |
| Left / Right | change the value of an option |
| 1 to 9 | select and open that item in a menu; on the options screen only move to it |
| PgUp / PgDn | scroll a long text |
| ? | help (on every screen except while typing a file name and while a run is in progress) |
| q or Esc | go back; leaves the program from the main menu (Esc cancels typing in a text field; during a run q only explains that a run cannot be cancelled) |
| m | back to the main menu (result screen) |
| Ctrl-C | leave the program |

## Non-interactive use

```
python3 boxsim.py list [--json]
python3 boxsim.py run --workload NAME --agents N [--cores 8|15|both] [--config15 shared|sleep]
                      [--infer-table on|off] [--ext-decode FILE] [--opt NAME=VALUE ...] [--json]
```

* `list` prints every scenario (workload, available agent counts) and its adjustable options with
  the allowed values.
* `run` prints the same numbers as the result screen. `--json` prints one JSON object
  (`workload`, `agents`, `options`, `run_dir`, `wall_s`, `result`) for scripts; anything the
  simulator prints itself goes to the error stream, so the JSON stays valid.
* `--opt NAME=VALUE` sets any option shown by `list` (for example `--opt infer_segments=on`).
* `--ext-decode FILE` replaces the decode table; leave it out, or give `none`, to use the table
  of the original system. The table is a TSV file with the columns `k`, `ms` and optionally `ctx`.
* Exit codes: 0 done, 1 the run failed (or its folder could not be created), 2 wrong arguments or
  unknown scenario, 3 the simulator module could not be found or loaded.

## Output files

Each run writes into its own folder under `./boxsim_runs/` (change with `--out-dir DIR`):
`<date>_<time>_<workload>_<agents>/` holds the files the simulator produces, and `history.jsonl` in
`./boxsim_runs/` is the list behind the Recent runs screen. Delete the folder to clear the history.
If the history cannot be written the result is still shown, with a note.

## Reading the numbers

* The measured row is the only measurement. Every simulated number is an estimate.
* Total time is the time until all problems are done. Prefill, decode and tasks are the times of
  all agents added up (agent-seconds), so they can add up to more than the total.
* Validation error is `(simulated 8-core - measured) / measured`. Near 0 means the simulator
  reproduces the original timeline for this scenario.
* Overall speedup: simulated 8-core total divided by simulated 15-core total (with an external
  decode table also the effect of taking decode over). Tasks-only speedup: the same ratio for the
  task part. With task cores = 8 there is no 15-core estimate and no speedup.
* Split (workloads omp8mem-loop and omp8comp-loop): the speedup as a product of three factors: 15-thread layout, inference
  slowdown removed, cores 8 to 15.

More terms are in the in-program help (`?`).

## Files of the interface

```
boxsim.py          entry point and command line
ui/                the interface (strings.py holds every text, in both languages)
tests/             repeatable tests; screen texts at 80x24 and 120x40 in tests/screens/
```

The interface talks to the simulator only through `boxsim_api.py` (`list_cells()` and `run()`).
Set `BOXSIM_API_ROOT` to use a `boxsim_api.py` from another folder.

Run the tests (they run real scenarios, so allow a few minutes): `python3 -B -I tests/run_tests.py`.
The interface was tested on Python 3.10 on Linux (WSL) only; Python 3.8 and 3.9 and macOS were not tested.
`BOXSIM_TEST_API_ROOT` names the folder with `boxsim_api.py` when it is not next to `boxsim.py`.

## Adding a language

Copy one language table in `ui/strings.py` (the interface texts and the workload sentences),
translate the values (keep the keys and the `{placeholders}`), and add the code to `LANGS`.
The test `tests/test_strings.py` checks that all tables have the same keys and placeholders.

---

## 繁體中文摘要

* 啟動：`python3 boxsim.py`。Linux／macOS／WSL 為全螢幕選單；原生 Windows、沒有 curses、終端機類型為 dumb 時自動改為逐步問答（輸入數字後按 Enter），也可用 `--plain` 強制。
* 語言：依環境變數（先看 `LC_ALL`，再 `LC_MESSAGES`，再 `LANG`；中文環境為繁體中文，其他為英文），`--lang zh|en` 可指定。
* 流程：選工作負載 → 選代理數 → 情境選項（任務核數、外部 decode 表、15 核配置、推論拖慢表）→ 執行（幾秒到數分鐘，依機器與情境而定）→ 結果。結果頁列出實測、模擬 8 核、模擬 15 核的總時間與各段（讀入、decode、任務）、驗證誤差、整體與僅任務加速比、拆分、輸出檔路徑，並註明「推估，非實測」。各段是所有 agent 時間的加總（agent 秒），可大於總時間。
* 按鍵：上下移動、Enter 選取、左右改選項值、數字跳項、`?` 說明、`q` 或 Esc 返回或離開、Ctrl-C 直接離開。
* 不互動：`python3 boxsim.py list`、`python3 boxsim.py run --workload … --agents … --cores … [--ext-decode 檔案] [--json]`。
* 每次執行的輸出放在 `./boxsim_runs/`；刪除該資料夾即清空歷史。
