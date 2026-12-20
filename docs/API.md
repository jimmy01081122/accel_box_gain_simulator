# boxsim_api — programmatic interface

`boxsim_api.py` (repository root, Python 3.8+, standard library only) is the only door front ends use.
It runs the simulator `stepsim.py` on the stored tables under `tables/` and returns plain numbers.
It never edits the tables. Nothing here needs a network or a remote machine.

```python
import boxsim_api as api
cells = api.list_cells()
res = api.run("omp8comp-loop/16", {"task_cores": "both"}, out_dir="out/demo")
if res["ok"]:
    print(res["validation_error_pct"], res["speedup_total"], res["speedup_tasks"])
else:
    print(res["error"])
```

Command line for a quick look: `python3 boxsim_api.py list [--all]`, `python3 boxsim_api.py run CELL [key=value ...] [--out=DIR | --out DIR]`
(prints the result as JSON; `key=none` clears an option; no arguments = `list`; without `--out` the output goes to `out/<workload>_<agents>/`). Exit code 0 = ok; 1 = the run failed
(the `error` field; its first line is also printed on stderr); 2 = bad arguments (for example an argument without `=`, an option or `--out` given twice, an empty `--out`, a missing cell, an unknown command): a message and the usage line on stderr, nothing is run.

## `list_cells(all=False)` → list of cells

Order: workload (as listed below), then number of agents. `all=True` also lists comparison and variant cells
(`in_default_list` is false for those; a front end should show the default list only).

| field | meaning |
|---|---|
| `id` | `"<workload>/<agents>"`, e.g. `"repo-loop/8"`; the value to pass to `run` |
| `agents` | number of agents (4, 8, 16, 32; `verilog-loop` has 4 and 8 only; the variants `repo-loop-a4` and `verilog-cpp-loop-mb32` have one agent count each) |
| `workload` | workload key (table below) |
| `title` | plain-language name with the agent count, e.g. `"Compute-bound OpenMP tasks (mixed set, compute type), 16 agents"` |
| `family` | `"mult"` (tool times scaled by a table of multipliers) or `"cgroup"` (real-project builds, container-share tool model) |
| `options` | dict option name → `{values|type, default, help}`; only options that exist for this cell are listed |
| `in_default_list` | false for variants and per-problem comparison data |

Workloads: `verilog-loop` (Verilog problems only, 4 and 8 agents), `verilog-cpp-loop` (mixed Verilog and C++),
`repo-loop` (real-project build and test), `omp-loop` (OpenMP numeric tasks), `omp8-loop` (mixed OpenMP set; 8 threads per tool copy in the 8-core rows, 15 in the 15-core rows),
`omp8mem-loop` and `omp8comp-loop` (the memory-bound and the compute-bound problems of that set).
Not in the default list: `repo-loop-a4`, `verilog-cpp-loop-mb32`, `omp8mem-byproblem`, `omp8comp-byproblem` (10 cells).

### Options

| option | cells | values | meaning |
|---|---|---|---|
| `task_cores` | all | `8`, `15`, `"both"` (default `"both"`) | `8`: only the validation (replay the recording with 8-core tool times); `15`: only the estimate; `both`: both |
| `ext_decode_table` | all | `None`, or a file path | decode step times of the external device, TSV with columns `k`, `ms`, optional `ctx` (`lo`/`hi`/`any`); format in `ext_decode_table_TEMPLATE.tsv`. `None` = the original system's table (only the tool side changes). Applies to the 15-core estimate; the 8-core validation row always uses the original system's decode |
| `config15` | `omp8mem-loop`, `omp8comp-loop` (and their per-problem comparison cells) | `"shared"`, `"sleep"` | `shared` (default): 15 threads in total shared out over the running tools; `sleep`: every tool 15 threads with sleep-wait |
| `inference_table` | `omp8mem-loop`, `omp8comp-loop` | `"on"`, `"off"` | `on` (default): the measured slowdown of tools running beside inference is applied to the 8-core rows (timed segment only); `off`: tool-only comparison |
| `infer_segments` | same two | `"off"`, `"on"` | comparison only: also apply the inference factors of the compile, start-up and check segments |
| `infer_slow` | `omp-loop` | `None`, `1.21` | comparison only: one fixed inference slowdown factor on the 8-core rows |

Unknown options and values outside `values` make `run` return `ok: false` with a message; nothing is run.

## `run(cell, options=None, out_dir=None)` → result dict

`cell` is an `id` string (or a dict from `list_cells`). `out_dir` is created if needed; the simulator writes its own files below it. Default `out/<workload>_<agents>` (one folder per cell; give an explicit `out_dir` per run when you run the same cell with different options).
`run` never raises: a wrong cell, option, value or file, an `out_dir` that cannot be used, or a simulator failure gives `{"ok": False, "error": "..."}` (`rows` is empty; `cell` and `options` are filled in when they were read).

| field | meaning |
|---|---|
| `ok`, `error` | success flag; message when not ok |
| `cell`, `options` | the cell id and the options actually used (defaults filled in) |
| `rows` | list of `{name, label, total_s, prefill_s, decode_s, task_s}`; seconds. `total_s` = time until all problems are done; the other three are agent-seconds summed over the agents. In this order, when present: |
| | `measured` — the original system, as recorded |
| | `sim8` — 8-core tool times, simulator. **The validation row.** Problems come from the shared queue; `verilog-loop` 4 and 8 have no shared-queue record, there it is the recorded order (`validation.basis` says which) |
| | `sim15` — 15-core tool times, simulator (estimate; there is no measured 15-core run) |
| | `sim8_recorded_order` — like `sim8` but problems in the recorded order (second view of the validation) |
| | `control8` — 8-core tool times with the 15-thread-budget layout (control row for `split`; `omp8mem-loop`, `omp8comp-loop` and their `-byproblem` cells) |
| `validation_error_pct` | `(sim8.total_s / measured.total_s − 1) × 100`. With the default options of the 26 default cells this is the number of `results/speedup_15core.tsv` (column `sim_error_pct`), for every `task_cores` setting (real-project cells: the problems the recording cut are left out of both totals) |
| `validation` | `{basis, order_recorded, order_queue}`: error in percent for `total`, `prefill`, `decode`, `tasks` for both ways of ordering the problems. Empty when `task_cores=15` |
| `speedup_total` | `sim8.total_s / sim15.total_s` — estimated gain of the whole run when the tools get 15 cores instead of 8 (and, with an external decode table, when decode is taken over). `None` when `task_cores=8` |
| `speedup_tasks` | the same ratio for the task agent-seconds only |
| `split` | only for `omp8mem-loop`, `omp8comp-loop` and their `-byproblem` cells: the speedup divided into factors, each given for the total time and for tasks: `config_*` (15-thread layout alone), `release_*` (the inference slowdown of the tools removed: table on → off), `cores_*` (more cores; with an external decode table it also contains the effect of the external decode). With the inference table on (default, `omp8mem-loop` and `omp8comp-loop` only) the product of the three = `speedup_*`. In the `-byproblem` cells (no inference table) and with `inference_table="off"` there is no `release_*` and `config_*` × `cores_*` = `speedup_*` |
| `files` | `{summary: [...], timelines: [...], svg: {original, sim8, sim15}}` absolute paths of what the simulator wrote (summary texts, per-problem timeline TSVs, timeline charts as SVG; a chart is missing when its timeline file is) |
| `notes` | list of plain-text remarks (for example that problems cut by the recording are left out of a real-project total, or that an option has no effect with `task_cores=8`) |
| `seconds` | wall-clock time of the call |
| `api_version` | 1 |

### How to read the numbers

* `validation_error_pct` says how closely the simulator reproduces the original run on the same tool times; it is a check of the simulator, not of any speedup.
  Over the 26 cells of the default list the values run from −6.3 % to +9.4 % (table `results/speedup_15core.tsv`, column `sim_error_pct`).
* `speedup_*` are estimates from the simulator. The 15-core rows have no measured counterpart; the 8-core validation row is the only check they have.
  With the default options the speedups are the ones in `results/speedup_15core.tsv` (same values to three decimals).
* Values depend on the stored recording: one recording per cell, so small differences (a few percent) between cells are not resolved by this data.
* Real-project cells (`repo-loop`): total times leave out the problems the recording cut, as in `results/speedup_15core.tsv`; tool times come from per-call solo phases.

### Time and files

A cell takes from a few seconds to about two minutes; `repo-loop` with 8–32 agents is the slowest, about one to two minutes alone (longer when several runs share the machine). Runs are independent: different `out_dir`, any number in parallel.
The simulator is started as a child process (`python3 -B -I stepsim.py ...`) with the repository root as working directory.
