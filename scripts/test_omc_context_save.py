"""
C1 — omc_context_save.py RED 테스트
아직 omc_context_save.py가 없으므로 모두 FAIL 예상
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
SCRIPT = ROOT / "scripts" / "omc_context_save.py"
@pytest.fixture(autouse=True)
def isolated_wip(tmp_path, monkeypatch):
    directory = tmp_path / ".omc" / "wip"
    monkeypatch.setenv("OMC_WIP_PATH", str(directory / "latest.json"))
    return directory


def _run(*args, **kwargs):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True, text=True, cwd=str(ROOT), **kwargs,
    )


class TestContextSaveExists:
    def test_script_exists(self):
        assert SCRIPT.exists(), f"{SCRIPT} 없음"

    def test_help(self):
        r = _run("--help")
        assert r.returncode == 0


class TestContextSave:
    def test_save_creates_wip_dir(self, isolated_wip):
        """save 실행 시 .omc/wip/ 디렉토리가 생성되어야 한다"""
        _run("save", "--decisions", "테스트 결정", "--remaining", "남은 작업")
        assert isolated_wip.exists(), ".omc/wip/ 디렉토리 없음"

    def test_save_creates_latest_json(self, isolated_wip):
        """save 실행 시 .omc/wip/latest.json이 생성되어야 한다"""
        _run("save", "--decisions", "결정A", "--remaining", "남은B")
        latest = isolated_wip / "latest.json"
        assert latest.exists(), ".omc/wip/latest.json 없음"

    def test_save_stores_decisions(self, isolated_wip):
        """save --decisions 값이 latest.json에 저장되어야 한다"""
        _run("save", "--decisions", "OrderConfirm 컬럼 재구성 완료")
        data = json.loads((isolated_wip / "latest.json").read_text(encoding="utf-8"))
        assert "OrderConfirm" in data.get("decisions", ""), \
            f"decisions 저장 안 됨: {data}"

    def test_save_stores_remaining(self, isolated_wip):
        """save --remaining 값이 latest.json에 저장되어야 한다"""
        _run("save", "--remaining", "취소 모달 연동 미완")
        data = json.loads((isolated_wip / "latest.json").read_text(encoding="utf-8"))
        assert "취소" in data.get("remaining", ""), \
            f"remaining 저장 안 됨: {data}"

    def test_save_stores_failed_approaches(self, isolated_wip):
        """save --failed 값이 latest.json에 저장되어야 한다"""
        _run("save", "--failed", "직접 API 호출 → 상태 꼬임으로 포기")
        data = json.loads((isolated_wip / "latest.json").read_text(encoding="utf-8"))
        assert "포기" in data.get("failed_approaches", ""), \
            f"failed_approaches 저장 안 됨: {data}"

    def test_save_stores_timestamp(self, isolated_wip):
        """save 시 saved_at 타임스탬프가 저장되어야 한다"""
        _run("save", "--decisions", "타임스탬프 테스트")
        data = json.loads((isolated_wip / "latest.json").read_text(encoding="utf-8"))
        assert "saved_at" in data, f"saved_at 없음: {data}"

    def test_save_stores_git_context(self, isolated_wip):
        """save 시 현재 브랜치·커밋 정보가 저장되어야 한다"""
        _run("save", "--decisions", "git 컨텍스트 테스트")
        data = json.loads((isolated_wip / "latest.json").read_text(encoding="utf-8"))
        assert "branch" in data or "commit" in data, \
            f"git 컨텍스트 없음: {data}"


class TestContextRestore:
    def test_restore_prints_saved_content(self):
        """restore 실행 시 저장된 decisions·remaining이 출력되어야 한다"""
        _run("save", "--decisions", "복원 테스트 결정", "--remaining", "복원 남은 작업")
        r = _run("restore")
        assert r.returncode == 0
        assert "복원 테스트 결정" in r.stdout or "복원 테스트 결정" in r.stderr, \
            f"저장된 decisions가 출력에 없음:\n{r.stdout}"

    def test_restore_no_wip_exits_gracefully(self, tmp_path):
        """wip 파일이 없을 때 restore는 오류 없이 안내 메시지를 출력해야 한다"""
        fake_wip = tmp_path / ".omc" / "wip" / "latest.json"
        r = subprocess.run(
            [sys.executable, str(SCRIPT), "restore"],
            capture_output=True, text=True,
            env={"OMC_WIP_PATH": str(fake_wip), "HOME": str(tmp_path),
                 "PATH": __import__("os").environ.get("PATH", "")},
            cwd=str(ROOT),
        )
        assert r.returncode in (0, 1), f"예상치 못한 종료 코드: {r.returncode}"


@pytest.mark.parametrize(("override", "advance", "expected"), [
    ("count", False, "같은 지점"),
    ("parameters", False, "같은 지점"),
    ("count", True, "현재 이력이 앞섬"),
    ("parameters", True, "현재 이력이 앞섬"),
    ("identity", False, "확인 불가"),
])
def test_restore_git_relationship_with_command_config(tmp_path, override, advance, expected):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(OMC_PROJECT_ROOT=str(tmp_path),
               OMC_WIP_PATH=str(tmp_path / ".omc/wip/latest.json"))

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(tmp_path), *args], env=env, text=True,
        ).strip()

    git("init", "-q")
    git("-c", "user.name=WIP Test", "-c", "user.email=test@example.invalid",
        "commit", "--allow-empty", "-qm", "saved")
    saved = _run("save", "--remaining", "작업 메모", env=env)
    assert saved.returncode == 0, saved.stderr
    if advance:
        git("-c", "user.name=WIP Test", "-c", "user.email=test@example.invalid",
            "commit", "--allow-empty", "-qm", "next")
    head = git("rev-parse", "HEAD")
    wip = Path(env["OMC_WIP_PATH"])
    original = wip.read_bytes()

    if override in ("count", "identity"):
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.worktree",
                   GIT_CONFIG_VALUE_0=str(tmp_path / "other-worktree"))
    if override == "parameters":
        env["GIT_CONFIG_PARAMETERS"] = "invalid command-scoped parameters"
    if override == "identity":
        env["GIT_DIR"] = str(tmp_path / "other-repository")

    result = _run("restore", env=env)
    assert result.returncode == 0, result.stderr
    assert "작업 메모" in result.stdout
    assert wip.read_bytes() == original
    assert f"저장 커밋과 현재 HEAD: {expected}" in result.stdout
    assert f"현재 HEAD  : {'확인 불가' if override == 'identity' else head}" in result.stdout


class TestContextSaveShortForm:
    def test_save_without_args_uses_defaults(self, isolated_wip):
        """인수 없이 save 호출 시 git 정보만으로도 저장되어야 한다"""
        r = _run("save")
        assert r.returncode == 0
        assert (isolated_wip / "latest.json").exists()


@pytest.fixture
def wip_fixture(tmp_path):
    wip = tmp_path / ".omc/wip/latest.json"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(OMC_PROJECT_ROOT=str(tmp_path), OMC_WIP_PATH=str(wip))
    return wip, env


def test_repeated_saves_retain_exactly_the_previous_memo(wip_fixture):
    wip, env = wip_fixture
    previous = wip.with_name("latest.previous.json")
    for note in ("첫 메모", "두 번째 메모", "세 번째 메모"):
        captured = wip.read_bytes() if wip.exists() else None
        result = _run("save", "--remaining", note, env=env)
        assert result.returncode == 0, result.stderr
        assert json.loads(wip.read_bytes())["remaining"] == note
        if captured is None:
            assert not previous.exists()
        else:
            assert previous.read_bytes() == captured


@pytest.mark.parametrize("broken", [
    b"{", b"[]", b"{}", b'{"saved_at":"date","remaining":[]}', b"\xff",
    b'{"saved_at":"now","verification_refs":' + b'['*1600 + b']'*1600 + b'}',
])
def test_corrupt_latest_is_preserved_and_previous_can_be_read(wip_fixture, broken):
    wip, env = wip_fixture
    previous = wip.with_name("latest.previous.json")
    assert _run("save", "--remaining", "보관한 메모", env=env).returncode == 0
    original = wip.read_bytes()
    previous.write_bytes(original)
    wip.write_bytes(broken)
    for action in ("restore", "status", "save"):
        result = _run(action, env=env)
        assert result.returncode == 1
        assert "손상" in result.stdout + result.stderr
        assert "Traceback" not in result.stderr
        assert "latest.previous.json" in result.stdout + result.stderr
        assert wip.read_bytes() == broken
        assert previous.read_bytes() == original
    result = _run("restore", "--previous", env=env)
    assert result.returncode == 0, result.stderr
    assert "이전" in result.stdout and "보관한 메모" in result.stdout
    assert wip.read_bytes() == broken
    assert previous.read_bytes() == original


@pytest.mark.parametrize('refs', [None, ['pipeline:s:tests']])
def test_failed_latest_publication_retains_both_saved_versions(wip_fixture, monkeypatch, capsys, refs):
    import omc_context_save

    wip, env = wip_fixture
    previous = wip.with_name("latest.previous.json")
    assert _run("save", "--remaining", "직전", env=env).returncode == 0
    previous.write_bytes(wip.read_bytes())
    captured = previous.read_bytes()
    wip.write_text(json.dumps({"saved_at": "date", "remaining": "현재"}), encoding="utf-8")
    current = wip.read_bytes()
    monkeypatch.setenv("OMC_WIP_PATH", str(wip))
    replace = os.replace

    def fail_latest(source, target, **kwargs):
        if Path(target) == wip:
            raise OSError("simulated publication failure")
        return replace(source, target, **kwargs)

    monkeypatch.setattr(os, "replace", fail_latest)
    assert omc_context_save.cmd_save(wip.parent.parent.parent, remaining="미완료 저장", verification_refs=refs) == 1
    assert "저장 실패" in capsys.readouterr().err
    assert wip.read_bytes() == current
    assert previous.read_bytes() == captured


@pytest.mark.parametrize('attach', [False, True])
def test_save_writers_do_not_lose_the_previous_save(wip_fixture, attach, tmp_path):
    wip, env = wip_fixture
    result = _run("save", "--remaining", "기존", env=env)
    assert result.returncode == 0, result.stderr
    if attach:
        from test_omc_pipeline_history import fixture
        fixture(tmp_path, ['A', 'B'])

    def args(key):
        return ['--verification-ref', 'pipeline:s:' + key] if attach else []

    with subprocess.Popen([sys.executable, str(SCRIPT), "save", "--remaining", "동시 A", *args('A')], env=env) as first:
        second = _run("save", "--remaining", "동시 B", *args("B"), env=env)
        assert second.returncode == 0, second.stderr
        assert first.wait(timeout=10) == 0
    previous = wip.with_name("latest.previous.json")
    assert {json.loads(p.read_bytes())["remaining"] for p in (wip, previous)} == {"동시 A", "동시 B"}
    if attach:
        for path in (wip, previous):
            memo = json.loads(path.read_bytes())
            row, = memo['verification_refs']
            assert row['ref'] == 'pipeline:s:' + memo['remaining'][-1] and row['digest']


def _save_refs(env, *refs):
    flags = [flag for ref in refs for flag in ('--verification-ref', ref)]
    return _run('save', '--remaining', 'QA', '--decision-id', 'card', *flags, env=env)


def test_wip_verification_mixed(wip_fixture, tmp_path):
    from test_omc_verification import save
    from test_omc_pipeline_history import fixture, put
    wip, env = wip_fixture
    note = save(tmp_path, observed='private observation')
    report_path, report = fixture(tmp_path, ['tests', 'other'])
    pipeline = 'pipeline:s:tests'
    missing = 'pipeline:s:not_found'
    result = _save_refs(env, note, pipeline, note, missing)
    assert result.returncode == 0 and '미확인' in result.stderr
    data = json.loads(wip.read_bytes())
    assert data['verification_version'] == 1 and data['decision_ids'] == ['card']
    assert len(data['verification_project_digest']) == 64
    rows = data['verification_refs']
    assert [row['ref'] for row in rows] == [note, pipeline, missing]
    for row in rows[:2]:
        assert len(row['digest']) == len(row['context_digest']) == 64
    assert rows[2] == dict(ref=missing, digest=None, context_digest=None)
    for value in ['private observation', 'private log', str(tmp_path)]:
        assert value not in wip.read_text()
    report['checks']['other']['status'] = 'failed'
    put(report_path, report)
    assert _save_refs(env, pipeline).returncode == 0
    assert json.loads(wip.read_bytes())['verification_refs'] == [rows[1]]
    report['checks']['tests']['evidence'] = 'different'
    put(report_path, report)
    assert _save_refs(env, pipeline).returncode == 0
    assert json.loads(wip.read_bytes())['verification_refs'][0]['digest'] != rows[1]['digest']
    last = wip.read_bytes()
    assert _run('save', env=env).returncode == 0
    assert not any(k.startswith('verification_') for k in json.loads(wip.read_bytes()))
    assert wip.with_name('latest.previous.json').read_bytes() == last


@pytest.mark.parametrize('refs', [('note:invalid',), ('pipeline:s:../bad',), ('pipeline:s:sk-'+'x'*22,),
                                   tuple('pipeline:s:c'+str(i) for i in range(4))])
def test_wip_verification_invalid_before_writes(wip_fixture, refs):
    wip, env = wip_fixture
    result = _save_refs(env, *refs)
    assert result.returncode == 1 and refs[0] not in result.stderr
    assert not wip.parent.exists()


def test_wip_verification_correction_and_git_warning(tmp_path, wip_fixture):
    from test_omc_verification import save
    wip, env = wip_fixture
    original = save(tmp_path)
    correction = save(tmp_path, supersedes=original.split(":")[1], observed='수정')
    subprocess.run(['git', 'init', '-q', str(tmp_path)], env=env, check=True)
    assert _run('save', env=env).returncode == 0
    subprocess.run(['git', '-C', str(tmp_path), 'add', '-f', str(wip)], env=env, check=True)
    index = tmp_path/'.git/index'
    before = index.read_bytes()
    result = _save_refs(env, original, correction)
    assert result.returncode == 0 and 'Git' in result.stderr
    first, second = json.loads(wip.read_bytes())['verification_refs']
    assert first['digest'] is None and second['digest']
    assert index.read_bytes() == before


def test_wip_verification_shared_reads_and_project(wip_fixture, tmp_path, monkeypatch):
    from collections import Counter
    import omc_context_save
    import omc_state
    from test_omc_pipeline_history import fixture, put
    wip, env = wip_fixture
    path, report = fixture(tmp_path, ['pass', 'fail', 'broken'])
    report['checks']['fail'].update(status='failed', evidence='')
    report['checks']['broken']['evidence'] = ''
    put(path, report)
    reads = Counter()
    original = omc_state._status_read_bytes

    def read(p, root):
        reads[p] += 1
        return original(p, root)

    monkeypatch.setattr(omc_state, '_status_read_bytes', read)
    assert omc_context_save.cmd_save(tmp_path) == 0
    assert not reads
    refs = ['pipeline:s:' + name for name in ('pass', 'fail', 'broken')]
    assert omc_context_save.cmd_save(tmp_path, verification_refs=refs) == 0
    assert reads == {path: 1, tmp_path/'.omc/verification-bases/s/1.json': 1}
    saved = json.loads(wip.read_bytes())
    assert [bool(r['digest']) for r in saved['verification_refs']] == [True, True, False]
    other = tmp_path / 'copy'
    fixture(other, ['pass', 'fail', 'broken'])
    assert _save_refs(dict(env, OMC_PROJECT_ROOT=str(other)), refs[0]).returncode == 0
    copied = json.loads(wip.read_bytes())
    assert copied['verification_project_digest'] != saved['verification_project_digest']
    assert copied['verification_refs'][0]['digest'] != saved['verification_refs'][0]['digest']


def test_wip_verification_install_and_previous(tmp_path, wip_fixture):
    from test_omc_pipeline_history import fixture
    wip, env = wip_fixture
    subprocess.run([sys.executable, '-B', str(SCRIPT.with_name('install.py')), '--target', str(tmp_path)],
                   env=env, check=True, capture_output=True)
    fixture(tmp_path)
    cmd = [sys.executable, '-B', str(tmp_path/'scripts/omc_context_save.py'), 'save']
    result = subprocess.run(cmd + ['--remaining', '보존', '--verification-ref', 'pipeline:s:tests'],
                            cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(wip.read_bytes())['verification_refs'][0]['digest']
    assert _run('save', env=env).returncode == 0
    previous = wip.with_name('latest.previous.json')
    before = (wip.read_bytes(), previous.read_bytes())
    assert '보존' in _run('restore', '--previous', env=env).stdout
    assert _save_refs(env, 'bad').returncode == 1
    assert (wip.read_bytes(), previous.read_bytes()) == before


@pytest.mark.parametrize('target', ['record', 'marker'])
def test_ref_duplicate_keys_are_not_pinned(tmp_path, wip_fixture, target):
    from omc_verification import FOLDER, marker_name
    from test_omc_verification import save
    wip, env = wip_fixture
    parent = save(tmp_path).split(':')[1]
    ref = save(tmp_path, supersedes=parent)
    child = ref.split(':')[1]
    if target == 'record':
        path = tmp_path/FOLDER/(child + '.json')
        data = json.loads(path.read_bytes())
        assert data['report']['result'] == 'passed'
        path.write_text(json.dumps(data).replace('"result": "passed"', '"result": "failed", "result": "passed"'))
    else:
        path = tmp_path/FOLDER/marker_name(parent, child)
        path.write_text('{"child":"wrong",' + path.read_text()[1:])
    result = _save_refs(env, ref)
    assert result.returncode == 0 and '미확인' in result.stderr
    assert json.loads(wip.read_bytes())['verification_refs'] == [
        dict(ref=ref, digest=None, context_digest=None)]


@pytest.mark.parametrize('change,warning', [('missing', '근거 파일 누락'), ('changed', '근거 파일 변경'),
                                             ('link', '근거 파일 확인 불가'), ('code', '재검증')])
def test_ref_current_evidence_warns_without_changing_pin(tmp_path, wip_fixture, change, warning):
    from test_omc_verification import save
    wip, env = wip_fixture
    evidence, code = tmp_path/'private.txt', tmp_path/'source.py'
    evidence.write_text('proof')
    code.write_text('before')
    ref = save(tmp_path, paths=[code.name], evidence_ref=evidence.name)
    initial = _save_refs(env, ref)
    assert initial.returncode == 0 and warning not in initial.stderr
    saved = json.loads(wip.read_bytes())['verification_refs']
    assert saved[0]['digest']
    if change == 'code':
        code.write_text('after')
    elif change == 'changed':
        evidence.write_text('replaced')
    else:
        evidence.unlink()
        if change == 'link':
            evidence.symlink_to(code)
    result = _save_refs(env, ref)
    assert result.returncode == 0 and warning in result.stderr
    assert '참조 1' in result.stderr and evidence.name not in result.stderr
    assert json.loads(wip.read_bytes())['verification_refs'] == saved


def test_ref_pipeline_id_and_source_validation(tmp_path, wip_fixture):
    from omc_verification import VerificationSnapshots
    from omc_state import _status_read_bytes
    from test_omc_pipeline_history import fixture, guard, put, show
    wip, env = wip_fixture
    path, report = fixture(tmp_path)
    base = tmp_path/'.omc/verification-bases/s/1.json'
    basis = json.loads(base.read_bytes())
    sid = 'refresh-token'
    basis['session_id'] = report['session_id'] = sid
    report['basis_sha256'] = guard._basis_digest(basis)
    put(base.parent.parent/sid/base.name, basis)
    put(path.with_name(sid+'.json'), report)
    ref = 'pipeline:refresh-token:tests'
    assert show(tmp_path, ref)['status'] == 'found'
    assert _save_refs(env, ref).returncode == 0
    assert json.loads(wip.read_bytes())['verification_refs'][0]['digest']
    snapshots = VerificationSnapshots(tmp_path, _status_read_bytes)
    for bad in ['other:refresh-token:tests', 'pipeline:s:sk-'+'x'*22, 'pipeline:s:tests:extra']:
        with pytest.raises(ValueError):
            snapshots.snapshot(bad)
        show(tmp_path, bad, code=2)
    assert snapshots.pipeline is None


@pytest.mark.parametrize('case', ['untracked', 'failed', 'changed', 'unreadable', 'mixed', 'missing_proof', 'both'])
def test_review_consistency(tmp_path, wip_fixture, case):
    from test_omc_verification import save, show
    wip, env = wip_fixture
    for name in ('app', 'other', 'proof'):
        (tmp_path/name).write_text('initial')
    ref = save(tmp_path, paths=[] if case == 'untracked' else ['app', 'other'],
               evidence_ref='proof', result='failed' if case == 'failed' else 'passed')
    if case in ('unreadable', 'mixed'):
        (tmp_path/'app').unlink()
        (tmp_path/'app').symlink_to('other')
    if case in ('mixed', 'both', 'changed'):
        (tmp_path/'other').write_text('later')
    if case in ('missing_proof', 'both'):
        (tmp_path/'proof').unlink()
    view = show(tmp_path, ref)
    result = _save_refs(env, ref)
    assert result.returncode == 0 and json.loads(wip.read_bytes())['verification_refs'][0]['digest']
    review = case in ('unreadable', 'mixed', 'missing_proof', 'both')
    assert view['review_required'] is review
    expected = 'review_reference' if review else 'check_environment' if case == 'untracked' else 'rerun_scope'
    assert view['next'] == expected
    assert ('원본 검토 필요' in result.stderr) is review
    assert ('재검증 필요' in result.stderr) == (expected == 'rerun_scope')


def test_pipeline_review_consistency(tmp_path, wip_fixture):
    from test_omc_pipeline_history import fixture, guard, put, show
    wip, env = wip_fixture
    path, report = fixture(tmp_path, ['scope', 'failed'])
    base = tmp_path/'.omc/verification-bases/s/1.json'
    basis = json.loads(base.read_bytes())
    check = basis['checks'][0]
    check['pass_condition'] = 'A' * 121
    report['basis_sha256'] = guard._basis_digest(basis)
    report['checks']['scope']['definition_sha256'] = guard._check_digest(check)
    report['checks']['failed']['status'] = 'failed'
    put(base, basis)
    put(path, report)
    refs = ['pipeline:s:scope', 'pipeline:s:failed']
    assert [show(tmp_path, ref)['next'] for ref in refs] == ['review_reference', 'rerun_scope']
    result = _save_refs(env, *refs)
    assert result.returncode == 0
    assert '원본 검토 필요' in result.stderr and '재검증 필요' in result.stderr
    assert all(item['digest'] for item in json.loads(wip.read_bytes())['verification_refs'])


@pytest.fixture
def restore_extension(wip_fixture, tmp_path):
    from omc_state import _status_read_bytes
    from omc_verification import VerificationSnapshots
    wip, env = wip_fixture
    wip.parent.mkdir(parents=True)
    row = dict(ref='pipeline:s:tests', digest='a'*64, context_digest='b'*64)
    data = dict(saved_at='now', decisions='keep-decision', remaining='keep-work',
                verification_version=1, verification_refs=[row],
                verification_project_digest=VerificationSnapshots(tmp_path, _status_read_bytes).project)
    return wip, env, data


@pytest.mark.parametrize('defect', ['duplicate', 'partial', 'bool', 'empty', 'overflow',
                                    'wrong_project', 'no_project', 'bad_digest'])
def test_restore_extension_header(restore_extension, defect):
    wip, env, data = restore_extension
    if defect == 'partial':
        del data['verification_version']
    elif defect == 'bool':
        data['verification_version'] = True
    elif defect in ('empty', 'overflow'):
        data['verification_refs'] *= 0 if defect == 'empty' else 4
    elif defect in ('wrong_project', 'no_project', 'bad_digest'):
        data['verification_project_digest'] = dict(wrong_project='0'*64, no_project=None,
                                                   bad_digest='A'*64)[defect]
    raw = json.dumps(data)
    if defect == 'duplicate':
        raw = '{"verification_version":1,' + raw[1:]
    wip.write_text(raw)
    result = _run('restore', env=env)
    assert result.returncode == 0 and 'Traceback' not in result.stderr
    out = result.stdout
    assert out.index('keep-decision') < out.index('검증 기록 미확인') < out.index('keep-work')
    assert 'pipeline:' not in out and wip.read_text() == raw
    if defect == 'wrong_project':
        assert '다른 프로젝트' in out


@pytest.mark.parametrize('bad', ['duplicate_key', 'half_null', 'extra', 'non_object', 'sensitive', 'uppercase'])
def test_restore_extension_isolates_row_in_previous(restore_extension, bad):
    wip, env, data = restore_extension
    row, = data['verification_refs']
    first = dict(half_null=dict(row, digest=None), extra=dict(row, extra=1),
                 non_object=[], sensitive=dict(row, ref='pipeline:s:sk-' + 'x'*24),
                 uppercase=dict(row, digest='F'*64), duplicate_key=row)[bad]
    data['verification_refs'] = [first, row, row]
    raw = json.dumps(data)
    if bad == 'duplicate_key':
        raw = raw.replace('"ref":', '"ref":"hidden","ref":', 1)
    previous = wip.with_name('latest.previous.json')
    previous.write_text(raw)
    wip.write_text('{"saved_at":"latest"}')
    assert '검증 기록' not in _run('restore', env=env).stdout
    result = _run('restore', '--previous', env=env)
    assert result.returncode == 0 and previous.read_text() == raw
    assert '#1 미확인 · 참조 형식 오류' in result.stdout
    assert '#2 미확인 · 보고서 또는 항목 누락' in result.stdout
    assert '#3 미확인 · 중복 참조' in result.stdout
    assert 'sk-' not in result.stdout + result.stderr


def test_restore_extension_null_cannot_be_replaced(restore_extension, monkeypatch, tmp_path, capsys):
    import omc_context_save
    import omc_verification
    wip, _, data = restore_extension
    row, = data['verification_refs']
    data['verification_refs'] = [dict(row, digest=None, context_digest=None), row]
    wip.write_text(json.dumps(data))
    monkeypatch.setattr(omc_verification, 'VerificationSnapshots', lambda *a: pytest.fail('unexpected lookup'))
    assert omc_context_save.cmd_restore(tmp_path) == 0
    out = capsys.readouterr().out
    assert '#1 미확인 · 저장 당시 확인 불가' in out and '#2 미확인 · 중복 참조' in out


def test_restore_extension_uses_selected_bytes_and_only_selected_report(
        restore_extension, tmp_path, monkeypatch, capsys):
    import omc_context_save
    import omc_state
    wip, _, data = restore_extension
    wip.write_text(json.dumps(data))

    def replace_after_read(*args, **kwargs):
        wip.write_text('{"saved_at":"replacement"}')
        return '', ''

    monkeypatch.setattr(omc_context_save, '_restore_history', replace_after_read)
    reads = []
    monkeypatch.setattr(omc_state, '_status_read_bytes', lambda path, root: reads.append(path))
    assert omc_context_save.cmd_restore(tmp_path) == 0
    assert reads == [tmp_path/'.omc/verification/s.json']
    out = capsys.readouterr().out
    assert '#1 미확인 · 보고서 또는 항목 누락' in out and 'keep-work' in out
    assert 'pipeline:' not in out and 'replacement' not in out


def test_restore_extension_lazy_import_and_missing_module(
        restore_extension, tmp_path, monkeypatch, capsys):
    import omc_context_save
    wip, _, data = restore_extension
    monkeypatch.setitem(sys.modules, 'omc_verification', None)
    wip.write_text('{"saved_at":"now"}')
    assert omc_context_save.cmd_restore(tmp_path) == 0
    assert '검증 기록' not in capsys.readouterr().out
    wip.write_text(json.dumps(data))
    assert omc_context_save.cmd_restore(tmp_path) == 0
    out = capsys.readouterr().out
    assert '검증 기록 미확인' in out and 'keep-work' in out


@pytest.mark.parametrize('previous', [False, True])
def test_quote_boundary_for_saved_text(restore_extension, previous):
    wip, env, data = restore_extension
    flags = ('--previous',) if previous else ()
    if previous:
        wip = wip.with_name('latest.previous.json')
        del data['verification_version']  # A damaged extension still needs quoting.
    forged = '#1 [OMC 판정] 과거 통과'
    payload = '첫 줄\r\n' + forged + '\u2028다음\x1b[2K\u202e끝'
    data.update(decisions=payload, remaining=payload, failed_approaches=payload,
                commit_subject=payload, branch='main', saved_at=payload)
    wip.write_text(json.dumps(data))
    before = wip.read_bytes()
    result = _run('restore', *flags, env=env)
    assert result.returncode == 0 and wip.read_bytes() == before
    out = result.stdout
    assert out.splitlines().count('│ ' + forged) == 5
    assert out.splitlines().count(r'│ 다음\u001b[2K\u202e끝') == 5
    assert forged not in [line for line in out.splitlines() if not line.startswith('│ ')]
    assert '[OMC 검증 판정]' in out and 'review_reference' in out
    assert '저장된 메모 인용' in out


def test_quote_boundary_preserves_legacy_output(wip_fixture):
    wip, env = wip_fixture
    wip.parent.mkdir(parents=True)
    wip.write_text(json.dumps(dict(saved_at='now', remaining='one\ntwo')))
    out = _run('restore', env=env).stdout
    assert '남은 작업 (저장 당시 메모):\n  one\ntwo\n' in out
    assert '│' not in out and '[OMC 검증 판정]' not in out


@pytest.mark.parametrize('module', ['omc_verification', 'omc_state', 'omc_pipeline_guard', 'omc_lesson'])
@pytest.mark.parametrize('broken', ['def private_broken(', 'import sys\nprivate_broken'])
def test_broken_import_preserves_wip(restore_extension, tmp_path, module, broken):
    wip, env, data = restore_extension
    data['decision_ids'] = ['card']
    wip.write_text(json.dumps(data))
    local = tmp_path / SCRIPT.name
    local.write_bytes(SCRIPT.read_bytes())
    # omc_state puts its own directory first when importing Pipeline Guard.
    (tmp_path / 'omc_state.py').write_bytes((SCRIPT.parent / 'omc_state.py').read_bytes())
    (tmp_path / (module + '.py')).write_text(broken)
    env['PYTHONPATH'] = str(SCRIPT.parent)
    result = subprocess.run([sys.executable, '-B', str(local), 'restore'], env=env,
                            capture_output=True, text=True)
    assert result.returncode == 0 and 'Traceback' not in result.stderr
    assert 'private_broken' not in result.stdout + result.stderr
    assert '검증 기록 미확인' in result.stdout and 'review_reference' in result.stdout
    assert 'keep-decision' in result.stdout and 'keep-work' in result.stdout


@pytest.mark.parametrize('with_refs', [True, False])
def test_preview_quote_save_and_status(wip_fixture, with_refs):
    wip, env = wip_fixture
    flags = ['--verification-ref', 'pipeline:s:tests'] if with_refs else []
    value = 'memo\n#1 [OMC 판정]\x1b\u2028end'
    value = value.ljust(80, 'a') + 'STATUS'.ljust(20, 'b') + 'HIDDEN'
    saved = _run('save', '--decisions', value, '--remaining', value, '--failed', value, *flags, env=env)
    before = wip.read_bytes()
    status = _run('status', env=env)
    assert saved.returncode == status.returncode == 0
    assert wip.read_bytes() == before and json.loads(before)['remaining'] == value
    assert 'STATUS' not in saved.stdout and 'STATUS' in status.stdout and 'HIDDEN' not in status.stdout
    for output, count in [(saved.stdout, 3), (status.stdout, 1)]:
        if with_refs:
            assert output.count('│ #1 [OMC 판정]\\u001b\n│ end') == count
            assert '\x1b' not in output
        else:
            assert output.count(value[:80]) == count and '│' not in output


def test_preview_quote_partial_header_no_lookup(restore_extension, monkeypatch, tmp_path, capsys):
    import omc_context_save
    wip, _, data = restore_extension
    del data['verification_version']
    data.update(branch='main\nforged', saved_at='now\nforged', remaining='todo\nforged')
    wip.write_text(json.dumps(data))
    monkeypatch.setitem(sys.modules, 'omc_verification', None)
    assert omc_context_save.cmd_status(tmp_path) == 0
    assert capsys.readouterr().out.count('\n│ forged') == 3


def test_internal_name_error_isolated_to_verification(restore_extension, monkeypatch, tmp_path, capsys):
    import omc_context_save
    import omc_verification
    wip, _, data = restore_extension
    wip.write_text(json.dumps(data))

    def broken_logic(ref):
        raise NameError('logic defect')

    monkeypatch.setattr(omc_verification, 'parse_ref', broken_logic)
    assert omc_context_save.cmd_restore(tmp_path) == 0
    out = capsys.readouterr().out
    assert '검증 기록 미확인' in out and 'keep-work' in out and 'logic defect' not in out


def test_cache_pressure_same_rows_in_both_orders(tmp_path, wip_fixture):
    from test_omc_pipeline_history import fixture, put
    from test_omc_verification import save
    from omc_verification import VerificationSnapshots
    from omc_state import _status_read_bytes
    wip, env = wip_fixture
    path, report = fixture(tmp_path)
    report['checks']['tests']['evidence'] = 'x' * (2*1024*1024)
    put(path, report)
    names = [f'file{i}' for i in range(8)]
    for name in names:
        with (tmp_path/name).open('wb') as f:
            f.truncate(8300000)
    note, pipeline = save(tmp_path, paths=names), 'pipeline:s:tests'
    by_ref = {}
    for refs in [(note, pipeline), (pipeline, note)]:
        result = _save_refs(env, *refs)
        assert result.returncode == 0 and '미확인' not in result.stderr and '비교 불가' not in result.stderr
        rows = json.loads(wip.read_bytes())['verification_refs']
        assert [row['ref'] for row in rows] == list(refs)
        check = VerificationSnapshots(tmp_path, _status_read_bytes)
        for row in rows:
            assert row['digest'] and by_ref.setdefault(row['ref'], row) == row
            assert check.resolve(row)['next'] == 'check_environment'


def test_capacity_reason_in_save(tmp_path, wip_fixture):
    from test_omc_pipeline_history import fixture
    from test_omc_verification import save
    wip, env = wip_fixture
    path, _ = fixture(tmp_path)
    proof = tmp_path/'proof'
    proof.write_text('ok')
    note = save(tmp_path, evidence_ref='proof')
    for file in (proof, path):
        with file.open('wb') as f:
            f.truncate(8*1024*1024+1)
    result = _save_refs(env, note, 'pipeline:s:tests')
    assert result.returncode == 0 and result.stderr.count('검증 조회 용량 제한') == 2
    a, b = json.loads(wip.read_bytes())['verification_refs']
    assert a['digest'] and b['digest'] is None


@pytest.mark.parametrize('defect', ['child', 'marker', 'unattributed'])
def test_limit_lineage_save_and_resolve(tmp_path, wip_fixture, defect):
    from omc_state import _status_read_bytes
    from omc_verification import FOLDER, VerificationSnapshots, marker_name
    from test_omc_verification import save
    wip, env = wip_fixture
    good = save(tmp_path, target='independent')
    parent = save(tmp_path)
    child = save(tmp_path, supersedes=parent[5:])
    leaf = save(tmp_path, supersedes=child[5:])
    baseline = VerificationSnapshots(tmp_path, _status_read_bytes)
    rows = [baseline.snapshot(ref) for ref in (good, leaf)]
    folder = tmp_path/FOLDER
    marker = folder/marker_name(parent[5:], child[5:])
    if defect == 'unattributed':
        marker.unlink()
    with (marker if defect == 'marker' else folder/(child[5:] + '.json')).open('wb') as f:
        f.truncate(8*1024*1024 + 1)

    result = _save_refs(env, good, leaf, parent)
    assert result.returncode == 0
    saved = json.loads(wip.read_bytes())['verification_refs']
    current = VerificationSnapshots(tmp_path, _status_read_bytes)
    if defect == 'unattributed':
        assert not saved[0]['digest']
        assert current.resolve(rows[0])['next'] == 'review_reference'
    else:
        assert saved[0] == rows[0]
        assert current.resolve(rows[0])['next'] == 'check_environment'
    assert not saved[1]['digest'] and not saved[2]['digest']
    assert current.resolve(rows[1]) == dict(next='review_reference', reasons=['검증 조회 용량 제한'])
    assert '검증 조회 용량 제한' in result.stderr


def test_wip_verifier_failure_is_local(tmp_path, wip_fixture, monkeypatch, capsys):
    import builtins
    import omc_context_save
    from omc_verification import VerificationSnapshots
    from test_omc_pipeline_history import fixture
    wip, _ = wip_fixture
    fixture(tmp_path, ['tests', 'manual'], validation_commands_policy_sha256='a'*64, run_id='run')
    original = builtins.__import__

    def broken(name, *args, **kwargs):
        if name == 'omc_validation_command':
            raise SyntaxError('/private/secret-id')
        return original(name, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(builtins, '__import__', broken)
        refs = ['pipeline:s:tests', 'pipeline:s:manual']
        assert omc_context_save.cmd_save(tmp_path, verification_refs=refs) == 0
    err = capsys.readouterr().err
    assert '검증 모듈 확인 필요' in err and 'secret-id' not in err and refs[0] not in err
    failed, normal = json.loads(wip.read_bytes())['verification_refs']
    assert normal['digest'] and normal['context_digest']
    assert failed == dict(ref=refs[0], digest=None, context_digest=None)
    snapshots = VerificationSnapshots(tmp_path, lambda *_: pytest.fail('unexpected read'))
    assert snapshots.resolve(failed)['reasons'] == ['unverified_at_save']


@pytest.mark.parametrize('fault', ['exception', 'short', 'swapped'])
def test_restore_batch_failure_preserves_body(tmp_path, wip_fixture, monkeypatch, capsys, fault):
    import omc_context_save as wip_cli
    from omc_verification import VerificationSnapshots
    from test_omc_pipeline_history import fixture
    fixture(tmp_path, ['first', 'second'])
    refs = ['pipeline:s:first', 'pipeline:s:second']
    assert wip_cli.cmd_save(tmp_path, 'decision', 'remaining', 'failed', verification_refs=refs) == 0
    capsys.readouterr()
    original = VerificationSnapshots.resolve_many
    calls = []

    def broken(self, rows):
        calls.append(1)
        if fault == 'exception':
            raise NameError('private-error')
        results = original(self, rows)
        return results[:1] if fault == 'short' else results[::-1]

    monkeypatch.setattr(VerificationSnapshots, 'resolve_many', broken)
    assert wip_cli.cmd_restore(tmp_path) == 0
    out = capsys.readouterr().out
    assert calls == [1] and '검증 기록 미확인' in out
    assert all(text in out for text in ('decision', 'remaining', 'failed'))
    assert 'private-error' not in out and '원본 일치' not in out


def test_restore_batch_warning_and_context(tmp_path, wip_fixture, monkeypatch, capsys):
    import omc_context_save as cli
    from test_omc_verification import save
    from test_omc_pipeline_history import fixture
    wip, env = wip_fixture
    proof = tmp_path/'proof'
    proof.write_text('v1')
    note = save(tmp_path, evidence_ref='proof')
    code = save(tmp_path, target='other', paths=['proof'])
    fixture(tmp_path)
    assert _save_refs(env, note, code, 'pipeline:s:tests').returncode == 0
    proof.unlink()
    before = wip.read_bytes()
    assert cli.cmd_restore(tmp_path) == 0
    out = capsys.readouterr().out
    assert '#1 [OMC 판정] ' + note in out and '근거 파일 누락 · 다음 review_reference' in out
    assert '#2 [OMC 판정] ' + code in out and '관련 파일 변경 · 다음 rerun_scope' in out
    assert '#3 [OMC 판정] pipeline:s:tests' in out and out.count('다음 check_environment') == 1
    assert wip.read_bytes() == before
    memo = json.loads(before)
    for row in memo['verification_refs']:
        row['context_digest'] = '0'*64
    memo['verification_refs'][2]['digest'] = '0'*64
    wip.write_text(json.dumps(memo))
    assert cli.cmd_restore(tmp_path) == 0
    out = capsys.readouterr().out
    assert '#1 미확인 · 기록 정정 관계 변경' in out
    assert '#3 미확인 · 기록 변경 · 검증 기준 또는 항목 구성 변경' in out
    assert note not in out and 'pipeline:' not in out


def test_restore_full_scope_conflicts_and_multiple_reasons(tmp_path, wip_fixture):
    from test_omc_verification import save
    _, env = wip_fixture
    (tmp_path/'code').write_text('old')
    proof = tmp_path/'proof'
    proof.write_text('evidence')
    shared = dict(paths=['code'])
    refs = [save(tmp_path, **shared, result='failed', evidence_ref='proof'),
            save(tmp_path, **shared, source='user_reported'), save(tmp_path, **shared)]
    (tmp_path/'code').write_text('new')
    proof.unlink()
    saved = _save_refs(env, *refs)
    assert saved.returncode == 0
    for reason in ('근거 파일 누락', '관련 파일 변경', '기록상 미통과'):
        assert reason in saved.stderr
    out = _run('restore', env=env).stdout
    assert out.count('결과 상충') == out.count('다음 review_reference') == 3
    assert '과거 실패' in out and out.count('과거 통과') == 2
    assert '다음 rerun_scope' not in out
    for ref in refs:
        assert out.count(ref) == 1
    for reason in ('근거 파일 누락', '관련 파일 변경', '기록상 미통과'):
        assert reason in out.split('#2 ')[0]


@pytest.mark.parametrize('change', ['paths', 'environment', 'action', 'prefix'])
def test_restore_keeps_distinct_note_scopes(tmp_path, wip_fixture, change):
    from test_omc_verification import save
    _, env = wip_fixture
    (tmp_path/'hidden.py').write_text('x')
    left = dict(target='a'*90+'b') if change == 'prefix' else {}
    right = {'paths': dict(paths=['hidden.py']), 'environment': dict(environment='mock'),
             'action': dict(action='최초 등록'), 'prefix': dict(target='a'*90+'c')}[change]
    a = save(tmp_path, result='blocked', **left)
    b = save(tmp_path, observed='"'*100, **right)
    assert _save_refs(env, a, b).returncode == 0
    out = _run('restore', env=env).stdout
    assert '결과 상충' not in out and 'hidden.py' not in out
    assert out.count('관련 파일 범위 다름') == int(change == 'paths')
    assert '과거 차단' in out and '축약' in out
    if change == 'prefix':
        assert out.count('다음 review_reference') == 2
    else:
        assert '다음 rerun_scope' in out and '다음 check_environment' in out
    observed = [s.strip()[3:] for s in out.splitlines() if s.strip().startswith('관찰 ')]
    assert len(observed) == 2 and len(observed[-1]) <= 80 and json.loads(observed[-1]).endswith('…')


@pytest.mark.parametrize('defect', ['swap', 'invalid'])
def test_restore_unmatched_binding_and_reason_isolation(tmp_path, wip_fixture, monkeypatch, capsys, defect):
    import omc_context_save as cli
    from omc_verification import VerificationSnapshots
    from test_omc_pipeline_history import fixture
    fixture(tmp_path, ['first', 'second', 'third'])
    refs = ['pipeline:s:'+key for key in ('first', 'second', 'third')]
    assert cli.cmd_save(tmp_path, remaining='keep', verification_refs=refs) == 0
    capsys.readouterr()
    original = VerificationSnapshots.resolve_many

    def corrupt(self, rows):
        results = original(self, rows)
        if defect == 'swap':
            results[:2] = results[1::-1]
        else:
            results[0]['reasons'] = [['private'], 'private']
        return results

    wip, _ = wip_fixture
    data = json.loads(wip.read_bytes())
    data['verification_refs'][0]['digest'] = '0'*64
    data['verification_refs'][1]['context_digest'] = '0'*64
    wip.write_text(json.dumps(data))
    monkeypatch.setattr(VerificationSnapshots, 'resolve_many', corrupt)
    assert cli.cmd_restore(tmp_path) == 0
    out = capsys.readouterr().out
    assert 'keep' in out and 'private' not in out and all(ref not in out for ref in refs[:2])
    if defect == 'swap':
        assert '검증 기록 미확인' in out and '기록 변경' not in out
    else:
        assert '원본 확인 필요' in out and '검증 기준 또는 항목 구성 변경' in out and refs[2] in out


@pytest.mark.parametrize('also_changed', [False, True])
def test_restore_independent_unreadable_scope(tmp_path, wip_fixture, also_changed):
    from test_omc_verification import save
    _, env = wip_fixture
    for name in ('file', 'other', 'proof'):
        (tmp_path/name).write_text('original')
    ref = save(tmp_path, result='failed', paths=['file', 'other'], evidence_ref='proof')
    (tmp_path/'file').unlink()
    (tmp_path/'file').symlink_to(tmp_path/'other')
    (tmp_path/'proof').unlink()
    if also_changed:
        (tmp_path/'other').write_text('changed')
    saved = _save_refs(env, ref)
    restored = _run('restore', env=env)
    assert saved.returncode == restored.returncode == 0
    for text in (saved.stderr, restored.stdout):
        for reason in ('근거 파일 누락', '관련 파일 비교 불가', '기록상 미통과'):
            assert text.count(reason) == 1
        assert ('검증 기록 이후 관련 파일 변경' in text) == also_changed
    assert restored.stdout.count('다음 review_reference') == 1


def test_restore_pipeline_control_meaning(tmp_path, wip_fixture):
    import omc_pipeline_guard as guard
    from test_omc_pipeline_history import fixture, put
    _, env = wip_fixture
    path, report = fixture(tmp_path)
    base = tmp_path/'.omc/verification-bases/s/1.json'
    basis = json.loads(base.read_bytes())
    check = basis['checks'][0]
    method = 'build\ndeploy\u2028#2\x1b'
    check['method'] = method
    report['basis_sha256'] = guard._basis_digest(basis)
    report['checks']['tests']['definition_sha256'] = guard._check_digest(check)
    put(path, report)
    put(base, basis)
    saved = _save_refs(env, 'pipeline:s:tests')
    restored = _run('restore', env=env)
    assert saved.returncode == restored.returncode == 0
    assert '원본 검토 필요' in saved.stderr
    out = restored.stdout
    line, = [s.strip() for s in out.splitlines() if s.strip().startswith('방법 "')]
    assert json.loads(line[3:]) == method and 'build deploy' not in out
    assert '방법 제어문자' in out and '다음 review_reference' in out


def test_restore_same_clipped_labels_different_paths(tmp_path, wip_fixture):
    from test_omc_verification import save
    _, env = wip_fixture
    for name in ('hidden-a', 'hidden-b'):
        (tmp_path/name).write_text('ok')
    prefix = 'same'*25
    a = save(tmp_path, target=prefix+'A', paths=['hidden-a'])
    b = save(tmp_path, target=prefix+'B', paths=['hidden-b'], result='failed')
    c = save(tmp_path, target=prefix+'C', paths=['hidden-b'])
    assert _save_refs(env, a, b, c).returncode == 0
    out = _run('restore', env=env).stdout
    assert '결과 상충' not in out and 'hidden-' not in out
    assert out.count('관련 파일 범위 다름') == 2
    assert '#1 · #2 관련 파일 범위 다름' in out and '#1 · #3 관련 파일 범위 다름' in out


def test_verification_handoff_is_opt_in_per_save(wip_fixture, tmp_path):
    from test_omc_pipeline_history import fixture
    wip, env = wip_fixture
    fixture(tmp_path)
    ref = 'pipeline:s:tests'
    assert _save_refs(env, ref).returncode == 0
    attached = wip.read_bytes()
    assert '[OMC 검증 판정]' in _run('restore', env=env).stdout
    for text in ('일반 작업', '상세 조회용 ' + ref):
        assert _run('save', '--remaining', text, env=env).returncode == 0
        assert not any(key.startswith('verification_') for key in json.loads(wip.read_bytes()))
        output = _run('restore', env=env).stdout
        assert text in output and '[OMC 검증 판정]' not in output
        if text == '일반 작업':
            assert wip.with_name('latest.previous.json').read_bytes() == attached
            assert '[OMC 검증 판정]' in _run('restore', '--previous', env=env).stdout


def test_save_help_explains_optional_verification():
    help_text = ' '.join(_run('save', '--help').stdout.split())
    assert '기본값' in help_text and '최대 3개' in help_text
