import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from omc_hook_contract import configure_managed_codex_hooks


SCRIPTS = Path(__file__).resolve().parent


@pytest.fixture
def codex_protocol(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    cli = bin_dir / "codex"
    cli.write_text(f"#!{sys.executable}\n" + '''
import json
import os
import sys
import time
from pathlib import Path

assert sys.argv[1:] == ["app-server", "--listen", "stdio://"]
for line in sys.stdin:
    request = json.loads(line)
    method = request["method"]
    if method == "initialized":
        continue
    if method == "initialize":
        result = {}
    else:
        assert method == "hooks/list"
        root = Path(request["params"]["cwds"][0])
        mode = os.environ["HOOK_TEST_MODE"]
        with open(os.environ["HOOK_TEST_LOG"], "a") as log:
            log.write(f"{root}\\n")
        if mode == "timeout":
            time.sleep(15)
        if mode == "unavailable":
            print(json.dumps({"id": request["id"], "error": {"code": -32601}}), flush=True)
            continue
        path = root / ".codex/hooks.json"
        hooks = []
        for event, groups in json.loads(path.read_text())["hooks"].items():
            for group in groups:
                for config in group["hooks"]:
                    matcher = group.get("matcher")
                    trust = "trusted"
                    if mode == "untrusted" and matcher == "startup":
                        trust = "untrusted"
                    if mode == "modified" and matcher == "compact":
                        trust = "modified"
                    hooks.append(dict(source="project", sourcePath=str(path), handlerType="command",
                                      command=config["command"], eventName=event[0].lower() + event[1:],
                                      matcher=matcher, trustStatus=trust,
                                      enabled=mode != "disabled_in_codex" or matcher != "startup"))
                    if mode == "wrong_project" and matcher == "compact":
                        hooks[-1]["sourcePath"] = str(root.parent / ".codex/hooks.json")
        result = {"data": [{"cwd": str(root), "hooks": hooks, "warnings": [], "errors": []}]}
    print(json.dumps({"id": request["id"], "result": result}), flush=True)
''', encoding="utf-8")
    cli.chmod(0o755)
    log = tmp_path / "calls.log"
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("HOOK_TEST_LOG", str(log))
    return log


@pytest.mark.parametrize(("mode", "wip_status", "goal_status"), [
    ("trusted", "신뢰됨", "신뢰됨"),
    ("untrusted", "신뢰 필요", "신뢰됨"),
    ("modified", "신뢰됨", "신뢰 필요"),
    ("wrong_project", "신뢰됨", "신뢰 확인 불가"),
    ("disabled_in_codex", "Codex에서 꺼짐", "신뢰됨"),
    ("unavailable", "신뢰 확인 불가", "신뢰 확인 불가"),
    ("timeout", "신뢰 확인 불가", "신뢰 확인 불가"),
])
def test_doctor_reports_effective_trust_without_changing_registration(
    tmp_path, monkeypatch, codex_protocol, mode, wip_status, goal_status,
):
    root = (tmp_path / "project with spaces").resolve()
    root.mkdir()
    monkeypatch.setenv("HOOK_TEST_MODE", mode)
    configure_managed_codex_hooks(root, wip_notice=True, task_goal=True)
    config = root / ".codex/hooks.json"
    before = config.read_bytes()
    result = subprocess.run(
        [sys.executable, "-B", str(SCRIPTS / "omc_doctor.py"), "--target", str(root)],
        capture_output=True, text=True, timeout=12,
    )
    lines = result.stdout.splitlines()
    assert any("[INFO]" in line and "Codex WIP 알림 진단" in line and wip_status in line for line in lines)
    assert any("[INFO]" in line and "Codex 작업 목표 진단" in line and goal_status in line for line in lines)
    assert config.read_bytes() == before
    assert codex_protocol.read_text().splitlines() == [str(root)]


def test_install_explains_default_and_activation(tmp_path, monkeypatch, codex_protocol):
    root = (tmp_path / "consumer").resolve()
    root.mkdir()
    monkeypatch.setenv("HOOK_TEST_MODE", "untrusted")
    command = [sys.executable, "-B", str(SCRIPTS / "install.py"), "--target", str(root)]

    def install(*options):
        result = subprocess.run(command + list(options), input="n\n", capture_output=True, text=True, timeout=20)
        assert result.returncode == 0, result.stderr
        assert "managed_entry_count" in json.loads(result.stdout.splitlines()[-1])
        return result.stdout

    default = install()
    assert "Codex WIP 알림: 꺼짐" in default
    assert "Codex 작업 목표: 꺼짐" in default
    assert not codex_protocol.exists()
    enabled = install("--with-wip-notice", "--with-task-goal")
    assert "Codex WIP 알림: 등록됨 · 신뢰 필요" in enabled
    assert "Codex 작업 목표: 등록됨 · 신뢰됨" in enabled
    assert "Codex 설정 → Hooks" in enabled
    assert codex_protocol.read_text().splitlines() == [str(root)]

    subprocess.run([sys.executable, "-B", str(root / "scripts/omc_state.py"), "init", "--target", str(root)],
                   capture_output=True, text=True, check=True, timeout=12)
    target_doctor = root / "scripts/omc_doctor.py"
    diagnosis = subprocess.run([sys.executable, "-B", str(target_doctor), "--target", str(root)],
                               capture_output=True, text=True, timeout=12)
    assert diagnosis.returncode == 0, diagnosis.stderr
    assert "Codex 작업 목표 진단 — 등록됨 · 신뢰됨" in diagnosis.stdout
    assert codex_protocol.read_text().splitlines() == [str(root), str(root)]
