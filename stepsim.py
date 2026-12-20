#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""逐步（一個 ubatch 一步）的閉環模擬器，照 llama-server 的迴圈一步一步排。標準函式庫，python3 -B -I。

  python3 -B -I stepsim.py rules  --run RUN_DIR [--gap-ms 0.1] [--out DIR]     規則核對：server 的批與 ubatch 切法對 steprec
  python3 -B -I stepsim.py table  --run RUN_DIR --out DIR [--from-s A --to-s B]                      每種 ubatch 的耗時表（真實步內時間）與兩步之間的表
  python3 -B -I stepsim.py tabcheck --run RUN_DIR --out DIR                                          表的核對：同資料內、前半建後半驗、後半建前半驗
  python3 -B -I stepsim.py ctxcheck --run RUN_DIR --out DIR                                          表依上下文（門檻 500）分格的核對，不分格的表（none）對 D／DM／DMP
  （其他子命令：slots、savetables、open、whatif、closed）；open／closed／table／tabcheck 都有 --ctx D|DM|DMP|none（預設 DMP；none ＝ 不依上下文分格的表）

RUN_DIR 有 REC/（requests.tsv、tools.tsv、meta.json）與 steprec.txt（錄製器寫的逐步紀錄，每步有 t_ns、t_comp_ns、t_end_ns；不在本 repo 內。rules／table／tabcheck／ctxcheck／slots／savetables 一定要有它；open／closed／whatif 沒給 --tables（或 --workload 與 --agents）時也要，給了存好的表就不用）。
規則依 llama.cpp e95426f16982 的 llama-server 行為：
  1. server 一圈 ＝ 一批 ＝ 一次 llama_decode：先放每個「正在生成」的 slot 的 1 個 token（slot 編號序、要輸出），
     再放「還在讀 prompt」的 slot 的 prompt token（slot 編號序），每個 slot 放 min(剩餘, N_BATCH − 已放)。
  2. 這一批在 llama_decode 內用 split_equal(N_UBATCH, sequential=false, n_keep_tail=0) 切成 ubatch：
     每個 ubatch 取「當時還有未用 token 的所有序列」，每條序列拿同樣多個 token：n ＝ min(各序列剩餘, N_UBATCH // 序列數)。
  3. 整批算完才取樣：每個有輸出的序列得到一個 token；讀完 prompt 的序列同一圈得到第一個 token。
"""
import argparse
import bisect
import itertools
import json
import os
import re
import statistics as st
import sys
from collections import Counter, defaultdict

N_BATCH = 2048      # common/common.h（沒給 -b）
N_UBATCH = 512      # -ub 512
GAP_IN_CALL_MS = 0.1  # 同一次 llama_decode 內相鄰 ubatch 的空檔上限
OMP_GAP_IN_CALL_MS = 0.2   # 題號以 omp_ 開頭的 workload 的切圈門檻：這類紀錄的相鄰空檔中，同一圈內的最大約 0.115 ms，其餘都在 0.3 ms 以上，0.12–0.3 ms 之間沒有，0.2 ms 位於這段空區間
OMP_GAP_WARN_MS = (0.15, 0.3)   # 題號以 omp_ 開頭的 workload 的紀錄若有空檔落在這一段就警告筆數（不自動處理）
_GAP_CACHE = {}


def gap_in_call_ms(run):
    """切圈門檻：題號（REC/requests.tsv 的 problem 欄）以 omp_ 開頭的 workload 用 OMP_GAP_IN_CALL_MS，其餘用 GAP_IN_CALL_MS。
    建表（存表）、slot 配對、規則核對都用同一個門檻。"""
    key = os.path.abspath(run)
    if key not in _GAP_CACHE:
        path = os.path.join(run, "REC", "requests.tsv")
        omp = False
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as f:
                head = f.readline().rstrip("\n").split("\t")
                if "problem" in head:
                    i = head.index("problem")
                    for line in f:
                        v = line.rstrip("\n").split("\t")
                        if len(v) > i and v[i]:
                            omp = v[i].startswith("omp_")
                            break
        _GAP_CACHE[key] = OMP_GAP_IN_CALL_MS if omp else GAP_IN_CALL_MS
    return _GAP_CACHE[key]


def gap_warning(ubs, run):
    """題號以 omp_ 開頭的 workload 的紀錄：相鄰 ubatch 的空檔落在 0.15–0.3 ms（0.2 ms 門檻附近，分圈可能不穩）的筆數；沒有或不是這類 workload 回傳 None。只警告，不自動處理。"""
    if gap_in_call_ms(run) != OMP_GAP_IN_CALL_MS:
        return None
    lo, hi = OMP_GAP_WARN_MS
    n = sum(1 for a, b in zip(ubs, ubs[1:]) if a["te"] is not None and b["te"] is not None and lo <= (b["t"] - a["te"]) / 1e6 < hi)
    return "WARNING: %d gaps between adjacent ubatches fall in %.2f-%.2f ms, next to the in-call gap threshold %.2f ms (not handled automatically)" % (n, lo, hi, OMP_GAP_IN_CALL_MS) if n else None


# ---------------------------------------------------------------- 讀檔
def read_tsv(path):
    with open(path, encoding="utf-8") as f:
        head = f.readline().rstrip("\n").split("\t")
        return [dict(zip(head, line.rstrip("\n").split("\t"))) for line in f if line.strip()]


def read_steprec(path):
    """每個 ubatch 一個 dict：u, t, tc, te（ns；tc、te 缺＝None）、runs=[(sid, n, pos_first, pos_last, nout)]、ntok、nout。"""
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.startswith("#"):
                continue
            a = line.rstrip("\n").split("\t")
            runs = []
            for r in a[6].split(";"):
                sid, _row, n, pf, pl, nout = map(int, r.split(","))
                runs.append((sid, n, pf, pl, nout))
            tc = int(a[7]) if len(a) > 7 else None
            te = int(a[8]) if len(a) > 8 else None
            if tc is not None and tc < 0:
                tc = te = None
            out.append({"u": int(a[0]), "t": int(a[1]), "tc": tc, "te": te, "runs": runs, "ntok": int(a[3]), "nout": int(a[4])})
    return out


# ---------------------------------------------------------------- server 的規則
def split_equal(batch, n_ubatch=N_UBATCH):
    """batch: [(seq, tokens)] 依批內第一個 token 的先後。回傳 ubatch 清單，每個是 [(seq, n)]（照 llama-batch.cpp，n_keep_tail＝0）。"""
    left = [[s, n] for s, n in batch if n > 0]
    ubs = []
    while True:
        sets = [x for x in left if x[1] > 0]
        if not sets:
            break
        n_seqs = len(sets)
        n = min(min(x[1] for x in sets), n_ubatch // n_seqs)
        if n < 1:  # 序列數 > n_ubatch：每個 ubatch 最多 n_ubatch 條（資料裡 ≤ 32 條，不會發生）
            sets = sets[:n_ubatch]
            n = 1
        for x in sets:
            x[1] -= n
        ubs.append([(x[0], n) for x in sets])
    return ubs


def build_batch(decode_seqs, prompts, n_batch=N_BATCH):
    """server 一圈的批。decode_seqs：[seq]（slot 編號序）；prompts：[(seq, 剩餘 prompt token)]（slot 編號序）。
    回傳 (批 [(seq, tokens)], 每個 prompt 這圈放了幾個 token)。"""
    batch = [(s, 1) for s in decode_seqs]
    used = len(batch)
    took = {}
    for s, rem in prompts:
        if used >= n_batch:
            took[s] = 0
            continue
        k = min(rem, n_batch - used)
        took[s] = k
        used += k
        if k > 0:
            batch.append((s, k))
    return batch, took


# ---------------------------------------------------------------- 規則核對
def group_calls(ubs, gap_ms):
    """steprec 的 ubatch 依空檔分成「同一次 llama_decode」的組。"""
    calls = []
    for i, ub in enumerate(ubs):
        if (calls and ub["te"] is not None and ubs[i - 1]["te"] is not None
                and (ub["t"] - ubs[i - 1]["te"]) / 1e6 < gap_ms):
            calls[-1].append(ub)
        else:
            calls.append([ub])
    return calls



def call_summary(c):
    """一次呼叫：每個序列的 token 總數與輸出數，依批內先後。"""
    tot, no, order = {}, {}, []
    for ub in c:
        for sid, n, pf, pl, o in ub["runs"]:
            if sid not in tot:
                tot[sid] = 0
                no[sid] = 0
                order.append(sid)
            tot[sid] += n
            no[sid] += o
    return order, tot, no



def classify_calls(calls):
    """每一圈：dec ＝ decode 的序列（這圈只有 1 個 token、有輸出，且緊鄰的上一圈也有它並有輸出）、pro ＝ 讀 prompt 的序列。"""
    out = []
    prev = {}
    for ci, c in enumerate(calls):
        order, tot, no = call_summary(c)
        dec, pro = [], []
        for sid in order:
            if tot[sid] == 1 and no[sid] == 1 and sid in prev and prev[sid][0] == ci - 1 and prev[sid][1] >= 1:
                dec.append(sid)
            else:
                pro.append(sid)
        out.append({"dec": dec, "pro": pro, "tot": tot, "no": no, "order": order})
        for sid in order:
            prev[sid] = (ci, no[sid])
    return out


def episodes(calls):
    """每個序列的「讀 prompt 的過程」與「decode 的過程」。回傳清單，每筆：
    {sid, call0（第一次讀的那圈）, chunks（每圈讀的 token 數）, call_done（讀完、取樣出第一個 token 的那圈）, n_dec（之後的 decode 圈數）, last_call,
    full（和 chunks 對齊：讀這一塊的那圈是不是放滿 N_BATCH）}。
    decode 圈 ＝ 這圈該序列只有 1 個 token、有輸出，且緊鄰的上一圈也有這個序列並且它有輸出。
    讀 prompt 中的序列可能整圈一個 token 都沒分到：批照 slot 編號填，前面的 slot 把 N_BATCH 吃滿。中間隔的圈全是滿批、
    而且讀入位置接著上一次的，仍算同一段。"""
    open_ep = {}
    eps = []
    prev = {}   # sid -> (圈編號, 該圈輸出數, 該圈最後一個位置)
    full = []   # 每一圈是否放滿 N_BATCH
    for ci, c in enumerate(calls):
        order, tot, no = call_summary(c)
        first_pos, last_pos = {}, {}
        for ub in c:
            for sid, _n, pf, pl, _o in ub["runs"]:
                first_pos.setdefault(sid, pf)
                last_pos[sid] = pl
        full.append(sum(tot.values()) >= N_BATCH)
        for sid in order:
            is_dec = tot[sid] == 1 and no[sid] == 1 and sid in prev and prev[sid][0] == ci - 1 and prev[sid][1] >= 1
            ep = open_ep.get(sid)
            if is_dec and ep is not None and ep["call_done"] is not None:
                ep["n_dec"] += 1
                ep["last_call"] = ci
            else:
                cont = ep is not None and ep["call_done"] is None and sid in prev and (
                    prev[sid][0] == ci - 1 or (all(full[prev[sid][0] + 1:ci]) and first_pos[sid] == prev[sid][2] + 1))
                if not cont:
                    if ep is not None and ep["call_done"] is None:
                        ep["interrupted"] = True   # 還沒讀完就消失（不應發生）
                    ep = {"sid": sid, "call0": ci, "chunks": [], "full": [], "call_done": None, "n_dec": 0, "last_call": ci}
                    open_ep[sid] = ep
                    eps.append(ep)
                ep["chunks"].append(tot[sid])
                ep["full"].append(full[ci])
                ep["last_call"] = ci
                if no[sid] >= 1:
                    ep["call_done"] = ci
            prev[sid] = (ci, no[sid], last_pos[sid])
    return eps



def predict_chunks(prompt_eval, continuing, n_ubatch=N_UBATCH, user_break=0):
    """一個請求的 prompt 在 server 裡切成幾塊（每塊在不同的一圈讀）。依 server-context.cpp（檢查點相關的斷點）：
    ① 接續前面對話的請求（不是這題的第一個請求）：新 token 一開頭是上一輪 assistant 結尾的 2 個 token（沒進快取的結束 token 與換行），
       下一個 token 是 user 訊息的開頭，這裡斷開（該 slot 還沒有檢查點，或這是最後一個 user 訊息）→ 第一塊 2 個 token。
    ② 剩下的在「還剩 4 + n_ubatch(=516) 個」與「還剩 4 個」處斷開。
    ③ 新對話、快取比第一則使用者訊息的起點小（紀錄裡只有快取 0）時，在那個起點先斷開（4526–4534；user_break＝起點 − 快取，0＝沒有這個斷點；
       起點的來源見 first_user_start）。這時斷點照原始碼取：起點、還剩 516 個、還剩 4 個。
    不含批容量（2048 − decode token 數）造成的斷開；prompt 在 2048 以內時用不到。
    ③ 只套在每題第一個請求。這個函式不處理的情形：接續請求因 slot 被別的對話用掉而從低快取重讀時，server 改在使用者訊息開頭斷
    （已知使用者訊息起點時由 request_chunks 改用 reread_chunks）；
    沒套 ③ 的分支用「剩超過 517 才斷」而原始碼是「超過 516」（差一，儲存的紀錄裡沒有請求落在那裡）；上一個回答撞 4096 後開頭是 3 個 token 不是 2 個；
    批容量 2048 時 slot 的先後（server 照 slot 編號、這裡照 agent 編號）。"""
    if not continuing and 0 < user_break < prompt_eval:
        points = sorted({0, user_break, prompt_eval} | {prompt_eval - d for d in (4 + n_ubatch, 4) if prompt_eval > d})
        return [b - a for a, b in zip(points, points[1:])]
    chunks = []
    rem = prompt_eval
    if continuing and rem > 2:
        chunks.append(2)
        rem -= 2
    if rem > 4 + n_ubatch + 1:
        chunks.append(rem - (4 + n_ubatch))
        rem = 4 + n_ubatch
    if rem > 4:
        chunks.append(rem - 4)
        rem = 4
    if rem > 0:
        chunks.append(rem)
    return chunks


def lang_of(problem):
    """題目語言由題號分：MultiPL-E 的 mple_ 開頭是 C++，其餘是 Verilog（題集見 docs/SOURCES.md）；
    題號帶 # 的是 repo-loop 的題目（Multi-SWE-bench，repo#編號），整個當一類（系統提示相同）。
    題號以 omp_ 開頭的題目（ParEval 的 C++／OpenMP 數值函式題）整個當一類（系統提示相同；第一則使用者訊息的起點由紀錄取，和 verilog-loop 同法）。"""
    if problem.startswith("omp_"):
        return "omp"
    if "#" in problem:
        return "repo"
    return "cpp" if problem.startswith("mple_") else "verilog"


def user_break_lines(reqs):
    """③ 的起點與套用次數，印在 rules／closed／open 的輸出裡；推不出起點時警告，不無聲關掉規則。"""
    starts = {lang_of(r["problem"]): r["user_start"] for r in reqs if r["user_start"]}
    out = ["new conversation break before the first user message (rule 3): start token %s; requests with user_break>0: %d" % (
        ", ".join("%s %d" % kv for kv in sorted(starts.items())) or "none", sum(1 for r in reqs if r["user_break"]))]
    miss = Counter(lang_of(r["problem"]) for r in reqs if r["first"] and r["cache"] == 0 and not r["user_start"])
    steps = next((r["step_starts"] for r in reqs if r.get("step_starts")), None)
    if steps and len(steps) == 1:
        out[0] += " (repo: from the first chunk of the first requests with cache 0 in the step record)"
    if steps and len(steps) > 1:
        out.append("WARNING: the first requests with cache 0 broke at different places in the step record (%s): rule 3 was NOT applied to repo-loop" % ", ".join(map(str, steps)))
    seen = sorted({r["cache"] for r in reqs if r["first"] and r["cache"] > 0 and lang_of(r["problem"]) == "repo"}) if not steps else []
    if len(seen) > 1:
        out.append("WARNING: the first requests of this workload reused different prefix lengths (%s), so the start of the first user message is not known: rule 3 was NOT applied" % ", ".join(map(str, seen)))
    for lang, k in sorted(miss.items()):
        out.append("WARNING: %d first requests (%s) have cache 0 but this record gives no start position for that language: rule 3 was NOT applied to them" % (k, lang))
    return out


def first_user_start(first_requests):
    """第一則使用者訊息從第幾個 token 開始，每種語言一個，由這次紀錄算出、不是參數：server 在新對話的第一則使用者訊息開頭設檢查點，之後的新對話沿用到那裡，
    所以取該語言「每題第一個請求」裡非零快取值的最小值（VerilogEval／混合題的紀錄：Verilog 35、C++ 54）。語言由題號分（MultiPL-E 的 mple_ 開頭是 C++）。"""
    u, seen = {}, set()
    for r in first_requests:
        lang = lang_of(r["problem"])
        if r["cache"] > 0:
            u[lang] = min(r["cache"], u.get(lang, r["cache"]))
            if lang == "repo":
                seen.add(r["cache"])
    if len(seen) > 1:   # repo：各題沿用到的長度不同就不套，不挑一個
        del u["repo"]
    return u


SLOT_NONE = 10 ** 6   # 沒有 slot 資料的序列排在最後，彼此照 agent 編號
REUSE_SLACK = 516   # 結尾 4＋512 個 token 本來就可能重讀
CKPT_MIN_STEP = 8192   # 檢查點最小間距（-cms 預設，common/common.h；server 旗標沒有指定 -cms）
REREAD_HEAD = 3        # 接續請求的 cache 離最後一則使用者訊息起點 ≤ 這個數 ＝ 常態（開頭 2 個結束 token，上一輪撞 4096 上限時 3 個），不用規則 1
USER_START_D = 1       # 接續請求的使用者訊息起點 ＝ 上一個請求的 prompt token 數 ＋ 它輸出的 token 數 ＋ 這個常數（rules 子命令的 U5 列出每份紀錄上實際的差值分布）
_RULES = os.environ.get("STEPSIM_RULES", "both")   # both（預設）、old（兩條都不加）、rr（只加規則 1）、slot（只加規則 2）；核對與拆解用
if _RULES not in ("both", "old", "rr", "slot"):
    sys.exit("STEPSIM_RULES must be both, old, rr or slot")
RULES_RR = _RULES in ("both", "rr")       # 規則 1：重讀時在使用者訊息開頭斷開
RULES_SLOT = _RULES in ("both", "slot")   # 規則 2：一圈裡照 slot 編號先後
RULES_OLD = _RULES == "old"


class RereadState:
    """規則 1 的逐圈狀態：接續請求從空快取整段重讀。照 server-context.cpp，一圈一圈走：
    一圈從目前位置起放 token，每放一個之後：① 下一個 token 是使用者訊息開頭，且（已是最後一個使用者訊息，或這個 slot 的檢查點是空的，或離最後一個檢查點超過
    CKPT_MIN_STEP）→ 這圈到此為止；② 還剩 4＋n_ubatch 或 4 個 → 到此為止；批滿（2048）也到此為止（由呼叫端的 build_batch 決定）。
    每圈放完（decode 之前）建檢查點的條件：這圈從使用者訊息開頭開始、或這圈放完已近 prompt 尾（剩不到 n_ubatch）或整個 prompt 放完、
    slot 記憶體已有內容（從位置 0 開始的第一圈還沒有）、且（沒有檢查點，或這圈從最後一個使用者訊息開始，或近尾，或離最後檢查點超過 CKPT_MIN_STEP）。
    檢查點會影響之後哪些使用者訊息開頭要斷，所以批容量造成的切口也會改變後面的斷點。起始：從空快取重讀，舊檢查點全被清掉（4310-4320 的 erase）。
    starts＝這個 prompt 裡各使用者訊息的起點。"""
    __slots__ = ("n", "total", "ust", "last_user", "ckpts", "end")

    def __init__(self, total, starts, cache=0):
        self.n, self.total = cache, total
        self.ust, self.last_user = set(starts), max(starts)
        # 起始檢查點：cache 0（整段重讀）＝全被清掉；cache > 0 ＝ server 還原了位置 cache 的那個檢查點（n_past 取 cur.n_tokens，4300-4308），
        # 比它新的都被清掉（erase），所以最後一個檢查點就是 cache
        self.ckpts, self.end = ([cache] if cache > 0 else []), None

    def chunk_end(self):
        if self.end is None:
            n = self.n
            while n < self.total:
                n += 1
                if n < self.total and n in self.ust and (n == self.last_user or not self.ckpts or n > self.ckpts[-1] + CKPT_MIN_STEP):
                    break
                if any(self.total == n + min(N_BATCH, off) for off in (4 + N_UBATCH, 4)):
                    break
            self.end = n
        return self.end

    def remaining(self):
        return self.chunk_end() - self.n

    def advance(self, k):
        start, self.n, self.end = self.n, self.n + k, None
        near_end = self.total < self.n + N_UBATCH
        make = self.n == self.total or start in self.ust or near_end
        if make and start == 0:
            make = False    # slot 記憶體是空的（pos_min < 0）
        if make and self.ckpts and not (start == self.last_user or near_end or start > self.ckpts[-1] + CKPT_MIN_STEP):
            make = False
        if make:
            self.ckpts.append(start)
        return self.n == self.total


def reread_chunks(total, starts, cache=0):
    """批容量不限時的分塊（沒有被批容量切開）。total＝整個 prompt 的 token 數（含 cache）。"""
    st, out = RereadState(total, starts, cache), []
    while st.n < total:
        k = st.remaining()
        out.append(k)
        st.advance(k)
    return out


def reread_consistent(total, starts, obs, full, cache=0):
    """照錄下來的每一圈（每圈讀的 token 數 obs、該圈是否放滿批 full）走一遍狀態機：每圈不能超過規則給的下一個斷點，
    沒放滿批的圈必須剛好停在斷點上（放滿批的圈可以更早停，那是批容量），最後剛好讀完。"""
    st = RereadState(total, starts, cache)
    for k, f in zip(obs, full):
        rem = st.remaining()
        if k > rem or (k < rem and not f):
            return False
        st.advance(k)
    return st.n == total


def request_chunks(r):
    """一個請求的讀入分塊：從低快取整段重讀的接續請求用 reread_chunks（規則 1），其餘用 predict_chunks。"""
    if RULES_RR and r.get("user_starts") and not r["first"]:
        return reread_chunks(r["cache"] + r["prompt_eval"], r["user_starts"], r["cache"])
    return predict_chunks(r["prompt_eval"], not r["first"], user_break=r.get("user_break", 0))


def repo_step_starts(run, reqs):
    """repo-loop 的第 3 條起點：快取 0 的新對話第一個請求，在步紀錄裡第一段讀的 token 數。
    依據是 server 原始碼（沒有檢查點時在第一則使用者訊息處斷開）。回傳觀察到的值（排序、不重複；要只有一個才用）；
    步紀錄和存好的值都沒有時回傳 None（照 first_user_start 由快取值推）。存表時把值寫進表的 REC/meta.json，沒有 steprec 也讀得到。"""
    path = os.path.join(run, "REC", "meta.json")
    meta = json.load(open(path, encoding="utf-8")) if os.path.isfile(path) else {}
    if "repo_start_from_steps" in meta:
        return meta["repo_start_from_steps"]
    steprec = os.path.join(run, "steprec.txt")
    if not os.path.isfile(steprec) or "t0_monotonic_ns" not in meta:
        return None
    calls = group_calls([u for u in read_steprec(steprec) if u["te"] is not None], gap_in_call_ms(run))
    eps = episodes(calls)
    mt = match_requests(eps, calls, reqs, meta["t0_monotonic_ns"])[0]
    return sorted({eps[j]["chunks"][0] for i, j in mt.items()
                   if reqs[i]["first"] and reqs[i]["cache"] == 0 and lang_of(reqs[i]["problem"]) == "repo"}) or None


def load_requests(run):
    rows = read_tsv(os.path.join(run, "REC", "requests.tsv"))
    out = []
    first_of_problem = {}
    last_problem = {}
    for r in rows:
        a = int(r["agent"])
        r["_agent"] = a
        r["_first"] = last_problem.get(a) != r["problem"]
        last_problem[a] = r["problem"]
        out.append({"agent": a, "round": int(r["round"]), "problem": r["problem"], "first": r["_first"], "kind": r.get("kind", ""),
                    "attempt": r.get("attempt", ""), "prompt_eval": int(r["prompt_eval_tokens"]), "cache": int(r["cache_tokens"]),
                    "gen": int(r["gen_tokens"]), "t_sent": float(r["t_sent"]), "t_first": float(r["t_first_token"]),
                    "t_done": float(r["t_done"]), "finish": r["finish"], "cut": r.get("cut") == "1",
                    "prompt_tokens": int(r.get("prompt_tokens") or 0)})
    u = first_user_start([x for x in out if x["first"]])
    seen = repo_step_starts(run, out) if any(lang_of(x["problem"]) == "repo" for x in out) else None
    if seen:   # 步紀錄有得看就以它為準；比它長的快取命中不改起點
        if len(seen) == 1:
            u["repo"] = seen[0]
        else:
            u.pop("repo", None)
        for x in out:
            x["step_starts"] = seen
    for x in out:
        x["user_start"] = u.get(lang_of(x["problem"]), 0)
        x["user_break"] = x["user_start"] - x["cache"] if x["first"] and x["cache"] < x["user_start"] else 0
    attach_user_starts(out)
    attach_slots(run, out)
    return out


def attach_slots(run, reqs):
    """每個請求錄下的 slot（規則 2）：先讀 REC/slots.tsv（存表時寫的），沒有就由 run 資料夾的 steprec 對出來；都沒有就是 None（照 agent 編號排）。"""
    for r in reqs:
        r["slot"] = None
    path = os.path.join(run, "REC", "slots.tsv")
    if os.path.isfile(path):
        m = {(int(x["agent"]), int(x["round"])): int(x["slot"]) for x in read_tsv(path) if x["slot"] != ""}
        for r in reqs:
            r["slot"] = m.get((r["agent"], r["round"]))
        return
    m = request_slots(run, reqs)
    for i, sid in (m or {}).items():
        reqs[i]["slot"] = sid


def request_slots(run, reqs):
    steprec, metap = os.path.join(run, "steprec.txt"), os.path.join(run, "REC", "meta.json")
    if not os.path.isfile(steprec) or not os.path.isfile(metap):
        return None
    meta = json.load(open(metap, encoding="utf-8"))
    if "t0_monotonic_ns" not in meta:
        return None
    calls = group_calls([u for u in read_steprec(steprec) if u["te"] is not None], gap_in_call_ms(run))
    eps = episodes(calls)
    mt = match_requests(eps, calls, reqs, meta["t0_monotonic_ns"])[0]
    return {i: eps[j]["sid"] for i, j in mt.items()}


def cmd_slots(a):
    """slots：由 steprec 對出每個請求的 slot，寫成 REC/slots.tsv（存好的表沒有 steprec，閉環／開環從這個檔讀 slot）。"""
    reqs = load_requests(a.run)
    m = request_slots(a.run, reqs)
    if m is None:
        sys.exit("%s has no steprec.txt or t0 in meta" % a.run)
    out = a.out or os.path.join(a.run, "REC", "slots.tsv")
    with open(out, "w", encoding="utf-8") as f:
        f.write("agent\tround\tslot\n")
        for i, r in enumerate(reqs):
            f.write("%d\t%d\t%s\n" % (r["agent"], r["round"], m.get(i, "")))
    mx = max(m.values()) if m else -1
    print("slots of %d of %d requests -> %s (largest slot %d, N_SLOTS %d)" % (len(m), len(reqs), out, mx, N_SLOTS))
    if mx >= N_SLOTS:
        sys.exit("a recorded slot is at least N_SLOTS: change N_SLOTS")


def total_prompt(x):
    return x["prompt_tokens"] or (x["cache"] + x["prompt_eval"])


def attach_user_starts(reqs):
    """規則 1 的輸入：接續請求沒有讀到上一輪結尾（cache + REREAD_HEAD < 最後一則使用者訊息的起點；常態是 cache ＋ 2 ＝ 起點，上一輪輸出撞上限時 ＋ 3）時，這段對話各使用者訊息的起點。第一則 ＝ user_start（規則 3 的起點）；
    之後每一則 ＝ 上一個請求的 prompt token 數 ＋ 它輸出的 token 數 ＋ USER_START_D（由錄下的對話推；rules 子命令的 U5 列出實際的差值分布）。
    第一則的起點推不出來的對話（user_start 為 0）：不套，記在 r['rr_skip']。"""
    prev = {}
    for r in sorted(reqs, key=lambda r: (r["agent"], r["round"])):
        r["user_starts"] = None
        r["rr_skip"] = False
        if r["first"]:
            prev[r["agent"]] = (r, [r["user_start"]] if r["user_start"] else None)
            continue
        p, starts = prev.get(r["agent"], (None, None))
        if p is None or starts is None:
            r["rr_skip"] = p is not None and r["cache"] + REREAD_HEAD < total_prompt(p) + p["gen"] + USER_START_D
            prev[r["agent"]] = (r, None)
            continue
        starts = starts + [total_prompt(p) + p["gen"] + USER_START_D]
        if r["cache"] + REREAD_HEAD < starts[-1]:   # 沒有讀到上一輪結尾：新的使用者訊息前面還有 2、3 個結束 token 以外的 token 要讀
            r["user_starts"] = list(starts)
        prev[r["agent"]] = (r, starts)


def match_requests(eps, calls, reqs, t0):
    """REC 的請求對到 steprec 的 prompt episode：讀入 token 總數、decode 圈數（gen−1）、時間窗都要相符。回傳 {請求索引: episode 索引}、未對上的請求、有多個候選的請求數。"""
    info = []
    for e in eps:
        if e["call_done"] is None:
            info.append(None)
            continue
        tstart = (calls[e["call0"]][0]["t"] - t0) / 1e9
        tdone = (calls[e["call_done"]][-1]["te"] - t0) / 1e9
        info.append((sum(e["chunks"]), e["n_dec"], tstart, tdone))
    used = set()
    res = {}
    unmatched = []
    multi = 0
    order = sorted(range(len(reqs)), key=lambda i: reqs[i]["t_sent"])
    for i in order:
        r = reqs[i]
        cand = []
        for j, x in enumerate(info):
            if x is None or j in used:
                continue
            tok, nd, ts, td = x
            if tok != r["prompt_eval"] or nd != r["gen"] - 1:
                continue
            if ts < r["t_sent"] - 0.05 or td > r["t_first"] + 0.02:
                continue
            cand.append((abs(r["t_first"] - td), j))  # 第一個 token 在這個 episode 最後一步算完之後不久到 client；取時間差最小的候選
        if not cand:
            unmatched.append(i)
            continue
        if len(cand) > 1:
            multi += 1
        cand.sort()
        res[i] = cand[0][1]
        used.add(cand[0][1])
    return res, unmatched, multi


def cmd_rules(a):
    run = a.run
    ubs = read_steprec(os.path.join(run, "steprec.txt"))
    meta = json.load(open(os.path.join(run, "REC", "meta.json"), encoding="utf-8"))
    t0, t1 = meta["t0_monotonic_ns"], meta["t_end_monotonic_ns"]
    lines = []

    def say(msg):
        lines.append(msg)
        print(msg)

    say("run %s: %d ubatches in steprec (window %.1f s from t0)" % (os.path.basename(run.rstrip("/")), len(ubs), (t1 - t0) / 1e9))
    # --- U：單一 ubatch 的形狀
    bad_equal = bad_cap = bad_dup = 0
    for ub in ubs:
        ns = {r[1] for r in ub["runs"]}
        if len(ns) != 1:
            bad_equal += 1
        n_seqs = len(ub["runs"])
        if ub["runs"][0][1] > N_UBATCH // n_seqs:
            bad_cap += 1
        if len({r[0] for r in ub["runs"]}) != n_seqs:
            bad_dup += 1
    say("U1 every run of a ubatch has the same length n: violated in %d of %d ubatches" % (bad_equal, len(ubs)))
    say("U2 n <= 512 // (runs in the ubatch): violated in %d" % bad_cap)
    say("U3 a sequence appears in only one run of a ubatch: violated in %d" % bad_dup)
    # --- C：一次 llama_decode（一圈）
    for g in (0.05, 0.1, 0.2, 0.3, 0.5):
        calls_g = group_calls(ubs, g)
        mism = 0
        for c in calls_g:
            if not call_matches_split_equal(c):
                mism += 1
        say("C0 gap threshold %.2f ms: %d calls, %d ubatches/call max %d, split_equal reproduces the call: %d mismatches" % (
            g, len(calls_g), len(ubs), max(len(c) for c in calls_g), mism))
    gap_ms = a.gap_ms if a.gap_ms is not None else gap_in_call_ms(run)
    calls = group_calls(ubs, gap_ms)
    say("chosen in-call gap threshold %.2f ms: %d calls" % (gap_ms, len(calls)))
    gw = gap_warning(ubs, run)
    if gw:
        say(gw)
    cnt = Counter(len(c) for c in calls)
    say("ubatches per call: " + ", ".join("%d:%d" % kv for kv in sorted(cnt.items())))
    # 分類：每次呼叫裡每個序列是 decode 還是讀 prompt
    prev_seen = {}   # sid -> (call index, 最後一個 ubatch 該序列的 nout)
    order_bad = cap_bad = out_bad = partial_not_full = 0
    ntok_over = 0
    kinds = Counter()
    mism_list = []
    for ci, c in enumerate(calls):
        tot = defaultdict(int)
        nout = defaultdict(int)
        first_order = []
        for ub in c:
            for sid, n, pf, pl, no in ub["runs"]:
                if sid not in tot:
                    first_order.append(sid)
                tot[sid] += n
                nout[sid] += no
        total = sum(tot.values())
        if total > N_BATCH:
            ntok_over += 1
        if not call_matches_split_equal(c):
            mism_list.append(ci)
        # decode ＝ 這圈只有 1 個 token、有輸出、且上一圈（緊鄰）也有這個序列而且上一圈它有輸出
        dec = []
        pro = []
        for sid in first_order:
            if tot[sid] == 1 and nout[sid] == 1 and sid in prev_seen and prev_seen[sid][0] == ci - 1 and prev_seen[sid][1] >= 1:
                dec.append(sid)
            else:
                pro.append(sid)
        if first_order != dec + pro:
            order_bad += 1
        if dec != sorted(dec) or pro != sorted(pro):
            cap_bad += 1  # 這裡借用變數：slot 編號序被違反的圈數
        # 讀 prompt 的序列：輸出只能在這圈最後一個 token（完成），或沒有輸出（還沒讀完）
        for sid in pro:
            if nout[sid] > 1:
                out_bad += 1
        incomplete = [sid for sid in pro if nout[sid] == 0]
        if incomplete and total != N_BATCH:
            partial_not_full += 1
        kinds[("dec%d" % len(dec), "pro%d" % len(pro))] += 1
        last = c[-1]
        for sid, n, pf, pl, no in last["runs"]:
            pass
        for sid in tot:
            # 這圈該序列最後一次出現的 nout
            for ub in reversed(c):
                hit = [r for r in ub["runs"] if r[0] == sid]
                if hit:
                    prev_seen[sid] = (ci, hit[0][4])
                    break
    say("C1 split_equal(512) re-cut of the batch rebuilt from each call reproduces the observed ubatch list: %d of %d calls mismatch" % (len(mism_list), len(calls)))
    say("C2 batch larger than n_batch=2048: %d calls" % ntok_over)
    say("C3 in the first ubatch decode tokens come before prompt tokens: violated in %d calls" % order_bad)
    say("C4 decode sequences and prompt sequences each in ascending slot (seq id) order: violated in %d calls" % cap_bad)
    say("C5 a prompt sequence has output on at most one token per call: violated %d times" % out_bad)
    say("C6 (naive rule \"a prompt left unfinished in a call means the batch is full\"; the breaks at the last 4 tokens / user-message start explain the rest, see E and R1): violated in %d calls" % partial_not_full)
    # C7：C6 違反的那些圈，這個序列下一次出現時讀了幾個 token、有沒有輸出（檢查「最後幾個 token 另成一批」的規則）
    info = []
    for ci, c in enumerate(calls):
        tot = defaultdict(int)
        no = defaultdict(int)
        for ub in c:
            for sid, n, pf, pl, o in ub["runs"]:
                tot[sid] += n
                no[sid] += o
        info.append((tot, no))
    follow = Counter()
    follow_first = Counter()
    for ci, (tot, no) in enumerate(info):
        total = sum(tot.values())
        for sid in tot:
            if no[sid] == 0 and not (tot[sid] == 1 and False) and total != N_BATCH:
                nxt = None
                for cj in range(ci + 1, min(ci + 6, len(info))):
                    if sid in info[cj][0]:
                        nxt = (info[cj][0][sid], info[cj][1][sid], cj - ci)
                        break
                follow[("none" if nxt is None else "next=%d tok, out=%d, %d calls later" % nxt)] += 1
                follow_first[tot[sid]] += 1
    say("C7 for the sequences of C6 (no output in this call, batch not full): tokens read in this call: " + ", ".join("%s:%d" % kv for kv in sorted(follow_first.items(), key=lambda x: -x[1])[:10]))
    say("C7 what the same sequence does at its next appearance: " + "; ".join("%s: %d" % kv for kv in follow.most_common(10)))
    say("call kinds (decode seqs, prompt seqs): " + ", ".join("%s/%s:%d" % (k[0], k[1], v) for k, v in kinds.most_common(14)))
    eps = episodes(calls)
    done = [e for e in eps if e["call_done"] is not None]
    say("E0 prompt episodes (one request each): %d, of which finished their prompt: %d, interrupted: %d" % (len(eps), len(done), sum(1 for e in eps if e.get("interrupted"))))
    say("E1 prompt chunks per episode (calls): " + ", ".join("%d:%d" % kv for kv in sorted(Counter(len(e["chunks"]) for e in done).items())))
    last4 = sum(1 for e in done if len(e["chunks"]) > 1 and e["chunks"][-1] == 4)
    multi = sum(1 for e in done if len(e["chunks"]) > 1)
    say("E2 episodes with more than one chunk whose LAST chunk is exactly 4 tokens: %d of %d" % (last4, multi))
    one = [e for e in done if len(e["chunks"]) == 1]
    say("E3 one-chunk episodes: token count distribution (n: count): " + ", ".join("%d:%d" % kv for kv in sorted(Counter(e["chunks"][0] for e in one).items(), key=lambda x: -x[1])[:10]))
    firsts = Counter(e["chunks"][0] for e in done if len(e["chunks"]) > 1)
    say("E4 first chunk of multi-chunk episodes (tokens: count): " + ", ".join("%d:%d" % kv for kv in sorted(firsts.items(), key=lambda x: -x[1])[:8]))
    pat = Counter()
    for e in done:
        ch = e["chunks"]
        if len(ch) == 3:
            pat[("2" if ch[0] == 2 else "x", "mid", "4" if ch[2] == 4 else "y")] += 1
    say("E5 three-chunk episodes shaped [2][middle][4]: " + ", ".join("%s: %d" % (k, v) for k, v in pat.most_common()))
    reqs = load_requests(run)
    mt, unm, multi = match_requests(eps, calls, reqs, t0)
    say("R0 REC requests %d: matched to a prompt episode (same read tokens, gen-1 decode calls, time window): %d, unmatched %d, with more than one candidate %d" % (len(reqs), len(mt), len(unm), multi))
    bad = []
    batch_only = 0
    r1_kind = Counter()   # 不符的請求依類別數（規則 1 之後剩下的逐類說明用）
    rr_ok = 0
    for i, j in mt.items():
        r = reqs[i]
        if RULES_RR and r.get("user_starts") and not r["first"]:   # 規則 1：照錄下的每一圈走狀態機（批容量切口照錄下的）
            if reread_consistent(r["cache"] + r["prompt_eval"], r["user_starts"], eps[j]["chunks"], eps[j]["full"], r["cache"]):
                rr_ok += 1
                continue
            pred = reread_chunks(r["cache"] + r["prompt_eval"], r["user_starts"], r["cache"])
        else:
            pred = request_chunks(r)
        if pred == eps[j]["chunks"]:
            continue
        # 預測的切點都在、多出來的切點全在放滿 N_BATCH 的圈尾 ＝ 只是批容量造成的（預測不含批容量），另外數
        cuts, want = list(itertools.accumulate(eps[j]["chunks"])), set(itertools.accumulate(pred))
        if want <= set(cuts) and all(f for c, f in zip(cuts, eps[j]["full"]) if c not in want):
            batch_only += 1
        else:
            bad.append((i, pred, eps[j]["chunks"]))
            r1_kind[("first request of a problem" if r["first"] else "low-cache re-read, rule 1 applied" if r.get("user_starts") else
                     "low-cache re-read, start of first user message unknown, rule 1 not applied" if r.get("rr_skip") else "normal continuing request")] += 1
    say("R1 prompt chunk rule ([2 if continuing][middle][4], break also at 516 left; new conversation read from below the first user message: break there) reproduces the observed chunk list: %d of %d requests differ; %d more have only extra cuts at calls that filled the batch (%d tokens), which the rule does not predict" % (len(bad), len(mt), batch_only, N_BATCH))
    if r1_kind:
        say("R1 requests that still differ, by class: " + "; ".join("%s: %d" % kv for kv in sorted(r1_kind.items())))
    n_rr = sum(1 for r in reqs if r.get("user_starts"))
    say("R1b rule 1 (a low-cache re-read breaks at user-message starts, server-context.cpp, checkpoint state per round): applied to %d requests, %d reproduce the observed rounds (cuts at full-batch calls taken as recorded); not applied (first user message start unknown): %d" % (
        n_rr, rr_ok, sum(1 for r in reqs if r.get("rr_skip"))))
    ds, prev_r = Counter(), {}
    idx_of = {id(r): i for i, r in enumerate(reqs)}
    for r in sorted(reqs, key=lambda r: (r["agent"], r["round"])):
        p = prev_r.get(r["agent"])
        prev_r[r["agent"]] = r
        if p is None or r["first"] or r["cache"] < total_prompt(p) or idx_of[id(r)] not in mt:   # 常態：cache ＝ 上一個 prompt ＋ 輸出 − 1，不小於上一個 prompt
            continue
        ds[(r["cache"] + eps[mt[idx_of[id(r)]]]["chunks"][0]) - (total_prompt(p) + p["gen"])] += 1
    say("U5 user-message start of a continuing request (cache + first chunk) minus (previous prompt + previous output tokens), over normal continuing requests: " +
        (", ".join("%+d: %d" % kv for kv in sorted(ds.items())) or "none") + "; constant used: %d" % USER_START_D)
    for i, pred, obs in bad[:6]:
        r = reqs[i]
        say("   agent %d round %d (%s, first=%s, prompt_eval %d, cache %d): predicted %s observed %s" % (r["agent"], r["round"], r["problem"], r["first"], r["prompt_eval"], r["cache"], pred, obs))
    for x in user_break_lines(reqs):
        say(x)
    if any(lang_of(r["problem"]) == "repo" for r in reqs):
        prev, n_cont, again = {}, 0, []
        for r in sorted(reqs, key=lambda r: (r["agent"], r["round"])):
            p = prev.get(r["agent"])
            if p is not None and not r["first"]:
                n_cont += 1
                if r["cache"] < p["prompt_tokens"] - REUSE_SLACK:
                    again.append((r, p))
            prev[r["agent"]] = r
        say("R5 continued requests read again from a low cache (cache < previous prompt - %d): %d of %d; they read %d prompt tokens, of which %d had been in the cache before" % (
            REUSE_SLACK, len(again), n_cont, sum(r["prompt_eval"] for r, _ in again),
            sum(max(0, p["prompt_tokens"] + p["gen"] - r["cache"]) for r, p in again)))
    # R2：請求送出到它的第一個 ubatch 開始（client 的 t_sent → server 的第一步）
    call_t = [(c[0]["t"] - t0) / 1e9 for c in calls]
    call_e = [(c[-1]["te"] - t0) / 1e9 for c in calls]
    idle_lag, busy_lag, busy_wait_prev = [], [], []
    big_prompt = 0
    for i, j in mt.items():
        r = reqs[i]
        ts = (calls[eps[j]["call0"]][0]["t"] - t0) / 1e9
        k = bisect.bisect_right(call_t, r["t_sent"]) - 1   # t_sent 之前最後開始的那一圈
        busy = k >= 0 and call_e[k] > r["t_sent"] - 0.005 and eps[j]["call0"] != k
        prev_end = call_e[eps[j]["call0"] - 1] if eps[j]["call0"] > 0 else None
        if k >= 0 and call_e[k] < r["t_sent"] - 0.2:
            idle_lag.append(ts - r["t_sent"])
        elif prev_end is not None:
            busy_lag.append(ts - r["t_sent"])
            busy_wait_prev.append(ts - prev_end)
    def q(v, p):
        v = sorted(v)
        return v[min(len(v) - 1, int(len(v) * p))] if v else float("nan")
    say("R2 request sent while the server was idle (no ubatch for 0.2 s): n=%d, t_sent -> first ubatch start (ms): median %.1f, p95 %.1f, max %.1f" % (
        len(idle_lag), 1e3 * q(idle_lag, .5), 1e3 * q(idle_lag, .95), 1e3 * max(idle_lag or [0])))
    say("R3 request sent while the server was working: n=%d, t_sent -> first ubatch start (ms): median %.1f, p95 %.1f, max %.1f; end of the previous call -> its first ubatch start (ms): median %.1f, p95 %.1f" % (
        len(busy_lag), 1e3 * q(busy_lag, .5), 1e3 * q(busy_lag, .95), 1e3 * max(busy_lag or [0]), 1e3 * q(busy_wait_prev, .5), 1e3 * q(busy_wait_prev, .95)))
    tot_calls = [sum(call_summary(c)[1].values()) for c in calls]
    say("R4 tokens in a call: max %d (capacity n_batch %d is %s in this recording)" % (max(tot_calls), N_BATCH, "never reached" if max(tot_calls) < N_BATCH else "reached"))
    if unm:
        say("   unmatched requests (agent/round): " + ", ".join("%d/%d" % (reqs[i]["agent"], reqs[i]["round"]) for i in unm[:10]))
    if mism_list:
        say("first mismatching calls (index: observed [(n_seqs,n)...] vs split_equal):")
        for ci in mism_list[:8]:
            c = calls[ci]
            obs = [(len(ub["runs"]), ub["runs"][0][1]) for ub in c]
            say("  call %d (gap-ms to previous %.3f): %s  vs  %s" % (ci, (c[0]["t"] - calls[ci - 1][-1]["te"]) / 1e6 if ci else -1, obs[:8], split_summary(c)[:8]))
    if a.out:
        os.makedirs(a.out, exist_ok=True)
        with open(os.path.join(a.out, "rules_check.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    return calls


def call_batch(c):
    tot = {}
    order = []
    for ub in c:
        for sid, n, pf, pl, no in ub["runs"]:
            if sid not in tot:
                tot[sid] = 0
                order.append(sid)
            tot[sid] += n
    return [(s, tot[s]) for s in order]


def split_summary(c):
    ubs = split_equal(call_batch(c))
    return [(len(u), u[0][1]) for u in ubs]


def call_matches_split_equal(c):
    """把這一組 ubatch 還原成一批（每個序列的 token 總數、依第一次出現的先後），再用 split_equal 重切，和觀察到的逐個 ubatch 相同嗎。"""
    sim = split_equal(call_batch(c))
    if len(sim) != len(c):
        return False
    for u, ub in zip(sim, c):
        obs = [(r[0], r[1]) for r in ub["runs"]]
        if u != obs:
            return False
    return True



# ---------------------------------------------------------------- 步時長表
P_EDGES = [2, 3, 4, 5, 6, 8, 12, 16, 17, 24, 32, 40, 48, 56, 64, 96, 128, 192, 256, 384, 513]
P_JUMP = 32   # 讀入 ubatch 總 token 數 ≥ 這個值時進入另一種算法（資料裡 31 → 32 之間耗時從 ~0.27 s 跳到 ~0.84 s）；內插不跨過它
# 這個值是 server 的 GGML_OP_OFFLOAD_MIN_BATCH（預設 32；一步到這個 token 數就不把 expert 交給 CPU）。REC/meta.json 可帶 offload_min_batch（沒有就用這個預設值）；建表與查表照該格的值。


def p_jump_of(meta):
    return int(meta.get("offload_min_batch", P_JUMP))


def p_edges_of(p_jump):
    return sorted(set(p_jump if e == P_JUMP else e for e in P_EDGES))


CTX_DEFAULT = "DMP"   # 子命令 --ctx 的預設（decode、混合、讀入都依上下文分格；none ＝ 不依上下文分格）
CTX_THR = 500   # 上下文長度門檻（固定值，不是參數）：一步的上下文 < 500 ＝ lo，≥ 500 ＝ hi


def ub_features(ub):
    """一個 ubatch 的特徵：(序列數, 每序列 token 數 n, 有輸出的序列數, 總 token 數)。"""
    nseq = len(ub["runs"])
    n = ub["runs"][0][1]
    k_out = sum(1 for r in ub["runs"] if r[4] >= 1)
    return nseq, n, k_out, nseq * n


def ub_ms(ub):
    return (ub["te"] - ub["t"]) / 1e6


def ub_ctx(ub):
    """一步的上下文長度：這一步各序列「最後一個 token 的位置（pos_last）」的平均（decode 步就是各序列當下的位置）。"""
    r = ub["runs"]
    return sum(x[3] for x in r) / len(r)


def ctx_half(c):
    return "hi" if c >= CTX_THR else "lo"


class StepTable:
    """每種 ubatch 的耗時（ms，真實步內：進 process_ubatch 到算完）。
    D：每序列 1 個 token、每條都有輸出（decode）：依序列數 k。
    M：每序列 1 個 token、有序列沒輸出（混合或 1 個 token 的讀入）：依 (序列數, 有輸出的序列數)，樣本數 < MIN_CELL 的格子用 D[序列數] 加上所有 M 格子的平均超額。
    P：每序列 n ≥ 2 個 token（讀入）：依總 token 數 N，分段線性內插各 N 區間的平均（區間端點取該區間的平均 N），N ≥ P_JUMP 與以下分開內插，超出範圍取端點。
    mean ＝ 平均，median ＝ 中位數。
    ctx（預設空＝不分）：字串，含 D、M、P 的哪幾類再依上下文長度分成 lo（< CTX_THR）與 hi（≥ CTX_THR）兩格。
    一個格子（D：序列數；M：(序列數, 有輸出數)；P：一個 N 區間）只有在 lo、hi 兩邊樣本數都 ≥ MIN_CELL 時才分，否則兩邊都退回不分的值。"""
    MIN_CELL = 5

    def __init__(self, ubs, stat="mean", ctx="", p_jump=P_JUMP):
        self.stat = stat
        self.p_jump, self.p_edges = p_jump, p_edges_of(p_jump)
        self.ctx = set(ctx or "")
        f = (lambda v: st.mean(v)) if stat == "mean" else (lambda v: st.median(v))
        d, m, pp = defaultdict(list), defaultdict(list), []
        dc, mc = defaultdict(list), defaultdict(list)
        for ub in ubs:
            nseq, n, k_out, N = ub_features(ub)
            c = ctx_half(ub_ctx(ub))
            if n == 1:
                if k_out == nseq:
                    d[nseq].append(ub_ms(ub))
                    dc[(nseq, c)].append(ub_ms(ub))
                else:
                    m[(nseq, k_out)].append(ub_ms(ub))
                    mc[((nseq, k_out), c)].append(ub_ms(ub))
            else:
                pp.append((N, ub_ms(ub), c))
        self.D = {k: f(v) for k, v in d.items()}
        self.D_n = {k: len(v) for k, v in d.items()}
        self.M = {k: f(v) for k, v in m.items() if len(v) >= self.MIN_CELL}
        self.M_n = {k: len(v) for k, v in m.items()}
        ex = [(x - self.D[k[0]]) for k, v in m.items() for x in v if k[0] in self.D]
        self.M_excess = f(ex) if ex else 0.0
        # 依上下文分的格子（只在樣本夠時才有）
        self.Dc, self.Dc_n, self.Mc, self.Mc_n = {}, {}, {}, {}
        for k in d:
            self.Dc_n[k] = (len(dc[(k, "lo")]), len(dc[(k, "hi")]))
            if "D" in self.ctx and min(self.Dc_n[k]) >= self.MIN_CELL:
                for c in ("lo", "hi"):
                    self.Dc[(k, c)] = f(dc[(k, c)])
        for k in m:
            self.Mc_n[k] = (len(mc[(k, "lo")]), len(mc[(k, "hi")]))
            if "M" in self.ctx and k in self.M and min(self.Mc_n[k]) >= self.MIN_CELL:
                for c in ("lo", "hi"):
                    self.Mc[(k, c)] = f(mc[(k, c)])
        self.M_excess_c = {}
        if "D" in self.ctx:
            for c in ("lo", "hi"):
                exc = []
                for k in m:
                    if k[0] not in self.D:
                        continue
                    base = self.Dc.get((k[0], c), self.D[k[0]])
                    exc += [x - base for x in mc[(k, c)]]
                self.M_excess_c[c] = f(exc) if exc else self.M_excess
        # P：區間
        self.P_pts = {"lo": [], "hi": []}
        self.P_ptsc = {"lo": {"lo": [], "hi": []}, "hi": {"lo": [], "hi": []}} if "P" in self.ctx else None
        self.P_cells = []
        self.P_cells_ctx = []
        for a, b in zip(self.p_edges, self.p_edges[1:]):
            v = [(N, x, c) for N, x, c in pp if a <= N < b]
            if not v:
                continue
            nm = st.mean(N for N, _, _ in v)
            val = f([x for _, x, _ in v])
            self.P_cells.append((a, b, len(v), nm, val))
            reg = "hi" if a >= self.p_jump else "lo"
            self.P_pts[reg].append((nm, val))
            halves = {c: [(N, x) for N, x, cc in v if cc == c] for c in ("lo", "hi")}
            nl, nh = len(halves["lo"]), len(halves["hi"])
            split = "P" in self.ctx and min(nl, nh) >= self.MIN_CELL
            hv = {}
            if split:
                for c in ("lo", "hi"):
                    hv[c] = (st.mean(N for N, _ in halves[c]), f([x for _, x in halves[c]]))
            self.P_cells_ctx.append((a, b, nl, nh, split, hv))
            if self.P_ptsc is not None:
                for c in ("lo", "hi"):
                    self.P_ptsc[c][reg].append(hv[c] if split else (nm, val))
        self.P_all = f([x for _, x, _ in pp]) if pp else 0.0

    def p_ms(self, N, c=None):
        src = self.P_ptsc[c] if (c is not None and self.P_ptsc is not None) else self.P_pts
        pts = src["hi" if N >= self.p_jump else "lo"]
        if not pts:
            pts = src["hi" if src["hi"] else "lo"]
        if not pts:
            return self.P_all
        if N <= pts[0][0]:
            return pts[0][1]
        if N >= pts[-1][0]:
            return pts[-1][1]
        i = bisect.bisect_right([x[0] for x in pts], N)
        (x0, y0), (x1, y1) = pts[i - 1], pts[i]
        return y0 + (y1 - y0) * (N - x0) / (x1 - x0)

    def step_ms(self, nseq, n, k_out, ctx=None, k_dec=None):
        """k_dec：這一步裡 decode 的序列數（只有 ExtDecodeTable 用）。ctx：這一步的上下文長度（ub_ctx 的定義）；表沒開 ctx 分格、或不給 ctx 時不用。"""
        c = ctx_half(ctx) if (ctx is not None and self.ctx) else None
        if n >= 2:
            return self.p_ms(nseq * n, c)
        if k_out == nseq:
            if c is not None and (nseq, c) in self.Dc:
                return self.Dc[(nseq, c)]
            if nseq in self.D:
                return self.D[nseq]
            ks = sorted(self.D)       # 沒量到的序列數：用最近兩個的直線外插
            if len(ks) >= 2:
                k0, k1 = (ks[-2], ks[-1]) if nseq > ks[-1] else (ks[0], ks[1])
                return self.D[k0] + (self.D[k1] - self.D[k0]) * (nseq - k0) / (k1 - k0)
            return list(self.D.values())[0]
        key = (nseq, k_out)
        if c is not None and (key, c) in self.Mc:
            return self.Mc[(key, c)]
        if key in self.M:
            return self.M[key]
        ex = self.M_excess_c[c] if (c is not None and self.M_excess_c) else self.M_excess
        return self.step_ms(nseq, 1, nseq, ctx) + ex

    def rows(self):
        out = []
        for k in sorted(self.D):
            out.append(["D", "k=%d" % k, self.D_n[k], "%.3f" % self.D[k]])
        for k in sorted(self.M_n):
            out.append(["M", "nseq=%d,out=%d" % k, self.M_n[k], "%.3f" % self.M[k] if k in self.M else "(fallback D+%.1f)" % self.M_excess])
        for a, b, n, nm, val in self.P_cells:
            out.append(["P", "N[%d,%d) meanN=%.1f" % (a, b, nm), n, "%.3f" % val])
        if self.ctx:
            # 依上下文分的格子：每格 lo／hi 的樣本數；樣本不夠的寫明並退回不分
            for k in sorted(self.Dc_n):
                nl, nh = self.Dc_n[k]
                if "D" in self.ctx:
                    out.append(["Dctx", "k=%d ctx<%d" % (k, CTX_THR), nl, ("%.3f" % self.Dc[(k, "lo")]) if (k, "lo") in self.Dc else "(not split: n lo=%d hi=%d)" % (nl, nh)])
                    out.append(["Dctx", "k=%d ctx>=%d" % (k, CTX_THR), nh, ("%.3f" % self.Dc[(k, "hi")]) if (k, "hi") in self.Dc else "(not split: n lo=%d hi=%d)" % (nl, nh)])
            for k in sorted(self.Mc_n):
                nl, nh = self.Mc_n[k]
                if "M" in self.ctx:
                    why = "(not split: n lo=%d hi=%d)" % (nl, nh) if k in self.M else "(cell below %d samples: fallback, not split; n lo=%d hi=%d)" % (self.MIN_CELL, nl, nh)
                    out.append(["Mctx", "nseq=%d,out=%d ctx<%d" % (k + (CTX_THR,)), nl, ("%.3f" % self.Mc[(k, "lo")]) if (k, "lo") in self.Mc else why])
                    out.append(["Mctx", "nseq=%d,out=%d ctx>=%d" % (k + (CTX_THR,)), nh, ("%.3f" % self.Mc[(k, "hi")]) if (k, "hi") in self.Mc else why])
            if "P" in self.ctx:
                for a, b, nl, nh, split, hv in self.P_cells_ctx:
                    for c, nn, sym in (("lo", nl, "<"), ("hi", nh, ">=")):
                        out.append(["Pctx", "N[%d,%d) ctx%s%d" % (a, b, sym, CTX_THR), nn,
                                    ("%.3f (meanN=%.1f)" % (hv[c][1], hv[c][0])) if split else "(not split: n lo=%d hi=%d)" % (nl, nh)])
        return out


def table_to_dict(t):
    """StepTable → 可存成 JSON 的 dict（浮點數原樣，讀回來查表結果完全相同）。"""
    k2 = lambda k: "%d,%d" % k
    return {"stat": t.stat, "ctx": "".join(sorted(t.ctx)), "ctx_thr": CTX_THR, "p_jump": t.p_jump, "p_edges": t.p_edges,
            "D": {str(k): v for k, v in t.D.items()}, "D_n": {str(k): v for k, v in t.D_n.items()},
            "M": {k2(k): v for k, v in t.M.items()}, "M_n": {k2(k): v for k, v in t.M_n.items()}, "M_excess": t.M_excess,
            "Dc": {"%d,%s" % k: v for k, v in t.Dc.items()}, "Dc_n": {str(k): v for k, v in t.Dc_n.items()},
            "Mc": {"%d,%d,%s" % (k[0][0], k[0][1], k[1]): v for k, v in t.Mc.items()}, "Mc_n": {k2(k): v for k, v in t.Mc_n.items()},
            "M_excess_c": t.M_excess_c, "P_pts": t.P_pts, "P_ptsc": t.P_ptsc, "P_cells": t.P_cells, "P_cells_ctx": t.P_cells_ctx,
            "P_all": t.P_all}


def table_from_dict(d):
    if d["ctx_thr"] != CTX_THR or d["p_edges"] != p_edges_of(d["p_jump"]):
        sys.exit("stored step table was built with other constants (ctx_thr, p_jump or p_edges)")
    t = StepTable.__new__(StepTable)
    k2 = lambda s_: tuple(int(x) for x in s_.split(","))
    t.stat, t.ctx = d["stat"], set(d["ctx"])
    t.p_jump, t.p_edges = d["p_jump"], d["p_edges"]
    t.D = {int(k): v for k, v in d["D"].items()}
    t.D_n = {int(k): v for k, v in d["D_n"].items()}
    t.M = {k2(k): v for k, v in d["M"].items()}
    t.M_n = {k2(k): v for k, v in d["M_n"].items()}
    t.M_excess = d["M_excess"]
    t.Dc = {(int(k.split(",")[0]), k.split(",")[1]): v for k, v in d["Dc"].items()}
    t.Dc_n = {int(k): tuple(v) for k, v in d["Dc_n"].items()}
    t.Mc = {((int(k.split(",")[0]), int(k.split(",")[1])), k.split(",")[2]): v for k, v in d["Mc"].items()}
    t.Mc_n = {k2(k): tuple(v) for k, v in d["Mc_n"].items()}
    t.M_excess_c = d["M_excess_c"]
    t.P_pts = {k: [tuple(x) for x in v] for k, v in d["P_pts"].items()}
    t.P_ptsc = None if d["P_ptsc"] is None else {c: {k: [tuple(x) for x in v] for k, v in q.items()} for c, q in d["P_ptsc"].items()}
    t.P_cells = [tuple(x) for x in d["P_cells"]]
    t.P_cells_ctx = [tuple(x) for x in d["P_cells_ctx"]]
    t.P_all = d["P_all"]
    return t


def window_steps(ubs, t0, t1, lo_s=None, hi_s=None):
    a = t0 + int((lo_s or 0) * 1e9)
    b = t1 if hi_s is None else t0 + int(hi_s * 1e9)
    return [u for u in ubs if a <= u["t"] < b and u["te"] is not None]


def call_gaps(ubs, calls, t0, t1, lo_s=None, hi_s=None, gap_max=0.5):
    """呼叫之間的空檔（上一圈最後一個 ubatch 的 t_end → 下一圈第一個 ubatch 的 t_ns），依上一圈的 decode 序列數 k。
    回傳 {k: [ms...]} 與 {(k, 下一圈有新請求): [ms...]}；超過 gap_max 的是沒人在 decode（等工具），不算在內。
    「下一圈有新請求」＝下一圈有這一圈沒出現過的序列。"""
    a = t0 + int((lo_s or 0) * 1e9)
    b = t1 if hi_s is None else t0 + int(hi_s * 1e9)
    cls = classify_calls(calls)
    by_k, by_kn = defaultdict(list), defaultdict(list)
    for i, c in enumerate(calls[:-1]):
        nxt = calls[i + 1]
        if not (a <= c[-1]["t"] < b) or c[-1]["te"] is None:
            continue
        gap = (nxt[0]["t"] - c[-1]["te"]) / 1e9
        if gap > gap_max:
            continue
        k = len(cls[i]["dec"])
        new = any(sid not in cls[i]["tot"] for sid in cls[i + 1]["order"])
        by_k[k].append(gap * 1e3)
        by_kn[(k, new)].append(gap * 1e3)
    return by_k, by_kn


def in_call_gaps(ubs, calls):
    g = []
    for c in calls:
        for x, y in zip(c, c[1:]):
            g.append((y["t"] - x["te"]) / 1e3)  # μs
    return g


def cmd_table(a):
    run = a.run
    meta = json.load(open(os.path.join(run, "REC", "meta.json"), encoding="utf-8"))
    t0, t1 = meta["t0_monotonic_ns"], meta["t_end_monotonic_ns"]
    ubs = read_steprec(os.path.join(run, "steprec.txt"))
    win = window_steps(ubs, t0, t1, a.from_s, a.to_s)
    calls = group_calls([u for u in ubs if u["te"] is not None], gap_in_call_ms(run))
    tab = StepTable(win, a.stat, a.ctx, p_jump_of(meta))
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "step_table.tsv"), "w", encoding="utf-8") as f:
        f.write("class\tkey\tn_steps\t%s_ms\n" % a.stat)
        for r in tab.rows():
            f.write("\t".join(map(str, r)) + "\n")
    by_k, by_kn = call_gaps(ubs, calls, t0, t1, a.from_s, a.to_s)
    with open(os.path.join(a.out, "gap_table.tsv"), "w", encoding="utf-8") as f:
        f.write("prev_call_decode_seqs\tnext_call_has_new_request\tn\tmean_ms\tmedian_ms\tp90_ms\n")
        for k in sorted(by_k):
            v = sorted(by_k[k])
            f.write("%d\tall\t%d\t%.3f\t%.3f\t%.3f\n" % (k, len(v), st.mean(v), st.median(v), v[int(len(v) * .9)]))
        for k in sorted({x[0] for x in by_kn}):
            for new in (False, True):
                v = sorted(by_kn.get((k, new), []))
                if v:
                    f.write("%d\t%s\t%d\t%.3f\t%.3f\t%.3f\n" % (k, "yes" if new else "no", len(v), st.mean(v), st.median(v), v[int(len(v) * .9)]))
    icg = sorted(in_call_gaps(ubs, calls))
    with open(os.path.join(a.out, "in_call_gap.txt"), "w", encoding="utf-8") as f:
        f.write("gap between two ubatches of one llama_decode call (us): n=%d mean %.1f median %.1f p90 %.1f max %.1f\n" % (
            len(icg), st.mean(icg), st.median(icg), icg[int(len(icg) * .9)], icg[-1]))
    print("step_table:", len(tab.rows()), "rows;", "window steps", len(win), "; D", {k: round(v, 2) for k, v in sorted(tab.D.items())}, "; M excess %.1f ms" % tab.M_excess)
    print("gap table (prev call decode seqs -> mean ms):", {k: round(st.mean(v), 2) for k, v in sorted(by_k.items())})
    print(open(os.path.join(a.out, "in_call_gap.txt"), encoding="utf-8").read().strip())


def cmd_tabcheck(a):
    """表的核對：每個 ubatch 用表預測，和實測（真實步內時間）比。同資料內（in-sample）、前半建後半驗、後半建前半驗。"""
    run = a.run
    meta = json.load(open(os.path.join(run, "REC", "meta.json"), encoding="utf-8"))
    t0, t1 = meta["t0_monotonic_ns"], meta["t_end_monotonic_ns"]
    ubs = read_steprec(os.path.join(run, "steprec.txt"))
    mid = ((t1 - t0) / 1e9) / 2
    lines = []

    def say(msg):
        lines.append(msg)
        print(msg)

    def classify(ub):
        nseq, n, k_out, N = ub_features(ub)
        if n >= 2:
            return "P" + ("hi" if N >= p_jump_of(meta) else "lo")
        return "D" if k_out == nseq else "M"

    for stat in ("mean", "median"):
        for name, (bl, bh, tl, th) in (("in-sample (build all, test all)", (None, None, None, None)),
                                       ("build first half, test second half", (0, mid, mid, None)),
                                       ("build second half, test first half", (mid, None, 0, mid))):
            tab = StepTable(window_steps(ubs, t0, t1, bl, bh), stat, a.ctx, p_jump_of(meta))
            test = window_steps(ubs, t0, t1, tl, th)
            res = defaultdict(list)
            for ub in test:
                nseq, n, k_out, N = ub_features(ub)
                pred = tab.step_ms(nseq, n, k_out, ub_ctx(ub))
                res[classify(ub)].append((pred, ub_ms(ub)))
            say("[%s] %s: %d test steps" % (stat, name, len(test)))
            for c in ("D", "M", "Plo", "Phi"):
                v = res.get(c, [])
                if not v:
                    continue
                pred = sum(p for p, _ in v)
                act = sum(x for _, x in v)
                rel = [abs(p - x) / x for p, x in v]
                say("   %-4s n=%5d  total predicted %.2f s vs measured %.2f s (%+.2f%%); per-step mean abs error %.1f%%, median %.1f%%" % (
                    c, len(v), pred / 1e3, act / 1e3, 100 * (pred - act) / act, 100 * st.mean(rel), 100 * st.median(rel)))
            allp = sum(p for v in res.values() for p, _ in v)
            alla = sum(x for v in res.values() for _, x in v)
            say("   all  total predicted %.1f s vs measured %.1f s (%+.2f%%)" % (allp / 1e3, alla / 1e3, 100 * (allp - alla) / alla))
    if a.out:
        os.makedirs(a.out, exist_ok=True)
        with open(os.path.join(a.out, "table_check.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")



def cmd_ctxcheck(a):
    """步時間表依上下文分格的核對。每個 ubatch 用表預測（上下文取該步各序列 pos_last 的平均），和實測步內時間比；
    表：old（不分）、D（只分 decode）、DM（再分混合）、DMP（再分讀入）；
    建與驗：整份建整份驗、前半建後半驗、後半建前半驗；分類：decode（D）、混合（M）、讀入（P，含 N 兩段）、合計。"""
    run = a.run
    meta = json.load(open(os.path.join(run, "REC", "meta.json"), encoding="utf-8"))
    t0, t1 = meta["t0_monotonic_ns"], meta["t_end_monotonic_ns"]
    ubs = read_steprec(os.path.join(run, "steprec.txt"))
    mid = ((t1 - t0) / 1e9) / 2
    cfgs = [("old", ""), ("D", "D"), ("DM", "DM"), ("DMP", "DMP")]
    lines, tsv = [], ["build\tclass\tn_steps\tmeasured_s\ttable\tpredicted_s\terror_pct\tper_step_mean_abs_error_pct"]

    def say(msg):
        lines.append(msg)
        print(msg)

    say("context split check (threshold %d, stat mean): old = unsplit table; D / DM / DMP = decode / +mixed / +reading split by context" % CTX_THR)
    for name, (bl, bh, tl, th) in (("build all, test all", (None, None, None, None)),
                                   ("build first half, test second half", (0, mid, mid, None)),
                                   ("build second half, test first half", (mid, None, 0, mid))):
        test = window_steps(ubs, t0, t1, tl, th)
        say("%s (%d test steps)" % (name, len(test)))
        per = {}
        for cname, ctx in cfgs:
            tab = StepTable(window_steps(ubs, t0, t1, bl, bh), "mean", ctx, p_jump_of(meta))
            res = defaultdict(list)
            for ub in test:
                nseq, n, k_out, N = ub_features(ub)
                pred = tab.step_ms(nseq, n, k_out, ub_ctx(ub))
                res[ubatch_kind(nseq, n, k_out)].append((pred, ub_ms(ub)))
            res["all"] = [x for c in ("D", "M", "P") for x in res.get(c, [])]
            per[cname] = res
        for c, cn in (("D", "decode"), ("M", "mixed"), ("P", "reading"), ("all", "total")):
            act = sum(x for _, x in per["old"][c])
            row = "  %-8s n=%5d measured %8.2f s |" % (cn, len(per["old"][c]), act / 1e3)
            for cname, _ in cfgs:
                v = per[cname][c]
                pred = sum(x for x, _ in v)
                mae = 100 * st.mean(abs(x - y) / y for x, y in v)
                row += " %s %+.2f%% (step %.1f%%)" % (cname, 100 * (pred - act) / act, mae)
                tsv.append("%s\t%s\t%d\t%.4f\t%s\t%.4f\t%.4f\t%.3f" % (name, cn, len(v), act / 1e3, cname, pred / 1e3, 100 * (pred - act) / act, mae))
            say(row)
    if a.out:
        os.makedirs(a.out, exist_ok=True)
        with open(os.path.join(a.out, "table_check_ctx.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        with open(os.path.join(a.out, "table_check_ctx.tsv"), "w", encoding="utf-8") as f:
            f.write("\n".join(tsv) + "\n")


# ---------------------------------------------------------------- 逐步模擬（server 的迴圈）
class GapModel:
    """兩步之間（上一圈最後一個 ubatch 算完 → 下一圈第一個 ubatch 開始）的秒數，可換的輸入。
    mean   ：依上一圈 decode 序列數 k 的平均（含「下一圈有新請求」的長空檔）。
    median ：同上用中位數。
    zero   ：0。
    event  ：依 (k, 下一圈有沒有新請求) 各自的平均（有新請求＝上一圈算的時候已有請求送到、還沒被收）；預設。
    表來自 gap_table（call_gaps 的輸出）。"""

    def __init__(self, by_k, by_kn, mode="mean"):
        self.mode = mode
        allv = [x for v in by_k.values() for x in v]
        self.overall = st.mean(allv) if allv else 0.0
        self.mean = {k: st.mean(v) for k, v in by_k.items()}
        self.median = {k: st.median(v) for k, v in by_k.items()}
        self.ev = {k: st.mean(v) for k, v in by_kn.items()}

    def to_dict(self):
        return {"overall": self.overall, "mean": {str(k): v for k, v in self.mean.items()}, "median": {str(k): v for k, v in self.median.items()},
                "ev": {"%d,%d" % (k[0], int(k[1])): v for k, v in self.ev.items()}}

    @classmethod
    def from_dict(cls, d, mode):
        g = cls.__new__(cls)
        g.mode = mode
        g.overall = d["overall"]
        g.mean = {int(k): v for k, v in d["mean"].items()}
        g.median = {int(k): v for k, v in d["median"].items()}
        g.ev = {(int(k.split(",")[0]), bool(int(k.split(",")[1]))): v for k, v in d["ev"].items()}
        return g

    def gap_s(self, k_prev, new_pending):
        if self.mode == "zero":
            return 0.0
        if self.mode == "median":
            return self.median.get(k_prev, self.overall) / 1e3
        if self.mode == "event":
            v = self.ev.get((k_prev, bool(new_pending)))
            if v is None:
                v = self.mean.get(k_prev, self.overall)
            return v / 1e3
        return self.mean.get(k_prev, self.overall) / 1e3


N_SLOTS = 32   # server 旗標 -np 32


class SlotTable:
    """規則 2：server 一圈裡 decode、prompt 都照 slot 編號先後放。每個請求的 slot 取自步紀錄（錄下它實際用的那個）。
    模擬裡錄下的 slot 已有別的序列在用時（閉環、佇列版題目換了 agent，或模擬比實際慢），server 的選法（get_available_slot，server-context.cpp）：
    先看有內容的閒置 slot 與新 prompt 的最長共同前綴比例（超過門檻才選）、否則取空的、否則最久沒用的。模擬器不追蹤各 slot 的內容，所以：
    錄下的 slot 閒著就用它（錄下的選擇已含相似度的結果），不然取閒置裡最久沒用的（沒用過的算最久，同樣久照編號）。這是前提，不是推導。"""

    def __init__(self, n=N_SLOTS):
        self.n, self.busy, self.last = n, set(), {}

    def take(self, want):
        if not RULES_SLOT or want is None:
            return None
        if want in self.busy or not 0 <= want < self.n:
            free = [x for x in range(self.n) if x not in self.busy]
            if not free:
                return None
            want = min(free, key=lambda x: (self.last.get(x, -1.0), x))
        self.busy.add(want)
        return want

    def give(self, slot, t):
        if slot is not None:
            self.busy.discard(slot)
            self.last[slot] = t


class SeqState:
    __slots__ = ("req", "phase", "chunks", "ci", "gen_left", "t_first", "t_done", "n_calls_dec", "pos", "dyn", "slot")

    def __init__(self, req):
        self.req = req
        self.pos = req["cache"]     # 下一個要算的 token 的位置：讀 prompt 從 cache（n_past）開始，之後每算一個 token ＋1
        self.phase = "prompt"
        self.dyn = None
        self.slot = None
        if RULES_RR and req.get("user_starts") and not req["first"]:   # 規則 1：斷點隨檢查點狀態逐圈決定
            self.dyn = RereadState(req["cache"] + req["prompt_eval"], req["user_starts"], req["cache"])
            self.chunks = None
        else:
            self.chunks = request_chunks(req)
        self.ci = 0
        self.gen_left = None
        self.t_first = None
        self.t_done = None
        self.n_calls_dec = 0

    def remaining(self):
        """目前這一塊還剩幾個 token（這圈最多放這麼多）。"""
        return self.dyn.remaining() if self.dyn is not None else self.chunks[self.ci]

    def is_last_chunk(self):
        return self.dyn.chunk_end() == self.dyn.total if self.dyn is not None else self.ci == len(self.chunks) - 1

    def took(self, k):
        """這圈放了 k 個 prompt token；回傳 prompt 是否讀完。"""
        self.pos += k
        if self.dyn is not None:
            return self.dyn.advance(k)
        self.chunks[self.ci] -= k
        if self.chunks[self.ci] == 0:
            self.ci += 1
            return self.ci == len(self.chunks)
        return False


def ubatch_kind(nseq, n, k_out):
    if n >= 2:
        return "P"
    return "D" if k_out == nseq else "M"


def server_call(active, table, n_batch=N_BATCH, n_ubatch=N_UBATCH):
    """server 的一圈：組批、切 ubatch、查表。回傳 (這圈每個 ubatch 的 (nseq, n, k_out, ms)、這圈每個序列讀了幾個 token、decode 序列清單)。"""
    order = sorted(active) if not RULES_SLOT else sorted(active, key=lambda a: (active[a].slot if active[a].slot is not None else SLOT_NONE, a))   # 規則 2：server 照 slot 編號先後
    dec = [a for a in order if active[a].phase == "gen"]
    pro = [(a, active[a].remaining()) for a in order if active[a].phase == "prompt"]
    batch, took = build_batch(dec, pro, n_batch)
    left = dict(batch)
    out_flag = {a: True for a in dec}
    for a, rem in pro:
        out_flag[a] = active[a].is_last_chunk() and took.get(a, 0) == rem   # 這一塊是最後一塊且整塊進了這批
    ubs = []
    off = defaultdict(int)   # 這一圈裡每個序列在前面的 ubatch 已經算了幾個 token
    decset = set(dec)
    for u in split_equal(batch, n_ubatch):
        k_out = 0
        pls = []
        for seq, n in u:
            left[seq] -= n
            if left[seq] == 0 and out_flag.get(seq):
                k_out += 1
            pls.append(active[seq].pos + off[seq] + n - 1)   # 這一步這個序列最後一個 token 的位置
            off[seq] += n
        nseq, n = len(u), u[0][1]
        kd = sum(1 for seq, _ in u if seq in decset)
        ubs.append((nseq, n, k_out, table.step_ms(nseq, n, k_out, sum(pls) / len(pls), kd)))
    return ubs, took, dec


def run_open(reqs, table, gap, n_batch=N_BATCH, n_ubatch=N_UBATCH, req_latency=0.0):
    """開環：每個請求在錄下的 t_sent（加上請求送出延遲 req_latency，預設 0）進 server 佇列；server 照規則一圈一圈排。
    回傳 ({(agent, round): SeqState}, 所有 ubatch 的清單 [(t_start, t_end, kind, nseq, n, k_out)], 所有圈的清單 [(t_start, t_end, n_dec, n_pro, n_ubatches)])。"""
    pending = sorted(reqs, key=lambda r: r["t_sent"])
    slots = SlotTable()
    queue = defaultdict(list)       # 同一個 agent 的請求在前一個還沒做完時排隊（模擬比實際慢時才會發生）
    pi = 0
    active = {}
    done = {}
    ubl, calll = [], []
    T = 0.0
    while pi < len(pending) or active or any(queue.values()):
        while pi < len(pending) and pending[pi]["t_sent"] + req_latency <= T + 1e-12:
            r = pending[pi]
            pi += 1
            queue[r["agent"]].append(r)
        for a in list(queue):
            if queue[a] and a not in active:
                r = queue[a].pop(0)
                active[a] = SeqState(r)
                active[a].slot = slots.take(r.get("slot"))
        if not active:
            if pi < len(pending):
                T = max(T, pending[pi]["t_sent"] + req_latency)
                continue
            break
        ubs, took, dec = server_call(active, table, n_batch, n_ubatch)
        t_start = T
        for nseq, n, k_out, ms in ubs:
            ubl.append((T, T + ms / 1e3, ubatch_kind(nseq, n, k_out), nseq, n, k_out))
            T += ms / 1e3
        calll.append((t_start, T, len(dec), len(took), len(ubs)))
        for a in dec:
            sq = active[a]
            sq.pos += 1
            sq.gen_left -= 1
            sq.n_calls_dec += 1
            if sq.gen_left == 0:
                sq.t_done = T
        for a, k in took.items():
            sq = active[a]
            if sq.took(k):
                sq.phase = "gen"
                sq.t_first = T
                sq.gen_left = sq.req["gen"] - 1
                if sq.gen_left == 0:
                    sq.t_done = T
        for a in list(active):
            if active[a].t_done is not None:
                sq = active.pop(a)
                slots.give(sq.slot, T)
                done[(a, sq.req["round"])] = sq
        if active or any(queue.values()):
            # 「下一圈有新請求」：已送到、而且它的 agent 沒有進行中的請求（排在自己前一個請求後面的不算：實際上 agent 要等前一個做完才送）
            j = pi
            new_pending = False
            while j < len(pending) and pending[j]["t_sent"] + req_latency <= T:
                if pending[j]["agent"] not in active:
                    new_pending = True
                    break
                j += 1
            T += gap.gap_s(len(dec), new_pending)
    return done, ubl, calll



def measured_layer(ubs, calls, t0, t1):
    """實測窗口裡的步與呼叫數（步層次比對用；存表時一起存，讀表時不需要 steprec）。"""
    meas_u = window_steps(ubs, t0, t1)
    mk, mt, dk, dt = Counter(), defaultdict(float), Counter(), defaultdict(float)
    for u in meas_u:
        nseq, n, k_out, N = ub_features(u)
        kind = ubatch_kind(nseq, n, k_out)
        mk[kind] += 1
        mt[kind] += ub_ms(u) / 1e3
        if n == 1 and k_out == nseq:
            dk[nseq] += 1
            dt[nseq] += ub_ms(u) / 1e3
    cls = classify_calls(calls)
    mixed_m = pro_only_m = 0
    for c, k in zip(calls, cls):
        if not (t0 <= c[0]["t"] < t1):
            continue
        if k["dec"] and k["pro"]:
            mixed_m += 1
        elif k["pro"] and not k["dec"]:
            pro_only_m += 1
    return {"window_s": (t1 - t0) / 1e9, "n_ubatches": len(meas_u), "mk": dict(mk), "mt": dict(mt),
            "dk": {str(k): v for k, v in dk.items()}, "dt": {str(k): v for k, v in dt.items()},
            "mcalls": sum(1 for c in calls if t0 <= c[0]["t"] < t1), "mixed_m": mixed_m, "pro_only_m": pro_only_m}


def step_layer_report(say, meas, ubl, calll):
    """步的層次：模擬出的 ubatch、呼叫數與實測窗口比。"""
    mk = Counter(meas["mk"])
    sk = Counter(x[2] for x in ubl)
    mt = defaultdict(float, meas["mt"])
    stt = defaultdict(float)
    for x in ubl:
        stt[x[2]] += x[1] - x[0]
    say("step layer (measured window %.1f s, %d ubatches; simulated %d ubatches):" % (meas["window_s"], meas["n_ubatches"], len(ubl)))
    for c, nm in (("D", "pure decode"), ("M", "mixed (decode + others' 1 prompt token)"), ("P", "reading (n>=2 per sequence)")):
        say("  %-42s ubatches measured %6d, simulated %6d (%+.1f%%); seconds measured %8.1f, simulated %8.1f" % (
            nm, mk[c], sk[c], 100 * (sk[c] - mk[c]) / max(mk[c], 1), mt[c], stt[c]))
    dk_m = Counter({int(k): v for k, v in meas["dk"].items()})
    dt_m = defaultdict(float, {int(k): v for k, v in meas["dt"].items()})
    dk_s = Counter()
    dt_s = defaultdict(float)
    for x in ubl:
        if x[2] == "D":
            dk_s[x[3]] += 1
            dt_s[x[3]] += x[1] - x[0]
    say("  pure decode ubatches by k (number of decoding sequences): " + "; ".join(
        "k=%d measured %d (%.0f s) simulated %d (%.0f s)" % (k, dk_m[k], dt_m[k], dk_s[k], dt_s[k]) for k in range(1, max(list(dk_m) + list(dk_s) + [4]) + 1)))
    tok_m = sum(k * v for k, v in dk_m.items())
    tok_s = sum(k * v for k, v in dk_s.items())
    say("  decode tokens in pure decode ubatches: measured %d, simulated %d; mean k: measured %.3f, simulated %.3f" % (
        tok_m, tok_s, tok_m / sum(dk_m.values()), tok_s / sum(dk_s.values())))
    mixed_s = sum(1 for x in calll if x[2] > 0 and x[3] > 0)
    pro_only_s = sum(1 for x in calll if x[2] == 0 and x[3] > 0)
    say("  calls (llama_decode)  measured %d, simulated %d; calls with decode and reading together: measured %d, simulated %d; reading only: measured %d, simulated %d" % (
        meas["mcalls"], len(calll), meas["mixed_m"], mixed_s, meas["pro_only_m"], pro_only_s))


# ---------------------------------------------------------------- 步表的來源：steprec 現建，或讀存好的表
def resolve_tables(a):
    """--tables DIR，或 --workload W --agents N（→ 本程式旁的 tables/N/W）。回傳表目錄或 None；--run 沒給時用表目錄（裡面有 REC/）。"""
    d = getattr(a, "tables", None)
    if not d and getattr(a, "workload", None):
        if not a.agents:
            sys.exit("--workload needs --agents")
        d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tables", str(a.agents), a.workload)
    if d and not os.path.isfile(os.path.join(d, "step_table.json")):
        sys.exit("no stored tables in %s" % d)
    if not a.run:
        if not d:
            sys.exit("give --run, or --tables / --workload and --agents")
        a.run = d
    return d


def load_model(a, tables, run):
    """回傳 (步表, 兩步之間, 實測步層次統計)。tables 給了就讀存好的表（整次 run 建的）；沒給就用 run 的 steprec 現建。"""
    if tables:
        if getattr(a, "table_window", "all") != "all":
            sys.exit("stored tables are built from the whole run; --table-window needs steprec")
        rd = lambda n: json.load(open(os.path.join(tables, n), encoding="utf-8"))
        tab = table_from_dict(rd("step_table.json"))
        if "".join(sorted(tab.ctx)) != "".join(sorted(a.ctx)) or tab.stat != a.stat:
            sys.exit("stored tables have --ctx %s --stat %s" % ("".join(sorted(tab.ctx)) or "none", tab.stat))
        return tab, GapModel.from_dict(rd("gaps.json"), a.gap), rd("measured_layer.json")
    meta = json.load(open(os.path.join(run, "REC", "meta.json"), encoding="utf-8"))
    t0, t1 = meta["t0_monotonic_ns"], meta["t_end_monotonic_ns"]
    ubs = read_steprec(os.path.join(run, "steprec.txt"))
    calls = group_calls([u for u in ubs if u["te"] is not None], gap_in_call_ms(run))
    gw = gap_warning(ubs, run)
    if gw:
        print(gw)
    window = getattr(a, "table_window", "all")
    lo, hi = {"all": (None, None), "first": (0, getattr(a, "split_s", 0)), "second": (getattr(a, "split_s", 0), None)}[window]
    tab = StepTable(window_steps(ubs, t0, t1, lo, hi), a.stat, a.ctx, p_jump_of(meta))
    by_k, by_kn = call_gaps(ubs, calls, t0, t1, lo, hi)
    return tab, GapModel(by_k, by_kn, a.gap), measured_layer(ubs, calls, t0, t1)


def cmd_open(a):
    tables = resolve_tables(a)
    run = a.run
    reqs = load_requests(run)
    tab, gap, meas = load_model(a, tables, run)
    done, ubl, calll = run_open(reqs, tab, gap, req_latency=a.req_latency_ms / 1e3)
    lines = []

    def say(msg):
        lines.append(msg)
        print(msg)

    say("open loop (arrivals at the recorded t_sent + request latency %.1f ms), table window %s (%s), context split '%s', gap model %s: %d requests, %d ubatches, %d calls" % (
        a.req_latency_ms, a.table_window, a.stat, a.ctx, a.gap, len(done), len(ubl), len(calll)))
    for x in user_break_lines(reqs):
        say(x)
    w2 = {}
    if a.w2_rounds and os.path.exists(a.w2_rounds):
        for r in read_tsv(a.w2_rounds):
            w2[(int(r["agent"]), int(r["round"]))] = r
    rows = []
    for r in reqs:
        sq = done.get((r["agent"], r["round"]))
        if sq is None:
            continue
        if (a.eval_from is not None and r["t_sent"] < a.eval_from) or (a.eval_to is not None and r["t_sent"] >= a.eval_to):
            continue
        pre_m, pre_s = r["t_first"] - r["t_sent"], sq.t_first - r["t_sent"]
        dec_m, dec_s = r["t_done"] - r["t_first"], sq.t_done - sq.t_first
        w = w2.get((r["agent"], r["round"]))
        rows.append({"agent": r["agent"], "round": r["round"], "problem": r["problem"], "kind": r["kind"], "gen": r["gen"],
                     "prompt_eval": r["prompt_eval"], "pre_meas_s": pre_m, "pre_sim_s": pre_s, "dec_meas_s": dec_m, "dec_sim_s": dec_s,
                     "tot_meas_s": r["t_done"] - r["t_sent"], "tot_sim_s": sq.t_done - r["t_sent"],
                     "w2_dec_est_s": float(w["dec_est_s"]) if w else None, "w2_dec_meas_s": float(w["dec_meas_s"]) if w else None})
    os.makedirs(a.out, exist_ok=True)
    keys = list(rows[0])
    with open(os.path.join(a.out, "open_rounds.tsv"), "w", encoding="utf-8") as f:
        f.write("\t".join(keys) + "\n")
        for r in rows:
            f.write("\t".join("" if r[k] is None else (("%.4f" % r[k]) if isinstance(r[k], float) else str(r[k])) for k in keys) + "\n")

    def pct(v, p):
        v = sorted(v)
        return v[min(len(v) - 1, int(len(v) * p))]

    def block(name, meas, sim):
        d = [(s_ - m_) for m_, s_ in zip(meas, sim)]
        pc = [100 * (s_ - m_) / m_ for m_, s_ in zip(meas, sim) if m_ > 0]
        say("  %-26s measured %8.1f s, simulated %8.1f s (%+.2f%%); per round %% error: median %+.1f, p10 %+.1f, p90 %+.1f; mean abs %.1f%%" % (
            name, sum(meas), sum(sim), 100 * (sum(sim) - sum(meas)) / sum(meas), st.median(pc), pct(pc, .1), pct(pc, .9), st.mean(abs(x) for x in pc)))

    n = len(rows)
    say("per-round comparison, %d rounds:" % n)
    block("decode (t_done-t_first)", [r["dec_meas_s"] for r in rows], [r["dec_sim_s"] for r in rows])
    block("prefill (t_first-t_sent)", [r["pre_meas_s"] for r in rows], [r["pre_sim_s"] for r in rows])
    block("whole round (t_done-t_sent)", [r["tot_meas_s"] for r in rows], [r["tot_sim_s"] for r in rows])
    w2r = [r for r in rows if r["w2_dec_est_s"] is not None]
    if w2r:
        block("reference rounds decode", [r["w2_dec_meas_s"] for r in w2r], [r["w2_dec_est_s"] for r in w2r])
    step_layer_report(say, meas, ubl, calll)
    with open(os.path.join(a.out, "open_summary.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")



# ---------------------------------------------------------------- 外接 decode 的推估
def load_ext_decode(path):
    """外部給的 decode 時間表：TSV（# 開頭的行略過），欄 k（同時 decode 的序列數）、ms（這一步幾 ms）、選填 ctx（lo＝上下文 < %d、hi＝≥ %d、any 或沒有這欄＝不分）。
    沒給的 k 在查表時報錯，不補數字。""" % (CTX_THR, CTX_THR)
    rows = _ExtRows()
    rows.path = path
    try:
        fh = open(path, encoding="utf-8-sig")
        with fh as f:
            lines = f.readlines()
    except (OSError, UnicodeError) as e:
        sys.exit("decode table cannot be read (%s): %s" % (type(e).__name__, path))
    head = None
    for line in lines:
        if not line.strip() or line.startswith("#"):
            continue
        a = line.rstrip("\n").split("\t")
        if head is None:
            head = a
            if "k" not in head or "ms" not in head:
                sys.exit("decode table needs the columns k and ms (and optionally ctx): %s" % path)
            continue
        r = dict(zip(head, a))
        c = r.get("ctx", "any") or "any"
        if c not in ("lo", "hi", "any"):
            sys.exit("decode table: ctx must be lo, hi or any: %s" % path)
        try:
            kk, ms = int(r["k"]), float(r["ms"])
        except (KeyError, ValueError):
            sys.exit("decode table: k must be a whole number and ms a number (line %r): %s" % (line.rstrip("\n")[:60], path))
        if not (ms >= 0 and ms != float("inf")):
            sys.exit("decode table: ms must be a finite number >= 0 (line %r): %s" % (line.rstrip("\n")[:60], path))
        if kk < 1:
            sys.exit("decode table: k must be 1 or more (line %r): %s" % (line.rstrip("\n")[:60], path))
        key = (kk, None if c == "any" else c)
        if key in rows:
            sys.exit("decode table: k=%d%s is given twice: %s" % (kk, "" if key[1] is None else " ctx=" + key[1], path))
        rows[key] = ms
    if not rows:
        sys.exit("decode table is empty: %s" % path)
    return rows


class _ExtRows(dict):
    """the rows of an external decode table, with the file name for messages"""
    path = ""


class ExtDecodeTable:
    """外接裝置做 decode 時的步表（只換 decode 的部分，其餘照原系統的表）：
    純 decode 步（k 個序列都在 decode）→ 外部表的 ms(k)。
    混合步（k_dec 個 decode 序列加別的序列的 1 個 prompt token）→ 外部 ms(k_dec) ＋ 原系統這一步比「k_dec 個序列的純 decode 步」多出來的時間（max(0, M原 − D原(k_dec))）。
      理由：多出來的那段是這些 prompt token 擠進同一個 ubatch 的代價，屬於讀入，模型假定外接裝置不影響讀入，所以保留；decode 的那段換成外部值。
    讀入步（每序列 ≥ 2 個 token）、沒有 decode 的步：原系統的表。兩步之間、新請求處理：呼叫端照原系統（不經過這個表）。
    一步的 token 總數 ≥ 該格的門檻（預設 32；純 decode 32 人、合計 32 個 token 的混合步、讀入步）整步用原系統的表、不換（這種步由 GPU 上的原引擎處理，外接裝置不接手）。
    門檻 32 的格外部表不必給 k＝32；門檻 33 的格 32 人的純 decode 步要換，外部表要給到 k＝32。"""

    def __init__(self, base, ext):
        self.base = base
        self.ext = ext

    def ext_ms(self, k, ctx):
        half = ctx_half(ctx) if ctx is not None else None
        for key in ((k, half), (k, None)):
            if key in self.ext:
                return self.ext[key]
        sys.exit("external decode table has no value for k=%d%s (no number is made up): %s" % (k, " (context %s)" % ("< %d" % CTX_THR if half == "lo" else ">= %d" % CTX_THR) if half else "", getattr(self.ext, "path", "")))

    def step_ms(self, nseq, n, k_out, ctx=None, k_dec=None):
        base = self.base.step_ms(nseq, n, k_out, ctx)
        if n >= 2 or not k_dec or nseq * n >= self.base.p_jump:
            return base
        e = self.ext_ms(k_dec, ctx)
        if k_dec == nseq and k_out == nseq:
            return e
        return e + max(0.0, base - self.base.step_ms(k_dec, 1, k_dec, ctx))


# ---------------------------------------------------------------- 閉環
class TaskRun:
    __slots__ = ("agent", "round", "seq", "tool", "rem", "mult_on", "t_start", "problem")


def decode_levels(intervals):
    """各 agent 的 decode 區間 [(t_first, t_done)] → {k: 秒}（同時在 decode 區間內的 agent 數 k；掃描線）。"""
    ev = []
    for a, b in intervals:
        if b > a:
            ev.append((a, 1))
            ev.append((b, -1))
    ev.sort()
    out = defaultdict(float)
    k = 0
    last = None
    for t, d in ev:
        if last is not None and k > 0:
            out[k] += t - last
        k += d
        last = t
    return out


STATE_TOOLS = ("verilator", "gpp")   # 「工具同時狀況」＝這兩類各有幾個在跑（Yosys 不算進狀況）


def load_states(path):
    """overlap_states.tsv（欄 verilator、gpp、cores、tool、mult）→ {(cores, v, g): {tool: mult}}。"""
    out = {}
    with open(path, encoding="utf-8") as f:
        head = f.readline().rstrip("\n").split("\t")
        for line in f:
            if not line.strip():
                continue
            r = dict(zip(head, line.rstrip("\n").split("\t")))
            cell = out.setdefault((int(r["cores"]), int(r["verilator"]), int(r["gpp"])), {})
            if r["tool"] in cell:
                sys.exit("%s: duplicate row for state v%s g%s %s cores %s" % (path, r["verilator"], r["gpp"], r["cores"], r["tool"]))
            cell[r["tool"]] = float(r["mult"])
    if not out:
        sys.exit("%s: no rows" % path)
    return out


def resolve_states(a, tables):
    """--mult-mode total ＝依總份數查 overlap.tsv；state（預設）＝ --states 指定的檔，或表目錄裡的 overlap_states.tsv；都沒有就依總份數查 overlap.tsv。"""
    if getattr(a, "mult_mode", "state") == "total":
        return None
    path = getattr(a, "states", None)
    if not path and tables and os.path.isfile(os.path.join(tables, "overlap_states.tsv")):
        path = os.path.join(tables, "overlap_states.tsv")
    return load_states(path) if path else None


PHASE_COLS = ("run_start_s", "timed_start_s", "timed_end_s")   # 單獨重放檔的選填欄（相對呼叫開始的單獨秒數）：執行開始（編譯做完）、計時段開始、計時段結束；空白＝沒走到那一步


def read_phase_cols(r):
    """單獨重放檔的一列 → (執行開始, 計時段開始, 計時段結束)，空白為 None；三欄沒有全在就回 None（沒有分段資料）。"""
    if not all(c in r for c in PHASE_COLS):
        return None
    return tuple(float(r[c]) if r[c] != "" else None for c in PHASE_COLS)


def set_phase(t, cores, raw, path):
    """t["phase"][核數] ＝ (r0, s0, e0)：這個呼叫單獨跑時，進度（單獨秒數）到 r0 開始執行、到 s0 開始計時段、到 e0 計時段結束；0 ≤ r0 ≤ s0 ≤ e0 ≤ 單獨時長。
    空白（沒走到那一步，例如編譯失敗、答案檢查沒過）＝單獨時長，之後的步也要是空白。"""
    S = t["solo"][cores]
    r0, s0, e0 = (S if x is None else x for x in raw)
    if raw[0] is None and (raw[1] is not None or raw[2] is not None) or raw[1] is None and raw[2] is not None:
        sys.exit("%s: agent %d round %d seq %d: a step is blank but a later one is not (run_start_s, timed_start_s, timed_end_s = %s)" % (path, t["agent"], t["round"], t["seq"], raw))
    tol = 1e-6   # 檔裡的數寫到小數幾位，差一點點不算錯
    if not (-tol <= r0 <= s0 + tol and s0 <= e0 + tol and e0 <= S + tol):
        sys.exit("%s: agent %d round %d seq %d: need 0 <= run_start_s <= timed_start_s <= timed_end_s <= solo time %.6f, got %s" % (path, t["agent"], t["round"], t["seq"], S, raw))
    r0 = min(max(r0, 0.0), S)
    s0 = min(max(s0, r0), S)
    t.setdefault("phase", {})[cores] = (r0, s0, min(max(e0, s0), S))


def attach_solo8(tools, a, tables):
    """8 核（8–15，原系統工具實際可用的核）單獨重放的時長，放進每個工具呼叫的 solo[8]。驗證一律用它。
    來源：--solo8 檔（單獨重放工具呼叫的輸出，取 cores=8 的列；或欄 agent、round、seq、solo8_s），沒給就用表目錄的 tools_solo8.tsv。"""
    path = getattr(a, "solo8", None) or (os.path.join(tables, "tools_solo8.tsv") if tables else None)
    if not path or not os.path.isfile(path):
        sys.exit("8-core solo times missing: give --solo8 (the 8-core solo replay output, columns agent, round, seq, solo8_s), or use tables that have tools_solo8.tsv")
    got, ph = {}, {}
    with open(path, encoding="utf-8") as f:
        head = f.readline().rstrip("\n").split("\t")
        for line in f:
            if not line.strip():
                continue
            r = dict(zip(head, line.rstrip("\n").split("\t")))
            if "solo8_s" in r:
                v = r["solo8_s"]
            elif r.get("cores") == "8":
                v = r["dur_s"]
            else:
                continue
            got[(int(r["agent"]), int(r["round"]), int(r["seq"]))] = float(v)
            raw = read_phase_cols(r)   # 單獨重放檔可多三欄（執行開始、計時段開始與結束）；沒有這三欄的檔，這裡什麼都不做
            if raw is not None:
                ph[(int(r["agent"]), int(r["round"]), int(r["seq"]))] = raw
    n = missing = 0
    for lst in tools.values():
        for t in lst:
            key = (t["agent"], t["round"], t["seq"])
            if key in got:
                t["solo"][8] = got[key]
                if key in ph:
                    set_phase(t, 8, ph[key], path)
                n += 1
            else:
                missing += 1
    if missing:
        sys.exit("%s: %d of %d tool calls have no 8-core solo time" % (path, missing, n + missing))


def solo_same_as_8(a, run, tables=None):
    """omp-loop：15、16 核的單獨時長用 8 核單獨重放的值（單獨一份時 15 核與 8 核差 1% 以內）。
    --solo-same-as-8 給了，或 run、存好的表的 REC/meta.json 有 solo_15_16_from_8 就是。"""
    if getattr(a, "solo_same_as_8", False):
        return True
    for d in (run, tables):
        p = os.path.join(d, "REC", "meta.json") if d else None
        if p and os.path.isfile(p) and json.load(open(p, encoding="utf-8")).get("solo_15_16_from_8") is True:
            return True
    return False


def copy_solo8(tools):
    """每個工具呼叫的 solo[15]、solo[16] ＝ solo[8]（要先 attach_solo8）。"""
    for lst in tools.values():
        for t in lst:
            t["solo"][15] = t["solo"][16] = t["solo"][8]


def solo15_replay(a, run, tables=None):
    """omp8-loop：15 核的單獨時長來自另一趟 15 核（CPU 1–15、15 條執行緒）的單獨重放檔（tools_solo15.tsv），不取 8 核的值。
    --solo15 FILE 給了，或存好的表的 REC/meta.json 有 solo_15_from_replay（檔在表目錄）就回傳檔的路徑，否則回 None。和 --solo-same-as-8 不能同時。"""
    path = getattr(a, "solo15", None)
    if not path:
        for d in (run, tables):
            mp = os.path.join(d, "REC", "meta.json") if d else None
            if mp and os.path.isfile(mp) and json.load(open(mp, encoding="utf-8")).get("solo_15_from_replay") is True:
                if not tables:
                    sys.exit("%s: REC/meta.json says solo_15_from_replay but there is no table folder with tools_solo15.tsv (give --solo15)" % d)
                path = os.path.join(tables, "tools_solo15.tsv")
                break
    if path and solo_same_as_8(a, run, tables):
        sys.exit("--solo15 (15-core solo replay, omp8-loop type workloads) and --solo-same-as-8 (omp-loop) cannot be used together")
    return path


def attach_solo15(tools, path):
    """15 核（CPU 1–15、每份 15 條執行緒）單獨重放的時長，放進每個工具呼叫的 solo[15]；沒有 16 核的值（solo[16] 不設）。
    檔：欄 agent、round、seq、solo15_s；選填欄 run_start_s、timed_start_s、timed_end_s（同 tools_solo8.tsv）、tool、threads、cpus（只給人看）。缺任何一次呼叫就停。"""
    if not path or not os.path.isfile(path):
        sys.exit("15-core solo times missing: give --solo15 (the 15-core solo replay), or use tables that have tools_solo15.tsv")
    got, ph = {}, {}
    for i, r in enumerate(read_tsv(path), start=2):
        if "solo15_s" not in r:
            sys.exit("%s: needs a solo15_s column" % path)
        try:
            key = (int(r["agent"]), int(r["round"]), int(r["seq"]))
            got[key] = float(r["solo15_s"])
            raw = read_phase_cols(r)
        except ValueError:
            sys.exit("%s: data row %d: agent, round, seq must be integers and solo15_s (and run_start_s, timed_start_s, timed_end_s when present) numbers or blank, got %s" % (path, i - 1, r))
        if raw is not None:
            ph[key] = raw
    n = missing = 0
    for lst in tools.values():
        for t in lst:
            key = (t["agent"], t["round"], t["seq"])
            if key in got:
                t["solo"][15] = got[key]
                t["solo"][16] = None
                if key in ph:
                    set_phase(t, 15, ph[key], path)
                n += 1
            else:
                missing += 1
    if missing:
        sys.exit("%s: %d of %d tool calls have no 15-core solo time" % (path, missing, n + missing))


def check_omp_names(mine, where):
    """omp8-loop 的題號也要以 omp_ 開頭（lang_of 與切圈門檻 0.2 ms 都靠這個前綴）；不是就停下，不要無聲地改用別的規則。"""
    bad = sorted({r["problem"] for r in mine if lang_of(r["problem"]) != "omp"})
    if bad:
        sys.exit("%s: problem names of the omp8-loop type workloads must start with omp_ (lang_of and the in-call gap threshold key on it), e.g. %s" % (where, ", ".join(bad[:5])))


INFER_OFF_NOTE = ("  inference slowdown off in every row: the 8-core row and the 15-core row both leave out the slowdown that an inference running alongside puts on the tools, so the benefit of the "
                  "memory bandwidth that a decode moved to an external device would free is NOT in the speedup (E15 / Bq compares 'tools alone, 15 cores' with 'tools alone, 8 cores'); "
                  "the measured slowdown table (--infer-slow-table, 8-core half) is the control that gives an idea of the size of that benefit")
SOLO15_TEXT = "  solo times (15 cores): from a separate 15-core solo replay (tools_solo15.tsv; 15 threads per copy), not the 8-core values; no 16-core row"
SOLO_SAME8_TEXT = "  solo times (15 and 16 cores): the same value as the 8-core solo replay of each call (one copy on 15 cores vs 8 cores differs within 1%); no separate 15-core replay"


def queue_units(run, mine, ltools):
    """共用佇列的 run（記錄領題順序的 REC/problem_takes.tsv）：量測段的領題順序 → (題目清單 [(題, 原 agent, [(請求, 工具)])], 起始順序的 agent, {agent: 第一個請求的送出時刻}, 沒有紀錄的領題數)。
    一題的內容（各輪讀入與生成 token、工具呼叫）跟著題目走。沒有這個檔回傳 None。"""
    path = os.path.join(run, "REC", "problem_takes.tsv")
    if not os.path.isfile(path):
        return None
    takes = sorted((r for r in read_tsv(path) if r["phase"] == "measure"), key=lambda r: int(r["t_monotonic_ns"]))
    if any(lang_of(r["problem"]) == "omp" for r in mine):   # 題號以 omp_ 開頭的 workload：同一題領兩次以上時題號結尾加 ~2、~3；requests.tsv 與 problem_takes.tsv 的題號對不上就停下，不無聲併錯
        taken = {t["problem"] for t in takes}
        lost = sorted({r["problem"] for r in mine if r["problem"] not in taken})
        if lost:
            sys.exit("%s: %d problems of requests.tsv have no take in the measure phase (the same string must appear in both files), e.g. %s" % (path, len(lost), ", ".join(lost[:5])))
    by_problem = defaultdict(list)
    for r in sorted(mine, key=lambda x: (x["agent"], x["round"])):
        by_problem[r["problem"]].append(r)
    units, order, dropped = [], [], 0
    for t in takes:
        a = int(t["agent"])
        if a not in order:
            order.append(a)   # 開頭誰先領是各執行緒搶的，照紀錄；之後的領題由模擬器決定
        lst = by_problem.get(t["problem"])
        if not lst:
            dropped += 1      # 領了但沒做完（硬上限取消），沒有請求紀錄
            continue
        units.append((t["problem"], lst[0]["agent"], [(r, ltools.get((r["agent"], r["round"]), [])) for r in lst]))
    starts = {}
    for r in mine:
        starts[r["agent"]] = min(r["t_sent"], starts.get(r["agent"], r["t_sent"]))
    return units, order, starts, dropped


# ---------------------------------------------------------------- 工具進度模型（可替換）
# run_closed 只用下面這幾個介面，不知道工具怎麼互相影響：
#   start(tr, call)    一次工具呼叫開始（tr：TaskRun，agent／round／seq／tool／problem／t_start 已填；call：tools.tsv 的那一列）
#   len(model)         還沒交回的呼叫數
#   next_event(t)      從 t 起，下一個「有呼叫做完，或進度速率會變」的時刻
#   advance(t0, t1)    把進度從 t0 推到 t1（t1 ≤ next_event(t0)，或等於它）
#   finished()         取出做完的呼叫（TaskRun，依 agent 由小到大）；只在推到 next_event 之後呼叫
#   check()            跑完後：缺輸入就停，不寫任何結果
TASK_EPS = 1e-9


MULT_SOURCES = ("one", "measured", "interp", "from8", "pooled")   # overlap.tsv 的 source 欄：k＝1（定義為 1）、量到的、相鄰兩格內插的、15 核取 8 核的值；pooled：這一類在這個 k 的樣本不夠，用全部工具類合併的值
MULT_SOURCE_WORDS = {"one": "one copy (1, by definition)", "measured": "measured", "interp": "interpolated", "from8": "taken from 8 cores", "pooled": "pooled over all tool classes"}


class SourcedMult(dict):
    """ls.load_overlap 的結果（{(工具, 核數): {份數: 倍率}}）加上每格的來源：src[(工具, 核數, 份數)] ＝ MULT_SOURCES 之一。
    overlap.tsv 沒有 source 欄時不用這個類別（verilog-loop、verilog-cpp-loop、repo-loop 的表都沒有）。
    threads：overlap.tsv 有 threads 欄時 {(工具, 核數): 每份的執行緒數}，沒有就是 None。"""
    src = None
    threads = None
    seg = None        # omp8mem-loop、omp8comp-loop：overlap.tsv 有 mult_compile、mult_startup、mult_check 欄時 {(工具, 核數): {份數: (編譯, 啟動, 檢查)}}，沒有就是 None
    seg_src = None    # {(工具, 核數, 份數): (編譯來源, 啟動來源, 檢查來源)}


def load_mult(path, allow_k1_measured=False):
    """overlap.tsv → 倍率表。有 source 欄時回傳 SourcedMult，每格的來源標明；沒有就是 loopsim 讀出來的原樣。"""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import loopsim as ls
    mult = ls.load_overlap(path, allow_k1_measured)
    hdr, rows = ls.read_tsv(path, ["tool", "cores", "copies"])
    if "source" not in hdr:
        return mult
    out = SourcedMult(mult)
    out.src = {}
    for r in rows:
        s = r["source"]
        if s not in MULT_SOURCES:
            sys.exit("%s:%d: source must be one of %s, got %r" % (path, r["_ln"], "/".join(MULT_SOURCES), s))
        out.src[(r["tool"], int(r["cores"]), int(r["copies"]))] = s
    if "mult_compile" in hdr or "mult_startup" in hdr or "mult_check" in hdr:   # 四段倍數（omp8mem-loop、omp8comp-loop）：三欄與三個來源欄都要有，每格都是正的有限數；來源是 one 的格子必須是 1
        need = ("mult_compile", "src_compile", "mult_startup", "src_startup", "mult_check", "src_check")
        if any(c not in hdr for c in need):
            sys.exit("%s: the segment columns need all of %s" % (path, ", ".join(need)))
        out.seg, out.seg_src = {}, {}
        for r in rows:
            try:
                vals = tuple(float(r[c]) for c in ("mult_compile", "mult_startup", "mult_check"))
            except ValueError:
                sys.exit("%s:%d: mult_compile, mult_startup, mult_check must be numbers" % (path, r["_ln"]))
            srcs = (r["src_compile"], r["src_startup"], r["src_check"])
            for v, sr in zip(vals, srcs):
                if not (v > 0 and v < float("inf")):
                    sys.exit("%s:%d: the segment multipliers must be positive finite numbers" % (path, r["_ln"]))
                if sr not in MULT_SOURCES:
                    sys.exit("%s:%d: segment source must be one of %s, got %r" % (path, r["_ln"], "/".join(MULT_SOURCES), sr))
                if sr == "one" and abs(v - 1.0) > 1e-6:
                    sys.exit("%s:%d: a segment cell with source one must be 1, got %r" % (path, r["_ln"], v))
            if int(r["copies"]) == 1 and not allow_k1_measured and (any(sr != "one" for sr in srcs) or any(abs(v - 1.0) > 1e-6 for v in vals)):   # k＝1 的三段是定義的 1（只有睡眠等待表的 k＝1 是量到的），和計時段一樣
                sys.exit("%s:%d: the copies=1 cell of the segment columns must be 1 (source one) in this table; only the sleep-wait table has measured copies=1 segment cells" % (path, r["_ln"]))
            key = (r["tool"], int(r["cores"]))
            out.seg.setdefault(key, {})[int(r["copies"])] = vals
            out.seg_src[(r["tool"], int(r["cores"]), int(r["copies"]))] = srcs
        if any(set(d) != set(mult.get(k, {})) for k, d in out.seg.items()):
            sys.exit("%s: the segment columns and the table rows do not cover the same copies" % path)
    if "threads" in hdr:   # 有 threads 欄的表每列記每份的執行緒數（8 核組 8 條、15 核組 15 條）；同一類同一核組必須是同一個數
        out.threads = {}
        by = {}
        for r in rows:
            by.setdefault((r["tool"], int(r["cores"])), []).append(r)
        for key, rs in by.items():
            if any("+" in r["threads"] for r in rs):
                # omp8mem-loop、omp8comp-loop：條數隨份數縮小；threads 欄是各份條數用 + 連起來（8+7），k＝1 那一列是合計的整數 T；
                # 這一類這個核組的每一列都要等於 part(T, k)（配置與表頭一致性檢查）
                from omp8_tables import part_threads   # 條數規則只寫在 omp8_tables.py 一個地方；只有條數隨份數縮小的表才用到，其他表不需要這個檔
                bad = [r for r in rs if int(r["copies"]) < 1]
                if bad:
                    sys.exit("%s:%d: copies must be >= 1 (%s at %s cores)" % (path, bad[0]["_ln"], key[0], key[1]))
                one = [r for r in rs if int(r["copies"]) == 1]
                if len(one) != 1 or not re.fullmatch(r"[0-9]+", one[0]["threads"]) or int(one[0]["threads"]) < 1:
                    sys.exit("%s: %s at %s cores has per-copy thread counts (joined by +) but not exactly one copies=1 row with the total as a positive integer" % (path, key[0], key[1]))
                total = int(one[0]["threads"])
                if total != key[1]:
                    sys.exit("%s:%d: the copies=1 row of %s at %d cores says %d threads in total, but the configuration shares out as many threads as the core set has (%d)" % (path, one[0]["_ln"], key[0], key[1], total, key[1]))
                for r in rs:
                    want = "+".join(str(x) for x in part_threads(total, int(r["copies"])))
                    if r["threads"] != want:
                        sys.exit("%s:%d: threads is %r but the rule part(%d, %s) gives %r (%s at %s cores; the total %d is the copies=1 row)" % (path, r["_ln"], r["threads"], total, r["copies"], want, key[0], key[1], total))
                out.threads[key] = ("part", total)
                continue
            for r in rs:
                try:
                    th = int(r["threads"])
                except ValueError:
                    sys.exit("%s:%d: threads must be an integer, got %r" % (path, r["_ln"], r["threads"]))
                if th < 1 or out.threads.setdefault(key, th) != th:
                    sys.exit("%s:%d: threads must be a positive integer, the same on every row of %s at %s cores" % (path, r["_ln"], r["tool"], r["cores"]))
    return out


def fourth_table(mult):
    """倍率表有 source 欄，而且有 threads 欄或有 pooled 的格子（omp-loop 的表兩樣都沒有，輸出不加任何一行）。"""
    return getattr(mult, "src", None) is not None and (mult.threads is not None or "pooled" in mult.src.values())


FOURTH_MULT_TEXT = ("  task multiplier: by the total number of tools running, one column per tool class; table cells are measured by the class itself, pooled over all tool classes "
                    "(too few rounds, or too few groups, of that class at that number of copies), or interpolated between known copies (source column of overlap.tsv)")


def class_cell_lines(mult):
    """倍率表每一類、每個核組各有幾格是自己量的、幾格是 pooled、內插的（k＝1 另列），一類一行。"""
    cnt = {}
    for (tool, cores, k), src in mult.src.items():
        c = cnt.setdefault((tool, cores), {"max": 0})
        c[src] = c.get(src, 0) + 1
        c["max"] = max(c["max"], k)
    out = []
    for (tool, cores) in sorted(cnt):
        c = cnt[(tool, cores)]
        th = ""
        if mult.threads:
            t = mult.threads[(tool, cores)]
            th = (", %d threads per copy" % t) if isinstance(t, int) else (", %d threads in total shared out over the copies, part(%d, copies)" % (t[1], t[1]))
        out.append("  table cells of %s at %d cores%s (copies 1..%d): measured %d, pooled %d, interpolated %d, one copy %d" % (
            tool, cores, th, c["max"], c.get("measured", 0), c.get("pooled", 0), c.get("interp", 0), c.get("one", 0)))
        if getattr(mult, "seg_src", None):   # 四段倍數（omp8mem-loop、omp8comp-loop）：每一段的格子來源
            cnt2 = {}
            for (t_, c_, k_), srcs in mult.seg_src.items():
                if (t_, c_) == (tool, cores):
                    for g_, sr_ in zip(("compile", "start-up", "check"), srcs):
                        d_ = cnt2.setdefault(g_, {})
                        d_[sr_] = d_.get(sr_, 0) + 1
            out.append("  segment cells of %s at %d cores: %s" % (tool, cores, "; ".join("%s measured %d, pooled %d, interpolated %d, one copy %d" % (g_, d_.get("measured", 0), d_.get("pooled", 0), d_.get("interp", 0), d_.get("one", 0)) for g_, d_ in cnt2.items())))
    return out


def mult_use_text(use):
    """各來源的倍率格用掉多少工具進度時間（所有在跑的工具、每段 ×長度加總）；use＝{來源: 秒}。"""
    tot = sum(use.values())
    if tot <= 0:
        return "no tool progress"
    return ", ".join("%s %.1f%%" % (MULT_SOURCE_WORDS[k], 100 * use[k] / tot) for k in MULT_SOURCES if use.get(k))


INFER_SOURCES = ("measured", "pooled")   # infer_slow.tsv 的 source 欄（omp8_tables.py infer 寫的）


class InferTable(dict):
    """{工具: [(份數, 倍數) 依份數排序]}；cores＝這張表是哪個核組的列，path＝來源檔（錯誤訊息用）。
    seg＝None（預設）或 {段: {工具: [(份數, 倍數)]}}（--infer-slow-segments：f_compile、f_startup、f_check 三欄，對照用）。"""
    cores = None
    path = None
    seg = None


INFER_SEG_COLS = (("compile", "f_compile"), ("start", "f_startup"), ("tail", "f_check"))   # 模擬器的段名（_segment 回傳的）→ infer_slow.tsv 的欄
INFER_SEG_SOURCES = ("measured", "pooled", "interp")


def load_infer_table(path, cores, seg=False):
    """推論拖慢工具的小表 infer_slow.tsv（欄 tool、cores、copies、factor；選填 source、basis、threads）→ 這個核組的 InferTable。
    每一類要有 copies＝1 那一列；份數不重複、倍數是正的有限數；這個核組一列都沒有就停。其他核組的列不看（不解析）。"""
    import math
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import loopsim as ls
    hdr, rows = ls.read_tsv(path, ["tool", "cores", "copies", "factor"])
    out = InferTable()
    out.cores, out.path = cores, path
    seen = set()
    for r in rows:
        if ls.inum(r, "cores", path) != cores:
            continue
        k, f = ls.inum(r, "copies", path), ls.num(r, "factor", path)
        if k < 1 or not (f > 0 and math.isfinite(f)):
            sys.exit("%s:%d: copies must be >= 1 and factor a positive finite number" % (path, r["_ln"]))
        if r.get("source", "measured") not in INFER_SOURCES:
            sys.exit("%s:%d: source must be one of %s, got %r" % (path, r["_ln"], "/".join(INFER_SOURCES), r["source"]))
        if (r["tool"], k) in seen:
            sys.exit("%s:%d: duplicate (%s, %d cores, %d copies)" % (path, r["_ln"], r["tool"], cores, k))
        seen.add((r["tool"], k))
        out.setdefault(r["tool"], []).append((k, f))
    if not out:
        sys.exit("%s: no rows for %d cores" % (path, cores))
    for tool, pts in out.items():
        pts.sort()
        if pts[0][0] != 1:
            sys.exit("%s: %s at %d cores has no copies=1 row (the smallest copies is %d)" % (path, tool, cores, pts[0][0]))
    if seg:   # --infer-slow-segments：三段的推論因子；沒有這三欄的表（或某類某段沒有 copies=1 的值）就停下，不假設 1
        for _g, col in INFER_SEG_COLS:
            if col not in hdr:
                sys.exit("%s: --infer-slow-segments needs the column %s (omp8_tables.py infer --segments ... makes it); a table without the segment columns can only be used without that option" % (path, col))
        out.seg = {g: {} for g, _c in INFER_SEG_COLS}
        for r in rows:
            if ls.inum(r, "cores", path) != cores:
                continue
            k = ls.inum(r, "copies", path)
            for g, col in INFER_SEG_COLS:
                v = r.get(col, "")
                if v == "":
                    continue
                f = ls.num(r, col, path)
                if not (f > 0 and math.isfinite(f)):
                    sys.exit("%s:%d: %s must be a positive finite number" % (path, r["_ln"], col))
                if r.get("src_" + col[2:], "measured") not in INFER_SEG_SOURCES:
                    sys.exit("%s:%d: src_%s must be one of %s, got %r" % (path, r["_ln"], col[2:], "/".join(INFER_SEG_SOURCES), r.get("src_" + col[2:])))
                out.seg[g].setdefault(r["tool"], []).append((k, f))
        for g, col in INFER_SEG_COLS:
            for tool in out:
                pts = sorted(out.seg[g].get(tool, []))
                if not pts or pts[0][0] != 1:
                    sys.exit("%s: %s at %d cores has no copies=1 value in column %s" % (path, tool, cores, col))
                out.seg[g][tool] = pts
    return out


def check_infer_classes(tab, ltools):
    """小表要涵蓋這個 run 的每一類工具（先查，不要跑到一半才停）。"""
    if tab is None:
        return
    miss = sorted({t["tool"] for lst in ltools.values() for t in lst} - set(tab))
    if miss:
        sys.exit("%s: no rows for tool class %s at %d cores" % (tab.path, ", ".join(miss), tab.cores))


def infer_range_note(tab, n_agents):
    """表的最大份數比 agent 數小：同時在跑的工具超過那個數就會停下，先印一行讓人知道。"""
    kmax = min(pts[-1][0] for pts in tab.values())
    if kmax < n_agents:
        return "  note: the inference slowdown table (%d cores) goes up to %d copies but this run has %d agents; the run stops if more than %d tools run at once" % (tab.cores, kmax, n_agents, kmax)
    return None


def infer_table_factor(tab, tool, j, cores):
    """工具 tool 在 j 份同時在跑時的推論拖慢倍數：份數之間線性內插；超過表的最大份數就停下（不外插，同倍率表）。"""
    pts = tab.get(tool)
    if pts is None:
        sys.exit("inference slowdown table has no rows for tool %s at %d cores" % (tool, cores))
    if j > pts[-1][0]:
        sys.exit("inference slowdown table has no factor for %s at %d cores, %d copies (the table goes up to %d copies; nothing is made up beyond the measured range)" % (tool, cores, j, pts[-1][0]))
    for (k0, f0), (k1, f1) in zip(pts, pts[1:] + [pts[-1]]):
        if j == k0:
            return f0
        if k0 < j < k1:
            return f0 + (f1 - f0) * (j - k0) / (k1 - k0)
    return pts[-1][1]


def infer_seg_factor(tab, tool, j, g, cores):
    """--infer-slow-segments：工具 tool 在 j 份同時在跑時、段 g（compile、start、tail）的推論拖慢倍數（f_compile、f_startup、f_check）；份數之間線性內插，超過這一段最後一個已知的份數就停下（不外插）。"""
    pts = tab.seg[g].get(tool)
    if pts is None:
        sys.exit("inference slowdown table has no segment factor for tool %s at %d cores" % (tool, cores))
    if j > pts[-1][0]:
        sys.exit("inference slowdown table has no %s factor for %s at %d cores, %d copies (the segment column goes up to %d copies; nothing is made up beyond it)" % (dict(INFER_SEG_COLS)[g], tool, cores, j, pts[-1][0]))
    for (k0, f0), (k1, f1) in zip(pts, pts[1:] + [pts[-1]]):
        if j == k0:
            return f0
        if k0 < j < k1:
            return f0 + (f1 - f0) * (j - k0) / (k1 - k0)
    return pts[-1][1]


class MultTableModel:
    """預設模型：剩下的量＝單獨時長（任務＝實測時用實測時長），進度速率＝1／倍率；倍率依當下同時在跑的工具狀況查表。"""

    def __init__(self, task_mode, cores, mult, mult_cores=None, states=None):
        self.task_mode, self.cores, self.mult = task_mode, cores, mult
        self.mult_cores, self.states = mult_cores, states
        self.running = {}                    # agent -> TaskRun
        self.missing = set()                 # 模擬中出現、但沒有量過的 (核數, verilator 份數, g++ 份數, 工具)
        self.infer_slow = 1.0                # CPU 上有推論在跑時，工具進度速率再除以這個數（預設 1.0＝關；run_closed 設）
        self.infer_on = False                # 現在 server 手上有沒有請求（run_closed 在每一段開頭設）
        self.infer_tab = None                # {工具: [(份數, 倍數)]}（--infer-slow-table）；給了就取代固定的 infer_slow，倍數依工具類別與同時份數查
        self.src_use = {} if getattr(mult, "src", None) else None   # 倍率表有 source 欄時，記每種來源的格子用掉多少工具進度時間（秒）

    def start(self, tr, call):
        tr.mult_on = self.task_mode != "original"
        tr.rem = call["t_end"] - call["t_start"] if self.task_mode == "original" else call["solo"][self.cores]
        self.running[tr.agent] = tr

    def __len__(self):
        return len(self.running)

    def mult_of(self, tr, j):
        if not tr.mult_on:
            return 1.0
        cores = self.mult_cores or self.cores
        if self.states is not None and tr.tool in STATE_TOOLS:   # 依當下狀況查；狀況一變，下一段就換倍率
            key = (cores,) + tuple(sum(1 for x in self.running.values() if x.tool == k) for k in STATE_TOOLS)
            m = self.states.get(key, {}).get(tr.tool)
            if m is None:
                self.missing.add(key + (tr.tool,))
                return 1.0   # 只為了把缺的狀況列完；check() 會停下，不寫任何結果
            return self._infer(tr, j, m)
        m = self.mult.get((tr.tool, cores), {}).get(j)
        if m is None:
            rows = self.mult.get((tr.tool, cores))
            sys.exit("overlap table has no multiplier for %s at %d cores, %d copies%s" % (
                tr.tool, cores, j, (" (the table goes up to %d copies; nothing is made up beyond the measured range)" % max(rows)) if rows else ""))
        return self._infer(tr, j, m)

    def _infer(self, tr, j, m):
        """推論在跑時（server 手上有請求）的倍率：固定倍數 infer_slow，或依類別與份數查的小表；沒開就原樣。"""
        if not self.infer_on:
            return m
        if self.infer_tab is not None:
            return m * infer_table_factor(self.infer_tab, tr.tool, j, getattr(self.infer_tab, "cores", None) or self.mult_cores or self.cores)
        return m * self.infer_slow if self.infer_slow != 1.0 else m

    def next_event(self, t):
        j = len(self.running)
        return min(t + tr.rem * self.mult_of(tr, j) for tr in self.running.values())

    def advance(self, t0, t1):
        j = len(self.running)
        cnt = [tr for tr in self.running.values() if tr.mult_on and self._counts_src(tr)] if self.src_use is not None and t1 > t0 else []   # 格子的用量算這一段開頭所在的段（remaining 更新之前）
        for tr in self.running.values():
            tr.rem -= (t1 - t0) / self.mult_of(tr, j)
        if self.src_use is not None and t1 > t0:
            cores = self.mult_cores or self.cores
            for tr in cnt:
                s = self.mult.src.get((tr.tool, cores, j))
                if s:
                    self.src_use[s] = self.src_use.get(s, 0.0) + (t1 - t0)

    def _counts_src(self, tr):
        return True

    def finished(self):
        ended = [a for a, tr in self.running.items() if tr.rem <= TASK_EPS]
        return [self.running.pop(a) for a in sorted(ended)]

    def check(self):
        if self.missing:
            sys.exit("multiplier missing for these tool states (measure them, add to the states table, run again):\n" +
                     "\n".join("  cores=%d verilator=%d gpp=%d tool=%s" % k for k in sorted(self.missing)))


class CappedMultTableModel(MultTableModel):
    """倍率表模型加上真實流程的兩個上限（值從 run 的 REC/meta.json 讀：omp.cap_s、omp.call_limit_s）。
    每個呼叫的單獨時長分三個里程（單獨重放檔的 run_start_s、timed_start_s、timed_end_s，進度的單獨秒數）：編譯做完＝執行開始、計時段開始、計時段結束。
    - 計時段上限：進度到計時段開始起算，牆鐘滿 cap_s 而計時段還沒做完，剩下的計時工作不做（對應真實流程「累計超過上限就提早停、輪數變少」），進度直接跳到計時段結束，接著做計時之後的收尾。
    - 整個呼叫上限：進度到執行開始起算，牆鐘滿 call_limit_s 而呼叫還沒做完，呼叫在那一刻結束（對應真實流程的 run_timeout：被殺）。編譯另有上限，不模擬（編譯時間不受這個選項影響）。
    兩個都不改請求與回饋的內容（模擬器只動時間）。限制：真實的計時段「每輪做完才檢查、至少 2 輪」，這裡在整 cap_s 秒就停，不湊整輪。
    碰到上限的呼叫記在 hit_rows：(agent, round, seq, problem, 'timed' 或 'call', 時刻)。"""

    def __init__(self, task_mode, cores, mult, mult_cores=None, states=None, caps=None):
        super().__init__(task_mode, cores, mult, mult_cores, states)
        self.caps = caps or {"timed": None, "call": None}   # {"timed": 秒或 None, "call": 秒或 None}；None＝那個上限關
        self.st = {}                   # agent -> 這個呼叫的里程與已走到的時刻
        self.hit_rows = []
        self.n_started = 0
        self.scope = self.caps.get("scope", "call")   # "call"（預設）＝倍數乘整個呼叫；"timed"（--mult-scope timed，敏感度選項）＝只乘計時段，其他段照單獨時長（倍數 1）；"startup"（--mult-scope startup）＝計時段乘表的倍數、啟動段乘量到的啟動倍數、編譯與計時之後照 --outside-mult
        self.startup = self.caps.get("startup")        # {(工具, 核數): {份數: 啟動段倍數}}（--startup-table）
        self.outside = self.caps.get("outside", "one") # 編譯段與計時之後的段：one＝倍數 1；timed＝和計時段同一個倍數
        self.compile_wall = {}                         # (agent, round, seq) -> 編譯段（呼叫開始到執行開始）的模擬牆鐘秒；只輸出用（segments 才印「>= 編譯上限」的呼叫數），不影響計算
        self.call_log = {}             # (agent, round, seq) -> (計時段開始時刻, 計時段結束時刻, 被計時段上限截斷, 被整個呼叫上限殺掉)；只輸出用（whatif 子命令的 calls_<列>.tsv），不影響計算；沒有計時段的呼叫兩個時刻是 None

    def start(self, tr, call):
        super().start(tr, call)
        if not tr.mult_on or (self.caps["timed"] is None and self.caps["call"] is None and self.scope == "call"):   # 任務用實測時長：上限已經在實測值裡；兩個上限都關：不要分段欄
            return
        ph = call.get("phase", {}).get(self.cores)
        if ph is None:
            sys.exit("the time limits need run_start_s, timed_start_s, timed_end_s in the %d-core solo replay file (agent %d round %d seq %d has none)" % (self.cores, tr.agent, tr.round, tr.seq))
        r0, s0, e0 = ph
        st = {"S": call["solo"][self.cores], "r0": r0, "s0": s0, "e0": e0, "t_run": None, "t_timed": None, "timed_done": e0 - s0 <= TASK_EPS,
              "has_timed": e0 - s0 > TASK_EPS, "t_timed_end": None, "cut": False, "killed": False, "key": (tr.agent, tr.round, tr.seq)}
        if r0 <= TASK_EPS:
            st["t_run"] = tr.t_start
        if s0 <= TASK_EPS:
            st["t_timed"] = tr.t_start
        self.st[tr.agent] = st
        self.n_started += 1

    def _deadlines(self, tr, st, t, m):
        """還沒到的上限時刻（計時段上限、呼叫上限）；起點還沒走到的，用現在的倍率往前推（倍率一變，下一個事件會重算）。"""
        out = []
        p = st["S"] - tr.rem
        if self.caps["timed"] is not None and not st["timed_done"]:
            t_s = st["t_timed"] if st["t_timed"] is not None else t + max(0.0, st["s0"] - p) * m
            out.append(t_s + self.caps["timed"])
        if self.caps["call"] is not None and tr.rem > TASK_EPS:
            t_r = st["t_run"] if st["t_run"] is not None else t + max(0.0, st["r0"] - p) * m
            out.append(t_r + self.caps["call"])
        return out

    def _in_timed(self, tr, st):
        p = st["S"] - tr.rem
        return st["s0"] - TASK_EPS <= p < st["e0"] - TASK_EPS

    def _segment(self, tr, st):
        p = st["S"] - tr.rem
        if p < st["r0"] - TASK_EPS:
            return "compile"
        if p < st["s0"] - TASK_EPS:
            return "start"
        if p < st["e0"] - TASK_EPS:
            return "timed"
        return "tail"

    def _seg_mult(self, tr, j, seg):
        cores = self.mult_cores or self.cores
        row = (getattr(self.mult, "seg", None) or {}).get((tr.tool, cores))
        v = row.get(j) if row else None
        if v is None:
            sys.exit("segment multiplier table has no cell for %s at %d cores, %d copies%s" % (tr.tool, cores, j, (" (the table goes up to %d copies; nothing is made up beyond the measured range)" % max(row)) if row else ""))
        return v[0] if seg == "compile" else (v[1] if seg == "start" else v[2])

    def _startup_mult(self, tr, j):
        cores = self.mult_cores or self.cores
        row = self.startup.get((tr.tool, cores))
        m = row.get(j) if row else None
        if m is None:
            sys.exit("start-up table has no multiplier for %s at %d cores, %d copies%s" % (tr.tool, cores, j, (" (the table goes up to %d copies; nothing is made up beyond the measured range)" % max(row)) if row else ""))
        return m

    def mult_of(self, tr, j):
        m = super().mult_of(tr, j)
        if self.scope == "timed" and tr.mult_on:
            st = self.st.get(tr.agent)
            if st is not None and not self._in_timed(tr, st):
                return 1.0   # 計時段之外（編譯、啟動、計時之後的檢查）：單獨時長，不乘倍數（也不乘推論拖慢）
        elif self.scope == "startup" and tr.mult_on:
            st = self.st.get(tr.agent)
            if st is not None:
                seg = self._segment(tr, st)
                if seg == "start":
                    return self._startup_mult(tr, j)   # 啟動段：量到的啟動倍數（不乘推論拖慢）
                if seg != "timed":
                    return 1.0 if self.outside == "one" else m
        elif self.scope == "segments" and tr.mult_on:   # 四段：編譯、啟動、計時段、計時後檢查各乘這張表量到的倍數；計時段是表的 mult（含推論拖慢，若開著）
            st = self.st.get(tr.agent)
            if st is not None:
                seg = self._segment(tr, st)
                if seg != "timed":
                    v = self._seg_mult(tr, j, seg)
                    if self.infer_on and self.infer_tab is not None and self.infer_tab.seg is not None:   # --infer-slow-segments（對照）：推論在跑時，另外三段乘各自的推論因子；預設（沒給）不進這裡
                        v *= infer_seg_factor(self.infer_tab, tr.tool, j, seg, getattr(self.infer_tab, "cores", None) or self.mult_cores or self.cores)
                    return v
        return m

    def _counts_src(self, tr):
        if self.scope == "call":
            return True
        st = self.st.get(tr.agent)
        return st is None or self._in_timed(tr, st)

    def next_event(self, t):
        j = len(self.running)
        best = super().next_event(t)
        for tr in self.running.values():
            st = self.st.get(tr.agent)
            if st is None:
                continue
            m = self.mult_of(tr, j)
            for d in self._deadlines(tr, st, t, m):
                if d < best:
                    best = max(d, t)
            if self.scope == "timed" and tr.mult_on and st["e0"] - st["s0"] > TASK_EPS:   # 倍數在計時段的兩端換，兩端都是事件
                p = st["S"] - tr.rem
                b = st["s0"] if p < st["s0"] - TASK_EPS else (st["e0"] if p < st["e0"] - TASK_EPS else None)
                if b is not None and t + (b - p) * m < best:
                    best = max(t + (b - p) * m, t)
            elif self.scope in ("startup", "segments") and tr.mult_on:   # 倍數在編譯、啟動、計時、計時之後四段的三個交界換，三個都是事件
                p = st["S"] - tr.rem
                b = next((x for x in (st["r0"], st["s0"], st["e0"]) if p < x - TASK_EPS), None)
                if b is not None and t + (b - p) * m < best:
                    best = max(t + (b - p) * m, t)
        return best

    def advance(self, t0, t1):
        j = len(self.running)
        snap = {a: (tr.rem, self.mult_of(tr, j)) for a, tr in self.running.items() if a in self.st}
        super().advance(t0, t1)
        for a, (rem0, m) in snap.items():
            tr, st = self.running[a], self.st[a]
            S = st["S"]
            p0, p1 = S - rem0, S - tr.rem
            for key, mark in (("t_run", st["r0"]), ("t_timed", st["s0"])):
                if st[key] is None and p1 >= mark - TASK_EPS:
                    st[key] = min(t1, t0 + max(0.0, mark - p0) * m)   # 這一段倍率不變，里程的時刻照比例算
                    if key == "t_run":
                        self.compile_wall[st["key"]] = st[key] - tr.t_start
            if self.caps["timed"] is not None and not st["timed_done"] and st["t_timed"] is not None:
                if p1 >= st["e0"] - TASK_EPS:
                    st["timed_done"] = True
                    st["t_timed_end"] = min(t1, t0 + max(0.0, st["e0"] - p0) * m)
                elif t1 >= st["t_timed"] + self.caps["timed"] - TASK_EPS:
                    tr.rem = S - st["e0"]
                    st["timed_done"] = True
                    st["t_timed_end"] = t1
                    st["cut"] = True
                    self.hit_rows.append((tr.agent, tr.round, tr.seq, tr.problem, "timed", t1))
            if self.caps["call"] is not None and st["t_run"] is not None and tr.rem > TASK_EPS and t1 >= st["t_run"] + self.caps["call"] - TASK_EPS:
                tr.rem = 0.0
                st["killed"] = True
                if st["has_timed"] and st["t_timed"] is not None and st["t_timed_end"] is None:
                    st["t_timed_end"] = t1
                if self.hit_rows and self.hit_rows[-1] == (tr.agent, tr.round, tr.seq, tr.problem, "timed", t1):   # 同一刻兩個上限都到：被殺的呼叫算被殺，不再算計時段停下（原系統紀錄裡兩個旗標不會同時有）
                    self.hit_rows.pop()
                self.hit_rows.append((tr.agent, tr.round, tr.seq, tr.problem, "call", t1))

    def finished(self):
        done = super().finished()
        for tr in done:
            st = self.st.pop(tr.agent, None)
            if st is not None:
                self.call_log[st["key"]] = (st["t_timed"] if st["has_timed"] else None, st["t_timed_end"] if st["has_timed"] else None, st["cut"], st["killed"])
        return done


def resolve_scope(a, mults):
    """--mult-scope auto（預設）＝用到的倍率表都有四段欄（mult_compile…）就用四段（segments），都沒有就整段乘（call）；一部分有一部分沒有就停。
    其他值照給的；segments 要每張表都有四段欄。結果寫回 a.mult_scope（cap_settings 讀）。"""
    sc = getattr(a, "mult_scope", "auto")
    have = [getattr(m, "seg", None) is not None for m in mults if m is not None]
    if sc == "auto":
        if not any(have):
            sc = "call"
        elif all(have):
            sc = "segments"
        else:
            sys.exit("the multiplier tables of this run do not all have the four-segment columns (mult_compile, mult_startup, mult_check): some do, some do not; give --mult-scope call for the whole-call rule")
    elif sc == "segments" and not (have and all(have)):
        sys.exit("--mult-scope segments needs the four-segment columns (mult_compile, mult_startup, mult_check) in every multiplier table of the run")
    a.mult_scope = sc
    return sc


def startup_extra(a, scope):
    """--mult-scope startup：啟動段倍數表（--startup-table，欄 tool、cores、copies、mult_startup）與編譯／計時之後兩段的處理（--outside-mult one|timed）。其他 scope 回傳空。"""
    if scope != "startup":
        return {}
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import loopsim as ls
    hdr, rows = ls.read_tsv(a.startup_table, ["tool", "cores", "copies", "mult_startup"])
    tab = {}
    for r in rows:
        k, m = ls.inum(r, "copies", a.startup_table), ls.num(r, "mult_startup", a.startup_table)
        if k < 1 or not m > 0:
            sys.exit("%s:%d: copies must be >= 1 and mult_startup positive" % (a.startup_table, r["_ln"]))
        key = (r["tool"], ls.inum(r, "cores", a.startup_table))
        if k in tab.setdefault(key, {}):
            sys.exit("%s:%d: duplicate (%s, %d cores, %d copies)" % (a.startup_table, r["_ln"], key[0], key[1], k))
        tab[key][k] = m
    return {"startup": tab, "outside": getattr(a, "outside_mult", "one")}


def cap_settings(a, run, fourth):
    """→ None（兩個上限都關）或 {"timed": 秒或 None, "call": 秒或 None}。--cap-timed／--cap-call 是 auto（預設）、on、off：
    auto＝用 15 核單獨重放檔的 workload（omp8-loop、omp8mem-loop、omp8comp-loop）開、其他 workload 關（其他 workload 不印上限行）；值從 run 的 REC/meta.json 的 omp.cap_s、omp.call_limit_s 讀，沒有就停。"""
    on = {}
    for k in ("timed", "call"):
        m = getattr(a, "cap_" + k, "auto")
        on[k] = m == "on" or (m == "auto" and fourth)
    scope = getattr(a, "mult_scope", "auto")
    if scope == "auto":
        scope = "call"   # resolve_scope 還沒呼叫時：整段乘
    if scope != "call" and not fourth:
        sys.exit("--mult-scope %s needs the solo replay tables (the files with run_start_s, timed_start_s, timed_end_s)" % scope)
    if scope == "startup" and not getattr(a, "startup_table", None):
        sys.exit("--mult-scope startup needs --startup-table FILE (columns tool, cores, copies, mult_startup)")
    if scope != "startup" and (getattr(a, "startup_table", None) or getattr(a, "outside_mult", "one") != "one"):
        sys.exit("--startup-table and --outside-mult are for --mult-scope startup only")
    if scope != "call" and getattr(a, "tool_model", "mult") != "mult":
        sys.exit("--mult-scope %s works with the multiplier-table tool model only, not with --tool-model cgroup" % scope)
    if not any(on.values()):
        if scope == "call":
            return None
        out0 = {"timed": None, "call": None, "scope": scope, **startup_extra(a, scope)}
        if scope == "segments":
            omp0 = json.load(open(os.path.join(run, "REC", "meta.json"), encoding="utf-8")).get("omp") or {}
            cl0 = omp0.get("compile_limit_s")
            out0["compile_limit"] = float(cl0) if isinstance(cl0, (int, float)) and not isinstance(cl0, bool) and cl0 > 0 else None
        return out0
    omp = json.load(open(os.path.join(run, "REC", "meta.json"), encoding="utf-8")).get("omp") or {}
    out = {}
    for k, key in (("timed", "cap_s"), ("call", "call_limit_s")):
        if not on[k]:
            out[k] = None
            continue
        v = omp.get(key)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not v > 0:
            sys.exit("%s: omp.%s must be a positive number (the limit the measured run used), got %r; the time limits are on by default for workloads with solo replay files (--cap-%s off turns this one off)" % (os.path.join(run, "REC", "meta.json"), key, v, k))
        out[k] = float(v)
    if scope != "call":
        out["scope"] = scope
        out.update(startup_extra(a, scope))
        if scope == "segments":   # 編譯上限（REC/meta.json omp.compile_limit_s）不套用，只數編譯段模擬牆鐘 >= 它的呼叫（輸出）
            cl = omp.get("compile_limit_s")
            out["compile_limit"] = float(cl) if isinstance(cl, (int, float)) and not isinstance(cl, bool) and cl > 0 else None
    return out


MULT_SCOPE_SEGMENTS_NOTE = ("  multiplier applied to: FOUR SEGMENTS (compile, start-up, timed section, check after the timed section; cut by run_start_s, timed_start_s, timed_end_s of the solo replay), each by its own measured "
                            "multiplier of the number of tools running (columns mult_compile, mult_startup, mult, mult_check of the table; sources in src_*); the timed-section limit and the call limit apply, the compile limit is not applied; "
                            "the inference slowdown, when on, is applied to the timed section only; --mult-scope call gives the whole-call rule for comparison; "
                            "the 'multiplier cells used' share below counts the timed section only, the cells of the other three segments are listed in the 'segment cells of' lines")
INFER_SEG_NOTE = ("  --infer-slow-segments (a comparison option): while the server holds any request the compile, start-up and check segments are also multiplied by the factors f_compile, f_startup, f_check of the "
                  "inference slowdown table (by tool class and number of tools running, linear between table copies; the line above gives the default rule: factor 1 there)")
MULT_SCOPE_STARTUP_NOTE = ("  multiplier applied to: the timed section (table multiplier) and the START-UP segment (start-up multiplier of the tool at k copies from --startup-table: start-up time at k copies / the "
                           "solo start-up time); the compile segment and the check after the timed section get %s (--outside-mult); a sensitivity option (the default of tables without the four-segment columns multiplies the whole call, of tables with them the four segments); "
                           "the inference slowdown, when on, is applied to the timed section only; the number of tools running still counts every running call")
MULT_SCOPE_NOTE = ("  multiplier applied to: ONLY the timed section (--mult-scope timed, a sensitivity option; the default of tables without the four-segment columns multiplies the whole call, of tables with them the four segments): before the timed section and after it "
                   "(compile, start-up, checks) a call takes its solo time, multiplier 1 (the inference slowdown, when it is on, is applied to the timed section only); the number of tools running still counts every running call")


def orig_cap_counts(run, prob, cut):
    """原系統紀錄裡碰到上限的呼叫：計時段上限＝REC/tools.tsv 的 capped＝1；整個呼叫上限＝verdict＝run_timeout。cut 的題不算。回傳 (計時段, 呼叫, 呼叫總數)；沒有這兩欄回傳 None。"""
    rows = read_tsv(os.path.join(run, "REC", "tools.tsv"))
    if not rows or "capped" not in rows[0] or "verdict" not in rows[0]:
        return None
    rows = [r for r in rows if prob.get((int(r["agent"]), int(r["round"]))) not in cut]
    return sum(1 for r in rows if r["capped"] == "1"), sum(1 for r in rows if r["verdict"] == "run_timeout"), len(rows)


def cap_text(caps, caps_out, task_rows, cut, orig):
    """兩個數字並列：模擬裡碰到上限的呼叫數，和原系統紀錄裡碰到上限的呼叫數。"""
    hits = [h for h in caps_out.get("hits", []) if h[3] not in cut]
    n = sum(1 for r in task_rows if r[4] not in cut)
    sim = "timed section stopped %d, call killed %d of %d calls" % (sum(1 for h in hits if h[4] == "timed"), sum(1 for h in hits if h[4] == "call"), n)
    o = ("timed section stopped %d, call killed %d of %d calls" % orig) if orig else "not available (REC/tools.tsv has no capped / verdict columns)"
    lim = "timed section %s, whole call %s" % tuple(("%g s" % caps[k]) if caps[k] is not None else "off" for k in ("timed", "call"))
    return "calls at a time limit (%s): simulated: %s | original record: %s" % (lim, sim, o)


def compile_text(caps, caps_out, task_rows, cut):
    """四段模型（segments）才印：編譯段的模擬牆鐘 >= 流程的編譯上限（REC/meta.json omp.compile_limit_s）的呼叫數；編譯上限不套用（呼叫照做），只數。沒有就 None。"""
    if caps is None or caps.get("scope") != "segments" or not caps.get("compile_limit"):
        return None
    wall = caps_out.get("compile_wall") or {}
    n = sum(1 for r in task_rows if r[4] not in cut)
    over = sum(1 for r in task_rows if r[4] not in cut and wall.get((r[0], r[1], r[2]), 0.0) >= caps["compile_limit"] - TASK_EPS)
    return "calls whose simulated compile segment took >= %g s of wall time (the compile limit of the flow is not applied; the call goes on): %d of %d calls" % (caps["compile_limit"], over, n)


CAP_NOTE = ("  time limits in the simulation (REC/meta.json omp.cap_s, omp.call_limit_s): the timed section stops when it has run its limit since it began (the rest of its timed work is dropped, "
            "the call goes on with what follows it); the call is killed when its run has lasted the limit (compile time not counted); requests and feedback are not changed, only the time")


def attach_phases(tools, path):
    """--phases-solo 檔（欄 agent、round、seq、idx、kind、repo、jobs、solo_s、cpu_s、ctest_log；由單獨重放寫出）
    放進每個工具呼叫的 phases_solo；ctest_log 是相對於這個檔的路徑。缺任何一次呼叫就停。"""
    got = defaultdict(list)
    for r in read_tsv(path):
        if r.get("ctest_log"):
            r = dict(r, ctest_log=os.path.join(os.path.dirname(os.path.abspath(path)), r["ctest_log"]))
        got[(int(r["agent"]), int(r["round"]), int(r["seq"]))].append(r)
    missing = []
    for lst in tools.values():
        for t in lst:
            key = (t["agent"], t["round"], t["seq"])
            if key in got:
                t["phases_solo"] = sorted(got[key], key=lambda r: int(r["idx"]))
            else:
                missing.append(key)
    if missing:
        sys.exit("%s: no solo measurement for %d tool calls (agent, round, seq): %s" % (path, len(missing), ", ".join(map(str, sorted(missing)[:10]))))


def tool_model_factory(a):
    """指令列 --tool-model → 給 run_closed 的 tool_model 參數（None＝倍率表）。"""
    if getattr(a, "tool_model", "mult") == "mult":
        return None
    if not a.tool_model_file:
        sys.exit("--tool-model %s needs --tool-model-file (the model's toolmodel.py)" % a.tool_model)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import toolmodel_cgroup
    core = toolmodel_cgroup.load_core(a.tool_model_file)

    def make(task_mode, cores, mult, mult_cores=None, states=None):
        if task_mode == "original":   # 任務＝實測時長：沒有互搶可模擬
            return MultTableModel(task_mode, cores, mult, mult_cores, states)
        return toolmodel_cgroup.CgroupModel(core, cores)

    return make


def run_closed(reqs, tools, table, gap, mult, cores, task_mode, client_gap=0.0, n_batch=N_BATCH, n_ubatch=N_UBATCH, req_latency=0.0, mult_cores=None, states=None, queue=None, tool_model=None, report=None, infer_slow=1.0, src_use=None, infer_tab=None, caps=None, caps_out=None):
    """閉環：每個 agent 的下一個請求在上一個請求做完、它的工具呼叫（單獨時長 × 同時份數倍率）做完之後才送出。
    reqs：{agent: [請求 dict 依 round]}；tools：{(agent, round): [{seq, tool, t_start, t_end, solo{15,16}}]}。
    server 與任務同一條時間軸：任務在連續時間裡的進度由工具進度模型給（預設 MultTableModel：依「同時有幾個任務」查倍率），server 一圈一圈排。
    回傳 (done {(agent, round): SeqState}, ubl, calll, agent_end {agent: 秒}, task_rows [(agent, round, seq, tool, problem, t_start, t_end)])。"""
    import heapq
    if queue is not None:   # 共用佇列：每個 agent 的請求清單在領到題目時才長出來
        units, order, starts, _dropped = queue
        units = list(units)
        reqs, tools = {a: [] for a in sorted(starts)}, {}
    agents = sorted(reqs)
    nxt = {a: 0 for a in agents}            # 下一個要送的請求的索引
    arrivals = []                            # (時刻, agent)
    if caps is not None and caps.get("timed") is None and caps.get("call") is None and caps.get("scope", "call") == "call":
        caps = None   # 兩個上限都關＝沒有上限，走一般的倍率表模型（MultTableModel；--mult-scope timed 要分段，仍用 CappedMultTableModel）
    if caps is not None:   # 計時段上限、整個呼叫上限；只支援倍率表模型
        if tool_model is not None:
            sys.exit("the time limits (--cap-timed, --cap-call) work with the multiplier-table tool model only, not with --tool-model cgroup")
        model = CappedMultTableModel(task_mode, cores, mult, mult_cores, states, caps)
    else:
        model = (tool_model or MultTableModel)(task_mode, cores, mult, mult_cores, states)
    if infer_slow != 1.0:   # 推論拖慢工具：只支援倍率表模型；任務用實測時長時不套（實測值裡已經有了）
        if tool_model is not None:
            sys.exit("the inference slowdown (--infer-slow) works with the multiplier-table tool model only, not with --tool-model cgroup")
        model.infer_slow = infer_slow
    if infer_tab is not None:   # 依工具類別與同時份數查的小表（--infer-slow-table）；和固定倍數不同時用
        if tool_model is not None or infer_slow != 1.0:
            sys.exit("the inference slowdown table (--infer-slow-table) works with the multiplier-table tool model only, and not together with --infer-slow")
        model.infer_tab = infer_tab
        if infer_tab.seg is not None and not (isinstance(model, CappedMultTableModel) and model.scope == "segments"):
            sys.exit("--infer-slow-segments applies to the four-segment multiplier only (--mult-scope segments, the default of tables with the four-segment columns)")
    infer_active = infer_slow != 1.0 or infer_tab is not None

    def set_infer(on):   # 「有推論在跑」＝server 手上有任何請求在讀入或生成；兩步之間的小空檔算有，server 全空才算沒有
        if infer_active:
            model.infer_on = on
    active, done = {}, {}
    slots = SlotTable()
    ubl, calll, task_rows = [], [], []
    agent_end = {}
    EPS = TASK_EPS

    def start_task(a, rd, seq_i, t):
        lst = tools.get((a, rd), [])
        if seq_i >= len(lst):
            return False
        tk = lst[seq_i]
        tr = TaskRun()
        tr.agent, tr.round, tr.seq, tr.tool, tr.problem = a, rd, seq_i, tk["tool"], reqs[a][rd_index[(a, rd)]]["problem"]
        tr.t_start = t
        model.start(tr, tk)
        return True

    rd_index = {(a, r["round"]): i for a in agents for i, r in enumerate(reqs[a])}

    def take(a):
        """佇列的下一題交給 agent a；沒有題目了回傳 False。"""
        if queue is None or not units:
            return False
        _problem, _orig_agent, lst = units.pop(0)
        for req, tl in lst:
            rd = len(reqs[a])
            reqs[a].append(dict(req, agent=a, round=rd, orig=(req["agent"], req["round"])))
            rd_index[(a, rd)] = rd
            tools[(a, rd)] = tl
        return True

    def after_task_or_request(a, rd, seq_done, t):
        """agent a 的第 rd 輪：seq_done 是剛做完的工具序號（請求剛做完時為 -1）。"""
        if start_task(a, rd, seq_done + 1, t):
            return
        i = rd_index[(a, rd)] + 1
        if i < len(reqs[a]) or take(a):
            heapq.heappush(arrivals, (t + client_gap + req_latency, a))   # 送出時刻 ＋ 送出延遲 ＝ 進 server 佇列的時刻
        else:
            agent_end[a] = t

    def advance(ta, tb):
        t = ta
        spins = 0
        while len(model):
            tf = model.next_event(t)
            if tf > tb + EPS:
                model.advance(t, tb)
                return
            model.advance(t, tf)
            for tr in model.finished():
                task_rows.append((tr.agent, tr.round, tr.seq, tr.tool, tr.problem, tr.t_start, tf))
                after_task_or_request(tr.agent, tr.round, tr.seq, tf)
            spins = spins + 1 if tf <= t else 0
            if spins > 100000:
                sys.exit("closed loop: the tool model does not move forward at t=%.6f" % t)
            t = tf

    # 起點：每個 agent 的第一個請求在錄下的時刻送出
    if queue is not None:
        for a in order:
            take(a)
        for a in agents:
            if not reqs[a]:
                agent_end[a] = starts[a]
    for a in agents:
        if queue is None:
            heapq.heappush(arrivals, (reqs[a][0]["t_sent"] + req_latency, a))
        elif reqs[a]:
            heapq.heappush(arrivals, (starts[a] + req_latency, a))
    T = min(t for t, _ in arrivals)
    guard = 0
    while arrivals or active or len(model):
        guard += 1
        if guard > 5_000_000:
            sys.exit("closed loop: too many iterations")
        # 收進已到的請求（算的時候送到的，在圈與圈的邊界才收）
        while arrivals and arrivals[0][0] <= T + 1e-12:
            ta, a = heapq.heappop(arrivals)
            r = dict(reqs[a][nxt[a]])
            r["arrival"] = ta                 # 進 server 佇列的時刻
            r["sent"] = ta - req_latency      # agent 送出的時刻（prefill 從這裡算，同 REC 的 t_sent）
            nxt[a] += 1
            active[a] = SeqState(r)
            active[a].slot = slots.take(r.get("slot"))
        if not active:
            set_infer(False)
            cand = []
            if arrivals:
                cand.append(arrivals[0][0])
            if len(model):
                cand.append(model.next_event(T))
            if not cand:
                break
            tn = min(cand)
            advance(T, tn)
            T = tn
            continue
        ubs_c, took, dec = server_call(active, table, n_batch, n_ubatch)
        t_start = T
        for nseq, n, k_out, ms in ubs_c:
            ubl.append((T, T + ms / 1e3, ubatch_kind(nseq, n, k_out), nseq, n, k_out))
            T += ms / 1e3
        calll.append((t_start, T, len(dec), len(took), len(ubs_c)))
        set_infer(True)
        advance(t_start, T)
        for a in dec:
            sq = active[a]
            sq.pos += 1
            sq.gen_left -= 1
            sq.n_calls_dec += 1
            if sq.gen_left == 0:
                sq.t_done = T
        for a, k in took.items():
            sq = active[a]
            if sq.took(k):
                sq.phase = "gen"
                sq.t_first = T
                sq.gen_left = sq.req["gen"] - 1
                if sq.gen_left == 0:
                    sq.t_done = T
        for a in sorted(active):
            if active[a].t_done is not None:
                sq = active.pop(a)
                slots.give(sq.slot, T)
                done[(a, sq.req["round"])] = sq
                after_task_or_request(a, sq.req["round"], -1, T)
        if active or arrivals:
            new_pending = any(t <= T and aa not in active for t, aa in arrivals)
            g = gap.gap_s(len(dec), new_pending) if active else 0.0
            if g > 0:
                set_infer(bool(active))
                advance(T, T + g)
                T += g
    model.check()
    if src_use is not None and getattr(model, "src_use", None) is not None:   # 倍率表各來源的格子用掉的工具進度時間
        src_use.update(model.src_use)
    if caps_out is not None and caps is not None:   # 模擬裡碰到上限的呼叫
        caps_out["hits"] = model.hit_rows
        caps_out["calls"] = model.n_started
        caps_out["log"] = model.call_log
        caps_out["compile_wall"] = model.compile_wall
    if report is not None and hasattr(model, "use"):   # cgroup 模型：分核與各段的紀錄（write_tool_use）
        report.update(use=model.use, phases=model.phase_log)
    return done, ubl, calll, agent_end, task_rows


def orig_numbers(ls, cut, lreqs, ltools):
    """原系統每個 agent 的數字（loopsim.orig_measures）。cut＝硬上限砍掉的題：有的話統計只算做完的題，起點仍是整次的第一個請求。
    回傳 (g0, agents, 「全部做完」的起點)。"""
    g0, agents, _ = ls.orig_measures(lreqs, ltools)
    if not cut:
        return g0, agents, min(v["start_s"] for v in agents.values())
    prob = {(x, q.round): q.problem for x, lst in lreqs.items() for q in lst}
    reqs = {x: [q for q in lst if q.problem not in cut] for x, lst in lreqs.items()}
    g0_f, agents, _ = ls.orig_measures({x: v for x, v in reqs.items() if v}, {k: v for k, v in ltools.items() if prob.get(k) not in cut})
    for v in agents.values():
        v["start_s"] += g0_f - g0
        v["end_s"] += g0_f - g0
    return g0, agents, 0.0


def finished_only(cut, done, task_rows, agent_end):
    """模擬結果只留做完的題（砍掉的題照樣模擬、當負載）；agent 結束＝它最後一個做完的題的最後事件。沒有砍掉的題就原樣回傳。"""
    if not cut:
        return done, task_rows, agent_end
    done = {k: v for k, v in done.items() if v.req["problem"] not in cut}
    task_rows = [r for r in task_rows if r[4] not in cut]
    ends = {}
    for x, t in [(k[0], v.t_done) for k, v in done.items()] + [(r[0], r[6]) for r in task_rows]:
        ends[x] = max(ends.get(x, t), t)
    return done, task_rows, ends


def cut_lines(run, cut):
    """有砍掉的題時印在摘要最前面的兩行。"""
    if not cut:
        return []
    out = ["  cut problems (hard limit): %d; simulated as load like any other, left out of every comparison below (the timelines keep them)" % len(cut)]
    c = json.load(open(os.path.join(run, "REC", "meta.json"), encoding="utf-8")).get("cut_summary")
    if c:
        out.append("  their tool CPU-seconds: %.0f of %.0f (%.1f%%); cut while waiting for the model (that request has no record): %d" % (
            c["tool_cpu_s_cut"], c["tool_cpu_s_all"], 100 * c["tool_cpu_s_cut"] / max(c["tool_cpu_s_all"], 1e-9), c["cut_while_waiting_for_the_model"]))
    return out


def infer_check(a, tool_model):
    """--infer-slow（8 核那一列）、--infer-slow-15（15、16 核的推估列）。預設都關；只支援倍率表工具模型，和 --tool-model cgroup 同時給就停下。"""
    f8, f15 = getattr(a, "infer_slow", None), getattr(a, "infer_slow_15", None)
    t8, t15 = getattr(a, "infer_slow_table", None), getattr(a, "infer_slow_table_15", None)
    if f8 is None and f15 is None and t8 is None and t15 is None:
        if getattr(a, "infer_slow_segments", False):
            sys.exit("--infer-slow-segments needs --infer-slow-table (the table with the f_compile, f_startup, f_check columns)")
        return False
    if getattr(a, "infer_slow_segments", False) and t8 is None:
        sys.exit("--infer-slow-segments needs --infer-slow-table (8-core rows)")
    if tool_model is not None:
        sys.exit("--infer-slow / --infer-slow-15 (and the tables --infer-slow-table / --infer-slow-table-15) work with the multiplier-table tool model only, not with --tool-model cgroup")
    for name, f, tname, t in (("--infer-slow", f8, "--infer-slow-table", t8), ("--infer-slow-15", f15, "--infer-slow-table-15", t15)):
        if f is not None and t is not None:
            sys.exit("%s and %s cannot be used together" % (name, tname))
    for name, f in (("--infer-slow", f8), ("--infer-slow-15", f15)):
        if f is not None and not f > 0:
            sys.exit("%s must be positive" % name)
    return True


def infer_factor(a, cores, task_mode):
    """這一列（核數、任務模式）的推論拖慢倍數：任務用實測時長時不套；8 核那列用 --infer-slow，15、16 核那列用 --infer-slow-15；沒給＝1.0（關）。"""
    if task_mode == "original" or cores is None:
        return 1.0
    f = getattr(a, "infer_slow", None) if cores == 8 else getattr(a, "infer_slow_15", None)
    return 1.0 if f is None else float(f)


INFER_SEG_TEXT = (" plus the per-segment factors f_compile, f_startup, f_check of the table on the compile, start-up and check segments (--infer-slow-segments, a comparison option: the default has factor 1 there)")
INFER15_NOTE = " [15-core rows: measured with the tools on CPU 1-15 sharing CPU 1-7 with the server, so an upper bound of what this estimate assumes (inference not on these 15 cores)]"


def infer_table_path(a, cores, task_mode, tables=None):
    """這一列的推論拖慢小表（--infer-slow-table 給 8 核列、--infer-slow-table-15 給 15、16 核列；值 stored＝表目錄的 infer_slow.tsv）；沒給或任務用實測時長回 None。"""
    if task_mode == "original" or cores is None:
        return None
    p = getattr(a, "infer_slow_table", None) if cores == 8 else getattr(a, "infer_slow_table_15", None)
    if p == "stored":
        if not tables:
            sys.exit("--infer-slow-table stored needs a stored table folder (--tables, or --workload and --agents)")
        p = os.path.join(tables, "infer_slow.tsv")
    return p


def infer_table_for(a, cores, task_mode, tables=None):
    p = infer_table_path(a, cores, task_mode, tables)
    return load_infer_table(p, cores, seg=bool(getattr(a, "infer_slow_segments", False))) if p else None


def infer_key(a, cores, task_mode, tables=None):
    """兩列的推論設定是否相同（whatif 的 note 用）：固定倍數，或小表（8 核列與 15 核列用同一個檔的不同核數的列，算不同）。"""
    p = infer_table_path(a, cores, task_mode, tables)
    return (infer_factor(a, cores, task_mode), p, cores if p else None)


def infer_text(a, cores, task_mode, tables=None):
    """這一列的「推論拖慢工具」開或關、倍數：關的列倍數印 1（實際乘的數），原因寫在括號裡。"""
    if task_mode == "original":
        return "off, factor 1 (tasks at measured durations: the measured time already contains it)"
    tp = infer_table_path(a, cores, task_mode, tables)
    if tp:
        return ("on, table %s (rows of %d cores; factor by tool class and number of tools running, linear between table copies; tool progress rate divided by it while the server holds any request, "
                "gaps between steps included)%s%s" % (tp, cores, INFER15_NOTE if cores != 8 else "", INFER_SEG_TEXT if getattr(a, "infer_slow_segments", False) else ""))
    f = infer_factor(a, cores, task_mode)
    given = getattr(a, "infer_slow", None) if cores == 8 else getattr(a, "infer_slow_15", None)
    if given is None:
        if getattr(a, "infer_slow_table", None) is not None or getattr(a, "infer_slow_table_15", None) is not None:   # 另一個核組用了小表時，原因也寫小表的選項
            return "off, factor 1 (neither %s nor %s given)" % (("--infer-slow", "--infer-slow-table") if cores == 8 else ("--infer-slow-15", "--infer-slow-table-15"))
        return "off, factor 1 (%s not given)" % ("--infer-slow" if cores == 8 else "--infer-slow-15")
    return "on, factor %.4g (tool progress rate divided by it while the server holds any request, gaps between steps included)" % f


def cmd_closed(a):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import loopsim as ls
    if getattr(a, "mult_scope", "auto") not in ("auto", "call") and getattr(a, "tool_model", "mult") != "mult":
        sys.exit("--mult-scope works with the multiplier-table tool model only, not with --tool-model cgroup")
    tables = resolve_tables(a)
    run = a.run
    if tables and not a.overlap:
        a.overlap = os.path.join(tables, "overlap.tsv")
    mine = load_requests(run)
    lreqs = ls.load_requests(run)
    ltools = ls.load_tools(run, lreqs)
    task_mode = a.tasks
    cores = None if task_mode == "original" else int(task_mode[4:])
    solo_fill = None
    mult = {}
    tool_model = tool_model_factory(a)
    infer_req = infer_check(a, tool_model)
    slow = infer_factor(a, cores, task_mode)
    solo8_same = solo_same_as_8(a, run, tables)
    s15 = solo15_replay(a, run, tables)   # 只有 15 核另有單獨重放檔時才有值
    if s15:
        check_omp_names(mine, run)
    if tool_model is not None and task_mode != "original":   # 換了工具進度模型：用每次呼叫自帶的量，不用單獨時長欄與倍率表
        if not a.phases_solo:
            sys.exit("--tool-model %s needs --phases-solo (the solo replay of this run on %d cores)" % (a.tool_model, cores))
        attach_phases(ltools, a.phases_solo)
    elif task_mode != "original":
        if cores == 8:
            attach_solo8(ltools, a, tables)
        elif solo8_same:   # 15、16 核用 8 核單獨重放的值
            attach_solo8(ltools, a, tables)
            copy_solo8(ltools)
        elif s15:   # 15 核用另一趟 15 核單獨重放的值；沒有 16 核那一列
            if cores == 16:
                sys.exit("this workload has no 16-core row (the 15-core solo replay and the multiplier table cover 8 and 15 cores only)")
            attach_solo15(ltools, s15)
        elif a.solo_from:   # 存好的表目錄與重放過的資料，solo 欄已經填好，不用補
            solo_fill = ls.fill_solo(ltools, lreqs, run, a.solo_from, cores)
        mult = load_mult(a.overlap)
        if s15 and getattr(mult, "src", None) is None:
            sys.exit("%s: this workload needs an overlap table with a source column (written by omp8_tables.py); this one has none" % a.overlap)
    states = resolve_states(a, tables) if task_mode != "original" and tool_model is None else None
    tab, gap, meas = load_model(a, tables, run)
    reqs = defaultdict(list)
    for r in sorted(mine, key=lambda x: (x["agent"], x["round"])):
        reqs[r["agent"]].append(r)
    report = {}
    use_a = {}
    if tool_model is None:
        resolve_scope(a, [mult])
    caps = cap_settings(a, run, s15 is not None) if task_mode != "original" and tool_model is None else None   # 有 15 核單獨重放檔時預設開，其他預設關
    itab = infer_table_for(a, cores, task_mode, tables)
    if getattr(a, "infer_slow_segments", False) and itab is None:   # --infer-slow-segments only applies to a row that uses the 8-core table (--tasks solo8); otherwise the option would have no effect
        sys.exit("--infer-slow-segments needs the row that uses the inference slowdown table: --tasks solo8 with --infer-slow-table (8 cores); with --tasks %s the table is not used" % a.tasks)
    check_infer_classes(itab, ltools)
    caps_a = {}
    done, ubl, calll, agent_end, task_rows = run_closed(dict(reqs), ltools, tab, gap, mult, cores, task_mode, a.client_gap, req_latency=a.req_latency_ms / 1e3, mult_cores=a.mult_cores, states=states, tool_model=tool_model, report=report, infer_slow=slow, src_use=use_a, infer_tab=itab, caps=caps, caps_out=caps_a)
    cut = {r["problem"] for r in mine if r["cut"]}
    orig_caps = orig_cap_counts(run, {(r["agent"], r["round"]): r["problem"] for r in mine}, cut) if caps is not None else None
    g0, o_agents, o_start = orig_numbers(ls, cut, lreqs, ltools)
    rdone, rrows, rend = finished_only(cut, done, task_rows, agent_end)   # 下面的比較用這三個；時間軸檔用全部
    rlreqs = {x: [q for q in lst if q.problem not in cut] for x, lst in lreqs.items()}
    lines = []

    def say(msg):
        lines.append(msg)
        print(msg)

    start0 = min(reqs[x][0]["t_sent"] for x in reqs)
    sim_end = {x: rend[x] - g0 for x in rend}
    o_make = max(v["end_s"] for v in o_agents.values()) - o_start
    s_make = max(sim_end.values()) - (start0 - g0)
    say("closed loop (next request after the previous one and its tools), tasks %s%s, table window %s (%s), context split '%s', gap model %s, client gap %.3f s, request latency %.1f ms" % (
        task_mode, (", multiplier table for %d cores" % a.mult_cores) if a.mult_cores else "", a.table_window, a.stat, a.ctx, a.gap, a.client_gap, a.req_latency_ms))
    if infer_req:
        say("  inference slows tools: %s" % infer_text(a, cores, task_mode, tables))
    for x in user_break_lines(mine):
        say(x)
    if states is not None:
        say("  task multiplier: by concurrent-tool state (Verilator and g++ counts; Yosys by total running count)")
    if getattr(mult, "src", None) is not None and task_mode != "original" and tool_model is None:
        if fourth_table(mult):   # 說法加 pooled，再印每一類各有幾格是自己量的、幾格是 pooled
            say(FOURTH_MULT_TEXT)
            for x in class_cell_lines(mult):
                say(x)
        else:
            say("  task multiplier: by the total number of tools running, one column per tool class; table cells are measured, interpolated between measured copies, or taken from 8 cores (source column of overlap.tsv)")
    if solo8_same and cores in (15, 16) and tool_model is None:
        say(SOLO_SAME8_TEXT)
    if s15 and cores == 15 and tool_model is None:
        say(SOLO15_TEXT)
    if caps is not None and (caps["timed"] is not None or caps["call"] is not None):
        say(CAP_NOTE)
    elif s15 and task_mode != "original":
        say("  time limits in the simulation: off (--cap-timed off, --cap-call off)")
    if caps is not None and caps.get("scope") in ("timed", "startup", "segments"):
        say(MULT_SCOPE_NOTE if caps["scope"] == "timed" else (MULT_SCOPE_SEGMENTS_NOTE if caps["scope"] == "segments" else MULT_SCOPE_STARTUP_NOTE % ("multiplier 1" if caps.get("outside", "one") == "one" else "the timed-section multiplier")))
        if getattr(a, "infer_slow_segments", False):   # --infer-slow-segments（對照）：上一行說推論拖慢只乘計時段，這個選項多乘三段
            say(INFER_SEG_NOTE)
    if itab is not None and infer_range_note(itab, len(reqs)):
        say(infer_range_note(itab, len(reqs)))
    for x in cut_lines(run, cut):
        say(x)
    if tool_model is not None and task_mode != "original":
        say("  tool progress model: %s (%s); solo times and multiplier tables are not used for tool progress" % (a.tool_model, a.tool_model_file))
    if solo_fill:
        say("  solo times: %d calls, %d from the same call of %s, %d median fallback" % (solo_fill["calls"], solo_fill["same_call"], solo_fill["from"], solo_fill["median_fallback"]))
    say("  all problems done (last agent end - first start): original %.1f s, simulated %.1f s (%+.2f%%)" % (o_make, s_make, 100 * (s_make - o_make) / o_make))
    if use_a:
        say("  multiplier cells used (share of tool progress time): %s" % mult_use_text(use_a))
    if caps is not None:
        say("  " + cap_text(caps, caps_a, task_rows, cut, orig_caps))
        ct_ = compile_text(caps, caps_a, task_rows, cut)
        if ct_:
            say("  " + ct_)
    for x in sorted(sim_end):
        oe = o_agents[x]["end_s"]
        say("  agent %d end: original %.1f s, simulated %.1f s (%+.2f%%)" % (x, oe, sim_end[x], 100 * (sim_end[x] - oe) / oe))
    pre_s = {x: 0.0 for x in reqs}
    dec_s = {x: 0.0 for x in reqs}
    tsk_s = {x: 0.0 for x in reqs}
    for (x, rd), sq in rdone.items():
        pre_s[x] += sq.t_first - sq.req["sent"]
        dec_s[x] += sq.t_done - sq.t_first
    for (x, rd, sq_i, tool, prob, ts, te) in rrows:
        tsk_s[x] += te - ts
    tot = lambda d: sum(d.values())
    for name, o_key, sim_d in (("prefill", "prefill_s", pre_s), ("decode", "decode_s", dec_s), ("tasks", "task_s", tsk_s)):
        ov = sum(o_agents[x][o_key] for x in o_agents)
        say("  %-8s agent-seconds: original %8.1f, simulated %8.1f (%+.2f%%)" % (name, ov, tot(sim_d), 100 * (tot(sim_d) - ov) / ov))
    nag = max(4, len(reqs))   # 顯示到幾個 agent 同時（至少 4；8 個 agent 到 8）
    # 同時人數（decode 區間的掃描線），原系統 vs 模擬
    o_lv = decode_levels([(q.t_first, q.t_done) for x in rlreqs for q in rlreqs[x]])
    s_lv = decode_levels([(sq.t_first, sq.t_done) for sq in rdone.values()])
    so, ss = sum(o_lv.values()), sum(s_lv.values())
    say("  decode agent-time share by number of concurrent decoders k: original " + " ".join("k%d=%.1f%%" % (k, 100 * o_lv.get(k, 0) / so) for k in range(1, nag + 1)) +
        " | simulated " + " ".join("k%d=%.1f%%" % (k, 100 * s_lv.get(k, 0) / ss) for k in range(1, nag + 1)))
    # 同時有 m 個 agent 在 prefill（送出 → 第一個 token）的時間占比，原系統 vs 模擬
    o_pf = decode_levels([(q.t_sent, q.t_first) for x in rlreqs for q in rlreqs[x]])
    s_pf = decode_levels([(sq.req["sent"], sq.t_first) for sq in rdone.values()])
    po, ps_ = sum(o_pf.values()), sum(s_pf.values())
    ge2 = lambda lv, tt: 100 * sum(v for k, v in lv.items() if k >= 2) / tt
    say("  agents in prefill at the same time (sent -> first token), share of prefill-open time: original " + " ".join("m%d=%.1f%%" % (k, 100 * o_pf.get(k, 0) / po) for k in range(1, nag + 1)) +
        " (m>=2: %.1f%%) | simulated " % ge2(o_pf, po) + " ".join("m%d=%.1f%%" % (k, 100 * s_pf.get(k, 0) / ps_) for k in range(1, nag + 1)) + " (m>=2: %.1f%%)" % ge2(s_pf, ps_))
    # 逐輪（閉環）：每輪 decode 秒，模擬 vs 實測
    rows = []
    for r in mine:
        sq = rdone.get((r["agent"], r["round"]))
        if sq is None:
            continue
        rows.append((r["t_done"] - r["t_first"], sq.t_done - sq.t_first, r["t_first"] - r["t_sent"], sq.t_first - sq.req["sent"]))
    pc = sorted(100 * (s_ - m_) / m_ for m_, s_, _, _ in rows if m_ > 0)
    say("  per round decode seconds (closed loop): measured %.1f s, simulated %.1f s (%+.2f%%); per round %% error median %+.1f, p10 %+.1f, p90 %+.1f, mean abs %.1f%%" % (
        sum(m for m, *_ in rows), sum(s_ for _, s_, *_ in rows), 100 * (sum(s_ for _, s_, *_ in rows) - sum(m for m, *_ in rows)) / sum(m for m, *_ in rows),
        st.median(pc), pc[int(len(pc) * .1)], pc[min(len(pc) - 1, int(len(pc) * .9))], st.mean(abs(x) for x in pc)))
    step_layer_report(say, meas, ubl, calll)
    os.makedirs(a.out, exist_ok=True)
    queue = queue_units(run, mine, ltools)
    if queue is not None:   # (b) 模擬器自己照佇列領題（上面是 (a)：照錄下的每個 agent 的題目順序）
        qreport = {}
        use_q = {}
        caps_q = {}
        qdone, _u, _c, qend, qtasks = run_closed({}, ltools, tab, gap, mult, cores, task_mode, a.client_gap, req_latency=a.req_latency_ms / 1e3, mult_cores=a.mult_cores, states=states, queue=queue, tool_model=tool_model, report=qreport, infer_slow=slow, src_use=use_q, infer_tab=itab, caps=caps, caps_out=caps_q)
        n = closed_numbers(*finished_only(cut, qdone, qtasks, qend), dict(reqs), g0)
        measured_agent = {p: ag for p, ag, _l in queue[0] if p not in cut}
        sim_agent = {sq.req["problem"]: x for (x, _rd), sq in qdone.items() if sq.req["problem"] not in cut}
        same = sum(1 for p, ag in measured_agent.items() if sim_agent.get(p) == ag)
        say("shared queue (b): the simulator takes problems from the queue itself (first take of each agent as recorded)")
        say("  all problems done: original %.1f s, simulated %.1f s (%+.2f%%); agent ends: %s" % (
            o_make, n["make"], 100 * (n["make"] - o_make) / o_make,
            " ".join("%d:%+.2f%%" % (x, 100 * (n["ends"][x] - o_agents[x]["end_s"]) / o_agents[x]["end_s"]) for x in sorted(n["ends"]) if x in o_agents)))
        for name, o_key, v in (("prefill", "prefill_s", n["pre"]), ("decode", "decode_s", n["dec"]), ("tasks", "task_s", n["tsk"])):
            ov = sum(o_agents[x][o_key] for x in o_agents)
            say("  %-8s agent-seconds: original %8.1f, simulated %8.1f (%+.2f%%)" % (name, ov, v, 100 * (v - ov) / ov))
        if use_q:
            say("  multiplier cells used (share of tool progress time): %s" % mult_use_text(use_q))
        if caps is not None:
            say("  " + cap_text(caps, caps_q, qtasks, cut, orig_caps))
            ct_ = compile_text(caps, caps_q, qtasks, cut)
            if ct_:
                say("  " + ct_)
        say("  agent-problem assignment same as measured: %d of %d problems (%.1f%%); takes without records: %d" % (
            same, len(measured_agent), 100 * same / len(measured_agent), queue[3]))
        write_timeline(os.path.join(a.out, "timeline_queue.tsv"), qdone, qtasks, g0)
        write_tool_use(a.out, "_queue", qreport, g0, qdone, qtasks)
    # timeline（欄位同 loopsim 的 timeline.tsv，供畫圖用）
    with open(os.path.join(a.out, "timeline.tsv"), "w", encoding="utf-8") as f:
        f.write("agent\tround\tseq\tproblem\tkind\ttool\tt_start\tt_end\tdur_s\n")
        rowsT = []
        for (x, rd), sq in done.items():
            rowsT.append((x, rd, 0, sq.req["problem"], "prefill", "", sq.req["sent"] - g0, sq.t_first - g0))
            rowsT.append((x, rd, 0, sq.req["problem"], "decode", "", sq.t_first - g0, sq.t_done - g0))
        for (x, rd, sq_i, tool, prob, ts, te) in task_rows:
            rowsT.append((x, rd, sq_i, prob, "task", tool, ts - g0, te - g0))
        for r in sorted(rowsT, key=lambda r: (r[0], r[6], r[1], r[2])):
            f.write("%d\t%d\t%d\t%s\t%s\t%s\t%.6f\t%.6f\t%.6f\n" % (r + (r[7] - r[6],)))
    write_tool_use(a.out, "", report, g0, done, task_rows)
    with open(os.path.join(a.out, "closed_summary.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def closed_numbers(done, task_rows, agent_end, reqs, g0):
    start0 = min(reqs[x][0]["t_sent"] for x in reqs)
    ends = {x: agent_end[x] - g0 for x in agent_end}
    return {"make": max(ends.values()) - (start0 - g0), "ends": ends,
            "pre": sum(sq.t_first - sq.req["sent"] for sq in done.values()),
            "dec": sum(sq.t_done - sq.t_first for sq in done.values()),
            "tsk": sum(r[-1] - r[-2] for r in task_rows)}


def write_tool_use(out, suffix, report, g0, done, task_rows):
    """cgroup 模型的兩個報表，時間零點同 timeline：
    core_use<suffix>.tsv：分核不變的一段一列（t_start、t_end、cores_used、n_build、n_ctest＝在重建／在測試的容器數），
    從 0 接到最後一件事結束，沒有工具在跑的段是 0。cores_used 含容器啟停等短段用的 CPU。
    task_phases<suffix>.tsv：每次呼叫各段（rebuild／ctest／serial）的起迄與 CPU·秒。"""
    if not report:
        return
    used = sum(c * (b - a) for a, b, c, _, _ in report["use"])
    spent = sum(r[-1] for r in report["phases"])
    if abs(used - spent) > 1e-6 * max(spent, 1.0):
        sys.exit("core_use: cores x time %.6f differs from the CPU-seconds of the phases %.6f" % (used, spent))
    end = max([sq.t_done for sq in done.values()] + [r[6] for r in task_rows] + [r[1] for r in report["use"]]) - g0
    rows, at = [], 0.0

    def add(a, b, value):
        if rows and abs(rows[-1][1] - a) < 1e-12 and rows[-1][3:] == value[1:] and abs(rows[-1][2] - value[0]) < 1e-9:
            rows[-1][1] = b
        else:
            rows.append([a, b] + list(value))

    for a, b, c, nb, nt in report["use"]:
        a, b = a - g0, b - g0
        if a - at > 1e-9:
            add(at, a, (0.0, 0, 0))
        add(a, b, (c, nb, nt))
        at = b
    if end - at > 1e-9:
        add(at, end, (0.0, 0, 0))
    with open(os.path.join(out, "core_use%s.tsv" % suffix), "w", encoding="utf-8") as f:
        f.write("t_start\tt_end\tcores_used\tn_build\tn_ctest\n")
        for r in rows:
            f.write("%.6f\t%.6f\t%.6f\t%d\t%d\n" % tuple(r))
    with open(os.path.join(out, "task_phases%s.tsv" % suffix), "w", encoding="utf-8") as f:
        f.write("agent\tround\tseq\tidx\tkind\tt_start\tt_end\tcpu_s\n")
        for r in sorted(report["phases"], key=lambda r: (r[0], r[5], r[1], r[2])):
            f.write("%d\t%d\t%d\t%s\t%s\t%.6f\t%.6f\t%.6f\n" % (r[:5] + (r[5] - g0, r[6] - g0, r[7])))


def write_timeline(path, done, task_rows, g0):
    rowsT = []
    for (x, rd), sq in done.items():
        rowsT.append((x, rd, 0, sq.req["problem"], "prefill", "", sq.req["sent"] - g0, sq.t_first - g0))
        rowsT.append((x, rd, 0, sq.req["problem"], "decode", "", sq.t_first - g0, sq.t_done - g0))
    for (x, rd, sq_i, tool, prob, ts, te) in task_rows:
        rowsT.append((x, rd, sq_i, prob, "task", tool, ts - g0, te - g0))
    with open(path, "w", encoding="utf-8") as f:
        f.write("agent\tround\tseq\tproblem\tkind\ttool\tt_start\tt_end\tdur_s\n")
        for r in sorted(rowsT, key=lambda r: (r[0], r[6], r[1], r[2])):
            f.write("%d\t%d\t%d\t%s\t%s\t%s\t%.6f\t%.6f\t%.6f\n" % (r + (r[7] - r[6],)))


def write_calls(path, task_rows, log, g0):
    """每個工具呼叫一列：模擬牆鐘秒（從 g0 起算）的開始、計時段開始／結束、結束，是否被計時段上限截斷、是否被整個呼叫上限殺掉。沒有計時段（編譯失敗、答案檢查沒過）的兩欄留空。只輸出，不影響計算。"""
    with open(path, "w", encoding="utf-8") as f:
        f.write("agent\tround\tseq\tproblem\ttool\tt_start\ttimed_start\ttimed_end\tt_end\ttimed_cut\tcall_killed\n")
        for (x, rd, sq_i, tool, prob, ts, te) in sorted(task_rows, key=lambda r: (r[0], r[5], r[1], r[2])):
            ent = log.get((x, rd, sq_i))
            t_a, t_b, cut, killed = ent if ent is not None else (None, None, False, False)
            f.write("%d\t%d\t%d\t%s\t%s\t%.6f\t%s\t%s\t%.6f\t%d\t%d\n" % (x, rd, sq_i, prob, tool, ts - g0, "" if t_a is None else "%.6f" % (t_a - g0), "" if t_b is None else "%.6f" % (t_b - g0), te - g0, int(cut), int(killed)))


def load_part8_file(path):
    """omp8mem-loop、omp8comp-loop：8 核、條數合計 8 條的對照倍率表的結構檢查（不需要 run）：有 source 與 threads 欄、只有 8 核列、threads 欄是 part(8, 份數)。"""
    if not os.path.isfile(path):
        sys.exit("control table (8 cores, 8 threads in total) not found: %s" % path)
    m = load_mult(path)
    if getattr(m, "src", None) is None or not m.threads:
        sys.exit("%s: the control table needs the source and threads columns written by omp8_tables.py --cores 8 --config8 part" % path)
    bad = sorted("%s at %d cores" % k for k, t in m.threads.items() if k[1] != 8 or not isinstance(t, tuple) or t[1] != 8)
    if bad:
        sys.exit("%s: the control table must hold 8-core rows with part(8, copies) thread counts only (found: %s)" % (path, ", ".join(bad)))
    return m


def load_sleep15_file(path):
    """E15s 的倍率表（15 核共用、每工具固定 15 條、睡眠等待；分母是預設等待的 15 核單獨每輪時間）的結構檢查：有 source 與 threads 欄、
    只有 15 核列、threads 都是整數 15、每一類的 k＝1 那一格是量到的（measured 或 pooled），不是定義的 1。"""
    if not os.path.isfile(path):
        sys.exit("sleep-wait table (15 cores shared, 15 threads per tool) not found: %s" % path)
    m = load_mult(path, True)   # 只有這張表的 k＝1 可以是量到的、不是 1
    if getattr(m, "src", None) is None or not m.threads:
        sys.exit("%s: the sleep-wait table needs the source and threads columns written by omp8_tables.py --cores 15 --config15 shared --k1 measured" % path)
    bad = sorted("%s at %d cores (%s)" % (k + (("%d threads" % t) if isinstance(t, int) else ("%d threads in total shared out, part(%d, copies)" % (t[1], t[1])),)) for k, t in m.threads.items() if k[1] != 15 or t != 15)
    if bad or any(c != 15 for (_t, c) in m):
        sys.exit("%s: the sleep-wait table must hold 15-core rows with 15 threads per copy only (found: %s)" % (path, ", ".join(bad) or "other core sets"))
    if getattr(m, "seg_src", None):   # 四段的表：每一段的 k＝1 格也要是量到的（measured 或 pooled），不是定義的 1
        oneseg = sorted({k[0] for k, srcs in m.seg_src.items() if k[2] == 1 and any(s not in ("measured", "pooled") for s in srcs)})
        if oneseg:
            sys.exit("%s: the copies=1 segment cells of %s are not measured: every segment of the sleep-wait table has a measured one-copy multiplier (omp8_tables.py overlap --segments ... --k1 measured)" % (path, ", ".join(oneseg)))
    one = sorted(k[0] for k, src in m.src.items() if k[2] == 1 and src not in ("measured", "pooled"))
    if one:
        sys.exit("%s: the copies=1 cell of %s is not measured: the denominator of this table is the default-wait 15-thread solo time, so one copy with sleep wait has its own measured multiplier (omp8_tables.py overlap --k1 measured)" % (path, ", ".join(one)))
    return m


def load_sleep15(a, tables, ltools, fourth=True):
    """E15s 的表（--overlap-sleep15，或表目錄的 overlap_sleep15.tsv）→ 倍率表；沒有就 None（沒有 E15s 這一列）。規則同 load_part8（run 不屬於 omp8mem-loop／omp8comp-loop 這一族：表目錄來的不用，明給的停下）；另要涵蓋這個 run 的每一類工具。"""
    given = getattr(a, "overlap_sleep15", None)
    path = given or (os.path.join(tables, "overlap_sleep15.tsv") if tables and os.path.isfile(os.path.join(tables, "overlap_sleep15.tsv")) else None)
    if not path:
        return None
    if not fourth:
        if given:
            sys.exit("--overlap-sleep15 is for the memory-type and compute-type workloads (omp8mem-loop, omp8comp-loop: tables with tools_solo15.tsv); this run is not one")
        return None
    m = load_sleep15_file(path)
    miss = sorted({t["tool"] for lst in ltools.values() for t in lst} - {k[0] for k in m})
    if miss:
        sys.exit("%s: no rows for tool class %s at 15 cores" % (path, ", ".join(miss)))
    return m


def load_part8(a, tables, ltools, fourth=True):
    """對照表（--overlap-part8，或表目錄的 overlap_part8.tsv）→ 倍率表；沒有就 None。結構檢查見 load_part8_file；另要涵蓋這個 run 的每一類工具，不然在跑之前停下。
    run 不屬於 omp8mem-loop／omp8comp-loop 這一族（fourth＝False）：表是從表目錄來的就不用（沒有 Bp 列），用 --overlap-part8 明給就停下說明。"""
    given = getattr(a, "overlap_part8", None)
    path = given or (os.path.join(tables, "overlap_part8.tsv") if tables and os.path.isfile(os.path.join(tables, "overlap_part8.tsv")) else None)
    if not path:
        return None
    if not fourth:
        if given:
            sys.exit("--overlap-part8 is for the memory-type and compute-type workloads (omp8mem-loop, omp8comp-loop: tables with tools_solo15.tsv); this run is not one")
        return None
    m = load_part8_file(path)
    miss = sorted({t["tool"] for lst in ltools.values() for t in lst} - {k[0] for k in m})
    if miss:
        sys.exit("%s: no rows for tool class %s at 8 cores" % (path, ", ".join(miss)))
    return m


def cmd_whatif(a):
    """外接裝置接手 decode、CPU 只做 decode 以外的工作時的整體加速推估。
    拿原系統錄下的時間軸（請求、工具），server 一步一步排；decode 步換成外部給的值（--decode-table；沒給就維持原表），任務換成 CPU 全速的單獨時長 × 同時份數倍率。
    讀入步、兩步之間、新請求處理都照原系統（整次 run 建表）。不編外部值。
    repo-loop（--tool-model cgroup）：任務時間由工具模型用每次呼叫的單獨量算（驗證列用 phases_solo8、推估列用 phases_solo15），沒有倍率表，也沒有 16 核那一列（沒量）。"""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import loopsim as ls
    if getattr(a, "mult_scope", "auto") not in ("auto", "call") and getattr(a, "tool_model", "mult") != "mult":
        sys.exit("--mult-scope works with the multiplier-table tool model only, not with --tool-model cgroup")
    tables = resolve_tables(a)
    run = a.run
    if tables and not a.overlap:
        a.overlap = os.path.join(tables, "overlap.tsv")
    mine = load_requests(run)
    lreqs = ls.load_requests(run)
    ltools = ls.load_tools(run, lreqs)
    tool_model = tool_model_factory(a)
    infer_req = infer_check(a, tool_model)
    repo = tool_model is not None
    solo8_same = solo_same_as_8(a, run, tables) and not repo
    s15 = None if repo else solo15_replay(a, run, tables)   # omp8-loop 類 workload
    if s15:
        check_omp_names(mine, run)
    if repo:
        phases = {c: getattr(a, "phases_solo%d" % c) or (os.path.join(tables, "REC", "phases_solo%d.tsv" % c) if tables else None) for c in (8, 15)}
        for c, path in phases.items():
            if not path or not os.path.isfile(path):
                sys.exit("--tool-model %s needs --phases-solo%d (the solo replay of this run on %d cores)" % (a.tool_model, c, c))
        mult, states = {}, None
    else:
        if a.solo_from:
            for c in (15, 16):
                ls.fill_solo(ltools, lreqs, run, a.solo_from, c)
        attach_solo8(ltools, a, tables)
        if solo8_same:   # 15、16 核用 8 核單獨重放的值
            copy_solo8(ltools)
        elif s15:   # 15 核用 15 核單獨重放的值
            attach_solo15(ltools, s15)
        mult = load_mult(a.overlap)
        states = resolve_states(a, tables)
    tab, gap, _meas = load_model(a, tables, run)
    ext = load_ext_decode(a.decode_table) if a.decode_table else None
    tab_est = ExtDecodeTable(tab, ext) if ext else tab
    reqs = defaultdict(list)
    for r in sorted(mine, key=lambda x: (x["agent"], x["round"])):
        reqs[r["agent"]].append(r)
    reqs = dict(reqs)
    cut = {r["problem"] for r in mine if r["cut"]}
    g0, o_agents, o_start = orig_numbers(ls, cut, lreqs, ltools)
    dec_label = ("外部 decode 表 %s" % a.decode_table) if ext else "原系統的 decode 表（沒有外部值；只看任務換成 CPU 全速的單獨影響）"
    scen = [("A", "原系統自己代回（decode 原表；任務＝實測時長）", tab, "original", None),
            ("B", "原系統自己代回（decode 原表；任務＝8 核單獨時長 × 8 核倍率；驗證用的設定）", tab, "solo8", 8),
            ("E15", "推估（decode：%s；任務＝15 核單獨時長 × 15 核倍率）" % dec_label, tab_est, "solo15", 15),
            ("E16", "並列：推估（decode：%s；任務＝16 核單獨時長 × 16 核倍率）" % dec_label, tab_est, "solo16", 16)]
    if ext:
        scen.insert(2, ("O15", "decode 維持原表；任務＝15 核單獨時長 × 15 核倍率（拆開兩個影響用）", tab, "solo15", 15))
    no16 = not repo and getattr(mult, "src", None) is not None and not any(c == 16 for (_t, c) in mult)   # 倍率表有 source 欄的 workload 只有 8、15 核，沒有 16 核那一列；沒有 source 欄的表缺 16 核列會報錯
    if s15 and getattr(mult, "src", None) is None:
        sys.exit("%s: the omp8-loop type workloads need an overlap table with a source column (written by omp8_tables.py); this one has none" % (a.overlap or tables))
    if s15 and not no16:
        sys.exit("the overlap table has 16-core rows, but the omp8-loop type workloads have no 16-core solo time: the table must have 8 and 15 cores only")
    if no16:
        scen = [x for x in scen if x[0] != "E16"]
    if repo:   # repo-loop：任務欄的說法換掉；沒有 16 核的單獨量，不列 E16
        words = (("任務＝8 核單獨時長 × 8 核倍率", "任務＝8 核單獨量＋%s 工具模型" % a.tool_model), ("任務＝15 核單獨時長 × 15 核倍率", "任務＝15 核單獨量＋%s 工具模型" % a.tool_model))
        def reword(label):
            for old, new in words:
                label = label.replace(old, new)
            return label
        scen = [(k, reword(label), t, m, c) for k, label, t, m, c in scen if k != "E16"]
    queue = queue_units(run, mine, ltools)
    if queue is not None:   # 共用佇列的 run：推估時 agent 空了就領下一題；B 另加一列佇列版
        scen.insert(2, ("Bq", "原系統自己代回（同 B，但模擬器自己照佇列領題）", tab, "solo8", 8))
    mult_s15 = None if repo else load_sleep15(a, tables, ltools, bool(s15))   # omp8mem-loop、omp8comp-loop：E15s 列（15 核共用、每工具 15 條、睡眠等待）
    if mult_s15 is not None:
        scen.insert([x[0] for x in scen].index("E15") + 1, ("E15s", "推估（decode：%s；任務＝15 核單獨時長 × 「15 核共用、每工具固定 15 條、睡眠等待」表；不看啟動當下的份數）" % dec_label, tab_est, "solo15", 15))
    mult_p8 = None if repo else load_part8(a, tables, ltools, bool(s15))   # omp8mem-loop、omp8comp-loop：對照列 Bp
    p8_skipped = False
    if mult_p8 is not None and queue is None:
        if getattr(a, "overlap_part8", None):
            sys.exit("the 8-core control table (row Bp, only the configuration changed) needs a run whose problems are taken from a shared queue")
        mult_p8, p8_skipped = None, True   # 表目錄裡有、但這個 run 沒有共用佇列：不跑 Bp，輸出裡寫一行
    if mult_p8 is not None:
        scen.insert([x[0] for x in scen].index("Bq") + 1, ("Bp", "8 核對照：同 Bq，但任務＝8 核單獨時長 × 8 核「條數合計 8 條」表（只換配置，核數不變；decode 原表）", tab, "solo8", 8))
    if not repo:
        resolve_scope(a, [mult, mult_p8, mult_s15])   # 四段欄（omp8mem-loop、omp8comp-loop）有就用四段，沒有就整段乘；用到的表要一致
    caps = cap_settings(a, run, s15 is not None) if not repo else None   # omp8-loop 類 workload 預設開，其他預設關
    orig_caps = orig_cap_counts(run, {(r["agent"], r["round"]): r["problem"] for r in mine}, cut) if caps is not None else None
    itabs = {}   # 推論拖慢小表一次讀好、先查（缺的類別、缺的核組在跑之前就停）
    for _k, _l, _t, mode, cores in scen:
        if (cores, mode) not in itabs:
            itabs[(cores, mode)] = infer_table_for(a, cores, mode, tables)
            check_infer_classes(itabs[(cores, mode)], ltools)
    os.makedirs(a.out, exist_ok=True)
    res = {}
    for key, label, table, mode, cores in scen:
        q = queue if queue is not None and key not in ("A", "B") else None
        if repo and mode != "original":
            attach_phases(ltools, phases[cores])
        report = {}
        use = {}
        row_caps = caps if mode != "original" else None
        caps_r = {}
        done, ubl, calll, agent_end, task_rows = run_closed(reqs, ltools, table, gap, mult_p8 if key == "Bp" else (mult_s15 if key == "E15s" else mult), cores, mode, 0.0, mult_cores=cores, states=states if mode != "original" else None, queue=q, tool_model=tool_model, report=report, infer_slow=infer_factor(a, cores, mode), src_use=use, infer_tab=itabs[(cores, mode)], caps=row_caps, caps_out=caps_r)
        res[key] = closed_numbers(*finished_only(cut, done, task_rows, agent_end), reqs, g0)
        res[key]["use"] = use
        res[key]["caps_text"] = cap_text(row_caps, caps_r, task_rows, cut, orig_caps) if row_caps is not None else None
        res[key]["compile_text"] = compile_text(row_caps, caps_r, task_rows, cut) if row_caps is not None else None
        res[key]["label"] = label
        write_timeline(os.path.join(a.out, "timeline_%s.tsv" % key), done, task_rows, g0)
        if caps_r.get("log") is not None:   # 兩個上限開的列（omp8-loop 類）才有：每個工具呼叫的計時段時刻與上限旗標
            write_calls(os.path.join(a.out, "calls_%s.tsv" % key), task_rows, caps_r["log"], g0)
        write_tool_use(a.out, "_%s" % key, report, g0, done, task_rows)
    o_make = max(v["end_s"] for v in o_agents.values()) - o_start
    meas = {"make": o_make, "ends": {x: v["end_s"] for x, v in o_agents.items()}, "label": "原系統實測",
            "pre": sum(v["prefill_s"] for v in o_agents.values()), "dec": sum(v["decode_s"] for v in o_agents.values()),
            "tsk": sum(v["task_s"] for v in o_agents.values())}
    lines = []

    def say(m):
        lines.append(m)
        print(m)

    say("what-if: decode taken over by an external device, CPU only does the rest (%s; whole-run tables, context split '%s', gap model %s)" % ("/".join(os.path.abspath(tables).split(os.sep)[-2:]) if tables else os.path.basename(run.rstrip("/")), a.ctx, a.gap))
    say("  decode: %s" % dec_label)
    say("  readings, between-step gaps and new-request handling: as measured in the original system; no number is made up")
    if tab.p_jump != P_JUMP:
        say("  offload threshold of this table: %d (default %d): an external decode table replaces decode only in steps with fewer than %d tokens in total" % (tab.p_jump, P_JUMP, tab.p_jump))
    if solo8_same:
        say(SOLO_SAME8_TEXT)
    elif s15:
        say(SOLO15_TEXT)
        if not infer_req:
            say(INFER_OFF_NOTE)
            if getattr(a, "decode_benefit_note", None):
                say("  " + a.decode_benefit_note)
        elif getattr(a, "decode_benefit_note", None):
            say("  (--decode-benefit-note not printed: the inference slowdown is on in some rows, so the benefit is partly counted there)")
    if caps is not None and (caps["timed"] is not None or caps["call"] is not None):
        say(CAP_NOTE)
    elif s15:
        say("  time limits in the simulation: off (--cap-timed off, --cap-call off)")
    if caps is not None and caps.get("scope") in ("timed", "startup", "segments"):
        say(MULT_SCOPE_NOTE if caps["scope"] == "timed" else (MULT_SCOPE_SEGMENTS_NOTE if caps["scope"] == "segments" else MULT_SCOPE_STARTUP_NOTE % ("multiplier 1" if caps.get("outside", "one") == "one" else "the timed-section multiplier")))
        if getattr(a, "infer_slow_segments", False):   # --infer-slow-segments（對照）：上一行說推論拖慢只乘計時段，這個選項多乘三段
            say(INFER_SEG_NOTE)
    for _tab in (v for (c, m), v in sorted(itabs.items(), key=lambda kv: str(kv[0])) if v is not None):
        if infer_range_note(_tab, len(reqs)):
            say(infer_range_note(_tab, len(reqs)))
    if no16:
        say("  16-core row (E16) not run: the multiplier table has no 16-core rows (measured on 8 and 15 cores only)")
    if getattr(mult, "src", None) is not None:
        if fourth_table(mult):   # omp8-loop 類的倍率表
            say(FOURTH_MULT_TEXT)
            for x in class_cell_lines(mult):
                say(x)
        else:
            say("  task multiplier: by the total number of tools running, one column per tool class; table cells are measured, interpolated between measured copies, or taken from 8 cores (source column of overlap.tsv)")
    if mult_s15 is not None:
        say("  row E15s: sleep-wait table (overlap_sleep15.tsv): 15 cores shared, every tool 15 threads whatever the number of copies, sleep wait; the denominator is the default-wait 15-thread solo time (so the copies=1 cell is measured, not 1); no dependence on the number of copies at a call's start")
        for x in class_cell_lines(mult_s15):
            say(x)
    if p8_skipped:
        say("  row Bp not run: the table folder has overlap_part8.tsv but this run's problems are not taken from a shared queue")
    if mult_p8 is not None:
        say("  row Bp: control table (overlap_part8.tsv): 8 cores, 8 threads in total shared out by part(8, copies); only the configuration differs from row Bq (same cores, same solo times)")
        for x in class_cell_lines(mult_p8):
            say(x)
    for x in cut_lines(run, cut):
        say(x)
    allr = [("measured", meas)] + [(k, res[k]) for k, *_ in scen]
    for k, r in allr:
        tot = r["pre"] + r["dec"] + r["tsk"]
        say("  [%s] %s" % (k, r["label"]))
        say("      all problems done: %.1f s; agent ends: %s" % (r["make"], " ".join("%d:%.1f" % (x, r["ends"][x]) for x in sorted(r["ends"]))))
        say("      agent-seconds: prefill %.1f (%.1f%%), decode %.1f (%.1f%%), tasks %.1f (%.1f%%)" % (
            r["pre"], 100 * r["pre"] / tot, r["dec"], 100 * r["dec"] / tot, r["tsk"], 100 * r["tsk"] / tot))
        if infer_req and k != "measured":   # 放在每列的 all problems done、agent-seconds 兩行之後，這兩行與列標題的格式不變（boxsim_api.py 的 _parse_whatif 讀它們）
            sc = next(x for x in scen if x[0] == k)
            say("      inference slows tools: %s" % infer_text(a, sc[4], sc[3], tables))
        if r.get("use"):
            say("      multiplier cells used (share of tool progress time): %s" % mult_use_text(r["use"]))
        if r.get("caps_text"):
            say("      %s" % r["caps_text"])
        if r.get("compile_text"):
            say("      %s" % r["compile_text"])
    if infer_req and infer_key(a, 8, "solo8", tables) != infer_key(a, 15, "solo15", tables):
        say("  note: the 8-core rows (B, Bq%s) and the 15/16-core rows (E15, E16, O15) differ in the inference term (see the per-row lines), so the ratios below also contain that term" % (", Bp" if "Bp" in res else ""))
    for k in [k for k in ("E15", "E16") if k in res]:
        e = res[k]
        say("  speedup (all problems done, longer / estimate %s): measured %.3f, A %.3f, B %.3f" % (k, meas["make"] / e["make"], res["A"]["make"] / e["make"], res["B"]["make"] / e["make"]))
    if "E15s" in res and "E15" in res:   # E15s 另列合計，E15s / E15 當資訊
        for what, f in (("all problems done", lambda r: r["make"]), ("task agent-seconds", lambda r: r["tsk"])):
            say("  E15s (%s): total Bq / E15s %.4f; time E15s / E15 %.4f (E15 = thread counts shared out by the number of copies, E15s = 15 threads per tool with sleep wait)" % (what, f(res["Bq" if "Bq" in res else "B"]) / f(res["E15s"]), f(res["E15s"]) / f(res["E15"])))
    if "Bp" in res and "E15" in res:   # omp8mem-loop、omp8comp-loop：三個數字，相乘等於合計
        inf_word = "inference slowdown off" if not infer_req else "inference slowdown as in the per-row lines above"
        for what, f in (("all problems done", lambda r: r["make"]), ("task agent-seconds", lambda r: r["tsk"])):
            if "O15" in res:   # 有外部 decode 表：E15 比 Bq、Bp 多了 decode 換掉那一項，「只換核數」要用 decode 還是原表的 O15
                tot, cfg, cor, dec = f(res["Bq"]) / f(res["E15"]), f(res["Bq"]) / f(res["Bp"]), f(res["Bp"]) / f(res["O15"]), f(res["O15"]) / f(res["E15"])
                say("  speedup split (%s; shared queue, %s): total Bq / E15 %.4f = only the configuration Bq / Bp %.4f x only the number of cores Bp / O15 %.4f x decode replaced O15 / E15 %.4f" % (what, inf_word, tot, cfg, cor, dec))
            else:
                tot, cfg, cor = f(res["Bq"]) / f(res["E15"]), f(res["Bq"]) / f(res["Bp"]), f(res["Bp"]) / f(res["E15"])
                say("  speedup split (%s; shared queue, %s): total Bq / E15 %.4f = only the configuration Bq / Bp %.4f x only the number of cores Bp / E15 %.4f" % (what, inf_word, tot, cfg, cor))
    if ext:
        say("  of which (15 cores): tasks on 15 instead of 8 cores (B / O15) %.3f; decode replaced (O15 / E15) %.3f" % (res["B"]["make"] / res["O15"]["make"], res["O15"]["make"] / res["E15"]["make"]))
    else:
        say("  (no external decode values: the estimate differs from B only in the task model; the speedup is the effect of tasks on %s cores without inference alone)" % ("15" if repo or no16 else "15 / 16"))
    with open(os.path.join(a.out, "whatif_summary.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def store_problems(run, out, manifest):
    """存下重放工具所需的資料：這次紀錄實際跑到的題（problems.tsv＝順序、agent）、每題一次的題目檔 problems/<題>/、每次工具呼叫模型寫的程式 calls/<agent>_<round>_<seq>/。
    之後只靠這些（加 REC/）就能在別的核數單獨重放這些工具呼叫。回傳 (題數, 呼叫數)。"""
    import subprocess
    man = json.load(open(manifest, encoding="utf-8"))
    base = os.path.dirname(os.path.abspath(manifest))
    items = {p["id"]: p for p in man["problems"]}
    reqs = read_tsv(os.path.join(run, "REC", "requests.tsv"))
    tools = read_tsv(os.path.join(run, "REC", "tools.tsv"))
    prob_of = {(r["agent"], r["round"]): r["problem"] for r in reqs}
    takes = os.path.join(run, "REC", "problem_takes.tsv")
    if os.path.isfile(takes):   # 共用佇列：領題順序
        order = [(t["agent"], t["problem"]) for t in sorted((t for t in read_tsv(takes) if t["phase"] == "measure"), key=lambda t: int(t["t_monotonic_ns"]))]
    else:                       # 固定分份：每題第一個請求的送出時刻
        order, seen = [], set()
        for r in sorted(reqs, key=lambda r: float(r["t_sent"])):
            if (r["agent"], r["problem"]) not in seen:
                seen.add((r["agent"], r["problem"]))
                order.append((r["agent"], r["problem"]))
    done = {(r["agent"], r["problem"]) for r in reqs}
    order = [x for x in order if x in done]   # 領了但沒有紀錄（硬上限取消）的不算
    os.makedirs(os.path.join(out, "problems"), exist_ok=True)
    rows = []
    for i, (agent, pid) in enumerate(order, 1):
        p = items[pid]
        d = os.path.join(out, "problems", pid)
        os.makedirs(d, exist_ok=True)
        files = {"spec_file": "spec.txt", "tb_file": "tb.sv", "ref_file": "ref.sv", "test_file": "test.cpp"}
        got = []
        for key, name in files.items():
            if p.get(key):
                with open(os.path.join(base, p[key]), "rb") as f, open(os.path.join(d, name), "wb") as g:
                    g.write(f.read())
                got.append(name)
        if p.get("cxx_flags"):
            with open(os.path.join(d, "cxx_flags.json"), "w", encoding="utf-8") as g:
                json.dump(p["cxx_flags"], g)
            got.append("cxx_flags.json")
        rows.append((i, agent, pid, p.get("lang", "verilog"), ",".join(got)))
    with open(os.path.join(out, "problems.tsv"), "w", encoding="utf-8") as f:
        f.write("order\tagent\tproblem\tlang\tfiles\n")
        for r in rows:
            f.write("\t".join(str(x) for x in r) + "\n")
    for t in tools:
        pid = prob_of[(t["agent"], t["round"])]
        name = "sol.cpp" if t["tool"] == "gpp" else "dut.sv"
        src = subprocess.run(["git", "-C", os.path.join(run, "work", "a%s" % t["agent"]), "show", "%s:p/%s/%s" % (t["commit"], pid, name)],
                             capture_output=True, check=True).stdout
        d = os.path.join(out, "calls", "%s_%s_%s" % (t["agent"], t["round"], t["seq"]))
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, name), "wb") as g:
            g.write(src)
    return len(rows), len(tools)


def cmd_savetables(a):
    """savetables 的外層：本次呼叫自己建出表資料夾、又在寫完 MANIFEST.md 之前出錯停下時，只把這個資料夾刪掉（半成品會讓再次執行報 tables already exist）；
    原本就有的資料夾、寫完 MANIFEST.md 之後才有的「存好的表和 steprec 建的不同」都不動（後者資料夾是完整的，MANIFEST 寫著不同，留著查）。
    原例外的訊息與結束碼不變：清理後把原例外再丟出去（清理時另在 stderr 多印一行說明）。"""
    import shutil
    made = []   # 本次呼叫建出的資料夾（realpath）；寫完 MANIFEST.md 後清空
    try:
        _savetables(a, made)
    except BaseException:
        for d in made:
            if os.path.isdir(d) and not os.path.islink(d) and os.path.realpath(d) == d:   # 只刪「本次建出的那個路徑」本身，是真的資料夾（不是連結）才刪
                shutil.rmtree(d)
                print("savetables stopped before the tables were complete: removed the half-built folder %s" % d, file=sys.stderr)
        raise


def _savetables(a, made):
    """把一次 run 建出的表存到 tables/<agent 數>/<workload>[後綴]/。全部由程式寫出、不手改；
    存完用「直接讀 steprec 建表」和「讀存好的表」各跑一次閉環與開環，輸出逐行相同（solo times 那一行除外）才算存對。"""
    import shutil
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import loopsim as ls
    run = a.run
    meta = json.load(open(os.path.join(run, "REC", "meta.json"), encoding="utf-8"))
    if meta.get("agents") != a.agents:
        sys.exit("run has %s agents, not %d" % (meta.get("agents"), a.agents))
    out = a.out or os.path.join(os.path.dirname(os.path.abspath(__file__)), "tables", str(a.agents), a.workload + a.suffix)
    if os.path.exists(os.path.join(out, "step_table.json")):
        sys.exit("tables already exist (not overwritten): %s" % out)
    repo = a.phases_solo8 is not None   # repo-loop：工具時間用 cgroup 模型與每次呼叫的單獨量；沒有倍率表、題目檔、calls/
    if repo and not a.tool_model_file:
        sys.exit("--phases-solo8 needs --tool-model-file")
    omp = a.solo_same_as_8   # omp-loop：倍率表有 source 欄、15 與 16 核的單獨時長取 8 核的值、沒有題目檔與 calls/
    omp8 = a.solo15 is not None   # omp8-loop：同 omp-loop，但 15 核的單獨時長來自 15 核單獨重放（--solo15），沒有 16 核；倍率表加 threads 欄與 pooled 格
    if repo and omp:
        sys.exit("--solo-same-as-8 is for the multiplier-table tool model (omp-loop), not --phases-solo8")
    if omp8 and (omp or repo):
        sys.exit("--solo15 (omp8-loop type workloads) cannot be combined with --solo-same-as-8 or --phases-solo8")
    if not repo and not (a.overlap and a.solo8 and (a.manifest or omp or omp8)):
        sys.exit("savetables needs --overlap, --manifest and --solo8 (--manifest is not needed with --solo-same-as-8 or --solo15)")
    if omp8:   # 輸入先查完再建資料夾（查到一半才停會留下半成品、擋住重跑）
        if a.manifest or a.solo_from:
            sys.exit("--solo15 (omp8-loop type workloads) does not use --manifest or --solo-from")
        for what, path in (("--solo8", a.solo8), ("--solo15", a.solo15)):   # 兩個上限預設開，單獨重放檔要有分段欄
            if not os.path.isfile(path):
                sys.exit("missing file: %s" % path)
            head = open(path, encoding="utf-8").readline().rstrip("\n").split("\t")
            if not all(c in head for c in PHASE_COLS):
                sys.exit("%s %s: the omp8-loop type workloads need the columns %s (the time limits are on by default)" % (what, path, ", ".join(PHASE_COLS)))
        check_omp_names(load_requests(run), run)
    if getattr(a, "overlap_part8", None):   # 對照表先查結構（資料夾還沒建）；涵蓋每一類工具的檢查要等讀進這個 run 的工具之後
        if not omp8:
            sys.exit("--overlap-part8 is for omp8mem-loop and omp8comp-loop (--solo15)")
        load_part8_file(a.overlap_part8)
    if getattr(a, "overlap_sleep15", None):
        if not omp8:
            sys.exit("--overlap-sleep15 is for omp8mem-loop and omp8comp-loop (--solo15)")
        load_sleep15_file(a.overlap_sleep15)
    if a.store_infer_table:
        if not omp8:
            sys.exit("--store-infer-table is for the omp8-loop type workloads (--solo15)")
        load_infer_table(a.store_infer_table, 8)
        if any(r["cores"].strip() == "15" for r in read_tsv(a.store_infer_table)):   # 15 核的列：有就查；omp8mem-loop、omp8comp-loop 的推論拖慢表只有 8 核列，沒有 15 核列時不查（之後 closed／whatif 只能用 --infer-slow-table，加 --infer-slow-table-15 會因為沒有 15 核列而停下）
            load_infer_table(a.store_infer_table, 15)
    if not os.path.lexists(out):
        made.append(os.path.realpath(out))   # 這個資料夾是本次呼叫建的：寫完 MANIFEST.md 之前出錯，外層 cmd_savetables 會把它刪掉
    os.makedirs(os.path.join(out, "REC"), exist_ok=True)
    t0, t1 = meta["t0_monotonic_ns"], meta["t_end_monotonic_ns"]
    ubs = read_steprec(os.path.join(run, "steprec.txt"))
    gap_ms = gap_in_call_ms(run)
    calls = group_calls([u for u in ubs if u["te"] is not None], gap_ms)
    gap_warn = gap_warning(ubs, run)
    if gap_warn:
        print(gap_warn)
    tab = StepTable(window_steps(ubs, t0, t1), a.stat, a.ctx, p_jump_of(meta))
    by_k, by_kn = call_gaps(ubs, calls, t0, t1)
    meas = measured_layer(ubs, calls, t0, t1)
    for name, obj in (("step_table.json", table_to_dict(tab)), ("gaps.json", GapModel(by_k, by_kn, "event").to_dict()), ("measured_layer.json", meas)):
        with open(os.path.join(out, name), "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
            f.write("\n")
    cmd_table(argparse.Namespace(run=run, out=out, stat=a.stat, ctx=a.ctx, from_s=None, to_s=None))   # 給人看的 step_table.tsv、gap_table.tsv、in_call_gap.txt
    shutil.copyfile(os.path.join(run, "REC", "requests.tsv"), os.path.join(out, "REC", "requests.tsv"))
    shutil.copyfile(os.path.join(run, "REC", "meta.json"), os.path.join(out, "REC", "meta.json"))
    cmd_slots(argparse.Namespace(run=run, out=os.path.join(out, "REC", "slots.tsv")))   # 規則 2 的輸入：每個請求錄下的 slot
    if os.path.isfile(os.path.join(run, "REC", "problem_takes.tsv")):
        shutil.copyfile(os.path.join(run, "REC", "problem_takes.tsv"), os.path.join(out, "REC", "problem_takes.tsv"))
    if repo:
        for c, path in ((8, a.phases_solo8), (15, a.phases_solo15)):
            if path:
                shutil.copyfile(path, os.path.join(out, "REC", "phases_solo%d.tsv" % c))
                logs = os.path.join(os.path.dirname(os.path.abspath(path)), "ctest_logs%d" % c)
                if os.path.isdir(logs):
                    shutil.copytree(logs, os.path.join(out, "REC", "ctest_logs%d" % c), dirs_exist_ok=True)
        shutil.copyfile(os.path.join(run, "REC", "tools.tsv"), os.path.join(out, "REC", "tools.tsv"))
        starts = next((r["step_starts"] for r in load_requests(run) if r.get("step_starts")), None)
        if starts:
            with open(os.path.join(out, "REC", "meta.json"), "w", encoding="utf-8") as f:
                json.dump(dict(meta, repo_start_from_steps=starts), f, ensure_ascii=False, indent=1)
        lreqs = ls.load_requests(run)
        nprob = len({q.problem for lst in lreqs.values() for q in lst})
        ncalls = len(read_tsv(os.path.join(run, "REC", "tools.tsv")))
    else:
        shutil.copyfile(a.overlap, os.path.join(out, "overlap.tsv"))
        if getattr(a, "overlap_part8", None):   # omp8mem-loop、omp8comp-loop：8 核「只換配置」對照表，whatif 多跑一列 Bp 用
            shutil.copyfile(a.overlap_part8, os.path.join(out, "overlap_part8.tsv"))
        if getattr(a, "overlap_sleep15", None):   # E15s 的睡眠等待表，whatif 多跑一列 E15s 用
            shutil.copyfile(a.overlap_sleep15, os.path.join(out, "overlap_sleep15.tsv"))
        with open(a.solo8, encoding="utf-8") as f, open(os.path.join(out, "tools_solo8.tsv"), "w", encoding="utf-8") as g:
            head8 = f.readline().rstrip("\n").split("\t")
            tool_of = None if "tool" in head8 else {(x["agent"], x["round"], x["seq"]): x["tool"] for x in read_tsv(os.path.join(run, "REC", "tools.tsv"))}   # omp-loop 的 tools_solo8.tsv 沒有 tool 欄：由紀錄的 tools.tsv 補
            pcols = list(PHASE_COLS) if omp8 and all(c in head8 for c in PHASE_COLS) else []   # omp8-loop 的單獨重放檔多三欄（執行開始、計時段開始與結束），原樣存；其他 workload 不存這三欄
            g.write("agent\tround\tseq\ttool\tsolo8_s" + "".join("\t" + c for c in pcols) + "\n")
            extra = 0
            for line in f:
                r = dict(zip(head8, line.rstrip("\n").split("\t")))
                if "solo8_s" in r or r.get("cores") == "8":
                    if tool_of is not None and (r["agent"], r["round"], r["seq"]) not in tool_of:
                        extra += 1   # 單獨重放有、紀錄的 tools.tsv 沒有的呼叫：不放進表（attach_solo8 本來也只取紀錄裡有的呼叫）
                        continue
                    g.write("%s\t%s\t%s\t%s\t%s%s\n" % (r["agent"], r["round"], r["seq"], r["tool"] if tool_of is None else tool_of[(r["agent"], r["round"], r["seq"])], r.get("solo8_s", r.get("dur_s")), "".join("\t" + r[c] for c in pcols)))
            if extra:
                print("note: %d rows of %s have no tool call in REC/tools.tsv and were left out of tools_solo8.tsv" % (extra, a.solo8))
        if a.states:
            shutil.copyfile(a.states, os.path.join(out, "overlap_states.tsv"))
        if omp or omp8:
            nprob = len({r["problem"] for r in read_tsv(os.path.join(run, "REC", "requests.tsv"))})
            ncalls = len(read_tsv(os.path.join(run, "REC", "tools.tsv")))
            with open(os.path.join(out, "REC", "meta.json"), "w", encoding="utf-8") as f:
                json.dump(dict(meta, **({"solo_15_16_from_8": True} if omp else {"solo_15_from_replay": True})), f, ensure_ascii=False, indent=1)
            if omp8:   # 15 核單獨重放檔：原樣存（欄 agent、round、seq、tool、solo15_s、選填的三個分段欄與 threads、cpus）；單獨重放有、紀錄沒有的呼叫不放進表
                tool_of15 = {(x["agent"], x["round"], x["seq"]): x["tool"] for x in read_tsv(os.path.join(run, "REC", "tools.tsv"))}
                rows15 = read_tsv(a.solo15)
                if not rows15 or "solo15_s" not in rows15[0]:
                    sys.exit("%s: needs a solo15_s column" % a.solo15)
                cols15 = ["agent", "round", "seq", "tool", "solo15_s"] + (list(PHASE_COLS) if all(c in rows15[0] for c in PHASE_COLS) else []) + [c for c in ("threads", "cpus") if c in rows15[0]]
                n15 = extra15 = 0
                with open(os.path.join(out, "tools_solo15.tsv"), "w", encoding="utf-8") as g:
                    g.write("\t".join(cols15) + "\n")
                    for r in rows15:
                        key = (r["agent"], r["round"], r["seq"])
                        if key not in tool_of15:
                            extra15 += 1
                            continue
                        r = dict(r, tool=tool_of15[key])
                        g.write("\t".join(r[c] for c in cols15) + "\n")
                        n15 += 1
                if extra15:
                    print("note: %d rows of %s have no tool call in REC/tools.tsv and were left out of tools_solo15.tsv" % (extra15, a.solo15))
            if a.store_infer_table:   # 推論拖慢小表：存進表目錄，預設不開（closed／whatif 要加 --infer-slow-table stored 才用）；上面已查過 8、15 核的列
                shutil.copyfile(a.store_infer_table, os.path.join(out, "infer_slow.tsv"))
        else:
            nprob, ncalls = store_problems(run, out, a.manifest)
        lreqs = ls.load_requests(run)
        ltools = ls.load_tools(run, lreqs)
        fills = {}
        if omp:
            attach_solo8(ltools, a, None)
            copy_solo8(ltools)
        elif omp8:
            attach_solo8(ltools, a, None)
            attach_solo15(ltools, os.path.join(out, "tools_solo15.tsv"))
        elif a.solo_from:
            for c in (15, 16):
                fills[c] = ls.fill_solo(ltools, lreqs, run, a.solo_from, c)
        if getattr(a, "overlap_part8", None):   # 對照表存之前先檢查（只有 8 核列、threads 是 part(8, 份數)、涵蓋每一類工具）
            load_part8(a, None, ltools)
        if getattr(a, "overlap_sleep15", None):
            load_sleep15(a, None, ltools)
        with open(os.path.join(run, "REC", "tools.tsv"), encoding="utf-8") as f:
            head = f.readline().rstrip("\n").split("\t")
            rows = [dict(zip(head, ln.rstrip("\n").split("\t"))) for ln in f if ln.strip()]
        head += [c for c in ("solo15_s", "solo16_s") if c not in head]   # omp-loop：紀錄的 tools.tsv 沒有這兩欄，存好的表要有
        solo = {(t["agent"], t["round"], t["seq"]): t["solo"] for lst in ltools.values() for t in lst}
        missing = 0
        with open(os.path.join(out, "REC", "tools.tsv"), "w", encoding="utf-8") as f, open(os.path.join(out, "tools_solo.tsv"), "w", encoding="utf-8") as g:
            f.write("\t".join(head) + "\n")
            g.write("agent\tround\tseq\ttool\tsolo15_s\tsolo16_s\n")
            for r in rows:
                sv = solo[(int(r["agent"]), int(r["round"]), int(r["seq"]))]
                for c in (15, 16):
                    v = sv.get(c)
                    if v is None and not (omp8 and c == 16):   # omp8-loop 沒有 16 核的單獨值
                        missing += 1
                    r["solo%d_s" % c] = "" if v is None else repr(float(v))
                f.write("\t".join(r.get(h, "") for h in head) + "\n")
                g.write("%s\t%s\t%s\t%s\t%s\t%s\n" % (r["agent"], r["round"], r["seq"], r["tool"], r["solo15_s"], r["solo16_s"]))
        if missing:
            sys.exit("%d tool calls have no solo time (give --solo-from or replay the run first)" % missing)

    def closed_ns(out_dir, stored, tasks="solo8"):
        return argparse.Namespace(run=None if stored else run, tables=out if stored else None, workload=None, agents=None, out=out_dir, tasks=tasks,
                                  states=None if stored else a.states, mult_mode="state", solo8=None if stored else a.solo8, solo15=None if stored else a.solo15,
                                  solo_from=None if stored else a.solo_from, solo_same_as_8=omp, infer_slow=a.infer_slow, overlap=None if stored else a.overlap, stat=a.stat, gap="event",
                                  table_window="all", split_s=690.0, client_gap=0.0, req_latency_ms=0.0, ctx=a.ctx, mult_cores=None,
                                  **(dict(tool_model="cgroup", tool_model_file=a.tool_model_file, phases_solo=os.path.join(out, "REC", "phases_solo8.tsv") if stored else a.phases_solo8) if repo else {}))

    def open_ns(out_dir, stored):
        return argparse.Namespace(run=None if stored else run, tables=out if stored else None, workload=None, agents=None, out=out_dir, stat=a.stat,
                                  gap="event", table_window="all", split_s=690.0, req_latency_ms=0.0, ctx=a.ctx, w2_rounds=None, eval_from=None, eval_to=None)

    v = os.path.join(out, "verify")
    cmd_closed(closed_ns(os.path.join(v, "closed_steprec"), False))
    cmd_closed(closed_ns(os.path.join(v, "closed_stored"), True))
    cmd_open(open_ns(os.path.join(v, "open_steprec"), False))
    cmd_open(open_ns(os.path.join(v, "open_stored"), True))
    kinds = [("closed", "closed_summary.txt", "closed"), ("open", "open_summary.txt", "open")]
    if omp8:   # omp8-loop：15 核那一列（讀 tools_solo15.tsv）也核對一次
        cmd_closed(closed_ns(os.path.join(v, "closed15_steprec"), False, "solo15"))
        cmd_closed(closed_ns(os.path.join(v, "closed15_stored"), True, "solo15"))
        kinds.append(("closed15", "closed_summary.txt", "closed15"))
    same = {}
    for kind, name, pre in kinds:
        rd = lambda d: [ln for ln in open(os.path.join(v, d, name), encoding="utf-8").read().splitlines() if not ln.startswith("  solo times:")]
        same[kind] = rd(pre + "_steprec") == rd(pre + "_stored")
    steprec = os.path.realpath(os.path.join(run, "steprec.txt"))   # the real file when the run folder holds a link to it
    lines = ["# 步表：%s／%d 個 agent%s" % (a.workload, a.agents, a.suffix), "",
             "由 `stepsim.py savetables` 寫出，不手改。用法：`stepsim.py closed --workload %s --agents %d`（或 `--tables <本資料夾>`）。" % (a.workload, a.agents), "",
             "- 來源 run id：%s（比例 %s，%d 個 agent）" % (meta.get("run_id"), meta.get("ratio"), meta.get("agents")),
             "- 量測日期：%s" % a.date,
             "- 量測程式 commit：%s；llama 建置：%s" % (meta.get("program_commit"), meta.get("llama")),
             "- server 旗標：%s" % meta.get("server_flags"),
             *(["- 引擎門檻：GGML_OP_OFFLOAD_MIN_BATCH=%d（預設 %d）；步表的讀入段在 %d 處分段，whatif 外部表在總 token ≥ %d 的步不換" % (p_jump_of(meta), P_JUMP, p_jump_of(meta), p_jump_of(meta))] if p_jump_of(meta) != P_JUMP else []),
             "- stepsim commit：%s；表的設定：--ctx %s、--stat %s、兩步之間用 --gap event；上下文門檻 %d" % (a.commit, a.ctx or "none", a.stat, CTX_THR),
             "- 切圈門檻（同一次 llama_decode 內相鄰 ubatch 的空檔上限）：%.2f ms%s（建表、slot 配對、規則核對用同一個）" % (gap_ms, ("（題號以 omp_ 開頭的 workload 用的值；其他 workload 是 %.2f）" if omp8 else "（omp-loop 用的值；其他 workload 是 %.2f）") % GAP_IN_CALL_MS if gap_ms != GAP_IN_CALL_MS else ""),
             *([gap_warn] if gap_warn else []),
             "- steprec 原檔：%s（%d 位元組；不在本資料夾）" % (steprec, os.path.getsize(steprec)),
             "- 建表指令：stepsim.py %s" % " ".join("<量測用的題單>" if i and sys.argv[1:][i - 1] == "--manifest" else "<見下面備註>" if i and sys.argv[1:][i - 1] == "--note" else x for i, x in enumerate(sys.argv[1:])),
             "- 題目與程式：實際跑到的 %d 題（problems.tsv、problems/）、%d 次工具呼叫的模型程式（calls/）；可直接拿本資料夾重放工具呼叫" % (nprob, ncalls),
             "- 暖機：%s" % (("每個 agent 至少做完一題、%g–%g s（實際 %s s）" % (meta["warmup_rule"]["min_s"], meta["warmup_rule"]["max_s"], meta.get("warmup_actual_s"))) if meta.get("warmup_rule") else ("固定 %g s" % meta.get("warmup_s", 0))) + ("" if not meta.get("warmup_agents_without_a_completed_problem") else "；到上限時沒做完一題的 agent：%s" % "、".join(sorted(meta["warmup_agents_without_a_completed_problem"], key=int))),
             *["- 備註：%s" % x for x in (a.note or [])],
             "- Yosys 讀檔：%s；Yosys 逾時 %s s" % ("read_verilog -sv" if meta.get("yosys_sv") else "read_verilog（不加 -sv）", meta.get("timeouts_s", {}).get("synth")),
             "- 任務時間（verilog-loop、verilog-cpp-loop）：驗證用 8 核（8–15）單獨時長（tools_solo8.tsv）× 8 核倍率；推估用 15 核（16 核並列）。倍率%s" % ("依工具同時狀況查（overlap_states.tsv，平均；Yosys 依總份數查 overlap.tsv）" if a.states else "依總份數查 overlap.tsv"),
             "- 單獨時長（15、16 核）：%s；同時份數倍率：%s（本資料夾 overlap.tsv）" % (("REC/tools.tsv 的 solo 欄由 %s 補（15、16 核；同一呼叫或同工具中位數）" % a.solo_from) if a.solo_from else "REC/tools.tsv 原有的重放值", a.overlap),
             "- 核對（讀 steprec 現建 vs 讀本資料夾的表，輸出逐行比；「solo times」那一行除外）：閉環 %s、開環 %s%s" % ("相同" if same["closed"] else "不同", "相同" if same["open"] else "不同", ("、閉環（15 核列，讀 tools_solo15.tsv）%s" % ("相同" if same["closed15"] else "不同")) if omp8 else ""), "",
             "## 驗證摘要（閉環，整次 run 建表、代回原系統；任務＝8 核）", "```"]
    lines += open(os.path.join(v, "closed_stored", "closed_summary.txt"), encoding="utf-8").read().splitlines()
    lines += ["```", "## 開環（到達時刻照錄）", "```"]
    lines += open(os.path.join(v, "open_stored", "open_summary.txt"), encoding="utf-8").read().splitlines()
    lines += ["```", "## 各類步的樣本數（decode 依同時序列數 k）", " ".join("k=%d:%d" % (k, tab.D_n[k]) for k in sorted(tab.D_n))]
    if omp8:   # omp8-loop：題目檔、Yosys、狀況表的幾行換成這個 workload 的
        drop = ("- 題目與程式：", "- Yosys 讀檔：", "- 任務時間（", "- 單獨時長（15、16 核）")
        lines = [ln for ln in lines if not ln.startswith(drop)]
        caps = cap_settings(argparse.Namespace(), out, True)
        lines[lines.index("## 驗證摘要（閉環，整次 run 建表、代回原系統；任務＝8 核）") - 1:0] = [
            "- 題目與工具呼叫：%d 種題、%d 次工具呼叫（REC/tools.tsv；每次呼叫的單獨重放不在本資料夾的來源 run 裡，8 核那份是 tools_solo8.tsv、15 核那份是 tools_solo15.tsv）" % (nprob, ncalls),
            "- 任務時間（omp8-loop）：驗證用 8 核單獨重放時長（tools_solo8.tsv，每份 8 條執行緒）× 8 核倍率；推估用 15 核單獨重放時長（tools_solo15.tsv，15 核、每份 15 條執行緒）× 15 核倍率；沒有 16 核那一列。"
            "倍率依「當下同時在跑的工具總份數」查 overlap.tsv，一類工具一欄；每格的來源（量到／pooled／內插）在 source 欄，樣本不夠的格子用全類合併值（pooled）；超過表的最大份數就停下報錯",
            "- 上限：計時段上限 %g s、整個呼叫上限 %g s（REC/meta.json 的 omp.cap_s、omp.call_limit_s；單獨重放檔的 run_start_s、timed_start_s、timed_end_s 給分段），omp8-loop 的模擬預設開（--cap-timed、--cap-call 可關）；下面的驗證摘要有開" % (caps["timed"], caps["call"]),
            "- 推論拖慢工具：下面的驗證摘要%s；%s" % (("用 --infer-slow %g（8 核列開）" % a.infer_slow) if a.infer_slow is not None else "沒加", ("已存推論拖慢小表 infer_slow.tsv（工具類別 × 份數 × 核組），預設不開：closed／whatif 加 --infer-slow-table stored（8 核列）、--infer-slow-table-15 stored（15 核列；量到的值含工具與 server 共用 CPU 1–7，是上界）才用") if a.store_infer_table else "沒有存推論拖慢小表（量到後用 --infer-slow-table 指定檔）"),
            "- 單獨時長（15 核）：REC/tools.tsv 的 solo15_s 來自 %s（存成 tools_solo15.tsv）；solo16_s 空白（沒有 16 核）；同時份數倍率：%s（本資料夾 overlap.tsv）" % (a.solo15, a.overlap)]
    if omp8 and getattr(a, "overlap_sleep15", None):
        lines.append("- 睡眠等待倍率表 overlap_sleep15.tsv（15 核共用、每工具固定 15 條、睡眠等待；分母是預設等待的 15 核單獨每輪時間，k＝1 那一格是量到的；%s）：whatif 在表目錄有這個檔時多跑一列 E15s，和 E15 並列（不看啟動當下的份數）" % a.overlap_sleep15)
    if omp8 and getattr(a, "overlap_part8", None):   # omp8mem-loop、omp8comp-loop：對照表一句話（沒給就不加）
        lines.append("- 8 核對照倍率表 overlap_part8.tsv（8 核、條數合計 8 條、part(8, 份數)；%s）：whatif 在表目錄有這個檔時多跑一列 Bp（8 核、照佇列領題、8 核單獨時長 × 這張表，只換配置），並把加速比拆成合計／只換配置／只換核數" % a.overlap_part8)
    if omp:   # omp-loop：題目檔、Yosys、狀況表的幾行換成這個 workload 的
        drop = ("- 題目與程式：", "- Yosys 讀檔：", "- 任務時間（", "- 單獨時長（15、16 核）")
        lines = [ln for ln in lines if not ln.startswith(drop)]
        lines[lines.index("## 驗證摘要（閉環，整次 run 建表、代回原系統；任務＝8 核）") - 1:0] = [
            "- 題目與工具呼叫：%d 種題、%d 次工具呼叫（REC/tools.tsv；沒有存題目檔與 calls/）" % (nprob, ncalls),
            "- 任務時間（omp-loop）：驗證用 8 核單獨重放時長（tools_solo8.tsv）× 8 核倍率；推估用 15 核（沒有 16 核那一列）。倍率依「當下同時在跑的工具總份數」查 overlap.tsv，工具分 omp_write、omp_read 兩欄；"
            "每格的來源（量到／內插／取 8 核的值）在 overlap.tsv 的 source 欄；超過表的最大份數就停下報錯",
            "- 推論拖慢工具：下面的驗證摘要%s" % (("用 --infer-slow %g（8 核列開）" % a.infer_slow) if a.infer_slow is not None else "沒加（沒給 --infer-slow：omp-loop 的驗證列不開推論拖慢 1.21；要開時另跑 closed --infer-slow 1.21，只當對照）"),
            "- 單獨時長（15、16 核）：與 8 核單獨重放的值相同（單獨一份時 15 核與 8 核差 1%% 以內；REC/tools.tsv 的 solo15_s、solo16_s 是這個值，REC/meta.json 的 solo_15_16_from_8）；同時份數倍率：%s（本資料夾 overlap.tsv）" % a.overlap]
    if repo:   # verilog-loop、verilog-cpp-loop 才有的幾行（題目檔、Yosys、倍率表）換成 repo-loop 專用的
        drop = ("- 題目與程式：", "- Yosys 讀檔：", "- 任務時間（", "- 單獨時長（15、16 核）")
        lines = [ln for ln in lines if not ln.startswith(drop)]
        lines[lines.index("## 驗證摘要（閉環，整次 run 建表、代回原系統；任務＝8 核）"):0] = [
            "- 題目與工具呼叫：%d 題、%d 次呼叫（REC/tools.tsv；單獨重放需要來源 run 的模型回覆檔，不在本資料夾）" % (nprob, ncalls),
            "- 任務時間：cgroup 工具模型（%s）＋每次呼叫的單獨量（REC/phases_solo8.tsv 驗證用%s）；沒有倍率表" % (a.tool_model_file, "、REC/phases_solo15.tsv 推估用" if a.phases_solo15 else "")]
    with open(os.path.join(out, "MANIFEST.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    made.clear()   # 資料夾完整（MANIFEST.md 寫好了）；下面若是「存好的表和 steprec 建的不同」停下，資料夾留著查
    print("saved tables to %s; same as built from steprec: closed %s, open %s" % (out, same["closed"], same["open"]))
    if not all(same.values()):
        sys.exit("stored tables do not reproduce the steprec build")


def add_infer_args(p):
    p.add_argument("--infer-slow", type=float, default=None, metavar="F", help="推論拖慢工具（預設關，只給 omp-loop 用，驗證列也不開，開著只當對照）：CPU 上有推論在跑時（server 手上有任何請求在讀入或生成，兩步之間的小空檔算有），"
                   "8 核那一列的工具進度速率再除以 F，和「同時幾份」的倍數相乘；沒有推論時照舊；任務用實測時長時不套；只支援倍率表工具模型")
    p.add_argument("--infer-slow-15", type=float, default=None, metavar="F", help="同上，15、16 核的推估列；沒給＝關（另外指定才開，當對照用）")
    p.add_argument("--infer-slow-table", metavar="FILE", default=None, help="推論拖慢工具用小表（infer_slow.tsv：欄 tool、cores、copies、factor；工具類別 × 同時份數，份數之間線性內插，超過表的最大份數就停）取代固定倍數，8 核那一列用表裡 cores＝8 的列；"
                   "stored＝表目錄的 infer_slow.tsv；預設關，和 --infer-slow 不能同時給")
    p.add_argument("--infer-slow-segments", action="store_true", help="對照用，預設關。推論拖慢小表（--infer-slow-table）的 f_compile、f_startup、f_check 三欄也用：推論在跑時，編譯、啟動、計時之後的檢查三段另外乘各自的推論因子（份數之間線性內插，超過那一欄最後一個已知份數就停）；"
                   "只有四段倍數（--mult-scope segments）時可用；不開時這三段因子是 1")
    p.add_argument("--infer-slow-table-15", metavar="FILE", default=None, help="同上，15 核的推估列（表裡 cores＝15 的列；量到的值含工具與 server 共用 CPU 1–7，是這個估計前提「推論不占這 15 核」的上界）；預設關，和 --infer-slow-15 不能同時給")


def add_t208_args(p):
    p.add_argument("--solo15", metavar="FILE", default=None, help="15 核單獨重放的時長檔（欄 agent、round、seq、solo15_s；選填 run_start_s、timed_start_s、timed_end_s、tool、threads、cpus）；給了就不取 8 核的值，沒有 16 核那一列（存好的表由 REC/meta.json 的 solo_15_from_replay 自動帶 tools_solo15.tsv）")
    p.add_argument("--cap-timed", choices=["auto", "on", "off"], default="auto", help="計時段上限（值取 REC/meta.json 的 omp.cap_s）；auto＝omp8-loop 類（omp8-loop、omp8mem-loop、omp8comp-loop）開、其他 workload 關；on 需要單獨重放檔有 run_start_s、timed_start_s、timed_end_s")
    p.add_argument("--cap-call", choices=["auto", "on", "off"], default="auto", help="整個呼叫上限（值取 REC/meta.json 的 omp.call_limit_s，從執行開始起算）；auto＝omp8-loop 類開、其他關")
    p.add_argument("--mult-scope", choices=["auto", "call", "timed", "startup", "segments"], default="auto", help="倍數乘在哪一段。auto（預設）＝倍率表有四段欄就用四段（segments），沒有就整段乘（call）；segments＝四段（編譯、啟動、計時段、計時後檢查）各乘自己量到的倍數（omp8mem-loop、omp8comp-loop 用）；call＝整個呼叫（同 omp8-loop；omp8mem-loop、omp8comp-loop 的對照）；timed＝只乘計時段，編譯、啟動、計時之後的檢查照單獨時長；startup＝計時段乘表的倍數、啟動段乘量到的啟動倍數（--startup-table）、編譯與計時之後照 --outside-mult（都是敏感度選項；要單獨重放檔有 run_start_s、timed_start_s、timed_end_s）")
    p.add_argument("--startup-table", metavar="FILE", default=None, help="--mult-scope startup 用的啟動段倍數表（欄 tool、cores、copies、mult_startup；某工具在 copies 份同時跑時的啟動段時間 ÷ 單獨的啟動段時間）")
    p.add_argument("--outside-mult", choices=["one", "timed"], default="one", help="--mult-scope startup 時，編譯段與計時之後的段用倍數 1（one，預設）或和計時段同一個倍數（timed）")


def main():
    ap = argparse.ArgumentParser(description="逐步閉環模擬器")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("rules", help="規則核對")
    p.add_argument("--run", required=True)
    p.add_argument("--gap-ms", type=float, default=None, help="同一圈內相鄰 ubatch 的空檔上限；沒給＝題號以 omp_ 開頭的 workload 0.2、其餘 0.1")
    p.add_argument("--out")
    p = sub.add_parser("slots", help="由 steprec 對出每個請求的 slot，寫成 REC/slots.tsv")
    p.add_argument("--run", required=True)
    p.add_argument("--out")
    p = sub.add_parser("table", help="步時長表")
    p.add_argument("--ctx", default=CTX_DEFAULT, help="表依上下文（門檻 %d）分格的類別：D、DM、DMP 或 none（不分）；預設 DMP" % CTX_THR)
    p.add_argument("--run", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--from-s", type=float, default=None)
    p.add_argument("--to-s", type=float, default=None)
    p.add_argument("--stat", choices=["mean", "median"], default="mean")
    p = sub.add_parser("tabcheck", help="步時長表的核對")
    p.add_argument("--ctx", default=CTX_DEFAULT, help="表依上下文分格的類別：D、DM、DMP 或 none（不分）；預設 DMP")
    p.add_argument("--run", required=True)
    p.add_argument("--out")
    p = sub.add_parser("ctxcheck", help="表依上下文分格的核對（不分格的表（none）對 D／DM／DMP）")
    p.add_argument("--run", required=True)
    p.add_argument("--out")
    p = sub.add_parser("savetables", help="把一次 run 的表存到 tables/<agent 數>/<workload>/")
    p.add_argument("--run", required=True)
    p.add_argument("--workload", required=True)
    p.add_argument("--agents", type=int, required=True)
    p.add_argument("--manifest", help="這次量測用的題單（複製實際跑到的題目檔用）；verilog-loop、verilog-cpp-loop 必給（omp-loop 用 --solo-same-as-8，不用）")
    p.add_argument("--solo-same-as-8", action="store_true", help="omp-loop：15、16 核的單獨時長取 8 核單獨重放的值（--solo8），存進表目錄；不存題目檔與 calls/，不用 --manifest、--solo-from")
    p.add_argument("--suffix", default="", help="附在 workload 資料夾名後面的後綴，讓同一格的另一個變體並存：例如 -a4")
    p.add_argument("--out", help="預設：本程式旁的 tables/<agents>/<workload><suffix>")
    p.add_argument("--solo-from")
    p.add_argument("--overlap", help="verilog-loop、verilog-cpp-loop 必給")
    p.add_argument("--overlap-sleep15", metavar="FILE", default=None, help="omp8mem-loop、omp8comp-loop：E15s 的睡眠等待倍率表，存成表目錄的 overlap_sleep15.tsv（whatif 會多跑一列 E15s）；存表前先查結構")
    p.add_argument("--overlap-part8", metavar="FILE", default=None, help="omp8mem-loop、omp8comp-loop：8 核、條數合計 8 條的對照倍率表，存成表目錄的 overlap_part8.tsv（whatif 會多跑一列 Bp）；存表前先用 load_mult 檢查（只有 8 核列、threads 欄是 part(8, 份數)、涵蓋這個 run 的每一類工具）")
    p.add_argument("--states", help="overlap_states.tsv（依工具同時狀況的倍率）；給了就一起存進表目錄並用它驗證")
    p.add_argument("--solo8", help="8 核單獨重放的時長（8 核單獨重放的輸出）；verilog-loop、verilog-cpp-loop 必給")
    p.add_argument("--solo15", metavar="FILE", default=None, help="15 核單獨重放的時長檔（見 closed --solo15），存成表目錄的 tools_solo15.tsv；不用 --solo-same-as-8、--manifest、--solo-from")
    p.add_argument("--store-infer-table", metavar="FILE", default=None, help="推論拖慢小表（infer_slow.tsv，8 與 15 核的列都要有）存進表目錄；預設不開（closed／whatif 加 --infer-slow-table stored 才用）")
    p.add_argument("--phases-solo8", help="repo-loop：8 核單獨重放的分段檔（phases_solo8.tsv）；給了就用 cgroup 模型，不要 --overlap、--manifest、--solo8")
    p.add_argument("--phases-solo15", help="同上，15 核（一起存進表目錄，推估用）")
    p.add_argument("--tool-model-file", help="repo-loop 的 toolmodel.py")
    p.add_argument("--infer-slow", type=float, default=None, metavar="F", help="存表時做的「steprec 現建 vs 存好的表」閉環核對（也是 MANIFEST 的驗證摘要）用的 8 核推論拖慢倍數，同 closed 的 --infer-slow；沒給＝關")
    p.add_argument("--date", required=True, help="量測日期")
    p.add_argument("--note", action="append", help="寫進 MANIFEST 的備註（可重複）")
    p.add_argument("--commit", default="unknown", help="stepsim 的 commit")
    p.add_argument("--stat", choices=["mean", "median"], default="mean")
    p.add_argument("--ctx", default=CTX_DEFAULT)
    p = sub.add_parser("open", help="開環：到達時刻照錄，server 逐步排")
    p.add_argument("--ctx", default=CTX_DEFAULT, help="表依上下文分格的類別：D、DM、DMP 或 none（不分）；預設 DMP")
    p.add_argument("--req-latency-ms", type=float, default=0.0, help="請求送出（t_sent）到進 server 佇列的延遲，毫秒；預設 0")
    p.add_argument("--run")
    p.add_argument("--tables", help="存好的表目錄（裡面有 REC/）")
    p.add_argument("--workload", help="tables/<agents>/<workload>/ 的 workload 名")
    p.add_argument("--agents", type=int)
    p.add_argument("--out", required=True)
    p.add_argument("--stat", choices=["mean", "median"], default="mean")
    p.add_argument("--gap", choices=["mean", "median", "zero", "event"], default="event", help="兩步之間：event（預設；新請求的處理時間明列）、mean（依上一圈 decode 人數的平均）、median、zero")
    p.add_argument("--table-window", choices=["all", "first", "second"], default="all", help="步時長表用哪一段建（first/second ＝以 --split-s 切開的前/後半）")
    p.add_argument("--split-s", type=float, default=690.0)
    p.add_argument("--w2-rounds", help="TSV 檔（欄 agent、round、dec_est_s、dec_meas_s）：把這些逐輪 decode 值並列寫進 open_rounds.tsv")
    p.add_argument("--eval-from", type=float, default=None, help="逐輪比較只算 t_sent ≥ 這個秒數的請求（模擬仍跑全部）")
    p.add_argument("--eval-to", type=float, default=None)
    p = sub.add_parser("whatif", help="外接裝置接手 decode、CPU 只做其他工作時的整體加速推估")
    p.add_argument("--run")
    p.add_argument("--tables", help="存好的表目錄（裡面有 REC/）")
    p.add_argument("--workload", help="tables/<agents>/<workload>/ 的 workload 名")
    p.add_argument("--agents", type=int)
    p.add_argument("--out", required=True)
    p.add_argument("--solo-from", help="solo 欄是空的時，從這個錄製（含重放的 solo 時間）補")
    p.add_argument("--solo-same-as-8", action="store_true", help="omp-loop：15、16 核的單獨時長用 8 核單獨重放的值（存好的表由 REC/meta.json 自動帶）")
    p.add_argument("--overlap", help="overlap.tsv（同時份數倍率；要有 15 與 16 核，omp-loop 只有 8 與 15 核，沒有 16 核那一列）；用存好的表時可省")
    p.add_argument("--states", help="overlap_states.tsv；沒給就用表目錄裡的（有的話）")
    p.add_argument("--mult-mode", choices=["state", "total"], default="state", help="state＝依工具同時狀況查倍率（有狀況表時）；total＝依總份數查倍率")
    p.add_argument("--solo8", help="8 核單獨重放的時長；沒給就用表目錄的 tools_solo8.tsv")
    p.add_argument("--decode-table", help="外部給的 decode 時間表 TSV（欄 k、ms、選填 ctx）；沒給就維持原系統的表")
    p.add_argument("--tool-model", choices=["mult", "cgroup"], default="mult", help="工具進度模型；repo-loop 用 cgroup（任務時間由每次呼叫的單獨量算，不讀倍率表）")
    p.add_argument("--tool-model-file", help="--tool-model cgroup 用的 toolmodel.py")
    p.add_argument("--phases-solo8", help="--tool-model cgroup 用：8 核單獨重放的分段檔；沒給就用表目錄的 REC/phases_solo8.tsv")
    p.add_argument("--phases-solo15", help="同上，15 核（推估列用）")
    p.add_argument("--decode-benefit-note", default=None, metavar="TEXT", help="omp8mem-loop、omp8comp-loop：寫進 whatif_summary.txt 的一行，說明 decode 釋放記憶體頻寬的好處沒有算進去、約多大；只在推論拖慢關著時印（開著的列不是「沒算進去」，那時給了也不印）")
    p.add_argument("--overlap-part8", metavar="FILE", default=None, help="omp8mem-loop、omp8comp-loop：8 核、條數合計 8 條的對照倍率表（omp8_tables.py --cores 8 --config8 part）；給了（或表目錄有 overlap_part8.tsv）且 run 用共用佇列，就多跑一列 Bp，並把加速比拆成合計／只換配置／只換核數")
    p.add_argument("--overlap-sleep15", metavar="FILE", default=None, help="omp8mem-loop、omp8comp-loop：「15 核共用、每工具固定 15 條、睡眠等待」倍率表（omp8_tables.py --cores 15 --k1 measured）；給了（或表目錄有 overlap_sleep15.tsv）就多跑一列 E15s，和 E15 並列")
    p.add_argument("--stat", choices=["mean", "median"], default="mean")
    p.add_argument("--gap", choices=["mean", "median", "zero", "event"], default="event")
    p.add_argument("--ctx", default=CTX_DEFAULT)
    add_infer_args(p)
    add_t208_args(p)
    p = sub.add_parser("closed", help="閉環：下一個請求在上一個請求與它的工具做完之後才送")
    p.add_argument("--ctx", default=CTX_DEFAULT, help="表依上下文分格的類別：D、DM、DMP 或 none（不分）；預設 DMP")
    p.add_argument("--req-latency-ms", type=float, default=0.0, help="請求送出（t_sent）到進 server 佇列的延遲，毫秒；預設 0")
    p.add_argument("--run")
    p.add_argument("--tables", help="存好的表目錄（裡面有 REC/）")
    p.add_argument("--workload", help="tables/<agents>/<workload>/ 的 workload 名")
    p.add_argument("--agents", type=int)
    p.add_argument("--out", required=True)
    p.add_argument("--tasks", choices=["original", "solo8", "solo15", "solo16"], default="solo8", help="預設 solo8：驗證用 8 核")
    p.add_argument("--solo8", help="8 核單獨重放的時長（8 核單獨重放的輸出）；沒給就用表目錄的 tools_solo8.tsv")
    p.add_argument("--solo-from", help="solo 欄是空的時，從這個錄製（含重放的 solo 時間）補，同 loopsim")
    p.add_argument("--solo-same-as-8", action="store_true", help="omp-loop：15、16 核的單獨時長用 8 核單獨重放的值（存好的表由 REC/meta.json 自動帶）")
    p.add_argument("--overlap", help="overlap.tsv（同時份數倍率）")
    p.add_argument("--states", help="overlap_states.tsv；沒給就用表目錄裡的（有的話）")
    p.add_argument("--mult-mode", choices=["state", "total"], default="state", help="state＝依工具同時狀況查倍率（有狀況表時）；total＝依總份數查倍率")
    p.add_argument("--tool-model", choices=["mult", "cgroup"], default="mult", help="工具進度模型：mult＝倍率表（預設）；cgroup＝容器平分核、重建／測試兩段（repo-loop；要 --phases-solo）")
    p.add_argument("--tool-model-file", help="--tool-model cgroup 用的 toolmodel.py")
    p.add_argument("--phases-solo", help="--tool-model cgroup 用：這次 run 每個工具呼叫在該核數單獨重放的量（REC/phases_solo8.tsv 或 15）")
    p.add_argument("--stat", choices=["mean", "median"], default="mean")
    p.add_argument("--gap", choices=["mean", "median", "zero", "event"], default="event", help="兩步之間：event（預設；新請求的處理時間明列）、mean（依上一圈 decode 人數的平均）、median、zero")
    p.add_argument("--table-window", choices=["all", "first", "second"], default="all")
    p.add_argument("--split-s", type=float, default=690.0)
    p.add_argument("--client-gap", type=float, default=0.0, help="上一個請求（或工具）做完到下一個請求送出的秒數（預設 0，同 loopsim）")
    p.add_argument("--mult-cores", type=int, default=None, help="同時份數倍率用哪一欄核數的表（15、16 或 8）；預設與 --tasks 的核數相同")
    add_infer_args(p)
    add_t208_args(p)
    a = ap.parse_args()
    if getattr(a, "ctx", None) is not None:
        a.ctx = "" if a.ctx.lower() in ("none", "") else a.ctx.upper()
        if set(a.ctx) - set("DMP"):
            sys.exit("--ctx must be none or a combination of D, M, P")
    try:
        if a.cmd == "savetables":
            cmd_savetables(a)
        elif a.cmd == "whatif":
            cmd_whatif(a)
        elif a.cmd == "closed":
            cmd_closed(a)
        elif a.cmd == "open":
            cmd_open(a)
        elif a.cmd == "rules":
            cmd_rules(a)
        elif a.cmd == "slots":
            cmd_slots(a)
        elif a.cmd == "table":
            cmd_table(a)
        elif a.cmd == "tabcheck":
            cmd_tabcheck(a)
        elif a.cmd == "ctxcheck":
            cmd_ctxcheck(a)
    except FileNotFoundError as e:
        msg = "file not found: %s" % e.filename
        if os.path.basename(str(e.filename)) == "steprec.txt":
            msg += " (this command needs the original recording, which is not in this repository)"
        sys.exit(msg)


if __name__ == "__main__":
    main()
