import json
import subprocess
import sys
from pathlib import Path

import pytest

CLI = Path(__file__).with_name("omc.py")
BASE = dict(target="결제수단", action="카드 재등록", expected="갱신", observed="목록 갱신",
            environment="qa", method="browser", source="agent_observed", result="passed")


def call(root, *args, data=None, code=0):
    p = subprocess.run([sys.executable, "-B", str(CLI), "state", "verification", *args,
                        "--target", str(root), "--json"], capture_output=True, text=True,
                       input=json.dumps(data, ensure_ascii=False))
    assert p.returncode == code, (p.stderr, p.stdout)
    return json.loads(p.stdout)


def save(root, **extra):
    return call(root, "record", "--stdin", data={**BASE, **extra})["ref"]


def show(root, ref, code=0):
    return call(root, "show", "--ref", ref, code=code)


def test_snapshot(tmp_path):
    code = tmp_path / "file"
    code.write_text("B")
    ref = save(tmp_path, paths=["file"])
    v = show(tmp_path, ref)
    assert v["files_since_record"] == "unchanged"
    assert v["execution_code_match"] == v["environment_match"] == "unknown"
    assert v["evidence_status"] == "reported"
    code.write_text("C")
    assert show(tmp_path, ref)["next"] == "rerun_scope"
    code.unlink()
    assert show(tmp_path, ref)["files_since_record"] == "changed"
    assert not (tmp_path / ".omc/state/latest.json").exists()
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    assert not subprocess.check_output(["git", "status", "--porcelain", "--", ".omc"], cwd=tmp_path)


def test_evidence(tmp_path):
    f = tmp_path / "log"
    f.write_text("ok")
    ref = save(tmp_path, evidence_ref="log")
    assert show(tmp_path, ref)["evidence_status"] == "evidence_attached"
    f.write_text("changed")
    assert show(tmp_path, ref)["evidence_status"] == "unavailable"
    f.unlink()
    assert show(tmp_path, ref)["next"] == "review_reference"


def test_find(tmp_path):
    assert call(tmp_path, "find", "--query", "카드")["items"] == []
    assert not list(tmp_path.iterdir())
    first = save(tmp_path, result="failed", observed="오류")
    for env in ("mock", "local", "local", "local"):
        save(tmp_path, environment=env)
    r = call(tmp_path, "find", "--query", "카드")
    assert len(r["items"]) == 3 and r["items"][0]["ref"] == first
    assert r["omitted"] == {"passed": 2}
    correction = save(tmp_path, supersedes=first[5:])
    assert show(tmp_path, first)["next"] == "review_reference"
    assert call(tmp_path, "find", "--query", "카드", "--environment", "qa")["items"][0]["ref"] == correction
    save(tmp_path, supersedes=first[5:])
    assert show(tmp_path, first)["conflict"]
    assert show(tmp_path, correction)["next"] == "review_reference"


@pytest.mark.parametrize("extra", [
    {"paths": ["../outside"]}, {"paths": [".git/config"]}, {"paths": ["link"]},
    {"observed": "Authorization: Bearer abc123"}, {"observed": " "},
    {"observed_at": "2026-12-01"}, {"supersedes": "abcd"}, {"evidence_status": "receipt_verified"},
    {"evidence_ref": "huge"}, {"result": []}, {"target": "가"*3000},
])
def test_reject(tmp_path, extra):
    (tmp_path / "huge").touch()
    with (tmp_path / "huge").open("wb") as f:
        f.truncate(9*1024*1024)
    (tmp_path / "link").symlink_to("huge")
    call(tmp_path, "record", "--stdin", data={**BASE, **extra}, code=2)
    assert not (tmp_path / ".omc").exists()


def test_isolate(tmp_path):
    ref = save(tmp_path, result="blocked")
    folder = tmp_path / ".omc/state/verification-notes"
    path = next(folder.glob("*.json"))
    assert not path.stat().st_mode & 0o077
    (folder / ("a"*32 + ".json")).write_text("{")
    r = call(tmp_path, "find", "--query", "카드", code=1)
    assert r["items"][0]["ref"] == ref and r["status"] == "incomplete"
    assert show(tmp_path, "note:"+"b"*32, 1)["status"] == "absent"


def test_link_folder(tmp_path):
    (tmp_path / ".omc").symlink_to(tmp_path)
    call(tmp_path, "record", "--stdin", data=BASE, code=2)
    assert not (tmp_path / "state").exists()


def test_path_and_lost_original(tmp_path):
    (tmp_path / "a").write_text("test")
    first = save(tmp_path, paths=["a"], source="user_reported")
    second = save(tmp_path, paths=["a"], source="user_reported", supersedes=first[5:])
    third = save(tmp_path, paths=["a"], source="user_reported", supersedes=second[5:])
    (tmp_path / ".omc/state/verification-notes" / (first[5:] + ".json")).unlink()
    assert show(tmp_path, third)["next"] == "review_reference"
    assert call(tmp_path, "find", "--path", "a")["items"][0]["review_required"]


def test_install_and_reinstall(tmp_path, monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "CLI", tmp_path / "scripts/omc.py")
    install = [sys.executable, "-B", str(Path(__file__).with_name("install.py")), "--target", str(tmp_path)]
    subprocess.run(install, capture_output=True, check=True)
    ref = save(tmp_path, method="command", observed="0 tests", result="unrun")
    subprocess.run(install + ["--force"], capture_output=True, check=True)
    v = show(tmp_path, ref)
    assert v["next"] == "rerun_scope" and v["evidence_status"] == "reported"


FOLDER = Path(".omc/state/verification-notes")


@pytest.mark.parametrize("delta", [dict(environment="mock"), dict(target="상품"),
                                    dict(action="삭제"), dict(method="manual"), dict(paths=[])])
def test_scope_correction(tmp_path, delta):
    (tmp_path / "a").write_text("x")
    ref = save(tmp_path, paths=["a"], result="failed")
    data = {**BASE, "paths": ["a"], "supersedes": ref[5:], **delta}
    call(tmp_path, "record", "--stdin", data=data, code=2)
    assert call(tmp_path, "find", "--query", "카드", "--environment", "qa")["items"][0]["ref"] == ref


def test_missing_replacement(tmp_path):
    first = save(tmp_path)
    second = save(tmp_path, supersedes=first[5:], result="failed")
    (tmp_path / FOLDER / (second[5:] + ".json")).unlink()
    item = show(tmp_path, first, 1)
    assert item["review_required"] and item["next"] == "review_reference"
    assert item["missing_correction"]
    assert not call(tmp_path, "find", "--query", "카드", code=1)["items"]


def test_relevance_and_limits(tmp_path):
    exact = save(tmp_path, target="도메인 구매", action="결제 확인")
    for name in ["회원", "배송", "상품"]:
        save(tmp_path, target=name, action="정보 확인", result="failed")
    v = call(tmp_path, "find", "--query", "도메인 구매 결제 확인")
    item = v["items"][0]
    assert item["ref"] == exact and v["omitted"] == {"failed": 1}
    assert not item["evidence_checked"] and item["requires_detail_check"]
    assert item["execution_code_match"] == "unknown"


def test_git_exposure(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    folder = tmp_path / FOLDER
    folder.mkdir(parents=True)
    rules = folder / ".gitignore"
    rules.write_text("# custom\n")
    call(tmp_path, "record", "--stdin", data=BASE, code=2)
    assert rules.read_text() == "# custom\n" and not list(folder.glob("*.json"))
    rules.write_text("/*.json\n")
    ref = save(tmp_path)
    subprocess.run(["git", "add", "-f", str(folder / (ref[5:] + ".json"))], cwd=tmp_path, check=True)
    call(tmp_path, "record", "--stdin", data=BASE, code=2)
    import omc_doctor
    assert any("verification-notes" in c.label for c in omc_doctor.run_checks(tmp_path))


def test_reusable_lookup(tmp_path):
    import omc_verification as verify
    refs = [save(tmp_path) for _ in range(2)]
    reads = []
    def read(path, root):
        reads.append(path)
        return path.read_bytes()
    index = verify.NoteIndex(tmp_path, read)
    for ref in refs:
        assert index.show(ref)["ref"] == ref
    assert len(reads) == 2


def test_legacy_scope_mismatch_preserves_failure(tmp_path):
    first = save(tmp_path, result="failed")
    other = save(tmp_path, environment="mock")
    path = tmp_path / FOLDER / (other[5:] + ".json")
    note = json.loads(path.read_text())
    note["schema_version"] = 1
    note["report"]["supersedes"] = first[5:]
    path.write_text(json.dumps(note))
    result = call(tmp_path, "find", "--query", "카드", "--environment", "qa", code=1)
    assert result["items"][0]["ref"] == first and result["items"][0]["review_required"]


def test_marker_loss_requires_review(tmp_path):
    first = save(tmp_path)
    second = save(tmp_path, supersedes=first[5:])
    next((tmp_path / FOLDER).glob("*.corrected.json")).unlink()
    assert show(tmp_path, first, 1)["review_required"]
    assert show(tmp_path, second, 1)["next"] == "review_reference"


def test_interrupted_publication(tmp_path, monkeypatch):
    import io
    import omc_verification as verify
    from omc_state import _status_read_bytes
    first = save(tmp_path)
    publish = verify.lesson._publish_json

    def stop_after_marker(path, record):
        if not path.name.endswith(".corrected.json"):
            raise OSError("interrupted")
        publish(path, record)

    data = dict(BASE, supersedes=first[5:], result="failed")
    monkeypatch.setattr(verify.lesson, "_publish_json", stop_after_marker)
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(data).encode())))
    with pytest.raises(OSError):
        verify.record(tmp_path, tmp_path / FOLDER, _status_read_bytes)
    assert show(tmp_path, first, 1)["next"] == "review_reference"


def test_many_notes_share_single_scan(tmp_path):
    import omc_verification as verify
    from omc_state import _status_read_bytes
    first = save(tmp_path)
    folder = tmp_path / FOLDER
    original = json.loads((folder / (first[5:] + ".json")).read_text())
    for i in range(999):
        key = f"{i:032x}"
        (folder / (key + ".json")).write_text(json.dumps(dict(original, id=key)))
    calls = []

    def read(path, root):
        calls.append(path)
        return _status_read_bytes(path, root)

    index = verify.NoteIndex(tmp_path, read)
    for i in range(50):
        assert index.show(f"note:{i:032x}")["status"] == "found"
    assert len(calls) == 1000


def test_shared_code_digest_only_within_one_index(tmp_path):
    import omc_verification as verify
    from omc_state import _status_read_bytes
    path = tmp_path / "code"
    path.write_text("before")
    refs = [save(tmp_path, paths=["code"]) for _ in range(2)]
    reads = []

    def read(file, root):
        reads.append(file)
        return _status_read_bytes(file, root)

    index = verify.NoteIndex(tmp_path, read)
    for ref in refs:
        assert index.show(ref)["files_since_record"] == "unchanged"
    assert reads.count(path) == 1
    path.write_text("after")
    assert verify.NoteIndex(tmp_path, read).show(refs[0])["files_since_record"] == "changed"


def test_correction_preserves_baseline(tmp_path):
    for name in ("app", "log"):
        (tmp_path / name).write_text("A")
    when = "2026-12-25T09:00:00+09:00"
    a = save(tmp_path, paths=["app"], evidence_ref="log", observed_at=when)
    for name in ("app", "log"):
        (tmp_path / name).write_text("B")
    b = save(tmp_path, paths=["app"], supersedes=a[5:], observed="수정한 설명")
    v = show(tmp_path, b)
    assert v["files_since_record"] == "changed"
    assert v["evidence_status"] == "unavailable" and v["next"] == "review_reference"
    assert v["observed_at"] == when and v["evidence_ref"] == "log"
    (tmp_path / "log").unlink()
    c = save(tmp_path, paths=["app"], supersedes=b[5:], evidence_ref="log")
    latest = show(tmp_path, c)
    assert latest["evidence_file"] == "missing"
    assert latest["original_created_at"] == show(tmp_path, a)["created_at"]


@pytest.mark.parametrize("change", [dict(expected="다른 기준"), dict(source="user_reported"),
                                    dict(observed_at="2026-12-24T09:00:00+09:00"),
                                    dict(evidence_ref="other")])
def test_immutable_observation(tmp_path, change):
    (tmp_path / "other").write_text("new")
    a = save(tmp_path, result="failed")
    call(tmp_path, "record", "--stdin", data={**BASE, "supersedes": a[5:], **change}, code=2)
    assert show(tmp_path, a)["corrections"] == []


def test_damage_only_affects_related_notes(tmp_path):
    other = save(tmp_path, target="도메인", result="failed")
    parent = save(tmp_path)
    child = save(tmp_path, supersedes=parent[5:])
    (tmp_path / FOLDER / (child[5:] + ".json")).unlink()
    v = show(tmp_path, other)
    assert v["collection_status"] == "incomplete" and v["status"] == "found"
    assert not v["review_required"] and v["next"] == "rerun_scope"
    assert show(tmp_path, parent, 1)["review_required"]
    assert not call(tmp_path, "find", "--query", "도메인", code=1)["items"][0]["review_required"]


def test_unattributed_damage_is_conservative(tmp_path):
    ref = save(tmp_path)
    (tmp_path / FOLDER / ("a"*32 + ".json")).write_text("{")
    assert show(tmp_path, ref, 1)["next"] == "review_reference"


@pytest.mark.parametrize("field", ["expected", "source", "observed_at", "files", "evidence_sha256"])
def test_legacy_changed_baseline_keeps_failure_visible(tmp_path, field):
    (tmp_path / "app").write_text("original")
    args = dict(paths=["app"], evidence_ref="app")
    first = save(tmp_path, result="failed", **args)
    child = save(tmp_path, supersedes=first[5:], **args)
    path = tmp_path / FOLDER / (child[5:] + ".json")
    data = json.loads(path.read_text())
    if field == "files":
        data["files"]["app"] = "0" * 64
    elif field == "evidence_sha256":
        data[field] = "0" * 64
    else:
        data["report"][field] = {"expected": "새 기준", "source": "user_reported",
                                 "observed_at": "2026-12-24T12:00:00+09:00"}[field]
    path.write_text(json.dumps(data))
    items = call(tmp_path, "find", "--query", "카드", code=1)["items"]
    assert [i["ref"] for i in items] == [first]
    assert items[0]["review_required"] and items[0]["result"] == "failed"


def test_corrupt_child_is_scoped_by_valid_marker(tmp_path):
    first = save(tmp_path)
    second = save(tmp_path, supersedes=first[5:])
    third = save(tmp_path, supersedes=second[5:])
    other = save(tmp_path, target="배송")
    (tmp_path / FOLDER / (third[5:] + ".json")).write_text("{")
    assert show(tmp_path, first, 1)["record_status"] == "incomplete"
    assert show(tmp_path, second, 1)["missing_correction"]
    assert show(tmp_path, other)["record_status"] == "valid"


@pytest.mark.parametrize('raw', [
    '{"obj":{"x":1,"x":2}}', '{"val":NaN}', '{"val":Infinity}',
    '{"val":-Infinity}', '{"val":1e999}',
])
def test_verification_rejects_ambiguous_json(raw):
    from omc_verification import decode_object
    with pytest.raises(ValueError):
        decode_object(raw)


def test_duplicate_input_is_rejected_before_publish(tmp_path):
    raw = '{"result":"failed",' + json.dumps(BASE)[1:]
    p = subprocess.run([sys.executable, '-B', str(CLI), 'state', 'verification', 'record',
                        '--stdin', '--target', str(tmp_path), '--json'],
                       input=raw, capture_output=True, text=True)
    assert p.returncode == 2 and json.loads(p.stdout)['status'] == 'invalid'
    assert not (tmp_path / FOLDER).exists()


def test_shared_evidence_read_once_for_multiple_snapshots(tmp_path):
    from omc_state import _status_read_bytes
    from omc_verification import VerificationSnapshots
    evidence = tmp_path/'proof.txt'
    evidence.write_text('original')
    refs = [save(tmp_path, target=t, evidence_ref=evidence.name) for t in ('A', 'B', 'C')]
    evidence.write_text('modified')
    reads = []

    def read(path, root):
        reads.append(path)
        return _status_read_bytes(path, root)

    snapshots = VerificationSnapshots(tmp_path, read)
    for ref in refs:
        warnings = []
        assert snapshots.snapshot(ref, warnings=warnings)['digest']
        assert len(warnings) == 1 and '근거 파일 변경' in warnings[0]
    assert reads.count(evidence) == 1


def test_shared_evidence_failure_cached_only_for_one_command(tmp_path):
    from omc_state import _status_read_bytes
    from omc_verification import VerificationSnapshots
    evidence = tmp_path/'proof.txt'
    evidence.write_text('original')
    refs = [save(tmp_path, target=t, evidence_ref=evidence.name) for t in ('A', 'B')]
    reads = []

    def read(path, root):
        if path == evidence:
            reads.append(path)
            if len(reads) == 1:
                raise PermissionError
        return _status_read_bytes(path, root)

    snapshots = VerificationSnapshots(tmp_path, read)
    for ref in refs:
        warnings = []
        snapshots.snapshot(ref, warnings=warnings)
        assert len(warnings) == 1 and '근거 파일 확인 불가' in warnings[0]
    assert len(reads) == 1
    warnings = []
    VerificationSnapshots(tmp_path, read).snapshot(refs[0], warnings=warnings)
    assert not warnings and len(reads) == 2


@pytest.mark.parametrize('pipeline_first', [False, True])
@pytest.mark.parametrize('failure', [None, 'missing', 'unreadable'])
def test_handoff_shared_report(tmp_path, pipeline_first, failure):
    from omc_state import _status_read_bytes
    from omc_verification import VerificationSnapshots
    from test_omc_pipeline_history import fixture
    path, _ = fixture(tmp_path)
    note = save(tmp_path, evidence_ref=str(path.relative_to(tmp_path)))
    refs = [note, 'pipeline:s:tests']
    baseline = VerificationSnapshots(tmp_path, _status_read_bytes)
    saved = {ref: baseline.snapshot(ref) for ref in refs}
    reads = []

    def read(file, root):
        if file == path:
            reads.append(file)
            if len(reads) == 1:
                if failure == 'missing':
                    return None
                if failure == 'unreadable':
                    raise PermissionError('private')
        return _status_read_bytes(file, root)

    current = VerificationSnapshots(tmp_path, read)
    if pipeline_first:
        refs.reverse()
    results = {ref: current.resolve(saved[ref]) for ref in refs}
    assert reads == [path]
    assert results[note]['view']['evidence_file'] == {
        None: 'unchanged', 'missing': 'missing', 'unreadable': 'unknown'}[failure]
    for result in results.values():
        assert result['next'] == ('review_reference' if failure else 'check_environment')
    if failure:
        assert 'view' not in results['pipeline:s:tests']
        assert 'private' not in str(results['pipeline:s:tests'])
    assert VerificationSnapshots(tmp_path, read).resolve(saved[note])['next'] == 'check_environment'
    assert len(reads) == 2


@pytest.mark.parametrize('source', ['NoteIndex', 'PipelineHistory'])
def test_handoff_index_failure_is_local(tmp_path, monkeypatch, source):
    import omc_verification as v
    import omc_pipeline_history as h
    from omc_state import _status_read_bytes
    from test_omc_pipeline_history import fixture
    fixture(tmp_path, ['tests', 'other'])
    notes = [save(tmp_path, target=x) for x in ('A', 'B')]
    pipeline = ['pipeline:s:tests', 'pipeline:s:other']
    module, affected, healthy = (v, notes, pipeline) if source == 'NoteIndex' else (h, pipeline, notes)
    original = getattr(module, source)
    calls = []

    def create(*args):
        calls.append(1)
        if len(calls) == 1:
            raise PermissionError('private')
        return original(*args)

    monkeypatch.setattr(module, source, create)
    s = v.VerificationSnapshots(tmp_path, _status_read_bytes)
    for ref in affected:
        with pytest.raises(v.SnapshotUnavailable) as exc:
            s.snapshot(ref)
        assert 'private' not in str(exc.value)
    assert len(calls) == 1
    assert s.snapshot(healthy[0])['digest']
    assert v.VerificationSnapshots(tmp_path, _status_read_bytes).snapshot(affected[0])['digest']


@pytest.mark.parametrize('changes', [(), ('digest',), ('context_digest',), ('digest', 'context_digest')])
def test_handoff_compare_before_show(tmp_path, changes):
    from omc_state import _status_read_bytes
    from omc_verification import VerificationSnapshots
    proof = tmp_path / 'proof'
    proof.write_text('before')
    ref = save(tmp_path, evidence_ref='proof')
    saved = VerificationSnapshots(tmp_path, _status_read_bytes).snapshot(ref)
    for name in changes:
        saved[name] = '0'*64
    proof.write_text('after')
    reads = []

    def read(file, root):
        reads.append(file)
        return _status_read_bytes(file, root)

    result = VerificationSnapshots(tmp_path, read).resolve(saved)
    assert result['next'] == 'review_reference'
    if changes:
        assert proof not in reads
        assert result == dict(next='review_reference', reasons=list(changes))
    else:
        assert reads.count(proof) == 1
        assert result['view']['evidence_file'] == 'changed'


def test_handoff_null_correction_and_replacement(tmp_path):
    from omc_state import _status_read_bytes
    from omc_verification import VerificationSnapshots
    from test_omc_pipeline_history import fixture, put
    path, report = fixture(tmp_path)
    ref = save(tmp_path)
    original = VerificationSnapshots(tmp_path, _status_read_bytes)
    saved = original.snapshot(ref)
    pipeline = original.snapshot('pipeline:s:tests')
    save(tmp_path, supersedes=ref[5:], result='failed')
    report['checks']['tests']['evidence'] = 'changed'
    put(path, report)
    current = VerificationSnapshots(tmp_path, _status_read_bytes)
    assert current.resolve(dict(saved, digest=None, context_digest=None))['next'] == 'review_reference'
    assert current.notes is None
    assert current.resolve(pipeline) == dict(next='review_reference', reasons=['digest'])
    for i in range(2):
        result = VerificationSnapshots(tmp_path, _status_read_bytes).resolve(saved)
        assert result['next'] == 'review_reference' and 'view' not in result
        if not i:
            save(tmp_path, supersedes=ref[5:])


def test_handoff_bounded_cache(tmp_path, monkeypatch):
    import omc_verification as v
    monkeypatch.setattr(v, '_SNAPSHOT_BYTE_LIMIT', 4)
    reads = []
    def read(path, root):
        reads.append(path)
        return b'1234'
    s = v.VerificationSnapshots(tmp_path, read)
    assert s.read(tmp_path/'a', tmp_path) == b'1234'
    assert s.read(tmp_path/'b', tmp_path) == b'1234'
    assert s.read(tmp_path/'a', tmp_path) == b'1234'
    assert reads == [tmp_path/'a', tmp_path/'b', tmp_path/'a']


def test_handoff_missing_note_and_unregistered_error(tmp_path, monkeypatch):
    import omc_verification as v
    from omc_state import _status_read_bytes
    ref = save(tmp_path)
    record = tmp_path / v.FOLDER / (ref[5:] + '.json')
    before = v.VerificationSnapshots(tmp_path, _status_read_bytes)
    saved = before.snapshot(ref)
    binding = dict(version=1, project=before.project, ref=ref)
    assert saved['digest'] == before.digest(dict(binding, record=json.loads(record.read_bytes())))
    assert saved['context_digest'] == before.digest(dict(binding, context=[[ref[5:], None]]))
    record.unlink()
    after = v.VerificationSnapshots(tmp_path, _status_read_bytes)
    result = after.resolve(saved)
    assert result == dict(next='review_reference', reasons=['메모 누락 또는 손상'])

    def unavailable(ref):
        raise v.SnapshotUnavailable('private input')

    monkeypatch.setattr(after, 'snapshot', unavailable)
    assert after.resolve(saved) == dict(next='review_reference', reasons=['unavailable'])


def test_cache_pressure_rejects_changed_replay(tmp_path, monkeypatch):
    import omc_verification as v
    monkeypatch.setattr(v, '_SNAPSHOT_BYTE_LIMIT', 4)
    reads = iter([b'old', b'next', b'new'])
    s = v.VerificationSnapshots(tmp_path, lambda *_: next(reads))
    assert s.read(tmp_path/'a', tmp_path) == b'old'
    assert s.read(tmp_path/'b', tmp_path) == b'next'
    for _ in range(2):
        with pytest.raises(ValueError):
            s.read(tmp_path/'a', tmp_path)


def test_capacity_reason_does_not_mask_other_rows(tmp_path):
    import omc_verification as v
    from omc_state import _status_read_bytes
    from test_omc_pipeline_history import fixture
    path, _ = fixture(tmp_path)
    proof = tmp_path/'proof'
    proof.write_text('ok')
    note = save(tmp_path, evidence_ref='proof')
    other = save(tmp_path, target='other')
    baseline = v.VerificationSnapshots(tmp_path, _status_read_bytes)
    rows = [baseline.snapshot(ref) for ref in (note, 'pipeline:s:tests', other)]
    for file in (proof, path):
        with file.open('wb') as f:
            f.truncate(8*1024*1024+1)
    current = v.VerificationSnapshots(tmp_path, _status_read_bytes)
    for row in rows[:2]:
        result = current.resolve(row)
        assert result['next'] == 'review_reference'
        assert result['reasons'] == ['검증 조회 용량 제한']
    assert current.resolve(rows[2])['next'] == 'check_environment'


def test_cache_pressure_keeps_shared_report_and_digest(tmp_path, monkeypatch):
    import omc_verification as v
    from omc_state import _status_read_bytes
    from test_omc_pipeline_history import fixture
    report, _ = fixture(tmp_path)
    monkeypatch.setattr(v, '_SNAPSHOT_BYTE_LIMIT', 4096)
    (tmp_path/'large').write_bytes(b'x'*4096)
    first = save(tmp_path, evidence_ref=str(report.relative_to(tmp_path)))
    second = save(tmp_path, paths=['large'])
    reads = []

    def read(path, root):
        reads.append(path)
        return _status_read_bytes(path, root)

    snapshots = v.VerificationSnapshots(tmp_path, read)
    for ref in (first, second, 'pipeline:s:tests'):
        assert snapshots.snapshot(ref, warnings=[])['digest']
    assert reads.count(report) == 1
    assert snapshots.read.size <= 4096
    assert v.digest(tmp_path, 'large', snapshots.read)
    assert reads.count(tmp_path/'large') == 1


@pytest.mark.parametrize('change', ['changed', 'deleted', 'unreadable', 'unchanged'])
def test_replay_conflict_shared_basis(tmp_path, monkeypatch, capsys, change):
    import omc_context_save
    import omc_state
    import omc_verification as v
    from test_omc_pipeline_history import fixture
    fixture(tmp_path)
    basis = tmp_path/'.omc/verification-bases/s/1.json'
    ref = save(tmp_path, evidence_ref=str(basis.relative_to(tmp_path)))
    (tmp_path/'evict').write_bytes(b'x'*4096)
    other = save(tmp_path, target='other', paths=['evict'])
    refs = [ref, other, 'pipeline:s:tests']
    original = omc_state._status_read_bytes
    baseline = v.VerificationSnapshots(tmp_path, original)
    rows = [baseline.snapshot(key) for key in refs]
    monkeypatch.setattr(v, '_SNAPSHOT_BYTE_LIMIT', 4096)
    reads = []

    def read(path, root):
        if path == basis:
            reads.append(path)
            if len(reads) > 1:
                if change == 'changed':
                    return original(path, root) + b' '
                if change == 'deleted':
                    return None
                if change == 'unreadable':
                    raise PermissionError('private')
        return original(path, root)

    current = v.VerificationSnapshots(tmp_path, read)
    assert current.resolve(rows[0])['next'] == 'check_environment'
    assert current.resolve(rows[1])['next'] == 'check_environment'
    expected = 'check_environment' if change == 'unchanged' else 'review_reference'
    assert current.resolve(rows[2])['next'] == expected
    assert current.resolve(rows[0])['next'] == expected
    assert current.notes.show(ref)['next'] == expected
    assert len(reads) == 2

    reads.clear()
    batch = v.VerificationSnapshots(tmp_path, read).resolve_many(rows)
    assert [r['next'] for r in batch] == [expected, 'check_environment', expected]
    assert len(reads) == 2
    reads.clear()
    monkeypatch.setattr(omc_state, '_status_read_bytes', read)
    monkeypatch.setenv('OMC_WIP_PATH', str(tmp_path/'wip.json'))
    assert omc_context_save.cmd_save(tmp_path, verification_refs=refs) == 0
    err = capsys.readouterr().err
    assert ('검증 참조 1 · 조회 중' in err) == (change != 'unchanged')
    assert '검증 참조 2 ·' not in err and 'private' not in err
    assert len(reads) == 2


@pytest.mark.parametrize('source', ['note', 'pipeline'])
@pytest.mark.parametrize('mutation', ['ref', 'result', 'next', 'scope', 'evidence', 'flag'])
def test_view_contract_rejects_inconsistent_detail(tmp_path, monkeypatch, source, mutation):
    from omc_state import _status_read_bytes
    from omc_verification import VerificationSnapshots
    from test_omc_pipeline_history import fixture, put
    if source == 'note':
        ref = save(tmp_path, result='failed')
    else:
        path, report = fixture(tmp_path)
        report['checks']['tests']['status'] = 'failed'
        put(path, report)
        ref = 'pipeline:s:tests'
    s = VerificationSnapshots(tmp_path, _status_read_bytes)
    row = s.snapshot(ref)
    assert s.resolve(row)['next'] == 'rerun_scope'
    view = s._show(ref)
    if mutation == 'ref':
        view['ref'] = 'pipeline:s:other'
    elif mutation == 'result':
        view.update(result='passed', next='check_environment')
        if source == 'pipeline':
            view['reported_result'] = 'passed'
    elif mutation == 'next':
        view['next'] = 'check_environment'
    elif mutation == 'scope':
        view.pop('files_since_record' if source == 'note' else 'judgment_scope')
    elif mutation == 'evidence':
        view['evidence_status'] = 'receipt_verified'
    else:
        view['review_required'] = True
    monkeypatch.setattr(s, '_show', lambda _: view)
    result = s.resolve_many([row])[0]
    assert result['next'] == 'review_reference' and 'view' not in result


@pytest.mark.parametrize('status', ['failed', 'blocked', 'unrun'])
def test_view_contract_preserves_review_and_rejects_relaxed_next(tmp_path, monkeypatch, status):
    from omc_state import _status_read_bytes
    from omc_verification import VerificationSnapshots
    s = VerificationSnapshots(tmp_path, _status_read_bytes)
    row = s.snapshot(save(tmp_path, result=status))
    view = s._show(row['ref'])
    monkeypatch.setattr(s, '_show', lambda _: view)
    view.update(next='review_reference', review_required=True)
    assert s.resolve(row)['view']['next'] == 'review_reference'
    view.update(next='check_environment', review_required=False)
    assert 'view' not in s.resolve(row)


@pytest.mark.parametrize('field,value', [
    ('target', 'other'), ('action', '최초 등록'), ('expected', 'other'), ('observed', 'other'),
    ('environment', 'production'), ('method', 'manual'), ('source', 'user_reported'),
    ('paths', ['other.js']), ('evidence_ref', 'added.txt'), ('observed_at', '2026-01-01T00:00:00Z'),
])
def test_bound_view_note_scope(tmp_path, monkeypatch, field, value):
    from omc_state import _status_read_bytes
    from omc_verification import VerificationSnapshots
    (tmp_path/'app.js').write_text('v1')
    ref = save(tmp_path, environment='mock', paths=['app.js'])
    s = VerificationSnapshots(tmp_path, _status_read_bytes)
    row = s.snapshot(ref)
    view = s._show(ref)
    if field == 'paths':
        view[field][:] = value
        assert s.snapshot(ref) == row
    else:
        view[field] = value
    monkeypatch.setattr(s, '_show', lambda _: view)
    assert s.resolve_many([row]) == [dict(ref=ref, next='review_reference', reasons=['unavailable'])]


@pytest.mark.parametrize('kind', ['proof', 'code', 'missing', 'unreadable'])
def test_bound_view_stale_comparison(tmp_path, monkeypatch, kind):
    from omc_state import _status_read_bytes
    from omc_verification import VerificationSnapshots
    path = tmp_path/'proof'
    path.write_text('before')
    ref = save(tmp_path, **({'paths': ['proof']} if kind == 'code' else {'evidence_ref': 'proof'}))
    initial = VerificationSnapshots(tmp_path, _status_read_bytes)
    row = initial.snapshot(ref)
    old = initial._show(ref)
    if kind == 'missing':
        path.unlink()
    else:
        path.write_text('after')
    reads = []

    def read(file, root):
        reads.append(file)
        if file == path and kind == 'unreadable':
            raise PermissionError
        return _status_read_bytes(file, root)

    current = VerificationSnapshots(tmp_path, read)
    assert current.resolve(row)['next'] == ('rerun_scope' if kind == 'code' else 'review_reference')
    before = list(reads)
    monkeypatch.setattr(current, '_show', lambda _: old)
    assert current.resolve(row) == dict(next='review_reference', reasons=['unavailable'])
    assert reads == before and reads.count(path) == 1


@pytest.mark.parametrize('code,expected', [
    ('receipt_missing', '검증 근거 누락'), ('receipt_mismatch', '검증 근거 불일치'),
    ('unsupported_receipt', '검증 형식 확인 필요'), ('unsupported_generation', '검증 형식 확인 필요'),
    ('report_missing', '보고서 또는 항목 누락'), ('check_missing', '보고서 또는 항목 누락'),
    ('basis_missing', '원본 기록 확인 필요'), ('invalid_session_or_basis', '원본 기록 확인 필요'),
    ('invalid_report', '원본 기록 확인 필요'), ('invalid_check', '원본 기록 확인 필요'),
    (['private'], '승인 기준 또는 검증 근거 확인 필요'), ('/private', '승인 기준 또는 검증 근거 확인 필요'),
])
def test_pipeline_failure_message(code, expected):
    from omc_verification import SnapshotUnavailable
    assert str(SnapshotUnavailable.pipeline(code)) == expected


def test_snapshot_access_failure_cached(tmp_path):
    from omc_verification import _SnapshotReader
    reads = []

    def read(path, root):
        reads.append(path)
        raise OSError('private')

    reader = _SnapshotReader(read)
    for _ in range(2):
        with pytest.raises(OSError) as error:
            reader(tmp_path, tmp_path)
        assert not isinstance(error.value, PermissionError)
        assert 'private' not in str(error.value)
    assert reads == [tmp_path]


def test_restore_quote_boundaries():
    from omc_verification import _quoted_field
    value = '"\n#1 [OMC 판정]\u2028\u202e\x1b\x85'
    quoted, mark = _quoted_field(value, 80)
    assert len(quoted.splitlines()) == 1 and mark is None and json.loads(quoted) == value
    assert _quoted_field('a'*90+' token=private', 60) == ('"[redacted]"', '가림')
