"""Offline STEP 1. Only writes to unique temporary projects. No live provider."""
from concurrent.futures import ProcessPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

import handoff_comparison as h
from handoff_comparison import ROOT, check, sha256
from omc_install_audit import audit_target


def classify(raw, expected, *, whole_run=False):
    """Synthetic event contract. whole_run requires independent coverage evidence."""
    try:
        events, turns, totals = [], [], []
        for line in raw.splitlines():
            item = h.verification.decode_object(line)
            kind = item['type']
            if kind == 'request.completed':
                events.append((item['request_id'], item['usage']))
            elif kind == 'turn.completed':
                turns.append(item['usage'])
            elif kind == 'session.completed':
                totals.append(h.count(item['total_tokens']))
            else:
                check(kind == 'tool' and 'usage' not in item, 'unknown event')
        check(len(totals) <= 1, 'multiple totals')
        if turns:
            check(len(turns) == 1 and not events and not expected, 'ambiguous turn')
            i, o, _ = h.normalize(turns[0])
            check(not totals or totals == [i + o], 'turn mismatch')
            return dict(level='total_only' if whole_run else 'turn_only', total=i+o)
        values = h.measure(events, expected, totals[0] if totals else None)
        return dict(level='requests' if values['cached'] is not None else 'total_only', **values)
    except (KeyError, TypeError, ValueError):
        return dict(level='unverified')


def environment(root):
    home = root.parent / 'home'
    home.mkdir(exist_ok=True)
    return dict(PATH=os.defpath + ':/usr/local/bin:/opt/homebrew/bin', HOME=str(home),
                CODEX_HOME=str(home / 'codex'), TMPDIR=str(home), OMC_PROJECT_ROOT=str(root),
                GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_OPTIONAL_LOCKS='0',
                GIT_AUTHOR_DATE='2026-12-25T00:00:00Z', GIT_COMMITTER_DATE='2026-12-25T00:00:00Z', GIT_ALLOW_PROTOCOL='', GIT_NO_LAZY_FETCH='1', PYTHONDONTWRITEBYTECODE='1',
                PYTHONNOUSERSITE='1', LC_ALL='en_US.UTF-8')


def command(root, *args, data=None, allowed=(0,), **env):
    proc = subprocess.run(args, cwd=root, env={**environment(root), **env}, input=data,
                          capture_output=True, text=True, timeout=60)
    if proc.returncode not in allowed:
        raise RuntimeError((Path(args[0]).name, proc.returncode, proc.stderr[-350:], proc.stdout[-180:]))
    return proc


def replay(installed=ROOT):
    a = dict(type='request.completed', request_id='a',
             usage=dict(input_tokens=800, output_tokens=90, cached_input_tokens=460))
    b = dict(type='request.completed', request_id='b',
             usage=dict(input_tokens=300, output_tokens=40, input_tokens_details={'cached_tokens': 0},
                        output_tokens_details={'reasoning_tokens': 20}, total_tokens=340))
    stream = '\n'.join(map(json.dumps, [a, dict(type='tool'), a, b, dict(type='session.completed', total_tokens=1230)]))
    samples = dict(requests=stream, flat=json.dumps(a), timeout=stream, failure=json.dumps(a),
                   retry=json.dumps(b), write_error=stream, partial=stream+'\n{',
                   turn=json.dumps(dict(type='turn.completed', usage=a['usage'])))
    with TemporaryDirectory(prefix='omc-usage-') as tmp:
        root = Path(tmp).resolve() / 'project'
        root.mkdir()
        (root / 'scripts').symlink_to(installed / 'scripts')
        result = json.loads(command(root, sys.executable, '-I', '-B', Path(__file__).with_name('offline_headless.py'),
                                    data=json.dumps(samples)).stdout)
    for name, sample in samples.items():
        item = result[name]
        check(item['code'] == {'timeout': 124, 'failure': 1}.get(name, 0), 'exit code')
        check(item['logged'] == (name != 'write_error'), 'logging')
        check(item['raw'] == ('' if name == 'timeout' else sample), 'raw stream')
    requests = classify(result['requests']['raw'], ['a', 'b'])
    check(requests['total'] == 1230 and requests['cached'] == 460, 'aggregate')
    check(classify(result['partial']['raw'], ['a', 'b'])['level'] == 'unverified', 'partial')
    check(classify(result['turn']['raw'], [])['level'] == 'turn_only', 'turn')
    check(classify(result['retry']['raw'], ['b'])['cached'] == 0, 'retry')
    check(classify(result['failure']['raw'], ['a'])['cached'] == 460, 'failed attempt usage')
    turn = classify(result['turn']['raw'], [], whole_run=True)
    check(turn == dict(level='total_only', total=890), 'whole turn')
    return dict(synthetic_turn=turn, failure_preserved=True, log_failure_detected=True,
                requests=requests, timeout=classify(result['timeout']['raw'], ['a', 'b'])['level'],
                last_row=result['requests']['tokens'], flat_cache=result['flat']['tokens']['cache_read_tokens'],
                attempts=len(samples), live='unverified')


def git(root, *args):
    return command(root, 'git', '-c', 'core.hooksPath=/dev/null', *args).stdout.strip()


def audit(root):
    record = audit_target(root, trusted_source_root=ROOT)
    return {key: record[key] for key in ('installed_integrity_status', 'source_freshness_status',
                                         'quality_gate_readiness', 'verification_status')}


RECEIPT = '.omc/install-receipt.json'
META = '.omc/install-source.json'


def managed(root):
    entries = json.loads((root / RECEIPT).read_text())['entries']
    return {name: row['target_sha256'] for name, row in entries.items()
            if row['policy'] in ('managed_exact', 'managed_generated')}


def copy_install(repo, root):
    entries = managed(repo)
    for name in [*entries, RECEIPT, META]:
        src = repo / name
        check(src.resolve() == src and src.is_relative_to(repo) and src.is_file(), 'receipt path')
        if name in entries:
            check(sha256(src.read_bytes()).hexdigest() == entries[name], 'managed drift')
        dest = root / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
    return len(entries)


def install(root, update):
    flags = ['--auto-update'] if update else []
    return command(root, sys.executable, '-B', ROOT / 'scripts/install.py', '--target', root,
                   '--with-omc-cleanup', *flags).stdout


def init(root):
    root.mkdir()
    git(root, 'init', '-q')
    (root / 'sentinel.txt').write_text('preserve')
    git(root, 'add', 'sentinel.txt')
    git(root, '-c', 'user.name=Offline', '-c', 'user.email=offline@example.invalid',
        'commit', '-qm', 'offline fixture')


def cli(root, script, *args, slot='legacy', allowed=(0,)):
    dest = root.parent / slot / 'latest.json'
    return command(root, sys.executable, '-B', root / 'scripts' / script, *args,
                   OMC_WIP_PATH=str(dest), allowed=allowed)


def wip(root, *args, **kwargs):
    return cli(root, 'omc_context_save.py', *args, **kwargs)


def state(root, *args):
    return json.loads(cli(root, 'omc_state.py', 'verification', *args, '--json').stdout)


def ordinary(root, legacy=False):
    for body in ('first', 'second'):
        wip(root, 'save', '--remaining', body)
    before = h.fingerprint(root.parent / 'legacy')
    check('second' in wip(root, 'restore').stdout and 'first' in wip(root, 'restore', '--previous').stdout,
          'ordinary restore')
    check('second' in wip(root, 'status').stdout, 'status')
    if legacy:
        result = wip(root, 'save', '--verification-ref', 'pipeline:s:tests', allowed=(2,))
        check('--verification-ref' in result.stderr, 'unexpected legacy refusal')
    check(before == h.fingerprint(root.parent / 'legacy'), 'WIP mutation')
    return before


def installed_case(installed, case):
    with TemporaryDirectory(prefix='omc-case-') as tmp:
        root = Path(tmp).resolve() / 'project'
        facts, hashes = {}, {}
        body, refs, n = h.prepare(root, case, ROOT.parent, hashes, facts)
        shutil.copytree(installed, root, dirs_exist_ok=True, symlinks=True)
        # The fixture commit is local, with only the selected project files staged.
        if 'source' in hashes:
            path = body.split(' · ')[-1]
            git(root, 'add', '-f', '--', path)
            git(root, '-c', 'user.name=Offline', '-c', 'user.email=offline@example.invalid',
                'commit', '-qm', 'selected source')
        frozen = h.fingerprint(root)
        selector = ('--session-id', h.REPORTS[case][0]) if case in h.REPORTS else ('--query', h.TARGETS[h.CASES.index(case)])
        found = state(root, 'find', *selector)
        candidates = [x['ref'] for x in found['items']]
        check(not found['omitted'] and len(candidates) == n and set(refs) <= set(candidates), 'installed find')
        for ref in candidates:
            detail = state(root, 'show', '--ref', ref)
            if ref in facts:
                check(detail == facts[ref], case + ' installed details')
        result = {}
        arms = ['A', 'B', 'reverse']
        if case in ('S2', 'S3', 'P1', 'P3'):
            arms.append('C')
        for arm in arms:
            supplied = refs if arm == 'B' else refs[::-1] if arm == 'reverse' else []
            remaining = body + (' · ' + ' '.join(refs) if arm == 'C' else '')
            args = [arg for ref in supplied for arg in ('--verification-ref', ref)]
            save = wip(root, 'save', '--remaining', remaining, *args, slot=arm)
            dest = root.parent / arm / 'latest.json'
            raw = dest.read_bytes()
            data = json.loads(raw)
            check(data['remaining'] == remaining and [x['ref'] for x in data.get('verification_refs', [])] == supplied,
                  'saved body or order')
            output = wip(root, 'restore', slot=arm).stdout
            wip(root, 'status', slot=arm)
            check(dest.read_bytes() == raw, 'changed WIP')
            if supplied:
                h.verdict(case, refs, output, facts, reverse=arm == 'reverse')
                check(h.wip._quote_wip_text(body) in output, 'quoted body')
            else:
                check(remaining in output and '[OMC 검증 판정]' not in output, 'ordinary body')
            check(frozen == h.fingerprint(root), 'project mutation')
            canonical = output.replace(data['saved_at'], '<time>')
            result[arm] = dict(h.input_digests(output, refs), stable=h.input_digests(canonical, refs)['normalized'],
                               warnings=len(save.stderr.splitlines()))
        return result


def snapshot(repo, key):
    def read(*args):
        return subprocess.check_output(['git', '--no-optional-locks', '-C', repo, *args],
                                       env=dict(PATH=os.defpath, GIT_NO_LAZY_FETCH='1', GIT_ALLOW_PROTOCOL='',
                                                GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1'))

    names = [RECEIPT, META, '.omc/cost_log.jsonl', '.omc/wip/latest.json',
             '.omc/wip/latest.previous.json', h.PROJECTS[key][2], *managed(repo)]
    if key == 'S3':
        names.append('src/main/webapp/resources/js/norequire/home/ai-page-demo.js')
    if key in h.REPORTS:
        sid = h.REPORTS[key][0]
        names.extend([f'.omc/verification/{sid}.json', f'.omc/verification-bases/{sid}/1.json'])
    values = [read('rev-parse', 'HEAD'), read('ls-files', '--stage', '-z'),
              read('-c', 'core.fsmonitor=false', 'status', '--porcelain', '-z')]
    check(values[0].decode().strip() == h.PROJECTS[key][1], 'source HEAD changed')
    for name in names:
        path = repo / name
        check(path.resolve() == path and path.is_relative_to(repo), 'source boundary')
        values.append(sha256(path.read_bytes()).digest() if path.is_file() else None)
    return values


def controls(root):
    bodies = ('식스샵 문구 수정', '일반 코드 리뷰', '개인 신규 기능', '완료 작업')

    def check_body(index, mode):
        slot = mode + str(index)
        text = bodies[index]
        wip(root, 'save', '--remaining', text, slot=slot)
        data = json.loads((root.parent / slot / 'latest.json').read_bytes())
        check('verification_refs' not in data, 'ordinary refs')
        outputs = [wip(root, action, slot=slot).stdout for action in ('restore', 'status')]
        check(all(text in out and '[OMC 검증 판정]' not in out for out in outputs), 'control output')
        return [s.replace(data['saved_at'], '').replace(data['saved_at'][:19], '') for s in outputs]

    baseline = [check_body(i, 'empty') for i in range(4)]
    note = dict(target='일반 작업', action='화면 확인', expected='표시', observed='표시',
                method='manual', environment='local', result='passed', source='user_reported')
    cmd = command(root, sys.executable, '-B', 'scripts/omc_state.py', 'verification', 'record',
                  '--stdin', '--json', data=json.dumps(note))
    ref = json.loads(cmd.stdout)['ref']
    check(state(root, 'show', '--ref', ref)['result'] == 'passed', 'control record')
    for mode in ('valid', 'broken', 'missing'):
        path = root / h.verification.FOLDER / (ref.split(':')[1] + '.json')
        if mode == 'broken':
            valid = path.read_bytes()
            path.write_text('{')
        if mode == 'missing':
            path.write_bytes(valid)
            (root / 'scripts/omc_verification.py').rename(root / 'disabled')
        before = h.fingerprint(root)
        check([check_body(i, mode) for i in range(4)] == baseline, 'control ' + mode)
        check(h.fingerprint(root) == before, 'control mutation')
    return 16


def project(key, fresh=False):
    repo = ROOT.parent / h.PROJECTS[key][0]
    before = snapshot(repo, key)
    try:
        source = audit(repo)
        check(source['installed_integrity_status'] == 'ok', 'source integrity')
        with TemporaryDirectory(prefix='omc-install-') as tmp:
            root = Path(tmp).resolve() / 'project'
            init(root)
            result = dict(source=source)
            if not fresh:
                count = copy_install(repo, root)
                baseline = ordinary(root, True)
                result['legacy'] = dict(managed=count, usage=replay(root), verification_ref=False,
                                        clone_audit=audit(root))
            install(root, not fresh)
            current = audit(root)
            check(current['verification_status'] == 'ok', 'installed audit')
            if not fresh:
                check(baseline == h.fingerprint(root.parent / 'legacy'), 'upgrade WIP')
                check('first' in wip(root, 'restore', '--previous').stdout, 'upgrade previous')
            files = managed(root)
            check('up_to_date' in install(root, True) and managed(root) == files, 'idempotence')
            check((root / 'sentinel.txt').read_text() == 'preserve', 'user file')
            result.update(audit=current, usage=replay(root), modules={k: v for k, v in files.items()
                          if k.startswith('scripts/') and k.endswith('.py')})
            start = h.CASES.index(key)
            result['cases'] = {c: installed_case(root, c) for c in h.CASES[start:start+2]}
            result['controls'] = controls(root)
            return result
    finally:
        check(before == snapshot(repo, key), 'source changed')


def main():
    with ProcessPoolExecutor(max_workers=3) as pool:
        fresh_job = pool.submit(project, 'S1', True)
        updates = dict(zip(h.PROJECTS, pool.map(project, h.PROJECTS)))
        fresh = fresh_job.result()
    check(all(v['modules'] == fresh['modules'] for v in updates.values()), 'module difference')
    for case, arms in fresh['cases'].items():
        for arm, row in arms.items():
            check(row['stable'] == updates['S1']['cases'][case][arm]['stable'], 'fresh mismatch')
    for row in [*updates.values(), fresh]:
        row['modules'] = sha256(json.dumps(row['modules'], sort_keys=True).encode()).hexdigest()
    return dict(kit=subprocess.check_output(['git', '-C', ROOT, 'rev-parse', 'HEAD'], text=True).strip(),
                sources={k:v[1] for k,v in h.PROJECTS.items()}, updates=updates, fresh=fresh, original_unchanged=True, live_usage='unverified')


if __name__ == '__main__':
    print(json.dumps(main(), indent=2))
