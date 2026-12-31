#!/usr/bin/env python3
"""Exact fast/rest selection and an opt-in, bounded two-worker experiment.

No approval cache is produced. pytest hooks write process-local native reports;
CLI stdout is one final JSON object and progress goes to stderr.
"""
from __future__ import annotations

import argparse
import ast
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import math
import platform
import re
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import time
import threading
import uuid

SELECTOR = 'not slow and not historical_evidence and not red_scaffold'
FAST_FILES = ('scripts/test_omc_review_runner.py', 'scripts/test_omc_review_skill_contract.py',
              'scripts/test_omc_task_skill_contract.py', 'scripts/test_omc_plan_skill_contract.py')
_REPORTS = []
_ACTIVE = {}
_CANCELLED = None
_SPAWNING = 0
_DEFERRED_DEADLINE = None


_CI = None


def pytest_addoption(parser):
    parser.addoption("--omc-ci-report", default=None)
    parser.addoption("--omc-ci-selection", default=None)


def pytest_itemcollected(item):
    if _CI is not None:
        _CI["collected"].append(ci_id(item.nodeid))


def pytest_collection_modifyitems(items):
    """Stabilize only the unsorted rglob parameters, before any shard filtering."""
    if _CI is None:
        return
    prefix = "scripts/test_omc_macos_compat.py::test_no_mktemp_suffix_in_sh["
    positions = [i for i, item in enumerate(items) if item.nodeid.startswith(prefix)]
    if not positions:
        return
    ordered = sorted((items[i] for i in positions), key=lambda item: item.nodeid)
    ids = [ci_id(item.nodeid) for item in ordered]
    validate_selection(ids)
    members = set(ids)
    raw = _CI["collected"]
    slots = [i for i, node in enumerate(raw) if node in members]
    require_ci(len(slots) == len(ids) and {raw[i] for i in slots} == members,
               "shell parameter collection drift")
    _CI["discovery_digest"] = digest(raw)
    for slot, node in zip(slots, ids):
        raw[slot] = node
    for position, item in zip(positions, ordered):
        items[position] = item


def pytest_collectreport(report):
    if _CI is not None and report.skipped:
        _CI["collection_skips"].append(digest([report.nodeid, str(report.longrepr)]))


def pytest_deselected(items):
    if _CI is not None:
        _CI["deselected"] += len(items)


def pytest_runtest_logreport(report):
    if _CI is not None:
        _CI["reports"].append(dict(nodeid=ci_id(report.nodeid), when=report.when,
            outcome=report.outcome, xfail=hasattr(report, "wasxfail"), seconds=report.duration,
            reason=skip_digest(report.longrepr) if report.skipped else None))
        return
    _REPORTS.append({'nodeid': report.nodeid, 'when': report.when,
                     'outcome': report.outcome, 'xfail': hasattr(report, 'wasxfail')})


def pytest_sessionfinish(session, exitstatus):
    if _CI is not None:
        _CI.update(selected=[ci_id(item.nodeid) for item in session.items], exit_code=int(exitstatus))
        with Path(session.config.getoption("omc_ci_report")).open("x") as f:
            json.dump(_CI, f)
        return
    dest = os.environ.get('OMC_SUITE_REPORT')
    if dest:
        Path(dest).write_text(json.dumps({'selected': [i.nodeid for i in session.items],
            'reports': _REPORTS, 'exit_code': int(exitstatus)}), encoding='utf-8')


def progress(phase, started, prefix='OMC_SUITE_PROGRESS'):
    # Only owned metadata is displayed, never arbitrary child output or env values.
    print(prefix + ' ' + json.dumps({'phase': phase,
        'elapsed_seconds': round(time.monotonic() - started, 2)}), file=sys.stderr, flush=True)


def _stop_group(pid):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pid, sig)
        except ProcessLookupError:
            return
        except PermissionError:
            # On macOS a group containing only an unreaped zombie may return
            # EPERM for SIGKILL. Reap our parent, then require ESRCH; a real
            # permission failure must still block, never become cleanup success.
            process = _ACTIVE.get(pid)
            if process is not None:
                process.poll()
            try:
                os.killpg(pid, 0)
            except ProcessLookupError:
                return
            raise
        if sig == signal.SIGTERM:
            time.sleep(.05)


def execute(argv, cwd, timeout, *, env=None, phase='test', prefix='OMC_SUITE_PROGRESS'):
    """Drain both pipes, retain raw decoded output, and reap owned group on all exits."""
    start = time.monotonic()
    progress(phase + ':started', start, prefix)
    global _SPAWNING
    p = None
    deadline = start + timeout
    heartbeat = start + 5
    try:
        # Defer cancellation while Popen transfers ownership. Blocking signals
        # here would also block TERM in the exec'd child and prevent its cleanup.
        if _CANCELLED:
            raise SystemExit(128 + _CANCELLED)
        if _DEFERRED_DEADLINE:
            raise ValueError(_DEFERRED_DEADLINE + '_deadline_exceeded')
        _SPAWNING += 1
        try:
            p = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
            _ACTIVE[p.pid] = p
        finally:
            _SPAWNING -= 1
        if _CANCELLED:
            raise SystemExit(128 + _CANCELLED)
        if _DEFERRED_DEADLINE:
            raise ValueError(_DEFERRED_DEADLINE + '_deadline_exceeded')
        while True:
            try:
                out, err = p.communicate(timeout=max(.001, min(.25, deadline - time.monotonic())))
                break
            except subprocess.TimeoutExpired:
                now = time.monotonic()
                if now >= deadline:
                    _stop_group(p.pid)
                    out, err = p.communicate(timeout=3)
                    raise subprocess.TimeoutExpired(argv, timeout, output=out, stderr=err)
                if now >= heartbeat:
                    progress(phase + ':running', start, prefix)
                    heartbeat = now + 5
        return subprocess.CompletedProcess(argv, p.returncode,
            out.decode('utf-8', errors='replace'), err.decode('utf-8', errors='replace'))
    finally:
        if p is not None:
            _stop_group(p.pid)
            if p.poll() is None:
                p.wait(timeout=3)
            _ACTIVE.pop(p.pid, None)
        progress(phase + ':finished', start, prefix)


def _interrupt(signum, frame):
    global _CANCELLED
    _CANCELLED = signum
    for pid in tuple(_ACTIVE):
        _stop_group(pid)
    if not _SPAWNING:
        raise SystemExit(128 + signum)


@contextmanager
def owned_process_signals():
    """The CLI that borrows execute owns its cancellation handlers as well."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    global _CANCELLED
    old_cancelled = _CANCELLED
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        for sig in previous:
            signal.signal(sig, _interrupt)
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        _CANCELLED = old_cancelled


def remaining(deadline, phase):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise ValueError(phase + '_deadline_exceeded')
    return seconds


@contextmanager
def deadline_guard(deadline, phase):
    """Preempt blocking POSIX preparation I/O and verify monotonic time after it.

    Do not take over a caller's active alarm. The CLI owns a fresh main thread;
    worker commands have their independent subprocess timeouts.
    """
    seconds = remaining(deadline, phase)
    if threading.current_thread() is not threading.main_thread():
        raise ValueError('deadline_guard_requires_main_thread')
    if signal.getitimer(signal.ITIMER_REAL) != (0.0, 0.0):
        raise ValueError('deadline_guard_existing_alarm')
    global _DEFERRED_DEADLINE
    old_deferred = _DEFERRED_DEADLINE
    previous = signal.getsignal(signal.SIGALRM)
    def expired(signum, frame):
        global _DEFERRED_DEADLINE
        if _SPAWNING:
            _DEFERRED_DEADLINE = phase
            return
        raise ValueError(phase + '_deadline_exceeded')
    signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, seconds)
        yield
        if _DEFERRED_DEADLINE:
            raise ValueError(_DEFERRED_DEADLINE + '_deadline_exceeded')
        remaining(deadline, phase)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
        _DEFERRED_DEADLINE = old_deferred


def _hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(root):
    """Code/input identity; exclude only Git metadata and local execution caches."""
    excluded = {'.git', '.omc', 'node_modules', '__pycache__', '.pytest_cache'}
    result = {}
    for base, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in excluded)
        for d in dirs:
            if (Path(base) / d).is_symlink():
                raise ValueError('linked_directory_requires_explicit_review')
        for name in sorted(files):
            p = Path(base) / name
            if p.is_symlink():
                raise ValueError('linked_file_requires_explicit_review')
            result[str(p.relative_to(root))] = [_hash(p), p.stat().st_mode & 0o777]
    return result


def _environment(report):
    env = os.environ.copy()
    # A top-level JUnit path must never be inherited by this child or nested pytest.
    opts = shlex.split(env.get('PYTEST_ADDOPTS', ''))
    clean = []
    i = 0
    while i < len(opts):
        token = opts[i]
        if token in ('--junitxml', '--junit-xml'):
            i += 2
            continue
        if token.startswith(('--junitxml=', '--junit-xml=')):
            i += 1
            continue
        clean.append(token)
        i += 1
    env['PYTEST_ADDOPTS'] = shlex.join(clean)
    env['PYTHONPATH'] = str(Path(__file__).resolve().parent) + os.pathsep + env.get('PYTHONPATH', '')
    env['OMC_SUITE_REPORT'] = str(report)
    env['GIT_OPTIONAL_LOCKS'] = '0'
    return env


def validate_selection(selected):
    if not selected or len(set(selected)) != len(selected):
        raise ValueError('empty_or_duplicate_selection')


def call_pytest(root, folder, nodes, *, timeout, collect=False):
    folder.mkdir(parents=True, exist_ok=False)
    report = folder / 'native.json'
    argv = [sys.executable, '-m', 'pytest', '-p', 'omc_test_suite', '-q', '-m', SELECTOR,
            '--rootdir', str(root), '--basetemp', str(folder / 'temp')]
    if collect:
        argv.append('--collect-only')
    else:
        argv.append('--junitxml=' + str(folder / 'junit.xml'))
    # Node arguments live in a bounded JSON file, avoiding ARG_MAX for a full suite.
    selection = folder / 'nodes.json'
    selection.write_text(json.dumps(nodes))
    env = _environment(report)
    env['OMC_SUITE_NODES'] = str(selection)
    start = time.monotonic()
    entry = {'argv': argv, 'cwd': str(root), 'started_monotonic': start,
             'collect_only': collect, 'nodes': nodes}
    try:
        result = execute(argv, root, timeout, env=env, phase=folder.name)
        entry.update(exit_code=result.returncode)
        (folder / 'stdout.txt').write_text(result.stdout)
        (folder / 'stderr.txt').write_text(result.stderr)
    except subprocess.TimeoutExpired as exc:
        entry.update(exit_code=None, timeout=True)
        (folder / 'stdout.txt').write_bytes(exc.output or b'')
        (folder / 'stderr.txt').write_bytes(exc.stderr or b'')
    entry['ended_monotonic'] = time.monotonic()
    (folder / 'invocation.json').write_text(json.dumps(entry, indent=2))
    if entry['exit_code'] != 0 or not report.is_file():
        raise ValueError('pytest_failed_or_timeout:' + str(folder))
    native = json.loads(report.read_text())
    selected = native['selected']
    validate_selection(selected)
    if not collect:
        if selected != nodes:
            raise ValueError('execution_selection_changed')
        reports = native['reports']
        calls = [r['nodeid'] for r in reports if r['when'] == 'call']
        if (len(calls) != len(selected) or set(calls) != set(selected)
                or any(r['outcome'] != 'passed' or r['xfail'] for r in reports)):
            raise ValueError('incomplete_or_unapproved_results')
    return native


def pytest_configure(config):
    global _CI
    if config.getoption("omc_ci_report", default=None):
        _CI = dict(collected=[], reports=[], collection_skips=[], deselected=0)
        return
    nodes = os.environ.get('OMC_SUITE_NODES')
    if nodes:
        config.args[:] = json.loads(Path(nodes).read_text())


def partition(selected, fast_files):
    validate_selection(selected)
    if len(set(fast_files)) != len(fast_files):
        raise ValueError('duplicate_fast_file')
    for file in fast_files:
        if file not in {n.split('::')[0] for n in selected}:
            raise ValueError('fast_file_not_collected:' + file)
    fast = [n for n in selected if n.split('::')[0] in fast_files]
    rest = [n for n in selected if n not in set(fast)]
    if not fast:
        raise ValueError('empty_fast_selection')
    return fast, rest


def _inside(child, parent):
    return child == parent or parent in child.parents


def pilot(args, state):
    start = time.monotonic()
    deadline = start + min(args.timeout_sec, 840)
    # All input and clone preparation comes before the two comparison runs.
    # Reserve both 300-second runs and the final 60 seconds; never clip an
    # expired duration to a tiny positive timeout and accidentally launch work.
    prepare_deadline = min(start + 180, deadline - 660)
    state.update(comparison_calls=0, clock_start=start, deadline_monotonic=deadline,
                 prepare_deadline_monotonic=prepare_deadline)
    prepared = {}
    preparation_seconds = {}
    with deadline_guard(prepare_deadline, 'pilot_prepare'):
        before = snapshot(args.target)
        spec = json.loads(args.pilot_file.read_text())
        cases = spec['cases']
        nodes = [c['nodeid'] for c in cases]
        if len(set(nodes)) != len(nodes) or not nodes:
            raise ValueError('invalid_pilot_nodes')
        groups = {}
        for c in cases:
            groups.setdefault(c['group'], []).append(c['nodeid'])
        if len(groups) != 2:
            raise ValueError('pilot_requires_two_groups')
        # External-browser sharing cannot be inferred from content hashes alone.
        if any('test_omc_ad_validation_runtime.py' in n for n in nodes):
            raise ValueError('external_browser_dependency_isolation_not_certified')
        selected = call_pytest(args.target, args.record_dir / 'pilot-collect', ['scripts'],
            timeout=min(60, remaining(prepare_deadline, 'pilot_prepare')), collect=True)['selected']
        if not set(nodes) <= set(selected):
            raise ValueError('pilot_node_not_collected')
        state['selected'] = nodes
        for mode in ('serial', 'parallel'):
            prep_start = time.monotonic()
            stage = args.record_dir / mode
            stage.mkdir()
            jobs = []
            for i, group in enumerate(groups.values()):
                remaining(prepare_deadline, 'pilot_prepare')
                root = stage / ('root-' + str(i))
                shutil.copytree(args.target, root, ignore=shutil.ignore_patterns(
                    '.git', '.omc', '__pycache__', '.pytest_cache', 'node_modules'))
                remaining(prepare_deadline, 'pilot_prepare')
                if snapshot(root) != before:
                    raise ValueError('pilot_clone_identity_mismatch')
                remaining(prepare_deadline, 'pilot_prepare')
                jobs.append((root, stage / ('job-' + str(i)), group))
            prepared[mode] = jobs
            preparation_seconds[mode] = time.monotonic() - prep_start
    state['preparation_seconds'] = time.monotonic() - start
    for mode in ('serial', 'parallel'):
        jobs = prepared[mode]
        reserve = 360 if mode == 'serial' else 60
        run_start = time.monotonic()
        run_deadline = min(run_start + 300, deadline - reserve)
        remaining(run_deadline, 'pilot_' + mode)
        state['comparison_calls'] += 1
        def call(job):
            return call_pytest(*job, timeout=remaining(run_deadline, 'pilot_' + mode))
        with deadline_guard(run_deadline, 'pilot_' + mode):
            if mode == 'parallel':
                with ThreadPoolExecutor(max_workers=2) as pool:
                    native = list(pool.map(call, jobs))
            else:
                native = [call(job) for job in jobs]
        ended = time.monotonic()
        entries = [json.loads((j[1]/'invocation.json').read_text()) for j in jobs]
        overlap = max(e['started_monotonic'] for e in entries) < min(e['ended_monotonic'] for e in entries)
        state[mode] = {'executed': sorted(n for v in native for n in v['selected']),
                       'work_seconds': ended-run_start, 'preparation_seconds': preparation_seconds[mode],
                       'started_monotonic': run_start, 'ended_monotonic': ended, 'overlap': overlap}
        if state[mode]['executed'] != sorted(nodes):
            raise ValueError('pilot_execution_set_mismatch')
    with deadline_guard(deadline, 'pilot_finalize'):
        for jobs in prepared.values():
            for root, _, _ in jobs:
                if snapshot(root) != before:
                    raise ValueError('pilot_inputs_changed')
        state['source_preserved'] = snapshot(args.target) == before
        if not state['source_preserved']:
            raise ValueError('source_inputs_changed')
    state['status'] = 'measured'
    state['improvement_ratio'] = 1-state['parallel']['work_seconds']/state['serial']['work_seconds']
    state['scope'] = 'pilot_only_no_full_suite_performance_claim'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('run', 'inventory', 'pilot'))
    parser.add_argument('--target', type=Path, required=True)
    parser.add_argument('--record-dir', type=Path)
    parser.add_argument('--fast-file', action='append')
    parser.add_argument('--fast-timeout-sec', type=float, default=60)
    parser.add_argument('--timeout-sec', type=float, default=3600)
    parser.add_argument('--pilot-file', type=Path)
    args = parser.parse_args(argv)
    args.target = args.target.resolve()
    args.record_dir = (args.record_dir or args.target/'.omc/test-suite'/uuid.uuid4().hex).resolve()
    if (not args.target.is_dir() or args.record_dir.exists()
            or (_inside(args.record_dir, args.target) and '.omc' not in args.record_dir.relative_to(args.target).parts)
            or _inside(args.target, args.record_dir)
            or not 0 < args.timeout_sec <= 3600 or not 0 < args.fast_timeout_sec <= 60):
        parser.error('fresh external or internal .omc record path and bounded timeout required')
    args.record_dir.mkdir(parents=True, exist_ok=False)
    signal.signal(signal.SIGTERM, _interrupt)
    signal.signal(signal.SIGINT, _interrupt)
    start = time.monotonic()
    state = {'status': 'blocked', 'operation': args.operation, 'rest_calls': 0, 'executed': [], 'record_dir': str(args.record_dir)}
    try:
        if args.operation == 'pilot':
            if not args.pilot_file:
                raise ValueError('pilot_file_required')
            pilot(args, state)
        else:
            deadline = start + args.timeout_sec
            fast_deadline = min(deadline, start + args.fast_timeout_sec)
            selected = call_pytest(args.target, args.record_dir/'collect', ['scripts'],
                timeout=max(.001, fast_deadline-time.monotonic()), collect=True)['selected']
            fast, rest = partition(selected, args.fast_file or FAST_FILES)
            state.update(selected=selected, fast=fast, rest=rest)
            if args.operation == 'inventory':
                state['status'] = 'inventoried'
            else:
                call_pytest(args.target, args.record_dir/'fast', fast,
                            timeout=max(.001, fast_deadline-time.monotonic()))
                state['executed'].extend(fast)
                if rest:
                    state['rest_calls'] += 1
                    call_pytest(args.target, args.record_dir/'rest', rest,
                                timeout=max(.001, deadline-time.monotonic()))
                    state['executed'].extend(rest)
                if sorted(state['executed']) != sorted(selected):
                    raise ValueError('executed_selection_mismatch')
                state['status'] = 'passed'
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        state['reason'] = str(exc)
    finally:
        cleanup_errors = []
        for pid in tuple(_ACTIVE):
            try:
                _stop_group(pid)
            except OSError as exc:
                cleanup_errors.append(str(exc))
        if cleanup_errors:
            state.update(status='blocked', cleanup_confirmed=False, cleanup_errors=cleanup_errors)
        state['elapsed_seconds'] = time.monotonic() - start
        (args.record_dir/'final.json').write_text(json.dumps(state, indent=2))
    print(json.dumps(state))
    return 0 if state['status'] in ('passed', 'measured', 'inventoried') else 1


# CI uses the workflow's complete selectors, never the local ship marker filter.
_NATIVE = tuple("scripts/test_omc_" + name + ".py" for name in
                ("native_red_evidence", "native_command", "validation_command", "pipeline_history"))
_SHELL = tuple("scripts/test_omc_" + name + ".py" for name in
               ("termination_observer", "prompt_inject", "pipeline_check_exit",
                "post_file_check", "pipeline_check_gemini"))
CI_ARGS = {"unit": ("scripts/", "-q", *("--ignore=" + p for p in _NATIVE + _SHELL)),
           "native": ("-q", *_NATIVE), "shell": (*_SHELL, "-v")}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def ci_id(node):
    # Only these two reviewed parameters represent the running interpreter.
    # Preserve both suffix variants and all literal python/python3 cases.
    case = "scripts/test_omc_native_command.py::test_home_existing_paths_and_interpreters_survive"
    for suffix in ("", " 2>&1"):
        if node == f"{case}[{suffix}-{sys.executable}]":
            node = f"{case}[{suffix}-<sys.executable>]"
            break
    return node.split("::", 1)[0] + "::" + digest(node)


def require_ci(condition, message):
    if not condition:
        raise ValueError(message)


CI_MANIFEST = Path(".github/ci_inventory.json")


def skip_digest(reason):
    # pytest exposes (path, line, reason). File identity is already in the node.
    message = reason[-1] if isinstance(reason, tuple) else str(reason)
    return digest(message.removeprefix("Skipped: "))


def file_inventory(nodes):
    validate_selection(nodes)
    files = {}
    for node in nodes:
        path, _ = node.split("::", 1)
        files.setdefault(path, []).append(node)
    return {path: [len(ids), digest(sorted(ids))] for path, ids in sorted(files.items())}


def check_files(selected, expected):
    actual = file_inventory(selected)
    changed = sorted(k for k in set(actual) | set(expected) if actual.get(k) != expected.get(k))
    if changed:
        names = [safe_path(path) for path in changed[:10]]
        raise ValueError("review CI inventory change: " + ", ".join(names))


def safe_path(path):
    return path if re.fullmatch(r"scripts/[a-zA-Z0-9_./-]+[.]py", path) else digest(path)


def check_skips(report, allowed):
    require_ci(not report["collection_skips"], "unapproved module skip")
    for row in report["reports"]:
        if row["outcome"] == "skipped":
            rule = allowed.get(row["nodeid"])
            require_ci(rule == [row["when"], row["reason"]],
                       "unapproved skip: " + row["nodeid"])


def runtime_identity():
    from importlib.metadata import version
    files = [Path(__file__), CI_MANIFEST, Path(".github/workflows/omc-ci.yml"),
             Path("scripts/requirements-ci.txt"), Path("scripts/requirements-plan-benchmark.txt")]
    return dict(os=sys.platform, arch=platform.machine(), python=platform.python_version(),
                pytest=version("pytest"), files={p.name: _hash(p) for p in files})


def ci_inventory(report):
    selected = report["selected"]
    validate_selection(selected)
    require_ci(report["exit_code"] == 0 and report["deselected"] == 0
               and sorted(selected) == sorted(report["collected"]), "invalid CI collection")
    return digest([selected, report["collection_skips"]])


def ci_results(report, *, required=None):
    require_ci(report["exit_code"] == 0 and report["deselected"] == 0, "unsuccessful job")
    phases = {node: [] for node in report["selected"]}
    require_ci(phases and len(phases) == len(report["selected"]), "empty or duplicate CI selection")
    for row in report["reports"]:
        node, seconds = row["nodeid"], row["seconds"]
        require_ci(node in phases and row["xfail"] is False and row["outcome"] in ("passed","skipped")
                   and isinstance(seconds, (int,float)) and math.isfinite(seconds) and seconds >= 0,
                   "invalid CI outcome")
        skipped = row["outcome"] == "skipped"
        reason = row["reason"]
        require_ci((isinstance(reason,str) and re.fullmatch("[0-9a-f]{64}",reason))
                   if skipped else reason is None, "invalid skip reason")
        phases[node].append((row["when"], row["outcome"], reason))
    require_ci([r["nodeid"] for r in report["reports"] if r["when"] == "setup"]
               == report["selected"], "execution order changed")
    require_ci(any(r["when"] == "call" and r["outcome"] == "passed"
                   for r in report["reports"]), "all CI tests skipped")
    for rows in phases.values():
        expected = ["setup","teardown"] if rows and rows[0][1]=="skipped" else ["setup","call","teardown"]
        require_ci([r[0] for r in rows] == expected and rows[-1][1]=="passed",
                   "incomplete CI phases")
    require_ci([row["nodeid"] for row in report["reports"]] ==
               [node for node, events in phases.items() for _ in events], "CI event order changed")
    if required is not None:
        require_ci(all(required.get(node) == events for node, events in phases.items()),
                   "required execution changed")
    return phases


def ci_compare(reference, assignments, groups, *, receipts, collection_only=False):
    # Bind the caller's independently retrieved job IDs and content hashes, not
    # job identifiers asserted by untrusted test output. No cross-attempt reuse.
    expected_jobs = {reference["job"]: reference, **groups}
    require_ci(set(receipts) == set(expected_jobs), "missing CI receipts")
    job_ids = set()
    for label, report in expected_jobs.items():
        job_id, checksum = receipts[label]
        require_ci(type(job_id) is int and job_id > 0 and job_id not in job_ids
                   and checksum == digest(report), "invalid CI receipt")
        job_ids.add(job_id)
    plan_hash = digest(assignments)
    manifest = json.loads(CI_MANIFEST.read_text())[reference["lane"]]
    check_files(reference["selected"], manifest["files"])
    check_skips(reference, manifest["skips"])
    require_ci(reference["runtime"]["files"] == runtime_identity()["files"] and
               reference["policy"] == digest([CI_ARGS, reference["runtime"]]), "stale CI policy")
    # Reference comes from an independent, unsplit run. Never infer it from the shards.
    require_ci(len(assignments) >= 2 and set(assignments)==set(groups), "missing CI job")
    if collection_only:
        require_ci(reference["job"] == "test" and not reference["reports"]
                   and reference["execution_seconds"] == 0, "not an independent collection")
        expected = None
    else:
        expected = ci_results(reference)
    require_ci(ci_inventory(reference)==reference["inventory"], "reference drift")
    seen = set()
    files = set()
    for job, nodes in assignments.items():
        group = groups[job]
        require_ci(group["plan"] == plan_hash, "assignment fingerprint changed")
        owned = set(file_inventory(nodes))
        require_ci(files.isdisjoint(owned), "split CI module")
        files.update(owned)
        require_ci(group["job"] == job and job != reference["job"] and
                   all(group[k] == reference[k] for k in
                       ("sha","run","attempt","lane","policy","runtime","inventory","collection_skips","collected")),
                   "mixed CI provenance")
        require_ci(nodes == group["selected"] and not seen.intersection(nodes), "assignment mismatch")
        membership = set(nodes)
        require_ci([n for n in reference["selected"] if n in membership] == nodes,
                   "CI order changed")
        if collection_only:
            check_skips(group, manifest["skips"])
            require_ci(group["before"] == reference["selected"] and
                       group["excluded"] == [n for n in reference["selected"] if n not in membership],
                       "filter mismatch")
        ci_results(group, required=expected)
        seen.update(nodes)
    require_ci(seen == set(reference["selected"]), "missing tests")


DOC_TESTS = (
    "scripts/test_omc_quickstart_and_cursor_sync.py",
    "scripts/test_omc_lesson_skill_contract.py",
    "scripts/test_omc_current_state_evidence.py",
    "scripts/test_automatic_model_routing_roadmap.py",
    "scripts/test_omc_claude_incremental_value.py::test_runbook_and_current_docs_preserve_claim_boundaries",
    "scripts/test_omc_version.py::test_readme_separates_agent_skill_workflow_from_research_cli",
)


def ci_docs():
    # Advisory discovery only. Full CI always uses the complete original selection.
    for path in sorted(Path("scripts").rglob("test_*.py")):
        if path.as_posix() in DOC_TESTS:
            continue
        text = path.read_text(encoding="utf-8")
        if "README.md" not in text:
            continue
        tree = ast.parse(text)
        def references(node):
            for item in ast.walk(node):
                if isinstance(item, ast.BinOp) and isinstance(item.op, ast.Div):
                    base, part = ast.unparse(item.left), item.right
                elif isinstance(item, ast.Call) and item.args:
                    base, part = ast.unparse(item.func).removesuffix(".joinpath"), item.args[-1]
                else:
                    continue
                if (isinstance(part, ast.Constant) and part.value == "README.md" and
                        (base in ("ROOT", "PROJECT_ROOT", "REPO_ROOT", "Path", "open")
                         or base.endswith("parents[1]"))):
                    return True
            return False
        aliases = {item.id for stmt in tree.body if isinstance(stmt, ast.Assign) and references(stmt)
                   for item in stmt.targets if isinstance(item, ast.Name)}
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or not fn.name.startswith("test_"):
                continue
            key = f"{path}::{fn.name}"
            if key not in DOC_TESTS and (references(fn) or any(
                    isinstance(item, ast.Name) and item.id in aliases for item in ast.walk(fn))):
                print("Review README test coverage:", key, file=sys.stderr)
    return subprocess.call([sys.executable, "-B", "-c",
                            "from scripts.omc_test_suite import run_doc_contracts; "
                            "raise SystemExit(run_doc_contracts())"])


def run_doc_contracts():
    import pytest

    class Contracts:
        def __init__(self):
            self.nodes = []
            self.events = []

        def pytest_collection_finish(self, session):
            self.nodes = [item.nodeid for item in session.items]

        def pytest_runtest_logreport(self, report):
            self.events.append(dict(nodeid=report.nodeid, when=report.when, seconds=report.duration,
                                    outcome=report.outcome, xfail=hasattr(report, "wasxfail"), reason=None))

    contracts = Contracts()
    status = pytest.main(["--rootdir=.", "-p", "no:cacheprovider", "-q", *DOC_TESTS],
                         plugins=[contracts])
    if status:
        return int(status)
    check_doc_contracts(contracts.nodes, contracts.events)
    return 0


def check_doc_contracts(nodes, events):
    expected = json.loads(CI_MANIFEST.read_bytes())["unit"]["files"]
    modules = {path: expected[path] for path in DOC_TESTS if "::" not in path}
    specific = {path for path in DOC_TESTS if "::" in path}
    require_ci(specific <= set(nodes), "missing documentation contract")
    check_files([ci_id(node) for node in nodes if node not in specific], modules)
    ci_results(dict(selected=nodes, reports=events, exit_code=0, deselected=0))


def ci_assignment(nodes):
    files = json.loads(CI_MANIFEST.read_bytes())["unit"]["parallel_g1"]
    first, second = partition(nodes, files)
    validate_selection(second)
    return {"g1": first, "g2": second}


def pytest_collection_finish(session):
    if _CI is None or not session.config.getoption("omc_ci_selection"):
        return
    selection = json.loads(Path(session.config.getoption("omc_ci_selection")).read_text())
    nodes = [ci_id(item.nodeid) for item in session.items]
    require_ci(nodes == selection["before"], "pre-filter drift")
    keep = set(selection["keep"])
    _CI.update(before=nodes, excluded=[node for node in nodes if node not in keep])
    session.items[:] = [item for item, node in zip(session.items, nodes) if node in keep]


def ci_judge():
    import io
    import zipfile
    env = os.environ
    require_ci(env["GITHUB_EVENT_NAME"] == "workflow_dispatch" and env["GITHUB_JOB"] == "judge", "unexpected judge")
    base = f"repos/{env['GITHUB_REPOSITORY']}/actions"
    def get(path):
        return subprocess.check_output(["gh", "api", base + path], timeout=90)

    run = int(env["GITHUB_RUN_ID"])
    attempt = int(env["GITHUB_RUN_ATTEMPT"])
    page = json.loads(get(f"/runs/{run}/attempts/{attempt}/jobs?per_page=100"))
    require_ci(page["total_count"] == len(page["jobs"]), "incomplete jobs")
    reports, receipts = {}, {}
    for label, name in (("test", "OMC TDD Gate (ubuntu)"), ("g1", "Unit g1"),
                        ("g2", "Unit g2")):
        job, = [j for j in page["jobs"] if j["name"] == name]
        require_ci(job["conclusion"] == "success" and job["head_sha"] == env["GITHUB_SHA"]
                   and job["run_id"] == run and job["run_attempt"] == attempt, "wrong source job")
        step, = [x for x in job["steps"] if x["name"].startswith("Bind evidence ")]
        binding = re.fullmatch(r"Bind evidence ([1-9][0-9]*) ([a-f0-9]{64})", step["name"])
        require_ci(binding and step["conclusion"] == "success", "invalid binding")
        endpoint = "/artifacts/" + binding[1]
        info = json.loads(get(endpoint))
        require_ci(info["name"] == f"ci-{run}-{attempt}-{label}" and info["workflow_run"]["id"] == run
                   and not info["expired"] and info["size_in_bytes"] <= 32 << 20, "wrong artifact")
        blob = get(endpoint + "/zip")
        require_ci(info["digest"] == "sha256:" + hashlib.sha256(blob).hexdigest(), "ZIP mismatch")
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            require_ci(z.namelist() == ["ci.json"] and z.getinfo("ci.json").file_size <= 32 << 20,
                       "invalid evidence archive")
            raw = z.read("ci.json")
        require_ci(hashlib.sha256(raw).hexdigest() == binding[2], "report changed")
        report = reports[label] = json.loads(raw)
        require_ci(report["job"] == label and report["sha"] == env["GITHUB_SHA"]
                   and report["run"] == str(run) and report["attempt"] == str(attempt)
                   and report["lane"] == "unit", "wrong report")
        receipts[label] = job["id"], digest(report)
    reference = reports.pop("test")
    mapping = ci_assignment(reference["selected"])
    ci_compare(reference, mapping, reports, receipts=receipts, collection_only=True)


def ci_full(lane, folder, args, *, group=None, preflight=False):
    if group is not None:
        require_ci(os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and lane == "unit" and group in ("g1", "g2"), "invalid shard job")
    require_ci(tuple(args)==CI_ARGS[lane], "CI selector changed")
    folder = Path(folder).resolve()
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    env = os.environ.copy()
    for key in ("OMC_SUITE_NODES","OMC_SUITE_REPORT","PYTEST_ADDOPTS"):
        env.pop(key, None)
    context = {field:env[var] for field,var in
               (("sha","GITHUB_SHA"),("run","GITHUB_RUN_ID"),("attempt","GITHUB_RUN_ATTEMPT"),("job","GITHUB_JOB"))}
    expected_job = group or {"unit":"test", "native":"native", "shell":"test-shell"}[lane]
    require_ci(all(context.values()) and context["job"] == expected_job,
               "missing or inconsistent CI context")
    if env.get("GITHUB_ACTIONS") == "true":
        head = subprocess.check_output(["git","rev-parse","HEAD"], text=True).strip()
        require_ci(head == context["sha"], "CI checkout mismatch")
    runtime = runtime_identity()
    context.update(lane=lane, runtime=runtime, policy=digest([CI_ARGS, runtime]))
    manifest = json.loads(CI_MANIFEST.read_text())[lane]
    def invoke(collect):
        path = folder/("inventory.json" if collect else "execution.json")
        cmd = [sys.executable,"-m","pytest","-p","scripts.omc_test_suite",
               "--omc-ci-report",str(path),*args]
        if collect:
            cmd.append("--collect-only")
        elif group:
            cmd.append("--omc-ci-selection=" + str(folder/"selection.json"))
        if lane=="unit":
            cmd.extend(["--basetemp",str(folder/("collect-temp" if collect else "tests"))])
        result = subprocess.run(cmd, env=env, capture_output=collect)
        if collect and result.returncode:
            output = (result.stdout + result.stderr).decode(errors="replace")
            errors = sorted(set(re.findall(
                r"(?m)^(?:E +|INTERNALERROR> +)?([A-Za-z]+(?:Error|Exception)):", output)))
            modules = sorted(set(re.findall(r"ERROR collecting (scripts/[a-zA-Z0-9_./-]+[.]py)", output)))
            print("CI collection failed", lane, result.returncode, modules[:5], errors[:5], file=sys.stderr)
        require_ci(result.returncode == 0 and path.is_file(), "pytest failed: " + path.name)
        return json.loads(path.read_text())
    started = time.monotonic()
    original = invoke(True)
    inventory = ci_inventory(original)
    check_files(original["selected"], manifest["files"])
    check_skips(original, manifest["skips"])
    if preflight:
        require_ci(lane == "unit" and not group and env["GITHUB_EVENT_NAME"] == "workflow_dispatch" and not original["reports"]
                   and runtime == runtime_identity(), "invalid independent collection")
        original.update(context, inventory=inventory, collect_seconds=time.monotonic()-started,
                        execution_seconds=0, image=env["ImageVersion"])
        (folder/"ci.json").write_text(json.dumps(original))
        return 0
    if group:
        mapping = ci_assignment(original["selected"])
        (folder/"selection.json").write_text(json.dumps(
            dict(before=original["selected"], keep=mapping[group])))
    collected = time.monotonic()
    run = invoke(False)
    context.update(collect_seconds=collected-started, execution_seconds=time.monotonic()-collected)
    if group:
        other = "g2" if group == "g1" else "g1"
        require_ci(run["before"] == original["selected"] and
                   run["collected"] == original["collected"] and
                   run["selected"] == mapping[group] and run["excluded"] == mapping[other],
                   "shard coverage changed")
        run["plan"] = digest(mapping)
    else:
        require_ci(inventory == ci_inventory(run), "CI collection changed")
    run["image"] = os.getenv("ImageVersion")
    phases = ci_results(run)
    check_skips(run, manifest["skips"])
    require_ci(runtime == runtime_identity(), "CI inputs changed during execution")
    run.update(context, inventory=inventory)
    totals = {}
    for row in run["reports"]:
        file = row["nodeid"].split("::",1)[0]
        totals[file] = totals.get(file,0) + row["seconds"]
    skipped = sum(any(r[1]=="skipped" for r in rows) for rows in phases.values())
    lines = [f"OMC CI {lane}: {len(phases)} selected, {skipped} skipped, "
             f"{len(run['collection_skips'])} collection skips. Inventory {inventory}",
             f"Collection {context['collect_seconds']:.3f}s, execution {context['execution_seconds']:.3f}s"]
    for file,seconds in sorted(totals.items(),key=lambda x:-x[1]):
        safe = safe_path(file)
        lines.append(f"    {seconds:.3f}s {safe}")
    summary = "\n".join(lines)+"\n"
    print(summary)
    if env.get("GITHUB_STEP_SUMMARY"):
        with open(env["GITHUB_STEP_SUMMARY"],"a") as f:
            f.write(summary)
    (folder/"ci.json").write_text(json.dumps(run))
    return 0


if __name__ == '__main__':
    if sys.argv[1:] == ["ci-judge"]:
        raise SystemExit(ci_judge())
    if sys.argv[1:2] == ["ci-preflight"]:
        raise SystemExit(ci_full("unit", sys.argv[2], CI_ARGS["unit"], preflight=True))
    if sys.argv[1:] == ["ci-docs"]:
        raise SystemExit(ci_docs())
    if sys.argv[1:2] == ["ci-shard"]:
        raise SystemExit(ci_full("unit", sys.argv[3], CI_ARGS["unit"], group=sys.argv[2]))
    if sys.argv[1:2] == ["ci-full"]:
        raise SystemExit(ci_full(sys.argv[2],sys.argv[3],sys.argv[4:]))
    raise SystemExit(main())
