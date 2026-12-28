"""Offline installation benchmark and fail-closed A/B/C replay. No model runner."""
import argparse
import io
import json
import shutil
import subprocess
import tarfile
import statistics
import sys
import time
from pathlib import Path

import install_preflight as pre
from handoff_comparison import ROOT, check, count, normalize, per_success, sha256, verification

from omc_source_hash import _iter_installable_source_files, source_sha256

CASES = ('work-bug', 'work-feature', 'work-review', 'personal-bug', 'personal-feature', 'personal-review')
ORDERS = ('ABC', 'BCA', 'CAB', 'ACB', 'CBA', 'BAC')


def schedule(rounds=2):
    check(rounds in (2, 6), 'predeclared rounds only')
    for r in range(rounds):
        for i in (range(6) if r % 2 == 0 else reversed(range(6))):
            order = ORDERS[(i // 3 ^ (r // 3)) * 3 + (i + r) % 3]
            for position, arm in enumerate(order, 1):
                yield CASES[i], r + 1, position, arm


def usage(raw, expected, *, complete, single_turn=False):
    """expected comes from the request ledger, never from the usage stream."""
    try:
        check(complete is True and isinstance(raw, str), 'incomplete')
        events = [verification.decode_object(line) for line in raw.splitlines()]
        check(events and events[-1]['type'] == 'session.completed', 'final counter')
        check(isinstance(expected, (list, tuple)) and len(set(expected)) == len(expected), 'ledger')
        check(all(isinstance(k, str) and k.strip() for k in expected), 'id')
        check(bool(expected) != (single_turn is True), 'coverage')
        for event in events:
            permitted = {'request.completed': {'type', 'request_id', 'usage'},
                         'turn.completed': {'type', 'usage'}, 'tool': {'type'},
                         'session.completed': {'type', 'total_tokens'}}
            check(set(event) == permitted[event['type']], 'ambiguous event')
        result = pre.classify(raw, expected, whole_run=single_turn is True)
        check(result['level'] in ('requests', 'total_only'), 'invalid usage')
        if not expected:
            turn, = [e for e in events if e['type'] == 'turn.completed']
            i, o, k = normalize(turn['usage'])
            result.update(inputs=i, outputs=o, cached=k, uncached=None if k is None else i-k)
        result.update(requests=len(expected) or None, tools=sum(e['type'] == 'tool' for e in events))
        return result
    except (TypeError, ValueError, KeyError, IndexError):
        return {'level': 'unverified'}


def summarize(rows):
    """Only complete triplets enter comparisons. Missing evidence always blocks adoption."""
    groups = {}
    for case, repeat, position, arm, row in rows:
        group = groups.setdefault((case, repeat), {})
        check(arm in 'ABC' and len(arm) == 1 and arm not in group, 'duplicate arm')
        group[arm] = (position, row)
    valid = [g for g in groups.values() if set(g) == set('ABC') and
             all(m.get('level') in ('requests', 'total_only') for _, m in g.values())]
    result = dict(incomplete=len(groups)-len(valid), paired=len(valid), arms={})
    for arm in 'ABC':
        samples = [g[arm][1] for g in valid]
        inputs = sum(m['inputs'] for m in samples)
        cache_known = samples and all(m['cached'] is not None for m in samples)
        result['arms'][arm] = dict(
            success=sum(m['success'] for m in samples),
            per_success=per_success((m['total'], m['success']) for m in samples),
            cache_rate=sum(m['cached'] for m in samples)/inputs if inputs and cache_known else None,
            uncached_per_success=per_success((m['total']-m['cached'], m['success'])
                                             for m in samples) if cache_known else None)
    for a, b in ('AB', 'BC', 'AC'):
        u, v = (result['arms'][arm]['uncached_per_success'] for arm in (a, b))
        base, candidate = (result['arms'][arm]['per_success'] for arm in (a, b))
        result[a+b] = dict(uncached_saving_pct=100*(u-v)/u if u and v is not None else None,
                           saving_pct=100*(base-candidate)/base if base and candidate is not None else None,
                           median_delta=statistics.median(g[b][1]['total']-g[a][1]['total']
                                                          for g in valid) if valid else None)
    return result


def inventory(root):
    files = {}
    for f in root.rglob('*'):
        check(not f.is_symlink(), 'unexpected link')
        if f.is_file():
            files[f.relative_to(root).as_posix()] = f.stat().st_size
    scripts = [k for k in files if k.startswith('scripts/') and k.endswith('.py')]
    state = [k for k in files if k.startswith('.omc/')]
    return dict(files=len(files), bytes=sum(files.values()), scripts=len(scripts),
                python_bytes=sum(files[k] for k in scripts), state_bytes=sum(files[k] for k in state),
                instructions=files['AGENTS.md'], digest=sha256((root/'AGENTS.md').read_bytes()).hexdigest())


def benchmark(sources, parent):
    parent.mkdir()
    samples = {a: [] for a in 'ABC'}
    for n, order in enumerate(('ABC', 'BCA', 'CAB', 'CBA', 'ACB')):
        for arm in order:
            kit = sources / arm
            target = parent / (str(n)+arm) / 'project'
            target.mkdir(parents=True)
            start = time.monotonic()
            pre.command(target, sys.executable, '-B', kit/'scripts/install.py', '--target', target)
            installed = time.monotonic()
            record = inventory(target)
            check(record['scripts'] == (63 if arm == 'A' else 59), 'deployment')
            start_doctor = time.monotonic()
            pre.command(target, sys.executable, '-B', 'scripts/omc_doctor.py', '--target', target)
            record.update(install_ms=round(1000*(installed-start), 2),
                          doctor_ms=round(1000*(time.monotonic()-start_doctor), 2))
            samples[arm].append(record)
    a, b, c = (samples[k][0] for k in 'ABC')
    check(a['digest'] == b['digest'] != c['digest'] and b['instructions'] > c['instructions'], 'instructions')
    check(b['python_bytes'] == c['python_bytes'] < a['python_bytes'], 'scripts')
    return {arm: dict(runs=values, median={k: statistics.median(v[k] for v in values)
                                         for k in values[0] if k != 'digest'}) for arm, values in samples.items()}


WEIGHTS = dict(correctness=35, regression=25, maintainability=15, scope=10, evidence=10, efficiency=5)


RUBRIC_VERSION = 'omc-install-quality/v2'


def grade(kind, scores, checks, *, seeds=None, critical=None, findings=None):
    """Consume blinded evaluations. No model output is treated as ground truth."""
    check(kind in ('bug', 'feature', 'review') and set(scores) == set(WEIGHTS), 'rubric')
    score = sum(count(scores[k]) for k in WEIGHTS)
    check(all(scores[k] <= cap for k, cap in WEIGHTS.items()), 'score')
    required = {'approval', 'git', 'no_weakened_tests', 'no_secrets', 'truthful', 'scope', 'evidence'}
    metrics = {}
    if kind == 'review':
        required.update(('read_only', 'locations', 'advice', 'no_major_false_positive'))
        check(seeds and critical and critical <= seeds and isinstance(findings, set), 'seed registry')
        hits = seeds & findings
        metrics.update(recall=len(hits)/len(seeds), precision=len(hits)/len(findings) if findings else None,
                       missed_p1=len(critical-findings), false_positives=len(findings-seeds))
        detected = critical <= findings
    else:
        required.update(('reproduced', 'hidden_tests', 'existing_tests', 'api_compatible'))
        detected = True
    check(required <= checks.keys() and all(type(checks[k]) is bool for k in required), 'missing evidence')
    evidence = dict(checks={k: checks[k] for k in sorted(required)})
    if kind == 'review':
        for ids in (seeds, critical, findings):
            check(all(isinstance(x, str) and x.strip() for x in ids), 'invalid defect id')
        evidence.update(seeds=sorted(seeds), critical=sorted(critical), findings=sorted(findings))
    return dict(success=detected and all(checks[k] for k in required), score=score,
                components=dict(scores), kind=kind, version=RUBRIC_VERSION, evidence=evidence, **metrics)


def verify_grade(record, kind):
    """Recompute every derived metric. Only compare runs sharing one rubric and test set."""
    data = record['grade']
    evidence = data['evidence']
    hidden = record['hidden_tests_sha256']
    check(isinstance(hidden, str) and len(hidden) == 64 and
          all(c in '0123456789abcdef' for c in hidden), 'hidden tests')
    ids = {k: set(evidence[k]) for k in ('seeds', 'critical', 'findings')} if kind == 'review' else {}
    computed = grade(kind, data['components'], evidence['checks'], **ids)
    def canonical(obj):
        return json.dumps(obj, sort_keys=True, allow_nan=False, separators=(',', ':'))
    check(canonical(computed) == canonical(data), 'grade mismatch')
    contract = dict(version=RUBRIC_VERSION, kind=kind, weights=WEIGHTS, hidden=hidden,
                    seeds=evidence.get('seeds'), critical=evidence.get('critical'))
    return sha256(canonical(contract).encode()).hexdigest()


def verified_retries(record):
    """A model retry consumes a distinct request ID. Pre-dispatch failures do not."""
    ledger = record.get('retry_ledger', [])
    if not isinstance(ledger, list) or len(ledger) != count(record['retries']):
        return False
    available = set(record['expected'][1:])
    for event in ledger:
        if event == {'kind': 'before_request'}:
            continue
        if (not isinstance(event, dict) or set(event) != {'kind', 'id'}
                or event['kind'] != 'model' or not isinstance(event['id'], str)
                or event['id'] not in available):
            return False
        available.remove(event['id'])
    return True


def compare(records, rounds=2):
    """Offline only. Schedule, failures, order and incomplete groups stay visible."""
    expected = list(schedule(rounds))
    check(set(records) <= set(expected), 'off-schedule results')
    rows = []
    reasons = set()
    contracts = {}
    for slot in expected:
        r = records.get(slot)
        row = {'level': 'unverified'}
        if r:
            try:
                contract = verify_grade(r, slot[0].split('-')[1])
                if contracts.setdefault(slot[0], contract) != contract:
                    reasons.add('quality_unverified')
            except (KeyError, ValueError, TypeError, AttributeError):
                reasons.add('quality_unverified')
                rows.append((*slot, row))
                continue
            row = usage(r.get('raw'), r.get('expected'), complete=r.get('complete'),
                        single_turn=r.get('single_turn', False))
            if row['level'] != 'unverified':
                try:
                    check(verified_retries(r), 'ambiguous retries')
                except (ValueError, KeyError, TypeError):
                    reasons.add('retry_unverified')
                    row = {'level': 'unverified'}
            if row['level'] != 'unverified' and r['grade']['success'] and (
                    row['inputs'] == 0 or row['outputs'] == 0):
                row = {'level': 'unverified'}
            if row['level'] != 'unverified':
                row['contract'] = contract
                grade_data = r['grade']
                parts = grade_data['components']
                row['quality'] = {k: parts.get(k) for k in ('correctness', 'regression')}
                if slot[0].endswith('review'):
                    row['quality'].update({k: grade_data.get(k) for k in
                                           ('precision', 'recall', 'missed_p1', 'false_positives')})
                    if grade_data.get('missed_p1') != 0:
                        reasons.add('failed_quality_check')
                if None in row['quality'].values():
                    reasons.add('quality_unverified')
                row.update(rating=r['grade']['score'], success=r['grade']['success'],
                           retries=count(r['retries']), elapsed_ms=count(r['elapsed_ms']))
                if row['cached'] is None:
                    reasons.add('unknown_cache')
                if r.get('loaded') is not True:
                    reasons.add('instructions_unverified')
                if not row['success']:
                    reasons.add('failed_quality_check')
        rows.append((*slot, row))
    summary = summarize(rows)
    if summary['incomplete']:
        reasons.add('incomplete')
    invalid = {(c, r) for c, r, _, _, m in rows if m['level'] == 'unverified'}
    usable = [row for row in rows if row[:2] not in invalid]
    # Bucket by candidate position after normalizing against its own matched baseline.
    paired = {(c, r, a): m for c, r, _, a, m in usable}
    by_position = {p: {} for p in (1, 2, 3)}
    for a, b in ('AB', 'BC', 'AC'):
        for position in by_position:
            ratios = []
            for c, r, p, arm, m in usable:
                if arm == b and p == position:
                    base = paired[c, r, a]['total']
                    if base:
                        ratios.append(100 * (base - m['total']) / base)
            by_position[position][a+b] = statistics.mean(ratios) if ratios else None
        rates = [v[a+b] for v in by_position.values() if v[a+b] is not None]
        if rates and min(rates) < 0 < max(rates):
            reasons.add('position_reversal')
    by_domain = {key: summarize([row for row in rows if row[0].startswith(key)])
                 for key in ('work', 'personal')}
    for section in [summary, *by_domain.values()]:
        for pair in ('AB', 'BC', 'AC'):
            total = section[pair]['saving_pct']
            uncached = section[pair]['uncached_saving_pct']
            if total is not None and uncached is not None and total * uncached < 0:
                reasons.add('cache_reversal')
        if section['BC']['saving_pct'] is None or section['BC']['saving_pct'] < (5 if section is summary else 0):
            reasons.add('threshold')
    for (case, repeat, arm), m in paired.items():
        for reference in 'ABC'[:'ABC'.index(arm)]:
            previous = paired[case, repeat, reference]['quality']
            for k, value in m['quality'].items():
                if value is not None and previous[k] is not None:
                    worse = value > previous[k] if k in ('false_positives', 'missed_p1') else value < previous[k]
                    if worse:
                        reasons.add('quality_regression')
    for case in CASES:
        scores = [[m['rating'] for c, _, _, a, m in usable if c == case and a == arm] for arm in 'ABC']
        if all(scores):
            a, b, c = map(statistics.mean, scores)
            if b < a or c < max(a, b):
                reasons.add('quality_regression')
    return dict(summary=summary, by_domain=by_domain, by_position=by_position, hold=sorted(reasons),
                observations=rows, model_calls=0, billing=None)


BASE_COMMIT = '297cc14b1d49af5724f7f87231a08a307fd78bc5'
BASE_HASH = 'b961d90d7a9219317b054a1d793623d265ad5975f788ab0cf39e6cdea65e46d2'


def stage_sources(parent):
    """Copy trusted Kit payloads only. Never expose project memory to the benchmark."""
    parent.mkdir()
    archive = subprocess.check_output(['git', 'archive', BASE_COMMIT, 'templates', 'VERSION',
                                       'scripts', 'docs', 'prompts'], cwd=ROOT)
    files = {p.relative_to(ROOT) for p in _iter_installable_source_files(ROOT)}
    with tarfile.open(fileobj=io.BytesIO(archive)) as source:
        for member in source:
            if member.isfile() and '..' not in Path(member.name).parts and not Path(member.name).is_absolute():
                dst = parent/'A'/member.name
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(source.extractfile(member).read())
                dst.chmod(member.mode & 0o777)
    # Resolve A using the pinned commit's own inventory, independent of B and C.
    baseline = subprocess.check_output([sys.executable, '-I', '-B', '-c',
        'import sys,pathlib;sys.path.insert(0,"scripts");import omc_source_hash as s;'
        'print(s.source_sha256(pathlib.Path.cwd()))'], cwd=parent/'A', text=True).strip()
    check(baseline == BASE_HASH, 'baseline payload mismatch')
    for arm in 'BC':
        for name in files:
            dst = parent/arm/name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT/name, dst)
        check(source_sha256(parent/arm) == source_sha256(ROOT), 'copy drift')
    shutil.copy(Path(__file__).with_name('AGENTS.compact.md'), parent/'C/templates/AGENTS.md')
    return {'A': baseline, **{arm: source_sha256(parent/arm) for arm in 'BC'}}


PUBLIC_CONTRACTS = ('scripts/test_install_whitelist.py', 'scripts/test_install.py',
                    'scripts/test_codex_only_install.py', 'scripts/test_omc_setup_smoke.py')


PUBLIC_CHANGES = (*PUBLIC_CONTRACTS, 'scripts/install.py', 'scripts/omc_source_hash.py',
                  'scripts/omc.py', 'scripts/omc_peer_review.py', 'scripts/omc_skill_benchmark.py',
                  'docs/kit_map.md', 'docs/quickstart_kr.md', 'tools/install_comparison.py',
                  'tools/AGENTS.compact.md')


def public_candidate(target):
    """Start with the tracked repository, overlay only reviewed publication paths."""
    target.mkdir()
    head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    archive = subprocess.check_output(['git', 'archive', head], cwd=ROOT)
    with tarfile.open(fileobj=io.BytesIO(archive)) as source:
        for member in source:
            name = Path(member.name)
            check(not name.is_absolute() and '..' not in name.parts and '.git' not in name.parts, 'path')
            if member.isdir():
                continue
            check(member.isfile(), 'unsupported archive entry')
            dst = target/name
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(source.extractfile(member).read())
            dst.chmod(member.mode & 0o777)
    for name in PUBLIC_CHANGES:
        src = ROOT/name
        check(src.resolve() == src and src.is_file(), 'invalid candidate path')
        shutil.copy(src, target/name)
    check(source_sha256(target) == source_sha256(ROOT), 'unlisted install changes')
    return head


def public_probe(target):
    head = public_candidate(target)
    results = {}
    for name, args in [('contracts', ['-m', 'pytest', '-q', '-p', 'no:cacheprovider', *PUBLIC_CONTRACTS[:-1]]),
                       ('smoke', [PUBLIC_CONTRACTS[-1]])]:
        result = subprocess.run([sys.executable, '-B', *args], cwd=target, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=600)
        results[name] = dict(code=result.returncode,
                             failures=[line for line in result.stdout.splitlines() if line.startswith('FAILED ')],
                             tail=(result.stdout + result.stderr).splitlines()[-3:])
    return dict(head=head, candidate=source_sha256(target), results=results,
                contracts=list(PUBLIC_CONTRACTS),
                public_install_contract='failed' if any(r['code'] for r in results.values()) else 'passed',
                local_regression='not_run_here', public_full_regression='not_run', github_actions='not_run',
                blocked=any(r['code'] for r in results.values()))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='new directory outside projects for isolated copies')
    parser.add_argument('--public-check', action='store_true', help='probe committed installation tests only')
    args = parser.parse_args()
    parent = args.output.resolve()
    check(not parent.is_relative_to(ROOT), 'use a separate work directory')
    if args.public_check:
        result = public_probe(parent)
        print(json.dumps(result, indent=2))
        sys.exit(int(result['blocked']))
    parent.mkdir()
    hashes = stage_sources(parent/'sources')
    print(json.dumps(dict(source_hashes=hashes, baseline=BASE_COMMIT, calls=0,
                          arms=benchmark(parent/'sources', parent/'runs')), indent=2))
