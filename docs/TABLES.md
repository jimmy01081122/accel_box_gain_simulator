# Stored tables: what is in a cell folder

每個 cell（一種 workload × 一個 agent 數）在 `tables/<agents>/<workload>/`；下面是每個檔的內容與欄位，以及模擬器怎麼用它們。
欄位名稱已由 `tests/selftest.py` 對照實際檔頭檢查（表中每個只列一個欄名的列，都必須在某個 cell 的檔頭出現；欄位的意思不在檢查範圍內）。

A cell folder holds the measurement of one recording (a workload with a number of agents) and the tables built from it.
`stepsim.py closed|open|whatif` reads them. Times are seconds since the start of the measurement unless the text says otherwise.
Not every cell has every file (see the last section). The real-project cells (`repo-loop*`) also need the container-share tool model in `toolmodels/cgroup/`
(`boxsim_api.py` passes it; with `stepsim.py` directly: `--tool-model cgroup --tool-model-file toolmodels/cgroup/toolmodel.py`, and for `closed` also `--phases-solo`).

## How the simulator uses them

* **closed** (validation): each agent follows its own recorded sequence, all agents run at the same time against one simulated server. An agent sends its next request after the
  previous request and its tool calls are done. The server is simulated step by step. The time of a step comes from `step_table.json` by the kind of step
  (decode steps by the number of sequences, mixed steps by sequences and producing sequences, reading steps by the total number of tokens), each also split by context length
  (below or from 500 tokens; the default `--ctx DMP`). The pause between two server calls comes from `gaps.json`.
  Tool time = solo duration × a multiplier: in the OpenMP cells from `overlap.tsv` by the total number of tools running at the same time; in the Verilog and C++ cells from `overlap_states.tsv`
  by the numbers of running Verilator and g++ copies (Yosys from `overlap.tsv`); in the real-project cells there is no multiplier table, the container-share tool model works on `phases_solo*.tsv`.
  The result is compared with the recorded timeline. `closed` uses the 8-core solo times (`tools_solo8.tsv`) by default (`--tasks solo8`); in cells with `REC/problem_takes.tsv` it also runs a second variant in which the
  agents take problems from the shared queue (`timeline_queue.tsv`).
* The simulator reads `step_table.json`, `gaps.json` and `measured_layer.json`. `step_table.tsv` and `gap_table.tsv` are copies for reading by people, written by the same command.
* **open**: the arrival times of the requests are the recorded ones; only the server steps are simulated.
* **whatif** (estimate): prints several rows: A (recorded task times), B (8-core tool times), Bq (8-core, shared queue; only in cells with `REC/problem_takes.tsv`),
  Bp (8-core control; `omp8mem-loop`, `omp8comp-loop`), O15 (only with an external decode table), E15 (15-core tool times), E15s (15 threads per tool, sleep-wait; `omp8mem-loop`, `omp8comp-loop`),
  E16 (16-core tool times; only the Verilog and C++ cells, whose `overlap.tsv` has 16-core rows). In cells with `REC/problem_takes.tsv` every row except A and B takes the problems from the shared queue; A and B use the recorded order.
  The speedup in `results/speedup_15core.tsv` is Bq ÷ E15 (B ÷ E15 when the cell has no `problem_takes.tsv`). With `--decode-table` the decode step times are replaced by an external table.
* The stored `verify*/` folders hold outputs of closed and open runs (also `whatif/`, `closed15_*`, `*_steprec` runs, and for real-project cells `core_use*.tsv`, `task_phases*.tsv`).
  `tests/selftest.py` reruns a subset and compares byte for byte: the `verify/closed_stored` and `verify/open_stored` folders of the OpenMP cells, and `verify_break_rule/closed_original`, `closed_solo8`, `open` of
  `verilog-cpp-loop` 4, 8 and `verilog-loop` 4. The other folders are not compared: the `*_steprec` runs need the recorder's step file (not stored); the real-project folders are records only (a rerun gives slightly different numbers); `verify/closed_*` and `verify/open_*` of the Verilog and C++ cells were produced without the new-conversation-break rule and do not match a rerun (`verify_break_rule/` holds the outputs with the rule); `verify/closed15_stored` of the OpenMP cells reproduces but is not compared.

## Recorded requests and tools (`REC/`)

### `REC/requests.tsv`

One row per request (one round of one agent). Cells differ in which columns they have.

| column | meaning |
|---|---|
| `agent` | agent number, from 0 |
| `round` | round of this agent, from 0 |
| `problem` | problem identifier (the name of the task; the task text itself is not in this repository) |
| `prompt_tokens` | prompt tokens of the request |
| `gen_tokens` | generated tokens |
| `t_sent` | request sent |
| `t_first_token` | first token received |
| `t_done` | generation finished |
| `kind` | `write` (the model writes the program; a rewrite is `write` with a higher `attempt`), `fast` (OpenMP cells) or `opt` (Verilog and C++ cells); absent in the real-project cells |
| `attempt` | attempt number of the problem |
| `prompt_eval_tokens` | prompt tokens the server evaluated (the rest came from its cache) |
| `cache_tokens` | prompt tokens taken from the cache |
| `finish` | finish reason reported by the server (`stop`, `length`) |
| `slot` | empty wherever the column exists (absent in the real-project cells); the slot of each request is in `REC/slots.tsv` |
| `t_prep`, `t_written`, `t_last_token` | further times of the request (OpenMP cells and the `verilog-cpp-loop*` cells); not used by the simulator |
| `cut` | 1 if the problem was cut by the hard time limit; only `tables/32/repo-loop` has this column |

### `REC/tools.tsv`

One row per tool call. Times are those of the recorded run (inference running, tools competing for the CPU).

| column | meaning |
|---|---|
| `agent` | agent number |
| `round` | round the call belongs to |
| `seq` | number of the call within the round; calls of a round run one after the other |
| `tool` | tool kind (the multiplier tables are looked up by this name) |
| `t_start` | start of the call |
| `t_end` | end of the call |
| `exit_code` | exit code in the recorded run |
| `solo15_s` | duration alone on 15 cores: in the Verilog and C++ cells taken from a 15-core solo replay of the same call (or the median of the same tool); in `omp-loop` equal to the 8-core replay; in the other OpenMP cells the 15-thread replay |
| `solo16_s` | the same for 16 cores (Verilog and C++ cells); equal to the 8-core replay in `omp-loop`; empty in the other OpenMP cells |
| `solo15_exit`, `solo16_exit` | exit code of that solo replay (Verilog and C++ cells; a call whose solo exit code differs from `exit_code` cannot be used) |
| `cmd` | the command line (commands and file names only) |
| `stages` | stages of a real-project call, for example `configure`, `build`, `ctest`, `container_stop` |
| `timed_start_s` | start of the timed part of an OpenMP call (same clock as `t_start`) |
| `timed_end_s` | end of the timed part (same clock) |
| `run_start_s` | start of the run after the compile (same clock) |
| `threads` | threads per copy of the tool |
| `capped` | 1 if the timed part was stopped by its time limit (OpenMP cells; only used for the line that counts such calls) |
| `verdict` | result of the call's check (read for the same count) |

The Verilog and C++ cells and the OpenMP cells have further columns with details of each call (CPU times, memory, compile and run times, rounds, validity, `class`, `timed_cores`, `cores`); the simulator does not use them.

### `REC/slots.tsv`, `REC/problem_takes.tsv`

| column | meaning |
|---|---|
| `agent` | agent number |
| `round` | round (`slots.tsv` only) |
| `slot` | server slot the request of this round ran in (slots.tsv) |
| `t_monotonic_ns` | time the agent took a problem from the shared queue, nanoseconds on the recorder's monotonic clock (problem_takes.tsv) |
| `phase` | `warmup` or `measure` (problem_takes.tsv) |
| `problem` | the problem taken (problem_takes.tsv) |

### `REC/phases_solo8.tsv`, `REC/phases_solo15.tsv` (real-project cells)

Solo replay of each call in phases; the input of the container-share tool model.

| column | meaning |
|---|---|
| `agent` | agent number |
| `round` | round |
| `seq` | call number within the round |
| `idx` | phase number within the call |
| `kind` | `serial`, `rebuild` or `ctest` |
| `repo` | project of the call |
| `jobs` | parallel jobs of the phase |
| `solo_s` | duration alone |
| `cpu_s` | CPU seconds used |
| `ctest_log` | the solo test run of this phase (`REC/ctest_logs8` or `ctest_logs15`, cut to test names, order and durations) |

### `REC/meta.json`

Settings of the recorded run (run id, number of agents, server flags, time marks, limits, software versions). On stored tables the simulator reads only a few keys
(`solo_15_16_from_8`, `solo_15_from_replay`, `omp.cap_s`, `omp.call_limit_s`, `omp.compile_limit_s`, `repo_start_from_steps`, `cut_summary`); the time marks (`t0_monotonic_ns`, `t_end_monotonic_ns`) and
`offload_min_batch` are read only when a table is built from the recorder's step file. The rest is a record.

## Step and gap tables

### `step_table.tsv` (and `step_table.json`, which also holds full-precision values and the interpolation points)

Duration of one server step (one micro-batch) by kind.

| column | meaning |
|---|---|
| `class` | `D`: one token per sequence and every sequence produces output (decode), key `k=<sequences>`; `M`: one token per sequence but not every sequence produces output (mixed), key `nseq=<sequences>,out=<producing>`; `P`: reading steps with several tokens per sequence, key by total tokens. `Dctx`, `Mctx`, `Pctx`: the same cells split by context length (`ctx<500`, `ctx>=500`) |
| `key` | the cell of the table |
| `n_steps` | number of recorded steps behind the value |
| `mean_ms` | mean duration in ms; a cell with too few steps shows `(fallback ...)` or `(not split ...)` instead |

### `gap_table.tsv` (and `gaps.json`)

Pause between the last step of one server call and the first step of the next, by the number of sequences decoding in the previous call. Pauses over 0.5 s (nobody decoding, waiting for tools) are not in the table.

| column | meaning |
|---|---|
| `prev_call_decode_seqs` | number of sequences decoding in the previous call |
| `next_call_has_new_request` | `all`, `yes` or `no`: whether the next call has a request that was not in the previous one |
| `n` | number of pauses |
| `mean_ms` | mean in ms (the simulator uses the `yes`/`no` rows by default) |
| `median_ms` | median in ms |
| `p90_ms` | 90th percentile in ms |

`measured_layer.json`: step and call counts of the recorded window, used to compare the step layer of a simulation with the recording.

## Tool tables

### `overlap.tsv`: slowdown of a tool when several run at once

| column | meaning |
|---|---|
| `tool` | tool kind (OpenMP cells: classes such as `omp_num`, `omp_hash`, `omp_lbm`) |
| `cores` | 8 or 15; 16 as well in the Verilog and C++ cells |
| `copies` | number of tool calls running at the same time, all classes together |
| `mult` | duration of a call with this many running ÷ duration alone; 1 for one |
| `median_s` | median duration in seconds with this many running; given next to `mult` in the Verilog and C++ cells (`mult` = `median_s` ÷ `median_s` of one) |
| `source` | where the value came from: `measured`, `pooled` (all classes together), `interp` (between two measured counts), `from8` (15-core value copied from the 8-core measurement, `omp-loop`), `one` |
| `src_compile`, `src_startup`, `src_check` | the same for the three part multipliers |
| `basis` | the measurements behind the value (rounds and groups) or the two counts interpolated between |
| `threads` | threads of each copy; a number, or a list such as `8+7` (one number per running copy) |
| `mult_compile` | multiplier of the compile part of a call (cells with four-part multipliers) |
| `mult_startup` | multiplier of the start-up part |
| `mult_check` | multiplier of the check after the timed part |
| `seg_basis` | basis of the three part multipliers |

`overlap_part8.tsv` (8 cores, 8 threads shared among the running copies) and `overlap_sleep15.tsv` (15 cores, every copy 15 threads and sleep-wait) have the same columns; they feed the control rows Bp and E15s of `omp8mem-loop` and `omp8comp-loop`.
In `overlap_sleep15.tsv` the value for one copy is measured, not 1 (its denominator is the 15-thread solo time with the default wait).
`overlap_states.tsv` (Verilog and C++ cells): multipliers by the state of the tools running: `verilator` and `gpp` are the numbers of copies of the two tools, with `cores`, `tool`, `mult`, `mean_s` and the sample count `n`; the last columns describe the threads per copy.

### `tools_solo*.tsv`: solo durations of every call

| column | meaning |
|---|---|
| `agent` | agent number |
| `round` | round |
| `seq` | call number within the round |
| `tool` | tool kind |
| `solo8_s` | duration alone with 8 cores (the validation uses it) |
| `solo15_s` | duration alone with 15 cores (see `REC/tools.tsv` for what it is in each family) |
| `solo16_s` | duration alone with 16 cores |
| `run_start_s` | start of the run after the compile, seconds from the start of the call |
| `timed_start_s` | start of the timed part, seconds from the start of the call |
| `timed_end_s` | end of the timed part, seconds from the start of the call |
| `threads` | threads per copy |
| `cpus` | cores the replay was pinned to |

### `infer_slow.tsv` (`omp8-loop`, `omp8mem-loop`, `omp8comp-loop`)

Slowdown of a tool because inference is running at the same time (the "inference table").

| column | meaning |
|---|---|
| `tool` | tool class |
| `cores` | 8 or 15 (`omp8-loop`); only 8 in `omp8mem-loop` and `omp8comp-loop` |
| `copies` | number of tool calls running at the same time |
| `factor` | duration with inference running ÷ duration without, for the timed part |
| `source` | `measured` or `pooled` |
| `basis` | rounds and groups behind the value |
| `threads` | threads of each copy |
| `f_compile` | the same factor for the compile part (comparison only, off by default) |
| `f_startup` | the same factor for the start-up part (comparison only) |
| `f_check` | the same factor for the check part (comparison only) |
| `src_*`, `tab_*` | where each part factor came from (`src_*`: `measured` or `pooled`) and the matching cell of the table without inference (`tab_*`: `measured`, `pooled` or `one`) (`omp8mem-loop`, `omp8comp-loop`) |

## Others

| file | content |
|---|---|
| `problems.tsv` | order, agent, problem name, language and file names of the problems actually run (Verilog and C++ cells; the files are not in this repository) |
| `verify/`, `verify_break_rule/` | stored outputs of runs (`closed_summary.txt`, `timeline.tsv`, `timeline_queue.tsv`, `open_summary.txt`, `open_rounds.tsv`, ...) |
| `results/speedup_15core.tsv` | per cell the measured and simulated times, errors and speedups, for 26 of the 36 cells (not the eight `-byproblem` cells, `repo-loop-a4`, `verilog-cpp-loop-mb32`); `tests/selftest.py` compares the interface with it |

The cells outside the default list: `-byproblem` = the same OpenMP recordings with per-problem multiplier tables (comparison data); `repo-loop-a4` = a 4-agent recording of the real-project workload with one build configuration per call and server `-c 131072` (`repo-loop` at 4 agents: three build configurations per call, `-c 170496`); `verilog-cpp-loop-mb32` = a separate 32-agent recording made with the engine's default token threshold 32: its `REC/meta.json` has no `offload_min_batch` key, so the simulator takes the default 32 (`p_jump` 32 in its `step_table.json`), while `verilog-cpp-loop` at 32 agents has `offload_min_batch` 33.

Which cell has which file: `verify/` is in every cell except `tables/8/repo-loop`; `verify_break_rule/` only in `verilog-loop` 4, 8 and `verilog-cpp-loop` 4, 8, 16;
the five real-project cells (`repo-loop` 4, 8, 16, 32 and `repo-loop-a4`) have `phases_solo*.tsv` and none of `overlap*.tsv`, `tools_solo*.tsv`; `overlap_states.tsv` and `problems.tsv` only in the Verilog and C++ cells;
`REC/problem_takes.tsv` in every cell except `verilog-loop` 4, 8; `REC/slots.tsv` in every cell except `repo-loop-a4` and `verilog-cpp-loop-mb32`;
`tools_solo15.tsv` only in the 20 `omp8*` cells; `infer_slow.tsv` in `omp8-loop` (few columns), `omp8mem-loop`, `omp8comp-loop`;
`overlap_part8.tsv` and `overlap_sleep15.tsv` in `omp8mem-loop`, `omp8comp-loop` and their `-byproblem` comparison cells.
