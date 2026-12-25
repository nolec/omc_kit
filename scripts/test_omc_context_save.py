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


@pytest.mark.parametrize("broken", [b"{", b"[]", b"{}", b'{"saved_at":"date","remaining":[]}', b"\xff"])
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
