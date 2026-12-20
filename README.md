# accel_box_gain_simulator

A step-level simulator of an LLM agent loop. It replays the requests and tool calls that were recorded on a real system
(llama.cpp server, several agents working on programming problems in parallel), and estimates how much faster the whole run
would be if (a) the tools got more CPU cores, and (b) an external device took over the decode steps.
It does not run any model. The stored tables are the measurements; the simulator only schedules them.

這是一個 LLM agent 迴圈的逐步模擬器：拿原系統（llama.cpp server，多個 agent 同時做程式題）錄下的請求與工具呼叫，
推估「工具拿到更多 CPU 核」與「外接裝置接手 decode」時整段做題的時間。模擬器不跑模型；表就是量測值，模擬器只負責排程。

## Quick start

Needs Python 3 (tested with 3.10; the code is standard library only and written for 3.8+). No installation, no network, no other package.

```bash
git clone https://github.com/jimmy01081122/accel_box_gain_simulator
cd accel_box_gain_simulator

python3 -B -I tests/selftest.py                 # about 20 s: reruns stored tables and compares with the stored outputs
python3 boxsim.py                               # terminal interface (see docs/UI.md)
python3 boxsim_api.py list                      # the 26 cells you can run
python3 boxsim_api.py run omp8comp-loop/16      # one cell: validation, 15-core estimate, charts under out/omp8comp-loop_16/
```

`run` prints a JSON result. For `omp8comp-loop/16` (compute-bound OpenMP tasks, 16 agents) the validation error is −0.48 % and the
estimated speedup of the whole run with 15 instead of 8 task cores is 1.034 (tasks alone: 4.944). A cell takes from a few seconds
to about two minutes: most cells need under 25 s; the real-project cells with 8–32 agents are the slowest (about one to two minutes each; longer when several runs share the machine).

## 使用說明

### 它做什麼

一個「cell」是一次錄製：一種 workload（題組）、一個 agent 數（4、8、16、32）。每個 cell 在 `tables/<agent 數>/<workload>/`，內容：

* `REC/`：原系統的請求（每輪的讀入、生成、時間）、工具呼叫（起訖、單獨時長）、server slot、每個 agent 取題的順序；
* `step_table.json`、`gaps.json`（與給人看的 `step_table.tsv`、`gap_table.tsv`）：從原系統的步時長算出的表（一步幾 ms，依同時 decode 的序列數等）；
* `overlap*.tsv`：工具同時跑 k 份時每份放慢的倍數（8 核、15 核）；
* `verify/`、`verify_break_rule/`：存下的驗證輸出（模擬器代回原系統的結果）。

不是每個 cell 都有全部的檔；逐檔說明與哪個 cell 有什麼見 [docs/TABLES.md](docs/TABLES.md)。

模擬器 `stepsim.py` 有三個主要動作：

| 動作 | 做什麼 |
|---|---|
| `closed` | 驗證：照原系統的請求，一步一步排，工具換成 8 核的單獨時長 × 同時份數倍數；看能不能重現原來的時間軸 |
| `open` | 開環：請求的到達時刻照錄，看 server 排程有沒有重現 |
| `whatif` | 估計：工具換成 15 核的值，decode 可換成外部給的表；和同一種排法的 8 核模擬相比，得到加速倍數 |

`boxsim_api.py` 把這些包成兩個函式，介面（和終端機介面）都只呼叫它：

```python
import boxsim_api as api
cells = api.list_cells()                                   # [{id, agents, workload, title, options, ...}]
res = api.run("repo-loop/4", {"task_cores": "both"}, out_dir="out/demo")
print(res["ok"], res["validation_error_pct"], res["speedup_total"], res["speedup_tasks"])
```

每個欄位的意思、選項與錯誤處理見 [docs/API.md](docs/API.md)。

### 終端機介面

```bash
python3 boxsim.py            # 全螢幕選單（Linux、macOS、WSL；只在 Linux／WSL 測過）
python3 boxsim.py --plain    # 逐步問答；沒有 curses 的環境（例如 Windows 原生）會自動用這個
python3 boxsim.py --lang en  # 英文介面（zh＝繁體中文；預設看系統語言）
```

流程：選 workload → 選 agent 數 → 選情境選項（任務核數、外部 decode 表等）→ 執行 → 結果頁（實測、模擬 8 核、模擬 15 核的時間，驗證誤差，加速比，輸出檔位置）。「最近的執行」可以並列比較幾次結果；`?` 是說明與名詞解釋，`q` 返回，Ctrl-C 離開。

不開介面也可以用同一支程式：`python3 boxsim.py list`、`python3 boxsim.py run --workload omp8comp-loop --agents 16`（加 `--json` 輸出 JSON）。執行結果放在 `boxsim_runs/`。完整說明見 [docs/UI.md](docs/UI.md)。

### 跑一個 cell

```bash
python3 boxsim_api.py run repo-loop/4 task_cores=both --out=out/r4
python3 boxsim_api.py run omp8mem-loop/8 config15=sleep inference_table=off
```

選項依 cell 而不同（Python 的 `api.list_cells()` 與 `docs/API.md`；命令列的 `list` 只印編號與名稱）：`task_cores`（`8` 只驗證、`15` 只估計、`both`）、`config15`（15 核的兩種設定）、
`inference_table`（`omp8mem-loop`、`omp8comp-loop` 的推論放慢表，開／關）、`ext_decode_table`（外部 decode 表）等。輸出放在 `out_dir`
（命令列預設 `out/<workload>_<agent 數>/`）：模擬器的 summary、每題的時間軸 TSV、時間軸圖（`chart_original.svg`、`chart_sim8.svg`、`chart_sim15.svg`）。

直接用模擬器：

```bash
python3 -B -I stepsim.py closed --tables tables/4/omp8comp-loop --tasks solo8 --infer-slow-table stored --out out/closed
python3 -B -I stepsim.py whatif --tables tables/4/omp8comp-loop --infer-slow-table stored --out out/whatif
```

（`--infer-slow-table stored` 只用在 `omp8mem-loop`、`omp8comp-loop`：8 核的列套用推論放慢表，在 `boxsim_api.py` 是預設的設定，直接用 `stepsim.py` 要自己加這個旗標；不加就是「只算工具」的對照列（`verify/closed_stored` 就是不加的結果），數字不同。
真實專案 `repo-loop` 的 cell 另需 `--tool-model cgroup --tool-model-file toolmodels/cgroup/toolmodel.py`，`closed` 還要 `--phases-solo tables/N/repo-loop/REC/phases_solo8.tsv`（`whatif` 自己從表資料夾讀）。
用 `boxsim_api.py` 就不必自己帶這些旗標。）

### 外部 decode 表

要估計「decode 由外接裝置做」時，給一個 TSV：欄 `k`（同時 decode 的序列數）、`ms`（這一步幾 ms）、選填 `ctx`（`lo`／`hi`／`any`）；
從 1 到 agent 數的每個 k 都要有，缺的會直接停下，不補數。格式範本見 [ext_decode_table_TEMPLATE.tsv](ext_decode_table_TEMPLATE.tsv)（沒有填數字）。

```bash
python3 boxsim_api.py run omp8comp-loop/16 ext_decode_table=my_table.tsv
```

外部表只改 15 核的估計列；8 核的驗證列永遠用原系統自己的 decode 表。

### 怎麼讀輸出

* **validation_error_pct**：模擬的 8 核總時間對原系統實測的差，百分比（有 `REC/problem_takes.tsv` 的 cell 用共用題目佇列的那一列；`verilog-loop` 的 4、8 沒有，用照錄製順序的那一列）。這檢查的是模擬器本身，不是加速倍數。
  26 個預設 cell 的值從 −6.3 % 到 +9.4 %（`results/speedup_15core.tsv`）。
* **speedup_total／speedup_tasks**：8 核模擬 ÷ 15 核模擬，整段時間與工作時間（agent 秒數）。**這是估計**：15 核的整段沒有對應的實測，
  只有 8 核這一列有驗證。每個 cell 只有一次錄製，cell 之間幾個百分點的差，這份資料分不出來。
* `omp8mem-loop`、`omp8comp-loop` 的預設設定：8 核的列套用實測的「工具與推論同時跑」放慢表（只在計時段），15 核的列不套；
  `inference_table=off` 是「只算工具」的對照。`split` 把加速拆成三項（15 執行緒的排法、放掉推論放慢、核數）。
* 時間軸圖：原系統、8 核模擬、15 核模擬各一張 SVG。圖副標的「伺服器參數 moe-cache-cpu-share」是 `REC/meta.json` 的 `ratio`。
* **摘要裡的 (a)／(b)**（`closed_summary.txt`）：兩種題目分配。(a)＝每個 agent 照錄製的題目順序跑；(b)（`shared queue (b)`）＝模擬器自己從共用佇列發題（每個 agent 的第一題照錄製）。有 `REC/problem_takes.tsv` 的 cell 兩種都算，`validation_error_pct` 用 (b)。
* **摘要裡的 (rule N)**：模擬器把一個請求的 prompt 切成幾圈（server 每一圈讀的 token）時用的三條規則。規則 1：快取很低的接續請求從頭重讀時，在使用者訊息開頭斷圈（逐圈追蹤檢查點狀態）；規則 2：同一圈裡 decode 與 prompt 都照 slot 編號先後放；規則 3：每題第一個請求在第一則使用者訊息開頭斷圈。摘要第 2 行的 `(rule 3)` 後面是規則 3 的起點 token 與套用次數。`stepsim.py` 檔頭列的「規則 1／2／3」是 llama-server 一圈的處理步驟（放 token、切 ubatch、取樣），編號和這裡不同。

### 自我測試

```bash
python3 -B -I tests/selftest.py          # 快：3 個 cell，約 20 秒
python3 -B -I tests/selftest.py --full   # 全部：每個預設 cell，約 3 分鐘
```

四類檢查：(A) 從存好的表重跑 `closed`／`open`（OpenMP 型的 cell 與 Verilog 的幾個 cell），輸出檔和表旁存的驗證輸出逐位元組相同；(B) 介面對每個 cell 跑出的數字，和
`results/speedup_15core.tsv` 在表上的精度相同；(C) 錯的 cell、選項、值、不存在的 decode 表檔、命令列引數在執行前就被拒絕（一則訊息；命令列的結束碼不為 0），什麼都不跑；decode 表的內容有錯（例如不是數字）由模擬器擋下，同樣只給一行訊息、不印 traceback，但此時 8 核的驗證那一步可能已經跑過；(D) `docs/TABLES.md` 裡的欄名都在實際檔頭出現。

### 目錄

```
boxsim.py, ui/            終端機介面（docs/UI.md）
boxsim_api.py             程式介面（docs/API.md）
stepsim.py                模擬器本體（closed / open / whatif / table ...）
loopsim.py, omp8_tables.py  stepsim.py 用到的輔助程式（讀表、時間軸；OpenMP 型 workload 的表建置）
timeline_svg.py           時間軸圖
toolmodel_cgroup.py       真實專案 cell 用的工具模型；toolmodels/cgroup/ 是它讀的模型與輸入
tables/<N>/<workload>/    每個 cell 的表與時間紀錄
results/                  speedup_15core.tsv：26 個預設 cell 各一列：實測與模擬時間、誤差與加速倍數（不含 10 個變體與比較用 cell）
tests/                    自我測試（selftest.py）與介面測試（run_tests.py）
docs/                     API.md、UI.md、TABLES.md（cell 資料夾裡每個檔的欄位，與模擬器怎麼用它們）、
                          ENVIRONMENT.md（量測環境）、SOURCES.md（題庫與專案出處）、
                          workloads/（每種 workload 的特徵、時間軸圖與加速比的原因）
```

### Workload 與 cell

| 資料夾名稱 | 內容 | agent 數 |
|---|---|---|
| `verilog-loop` | 只有 Verilog 題 | 4、8 |
| `verilog-cpp-loop` | Verilog 與 C++ 混合題 | 4、8、16、32 |
| `repo-loop` | 修真實 C++ 專案：建置與測試 | 4、8、16、32 |
| `omp-loop` | OpenMP 數值運算題 | 4、8、16、32 |
| `omp8-loop` | OpenMP 混合題（每份工具 8 條執行緒） | 4、8、16、32 |
| `omp8mem-loop`、`omp8comp-loop` | `omp8-loop` 題目中的記憶體受限型、純算力型 | 4、8、16、32 |

不在預設清單、但存在的 10 個 cell：`repo-loop-a4`、`verilog-cpp-loop-mb32`、`omp8mem-byproblem` 與 `omp8comp-byproblem`（各 4 格）（比較用資料與變體；用 `python3 boxsim_api.py list --all` 列出、用 `boxsim_api.py run` 跑；終端機介面 `boxsim.py` 只列 26 個預設 cell，不能跑這幾個）。
題庫與專案的出處與引用見 [docs/SOURCES.md](docs/SOURCES.md)；量測環境見 [docs/ENVIRONMENT.md](docs/ENVIRONMENT.md)。

每種 workload 的特徵數據、時間軸與運算資源的圖、15 核加速比的原因，各有一份說明：
[verilog-loop](docs/workloads/verilog-loop.md)、[verilog-cpp-loop](docs/workloads/verilog-cpp-loop.md)、[repo-loop](docs/workloads/repo-loop.md)、[omp-loop](docs/workloads/omp-loop.md)、[omp8-loop](docs/workloads/omp8-loop.md)、[omp8mem-loop](docs/workloads/omp8mem-loop.md)、[omp8comp-loop](docs/workloads/omp8comp-loop.md)。

### 限制

* 15 核的整段時間**沒有實測**；只有 8 核的列對原系統驗證過。加速倍數是估計。
* 每個 cell 一次錄製。
* 這個 repo **沒有題庫檔、模型寫出的答案、真實專案的原始碼與完整建置／測試紀錄**。因此不能從錄製重建 cell（`stepsim.py savetables`、`table` 需要錄製；程式在，輸入不在；`rules`、`table`、`tabcheck`、`ctxcheck`、`slots` 在缺 `steprec.txt` 時印一行訊息並以非 0 結束）、不能重放題目。`closed`、`open`、`whatif`、介面與自我測試不受影響。
* 真實專案的 cell 用工具模型讀每次測試的起跑順序與時長；repo 裡的測試紀錄（`tables/N/repo-loop/REC/ctest_logs*`）只含測試的 Start 與 Test 行。
* `toolmodels/cgroup/toolmodel.py` 的 `report`、`variants`、`checks`、`oracle` 等獨立指令還需要這個 repo 沒有的量測資料（缺 `data/curve/multi-mix.tsv`，會印一行找不到檔案的訊息並以非 0 結束）；模擬器用到的部分（`curve.tsv` 與兩份測試摘錄）都在 `toolmodels/cgroup/data/`。

## 授權與引用

* 程式、測試與其預期畫面（`tests/`）、範本檔等「其餘所有檔」：MIT，見 [LICENSE](LICENSE)。
* 資料與文件：CC BY 4.0，見 [LICENSE-DATA.md](LICENSE-DATA.md)。範圍：`tables/`、`results/`、`toolmodels/` 下 `data/` 裡的資料檔、`docs/`、本 README。
* 引用方式見 [CITATION.cff](CITATION.cff)。
* 題庫與專案不在這個 repo 內，出處與各自的引用見 [docs/SOURCES.md](docs/SOURCES.md)。
