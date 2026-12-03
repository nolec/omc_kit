import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("omc_wip_notice.py")


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "WIP Test")
    git(tmp_path, "config", "user.email", "test@example.invalid")
    git(tmp_path, "commit", "--allow-empty", "-qm", "saved")
    return tmp_path


def run_notice(root, cwd=None, env=None):
    return subprocess.run(
        [sys.executable, "-B", "-c",
         "import omc_wip_notice, pathlib; raise SystemExit(omc_wip_notice.main(pathlib.Path(__import__('sys').argv[1])))",
         str(root)],
        cwd=SCRIPT.parent,
        env=env,
        input=json.dumps({"cwd": str(cwd or root), "hook_event_name": "SessionStart", "source": "startup"}),
        capture_output=True, text=True, timeout=12,
    )


def wip_path(root):
    path = root / ".omc/wip/latest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


@pytest.mark.parametrize(("relation", "message"), [
    ("same", "같은 지점"),
    ("ahead", "현재 이력이 앞섬"),
    ("diverged", "현재 이력에 없음"),
    ("unknown", "확인 불가"),
])
def test_notice_relations(repo, relation, message):
    saved = git(repo, "rev-parse", "HEAD")
    if relation in ("ahead", "diverged"):
        git(repo, "commit", "--allow-empty", "-qm", "next")
    if relation == "diverged":
        saved = git(repo, "rev-parse", "HEAD")
        git(repo, "checkout", "--detach", "-q", "HEAD^")
    if relation == "unknown":
        saved = "000000000"
    wip_path(repo).write_text(json.dumps({"saved_at": "2026-11-25", "commit": saved}))
    subdir = repo / "subdir"
    subdir.mkdir()
    result = run_notice(repo, subdir)
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)["hookSpecificOutput"]
    assert output["hookEventName"] == "SessionStart"
    assert message in output["additionalContext"]
    assert message in json.loads(result.stdout)["systemMessage"]
    assert "\n" not in output["additionalContext"]


@pytest.mark.parametrize("contents", [None, "{broken", "[]", " " * 65537, '{"saved_at":"today"}', "link"])
def test_invalid_wip_is_silent(repo, contents):
    path = wip_path(repo)
    if contents == "link":
        real = repo / "real.json"
        real.write_text(json.dumps({"saved_at": "today", "commit": "0123"}))
        path.symlink_to(real)
    elif contents is not None:
        path.write_text(contents)
    result = run_notice(repo)
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


def test_notice_stays_local_and_read_only(repo):
    tracked = repo / "tracked"
    tracked.write_text("staged")
    git(repo, "add", "tracked")
    tracked.write_text("working")
    ledger = repo / "progress.md"
    ledger.write_text("Task 1")
    other = repo.parent / "linked"
    git(repo, "worktree", "add", "-q", "--detach", str(other))
    path = wip_path(repo)
    path.write_text(json.dumps({"saved_at": "today", "commit": git(repo, "rev-parse", "HEAD"),
                                "remaining": "DO NOT INCLUDE THIS MEMO"}))
    files = [path, ledger, tracked, repo / ".git/index"]
    before = {p: p.read_bytes() for p in files}
    status = git(repo, "--no-optional-locks", "status", "--porcelain")
    env = {**os.environ, "OMC_PROJECT_ROOT": str(other), "OMC_WIP_PATH": str(other / "test.json")}
    result = run_notice(repo, env=env)
    assert result.returncode == 0, result.stderr
    assert "같은 지점" in json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "DO NOT INCLUDE" not in result.stdout
    assert run_notice(repo, other).stdout == ""
    assert {p: p.read_bytes() for p in files} == before
    assert git(repo, "--no-optional-locks", "status", "--porcelain") == status


@pytest.mark.parametrize(("advance", "message"), [
    (False, "같은 지점"),
    (True, "현재 이력이 앞섬"),
])
def test_notice_ignores_command_scoped_git_config(repo, advance, message):
    saved = git(repo, "rev-parse", "HEAD")
    if advance:
        git(repo, "commit", "--allow-empty", "-qm", "next")
    wip_path(repo).write_text(json.dumps({"saved_at": "today", "commit": saved}))
    env = {
        **os.environ,
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "core.worktree",
        "GIT_CONFIG_VALUE_0": str(repo.parent / "external-worktree"),
        "GIT_CONFIG_PARAMETERS": "invalid command-scoped parameters",
    }
    result = run_notice(repo, env=env)
    assert result.returncode == 0, result.stderr
    assert message in json.loads(result.stdout)["systemMessage"]


@pytest.mark.parametrize("variable", ["GIT_DIR", "GIT_WORK_TREE", "GIT_OBJECT_DIRECTORY"])
def test_notice_does_not_trust_git_identity_overrides(repo, variable):
    saved = git(repo, "rev-parse", "HEAD")
    wip_path(repo).write_text(json.dumps({"saved_at": "today", "commit": saved}))
    env = {**os.environ, "GIT_CONFIG_COUNT": "0", variable: str(repo.parent / "external")}
    result = run_notice(repo, env=env)
    assert result.returncode == 0, result.stderr
    assert "확인 불가" in json.loads(result.stdout)["systemMessage"]


@pytest.mark.parametrize(("case", "description"), [
    ("disabled", "프로젝트 훅 미등록"),
    ("missing", "최신 WIP 없음"),
    ("damaged", "최신 WIP 손상 또는 읽기 불가"),
    ("symlink", "최신 WIP 손상 또는 읽기 불가"),
    ("wrong_worktree", "Git 작업 트리 루트 확인 불가"),
    ("missing_script", "알림에 필요한 파일 없음"),
    ("ready", "새 세션 알림 생성 조건 충족"),
])
def test_doctor_explains_wip_notice_without_writes(repo, case, description):
    from omc_hook_contract import configure_wip_notice_hooks

    target = repo
    if case == "wrong_worktree":
        target = repo / "not-a-worktree-root"
        target.mkdir()
    configure_wip_notice_hooks(target, enabled=case != "disabled")
    scripts = target / "scripts"
    scripts.mkdir()
    if case != "missing_script":
        for name in ("omc_wip_notice.py", "omc_context_save.py"):
            shutil.copyfile(SCRIPT.with_name(name), scripts / name)
    if case not in ("missing", "missing_script"):
        path = wip_path(target)
        payload = json.dumps({
            "saved_at": "2026-12-03",
            "commit": git(repo, "rev-parse", "HEAD"),
            "remaining": "PRIVATE WIP BODY",
        })
        if case == "damaged":
            path.write_text("{broken")
        elif case == "symlink":
            real = target / "other.json"
            real.write_text(payload)
            path.symlink_to(real)
        else:
            path.write_text(payload)

    def snapshot():
        return {
            path: (path.lstat().st_mtime_ns,
                   os.readlink(path) if path.is_symlink() else path.read_bytes())
            for path in repo.rglob("*") if path.is_symlink() or path.is_file()
        }

    before = snapshot()
    result = subprocess.run(
        [sys.executable, "-B", str(SCRIPT.with_name("omc_doctor.py")), "--target", str(target)],
        capture_output=True, text=True, timeout=15,
    )
    assert result.stderr == ""
    diagnosis = next((line for line in result.stdout.splitlines() if "Codex WIP 알림 진단" in line), "")
    assert "[INFO]" in diagnosis and description in diagnosis
    if case != "disabled":
        assert "프로젝트 훅 등록됨" in diagnosis
    assert "Codex App 전달 미확인" in diagnosis
    assert "PRIVATE WIP BODY" not in result.stdout
    assert snapshot() == before


def test_installed_doctor_does_not_write_bytecode(installed_omc_target):
    root = installed_omc_target
    scripts = root / "scripts"
    env = {key: value for key, value in os.environ.items() if key != "PYTHONDONTWRITEBYTECODE"}
    before = set(scripts.rglob("*.pyc"))
    result = subprocess.run(
        [sys.executable, str(scripts / "omc_doctor.py"), "--target", str(root)],
        cwd=root, env=env, capture_output=True, text=True, timeout=15,
    )
    assert "Codex WIP 알림 진단" in result.stdout
    assert set(scripts.rglob("*.pyc")) == before
