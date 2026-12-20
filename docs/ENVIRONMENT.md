# 量測環境

`tables/` 裡的表與時間，是在下面這個環境量到的。模擬器本身不需要這個環境：它只讀存好的表，用 Python 3 標準函式庫就能執行（見 [README](../README.md)）。

## 硬體

| 項目 | 規格 |
|---|---|
| 顯示卡 | NVIDIA RTX 4500 Ada，24 GB |
| CPU | 16 個虛擬 CPU |
| 記憶體 | 約 125 GB |

## 軟體

| 項目 | 版本 |
|---|---|
| 作業系統 | Ubuntu 24.04 |
| Python（量測用的驅動程式） | 3.12.3 |
| 編譯器 | g++ 13.3.0（Ubuntu 13.3.0-6ubuntu2~24.04.1），OpenMP 用 GCC 內建的執行庫 |
| Verilator | 5.053 devel（v5.052-647-gb1b0142e7） |
| Yosys | 0.66 |
| 推論伺服器 | llama.cpp（上游 commit `e95426f16982`，加上會記錄每一步時間的量測用修改；各格 `REC/meta.json` 記的建置編號 `6f9dfadb66` 就是這個修改版） |
| 模型 | Qwen3.8-Flash-Next，GGUF 格式，Q4_K_M 量化 |
| 真實專案的建置與測試 | 在容器裡執行 cmake 與 ctest |

各題庫與工具的出處與授權見 [SOURCES.md](SOURCES.md)。

## CPU 的分配

| 用途 | CPU |
|---|---|
| 推論伺服器 | CPU 0–7（另加顯示卡） |
| 工具呼叫（原系統，8 核） | CPU 8–15 |
| 工具單獨重跑與倍數表（15 核） | CPU 1–15 |

- 推論與工具同時在跑，各用自己的 8 顆核。
- 15 核的量測只有工具在跑，沒有推論。整個 agent 迴圈在 15 核上的時間沒有量過，是模擬器的推估。

## 推論伺服器的設定

```
-ngl 99 --n-cpu-moe 48 --jinja -c 131072 --load-mode none -np 32 -ub 512 -t 7
--moe-cache-mib 8384 -kvu --moe-cache-cpu-share 0.75 --no-cache-idle-slots -lzm on --metrics
```

- 伺服器固定在 CPU 0–7 上執行。
- `--moe-cache-cpu-share`：4、8、16 個 agent 用 0.75，32 個 agent 用 0.9。
- `-c`（上下文長度）：`repo-loop` 用 170496，其餘（含 `repo-loop-a4`）用 131072。
- `--moe-cache-mib`：`repo-loop` 用 5312，其餘用 8384。
- `repo-loop` 與 `repo-loop-a4` 另加 `--ctx-checkpoints 4 --cache-ram 0`。
- 部分 32 個 agent 的量測另設環境變數 `GGML_OP_OFFLOAD_MIN_BATCH=33`。
- 每格實際用的值記在該格的 `REC/meta.json`。

## 請求與 agent 的設定

| 項目 | 值 |
|---|---|
| 同時的 agent 數 | 4、8、16、32 |
| 溫度 | 0 |
| 思考模式 | 關 |
| 每次請求最多生成的 token | Verilog 題、混合題、真實專案：4,096；OpenMP 題：2,048 |
| 每題最多嘗試次數 | 4 |

## 各 workload 的工具設定

| workload | 工具 | 平行度 |
|---|---|---|
| `verilog-loop`、`verilog-cpp-loop` | Verilator（建置加模擬）、Yosys（合成）、g++（C++ 題） | Verilator 每次 2 個執行緒；Yosys 與 g++ 單執行緒 |
| `repo-loop` | 容器內 cmake 建置與 ctest 測試 | 建置與測試的平行數依 agent 數為 8／4／2／1（4／8／16／32 個 agent） |
| `omp-loop` | g++ 編譯後執行 OpenMP 程式 | 每個工具 2 個執行緒 |
| `omp8-loop`、`omp8mem-loop`、`omp8comp-loop` | g++ 編譯後執行 OpenMP 程式 | 每個工具 8 個執行緒 |

OpenMP 題的時間上限：計時段 90 秒、整個呼叫 150 秒、編譯 60 秒。
