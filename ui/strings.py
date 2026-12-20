"""Every user-visible string of the interface, in one table: Traditional Chinese (zh) and English (en).

tr(lang, key, **values) returns the text; values are filled with str.format. A key missing in one language is a bug
(tests/test_strings.py checks that both languages have exactly the same keys and the same {placeholders}).
"""
import os

LANGS = ("zh", "en")

S = {
    "zh": {
        "app_title": "加速器效益模擬器",
        "app_sub": "agent 流程總時間的推估（不是實測）",
        # hints bar
        "hint_menu": "上下 移動  Enter 選取  數字 跳  ? 說明  q 離開",
        "hint_back": "上下 移動  Enter 選取  數字 跳  ? 說明  q 返回",
        "hint_options": "上下 移動  左右/Enter 改值  數字 跳  ? 說明  q 返回",
        "hint_scroll": "上下/PgUp/PgDn 捲動  ? 說明  q 返回",
        "hint_result": "上下/PgUp/PgDn 捲動  m 主選單  ? 說明  q 返回",
        "hint_running": "執行中，請稍候（Ctrl-C 離開程式）",
        "hint_text": "輸入後按 Enter（空白＝清除，Esc＝取消）",
        "too_small": "視窗太小（目前 {w}x{h}，至少需要 {minw}x{minh}）。請放大視窗，或按 q 離開。",
        # main menu
        "menu_run": "執行模擬",
        "menu_recent": "最近的執行",
        "menu_help": "說明與名詞解釋",
        "menu_lang": "切換語言（目前：中文）",
        "menu_quit": "離開",
        # workload screen
        "pick_workload": "選擇 workload（一種 agent 工作負載）",
        "agents_avail": "agent 數：{agents}",
        "pick_agents": "選擇 agent 數（workload：{workload}）",
        "agents_item": "{n} 個 agent",
        "pick_options": "情境選項（workload：{workload}，{n} 個 agent）",
        "opt_run": "執行",
        "opt_back": "返回",
        "opt_none": "（沒有可調選項）",
        "opt_file_prompt": "請輸入檔案路徑（目前：{cur}）",
        "opt_file_missing": "找不到檔案：{path}",
        "opt_file_none": "（不使用）",
        "opt_value_on": "開",
        "opt_value_off": "關",
        "opt_default": "（預設）",
        "opt_value_none": "不使用",
        "opt_help_api": "說明（模擬器提供）：{text}",
        # known option names (labels)
        "optname_task_cores": "任務核數",
        "optname_ext_decode_table": "外部 decode 表",
        "optname_config15": "15 核配置",
        "optname_inference_table": "推論拖慢表",
        "optname_infer_segments": "拖慢表也套用編譯等段",
        "optname_infer_slow": "固定推論拖慢倍數",
        "optdesc_task_cores": "8＝只做驗證（用 8 核任務時間重播紀錄）；15＝只做估算；兩者＝都做。",
        "optdesc_ext_decode_table": "外部裝置每個 token 的時間表（檔案）；不使用＝原系統自己的表。只影響 15 核估算。",
        "optdesc_config15": "共用＝15 條執行緒由同時執行的工具分攤；睡眠＝每個工具各 15 條、等待時睡眠。預設為「共用」。",
        "optdesc_inference_table": "開（預設）＝8 核列加入「工具與推論同時跑會變慢」的量測；關＝只比較工具本身。",
        "optdesc_infer_segments": "僅供比較：連編譯、啟動、檢查段也套用推論拖慢倍數。",
        "optdesc_infer_slow": "僅供比較：8 核列套用一個固定的推論拖慢倍數（預設不用）。",
        "optval_task_cores_both": "兩者都做（8 與 15）",
        "optval_config15_shared": "共用",
        "optval_config15_sleep": "睡眠",
        # running / result
        "running_title": "執行中",
        "running_what": "{workload}，{n} 個 agent",
        "running_elapsed": "已經過 {sec:.0f} 秒",
        "running_wait": "一次執行需要幾秒到數分鐘，依機器與情境而定（真實專案的 workload 最久）。",
        "running_noquit": "執行中不能取消。要離開程式請按 Ctrl-C。",
        "run_failed": "執行失敗",
        "run_failed_detail": "原因：{error}",
        "result_title": "結果：{workload}，{n} 個 agent",
        "result_estimate_note": "標示「模擬」的列是推估，不是實測；只有「實測」那一列是原系統量到的。",
        "result_opts": "選項：{opts}",
        "result_table_head": "各段時間（秒）",
        "result_parts_note": "總時間＝全部題目做完的時間；讀入、decode、任務是各 agent 時間的加總（agent 秒），不是牆鐘時間。",
        "col_name": "列",
        "col_total": "總時間",
        "col_prefill": "讀入",
        "col_decode": "decode",
        "col_task": "任務",
        "row_measured": "實測（原系統）",
        "row_sim8": "模擬 8 核（驗證列）",
        "row_sim15": "模擬 15 核（推估）",
        "row_sim8_recorded_order": "模擬 8 核（照紀錄順序）",
        "row_control8": "對照：8 核＋15 條配置",
        "rowx_generic": "{name}",
        "result_validation": "驗證誤差（模擬對實測的總時間）：{pct:+.2f}%",
        "result_validation_na": "驗證誤差：沒有（這個情境沒有可對照的實測）",
        "result_validation_order": "驗證（照紀錄順序）：總時間 {total:+.2f}%，讀入 {prefill:+.2f}%，decode {decode:+.2f}%，任務 {tasks:+.2f}%",
        "result_speedup_na": "加速比：沒有（任務核數選 8 時不估算 15 核）",
        "result_speedup_total": "整體加速比：{x:.3f}x（推估）",
        "result_speedup_tasks": "只看任務的加速比：{x:.3f}x（推估）",
        "result_split": "拆分（各項相乘＝加速比）",
        "split_config": "15 條執行緒配置",
        "split_release": "拿掉推論拖慢",
        "split_cores": "核數 8 → 15",
        "split_line": "{name}：整體 {total:.3f}x，只看任務 {tasks:.3f}x",
        "result_notes": "備註",
        "result_files": "輸出檔（路徑相對於執行資料夾）",
        "result_run_dir": "執行資料夾：{dir}",
        "file_summary": "摘要",
        "file_timelines": "時間軸",
        "file_svg": "時間軸圖（SVG）",
        "file_svg_original": "原系統",
        "file_svg_sim8": "模擬 8 核",
        "file_svg_sim15": "模擬 15 核",
        "result_seconds": "這次執行花了 {sec:.1f} 秒",
        "result_saved": "已記入最近的執行",
        # recent runs
        "recent_title": "最近的執行",
        "recent_empty": "還沒有執行紀錄。先選「執行模擬」。",
        "recent_line": "{when}  {workload}  {n} agent  {opts}",
        "recent_compare": "比較（最近 {k} 次）",
        "compare_head": "{when}  {workload} {n}  {opts}",
        "compare_cols": "  實測 {m}  模擬8核 {s8}  模擬15核 {s15}  驗證誤差 {err}  整體加速 {sp}",
        "compare_na": "—",
        "recent_open": "開啟",
        "recent_old_missing": "這筆紀錄的結果檔已不在，只顯示摘要。",
        # help
        "help_title": "說明與名詞解釋",
        "help_body": (
            "這個程式用已經存好的實測紀錄與表格，在你的機器上推估整套 agent 流程做完全部題目要花多久：任務用 15 核跑會快多少；"
            "給一張外部裝置的 decode 時間表，還可以推估由它接手 decode（逐字生成）後的時間。全部在本機計算，不連網。\n"
            "\n"
            "操作：上下鍵移動，Enter 選取，左右鍵改選項的值，數字鍵在選單裡直接選那一項（在選項頁只移到那一項），PgUp／PgDn 捲動，q 或 Esc 返回或離開，m 回主選單（結果頁），Ctrl-C 直接離開，? 看這一頁。\n"
            "\n"
            "名詞\n"
            "workload：一種 agent 工作負載，例如寫硬體描述、修 C++ 專案的錯、跑 OpenMP 數值運算。\n"
            "agent：同時工作的模型代理人數（4、8、16、32）。\n"
            "讀入（prefill）：模型先讀進 prompt 的那一段時間。\n"
            "decode：模型逐字生成答案的時間；外部加速器接手的就是這一段。\n"
            "任務：模型呼叫的工具（編譯、驗證、執行程式）跑的時間。\n"
            "總時間與各段：總時間是全部題目做完所花的時間；讀入、decode、任務是把每個 agent 的時間加總（agent 秒），所以三段相加可以大於總時間。\n"
            "實測：原系統真的量到的時間。\n"
            "模擬 8 核／模擬 15 核：照存好的紀錄重新推算，任務分別用 8 核或 15 核的單獨時間與同時執行的倍數。是推估，不是實測。\n"
            "驗證誤差：模擬 8 核的總時間對實測總時間的差，（模擬 − 實測）÷ 實測。越接近 0 代表模擬器在這個情境下越可信。\n"
            "整體加速比：模擬 8 核的總時間 ÷ 模擬 15 核的總時間；給了外部 decode 表時，也包含由外部裝置接手 decode 的效果。\n"
            "只看任務的加速比：同樣的比值，但只算任務那一段（agent 秒）。\n"
            "拆分：omp8mem-loop 與 omp8comp-loop 兩個 workload 把加速比拆成幾個因素（15 條配置、拿掉推論拖慢、核數 8 → 15；推論拖慢表關掉時沒有第二項），各項相乘等於加速比；有才顯示。\n"
            "任務核數：8＝只做驗證，15＝只做估算，兩者＝都做。\n"
            "15 核配置：15 核時每個工具份用幾條執行緒（共用＝15 條由同時執行的工具分攤；睡眠＝每份 15 條、等待時睡眠）。\n"
            "推論拖慢表：把「推論和工具同時跑時，工具會變慢」的量測加進去（預設為開）。\n"
            "外部 decode 表：外部裝置每個 token 的時間表（檔案，欄位 k、ms，可加 ctx）。不使用＝使用原系統自己的表。\n"
            "\n"
            "所有「模擬」數字都是推估；原系統實測值只有「實測」那一列。"
        ),
        # language
        "lang_now": "語言：中文",
        # errors
        "err_api_missing": "在資料夾 {detail} 找不到模擬器程式 boxsim_api.py（它應該和 boxsim.py 放在一起；也可用環境變數 BOXSIM_API_ROOT 指定資料夾）。",
        "err_api_contract": "模擬器回傳的資料格式不符：{detail}",
        "err_api_load": "模擬器程式 boxsim_api.py 載入失敗：{detail}",
        "err_bad_result": "模擬器回傳的結果格式不符（{detail}）",
        "err_run_exc": "模擬器執行時出錯：{detail}",
        "err_run_dir": "無法建立輸出資料夾（{detail}）。請用 --out-dir 指定可寫入的位置。",
        "warn_history": "注意：無法寫入執行紀錄（{detail}）；結果仍照常顯示。",
        "warn_utf8": "中文需要 UTF-8 終端機；改用英文。",
        "warn_lang_utf8": "這個終端機不是 UTF-8，無法顯示中文。",
        "err_opt_format": "--opt 要寫成 名稱=值（收到：{item}）",
        "err_no_cells": "模擬器沒有列出任何可執行的情境。",
        "err_unknown_cell": "沒有這個情境：workload={workload}，agents={agents}。可用的情境請看：python3 boxsim.py list",
        "err_bad_option": "選項 {name} 的值 {value} 不在允許值裡（{allowed}）",
        "err_unknown_option": "這個情境沒有選項 {name}（可用的選項：{allowed}）",
        "err_file_missing": "找不到檔案：{path}",
        "err_curses": "全螢幕介面無法啟動（{detail}），改用逐步問答。",
        "err_not_tty": "這不是互動終端機；請改用 python3 boxsim.py run --workload … --agents …（或 list）。",
        # plain mode
        "plain_intro": "加速器效益模擬器（逐步問答模式）。輸入 q 返回上一層（主選單裡是離開），輸入 ? 看說明。",
        "plain_pick": "請輸入編號（q 離開，? 說明）：",
        "plain_pick_back": "請輸入編號（q 返回，? 說明）：",
        "plain_bad": "輸入無效，請重來。",
        "plain_option_keep": "{label}［目前 {cur}］可選：{allowed}。輸入值或編號，Enter＝不變：",
        "plain_run_ask": "按 Enter 開始執行，輸入 q 取消，? 說明：",
        "plain_running": "執行中…",
        "plain_done": "完成。",
        "plain_again": "Enter 回到主選單，q 離開：",
        # cli
        "cli_list_head": "可執行的情境（workload、agent 數、可調選項）",
        "cli_list_opts": "可調選項：",
        "cli_run_header": "{workload}，{n} 個 agent",
        "cli_opts_line": "選項：{opts}",
        "cli_exit_failed": "執行失敗：{error}",
        "cli_help_desc": "加速器效益模擬器：選情境、執行、看結果。不加子命令＝互動介面。",
        "cli_h_lang": "介面語言（預設依環境變數；不是中文環境就用英文）",
        "cli_h_outdir": "執行結果與執行紀錄放的資料夾（預設 ./boxsim_runs）",
        "cli_h_plain": "用逐步問答，不用全螢幕介面",
        "cli_h_list": "列出可執行的情境與可調選項",
        "cli_h_run": "執行一個情境並印出結果",
        "cli_h_json": "以 JSON 輸出",
        "cli_h_workload": "workload 名稱（list 可看）",
        "cli_h_agents": "agent 數",
        "cli_h_cores": "任務核數：8、15 或 both",
        "cli_h_config15": "15 核配置：shared 或 sleep",
        "cli_h_infer": "推論拖慢表：on 或 off",
        "cli_h_ext": "外部 decode 表檔案（不給＝原系統的表）",
        "cli_h_opt": "其他選項，寫成 名稱=值（可重複；名稱見 list）",
    },
    "en": {
        "app_title": "Accelerator box gain simulator",
        "app_sub": "Estimated total time of the agent flow (not measured)",
        "hint_menu": "Up/Down move  Enter select  digit jump  ? help  q quit",
        "hint_back": "Up/Down move  Enter select  digit jump  ? help  q back",
        "hint_options": "Up/Down move  Left/Right/Enter change  ? help  q back",
        "hint_scroll": "Up/Down/PgUp/PgDn scroll  ? help  q back",
        "hint_result": "Up/Down/PgUp/PgDn scroll  m main menu  ? help  q back",
        "hint_running": "Running, please wait (Ctrl-C leaves the program)",
        "hint_text": "Type, then Enter (empty = clear, Esc = cancel)",
        "too_small": "Window too small (now {w}x{h}, need at least {minw}x{minh}). Enlarge it, or press q to quit.",
        "menu_run": "Run a simulation",
        "menu_recent": "Recent runs",
        "menu_help": "Help and glossary",
        "menu_lang": "Switch language (now: English)",
        "menu_quit": "Quit",
        "pick_workload": "Choose a workload (a kind of agent work)",
        "agents_avail": "agents: {agents}",
        "pick_agents": "Choose the number of agents (workload: {workload})",
        "agents_item": "{n} agents",
        "pick_options": "Scenario options (workload: {workload}, {n} agents)",
        "opt_run": "Run",
        "opt_back": "Back",
        "opt_none": "(no adjustable options)",
        "opt_file_prompt": "Enter a file path (now: {cur})",
        "opt_file_missing": "File not found: {path}",
        "opt_file_none": "(not used)",
        "opt_value_on": "on",
        "opt_value_off": "off",
        "opt_default": "(default)",
        "opt_value_none": "none",
        "opt_help_api": "Simulator help: {text}",
        "optname_task_cores": "Task cores",
        "optname_ext_decode_table": "External decode table",
        "optname_config15": "15-core layout",
        "optname_inference_table": "Inference slowdown table",
        "optname_infer_segments": "Slowdown also on compile etc.",
        "optname_infer_slow": "Fixed inference slowdown",
        "optdesc_task_cores": "8 = validation only (replay the recording with 8-core task times); 15 = estimate only; both = both.",
        "optdesc_ext_decode_table": "Time per token of the external device (a file); none = the original system's own table. Affects the 15-core estimate only.",
        "optdesc_config15": "shared = 15 threads in total shared out over the tools that run at once; sleep = every tool gets 15 threads and sleeps while waiting. The default is shared.",
        "optdesc_inference_table": "on (default) = the measured slowdown of tools running beside inference is applied to the 8-core rows; off = tool-only comparison.",
        "optdesc_infer_segments": "Comparison only: also apply the inference factors to the compile, start-up and check segments.",
        "optdesc_infer_slow": "Comparison only: one fixed inference slowdown factor on the 8-core rows (the default has none).",
        "optval_task_cores_both": "both (8 and 15)",
        "optval_config15_shared": "shared",
        "optval_config15_sleep": "sleep",
        "running_title": "Running",
        "running_what": "{workload}, {n} agents",
        "running_elapsed": "{sec:.0f} s elapsed",
        "running_wait": "One run takes from a few seconds to several minutes, depending on the machine and the scenario (the real-project workload is the slowest).",
        "running_noquit": "A run cannot be cancelled. Press Ctrl-C to leave the program.",
        "run_failed": "The run failed",
        "run_failed_detail": "Reason: {error}",
        "result_title": "Result: {workload}, {n} agents",
        "result_estimate_note": "Rows marked simulated are estimates, not measurements; only the measured row was measured on the original system.",
        "result_opts": "Options: {opts}",
        "result_table_head": "Time per part (seconds)",
        "result_parts_note": "Total = time until all problems are done; prefill, decode and tasks are the times of all agents added up (agent-seconds), not wall-clock time.",
        "col_name": "Row",
        "col_total": "Total",
        "col_prefill": "Prefill",
        "col_decode": "Decode",
        "col_task": "Tasks",
        "row_measured": "measured (original system)",
        "row_sim8": "simulated 8-core (validation)",
        "row_sim15": "simulated 15-core (estimate)",
        "row_sim8_recorded_order": "sim. 8-core, recorded order",
        "row_control8": "control: 8-core, 15-thread layout",
        "rowx_generic": "{name}",
        "result_validation": "Validation error (simulated vs measured total time): {pct:+.2f}%",
        "result_validation_na": "Validation error: none (this scenario has no measurement to compare with)",
        "result_validation_order": "Validation (recorded order): total {total:+.2f}%, prefill {prefill:+.2f}%, decode {decode:+.2f}%, tasks {tasks:+.2f}%",
        "result_speedup_na": "Speedup: none (no 15-core estimate when task cores = 8)",
        "result_speedup_total": "Overall speedup: {x:.3f}x (estimate)",
        "result_speedup_tasks": "Speedup of the tasks only: {x:.3f}x (estimate)",
        "result_split": "Split (the factors multiply to the speedup)",
        "split_config": "15-thread layout",
        "split_release": "inference slowdown removed",
        "split_cores": "cores 8 -> 15",
        "split_line": "{name}: overall {total:.3f}x, tasks only {tasks:.3f}x",
        "result_notes": "Notes",
        "result_files": "Output files (paths relative to the run folder)",
        "result_run_dir": "Run folder: {dir}",
        "file_summary": "summary",
        "file_timelines": "timelines",
        "file_svg": "timeline chart (SVG)",
        "file_svg_original": "original system",
        "file_svg_sim8": "simulated 8-core",
        "file_svg_sim15": "simulated 15-core",
        "result_seconds": "This run took {sec:.1f} s",
        "result_saved": "Added to the recent runs",
        "recent_title": "Recent runs",
        "recent_empty": "No runs yet. Choose Run a simulation first.",
        "recent_line": "{when}  {workload}  {n} agents  {opts}",
        "recent_compare": "Compare (last {k} runs)",
        "compare_head": "{when}  {workload} {n}  {opts}",
        "compare_cols": "  measured {m}  sim8 {s8}  sim15 {s15}  validation error {err}  overall speedup {sp}",
        "compare_na": "-",
        "recent_open": "Open",
        "recent_old_missing": "The result files of this run are gone; only the summary is shown.",
        "help_title": "Help and glossary",
        "help_body": (
            "This program uses stored measurement records and tables to estimate, on your own machine, how long the whole agent flow takes "
            "to finish all its problems: how much faster it gets with the tools on 15 cores, and, if you give it a decode-time table of an external device, "
            "with that device taking over decode (token-by-token generation). Everything is computed locally; it never goes online.\n"
            "\n"
            "Keys: Up/Down move, Enter selects, Left/Right change an option value, a digit selects that item in a menu (on the options screen it only moves there), PgUp/PgDn scroll, q or Esc goes back or quits, m returns to the main menu (result page), Ctrl-C leaves at once, ? shows this page.\n"
            "\n"
            "Terms\n"
            "workload: a kind of agent work, for example writing hardware descriptions, fixing bugs in a C++ project, or running OpenMP numerical code.\n"
            "agents: the number of model agents working at the same time (4, 8, 16, 32).\n"
            "prefill: the time the model spends reading the prompt before it answers.\n"
            "decode: the time the model spends generating the answer token by token; this is the part the external device takes over.\n"
            "tasks: the time the tools the model calls (compile, check, run a program) take.\n"
            "total and parts: the total is the time until all problems are done; prefill, decode and tasks add up the time of every agent (agent-seconds), so the three parts can add up to more than the total.\n"
            "measured: the time really measured on the original system.\n"
            "simulated 8-core / 15-core: recomputed from the stored records, with the tasks taking their solo time on 8 or 15 cores times the slowdown of running together. An estimate, not a measurement.\n"
            "validation error: how far the simulated 8-core total time is from the measured total time, (simulated - measured) / measured. The closer to 0, the more the simulator can be trusted for this scenario.\n"
            "overall speedup: the simulated 8-core total time divided by the simulated 15-core total time; with an external decode table it also includes that device taking over decode.\n"
            "speedup of the tasks only: the same ratio for the task part alone (agent-seconds).\n"
            "split: for the workloads omp8mem-loop and omp8comp-loop the speedup is split into factors (15-thread layout, inference slowdown removed, cores 8 to 15; without the inference slowdown table there is no second one) that multiply to the speedup; shown only when available.\n"
            "task cores: 8 = validation only, 15 = estimate only, both = both.\n"
            "15-core layout: how many threads each tool copy uses on 15 cores (shared = 15 in total shared out over the tools that run at once; sleep = 15 per tool, sleeping while they wait).\n"
            "inference slowdown table: adds the measured effect that tools run slower while inference runs beside them (the default is on).\n"
            "external decode table: a file (columns k, ms, optional ctx) with the time per token of the external device. None = the original system's own table.\n"
            "\n"
            "Every simulated number is an estimate; the only measured values are in the measured row."
        ),
        "lang_now": "Language: English",
        "err_api_missing": "The simulator module boxsim_api.py was not found in the folder {detail} (it belongs next to boxsim.py; the environment variable BOXSIM_API_ROOT can name another folder).",
        "err_api_contract": "The simulator returned data in an unexpected shape: {detail}",
        "err_api_load": "The simulator module boxsim_api.py could not be loaded: {detail}",
        "err_bad_result": "The simulator returned a result in an unexpected shape ({detail})",
        "err_run_exc": "The simulator failed while running: {detail}",
        "err_run_dir": "Cannot create the output folder ({detail}). Use --out-dir to point at a writable place.",
        "warn_history": "Note: the run history could not be written ({detail}); the result is shown as usual.",
        "warn_utf8": "Chinese text needs a UTF-8 terminal; using English.",
        "warn_lang_utf8": "This terminal is not UTF-8, so Chinese cannot be shown.",
        "err_opt_format": "--opt must be written NAME=VALUE (got: {item})",
        "err_no_cells": "The simulator lists no scenario to run.",
        "err_unknown_cell": "No such scenario: workload={workload}, agents={agents}. See the available ones with: python3 boxsim.py list",
        "err_bad_option": "Option {name}: value {value} is not one of the allowed values ({allowed})",
        "err_unknown_option": "This scenario has no option {name} (available: {allowed})",
        "err_file_missing": "File not found: {path}",
        "err_curses": "The full-screen interface cannot start ({detail}); using step-by-step questions instead.",
        "err_not_tty": "This is not an interactive terminal; use python3 boxsim.py run --workload ... --agents ... (or list).",
        "plain_intro": "Accelerator box gain simulator (step-by-step mode). Type q to go back (in the main menu: to quit), ? for help.",
        "plain_pick": "Enter a number (q quit, ? help): ",
        "plain_pick_back": "Enter a number (q back, ? help): ",
        "plain_bad": "Invalid input, try again.",
        "plain_option_keep": "{label} [now {cur}] allowed: {allowed}. Type a value or number, Enter = keep: ",
        "plain_run_ask": "Press Enter to run, q to cancel, ? for help: ",
        "plain_running": "Running...",
        "plain_done": "Done.",
        "plain_again": "Enter = main menu, q = quit: ",
        "cli_list_head": "Scenarios you can run (workload, agents, adjustable options)",
        "cli_list_opts": "adjustable options:",
        "cli_run_header": "{workload}, {n} agents",
        "cli_opts_line": "options: {opts}",
        "cli_exit_failed": "The run failed: {error}",
        "cli_help_desc": "Accelerator box gain simulator: choose a scenario, run it, read the result. No subcommand = interactive interface.",
        "cli_h_lang": "interface language (default: from the environment; English when it is not Chinese)",
        "cli_h_outdir": "folder for the run outputs and the run history (default ./boxsim_runs)",
        "cli_h_plain": "step-by-step questions instead of the full-screen interface",
        "cli_h_list": "list the scenarios and their adjustable options",
        "cli_h_run": "run one scenario and print the result",
        "cli_h_json": "print JSON",
        "cli_h_workload": "workload name (see list)",
        "cli_h_agents": "number of agents",
        "cli_h_cores": "task cores: 8, 15 or both",
        "cli_h_config15": "15-core layout: shared or sleep",
        "cli_h_infer": "inference slowdown table: on or off",
        "cli_h_ext": "external decode table file (omit = the original system's table)",
        "cli_h_opt": "any other option as NAME=VALUE (repeatable; names are shown by list)",
    },
}

# One plain-language sentence per known workload id (the id comes from the simulator; an unknown id falls back to the title it gives).
WORKLOAD_TEXT = {
    "zh": {
        "verilog-loop": "硬體設計小題：模型寫 Verilog，工具做驗證與合成。",
        "verilog-cpp-loop": "Verilog 加 C++ 的混合小題，工具做編譯與驗證。",
        "repo-loop": "修真實 C++ 專案（nlohmann/json、fmt）的錯，工具平行建置與測試。",
        "omp-loop": "C++/OpenMP 數值函式題（ParEval）。",
        "omp8-loop": "C++/OpenMP 數值運算混合題組（22 題，每個工具 8 條執行緒），記憶體型與算力型的題都有。",
        "omp8mem-loop": "C++/OpenMP 數值運算，只取記憶體型的題：relu、axpy、jacobi、prefix 等。",
        "omp8comp-loop": "C++/OpenMP 數值運算，只取算力型的題：流體格點（lattice-Boltzmann，lbm）、closest_pi、pixel_hist、spmv、gemv。",
    },
    "en": {
        "verilog-loop": "Small hardware-design problems: the model writes Verilog, tools run checks and synthesis.",
        "verilog-cpp-loop": "Mixed small Verilog and C++ problems; tools compile and check.",
        "repo-loop": "Fix bugs in real C++ projects (nlohmann/json, fmt); tools build and test in parallel.",
        "omp-loop": "C++/OpenMP numerical function problems (ParEval).",
        "omp8-loop": "A mixed set of C++/OpenMP numerical problems (22, 8 threads per tool), memory-bound and compute-bound ones together.",
        "omp8mem-loop": "C++/OpenMP numerical problems, only the memory-bound ones: relu, axpy, jacobi, prefix, ...",
        "omp8comp-loop": "C++/OpenMP numerical problems, only the compute-bound ones: lattice-Boltzmann (lbm), closest_pi, pixel_hist, spmv, gemv.",
    },
}


def detect_lang(env=None):
    """zh only when the environment says Chinese (LC_ALL, LC_MESSAGES, LANG, in that order); otherwise en."""
    env = os.environ if env is None else env
    for key in ("LC_ALL", "LC_MESSAGES", "LANG"):
        val = env.get(key, "")
        if val:
            return "zh" if val.lower().startswith("zh") else "en"
    return "en"


def tr(lang, key, **values):
    table = S.get(lang) or S["en"]
    text = table.get(key)
    if text is None:
        text = S["en"].get(key, key)
    return text.format(**values) if values else text


def workload_text(lang, workload, fallback=""):
    return WORKLOAD_TEXT.get(lang, {}).get(workload) or fallback


def value_label(lang, option, value):
    """Display text of one allowed value of an option (a table entry for known values, else the value itself)."""
    table = S.get(lang) or S["en"]
    key = "optval_%s_%s" % (option, value)
    return table.get(key) or S["en"].get(key) or str(value)


def option_help(lang, name):
    table = S.get(lang) or S["en"]
    return table.get("optdesc_" + name) or S["en"].get("optdesc_" + name) or ""


def option_label(lang, name):
    key = "optname_" + name
    table = S.get(lang) or S["en"]
    return table.get(key) or name
