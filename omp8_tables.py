#!/usr/bin/env python3
"""omp8_tables.py — omp8-loop 系列 workload 的兩張表：倍率表 overlap.tsv 與推論拖慢小表 infer_slow.tsv。
適用於每份 8 條執行緒、15 核組每份 15 條、三類工具、pooled、沒有 from8 的 workload。

規則：
 1. 工具類別由 --classes 給（omp8-loop：數值運算題、雜湊彙總、流體格點三類）；輸入多一列 tool＝all：把全部類別的呼叫合在一起算的值（pooled 的來源）。
 2. 倍率表（overlap）：量的份數 k＝2、3、4、6、8、12、16、24、32，8 核與 15 核都量（15 核不取 8 核的值）。k＝1 是 1。
    某一類在某個 k 的輪數 ≥ --min-rounds 且組數 ≥ --min-groups → 用它自己的值（source＝measured）；不夠 → 用 all 那一列的值（source＝pooled，all 也要夠）；
    都不夠 → 這個 k 沒量到。沒量到的 k 用相鄰兩個「量到或 pooled」的 k 線性內插（source＝interp）；表只到最大的量到的 k，之後不補（模擬器遇到就停下報錯）；
    所以 k＝32 沒量到時，32 個 agent 那一格建不起來。
 3. 推論拖慢小表（infer）：輸入每個（類別、核組、份數）一列，factor＝同樣份數下「有推論在跑」÷「沒有」的每輪時間比，rounds＝兩種條件的輪數較小的那個；
    同樣的 measured／pooled 規則；沒有補內插的格子（模擬器在份數之間線性內插）；每一類每個核組必須有 k＝1 那一列；表的最大份數之後模擬器停下報錯。

輸入：TSV，欄 tool cores copies mult（infer 是 factor）rounds，後面多欄略過；--min-groups 大於 1 時還要有 n_groups 欄（這一類在這一格有複本的組數）。
某一類在某格沒有任何計入的複本時，mult／factor 欄可以留空（rounds 必須是 0）：當作沒量到，改用 all 列（pooled）或內插。
多一格、少一格（overlap 的規劃格子）、重複、tool 不是 --classes 加 all、mult／factor 不是正的有限數、rounds 不是非負的有限數，都停下報錯，什麼都不寫。
輸出：overlap.tsv（欄 tool cores copies mult source basis threads）或 infer_slow.tsv（欄 tool cores copies factor source basis threads），可直接給 stepsim.py。

用法：
  python3 -B -I omp8_tables.py overlap --measured MEASURED.tsv --classes a,b,c --min-rounds N [--min-groups G] [--threads8 8 --threads15 15] [--config8 shared|part] [--config15 shared|part] [--cores 8,15] --out overlap.tsv
  python3 -B -I omp8_tables.py infer   --measured MEASURED.tsv --classes a,b,c --min-rounds N [--min-groups G] [--threads8 8 --threads15 15] [--config8 shared|part] [--config15 shared|part] [--cores 8,15] [--segments INFER_SEGMENTS.tsv --table overlap.tsv] --out infer_slow.tsv

執行緒配置（omp8mem-loop、omp8comp-loop）：
 --config8／--config15 shared（預設）＝每份工具都用 --threads8／--threads15 條。
 part＝同時份數 k 越多、每份條數越少、合計 T（＝--threads8／--threads15）條：k≤T 時每份 floor(T/k) 條，前 (T mod k) 份多 1；k>T 每份 1 條。
   overlap.tsv／infer_slow.tsv 的 threads 欄每列寫那一格的條數，例如 T=15、k=2 寫 8+7，k=4 寫 4+4+4+3，k=1 寫 15。
 輸入檔有 threads 欄時，每一列都要和這個配置的規則逐格相同（shared：T 的整數，或每份一個 T 的 k 個數用 + 連起來，如 8+8+8；part：上面的串），不同就停下、什麼都不寫（配置與表頭一致性檢查）；沒有這一欄：shared 就不查；--cores 裡有核組是 part 就停下、什麼都不寫（沒有 threads 欄就無從核對 part(T,k) 規則）。
 --cores 8,15（預設）；只做一個核組的表（例如只有 8 核的對照表）給 --cores 8。
 --segments FILE（只給 overlap；omp8mem-loop、omp8comp-loop）：另有三段（編譯、啟動、計時後檢查）的倍數，檔的欄 tool cores copies mult_g n_g g_g（g＝compile、startup、check）。
   每一類、每個核組、每一段：該 k 的類別自己 >= 10 份且 >= 2 組 → measured；否則全類合併（all）同樣的檢定 → pooled；否則這個 k 這一段沒量到，在相鄰兩個已知的 k 之間線性內插（interp）；
   某一段在某個 k 以上都沒有已知格子 → 表在最大的「四段都已知」的 k 結束（不外插）；某一段一個已知的格子都沒有，或睡眠等待表（--k1 measured）的 k＝1 格既不 measured 也不 pooled → 停下、什麼都不寫。k＝1 的三段倍數是 1（--k1 measured：量到的）。
   輸出的 overlap.tsv 多欄：mult_compile src_compile mult_startup src_startup mult_check src_check seg_basis。
 --segments FILE --table FILE（只給 infer；對照欄用，stepsim 的主要數字不用它們）：另有三段（編譯、啟動、檢查）的推論因子。--segments＝推論那些列的各段倍數（欄 tool cores copies mult_g n_g g_g；參照為沒有推論的同核數表的 raw，保留 k＝1 的列），
   --table＝同一個 workload 存好的沒有推論的倍率表 overlap.tsv（要有四段欄 mult_compile src_compile mult_startup src_startup mult_check src_check）。每一類、每個核組、每一段、每個 timed 因子有的份數：推論那格自己 >= 10 份且 >= 2 組 → measured；否則全類（all）同樣的檢定 → pooled；
   否則這個份數這一段沒有，在相鄰兩個已知的份數之間線性內插（interp）；某一段在最大份數沒有已知格子 → 那一段的列在最後一個已知份數結束（欄留空，不外插）；k＝1 一定要有（沒有就停）。因子＝推論那格的倍數 ÷ 存好的表同一格（類別、核數、份數）的倍數（k＝1 時表是 1）。
   輸出的 infer_slow.tsv 多欄：f_compile src_compile tab_compile f_startup src_startup tab_startup f_check src_check tab_check（src＝推論那格的來源 measured／pooled／interp／none；tab＝存好的表那格的來源 one／measured／pooled／interp；interp 的列 tab 欄寫相鄰兩個份數「lo,hi」，沒有值的列 f 留空、src 寫 none）；
   pooled 的列：用全類推論格的倍數除以「這一類」存好的表格（不是全類的表格）。
 --k1 measured（只給 overlap）：k＝1 那一格不是定義的 1，而是量到的（例如「15 核共用、每工具 15 條、睡眠等待」表：分母是預設等待的 15 核單獨每輪時間，睡眠等待單獨一份的倍數不是 1）：
   輸入要有 k＝1 的列（每類與 all、每個核組），照同樣的 measured／pooled 規則（輪數、組數）；兩個都不夠就停下（不假設 1、不內插到 k＝1）；source 欄寫 measured 或 pooled。
"""
import argparse
import csv
import math
import os
import re
import sys

SEGS = ("compile", "startup", "check")   # 四段倍數：編譯、啟動、檢查（計時段的倍數是 overlap 的 mult 欄）
SEG_MIN_COPIES, SEG_MIN_GROUPS = 10, 2    # 一個段的格子要有 >= 10 份、>= 2 組才算量到
K_MAX = 32
PLANNED_K = (2, 3, 4, 6, 8, 12, 16, 24, 32)   # 倍率表量的份數（8 核、15 核相同）
CORES = (8, 15)
POOL = "all"


def to_int(x):
    """只收 ASCII 數字的整數（Python 的 int() 還收 6_0、全形數字）。"""
    if not re.fullmatch(r"[+-]?[0-9]+", x):
        raise ValueError(x)
    return int(x)


def to_float(x):
    if not x.isascii() or "_" in x:
        raise ValueError(x)
    return float(x)


def part_threads(total, k):
    """每份的條數：k≤total 時每份 floor(total/k) 條、前 (total mod k) 份多 1；k>total 每份 1 條。"""
    if total < 1 or k < 1:
        raise ValueError("part_threads needs total >= 1 and copies >= 1")
    if k > total:
        return [1] * k
    base, extra = divmod(total, k)
    return [base + 1] * extra + [base] * (k - extra)


def threads_text(config, total, k):
    """overlap.tsv／infer_slow.tsv 的 threads 欄：shared＝整數 total；part＝各份條數用 + 連起來。"""
    if config == "shared":
        return str(total)
    return "+".join(str(x) for x in part_threads(total, k))


def read_measured(path, classes, value_col, planned, need_groups=False, cores_set=CORES, expect=None, need_threads=False):
    """→ {(tool, cores, k): (值, 輪數, 組數或 None)}；tool 含 all。planned＝要求每個 (tool, cores, k) 都有的 k 清單，None＝列自由給。輪數可以是小數（視窗內不整輪的輪數合計）。格式不對就停。"""
    if not os.path.isfile(path):
        sys.exit("missing file: %s" % path)
    ok_tools = set(classes) | {POOL} | set(PARENTS.values())
    got = {}
    with open(path, newline="", encoding="utf-8-sig") as f:   # utf-8-sig：Excel／Windows 編輯器存的檔開頭有 BOM；QUOTE_NONE：欄位裡的雙引號不是引號（不然一個引號會吃掉後面的列）
        rd = csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE)
        head = [h.strip() for h in next(rd, [])]
        dup = sorted({h for h in head if head.count(h) > 1})
        if dup:
            sys.exit("%s: duplicate column names %s" % (path, ", ".join(dup)))
        need = ["tool", "cores", "copies", value_col, "rounds"] + (["n_groups"] if need_groups else [])
        if any(c not in head for c in need):
            sys.exit("%s: needs columns %s (has %s)" % (path, need, head))
        if need_threads and "threads" not in head:   # 條數隨份數縮小的配置：輸入要帶每格實際使用的條數（threads 欄），才能和規則對；沒有就不能證明量的是這個配置
            sys.exit("%s: the configuration is 'part' (thread counts shared out over the copies) but the input has no threads column, so the thread counts of the measured copies cannot be checked against the rule part(T, k); add the column (for each cell the per-copy counts of the start copies, e.g. 8+7)" % path)
        for ln, rec in enumerate(rd, start=2):
            if not rec or all(not x.strip() for x in rec):
                continue
            if len(rec) < len(head):
                sys.exit("%s:%d: %d fields, header has %d" % (path, ln, len(rec), len(head)))
            r = {h: rec[i].strip() for i, h in enumerate(head)}
            if r["tool"] not in ok_tools:
                sys.exit("%s:%d: tool must be one of %s, got %r" % (path, ln, "/".join(sorted(ok_tools)), r["tool"]))
            try:
                cores, k = to_int(r["cores"]), to_int(r["copies"])
                rounds = to_float(r["rounds"])
                groups = to_int(r["n_groups"]) if need_groups else None
                v = None if r[value_col] == "" else to_float(r[value_col])   # 空值：這個 (tool,cores,k) 沒有任何計入的複本（輪數必須是 0），當作沒量到，交給 pooled／內插
            except ValueError:
                sys.exit("%s:%d: cores, copies%s must be integers, rounds and %s numbers" % (path, ln, " and n_groups" if need_groups else "", value_col))
            if cores not in cores_set:
                sys.exit("%s:%d: cores must be %s, got %d" % (path, ln, " or ".join(map(str, cores_set)), cores))
            if not (1 <= k <= K_MAX):
                sys.exit("%s:%d: copies must be 1..%d, got %d" % (path, ln, K_MAX, k))
            if planned is not None and k not in planned:
                sys.exit("%s:%d: copies %d is not one of the planned copies %s (the rule fixes which cells are measured)" % (path, ln, k, ",".join(map(str, planned))))
            if not (rounds >= 0 and math.isfinite(rounds)) or (groups is not None and groups < 0):
                sys.exit("%s:%d: rounds and n_groups must be >= 0" % (path, ln))
            if v is None:
                if rounds != 0:
                    sys.exit("%s:%d: %s is empty but rounds is %g (an empty value is only allowed for a cell with no counted copy: rounds 0)" % (path, ln, value_col, rounds))
            elif not (v > 0 and math.isfinite(v) and float("%.6f" % v) > 0):   # 輸出寫 6 位小數，寫出來變 0 的值模擬器會拒收
                sys.exit("%s:%d: %s must be a positive finite number of at least 0.000001" % (path, ln, value_col))
            if expect is not None and "threads" in head:   # 配置與表頭一致性：輸入列自己寫的條數要和規則相同（空值只在沒有計入複本的格子允許）
                want = expect(cores, k)
                if r["threads"] == "" and rounds == 0:
                    pass
                elif r["threads"] != want and not ("+" not in want and r["threads"] == "+".join([want] * k)):   # shared 配置：整數 8／15，或每份一個數（8+8、15+15+15）
                    sys.exit("%s:%d: threads is %r but the configuration (--config%d/--threads%d) gives %r for %d cores at %d copies (shared: also the per-copy list of it, T+T+…); nothing is written" % (path, ln, r["threads"], cores, cores, want, cores, k))
            key = (r["tool"], cores, k)
            if key in got:
                sys.exit("%s:%d: duplicate (%s, %d cores, %d copies)" % (path, ln, *key))
            got[key] = (v, rounds, groups)
    if planned is not None:
        miss = ["%s %d cores copies %s" % (t, c, ",".join(str(k) for k in planned if (t, c, k) not in got))
                for t in sorted(ok_tools) for c in cores_set if any((t, c, k) not in got for k in planned)]
        if miss:
            sys.exit("%s: planned cells missing (report every cell, with its rounds; nothing is interpolated over a missing row):\n  %s" % (path, "\n  ".join(miss)))
    return got


PARENTS = {}   # --parents（按題分類）：tool → 它原本的類別（omp_spmv → omp_num）。自己的格子不夠時，先看這個類別的列，再看全類合併。預設空＝不使用


def enough(row, min_rounds, min_groups):
    return row is not None and row[1] >= min_rounds and (min_groups <= 1 or row[2] >= min_groups)


def rg(row, min_groups):
    """rounds (and groups when the input has them) of a row, for the basis and the notes"""
    if row is None:
        return "none"
    return "%g%s" % (row[1], (" in %d groups" % row[2]) if row[2] is not None else "")


def pick(got, tool, cores, k, min_rounds, min_groups=1):
    """→ (值, source, basis) 或 None（這個 k 沒量到）。"""
    own = got.get((tool, cores, k))
    if enough(own, min_rounds, min_groups):
        return own[0], "measured", "rounds %s" % rg(own, min_groups)
    par = PARENTS.get(tool)
    if par is not None and par != tool:
        prow = got.get((par, cores, k))
        if enough(prow, min_rounds, min_groups):
            return prow[0], "pooled", "%s rounds %s (need %g%s), class %s rounds %s" % (
                tool, rg(own, min_groups), min_rounds, (" in %d groups" % min_groups) if min_groups > 1 else "", par, rg(prow, min_groups))
    pool = got.get((POOL, cores, k))
    if enough(pool, min_rounds, min_groups):
        return pool[0], "pooled", "%s rounds %s (need %g%s), all classes rounds %s" % (
            tool, rg(own, min_groups), min_rounds, (" in %d groups" % min_groups) if min_groups > 1 else "", rg(pool, min_groups))
    return None


def read_segments(path, classes, cores_set, k1_measured):
    """分段倍數表（TSV）→ {(tool, cores, k): {段: (值或 None, 份數, 組數)}}；每個 (tool 含 all, cores, 規劃的 k) 都要有一列，不然停。"""
    if not os.path.isfile(path):
        sys.exit("missing file: %s" % path)
    ok_tools = set(classes) | {POOL} | set(PARENTS.values())
    planned = ((1,) if k1_measured else ()) + PLANNED_K
    got = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        rd = csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE)
        head = [h.strip() for h in next(rd, [])]
        need = ["tool", "cores", "copies"] + ["%s_%s" % (a, g) for g in SEGS for a in ("mult", "n", "g")]
        if any(c not in head for c in need):
            sys.exit("%s: needs columns %s (has %s)" % (path, need, head))
        for ln, rec in enumerate(rd, start=2):
            if not rec or all(not x.strip() for x in rec):
                continue
            if len(rec) < len(head):
                sys.exit("%s:%d: %d fields, header has %d" % (path, ln, len(rec), len(head)))
            r = {h: rec[i].strip() for i, h in enumerate(head)}
            if r["tool"] not in ok_tools:
                sys.exit("%s:%d: tool must be one of %s, got %r" % (path, ln, "/".join(sorted(ok_tools)), r["tool"]))
            try:
                cores, k = to_int(r["cores"]), to_int(r["copies"])
                seg = {}
                for g in SEGS:
                    n, ng = to_int(r["n_" + g]), to_int(r["g_" + g])
                    v = None if r["mult_" + g] == "" else to_float(r["mult_" + g])
                    if n < 0 or ng < 0 or (v is None) != (n == 0):
                        raise ValueError(g)
                    if v is not None and not (v > 0 and math.isfinite(v)):
                        raise ValueError(g)
                    seg[g] = (v, n, ng)
            except ValueError as e:
                sys.exit("%s:%d: bad segment value (%s): counts must be integers >= 0, an empty mult needs 0 copies, a mult must be a positive finite number" % (path, ln, e))
            if cores not in cores_set:
                sys.exit("%s:%d: cores must be %s, got %d" % (path, ln, " or ".join(map(str, cores_set)), cores))
            if k not in planned:
                sys.exit("%s:%d: copies %d is not one of the planned copies %s" % (path, ln, k, ",".join(map(str, planned))))
            if (r["tool"], cores, k) in got:
                sys.exit("%s:%d: duplicate (%s, %d cores, %d copies)" % (path, ln, r["tool"], cores, k))
            got[(r["tool"], cores, k)] = seg
    miss = ["%s %d cores copies %s" % (t, c, ",".join(str(k) for k in planned if (t, c, k) not in got))
            for t in sorted(ok_tools) for c in cores_set if any((t, c, k) not in got for k in planned)]
    if miss:
        sys.exit("%s: planned segment cells missing (nothing is interpolated over a missing row):\n  %s" % (path, "\n  ".join(miss)))
    return got


def seg_pick(got, tool, cores, k, g):
    """→ (值, source, basis) 或 None。"""
    par = PARENTS.get(tool)
    for who, src in ((tool, "measured"),) + (((par, "pooled"),) if par is not None and par != tool else ()) + ((POOL, "pooled"),):
        cell = got.get((who, cores, k), {}).get(g)
        if cell is not None and cell[0] is not None and cell[1] >= SEG_MIN_COPIES and cell[2] >= SEG_MIN_GROUPS:
            return cell[0], src, "%s %d copies in %d groups" % (who if src == "pooled" else "own", cell[1], cell[2])
    return None


def fill_segments(got, classes, cores_set, k1_measured):
    """→ ({(tool, cores): {段: {k: (值, source, basis)}}}, {(tool, cores): 這一格四段都已知的最大 k}, [說明])。"""
    out, kend, notes = {}, {}, []
    for tool in classes:
        for cores in cores_set:
            segs, ends = {}, []
            for g in SEGS:
                pts = {1: (1.0, "one", "")}
                if k1_measured:
                    p1 = seg_pick(got, tool, cores, 1, g)
                    if p1 is None:
                        sys.exit("%s at %d cores: the copies=1 cell of the %s segment has fewer than %d copies or %d groups (own and all-class); with --k1 measured it is neither assumed to be 1 nor interpolated, nothing is written" % (
                            tool, cores, g, SEG_MIN_COPIES, SEG_MIN_GROUPS))
                    pts = {1: p1}
                for k in PLANNED_K:
                    p = seg_pick(got, tool, cores, k, g)
                    if p is not None:
                        pts[k] = p
                known = sorted(pts)
                if known == [1]:
                    sys.exit("%s at %d cores: no known cell of the %s segment at any planned copies (>= %d copies in >= %d groups, own or all classes); nothing is assumed, nothing is written" % (
                        tool, cores, g, SEG_MIN_COPIES, SEG_MIN_GROUPS))
                col = {}
                for k in range(1, known[-1] + 1):
                    if k in pts:
                        col[k] = pts[k]
                    else:
                        lo, hi = max(x for x in known if x < k), min(x for x in known if x > k)
                        col[k] = (pts[lo][0] + (pts[hi][0] - pts[lo][0]) * (k - lo) / (hi - lo), "interp", "%d,%d" % (lo, hi))
                segs[g] = col
                ends.append(known[-1])
                lost = [k for k in PLANNED_K if k not in pts]
                if lost:
                    notes.append("%s at %d cores, %s segment: copies %s not measured (fewer than %d copies or %d groups, own and all classes)" % (tool, cores, g, ",".join(map(str, lost)), SEG_MIN_COPIES, SEG_MIN_GROUPS))
            out[(tool, cores)] = segs
            kend[(tool, cores)] = min(ends)
            if min(ends) < K_MAX:
                notes.append("%s at %d cores: the segment tables end at copies %d (nothing is made up beyond the last copies known for all four segments)" % (tool, cores, min(ends)))
    return out, kend, notes


def merge_segments(rows, segs, kend):
    """timed 表的列加上三段的倍數與來源；表在四段都已知的最大 k 結束（比 timed 表短就截掉）。→ (新列, 說明)"""
    out, notes = [], []
    for (tool, cores, k, m, src, basis, th) in rows:
        if k > kend[(tool, cores)]:
            continue
        s = segs[(tool, cores)]
        out.append((tool, cores, k, m, src, basis, th) + tuple(x for g in SEGS for x in (s[g][k][0], s[g][k][1])) + ("; ".join("%s: %s%s" % (g, s[g][k][1], (" " + s[g][k][2]) if s[g][k][2] else "") for g in SEGS),))
    for (tool, cores), e in sorted(kend.items()):
        top = max(r[2] for r in rows if r[0] == tool and r[1] == cores)
        if e < top:
            notes.append("%s at %d cores: the table is cut from copies %d to copies %d (a segment has no known cell above %d)" % (tool, cores, top, e, e))
    return out, notes


def fill_overlap(got, classes, min_rounds, th, min_groups=1, cores_set=CORES, k1_measured=False):
    """→ ([(tool, cores, k, mult, source, basis, threads)], [說明])。th(cores, k) → threads 欄的文字。k1_measured：k＝1 也是量到的（例如「15 核共用、每工具 15 條、睡眠等待」表）。"""
    rows, notes = [], []
    for tool in classes:
        for cores in cores_set:
            pts = {1: (1.0, "one", "")}
            if k1_measured:
                p1 = pick(got, tool, cores, 1, min_rounds, min_groups)
                if p1 is None:
                    sys.exit("%s at %d cores: the copies=1 cell has too few rounds or groups (own %s, all classes %s; needs %g rounds%s); with --k1 measured it is not assumed to be 1 and not interpolated, nothing is written" % (
                        tool, cores, rg(got.get((tool, cores, 1)), min_groups), rg(got.get((POOL, cores, 1)), min_groups), min_rounds, (" in %d groups" % min_groups) if min_groups > 1 else ""))
                pts = {1: p1}
            for k in PLANNED_K:
                p = pick(got, tool, cores, k, min_rounds, min_groups)
                if p is not None:
                    pts[k] = p
            known = sorted(pts)
            kmax = known[-1]
            for k in range(1, kmax + 1):
                if k in pts:
                    m, src, basis = pts[k]
                else:
                    lo, hi = max(x for x in known if x < k), min(x for x in known if x > k)
                    m = pts[lo][0] + (pts[hi][0] - pts[lo][0]) * (k - lo) / (hi - lo)
                    src, basis = "interp", "%d,%d" % (lo, hi)
                rows.append((tool, cores, k, m, src, basis, th(cores, k)))
            lost = [k for k in PLANNED_K if k not in pts]
            if lost:
                notes.append("%s at %d cores: copies %s not measured (own and all-class rows both below %g rounds%s)" % (
                    tool, cores, ",".join(map(str, lost)), min_rounds, (" or %d groups" % min_groups) if min_groups > 1 else ""))
            if kmax < K_MAX:
                notes.append("%s at %d cores: the table ends at copies %d (nothing is made up beyond the last measured copies); a run in which more than %d tools can run at once stops with an error (32 agents can)" % (tool, cores, kmax, kmax))
    return rows, notes


def fill_infer(got, classes, min_rounds, th, min_groups=1, cores_set=CORES):
    rows, notes = [], []
    ks = {}
    for (tool, cores, k) in got:
        ks.setdefault(cores, set()).add(k)
    for tool in classes:
        for cores in cores_set:
            pts = []
            for k in sorted(ks.get(cores, ())):
                p = pick(got, tool, cores, k, min_rounds, min_groups)
                if p is None:
                    notes.append("%s at %d cores copies %d: dropped (needs %g rounds%s: own %s, all classes %s)" % (
                        tool, cores, k, min_rounds, (" in %d groups" % min_groups) if min_groups > 1 else "", rg(got.get((tool, cores, k)), min_groups), rg(got.get((POOL, cores, k)), min_groups)))
                    continue
                pts.append((k,) + p)
            if not pts or pts[0][0] != 1:
                sys.exit("%s at %d cores has no copies=1 value (own %s, all classes %s; needs %g rounds%s)" % (
                    tool, cores, rg(got.get((tool, cores, 1)), min_groups), rg(got.get((POOL, cores, 1)), min_groups), min_rounds, (" in %d groups" % min_groups) if min_groups > 1 else ""))
            for k, v, src, basis in pts:
                rows.append((tool, cores, k, v, src, basis, th(cores, k)))
            notes.append("%s at %d cores: copies %s" % (tool, cores, ",".join(str(p[0]) for p in pts)))
    return rows, notes


def read_table_segs(path, cores_set):
    """存好的倍率表 overlap.tsv（四段欄）→ {(tool, cores, k): {段: (值, source)}}"""
    if not os.path.isfile(path):
        sys.exit("missing file: %s" % path)
    got = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        rd = csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE)
        head = [h.strip() for h in next(rd, [])]
        need = ["tool", "cores", "copies"] + ["mult_" + g for g in SEGS] + ["src_" + g for g in SEGS]
        if any(c not in head for c in need):
            sys.exit("%s: --table needs the four-segment columns %s (has %s)" % (path, need, head))
        for ln, rec in enumerate(rd, start=2):
            if not rec or all(not x.strip() for x in rec):
                continue
            if len(rec) < len(head):
                sys.exit("%s:%d: %d fields, header has %d" % (path, ln, len(rec), len(head)))
            r = {h: rec[i].strip() for i, h in enumerate(head)}
            try:
                cores, k = to_int(r["cores"]), to_int(r["copies"])
                seg = {g: (to_float(r["mult_" + g]), r["src_" + g]) for g in SEGS}
            except ValueError:
                sys.exit("%s:%d: cores, copies must be integers and the segment multipliers numbers" % (path, ln))
            if cores not in cores_set:
                continue
            if any(not (v > 0 and math.isfinite(v)) for v, _s in seg.values()):
                sys.exit("%s:%d: a segment multiplier is not a positive finite number" % (path, ln))
            if (r["tool"], cores, k) in got:
                sys.exit("%s:%d: duplicate (%s, %d cores, %d copies)" % (path, ln, r["tool"], cores, k))
            got[(r["tool"], cores, k)] = seg
    return got


def read_infer_segments(path, classes, cores_set):
    """推論各段倍數表（TSV，欄 tool cores copies mult_g n_g g_g）→ {(tool, cores, k): {段: (值或 None, 份數, 組數)}}；份數不限定（例如 1、4、8、16、32）。"""
    if not os.path.isfile(path):
        sys.exit("missing file: %s" % path)
    got = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        rd = csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE)
        head = [h.strip() for h in next(rd, [])]
        need = ["tool", "cores", "copies"] + ["%s_%s" % (a, g) for g in SEGS for a in ("mult", "n", "g")]
        if any(c not in head for c in need):
            sys.exit("%s: needs columns %s (has %s)" % (path, need, head))
        for ln, rec in enumerate(rd, start=2):
            if not rec or all(not x.strip() for x in rec):
                continue
            if len(rec) < len(head):
                sys.exit("%s:%d: %d fields, header has %d" % (path, ln, len(rec), len(head)))
            r = {h: rec[i].strip() for i, h in enumerate(head)}
            if r["tool"] not in set(classes) | {POOL}:
                sys.exit("%s:%d: tool must be one of %s, got %r" % (path, ln, "/".join(sorted(set(classes) | {POOL})), r["tool"]))
            try:
                cores, k = to_int(r["cores"]), to_int(r["copies"])
                seg = {}
                for g in SEGS:
                    n, ng = to_int(r["n_" + g]), to_int(r["g_" + g])
                    v = None if r["mult_" + g] == "" else to_float(r["mult_" + g])
                    if n < 0 or ng < 0 or (v is None) != (n == 0) or (v is not None and not (v > 0 and math.isfinite(v))):
                        raise ValueError(g)
                    seg[g] = (v, n, ng)
            except ValueError as e:
                sys.exit("%s:%d: bad segment value (%s)" % (path, ln, e))
            if cores not in cores_set:
                continue
            if (r["tool"], cores, k) in got:
                sys.exit("%s:%d: duplicate (%s, %d cores, %d copies)" % (path, ln, r["tool"], cores, k))
            got[(r["tool"], cores, k)] = seg
    return got


def fill_infer_segments(rows, segin, table, classes, cores_set):
    """→ (每個 timed 列多的欄 {(tool, cores, k): 九個字串}, [說明])。f＝推論那格的倍數 ÷ 存好的表同一格的倍數；
    推論那格自己 >= SEG_MIN_COPIES 份且 >= SEG_MIN_GROUPS 組＝measured，否則全類同樣的檢定＝pooled，否則在已知的份數之間線性內插（interp），最大已知份數之後留空（不外插）；k＝1 一定要有。"""
    ks = {}
    for (tool, cores, k, *_r) in rows:
        ks.setdefault((tool, cores), []).append(k)
    out, notes = {}, []
    for tool in classes:
        for cores in cores_set:
            kk = sorted(ks.get((tool, cores), []))
            cols = {}
            for g in SEGS:
                pts = {}
                for k in kk:
                    p = seg_pick(segin, tool, cores, k, g)
                    if p is None:
                        continue
                    cell = table.get((tool, cores, k))
                    if cell is None:
                        sys.exit("the stored table (--table) has no cell for %s at %d cores, %d copies (the stored table ends earlier than the inference table: nothing is made up)" % (tool, cores, k))
                    if k == 1 and abs(cell[g][0] - 1.0) > 1e-9:
                        sys.exit("the stored table's copies=1 cell of %s at %d cores, %s segment is %g, not 1: f(1) is defined against a table whose k = 1 cell is 1" % (tool, cores, g, cell[g][0]))
                    pts[k] = (p[0] / cell[g][0], p[1], cell[g][1], p[2])
                if 1 not in pts:
                    sys.exit("%s at %d cores: the copies=1 cell of the %s segment has fewer than %d copies or %d groups (own and all classes); f(1) is required, nothing is assumed" % (tool, cores, g, SEG_MIN_COPIES, SEG_MIN_GROUPS))
                known = sorted(pts)
                col = {}
                for k in kk:
                    if k in pts:
                        col[k] = pts[k][:3]
                    elif k < known[-1]:
                        lo, hi = max(x for x in known if x < k), min(x for x in known if x > k)
                        col[k] = (pts[lo][0] + (pts[hi][0] - pts[lo][0]) * (k - lo) / (hi - lo), "interp", "%d,%d" % (lo, hi))
                    else:
                        col[k] = None
                cols[g] = col
                lost = [k for k in kk if k not in pts]
                if lost:
                    notes.append("%s at %d cores, %s segment: copies %s have no inference cell of their own or of all classes (>= %d copies in >= %d groups)%s" % (
                        tool, cores, g, ",".join(map(str, lost)), SEG_MIN_COPIES, SEG_MIN_GROUPS,
                        "; above copies %d the factor is left empty (nothing is extrapolated)" % known[-1] if any(k > known[-1] for k in kk) else ""))
            for k in kk:
                out[(tool, cores, k)] = tuple(x for g in SEGS for x in (("%.6f" % cols[g][k][0], cols[g][k][1], cols[g][k][2]) if cols[g][k] is not None else ("", "none", "")))
    return out, notes


def consistency_notes(got, classes):
    """the all-class row is the union of the classes: fewer rounds or groups than a class row means the input is inconsistent (worth a look, nothing is changed)"""
    out = []
    for (tool, cores, k), row in sorted(got.items()):
        if tool == POOL:
            continue
        a = got.get((POOL, cores, k))
        if a is not None and (a[1] < row[1] or (a[2] is not None and row[2] is not None and a[2] < row[2])):
            out.append("input check: the all-class row at %d cores copies %d has fewer rounds or groups (%s) than %s (%s)" % (cores, k, rg(a, 1), tool, rg(row, 1)))
    return out


def has_header(path, col):
    with open(path, newline="", encoding="utf-8-sig") as f:
        return col in [h.strip() for h in next(csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE), [])]


def main():
    ap = argparse.ArgumentParser(description="omp8-loop 系列 workload 的倍率表與推論拖慢小表")
    ap.add_argument("kind", choices=["overlap", "infer"])
    ap.add_argument("--measured", required=True)
    ap.add_argument("--classes", required=True, help="工具類別名，逗號分隔（tools.tsv 的 tool 欄）")
    ap.add_argument("--min-rounds", type=int, required=True, help="每一類在每個份數至少要有幾輪才算量到")
    ap.add_argument("--min-groups", type=int, default=1, help="每一類在每個份數至少要在幾組裡有複本；大於 1 時輸入要有 n_groups 欄")
    ap.add_argument("--threads8", type=int, default=8, help="shared: 每份條數；part: 合計條數 T")
    ap.add_argument("--threads15", type=int, default=15, help="shared: 每份條數；part: 合計條數 T")
    ap.add_argument("--config8", choices=["shared", "part"], default="shared", help="8 核組的執行緒配置（part＝合計 --threads8 條、隨份數縮小）")
    ap.add_argument("--config15", choices=["shared", "part"], default="shared", help="15 核組的執行緒配置（part＝合計 --threads15 條、隨份數縮小）")
    ap.add_argument("--cores", default="8,15", help="這張表有哪些核組：8,15（預設）或 8 或 15")
    ap.add_argument("--segments", default=None, help="overlap：三段（編譯、啟動、檢查）倍數的檔；omp8mem-loop 與 omp8comp-loop 用")
    ap.add_argument("--table", default=None, help="infer：存好的沒有推論的倍率表 overlap.tsv（四段欄）；和 --segments 一起給（三段推論因子，對照欄用）")
    ap.add_argument("--parents", default=None, help="overlap：按題分類：tool=類別 逗號分隔（omp_spmv=omp_num,omp_gemv=omp_num,...）；一個 tool 自己的格子不夠時先看它的類別那一列（輸入要有），再看全類合併。預設沒有")
    ap.add_argument("--k1", choices=["one", "measured"], default="one", help="overlap：k＝1 那一格是定義的 1（預設）或量到的（例如「15 核共用、每工具 15 條、睡眠等待」表；輸入要有 k＝1 的列）")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    classes = [c.strip() for c in a.classes.split(",") if c.strip()]
    if not classes or len(set(classes)) != len(classes) or POOL in classes:
        sys.exit("--classes: need distinct class names, and %r is reserved for the pooled rows" % POOL)
    if a.parents:
        if a.kind != "overlap":
            sys.exit("--parents is for the overlap table only")
        for part in a.parents.split(","):
            t_, _, p_ = part.partition("=")
            t_, p_ = t_.strip(), p_.strip()
            if not t_ or not p_ or t_ not in classes or p_ in classes or p_ == POOL or t_ in PARENTS:
                sys.exit("--parents: each item is TOOL=PARENT with TOOL in --classes, PARENT not in --classes (its rows are only read), no repeated TOOL; got %r" % part)
            PARENTS[t_] = p_
    if a.segments and a.kind not in ("overlap", "infer"):
        sys.exit("--segments is for the overlap and infer tables only")
    if a.kind == "infer" and bool(a.segments) != bool(a.table):
        sys.exit("for the infer table --segments (the per-segment factors of the inference rows) and --table (the stored overlap.tsv with the four-segment columns) are given together")
    if a.table and a.kind != "infer":
        sys.exit("--table is for the infer table only")
    if a.k1 == "measured" and a.kind != "overlap":
        sys.exit("--k1 measured is for the overlap table only")
    if a.min_rounds < 1 or a.min_groups < 1:
        sys.exit("--min-rounds and --min-groups must be >= 1")
    if os.path.lexists(a.out):
        sys.exit("%s exists (not overwritten)" % a.out)
    if not os.path.isdir(os.path.dirname(os.path.abspath(a.out))):
        sys.exit("the folder of --out does not exist: %s" % os.path.dirname(os.path.abspath(a.out)))
    if a.threads8 < 1 or a.threads15 < 1:
        sys.exit("--threads8 and --threads15 must be >= 1")
    try:
        cores_set = tuple(sorted(int(x) for x in a.cores.split(",")))
    except ValueError:
        cores_set = ()
    if not cores_set or len(set(cores_set)) != len(cores_set) or any(c not in CORES for c in cores_set):
        sys.exit("--cores must be 8, 15 or 8,15, got %r" % a.cores)
    total = {8: a.threads8, 15: a.threads15}
    config = {8: a.config8, 15: a.config15}

    def th(cores, k):   # threads 欄的文字，同時也是輸入列 threads 欄要等於的值
        return threads_text(config[cores], total[cores], k)
    pre = []
    if a.min_groups <= 1 and os.path.isfile(a.measured) and has_header(a.measured, "n_groups"):
        pre.append("note: the input has an n_groups column but --min-groups is %d: the groups are not checked" % a.min_groups)
    if a.kind == "overlap":
        got = read_measured(a.measured, classes, "mult", ((1,) + PLANNED_K) if a.k1 == "measured" else PLANNED_K, a.min_groups > 1, cores_set, th, any(config[c] == "part" for c in cores_set))
        pre += consistency_notes(got, classes)
        rows, notes = fill_overlap(got, classes, a.min_rounds, th, a.min_groups, cores_set, a.k1 == "measured")
        head, fmt = "tool\tcores\tcopies\tmult\tsource\tbasis\tthreads\n", "%s\t%d\t%d\t%.6f\t%s\t%s\t%s\n"
        if a.segments:   # omp8mem-loop 與 omp8comp-loop：每列多三段的倍數與來源
            segin = read_segments(a.segments, classes, cores_set, a.k1 == "measured")
            segs, kend, snotes = fill_segments(segin, classes, cores_set, a.k1 == "measured")
            rows, mnotes = merge_segments(rows, segs, kend)
            notes = notes + snotes + mnotes
            head = "tool\tcores\tcopies\tmult\tsource\tbasis\tthreads\tmult_compile\tsrc_compile\tmult_startup\tsrc_startup\tmult_check\tsrc_check\tseg_basis\n"
            fmt = "%s\t%d\t%d\t%.6f\t%s\t%s\t%s\t%.6f\t%s\t%.6f\t%s\t%.6f\t%s\t%s\n"
    else:
        got = read_measured(a.measured, classes, "factor", None, a.min_groups > 1, cores_set, th, any(config[c] == "part" for c in cores_set))
        pre += consistency_notes(got, classes)
        rows, notes = fill_infer(got, classes, a.min_rounds, th, a.min_groups, cores_set)
        head, fmt = "tool\tcores\tcopies\tfactor\tsource\tbasis\tthreads\n", "%s\t%d\t%d\t%.6f\t%s\t%s\t%s\n"
        if a.segments:   # 三段的推論因子（對照欄用）：timed 的欄不變，後面多九欄
            segin = read_infer_segments(a.segments, classes, cores_set)
            extra, snotes = fill_infer_segments(rows, segin, read_table_segs(a.table, cores_set), classes, cores_set)
            rows = [r + extra[(r[0], r[1], r[2])] for r in rows]
            notes = notes + snotes
            head = "tool\tcores\tcopies\tfactor\tsource\tbasis\tthreads\tf_compile\tsrc_compile\ttab_compile\tf_startup\tsrc_startup\ttab_startup\tf_check\tsrc_check\ttab_check\n"
            fmt = "%s\t%d\t%d\t%.6f\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n"
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(head)
        for r in rows:
            f.write(fmt % r)
    cnt = {}
    for t, c, k, v, s, b, _th, *_seg in rows:
        cnt.setdefault((t, c), {})
        cnt[(t, c)][s] = cnt[(t, c)].get(s, 0) + 1
    print("wrote %s: %d rows" % (a.out, len(rows)))
    for (t, c), d in sorted(cnt.items()):
        print("  %s %d cores: %s" % (t, c, ", ".join("%s %d" % kv for kv in sorted(d.items()))))
    for n in pre:
        print(n)
    for n in notes:
        print("note: " + n)


if __name__ == "__main__":
    main()
