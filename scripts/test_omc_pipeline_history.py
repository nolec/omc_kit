"""Only generated projects and receipts. No workspace WIP or live sessions."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

import omc_pipeline_guard as guard
from test_omc_verification import call
from test_omc_validation_command import project, validation, freeze, cli

REF = 'pipeline:s:tests'


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def fixture(root, names=('tests',), **extra):
    basis = dict(session_id='s', revision=1, request='private request', approval_reference='approval',
                 checks=[dict(id=name, target='payment', method='command', pass_condition='목록 갱신',
                              target_version='v1') for name in names], **extra)
    report = dict(session_id='s', basis_sha256=guard._basis_digest(basis),
                  checks={c['id']: dict(definition_sha256=guard._check_digest(c), status='passed',
                                       evidence='private log', code_snapshot_sha256='a'*64)
                          for c in basis['checks']})
    put(root/'.omc/verification-bases/s/1.json', basis)
    path = root/'.omc/verification/s.json'
    put(path, report)
    return path, report


def show(root, ref=REF, code=0):
    return call(root, 'show', '--ref', ref, code=code)


def test_read_only(tmp_path):
    fixture(tmp_path)
    before = {p: p.stat().st_mtime_ns for p in tmp_path.rglob('*')}
    v = show(tmp_path)
    assert v['result'] == 'passed' and v['source'] == 'pipeline_record'
    assert v['expected'] == '목록 갱신' and v['evidence_status'] == 'reported'
    assert v['execution_code_match'] == v['environment_match'] == 'unknown'
    assert v['test_count'] is None and v['next'] == 'check_environment'
    assert 'private' not in json.dumps(v)
    assert before == {p: p.stat().st_mtime_ns for p in tmp_path.rglob('*')}


def test_priority_and_isolation(tmp_path):
    path, r = fixture(tmp_path, [f'c{i}' for i in range(14)])
    r['checks']['c13']['status'] = 'failed'
    r['checks']['c12']['evidence'] = ' '
    r['checks']['c11'].update(status='unrun', evidence='')
    put(path, r)
    out = call(tmp_path, 'find', '--session-id', 's', code=1)
    assert len(out['items']) == 10 and out['omitted'] == 4
    assert {v['ref'] for v in out['items'][:3]} == {f'pipeline:s:c{i}' for i in (11,12,13)}
    assert len(call(tmp_path, 'find', '--session-id', 's', '--all', code=1)['items']) == 14
    assert show(tmp_path, 'pipeline:s:c0')['result'] == 'passed'
    assert show(tmp_path, 'pipeline:s:c12', 1)['result'] == 'unknown'
    assert show(tmp_path, 'pipeline:s:c13')['next'] == 'rerun_scope'


@pytest.mark.parametrize('defect', ['basis','definition','snapshot','set','duplicate','revision','link',
                                    'generation','session','oversize','malformed'])
def test_untrusted(tmp_path, defect):
    path, r = fixture(tmp_path)
    if defect == 'basis':
        r['basis_sha256'] = '0'*64
    if defect == 'definition':
        r['checks']['tests']['definition_sha256'] = '0'*64
    if defect == 'snapshot':
        del r['checks']['tests']['code_snapshot_sha256']
    if defect == 'set':
        r['checks']['extra'] = {}
    if defect == 'generation':
        r['edit_resume'] = {}
    if defect == 'session':
        r['session_id'] = 'other'
    if defect == 'malformed':
        r['checks']['tests'] = []
    put(path, r)
    if defect == 'duplicate':
        path.write_text('{"session_id":"s",'+path.read_text()[1:])
    if defect == 'revision':
        put(tmp_path/'.omc/verification-bases/s/2.json', {})
    if defect == 'link':
        src = tmp_path/'.omc/verification-bases/s'
        src.rename(src.parent/'old')
        src.symlink_to('old')
    if defect == 'oversize':
        with path.open('ab') as stream:
            stream.truncate(9*1024*1024)
    v = show(tmp_path, code=1)
    assert v['result'] == 'unknown' and v['review_required']


def test_arguments(tmp_path):
    assert show(tmp_path, code=1)['status'] == 'absent'
    call(tmp_path, 'find', '--session-id', '../x', code=2)
    call(tmp_path, 'find', '--session-id', 's', '--environment', 'qa', code=2)
    call(tmp_path, 'find', '--query', 'abc', '--all', code=2)
    assert not list(tmp_path.iterdir())


def test_required_receipt_missing(tmp_path):
    fixture(tmp_path, validation_commands_policy_sha256='a'*64, run_id='run')
    assert show(tmp_path, code=1)['reason'] == 'receipt_missing'


def test_visual_missing(tmp_path):
    fixture(tmp_path, ['browser-visual-controlled'])
    assert show(tmp_path, 'pipeline:s:browser-visual-controlled', 1)['result'] == 'unknown'


@pytest.mark.parametrize('visual_input', [False, True])
def test_real_historical_jest(validation, monkeypatch, visual_input):
    root, proposal = validation
    proposal.update(session_id='s', run_id='run')
    if visual_input:
        import omc_visual_check as visual
        builder = '.omc/visual-input/build-pixels.cjs'
        policy = dict(schema_version='omc-visual-policy/v1', criteria=visual.CRITERIA,
                      variants=visual.VARIANTS, dprs=[1, 2], images_per_variant=2,
                      builder_inputs={builder: visual.sha((root/builder).read_bytes())})
        put(root/'.omc/visual-requirement.json', dict(profile=visual.AD_PROFILE, run_id='run', policy=policy))
    root, pin = freeze(validation)
    ref = json.loads(cli(root, 'run', '--profile', 'tests').stdout)['receipt']
    path, r = fixture(root, validation_commands_policy_sha256=pin['sha256'], run_id='run')
    item = r['checks']['tests']
    receipt = json.loads((root/ref['path']).read_text())
    item.update(validation_receipt=ref, code_snapshot_sha256=receipt['after'])
    put(path, r)
    (root/'new-file.txt').write_text('later change')
    v = show(root)
    assert v['evidence_status'] == 'receipt_verified' and v['result'] == 'passed'
    assert v['test_count'] > 0 and v['failed_count'] > 0
    from collections import Counter
    from omc_pipeline_history import PipelineHistory
    from omc_state import _status_read_bytes
    from omc_verification import VerificationSnapshots
    snapshots = VerificationSnapshots(root, _status_read_bytes)
    resolved = snapshots.resolve(snapshots.snapshot(REF))['view']
    assert resolved['judgment_scope'] == 'baseline_regression'
    assert resolved['test_count'] == v['test_count'] and resolved['failed_count'] == v['failed_count']
    counts = Counter()
    original = Path.read_bytes

    def direct(p):
        counts[p] += 1
        return original(p)

    def bounded(p, base):
        counts[p] += 1
        return _status_read_bytes(p, base)

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'read_bytes', direct)
        history = PipelineHistory(root, bounded)
        assert history.find('s')['items'][0]['result'] == 'passed'
        assert history.show('s', 'tests')['evidence_status'] == 'receipt_verified'
    for path_read in [root/'.omc/baseline.json', root/'.omc/validation-commands/policy.json',
                      root/ref['path'], root/receipt['artifacts']['jest']['path'],
                      root/receipt['stdout']['path'], root/receipt['stderr']['path'],
                      Path(proposal['tools']['pixel_builder']['path']),
                      Path(proposal['tools']['node']['path'])]:
        assert counts[path_read] == 1, path_read

    baseline = root/'.omc/baseline.json'
    for target in (baseline, Path(proposal['tools']['node']['path'])):
        def unavailable(path):
            if path == target:
                raise OSError(5, 'private I/O failure')
            return original(path)
        with monkeypatch.context() as patch:
            patch.setattr(Path, 'read_bytes', unavailable)
            fresh = VerificationSnapshots(root, _status_read_bytes)
            assert fresh.resolve(snapshots.snapshot(REF))['reasons'] == ['검증 근거 접근 불가']
    moved = baseline.with_suffix('.moved')
    baseline.rename(moved)
    try:
        assert PipelineHistory(root, bounded).show('s', 'tests')['reason'] == 'receipt_missing'
    finally:
        moved.rename(baseline)

    from omc_validation_command import validate_receipt
    with pytest.raises(ValueError, match='cached_reads_require_historical_tests'):
        validate_receipt(root, ref, pin['sha256'], 'tests', reads=object())
    with pytest.raises(ValueError, match='cached_reads_require_historical_tests'):
        validate_receipt(root, ref, pin['sha256'], 'lint', historical=True, reads=object())
    # A second reference to cached bytes must still satisfy its own digest.
    with pytest.raises(ValueError):
        history._bound(dict(ref, sha256='0'*64))
    output = root/receipt['artifacts']['jest']['path']
    original_bytes = output.read_bytes()
    output.write_bytes(original_bytes + b' ')
    assert show(root, code=1)['reason'] == 'receipt_mismatch'
    output.write_bytes(original_bytes)
    row = call(root, 'find', '--session-id', 's')['items'][0]
    assert row['judgment_scope'] == 'baseline_regression'
    item['status'] = 'failed'
    put(path, r)
    assert show(root, code=1)['reason'] == 'receipt_mismatch'
    item['status'] = 'passed'
    ref['sha256'] = '0'*64
    put(path, r)
    assert show(root, code=1)['result'] == 'unknown'


def test_redaction_and_cache(tmp_path):
    from omc_pipeline_history import PipelineHistory
    from omc_state import _status_read_bytes
    path, report = fixture(tmp_path)
    basis_path = tmp_path/'.omc/verification-bases/s/1.json'
    basis = json.loads(basis_path.read_text())
    definition = basis['checks'][0]
    definition.update(target='Bearer privatekey', method='a\nb', target_version='v'*200)
    report['basis_sha256'] = guard._basis_digest(basis)
    report['checks']['tests']['definition_sha256'] = guard._check_digest(definition)
    put(path, report)
    put(basis_path, basis)
    reads = []

    def read(p, root):
        reads.append(p)
        return _status_read_bytes(p, root)

    index = PipelineHistory(tmp_path, read)
    index.find('s')
    v = index.show('s', 'tests')
    assert reads == [path, basis_path]
    assert v['truncated_fields'] == ['target_version'] and v['review_required']
    v['truncated_fields'].clear()
    assert index.show('s', 'tests')['truncated_fields'] == ['target_version']
    assert v['next'] == 'review_reference'
    assert v['target'] == '[redacted]' and v['method'] == 'a b' and len(v['target_version']) == 120
    from omc_verification import VerificationSnapshots, restore_summaries
    snapshots = VerificationSnapshots(tmp_path, _status_read_bytes)
    row = snapshots.snapshot(REF)
    lines, _ = restore_summaries([(0, row)], snapshots.resolve_many([row]))
    assert '대상 가림' in lines[0] and '버전 축약' in lines[0]
    assert 'privatekey' not in lines[0] and 'private log' not in lines[0]
    assert '다음 review_reference' in lines[0] and '전체 0건' not in lines[0]


def test_sensitive_and_truncated_labels(tmp_path, capsys):
    from omc_pipeline_history import display
    path, report = fixture(tmp_path)
    base = tmp_path/'.omc/verification-bases/s/1.json'
    basis = json.loads(base.read_bytes())
    check = basis['checks'][0]
    check.update(target='응답 {"access_token": "demo-only"}', method="debug 'password': 'demo-only'",
                 target_version='Bearer\u200bdemo-only', pass_condition='A'*120 + ' 제외')
    report['basis_sha256'] = guard._basis_digest(basis)
    report['checks']['tests']['definition_sha256'] = guard._check_digest(check)
    put(path, report)
    put(base, basis)
    view = show(tmp_path)
    assert 'demo-only' not in str(view)
    assert view['truncated_fields'] == ['expected'] and view['review_required']
    assert view['next'] == 'review_reference' and len(view['expected']) == 120
    assert call(tmp_path, 'find', '--session-id', 's')['items'][0]['review_required']
    display(view)
    text = capsys.readouterr().out
    assert 'demo-only' not in text and '축약된 항목 expected' in text


def test_install_and_text(tmp_path):
    script = Path(__file__).with_name('install.py')
    subprocess.run([sys.executable, '-B', str(script), '--target', str(tmp_path)], check=True, capture_output=True)
    fixture(tmp_path)
    cmd = [sys.executable, '-B', str(tmp_path/'scripts/omc.py'), 'state', 'verification', 'show', '--ref', REF]
    out = subprocess.check_output(cmd, cwd=tmp_path, text=True)
    assert '목록 갱신' in out and 'private' not in out and '미확인' in out


def test_generation_env(tmp_path, monkeypatch):
    fixture(tmp_path)
    monkeypatch.setenv('OMC_EDIT_RESUME_CONTEXT', 'stale')
    assert show(tmp_path, code=1)['reason'] == 'unsupported_generation'


def test_malformed_claim_is_not_interpreted_as_success(tmp_path):
    path, report = fixture(tmp_path)
    report['checks']['tests']['evidence'] = '0 tests'
    put(path, report)
    v = show(tmp_path)
    assert v['evidence_status'] == 'reported' and v['test_count'] is None
    assert '실행 수 미확인' in subprocess.check_output(
        [sys.executable,'-B',str(Path(__file__).with_name('omc.py')),'state','verification',
         'show','--target',str(tmp_path),'--ref',REF], text=True)


def test_missing_basis_is_distinct(tmp_path):
    fixture(tmp_path)
    (tmp_path/'.omc/verification-bases/s/1.json').unlink()
    assert show(tmp_path, code=1)['reason'] == 'basis_missing'


@pytest.mark.parametrize('dual,defect', [(False, None), (True, None), (True, 'bundle'),
                                         (True, 'inputs'), (True, 'origin')])
def test_visual_history(tmp_path, dual, defect, monkeypatch):
    import omc_visual_check as visual
    from PIL import Image, ImageDraw
    key = visual.CHECK_ID
    profile = dict(task_profile=visual.AD_PROFILE, run_id='run') if dual else {}
    path, report = fixture(tmp_path, [key, 'manual'], **profile)
    base = tmp_path/'.omc/verification-bases/s/1.json'
    basis = json.loads(base.read_bytes())
    (tmp_path/'builder').write_bytes(b'build')
    policy = dict(schema_version='omc-visual-policy/v1', criteria=visual.CRITERIA, dprs=[1,2],
                  variants=visual.VARIANTS, images_per_variant=2,
                  builder_inputs={'builder':visual.sha(b'build')})
    if dual:
        put(tmp_path/'.omc/visual-requirement.json', dict(profile=visual.AD_PROFILE, run_id='run', policy=policy))
    pin = visual.sha(json.dumps(policy, sort_keys=True, separators=(',', ':')).encode())
    item = report['checks'][key]
    refs = []
    for dpr in range(1, 3 if dual else 2):
        directory = tmp_path/'.omc'/str(dpr)
        directory.mkdir()
        screen = directory/'screen.png'
        capture = directory/'capture.json'
        img = Image.new('RGB', (1440*dpr,1000*dpr), 'white')
        draw = ImageDraw.Draw(img)
        rows = []
        for i, name in enumerate(visual.VARIANTS):
            x = i * 50
            draw.rectangle((x*dpr, 0, (x+40)*dpr-1, 40*dpr-1), outline=(230,230,230), width=dpr)
            draw.rectangle(((x+17)*dpr, 17*dpr, (x+23)*dpr, 23*dpr), fill=tuple(visual.CRITERIA['marker_rgb']))
            rows.append(dict(id=name, rect=dict(x=x,y=0,width=40,height=40),
                             images=[dict(complete=True,width=1)]*2))
        img.save(screen)
        m = dict(schema_version='omc-visual-manifest/v1', dpr=dpr, images_per_variant=2,
                 url='http://localhost/index.html', bundle_url='http://localhost/bundle.js',
                 bundle_path='bundle.js', bundle_sha256='b'*64, build_inputs=dict(policy['builder_inputs']), run_id='run',policy_sha256=pin)
        if dpr == 2:
            if defect == 'bundle':
                m['bundle_sha256'] = 'c'*64
            elif defect == 'inputs':
                m['build_inputs']['extra'] = 'd'*64
            elif defect == 'origin':
                m['bundle_url'] = 'https://example.invalid/bundle.js'
        cap = dict(dpr=dpr, url=m['url'], bundle_hashes=[m['bundle_sha256']], first=rows,
                   before=rows, after=rows, viewport=dict(width=1440,height=1000))
        put(capture, cap)
        artifact = directory/'report.json'
        manifest = json.dumps(m)
        put(artifact, dict(schema_version='omc-visual-report/v1', target=str(tmp_path), criteria=visual.CRITERIA,
                           manifest_raw=manifest, manifest_sha256=visual.sha(manifest.encode()),
                           code_snapshot_sha256=item['code_snapshot_sha256'],
                           variants=visual.judge(m, cap, screen), status='passed',
                           evidence_hashes={p.name:visual.sha(p.read_bytes()) for p in (capture, screen)}))
        refs.append(dict(path=str(artifact.relative_to(tmp_path)), sha256=visual.sha(artifact.read_bytes())))
    if dual:
        basis['checks'][0]['visual_policy'] = policy
        report['visual_result_set'] = dict(schema_version='omc-visual-result-set/v1',
                                           run_id='run', policy_sha256=pin, reports=refs,
                                           code_snapshot_sha256=item['code_snapshot_sha256'])
    else:
        basis['checks'][0]['visual_manifest_sha256'] = visual.sha(manifest.encode())
        item.update(report_file=refs[0]['path'], report_sha256=refs[0]['sha256'])
    put(base, basis)
    item['definition_sha256'] = guard._check_digest(basis['checks'][0])
    report['basis_sha256'] = guard._basis_digest(basis)
    put(path, report)
    ref = 'pipeline:s:' + key
    if defect:
        assert show(tmp_path, ref, 1)['reason'] == 'receipt_mismatch'
        return
    assert show(tmp_path, ref)['evidence_status'] == 'receipt_verified'
    assert call(tmp_path, 'find', '--session-id', 's')['items'][0]['judgment_scope'] == 'stored_pixels'
    from omc_verification import VerificationSnapshots
    from omc_state import _status_read_bytes
    snapshots = VerificationSnapshots(tmp_path, _status_read_bytes)
    before = snapshots.snapshot(ref)
    resolved = snapshots.resolve(before)['view']
    assert resolved['judgment_scope'] == 'stored_pixels' and resolved['test_count'] is None
    from omc_verification import restore_summaries
    lines, _ = restore_summaries([(0, before)], snapshots.resolve_many([before]))
    assert '저장된 화면 판정' in lines[0] and '전체' not in lines[0]
    if dual:
        artifact = tmp_path / refs[1]['path']
        updated = json.loads(artifact.read_bytes())
        updated['capture_id'] = 'second-run'
        put(artifact, updated)
        refs[1]['sha256'] = visual.sha(artifact.read_bytes())
        put(path, report)
        after = VerificationSnapshots(tmp_path, _status_read_bytes).snapshot(ref)
        assert before['digest'] != after['digest']
        assert before['context_digest'] == after['context_digest']
        refs.pop()
        put(path, report)
    else:
        import builtins
        manual = snapshots.snapshot('pipeline:s:manual')
        original = builtins.__import__
        for error in (SyntaxError, NameError, ImportError):
            def broken_png(name, globals=None, locals=None, fromlist=(), level=0):
                if 'PngImagePlugin' in (fromlist or ()):
                    raise error('private PNG plugin')
                return original(name, globals, locals, fromlist, level)
            with monkeypatch.context() as patch:
                patch.setattr(Image, '_initialized', 0)
                patch.setattr(builtins, '__import__', broken_png)
                fresh = VerificationSnapshots(tmp_path, _status_read_bytes)
                bad, good = fresh.resolve_many([before, manual])
                assert bad == dict(ref=ref, next='review_reference', reasons=['검증 모듈 확인 필요'])
                assert good == snapshots.resolve(manual)
        for decoder in (None, (), (None, None)):
            with monkeypatch.context() as patch:
                if decoder is None:
                    patch.delitem(Image.OPEN, 'PNG')
                else:
                    patch.setitem(Image.OPEN, 'PNG', decoder)
                fresh = VerificationSnapshots(tmp_path, _status_read_bytes)
                assert fresh.resolve(before)['reasons'] == ['검증 모듈 확인 필요']
        with monkeypatch.context() as patch:
            def bug_type(*args):
                raise TypeError('internal')
            patch.setattr(visual, 'judge', bug_type)
            assert VerificationSnapshots(tmp_path, _status_read_bytes).resolve(before)['reasons'] == ['검증 근거 불일치']
        for error in (ImportError, SyntaxError, NameError):
            def broken(name, *args, **kwargs):
                if name == 'PIL':
                    raise error('private')
                return original(name, *args, **kwargs)
            with monkeypatch.context() as patch:
                patch.setattr(builtins, '__import__', broken)
                for rows in ([before, manual, before], [manual, before, before]):
                    fresh = VerificationSnapshots(tmp_path, _status_read_bytes)
                    for row, result in zip(rows, fresh.resolve_many(rows)):
                        if row is manual:
                            assert result == snapshots.resolve(manual)
                        else:
                            assert result == dict(ref=row['ref'], next='review_reference', reasons=['검증 모듈 확인 필요'])

        def denied(path, root):
            if path == screen:
                raise PermissionError('private')
            return _status_read_bytes(path, root)
        assert VerificationSnapshots(tmp_path, denied).resolve(before)['reasons'] == ['검증 근거 접근 불가']
        with monkeypatch.context() as patch:
            def bug(*args):
                raise NameError('judge bug')
            patch.setattr(visual, 'judge', bug)
            with pytest.raises(NameError, match='judge bug'):
                VerificationSnapshots(tmp_path, _status_read_bytes).resolve(before)
        screen.write_bytes(b'changed')
    assert show(tmp_path, ref, 1)['result'] == 'unknown'


def test_unrelated_note_link_does_not_block_pipeline(tmp_path):
    fixture(tmp_path)
    directory = tmp_path/'.omc/state'
    directory.mkdir()
    (directory/'verification-notes').symlink_to(tmp_path)
    assert show(tmp_path)['result'] == 'passed'

def test_required_review_before_cutoff(tmp_path, capsys):
    from omc_pipeline_history import display
    path, report = fixture(tmp_path, [f'c{i}' for i in range(22)])
    base = tmp_path/'.omc/verification-bases/s/1.json'
    basis = json.loads(base.read_bytes())
    for check in basis['checks'][10:]:
        check['pass_condition'] = 'A'*121
        report['checks'][check['id']]['definition_sha256'] = guard._check_digest(check)
    report['basis_sha256'] = guard._basis_digest(basis)
    put(path, report)
    put(base, basis)
    out = call(tmp_path, 'find', '--session-id', 's')
    assert out['items'][0]['ref'] == 'pipeline:s:c10'
    assert out['items'][-1]['ref'] == 'pipeline:s:c19'
    assert out['review_required_count'] == 12 and out['omitted_review_required'] == 2
    display(out)
    assert '검토 필요 12' in capsys.readouterr().out
    assert call(tmp_path, 'find', '--session-id', 's', '--all')['omitted_review_required'] == 0


@pytest.mark.parametrize('value', [
    json.dumps(['login', '--password', 'DEMO_ONLY']),
    json.dumps({'body': json.dumps(['login', '--access-token', 'DEMO_ONLY'])}),
    r'{"args":["--pass\u0077ord","DEMO_ONLY"]}',
    r'{"access_\u0074oken":"DEMO_ONLY"}',
    'login --password DEMO_ONLY', 'cmd --access-token DEMO_ONLY', '--api-key=DEMO_ONLY',
    json.dumps({'body': json.dumps({'access_token': 'DEMO_ONLY'})}),
    'login --pass\u200bword DEMO_ONLY', 'cmd --client-secret DEMO_ONLY',
])
def test_secret_forms(value):
    from omc_pipeline_history import _labels
    from omc_verification import text
    assert _labels(dict(target=value, method='m', pass_condition='p', target_version='v'))['target'] == '[redacted]'
    with pytest.raises(ValueError):
        text(value)

def test_argv_cli_redaction(tmp_path):
    from test_omc_verification import BASE
    argv = json.dumps(['login', '--password', 'DEMO_ONLY'])
    result = call(tmp_path, 'record', '--stdin', data=dict(BASE, action=argv), code=2)
    assert 'DEMO_ONLY' not in str(result)
    path, report = fixture(tmp_path)
    base = tmp_path/'.omc/verification-bases/s/1.json'
    basis = json.loads(base.read_bytes())
    check = basis['checks'][0]
    check.update(method=argv, target=json.dumps(['login', '--user', 'demo']))
    report['basis_sha256'] = guard._basis_digest(basis)
    report['checks']['tests']['definition_sha256'] = guard._check_digest(check)
    put(path, report)
    put(base, basis)
    view = show(tmp_path)
    assert view['method'] == '[redacted]' and view['target'] == check['target']
    assert view['review_required'] and 'DEMO_ONLY' not in str(view)


def test_structured_label_bounds_and_duplicate_keys():
    from omc_verification import sensitive
    assert not sensitive('{"args": ["login", "--help"], "meta": {"count": 2}}')
    assert sensitive(r'{"args":["--pass\u0077ord","demo"],"args":[]}')
    assert sensitive('[' * 20 + '0' + ']' * 20)
    assert sensitive('["' + 'a' * 65536 + '"]')


@pytest.mark.parametrize('size', [0, 1, 12])
def test_sensitive_id_isolated_in_find(tmp_path, size):
    secret = 'sk-' + 'x'*22
    names = [f'c{i}' for i in range(size)]
    fixture(tmp_path, [secret, *names])
    for flags in [(), ('--all',)]:
        out = call(tmp_path, 'find', '--session-id', 's', *flags, code=1)
        assert out['status'] == 'incomplete' and secret not in str(out)
        assert out['counts']['unknown'] == out['redacted_count'] == 1
        assert out['review_required_count'] == out['omitted_review_required'] == 1
        assert out['counts'].get('passed', 0) == size
        expected = names if flags else names[:10]
        assert [r['ref'] for r in out['items']] == ['pipeline:s:' + name for name in expected]
        assert out['omitted'] + len(out['items']) == size + 1
    from test_omc_verification import CLI
    p = subprocess.run([sys.executable, '-B', str(CLI), 'state', 'verification', 'find',
                        '--session-id', 's', '--target', str(tmp_path)], text=True, capture_output=True)
    assert p.returncode == 1 and secret not in p.stdout + p.stderr
    assert '민감 ID 1' in p.stdout
    show(tmp_path, 'pipeline:s:' + secret, code=2)


def test_oversized_check_isolated_without_weakening_session_binding(tmp_path):
    long_ids = ['x'*129, 'sk-' + 'x'*126]
    normal = 'c'*128
    fixture(tmp_path, [normal, *long_ids, 'sk-' + 'y'*22])
    out = call(tmp_path, 'find', '--session-id', 's', '--all', code=1)
    assert out['counts'] == {'passed': 1, 'unknown': 3}
    assert out['oversized_count'] == 2 and out['redacted_count'] == 1
    assert out['review_required_count'] == out['omitted_review_required'] == out['omitted'] == 3
    assert show(tmp_path, 'pipeline:s:' + normal)['result'] == 'passed'
    for key in long_ids:
        assert key not in str(out)
        show(tmp_path, 'pipeline:s:' + key, code=2)
    path = tmp_path/'.omc/verification/s.json'
    report = json.loads(path.read_bytes())
    del report['checks'][long_ids[0]]
    put(path, report)
    assert show(tmp_path, 'pipeline:s:' + normal, code=1)['result'] == 'unknown'


@pytest.mark.parametrize('field', ['visual_policy', 'visual_manifest_sha256',
                                   'report_file', 'report_sha256', 'validation_receipt'])
def test_verifier_kind_rejects_misplaced_evidence_only_on_affected_item(tmp_path, field):
    from omc_verification import VerificationSnapshots, SnapshotUnavailable
    from omc_state import _status_read_bytes
    path, report = fixture(tmp_path, ['manual', 'other'])
    base = tmp_path/'.omc/verification-bases/s/1.json'
    basis = json.loads(base.read_bytes())
    check = basis['checks'][0]
    item = report['checks']['manual']
    if field.startswith('visual_'):
        check[field] = {} if field == 'visual_policy' else 'a'*64
    else:
        item[field] = 'missing.json' if field == 'report_file' else 'a'*64
    item['definition_sha256'] = guard._check_digest(check)
    report['basis_sha256'] = guard._basis_digest(basis)
    put(base, basis)
    put(path, report)
    out = show(tmp_path, 'pipeline:s:manual', code=1)
    assert out['result'] == 'unknown' and out['reason'] == 'unsupported_receipt'
    snapshots = VerificationSnapshots(tmp_path, _status_read_bytes)
    with pytest.raises(SnapshotUnavailable):
        snapshots.snapshot('pipeline:s:manual')
    row = snapshots.snapshot('pipeline:s:other')
    assert snapshots.resolve(row)['next'] == 'check_environment'


def test_verifier_kind_regular_without_visual_module(tmp_path, monkeypatch):
    import omc_visual_check
    import omc_pipeline_history as history
    from omc_verification import VerificationSnapshots
    from omc_state import _status_read_bytes
    fixture(tmp_path, ['manual', 'tests'])
    visual_id = omc_visual_check.CHECK_ID
    monkeypatch.setitem(sys.modules, 'omc_visual_check', None)
    snapshots = VerificationSnapshots(tmp_path, _status_read_bytes)
    for key in ('manual', 'tests'):
        row = snapshots.snapshot('pipeline:s:' + key)
        assert snapshots.resolve(row)['view']['evidence_status'] == 'reported'
    assert history.VISUAL_CHECK_ID == visual_id


@pytest.mark.parametrize('field', ['target', 'expected', 'method', 'target_version', 'truncated_fields'])
def test_bound_view_pipeline_labels(tmp_path, monkeypatch, field):
    from omc_verification import VerificationSnapshots
    from omc_state import _status_read_bytes
    path, report = fixture(tmp_path)
    base = tmp_path/'.omc/verification-bases/s/1.json'
    basis = json.loads(base.read_bytes())
    definition = basis['checks'][0]
    definition.update(target='Bearer privatekey', method='a\nb', target_version='v'*125)
    report['basis_sha256'] = guard._basis_digest(basis)
    report['checks']['tests']['definition_sha256'] = guard._check_digest(definition)
    put(base, basis)
    put(path, report)
    s = VerificationSnapshots(tmp_path, _status_read_bytes)
    row = s.snapshot(REF)
    view = s.resolve(row)['view']
    assert view['target'] == '[redacted]' and view['truncated_fields'] == ['target_version']
    view[field] = [] if field == 'truncated_fields' else 'wrong'
    monkeypatch.setattr(s, '_show', lambda _: view)
    assert s.resolve(row) == dict(next='review_reference', reasons=['unavailable'])


@pytest.mark.parametrize('location,field', [
    ('item', 'visual_policy'), ('item', 'visual_manifest_sha256'),
    ('definition', 'report_file'), ('definition', 'report_sha256'),
    ('definition', 'validation_receipt'), ('item', 'visual_result_set'),
    ('definition', 'validation_commands_policy_sha256'),
])
def test_misplaced_location_isolated(tmp_path, location, field):
    path, report = fixture(tmp_path, ['manual', 'other'])
    base = tmp_path/'.omc/verification-bases/s/1.json'
    basis = json.loads(base.read_bytes())
    definition = basis['checks'][0]
    item = report['checks']['manual']
    (item if location == 'item' else definition)[field] = 'private'
    report['checks']['other']['extension_v2'] = 'allowed'
    item['definition_sha256'] = guard._check_digest(definition)
    report['basis_sha256'] = guard._basis_digest(basis)
    put(base, basis)
    put(path, report)
    assert show(tmp_path, 'pipeline:s:manual', code=1)['reason'] == 'unsupported_receipt'
    assert show(tmp_path, 'pipeline:s:other')['result'] == 'passed'


@pytest.mark.parametrize('error', [ImportError, SyntaxError, NameError])
@pytest.mark.parametrize('module,key', [('omc_visual_check', 'browser-visual-controlled'),
                                        ('omc_validation_command', 'tests')])
def test_verifier_isolation(tmp_path, monkeypatch, error, module, key):
    import builtins
    from omc_state import _status_read_bytes
    from omc_verification import VerificationSnapshots
    fixture(tmp_path, [key, 'manual'], validation_commands_policy_sha256='a'*64, run_id='run')
    original = builtins.__import__
    calls = []

    def broken(name, *args, **kwargs):
        if name == module:
            calls.append(name)
            raise error('private-id')
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', broken)
    good = VerificationSnapshots(tmp_path, _status_read_bytes).snapshot('pipeline:s:manual')
    assert not calls
    bad = dict(good, ref='pipeline:s:'+key)
    for rows in ([bad, good, bad], [good, bad, bad]):
        snapshots = VerificationSnapshots(tmp_path, _status_read_bytes)
        for row, result in zip(rows, snapshots.resolve_many(rows)):
            if row is bad:
                assert result == dict(ref=row['ref'], next='review_reference', reasons=['검증 모듈 확인 필요'])
            else:
                assert result['view']['result'] == 'passed'
        assert snapshots.pipeline.show('s', key)['reason'] == 'verifier_unavailable'
    assert calls == [module, module]


@pytest.mark.parametrize('attr,value', [('CHECK_ID', 'other'), ('judge', None),
                                         ('judge', lambda manifest: None), ('overall', lambda: None)])
def test_incompatible_visual_api(tmp_path, monkeypatch, attr, value):
    import omc_visual_check as visual
    from omc_pipeline_history import PipelineHistory
    from omc_state import _status_read_bytes
    key = visual.CHECK_ID
    fixture(tmp_path, [key])
    monkeypatch.setattr(visual, attr, value)
    assert PipelineHistory(tmp_path, _status_read_bytes).show('s', key)['reason'] == 'verifier_unavailable'


def test_transitive_visual_import(tmp_path, monkeypatch):
    from omc_pipeline_history import PipelineHistory
    from omc_state import _status_read_bytes
    fixture(tmp_path, validation_commands_policy_sha256='a'*64, run_id='run')
    monkeypatch.delitem(sys.modules, 'omc_validation_command', raising=False)
    monkeypatch.setitem(sys.modules, 'omc_visual_check', None)
    assert PipelineHistory(tmp_path, _status_read_bytes).show('s', 'tests')['reason'] == 'verifier_unavailable'


def test_receipt_api_needs_historical_reads(tmp_path, monkeypatch):
    import omc_validation_command as commands
    from omc_pipeline_history import PipelineHistory
    from omc_state import _status_read_bytes
    fixture(tmp_path, validation_commands_policy_sha256='a'*64, run_id='run')
    monkeypatch.setattr(commands, 'validate_receipt', lambda root, ref, pin, profile: None)
    assert PipelineHistory(tmp_path, _status_read_bytes).show('s', 'tests')['reason'] == 'verifier_unavailable'


def test_external_preflight_preserves_file_constraints(tmp_path, monkeypatch):
    from omc_pipeline_history import PipelineHistory
    from omc_verification import SnapshotReadError
    history = PipelineHistory(tmp_path, None)
    path = tmp_path/'input'
    policy = dict(tools={'tool': dict(path=str(path))})
    with pytest.raises(FileNotFoundError):
        history._preflight_policy(policy)
    target = tmp_path/'target'
    target.write_bytes(b'valid')
    path.symlink_to(target)
    with pytest.raises(ValueError):
        history._preflight_policy(policy)
    policy['tools']['tool']['path'] = str(target)
    with target.open('wb') as stream:
        stream.truncate(256 * 1024 * 1024 + 1)
    with pytest.raises(ValueError):
        history._preflight_policy(policy)

    def denied(self):
        raise OSError(5, 'private')
    monkeypatch.setattr(Path, 'lstat', denied)
    with pytest.raises(SnapshotReadError):
        history._preflight_policy(policy)


def test_installed_mixed_wip_restore(validation, tmp_path):
    import itertools
    import os
    from test_omc_verification import save
    root, proposal = validation
    proposal.update(session_id='s', run_id='run')
    root, pin = freeze(validation)
    ref = json.loads(cli(root, 'run', '--profile', 'tests').stdout)['receipt']
    path, report = fixture(root, ['manual', 'tests'], validation_commands_policy_sha256=pin['sha256'],
                           run_id='run')
    receipt = json.loads((root/ref['path']).read_text())
    report['checks']['tests'].update(validation_receipt=ref, code_snapshot_sha256=receipt['after'])
    put(path, report)
    note = save(root)
    install = tmp_path/'installed'
    install.mkdir()
    wip = root/'.omc/wip/latest.json'
    env = dict(os.environ, OMC_PROJECT_ROOT=str(root), OMC_WIP_PATH=str(wip))
    subprocess.run([sys.executable, '-B', str(Path(__file__).with_name('install.py')),
                    '--target', str(install)], env=env, check=True, capture_output=True)
    scripts = install/'scripts'
    verifier = scripts/'omc_validation_command.py'
    original = verifier.read_bytes()

    def run(*args):
        return subprocess.run([sys.executable, '-B', str(scripts/'omc_context_save.py'), *args],
                              cwd=root, env=env, capture_output=True, text=True, check=True)

    pins = {}
    for refs in itertools.permutations([note, 'pipeline:s:manual', REF]):
        flags = [arg for key in refs for arg in ('--verification-ref', key)]
        run('save', '--remaining', 'keep-work', *flags)
        rows = json.loads(wip.read_bytes())['verification_refs']
        assert [row['ref'] for row in rows] == list(refs)
        for row in rows:
            assert row['digest'] and row['context_digest']
            assert pins.setdefault(row['ref'], row) == row
        verifier.write_text("raise NameError('private-error')")
        files = [wip, wip.with_name('latest.previous.json'), path, root/'.git/index', root/ref['path']]
        before = {p: p.read_bytes() for p in files if p.exists()}
        restored = run('restore')
        assert {p: p.read_bytes() for p in files if p.exists()} == before
        assert 'keep-work' in restored.stdout and 'private-error' not in restored.stdout + restored.stderr
        for number, key in enumerate(refs, 1):
            label = '미확인 · 검증 모듈 확인 필요 · 다음 review_reference' if key == REF else f'[OMC 판정] {key} · 원본 일치'
            assert f'#{number} {label}' in restored.stdout
        verifier.write_bytes(original)
    run('save', '--remaining', 'latest', '--verification-ref', note)
    assert '저장한 참조 1건' in run('restore').stdout
    previous = run('restore', '--previous').stdout
    assert previous.count('원본 일치') == 3 and '기준 대비 회귀 검사 · 전체' in previous
    assert '건 중 실패' in previous and 'private log' not in previous
