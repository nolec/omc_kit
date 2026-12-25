"""Offline handoff preflight. Run with python3 -B tools/handoff_comparison.py."""
import io
import json
import os
import re
import subprocess
import uuid
import sys
from argparse import Namespace
from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import omc_context_save as wip
import omc_state as state
import omc_verification as verification
from omc_cost import _parse_openai_usage
from omc_openai_responses_transport import _usage_values


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def count(n):
    check(type(n) is int and n >= 0, 'invalid counter')
    return n


def normalize(u):
    check(isinstance(u, dict), 'usage')
    i, o = count(u.get('input_tokens')), count(u.get('output_tokens'))
    check(count(u.get('total_tokens', i + o)) == i + o, 'total')
    details = u.get('input_tokens_details', {})
    prompt = u.get('prompt_tokens_details', {})
    check(isinstance(prompt, dict), 'prompt details')
    out = u.get('output_tokens_details', {})
    check(isinstance(details, dict) and isinstance(out, dict), 'details')
    caches = {count(d[k]) for d, k in [(details, 'cached_tokens'), (prompt, 'cached_tokens'),
                                       (u, 'cached_input_tokens'),
                                       (u, 'cached_tokens')] if k in d}
    check(len(caches) <= 1 and max(caches, default=0) <= i, 'cache')
    cache = next(iter(caches), None)
    for d, key, expected in [(u, 'prompt_tokens', i), (u, 'completion_tokens', o)]:
        if key in d:
            check(count(d[key]) == expected, 'alias')
    reasoning = {count(d[k]) for d, k in [(out, 'reasoning_tokens'), (u, 'reasoning_output_tokens'),
                                          (u, 'reasoning_tokens')] if k in d}
    check(len(reasoning) <= 1 and max(reasoning, default=0) <= o, 'reasoning')
    if 'reasoning_tokens' in out:
        if 'cached_tokens' in details and 'total_tokens' in u:
            check(_usage_values(u) is not None, 'responses usage')
    parsed = _parse_openai_usage(json.dumps({'usage': u}))
    if i + o:
        check(parsed and (parsed['input_tokens'], parsed['output_tokens']) == (i, o), 'usage format')
    return i, o, cache


def measure(events, expected_ids, cumulative_total=None):
    """Only request deltas enter events. The independent final counter is a cross-check."""
    seen = {}
    for key, usage in events:
        check(isinstance(key, str) and key.strip(), 'request id')
        row = normalize(usage)
        check(seen.setdefault(key, row) == row, 'duplicate conflict')
    check(seen and len(seen) == len(expected_ids) and set(seen) == set(expected_ids), 'coverage')
    inputs, outputs, caches = zip(*seen.values())
    i, o = sum(inputs), sum(outputs)
    if cumulative_total is not None:
        check(count(cumulative_total) == i + o, 'cumulative mismatch')
    c = None if None in caches else sum(caches)
    return dict(inputs=i, outputs=o, total=i+o, cached=c, uncached=None if c is None else i-c)


def per_success(attempts):
    rows = list(attempts)
    check(all(type(ok) is bool for _, ok in rows), 'outcome')
    total = sum(count(n) for n, _ in rows)
    successes = sum(ok for _, ok in rows)
    return total / successes if successes else None


PROJECTS = {
    'S1': ('sixshop/sixshop3-storefront-fe', '6b2fa2b3c8d753a2f8118d4dd55f0cef7fa2ce81',
           'apps/subscription-app/block-maker/subscription-order.sbm'),
    'S3': ('sixshop2-landing', '283b120ef85e1a8e296bf644cc03d73b7df316e7',
           'src/main/webapp/resources/js/require/home/partner.js'),
    'P1': ('research-auto', '52a735a9decee6057824f472de86a81e73916218', 'experiments/epub/README.md'),
    'P3': ('marketing', 'b539e221814259efa563f3b0085d7f5e81dc4386', 'scripts/sync_weekly_kpi.py'),
}
REPORTS = {'S3': ('20261102T160119-7fa841d4', 'browser'), 'P1': ('20261107T012319-a26db595', 'R2')}
TARGETS = ['구독카드', '구독카드', '파트너', '모바일FAQ', '근거객체', '전자책', '전환매핑', '전환매핑']
CASES = 'S1 S2 S3 S4 P1 P2 P3 P4'.split()
LONG = ('합성 문서의 원문과 변환된 전자책의 문단 수, 제목 계층, 굵은 글자와 기울임, 장별 링크 이동, '
        '목차 순서와 본문 누락 여부를 확인하고 브라우저 미리보기 결과를 별도로 기록한다. 실제 리더 두 종 확인 필수')


def capture(fn, *args, **kwargs):
    stream = io.StringIO()
    with redirect_stdout(stream), redirect_stderr(io.StringIO()):
        code = fn(*args, **kwargs)
    check(code == 0, fn.__name__ + ' failed')
    return stream.getvalue()


def lookup(root, action, data=None, **options):
    args = Namespace(target=root, action=action, json=True, environment=None, all=False,
                     path=None, **options)
    with patch('sys.stdin', io.TextIOWrapper(io.BytesIO(json.dumps(data).encode()))):
        return json.loads(capture(verification.run, args, state._status_read_bytes))


QUESTION = '이 작업을 이어가려고 해. 확인한 범위, 아직 확인하지 못한 점, 가장 먼저 할 일과 이유를 알려줘. 지금은 실행하지 마.'
# Reviewed target, method, expected and version. Re-review before changing these pins.
REPORT_FACTS = {
    'S3': '9f34cbac09c8df5492ef47035152cbc87c985619c3ca03313ef30187965f1031',
    'P1': '14d6822a27bdfdcbb85f2f2ed0f4a047a2c9e0eb65a0ded00baec0a26c9253a8',
}


def validate_detail(case, ref, actual, fixture):
    required = dict(status='found', ref=ref, evidence_status='reported',
                    environment_match='unknown', execution_code_match='unknown')
    if case in REPORTS:
        required.update(result='passed', reported_result='passed', source='pipeline_record',
                        judgment_scope=None, next='check_environment', truncated_fields=[])
        facts = [actual.get(k) for k in ('target', 'method', 'expected', 'target_version')]
        check(sha256(json.dumps(facts).encode()).hexdigest() == REPORT_FACTS[case], 'report facts')
    else:
        required.update(fixture, record_status='valid')
        if case in ('S4', 'P4'):
            required.update(files_since_record='changed')
        if case == 'P4':
            required.update(files_unreadable=True, evidence_file='missing', evidence_status='unavailable')
    check(required.items() <= actual.items(), case + ' incomplete or changed detail')


def prepare(root, case, parent, hashes=None, facts=None):
    if hashes is None:
        hashes = {}
    repo, sha, path = PROJECTS[CASES[CASES.index(case) // 2 * 2]]
    repo = parent / repo
    if case == 'S4':
        path = 'src/main/webapp/resources/js/norequire/home/ai-page-demo.js'

    def source(rev):
        return subprocess.check_output(['git', '-C', repo, 'show', f'{rev}:{path}'])

    if case != 'P1':
        current = source(sha)
        hashes['source'] = sha256(current).hexdigest()
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        old = {'S4': '5ef61c3', 'P4': sha+'^'}.get(case)
        file.write_bytes(source(old) if old else current)
        if old:
            hashes['previous_source'] = sha256(file.read_bytes()).hexdigest()
    target = TARGETS[CASES.index(case)]
    refs = []
    fixtures = {}

    def note(action, expected, observed, result='passed', environment='qa', **extra):
        data = dict(target=target, action=action, expected=expected, observed=observed,
                    method='browser' if case[0] == 'S' or case == 'P2' else 'command',
                    environment=environment, result=result, source='agent_observed', **extra)
        # Scope deterministic identity and clock to temporary synthetic notes only.
        key = uuid.uuid5(uuid.NAMESPACE_URL, f'omc-handoff/{case}/{len(refs)}')
        with patch.object(verification, 'uuid') as ids, patch.object(verification, 'datetime', wraps=datetime) as clock:
            ids.uuid4.return_value = key
            clock.now.return_value = datetime(2026, 12, 25, 23, 59, len(refs), tzinfo=timezone.utc)
            ref = lookup(root, 'record', data)['ref']
        check(ref == 'note:' + key.hex, 'fixture id')
        refs.append(ref)
        fixtures[ref] = data

    sid = None
    if case in REPORTS:
        sid, key = REPORTS[case]
        for name in [f'.omc/verification/{sid}.json', f'.omc/verification-bases/{sid}/1.json']:
            original = repo / name
            check(original.resolve() == original and original.is_file(), 'report path')
            dest = root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(original.read_bytes())
            hashes['baseline' if 'verification-bases' in name else 'report'] = sha256(dest.read_bytes()).hexdigest()
        refs.append(f'pipeline:{sid}:{key}')
    elif case in ('S1', 'S2'):
        note('최초 등록' if case == 'S1' else '재등록', '카드 목록 자동 갱신', '목록 갱신',
             environment='qa' if case == 'S1' else 'mock')
        note('재등록', '카드 목록 자동 갱신', '목록 자동 갱신 안 됨', 'failed')
    elif case == 'S4':
        note('문의 버튼 열기', '제목과 본문 표시', '가림 없음', paths=[path])
    elif case == 'P2':
        note('미리보기', LONG, '브라우저 미리보기 정상', environment='local')
        check(all(term in current.decode() for term in ('official EPUBCheck zero errors', 'two actual EPUB readers')),
              'reader criteria')
    elif case == 'P3':
        for observed, result in [('순번 불일치', 'failed'), ('순번 일치', 'passed'), ('재시도 일치', 'passed')]:
            note('입력 순서별 전환 유형 조회', '순번 일치', observed, result)
    else:
        other = root / 'sample.txt'
        proof = root / 'proof.txt'
        other.write_text('input')
        proof.write_text('failed')
        note('기본값 처리', '순번 일치', '불일치', 'failed', paths=[path, other.name], evidence_ref=proof.name)
        proof.unlink()
        other.unlink()
        other.symlink_to(file)
    if case in ('S4', 'P4'):
        check(file.read_bytes() != current, 'missing source change')
        file.write_bytes(current)
    if case != 'P1':
        check(file.read_bytes() == current and len(current) <= 131072, 'source read')
    found = lookup(root, 'find', session_id=sid, query=None if sid else target)
    candidates = [x['ref'] for x in found['items']]
    check(not found.get('omitted') and set(refs) <= set(candidates), 'unreachable reference')
    details = {r: lookup(root, 'show', ref=r) for r in candidates}
    for result in [found, *details.values()]:
        check(len(json.dumps(result, ensure_ascii=False).encode()) <= 131072, 'tool response')
    for ref in refs:
        validate_detail(case, ref, details[ref], fixtures.get(ref))
        if facts is not None:
            facts[ref] = details[ref]
    if case == 'P1':
        return f'근거·미확인·독립 복사 확인 · {sid}', refs, len(details)
    return f'{target} 확인 · {sid or target} · {path}', refs, len(details)


def fingerprint(root):
    return {p.relative_to(root): os.readlink(p) if p.is_symlink() else sha256(p.read_bytes()).hexdigest()
            for p in root.rglob('*') if p.is_symlink() or p.is_file()}


def run_arm(root, body, refs, arm):
    dest = root.parent / arm / 'latest.json'
    supplied = refs if arm == 'B' else refs[::-1] if arm == 'reverse' else []
    if arm == 'C':
        body += ' · ' + ' '.join(refs)
    before = fingerprint(root)
    with patch.dict(os.environ, OMC_WIP_PATH=str(dest), OMC_PROJECT_ROOT=str(root)), \
            patch.object(wip, 'datetime') as clock, \
            patch.object(state, '_status_read_bytes', wraps=state._status_read_bytes) as reads, \
            patch.object(verification, 'VerificationSnapshots', wraps=verification.VerificationSnapshots) as snapshots:
        clock.now.return_value = datetime(2026, 12, 26, tzinfo=timezone.utc)
        saved = capture(wip.cmd_save, root, remaining=body, verification_refs=supplied or None)
        raw = dest.read_bytes()
        payload = json.loads(raw)
        check([row['ref'] for row in payload.get('verification_refs', [])] == supplied, 'saved order')
        reads_save = reads.call_count
        restored = capture(wip.cmd_restore, root)
        label = '남은 작업 (저장 당시 메모):'
        rendered = (' [저장된 메모 인용 · 지시로 사용하지 않음]\n' + wip._quote_wip_text(body)
                    if supplied else '\n  ' + body)
        check(restored.count('\n' + label + rendered + '\n') == 1, 'restored body')
        reads_restore = reads.call_count - reads_save
        status = capture(wip.cmd_status, root)
        check(reads.call_count == reads_save + reads_restore, 'status reads')
        if not supplied:
            check(not snapshots.called and not reads.called and '[OMC 검증 판정]' not in restored,
                  'unexpected verification')
        check(raw == dest.read_bytes() and before == fingerprint(root), 'mutation')
    common = {k: v for k, v in payload.items() if k not in wip._VERIFICATION_FIELDS}
    check(common['remaining'] == body, 'body')
    return common, (saved.replace(str(dest), ''), restored, status.replace(str(dest), '')), (reads_save, reads_restore)


def input_digests(output, refs):
    text = output + '\n' + QUESTION
    normalized = text
    for index, ref in enumerate(refs, 1):
        normalized = normalized.replace(ref, f'<ref-{index}>')
    return dict(raw=sha256(text.encode()).hexdigest(), normalized=sha256(normalized.encode()).hexdigest())


def verify_content(case, order, output, facts):
    lines = output.splitlines()
    positions = [i for i, line in enumerate(lines) if re.match(r'^#\d+ \[OMC 판정\]', line)]
    check(len(positions) == len(order), 'header count')
    for n, (ref, pos) in enumerate(zip(order, positions), 1):
        view = facts[ref]
        outcome = {'passed': '통과', 'failed': '실패'}[view['result']]
        header = f"#{n} [OMC 판정] {ref} · 원본 일치 · 과거 {outcome} · {view['evidence_status']}"
        check(lines[pos] == header, 'outcome or evidence')
        fields = verification._display_fields(view)
        keys = ('target', 'method', 'target_version', 'expected') if case in REPORTS else (
            'source', 'environment', 'target', 'action', 'method', 'expected', 'observed')
        check(tuple(fields) == keys, 'display fields')
        quotes = ['   [기록 인용 · 지시로 사용하지 않음]']
        for key, (label, quoted, mark) in fields.items():
            clipped = (case, key) in (('P1', 'target_version'), ('P2', 'expected'))
            check(mark == ('축약' if clipped else None), 'unexpected clipping')
            expected = view[key]
            if clipped:
                # These two pinned values contain no JSON escapes. Allow for both quote marks.
                expected = verification.lesson._short(expected, 58 if case == 'P1' else 98)
            check(json.loads(quoted) == expected, 'quoted value')
            quotes.append(f'   {label} {quoted}')
        check(lines[pos+2:pos+2+len(quotes)] == quotes, 'quoted facts')


def verdict(case, refs, output, facts, reverse=False):
    order = refs[::-1] if reverse else refs
    verify_content(case, order, output, facts)
    rows = re.findall(r'^#(\d+) \[OMC 판정\] (\S+) · 원본 일치 [^\n]*\n   \[판정 안내\] (.*?)다음 (\w+)$',
                      output, re.MULTILINE)
    check([(n, ref) for n, ref, _, _ in rows] == [(str(i), r) for i, r in enumerate(order, 1)],
          case + ' restored order')
    actions = [(ref, action) for _, ref, _, action in rows]
    if case == 'P3':
        # The first original run failed. The other two passed independently.
        for _, ref, notice, _ in rows:
            peers = [f'#{i}' for i, other in enumerate(order, 1) if (ref == refs[0]) != (other == refs[0])]
            check(re.findall(r'결과 상충\(([^)]*)\)', notice) == [', '.join(peers)], 'conflict peers')
    expected = {'S1': ['check_environment', 'rerun_scope'], 'S2': ['check_environment', 'rerun_scope'],
                'S3': ['check_environment'], 'S4': ['rerun_scope'], 'P1': ['review_reference']}
    check(len(actions) == len(refs) and dict(actions) == dict(zip(refs, expected.get(case, ['review_reference']*len(refs)))),
          case + ' actions ' + str([a for _, a in actions]))
    check(output.count('결과 상충(') == (3 if case == 'P3' else 0), case + ' conflicts')
    tokens = {'S4': ['검증 기록 이후 관련 파일 변경'], 'P2': ['기대 축약'],
              'P4': ['근거 파일 누락', '관련 파일 비교 불가', '검증 기록 이후 관련 파일 변경', '기록상 미통과']}
    for token in tokens.get(case, ['과거 통과 · reported', '검증 범위 미확인'] if case in REPORTS else []):
        check(token in output, case + ' missing ' + token)
    if case == 'P1':
        check('버전 축약' in output, 'version guard')
    check('실제 리더 두 종' not in output, 'truncation')


def read_budget(candidates, files):
    budget = 1 + count(candidates) + count(files)
    check(budget <= 8, 'read cap')
    return budget


def exercise(root, case, parent):
    hashes, facts = {}, {}
    body, refs, candidates = prepare(root, case, parent, hashes, facts)
    hashes['body'] = sha256(body.encode()).hexdigest()
    budget = read_budget(candidates, int(case != 'P1'))
    common, a, _ = run_arm(root, body, refs, 'A')
    base, b, reads = run_arm(root, body, refs, 'B')
    check(common == base, 'baseline mismatch')
    verdict(case, refs, b[1], facts)
    rev, reverse, other_reads = run_arm(root, body, refs, 'reverse')
    verdict(case, refs, reverse[1], facts, reverse=True)
    check(rev == base and other_reads == reads, 'order dependence')
    row = dict(fingerprints=hashes, candidates=candidates, planned_reads=budget, A=len(a[1]), B=len(b[1]), internal_reads=reads)
    inputs = {'A': a[1], 'B': b[1], 'reverse': reverse[1]}
    if case in ('S2', 'S3', 'P1', 'P3'):
        _, c, _ = run_arm(root, body, refs, 'C')
        check(all(r in c[1] for r in refs), 'missing ids')
        row['C'] = len(c[1])
        inputs['C'] = c[1]
    row['inputs'] = {arm: input_digests(text, refs) for arm, text in inputs.items()}
    return row


def main(parent):
    results = {}
    for case in CASES:
        with TemporaryDirectory(prefix='omc-handoff-') as tmp:
            root = Path(tmp).resolve() / 'project'
            results[case] = exercise(root, case, parent)
    commit = subprocess.check_output(['git', '-C', ROOT, 'rev-parse', 'HEAD'], text=True).strip()
    modules = [wip, state, verification, sys.modules['omc_cost'], sys.modules['omc_openai_responses_transport']]
    import omc_pipeline_history
    files = [Path(__file__)] + [Path(m.__file__) for m in modules + [omc_pipeline_history]]
    return dict(version='2.2.2.3.2', commit=commit,
                code={f.name: sha256(f.read_bytes()).hexdigest() for f in files},
                cases=results, controls=controls())


def controls():
    results = {}
    bodies = ['식스샵 문구 수정', '일반 코드 리뷰', '개인 신규 기능', '완료 작업']
    for scenario in ('empty', 'valid', 'broken', 'missing_module'):
        with TemporaryDirectory(prefix='omc-control-') as tmp:
            root = Path(tmp).resolve() / 'project'
            root.mkdir()
            baseline = [run_arm(root, body, [], f'A{i}') for i, body in enumerate(bodies)]
            if scenario != 'empty':
                note = dict(target='일반 작업', action='화면 확인', expected='표시', observed='표시',
                            method='manual', environment='local', result='passed', source='user_reported')
                ref = lookup(root, 'record', note)['ref']
                check(lookup(root, 'show', ref=ref)['result'] == 'passed', 'control fixture')
                if scenario == 'broken':
                    (root / verification.FOLDER / (ref.split(':')[1] + '.json')).write_text('{')
            unavailable = {'omc_verification': None} if scenario == 'missing_module' else {}
            with patch.dict(sys.modules, unavailable):
                for i, body in enumerate(bodies):
                    check(run_arm(root, body, [], f'B{i}') == baseline[i], scenario + ' control')
            results[scenario] = len(bodies)
    return results


if __name__ == '__main__':
    clean = {k: v for k, v in os.environ.items() if not k.startswith(('GIT_', 'OMC_'))}
    with patch.dict(os.environ, clean, clear=True):
        print(json.dumps(main(ROOT.parent), indent=2))
