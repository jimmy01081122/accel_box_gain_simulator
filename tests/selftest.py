#!/usr/bin/env python3
"""Self-test of the simulator repository (stdlib only, Python 3.8+).

    python3 -B -I tests/selftest.py            # quick: three cells, about 20 seconds
    python3 -B -I tests/selftest.py --full     # every cell of the default list (about 3 minutes)

What it checks, using only the stored tables and outputs in this repository (offline):

  A. Reproduction: the simulator is rerun on a stored table and its output files are compared byte for byte with the
     output files stored next to the table (tables/N/WORKLOAD/verify*/). Only the stored folders that the program reproduces
     are compared (listed below); the other stored folders are not compared: the *_steprec folders need the recorder's step
     file (not in this repository); the real-project folders differ slightly from a rerun; verify/closed_* and verify/open_* of the
     Verilog and C++ cells were produced without the new-conversation-break rule and do not match a rerun (verify_break_rule/
     holds the outputs with the rule); verify/closed15_stored of the OpenMP cells reproduces but is not compared.
  B. Results table: for each cell the interface (boxsim_api.run, default options) is run and the numbers it returns are compared
     with the table results/speedup_15core.tsv at the precision printed there (times 0.1 s, errors 0.01 %,
     speedups 0.001).
  C. Interface behaviour: a wrong cell, option or value returns ok=False with a message and runs nothing; a decode table with a
     non-numeric value is refused with a one-line message (no traceback).
  C2. Command line of boxsim_api.py: bad arguments (no '=', repeated or empty --out, repeated key, bad value) give a one-line message and a
     non-zero exit code, never a traceback and never a silently ignored argument.
  D. Documentation: every column named in docs/TABLES.md exists in the header of the file it is documented for.

Exit code 0 = everything passed. Output: one line per check, then a summary.
"""
import argparse
import csv
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import boxsim_api as api  # noqa: E402

STEPSIM = os.path.join(ROOT, 'stepsim.py')
TABLES = os.path.join(ROOT, 'tables')
TABLE_FILE = os.path.join(ROOT, 'results', 'speedup_15core.tsv')

# stored outputs the program reproduces byte for byte: (workload, agents, stored sub folder, command)
REPRO = []
for _wl in ('omp-loop', 'omp8-loop', 'omp8mem-loop', 'omp8comp-loop', 'omp8mem-byproblem', 'omp8comp-byproblem'):
    for _n in (4, 8, 16, 32):
        REPRO.append((_wl, _n, 'verify/closed_stored', 'closed'))
        REPRO.append((_wl, _n, 'verify/open_stored', 'open'))
for _wl, _ns in (('verilog-cpp-loop', (4, 8)), ('verilog-loop', (4,))):
    for _n in _ns:
        REPRO.append((_wl, _n, 'verify_break_rule/closed_original', 'closed'))
        REPRO.append((_wl, _n, 'verify_break_rule/closed_solo8', 'closed'))
        REPRO.append((_wl, _n, 'verify_break_rule/open', 'open'))
QUICK_REPRO = {('omp8comp-loop', 4), ('verilog-cpp-loop', 4), ('omp-loop', 4)}
QUICK_TABLE = {'verilog-cpp-loop/4', 'omp8comp-loop/4', 'repo-loop/4'}


def sh(args):
    return subprocess.run([sys.executable, '-B', '-I', STEPSIM] + args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          universal_newlines=True, cwd=ROOT)


def check_repro(job, tmp):
    wl, n, sub, cmd = job
    name = 'reproduce %s/%d %s' % (wl, n, sub)
    tdir = os.path.join(TABLES, str(n), wl)
    stored = os.path.join(tdir, sub)
    if not os.path.isdir(stored):
        return name, False, 'stored folder missing: %s' % sub
    out = os.path.join(tmp, 'repro_%s_%d_%s' % (wl, n, sub.replace('/', '_')))
    args = [cmd, '--tables', tdir, '--out', out]
    if cmd == 'closed':
        with open(os.path.join(stored, 'closed_summary.txt'), encoding='utf-8') as f:
            m = re.search(r'tasks (\w+)', f.readline())
        args += ['--tasks', m.group(1) if m else 'original']
    r = sh(args)
    if r.returncode:
        return name, False, 'simulator exit %d: %s' % (r.returncode, r.stdout.strip()[-200:])
    bad = []
    files = sorted(os.listdir(stored))
    for fn in files:
        p = os.path.join(out, fn)
        if not os.path.isfile(p):
            bad.append(fn + ' (not written)')
            continue
        with open(p, 'rb') as a, open(os.path.join(stored, fn), 'rb') as b:
            if a.read() != b.read():
                bad.append(fn + ' (differs)')
    return name, not bad, ('%d files identical' % len(files)) if not bad else ', '.join(bad)


def fmt(x, nd, sign=False):
    return ('%+.' + str(nd) + 'f') % x if sign else ('%.' + str(nd) + 'f') % x


def check_table(row, tmp):
    wl, n = row['workload'], int(row['agents'])
    cell = '%s/%d' % (wl, n)
    name = 'results table %s' % cell
    res = api.run(cell, {}, os.path.join(tmp, 'api_%s_%d' % (wl, n)))
    if not res['ok']:
        return name, False, res['error']
    r = {x['name']: x for x in res['rows']}
    if not all(k in r for k in ('measured', 'sim8', 'sim15')):
        return name, False, 'rows missing: %s' % list(r)
    got = {
        'measured_8core_s': fmt(r['measured']['total_s'], 1),
        'sim_8core_s': fmt(r['sim8']['total_s'], 1),
        'sim_error_pct': fmt(res['validation_error_pct'], 2, True),
        'sim_15core_s': fmt(r['sim15']['total_s'], 1),
        'speedup_15core': fmt(res['speedup_total'], 3),
        'measured_task_s': fmt(r['measured']['task_s'], 1),
        'sim_8core_task_s': fmt(r['sim8']['task_s'], 1),
        'task_error_pct': fmt((r['sim8']['task_s'] / r['measured']['task_s'] - 1) * 100, 2, True),
        'sim_15core_task_s': fmt(r['sim15']['task_s'], 1),
        'task_speedup_15core': fmt(res['speedup_tasks'], 3),
    }
    bad = ['%s: got %s, table %s' % (k, v, row[k]) for k, v in got.items() if v != row[k].strip()]
    return name, not bad, ('%d numbers equal the table' % len(got)) if not bad else '; '.join(bad)


def check_errors(tmp):
    out = []
    cells = api.list_cells()
    out.append(('interface lists cells', len(cells) > 0 and all('options' in c and 'agents' in c for c in cells), '%d cells' % len(cells)))
    cid = cells[0]['id']
    for label, args in (('unknown cell', ('nope/4', {})), ('unknown option', (cid, {'no_such_option': 1})), ('bad value', (cid, {'task_cores': 9})),
                        ('missing decode table file', (cid, {'ext_decode_table': os.path.join(tmp, 'does_not_exist.tsv')}))):
        r = api.run(args[0], args[1], os.path.join(tmp, 'err'))
        out.append(('interface refuses: ' + label, r['ok'] is False and bool(r['error']), r['error']))
    return out


def check_tables_doc():
    import fnmatch
    name = 'docs/TABLES.md names only real columns'
    path = os.path.join(ROOT, 'docs', 'TABLES.md')
    if not os.path.isfile(path):
        return name, False, 'docs/TABLES.md missing'
    heads = {}                               # relative file name inside a cell folder -> set of header columns over all cells
    for n in os.listdir(TABLES):
        for wl in os.listdir(os.path.join(TABLES, n)):
            base = os.path.join(TABLES, n, wl)
            for d, dirs, files in os.walk(base):
                rel_d = os.path.relpath(d, base)
                if rel_d.startswith('verify') or 'ctest_logs' in rel_d:
                    dirs[:] = []
                    continue
                for fn in files:
                    if fn.endswith('.tsv'):
                        with open(os.path.join(d, fn), encoding='utf-8') as f:
                            heads.setdefault(os.path.normpath(os.path.join(rel_d, fn)), set()).update(f.readline().rstrip('\n').split('\t'))
    bad, nrow, files_cur, in_table = [], 0, [], False
    with open(path, encoding='utf-8') as f:
        for line in f:
            if line.startswith('### '):
                files_cur = re.findall(r'`([^`]+\.tsv)`', re.split(r' \(|:', line)[0])
                in_table = False
                continue
            if line.startswith('| column |'):
                in_table = True
                continue
            m = re.match(r'\| `([^`]+)` \|', line)
            if in_table and m and files_cur:
                nrow += 1
                col = m.group(1)
                cols = set()
                for pat in files_cur:
                    for rel, hs in heads.items():
                        if fnmatch.fnmatch(rel, pat) or rel == pat:
                            cols |= hs
                if not cols:
                    bad.append('no file matches %s' % ' / '.join(files_cur))
                elif col not in cols:
                    bad.append('%s: column %s not in the header' % (' / '.join(files_cur), col))
            elif not line.startswith('|'):
                in_table = False
    bad = sorted(set(bad))
    return name, (not bad and nrow > 0), ('%d documented columns found in the headers' % nrow) if not bad else '; '.join(bad[:6])


def check_cli(tmp):
    import contextlib
    import io
    cell = api.list_cells()[0]['id']
    cases = [(['list', 'foo'], 2), (['run', cell, 'tc8'], 2), (['run', cell, '--out'], 2), (['run', cell, '--out='], 2),
             (['run', cell, '--out', 'a', '--out=b'], 2), (['run', cell, 'task_cores=8', 'task_cores=15'], 2), (['run'], 2),
             (['run', cell, 'task_cores=abc'], 1), (['run', cell, 'ext_decode_table='], 1), (['run', 'nope/4'], 1)]
    bad = []
    for args, want in cases:
        o, e = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(o), contextlib.redirect_stderr(e):
            rc = api.main(args)
        if rc != want or 'Traceback' in e.getvalue() + o.getvalue() or not e.getvalue().strip():
            bad.append('%s -> rc %s (want %d)' % (' '.join(args), rc, want))
    return 'command line refuses bad arguments with a message and a non-zero exit code', not bad, ('%d cases' % len(cases)) if not bad else '; '.join(bad)


def check_missing_inputs(tmp):
    """commands that need the original recording, and a mistyped command: one message and a non-zero exit code, no traceback"""
    tm = os.path.join(ROOT, 'toolmodels', 'cgroup', 'toolmodel.py')
    cell = os.path.join(TABLES, '4', 'omp8comp-loop')
    jobs = [('stepsim rules', [STEPSIM, 'rules', '--run', cell, '--out', os.path.join(tmp, 'mi_rules')], 'steprec.txt'),
            ('stepsim table', [STEPSIM, 'table', '--run', cell, '--out', os.path.join(tmp, 'mi_table')], 'steprec.txt'),
            ('toolmodel report', [tm, 'report', os.path.join(tmp, 'mi_tm')], 'multi-mix.tsv'),
            ('toolmodel mistyped command', [tm, 'reprt'], 'unknown command')]
    os.makedirs(os.path.join(tmp, 'mi_tm'), exist_ok=True)
    bad = []
    for name, argv, word in jobs:
        r = subprocess.run([sys.executable, '-B', '-I'] + argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, cwd=ROOT)
        err = r.stderr
        if r.returncode == 0 or 'Traceback' in err + r.stdout or word not in err or len(err.strip().splitlines()) != 1:
            bad.append('%s -> rc %s: %s' % (name, r.returncode, err.strip()[-120:]))
    return 'commands that need the original recording end with one message and a non-zero exit code', not bad, ('%d cases' % len(jobs)) if not bad else '; '.join(bad)


def check_bad_decode_table(tmp):
    name = 'interface refuses a decode table with a non-numeric value in one line'
    path = os.path.join(tmp, 'bad_decode.tsv')
    with open(path, 'w', encoding='utf-8') as f:
        f.write('k\tms\n1\tabc\n')
    cell = api.list_cells()[0]['id']
    r = api.run(cell, {'ext_decode_table': path}, os.path.join(tmp, 'baddec'))
    err = r.get('error') or ''
    return name, r['ok'] is False and 'decode table' in err and 'Traceback' not in err, err.strip().splitlines()[-1][:160] if err else 'no error'


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument('--quick', action='store_true', help='three cells (default)')
    g.add_argument('--full', action='store_true', help='every cell of the default list')
    ap.add_argument('--jobs', type=int, default=min(6, os.cpu_count() or 2), help='parallel simulator runs')
    ap.add_argument('--keep', action='store_true', help='keep the output folder (printed at the end)')
    a = ap.parse_args()
    full = a.full
    t0 = time.time()
    if not os.path.isfile(TABLE_FILE):
        print('FAIL results table missing: %s' % TABLE_FILE)
        return 1
    with open(TABLE_FILE, newline='', encoding='utf-8') as f:
        trows = [r for r in csv.DictReader(f, delimiter='\t')]
    tmp = tempfile.mkdtemp(prefix='boxsim_selftest_')
    results = []
    try:
        repro = [j for j in REPRO if full or (j[0], j[1]) in QUICK_REPRO]
        trows = [r for r in trows if full or ('%s/%s' % (r['workload'], r['agents'])) in QUICK_TABLE]
        with ThreadPoolExecutor(max(1, a.jobs)) as ex:
            fa = [ex.submit(check_repro, j, tmp) for j in repro]
            fb = [ex.submit(check_table, r, tmp) for r in trows]
            results += [f.result() for f in fa] + [f.result() for f in fb]
        results += check_errors(tmp)
        results.append(check_bad_decode_table(tmp))
        results.append(check_cli(tmp))
        results.append(check_missing_inputs(tmp))
        results.append(check_tables_doc())
    finally:
        if a.keep:
            print('output kept in', tmp)
        else:
            shutil.rmtree(tmp, ignore_errors=True)
    bad = 0
    for name, ok, detail in results:
        print('%s %s: %s' % ('PASS' if ok else 'FAIL', name, detail))
        bad += 0 if ok else 1
    print('%s: %d checks, %d failed, %.0f s (%s mode)' % ('SELFTEST FAILED' if bad else 'SELFTEST PASSED', len(results), bad, time.time() - t0, 'full' if full else 'quick'))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
