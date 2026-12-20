#!/usr/bin/env python3
"""boxsim_api.py - the programmatic interface of the accel-box simulator (stdlib only, Python 3.8+).

The terminal and any other front end call only this module. It runs stepsim.py (the simulator) on the stored tables
under tables/ next to this file and returns plain numbers; it never edits the tables.

    import boxsim_api as api
    cells = api.list_cells()                       # what can be run, and the options of each cell
    res = api.run('omp8comp-loop/16', {'task_cores': 'both'}, out_dir='out/demo')
    print(res['ok'], res['validation_error_pct'], res['speedup_total'])

See docs/API.md for every field. Numbers are estimates of a simulator checked against one recording per cell
(validation_error_pct is that check); the 15-core rows have no measured counterpart.
"""
import csv
import json
import os
import re
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
TABLES = os.path.join(ROOT, 'tables')
STEPSIM = os.path.join(ROOT, 'stepsim.py')
TIMELINE_SVG = os.path.join(ROOT, 'timeline_svg.py')
CGROUP_MODEL = os.path.join(ROOT, 'toolmodels', 'cgroup', 'toolmodel.py')
API_VERSION = 1

# workload name -> (family, plain-language title, is_default_listed). family: 'mult' = multiplier-table tool model,
# 'cgroup' = container-share tool model (real-project builds; tool times come from per-call solo phases).
WORKLOADS = {
    'verilog-loop': ('mult', 'Verilog problems only', True),
    'verilog-cpp-loop': ('mult', 'Mixed problem set: Verilog + C++', True),
    'repo-loop': ('cgroup', 'Real-project build and test', True),
    'verilog-cpp-loop-mb32': ('mult', 'Mixed problem set: Verilog + C++, token threshold 32 instead of 33 (variant)', False),
    'repo-loop-a4': ('cgroup', 'Real-project build and test, recording with one build configuration per call (variant)', False),
    'omp-loop': ('mult', 'OpenMP numeric tasks', True),
    'omp8-loop': ('mult', 'Mixed OpenMP set, 22 problems', True),
    'omp8mem-loop': ('mult', 'Memory-bound OpenMP tasks (mixed set, memory type)', True),
    'omp8comp-loop': ('mult', 'Compute-bound OpenMP tasks (mixed set, compute type)', True),
    'omp8mem-byproblem': ('mult', 'Memory-bound tasks, per-problem multiplier tables (comparison data)', False),
    'omp8comp-byproblem': ('mult', 'Compute-bound tasks, per-problem multiplier tables (comparison data)', False),
}
INFER_TABLE_WORKLOADS = ('omp8mem-loop', 'omp8comp-loop')   # the default setting applies the stored inference slowdown table (option inference_table)
ROW_LABELS = {
    'measured': 'original system, as recorded',
    'sim8': '8-core tasks, simulated (the validation row; the simulator takes problems from the shared queue)',
    'sim15': '15-core tasks, simulated (estimate)',
    'sim8_recorded_order': '8-core tasks, simulated, problems in the recorded order (second validation view)',
    'control8': '8-core tasks with the 15-thread-budget layout (control row for the split)',
}


def _cell_dir(agents, workload):
    return os.path.join(TABLES, str(agents), workload)


def _titles(workload, agents):
    fam, title, _ = WORKLOADS.get(workload, ('mult', workload, True))
    return '%s, %d agents' % (title, agents)


def _has(path, name):
    return os.path.isfile(os.path.join(path, name))


def _infer_cols(path):
    p = os.path.join(path, 'infer_slow.tsv')
    if not os.path.isfile(p):
        return ()
    with open(p, encoding='utf-8') as f:
        h = f.readline().rstrip('\n').split('\t')
    return tuple(c for c in ('f_compile', 'f_startup', 'f_check') if c in h)


def _options_for(workload, tdir):
    fam = WORKLOADS.get(workload, ('mult',))[0]
    o = {
        'task_cores': {'values': [8, 15, 'both'], 'default': 'both',
                       'help': '8 = validation only (replay the recording with 8-core task times), 15 = estimate only, both = both'},
        'ext_decode_table': {'type': 'file', 'default': None,
                             'help': 'path of a decode time table (columns k, ms, optional ctx; see ext_decode_table_TEMPLATE.tsv); none = the original system\'s table'},
    }
    if _has(tdir, 'overlap_sleep15.tsv'):
        o['config15'] = {'values': ['shared', 'sleep'], 'default': 'shared',
                         'help': 'shared = 15 threads in total shared out over the running tools; sleep = every tool 15 threads, sleep-wait'}
    if _has(tdir, 'infer_slow.tsv') and workload in INFER_TABLE_WORKLOADS:
        o['inference_table'] = {'values': ['on', 'off'], 'default': 'on',
                                'help': 'on = the measured inference slowdown of the tools is applied to the 8-core rows (default); off = tool-only comparison'}
        if _infer_cols(tdir) == ('f_compile', 'f_startup', 'f_check'):
            o['infer_segments'] = {'values': ['off', 'on'], 'default': 'off',
                                   'help': 'comparison only: also apply the inference factors of the compile, start-up and check segments'}
    if workload == 'omp-loop':
        o['infer_slow'] = {'values': [None, 1.21], 'default': None, 'help': 'fixed inference slowdown factor on the 8-core rows (comparison only; the default is none)'}
    return o


def list_cells(all=False):
    """-> list of {id, agents, workload, title, family, options, in_default_list}. all=True also lists comparison/variant cells."""
    out = []
    if not os.path.isdir(TABLES):
        return out
    for n in sorted((int(d) for d in os.listdir(TABLES) if d.isdigit())):
        for wl in sorted(os.listdir(os.path.join(TABLES, str(n)))):
            tdir = _cell_dir(n, wl)
            if not os.path.isdir(tdir) or not _has(tdir, 'step_table.json'):
                continue
            fam, _t, listed = WORKLOADS.get(wl, ('mult', wl, True))
            if not listed and not all:
                continue
            out.append({'id': '%s/%d' % (wl, n), 'agents': n, 'workload': wl, 'title': _titles(wl, n), 'family': fam,
                        'options': _options_for(wl, tdir), 'in_default_list': listed})
    out.sort(key=lambda c: (list(WORKLOADS).index(c['workload']) if c['workload'] in WORKLOADS else 99, c['agents']))
    return out


def _find_cell(cell):
    if isinstance(cell, dict):
        cell = cell.get('id') or '%s/%s' % (cell['workload'], cell['agents'])
    for c in list_cells(all=True):
        if c['id'] == cell:
            return c
    return None


# ---------------------------------------------------------------- parsing of the simulator's summaries
def _read(p):
    with open(p, encoding='utf-8') as f:
        return f.read()


def _parse_closed(text):
    """closed_summary.txt -> {'a': {...}, 'b': {...}}; (a) = the recorded problem order, (b) = the simulator takes problems from the shared queue"""
    head, _, tail = text.partition('shared queue (b)')
    out = {}
    for name, part in (('a', head), ('b', tail)):
        r = {}
        m = re.search(r'all problems done[^:]*: original ([\d.]+) s, simulated ([\d.]+) s \(([+-][\d.]+)%\)', part)
        if not m:
            continue
        r['total'] = (float(m.group(1)), float(m.group(2)), float(m.group(3)))
        for k in ('prefill', 'decode', 'tasks'):
            m = re.search(r'^\s*%s\s+agent-seconds: original\s+([\d.]+), simulated\s+([\d.]+) \(([+-][\d.]+)%%\)' % k, part, re.M)
            if m:
                r[k] = (float(m.group(1)), float(m.group(2)), float(m.group(3)))
        out[name] = r
    return out


def _parse_whatif(text):
    """whatif_summary.txt -> {row: {label, total, prefill, decode, tasks}}"""
    rows, cur = {}, None
    for line in text.splitlines():
        m = re.match(r'^  \[(\w+)\]\s*(.*)$', line)
        if m:
            cur = rows.setdefault(m.group(1), {'label': m.group(2).strip()})
            continue
        if cur is None:
            continue
        m = re.match(r'\s+all problems done: ([\d.]+) s', line)
        if m:
            cur['total'] = float(m.group(1))
        m = re.match(r'\s+agent-seconds: prefill ([\d.]+) .*?decode ([\d.]+) .*?tasks ([\d.]+) ', line)
        if m:
            cur['prefill'], cur['decode'], cur['tasks'] = (float(x) for x in m.groups())
    return rows


# ---------------------------------------------------------------- running the simulator
def _env():
    """environment of the child processes: STEPSIM_RULES (it selects which batching rules the simulator applies) is removed so that it cannot change the numbers"""
    return {k: v for k, v in os.environ.items() if k != 'STEPSIM_RULES'}


def _stepsim(args, log):
    cmd = [sys.executable, '-B', '-I', STEPSIM] + args
    with open(log, 'w', encoding='utf-8') as f:
        p = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, cwd=ROOT, env=_env())
    return p.returncode


def _tail(log, n=6):
    try:
        return ''.join(_read(log).splitlines(True)[-n:]).strip()
    except OSError:
        return ''


def _infer_args(workload, opts, tdir):
    a = []
    if workload in INFER_TABLE_WORKLOADS and opts.get('inference_table', 'on') == 'on' and _has(tdir, 'infer_slow.tsv'):
        a += ['--infer-slow-table', 'stored']
        if opts.get('infer_segments', 'off') == 'on':
            a += ['--infer-slow-segments']
    if workload == 'omp-loop' and opts.get('infer_slow'):
        a += ['--infer-slow', str(opts['infer_slow'])]
    return a


def _cgroup_args(tdir, cores=None):
    a = ['--tool-model', 'cgroup', '--tool-model-file', CGROUP_MODEL]
    if cores is not None:
        a += ['--phases-solo', os.path.join(tdir, 'REC', 'phases_solo%d.tsv' % cores)]
    return a


def _cut_problems(tdir):
    """problems the recording cut (REC/requests.tsv column cut = 1): they do not count towards the total time (real-project builds)"""
    p = os.path.join(tdir, 'REC', 'requests.tsv')
    if not os.path.isfile(p):
        return set()
    with open(p, newline='', encoding='utf-8') as f:
        return {r['problem'] for r in csv.DictReader(f, delimiter='\t', quoting=csv.QUOTE_NONE) if r.get('cut') == '1'}


def _measured_total_cut(tdir, cut):
    """recorded total time of a real-project cell: the last request or tool end among the problems that were not cut"""
    def rd(name):
        with open(os.path.join(tdir, 'REC', name), newline='', encoding='utf-8') as f:
            return list(csv.DictReader(f, delimiter='\t', quoting=csv.QUOTE_NONE))
    reqs, tools = rd('requests.tsv'), rd('tools.tsv')
    prob = {(r['agent'], r['round']): r['problem'] for r in reqs}
    ev = [(r['problem'], float(r['t_done'])) for r in reqs]
    ev += [(prob.get((r['agent'], r['round'])), float(r['t_end'])) for r in tools]
    return max(t for p, t in ev if p not in cut)


def _timeline_total(path, cut):
    best = 0.0
    with open(path, newline='', encoding='utf-8') as f:
        for r in csv.DictReader(f, delimiter='\t', quoting=csv.QUOTE_NONE):
            if r['problem'] not in cut:
                best = max(best, float(r['t_end']))
    return best


def run(cell, options=None, out_dir=None):
    """Run one cell. -> dict (see docs/API.md). Never raises: a wrong cell, option, value, file or simulator failure gives {'ok': False, 'error': ...}."""
    t0 = time.time()
    try:
        if out_dir is None:                  # one folder per cell, so that runs of different cells do not overwrite each other
            cid = cell.get('id') if isinstance(cell, dict) else cell
            out_dir = os.path.join('out', str(cid).replace('/', '_'))
        res = _run(cell, options, out_dir)
    except (OSError, KeyError, ValueError, TypeError, AttributeError, ZeroDivisionError) as e:
        res = _new_result()
        res['error'] = '%s: %s' % (type(e).__name__, e)
    if res.get('seconds') is None:
        res['seconds'] = round(time.time() - t0, 2)
    return res


CUT_NOTE = 'total time of a real-project cell leaves out the problems the recording cut (the totals of results/speedup_15core.tsv do the same)'


def _note(res, text):
    if text not in res['notes']:
        res['notes'].append(text)


def _new_result():
    return {'ok': False, 'error': None, 'cell': None, 'options': None, 'rows': [], 'validation': {}, 'validation_error_pct': None,
            'speedup_total': None, 'speedup_tasks': None, 'split': None, 'files': {}, 'notes': [], 'seconds': None, 'api_version': API_VERSION}


def _run(cell, options, out_dir):
    t0 = time.time()
    res = _new_result()
    if options is not None and not isinstance(options, dict):
        res['error'] = 'options must be a dict (or None), got %s' % type(options).__name__
        return res
    c = _find_cell(cell)
    if c is None:
        res['error'] = 'unknown cell %r (see list_cells(all=True))' % (cell,)
        return res
    res['cell'] = c['id']
    spec = c['options']
    opts = {k: v['default'] for k, v in spec.items()}
    for k, v in (options or {}).items():
        if k not in spec:
            res['error'] = 'option %r is not available for this cell (available: %s)' % (k, ', '.join(sorted(spec)))
            return res
        if 'values' in spec[k] and v not in spec[k]['values']:
            res['error'] = 'option %s: %r is not one of %s' % (k, v, spec[k]['values'])
            return res
        opts[k] = v
    if opts.get('ext_decode_table') == '':
        res['error'] = 'ext_decode_table is empty: give a file name, or leave the option out (none = the original system\'s table)'
        return res
    if opts.get('ext_decode_table') and not os.path.isfile(opts['ext_decode_table']):
        res['error'] = 'ext_decode_table: file not found: %s' % opts['ext_decode_table']
        return res
    res['options'] = opts
    if opts.get('task_cores') == 8:           # the validation row never uses these
        for k in ('ext_decode_table', 'config15'):
            if k in spec and opts.get(k) != spec[k]['default']:
                res['notes'].append('option %s has no effect with task_cores=8 (it only changes the 15-core estimate)' % k)
    wl, n, fam = c['workload'], c['agents'], c['family']
    tdir = _cell_dir(n, wl)
    out = os.path.abspath(out_dir)
    try:
        os.makedirs(out, exist_ok=True)
    except OSError as e:
        res['error'] = 'out_dir cannot be used: %s' % e
        return res
    if fam == 'cgroup' and not os.path.isfile(CGROUP_MODEL):
        res['error'] = 'the container-share tool model is missing: %s' % CGROUP_MODEL
        return res
    infer = _infer_args(wl, opts, tdir)
    cores = opts['task_cores']
    rows, files = {}, {'summary': [], 'timelines': [], 'svg': {}}
    try:
        measured, closed_q = None, None
        if cores in (8, 'both'):                      # validation: replay the recording with 8-core task times
            d = os.path.join(out, 'closed_solo8')
            args = ['closed', '--tables', tdir, '--tasks', 'solo8', '--out', d] + infer + (_cgroup_args(tdir, 8) if fam == 'cgroup' else [])
            if _stepsim(args, d + '.log') != 0:
                res['error'] = 'stepsim closed failed: ' + _tail(d + '.log')
                return res
            cl = _parse_closed(_read(os.path.join(d, 'closed_summary.txt')))
            if 'a' not in cl:
                res['error'] = 'could not read closed_summary.txt'
                return res
            a = cl['a']
            measured = {k: a[k][0] for k in ('total', 'prefill', 'decode', 'tasks') if k in a}
            rows['sim8_recorded_order'] = {k: a[k][1] for k in ('total', 'prefill', 'decode', 'tasks') if k in a}
            q = cl.get('b') if cl.get('b') and 'total' in cl['b'] else None
            closed_q = {k: q[k][1] for k in ('total', 'prefill', 'decode', 'tasks') if k in q} if q else None
            if fam == 'cgroup' and closed_q:     # real-project cells: problems the recording cut do not count towards the total time (as in results/speedup_15core.tsv)
                cut = _cut_problems(tdir)
                try:
                    closed_q['total'] = _timeline_total(os.path.join(d, 'timeline_queue.tsv'), cut)
                    measured['total'] = _measured_total_cut(tdir, cut)
                    if cut:
                        _note(res, CUT_NOTE)
                except (OSError, KeyError, ValueError):
                    pass
            res['validation'] = {'basis': 'shared queue (the definition used in results/speedup_15core.tsv)' if q else 'recorded order',
                                 'order_recorded': {k: v[2] for k, v in a.items()}, 'order_queue': {k: v[2] for k, v in (q or {}).items()}}
            files['summary'].append(os.path.join(d, 'closed_summary.txt'))
            files['timelines'] += [os.path.join(d, 'timeline.tsv'), os.path.join(d, 'timeline_queue.tsv')]
        if cores in (15, 'both'):                     # estimate: 15-core task times, optional external decode table
            d = os.path.join(out, 'whatif')
            args = ['whatif', '--tables', tdir, '--out', d] + infer + (_cgroup_args(tdir) if fam == 'cgroup' else [])
            if opts.get('ext_decode_table'):
                args += ['--decode-table', os.path.abspath(opts['ext_decode_table'])]
            if _stepsim(args, d + '.log') != 0:
                res['error'] = 'stepsim whatif failed: ' + _tail(d + '.log')
                return res
            wi = _parse_whatif(_read(os.path.join(d, 'whatif_summary.txt')))
            if 'measured' in wi:      # the estimate run carries the 'measured' row of the stored run
                measured = {k: wi['measured'][k] for k in ('total', 'prefill', 'decode', 'tasks') if k in wi['measured']}
            base = 'Bq' if 'Bq' in wi else 'B'
            e15 = 'E15s' if opts.get('config15') == 'sleep' and 'E15s' in wi else 'E15'
            if base not in wi or e15 not in wi:
                res['error'] = 'whatif summary has no %s / %s row' % (base, e15)
                return res
            rows['sim8'] = {k: wi[base][k] for k in ('total', 'prefill', 'decode', 'tasks') if k in wi[base]}
            rows['sim15'] = {k: wi[e15][k] for k in ('total', 'prefill', 'decode', 'tasks') if k in wi[e15]}
            if 'Bp' in wi:
                rows['control8'] = {k: wi['Bp'][k] for k in ('total', 'prefill', 'decode', 'tasks') if k in wi['Bp']}
            sim15 = rows['sim15']
            tt, tk = rows['sim8']['total'], rows['sim8']['tasks']
            if fam == 'cgroup':      # real-project builds: problems the recording cut do not count towards the total time
                cut = _cut_problems(tdir)
                try:
                    tt = _timeline_total(os.path.join(d, 'timeline_%s.tsv' % base), cut)
                    sim15_total = _timeline_total(os.path.join(d, 'timeline_%s.tsv' % e15), cut)
                    rows['sim8']['total'], sim15['total'] = tt, sim15_total
                    if measured:
                        measured['total'] = _measured_total_cut(tdir, cut)
                    if cut:
                        _note(res, CUT_NOTE)
                except (OSError, KeyError, ValueError):
                    pass
            res['speedup_total'] = rows['sim8']['total'] / sim15['total']
            res['speedup_tasks'] = tk / sim15['tasks'] if sim15['tasks'] else None
            if 'Bp' in wi:   # the split of the speedup (cells with the control row Bp): configuration x release of the inference slowdown x cores (the release factor only when the inference table is applied)
                bp = wi['Bp']
                split = {'config_total': tt / bp['total'], 'config_tasks': tk / bp['tasks']}
                if infer:    # the control row without the inference table gives the release term
                    d0 = os.path.join(out, 'whatif_tool_only')
                    a0 = ['whatif', '--tables', tdir, '--out', d0]
                    if opts.get('ext_decode_table'):
                        a0 += ['--decode-table', os.path.abspath(opts['ext_decode_table'])]
                    if _stepsim(a0, d0 + '.log') == 0:
                        w0 = _parse_whatif(_read(os.path.join(d0, 'whatif_summary.txt')))
                        if 'Bp' in w0:
                            e = w0.get('E15s' if e15 == 'E15s' else 'E15', sim15)
                            split.update({'release_total': bp['total'] / w0['Bp']['total'], 'release_tasks': bp['tasks'] / w0['Bp']['tasks'],
                                          'cores_total': w0['Bp']['total'] / e['total'], 'cores_tasks': w0['Bp']['tasks'] / e['tasks']})
                else:
                    split.update({'cores_total': bp['total'] / sim15['total'], 'cores_tasks': bp['tasks'] / sim15['tasks']})
                res['split'] = split
            files['summary'].append(os.path.join(d, 'whatif_summary.txt'))
            for r in ('B', 'Bq', 'Bp', 'E15', 'E15s'):
                p = os.path.join(d, 'timeline_%s.tsv' % r)
                if os.path.isfile(p):
                    files['timelines'].append(p)
        if 'sim8' not in rows and closed_q:        # 8-core only: the shared-queue row of the validation run
            rows['sim8'] = closed_q
        elif 'sim8' not in rows and 'sim8_recorded_order' in rows:
            rows['sim8'] = rows['sim8_recorded_order']
        if measured:
            rows = dict({'measured': measured}, **rows)
            if rows.get('sim8') and rows['sim8'].get('total') and measured.get('total'):
                res['validation_error_pct'] = round((rows['sim8']['total'] / measured['total'] - 1.0) * 100.0, 2)
        order = ['measured', 'sim8', 'sim15', 'sim8_recorded_order', 'control8']
        rows = {k: rows[k] for k in order if k in rows}
        labels = dict(ROW_LABELS)
        if res['validation'].get('basis') == 'recorded order':       # cells without a shared-queue record
            labels['sim8'] = '8-core tasks, simulated, problems in the recorded order (the validation row; this cell has no shared-queue record)'
        res['rows'] = [dict({'name': k, 'label': labels.get(k, k), 'total_s': v.get('total'), 'prefill_s': v.get('prefill'), 'decode_s': v.get('decode'), 'task_s': v.get('tasks')})
                       for k, v in rows.items()]
        # one SVG chart per row that has a timeline (original from the recording, simulated rows from the timeline files)
        rec = os.path.join(tdir, 'REC')
        svg_jobs = [('original', ['orig', '--rec', rec])]
        cands = {'sim8': [os.path.join(out, 'whatif', 'timeline_Bq.tsv'), os.path.join(out, 'whatif', 'timeline_B.tsv'),
                          os.path.join(out, 'closed_solo8', 'timeline_queue.tsv'), os.path.join(out, 'closed_solo8', 'timeline.tsv')],
                 'sim15': [os.path.join(out, 'whatif', 'timeline_%s.tsv' % ('E15s' if opts.get('config15') == 'sleep' else 'E15'))]}
        for tag, ps in cands.items():
            for p in ps:
                if os.path.isfile(p):
                    decode_src = 'external' if tag == 'sim15' and opts.get('ext_decode_table') else 'original'   # the 8-core row always uses the decode table of the original system
                    svg_jobs.append((tag, ['sim', '--timeline', p, '--rec', rec, '--decode-source', decode_src]))
                    break
        for tag, a_ in svg_jobs:
            target = os.path.join(out, 'chart_%s.svg' % tag)
            r = subprocess.run([sys.executable, '-B', '-I', TIMELINE_SVG] + a_ + ['--out', target], capture_output=True, text=True, cwd=ROOT, env=_env())
            if r.returncode == 0 and os.path.isfile(target):
                files['svg'][tag] = target
        res['files'] = files
        res['ok'] = True
    except (OSError, KeyError, ValueError, ZeroDivisionError) as e:
        res['error'] = '%s: %s' % (type(e).__name__, e)
    res['seconds'] = round(time.time() - t0, 2)
    return res


def _value(v):
    """command-line text -> option value: none -> None, whole numbers and decimals -> numbers, anything else stays text (run() accepts it for file options such as ext_decode_table and refuses it where a list of values applies)"""
    if v == 'none':
        return None
    if re.fullmatch(r'-?[0-9]+', v):
        return int(v)
    if re.fullmatch(r'-?([0-9]+\.[0-9]*|\.[0-9]+)', v):
        return float(v)
    return v


def main(argv=None):
    """tiny command line for a quick look: boxsim_api.py [list [--all]] | run CELL [key=value ...] [--out=DIR | --out DIR]"""
    argv = list(sys.argv[1:] if argv is None else argv)

    def usage_error(msg):
        print('boxsim_api.py: ' + msg, file=sys.stderr)
        print(main.__doc__, file=sys.stderr)
        return 2
    if not argv or argv[0] == 'list':
        rest = [a for a in argv[1:] if a != '--all']
        if rest:
            return usage_error('unrecognized argument(s) for list: %s' % ' '.join(rest))
        for c in list_cells(all='--all' in argv):
            print('%-24s %s' % (c['id'], c['title']))
        return 0
    if argv[0] == 'run' and len(argv) >= 2:
        out, opts, i = 'out/' + argv[1].replace('/', '_'), {}, 2
        out_given = False
        while i < len(argv):
            a = argv[i]
            if a == '--out' or a.startswith('--out='):
                if out_given:
                    return usage_error('--out given twice')
                if a == '--out':
                    if i + 1 >= len(argv) or argv[i + 1].startswith('--'):
                        return usage_error('--out needs a folder name')
                    out, i = argv[i + 1], i + 1
                else:
                    out = a[6:]
                if not out:
                    return usage_error('--out needs a folder name')
                out_given = True
            elif re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*=.*', a, re.S):
                k, v = a.split('=', 1)
                if k in opts:
                    return usage_error('option %s given twice' % k)
                opts[k] = _value(v)
            else:
                return usage_error('unrecognized argument %r (options are written key=value, the output folder --out=DIR)' % a)
            i += 1
        res = run(argv[1], opts, out)
        print(json.dumps(res, indent=1, default=str))
        if not res['ok']:
            print('boxsim_api.py: %s' % str(res['error']).strip().splitlines()[0][:300], file=sys.stderr)
        return 0 if res['ok'] else 1
    return usage_error('expected: list [--all] | run CELL [key=value ...] [--out=DIR]')


if __name__ == '__main__':
    sys.exit(main())
