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
