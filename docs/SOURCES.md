# 資料來源與引用

這個 repo 的表與時間紀錄，是讓 LLM agent 在下列題庫與專案上實際做題時量到的。

**這個 repo 不含任何題庫檔**：沒有題目說明、測試台、參考解、專案原始碼，也沒有模型寫出的答案。檔案裡只有題目的識別名稱（例如 `Prob066_edgecapture`、`57_transform_inverse_offset`）與量到的時間。要重做量測，請向各來源取得原始資料並遵守它們的授權。

使用這個 repo 的結果時，請同時引用你用到的 workload 所對應的來源（下表與文末的引用條目）。授權與引用方式以各來源自己的頁面為準；下面記的是 2026-12-20 查到的內容。

## 各 workload 用到的來源

| workload（資料夾名稱） | 來源 | 用了哪一部分 | 來源的授權 | 引用 |
|---|---|---|---|---|
| 只有 Verilog 題（`verilog-loop`） | VerilogEval v2（NVlabs/verilog-eval） | 規格轉 RTL 的題目、測試台 | MIT | [1] [2] |
| Verilog＋C++ 混合題（`verilog-cpp-loop`） | VerilogEval v2（NVlabs/verilog-eval，commit `c498220`） | 規格轉 RTL 的題目 | MIT | [1] [2] |
| 同上 | VerilogEval-v2-EXT（Hugging Face `xyjoey/VerilogEval-v2-EXT`，版本 `b2ec9ae`） | 只用到其中 VerilogEval v2 的 156 題（題目檔取自這份資料集，題目清單用了 152 題；它新增的 53 題沒有用到） | MIT | [3] |
| 同上 | ChipBench Verified（Hugging Face `chipagents/ChipBench-verified`，版本 `39a8f2b`；上游 `zhongkaiyu/ChipBench`） | Verilog 生成類 45 題，題目清單用了其中 30 題 | MIT（資料卡所記） | 來源頁沒有指定引用方式；請標示資料集名稱與網址 |
| 同上 | MultiPL-E（Hugging Face `nuprl/MultiPL-E`，版本 `28441b6`）的 `humaneval-cpp`、`mbpp-cpp` | C++ 題目與測試 | 資料卡記 MIT；程式 repo 另有「不得作為機器學習訓練資料」的 BSD 3-Clause 條款 | [4] [5] [6] |
| 修真實 C++ 專案（`repo-loop`） | Multi-SWE-bench | nlohmann/json 與 fmt 兩個專案的題目（可用的 96 題中，首輪提示 6,000 token 以內的 78 題）、對應的容器映像 | 程式 Apache-2.0；題目資料 CC0，另受各專案自己的授權約束 | [7] |
| 同上 | nlohmann/json（JSON for Modern C++） | 被修改與建置測試的專案 | MIT | [8] |
| 同上 | {fmt} | 被修改與建置測試的專案 | MIT | 來源頁沒有指定引用方式 |
| 數值運算題（`omp-loop`） | ParEval（parallelcodefoundry/ParEval，commit `9e2a9af`） | OpenMP 題目的提示格式與驅動程式，20 題；標準答案是本專案另外寫的 | MIT | [9] |
| 平行運算混合題（`omp8-loop`） | ParEval（同上） | 20 題；另外兩題（雜湊彙總、流體格點）是本專案自己寫的 | MIT | [9] |
| 記憶體受限型（`omp8mem-loop`） | ParEval（同上） | 8 題 | MIT | [9] |
| 純算力型（`omp8comp-loop`） | ParEval（同上） | 4 題；另一題（流體格點）是本專案自己寫的 | MIT | [9] |

變體資料夾（`repo-loop-a4`、`verilog-cpp-loop-mb32`、`omp8mem-byproblem`、`omp8comp-byproblem`）的來源與同名的 workload 相同。

量測時用到的工具（不在這個 repo 裡）：

| 工具 | 用途 | 授權 | 引用 |
|---|---|---|---|
| Verilator | Verilog 題的建置與模擬 | LGPL-3.0 或 Artistic-2.0 | 該專案的 `CITATION.cff`：<https://github.com/verilator/verilator> |
| Yosys | Verilog 題的合成與數 cell | ISC | 來源頁沒有指定引用方式：<https://github.com/YosysHQ/yosys> |
| llama.cpp（上游 commit `e95426f16982`，加上本專案量測用的修改） | 推論伺服器 | MIT | 來源頁沒有指定引用方式：<https://github.com/ggml-org/llama.cpp> |
| 模型 Qwen3.8-Flash-Next（GGUF，Q4_K_M 量化，分成 4 個檔） | 被量測的語言模型；這個 repo 不含模型檔 | 量化檔的發布頁標示 `qwen-community-1.0`（2026-12-22 查看） | 量化檔：<https://huggingface.co/bartowski/Qwen3.8-Flash-Next-GGUF>；原始模型：<https://huggingface.co/Qwen/Qwen3.8-Flash-Next> |
| GCC（g++、OpenMP 執行庫） | C++ 題的編譯與執行 | GPL（含執行庫例外） | — |

## 引用條目

各條目的欄位取自來源頁；原始的 BibTeX 請以來源頁為準。

```bibtex
% [1] VerilogEval v2  — https://github.com/NVlabs/verilog-eval
% （這是該專案 README 指定的條目；arXiv 頁目前的標題是
%   "Revisiting VerilogEval: A Year of Improvements in Large-Language Models for Hardware Code Generation"，分類 cs.AR）
@misc{pinckney2024revisitingverilogevalnewerllms,
  title         = {Revisiting VerilogEval: Newer LLMs, In-Context Learning, and Specification-to-RTL Tasks},
  author        = {Nathaniel Pinckney and Christopher Batten and Mingjie Liu and Haoxing Ren and Brucek Khailany},
  year          = {2024},
  eprint        = {2408.11053},
  archivePrefix = {arXiv},
  primaryClass  = {cs.SE},
  url           = {https://arxiv.org/abs/2408.11053}
}

% [2] VerilogEval v1  — https://github.com/NVlabs/verilog-eval
@inproceedings{liu2023verilogeval,
  title     = {{VerilogEval:} Evaluating Large Language Models for Verilog Code Generation},
  author    = {Liu, Mingjie and Pinckney, Nathaniel and Khailany, Brucek and Ren, Haoxing},
  booktitle = {2023 IEEE/ACM International Conference on Computer-Aided Design (ICCAD)},
  year      = {2023}
}

% [3] VerilogEval-v2-EXT  — https://huggingface.co/datasets/xyjoey/VerilogEval-v2-EXT
@misc{liu2026verisure,
  title         = {Veri-Sure: Multi-Agent RTL Code Generation with Temporal Tracing, Slicing and Formal Verification},
  author        = {Liu, Jiale and Zhou, Taiyu and Jiang, Tianqi},
  year          = {2026},
  eprint        = {2601.19747},
  archivePrefix = {arXiv},
  primaryClass  = {cs.AR},
  url           = {https://arxiv.org/abs/2601.19747}
}

% [4] MultiPL-E  — https://github.com/nuprl/MultiPL-E (CITATION.cff)
@article{cassano2023multiple,
  title   = {{MultiPL-E}: A Scalable and Polyglot Approach to Benchmarking Neural Code Generation},
  author  = {Cassano, Federico and Gouwar, John and Nguyen, Daniel and Nguyen, Sydney and Phipps-Costin, Luna and Pinckney, Donald and Yee, Ming-Ho and Zi, Yangtian and Anderson, Carolyn Jane and Feldman, Molly Q and Guha, Arjun and Greenberg, Michael and Jangda, Abhinav},
  journal = {IEEE Transactions on Software Engineering},
  year    = {2023},
  doi     = {10.1109/TSE.2023.3267446}
}

% [5] HumanEval（MultiPL-E 的 humaneval-cpp 的原題）  — https://github.com/openai/human-eval
@article{chen2021codex,
  title         = {Evaluating Large Language Models Trained on Code},
  author        = {Chen, Mark and others},
  year          = {2021},
  eprint        = {2107.03374},
  archivePrefix = {arXiv},
  primaryClass  = {cs.LG}
}

% [6] MBPP（MultiPL-E 的 mbpp-cpp 的原題）  — https://github.com/google-research/google-research/tree/master/mbpp
@misc{austin2021program,
  title         = {Program Synthesis with Large Language Models},
  author        = {Austin, Jacob and others},
  year          = {2021},
  eprint        = {2108.07732},
  archivePrefix = {arXiv}
}

% [7] Multi-SWE-bench  — https://github.com/multi-swe-bench/multi-swe-bench
@misc{zan2025multiswebench,
  title         = {Multi-SWE-bench: A Multilingual Benchmark for Issue Resolving},
  author        = {Daoguang Zan and Zhirong Huang and Wei Liu and Hanwu Chen and Linhao Zhang and Shulin Xin and Lu Chen and Qi Liu and Xiaojian Zhong and Aoyan Li and Siyao Liu and Yongsheng Xiao and Liangqiang Chen and Yuyu Zhang and Jing Su and Tianyu Liu and Rui Long and Kai Shen and Liang Xiang},
  year          = {2025},
  eprint        = {2504.02605},
  archivePrefix = {arXiv},
  primaryClass  = {cs.SE},
  url           = {https://arxiv.org/abs/2504.02605}
}

% [8] JSON for Modern C++  — https://github.com/nlohmann/json (CITATION.cff)
@software{lohmann_json,
  title   = {{JSON for Modern C++}},
  author  = {Lohmann, Niels},
  url     = {https://json.nlohmann.me},
  note    = {Source code: https://github.com/nlohmann/json},
  license = {MIT}
}

% [9] ParEval  — https://github.com/parallelcodefoundry/ParEval
@misc{nichols2024large,
  title     = {Can Large Language Models Write Parallel Code?},
  author    = {Nichols, Daniel and Davis, Joshua H. and Xie, Zhaojun and Rajaram, Arjun and Bhatele, Abhinav},
  year      = {2024},
  publisher = {Association for Computing Machinery},
  booktitle = {Proceedings of the 33rd International Symposium on High-Performance Parallel and Distributed Computing},
  series    = {HPDC '24}
}
```

## 需要留意的授權事項

- **MultiPL-E 的程式 repo 禁止把內容當作機器學習的訓練資料**。這個 repo 沒有散布它的內容。
- **ChipBench Verified 的資料卡沒有指定引用方式**，授權檔的著作權行與 VerilogEval 相同；要散布它的題目前請先看上游 `zhongkaiyu/ChipBench` 的授權。
