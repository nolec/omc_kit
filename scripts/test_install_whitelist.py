#!/usr/bin/env python3
"""
test_install_whitelist.py — install.py 화이트리스트 전환 검증

- T1: test_*.py / conftest.py 가 타겟에 배포되지 않음
- T2: 기대 배포 파일 전수 존재 확인 (회귀 방지)
- T3: omc_kit 기본 제외 파일(auto_prompt.py, autopilot.py)이 배포되지 않음
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPTS_DIR = Path(__file__).resolve().parent
_INSTALL_PY = _SCRIPTS_DIR / "install.py"

_EXPECTED_SCRIPTS = {
    "install.py",
    "omc.py",
    "compose_prompt.py",
    "omc_context.py",
    "omc_context_save.py",
    "omc_doctor.py",
    "omc_domain.py",
    "omc_guard.py",
    "omc_hooks.py",
    "omc_hub_push.py",
    "omc_lesson.py",
    "omc_pipeline_guard.py",
    "omc_quality_gate.py",
    "omc_role_suggest.py",
    "omc_run.py",
    "omc_setup_gitignore.py",
    "omc_skill_check.py",
    "omc_state.py",
    "omc_sync_ssot.py",
    "omc_tdd_check.py",
    "omc_utils.py",
    "omc_version.py",
}

_RESEARCH_EXECUTION = {"omc_sequence.py", "omc_n_child_scheduler.py", "omc_n_child_acceptance.py"}

_AUTOMATION = {
    "omc_executor_shadow.py", "omc_scope.py",
    "omc_autopilot.py", "omc_autopilot_safe.py", "omc_autopilot_workspace.py",
    "omc_autopilot_workflow.py", "omc_mission.py", "omc_codex_output_readability.py",
    "omc_orchestrator.py",
}

_DEFAULT_EXCLUDED_SCRIPTS = {
    "omc_peer_review.py",
    "omc_exec.py",
    "omc_cost.py",
    "omc_chat.py",
    "auto_prompt.py",
    "autopilot.py",
    "safe_trash.py",
    "export_repo.py",
    "conftest.py",
}


@pytest.fixture()
def installed_target(tmp_path: Path) -> Path:
    """빈 임시 디렉토리에 install.py를 실행한다."""
    (tmp_path / "scripts").mkdir()
    result = subprocess.run(
        [sys.executable, str(_INSTALL_PY), "--target", str(tmp_path)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"install 실패:\n{result.stderr}"
    return tmp_path


def _scripts(target: Path) -> set[str]:
    return {p.name for p in (target / "scripts").glob("*.py")}


def test_install_does_not_copy_test_files(installed_target: Path) -> None:
    copied = _scripts(installed_target)
    leaked = {f for f in copied if f.startswith("test_")}
    assert not leaked, f"타겟에 test_*.py가 배포됨: {leaked}"


def test_install_does_not_copy_conftest(installed_target: Path) -> None:
    assert "conftest.py" not in _scripts(installed_target), \
        "타겟에 conftest.py가 배포됨"


def test_install_copies_expected_scripts(installed_target: Path) -> None:
    copied = _scripts(installed_target)
    missing = _EXPECTED_SCRIPTS - copied
    assert not missing, f"기대 배포 파일이 누락됨: {missing}"


def test_install_excludes_non_default_files(installed_target: Path) -> None:
    copied = _scripts(installed_target)
    leaked = _DEFAULT_EXCLUDED_SCRIPTS & copied
    assert not leaked, f"기본 제외 파일이 타겟에 배포됨: {leaked}"


def test_install_copies_quality_gate_contract(installed_target: Path) -> None:
    assert (installed_target / "docs" / "omc_quality_gates.md").is_file()


def test_install_copies_version_contract_without_project_version_file(
    installed_target: Path,
) -> None:
    assert (installed_target / "scripts" / "omc_version.py").is_file()
    assert (installed_target / "docs" / "omc_versioning.md").is_file()
    assert not (installed_target / "VERSION").exists()


def test_default_omits_research_scripts_and_receipt_entries(installed_target: Path) -> None:
    from omc_source_hash import NON_DEFAULT_SCRIPTS

    assert len(NON_DEFAULT_SCRIPTS) == 61
    assert _AUTOMATION | _RESEARCH_EXECUTION <= NON_DEFAULT_SCRIPTS
    assert "omc_scope_check.py" in _scripts(installed_target)
    assert {
        "omc_product_value_acceptance.py",
        "omc_product_value_evidence_bundle.py",
        "omc_product_value_preregistration.py",
        "omc_product_value_v4_freeze.py",
    } <= NON_DEFAULT_SCRIPTS
    source = {p.name for p in _SCRIPTS_DIR.glob("omc*.py")} | {"auto_prompt.py"}
    assert NON_DEFAULT_SCRIPTS <= source
    assert (_SCRIPTS_DIR / "auto_prompt.py").is_file()
    assert _scripts(installed_target) & source == source - NON_DEFAULT_SCRIPTS
    receipt = json.loads((installed_target / ".omc/install-receipt.json").read_text())
    assert not {f"scripts/{name}" for name in NON_DEFAULT_SCRIPTS} & receipt["entries"].keys()


def test_research_task_commands_remain_available(tmp_path: Path) -> None:
    subprocess.run([sys.executable, str(_INSTALL_PY), "--target", str(tmp_path),
                    "--with-research-tasks"], check=True)
    assert {"omc_observed_collect_batch.py", "omc_skill_benchmark.py"} <= _scripts(tmp_path)
    assert "omc_health.py" not in _scripts(tmp_path)


@pytest.mark.parametrize("options", [[], ["--force"]])
def test_default_reinstall_preserves_prior_tools(installed_target: Path, options: list[str]) -> None:
    import hashlib
    from omc_source_hash import NON_DEFAULT_SCRIPTS

    receipt = installed_target / ".omc/install-receipt.json"
    data = json.loads(receipt.read_text())
    expected = {}
    for name in NON_DEFAULT_SCRIPTS:
        original = (_SCRIPTS_DIR / name).read_bytes()
        digest = hashlib.sha256(original).hexdigest()
        path = installed_target / "scripts" / name
        edited = name in {
            "omc_health.py", "omc_product_value_acceptance.py", "omc_mission.py",
            "omc_scope.py", "omc_sequence.py",
        }
        expected[path] = b"# local version\n" if edited else original
        path.write_bytes(expected[path])
        data["entries"][f"scripts/{name}"] = dict(
            data["entries"]["scripts/omc.py"], source_sha256=digest, target_sha256=digest
        )
    receipt.write_text(json.dumps(data))
    subprocess.run([sys.executable, str(_INSTALL_PY), "--target", str(installed_target),
                    *options], check=True, stdin=subprocess.DEVNULL)
    assert all(path.read_bytes() == content for path, content in expected.items())
    entries = json.loads(receipt.read_text())["entries"]
    assert all(entries[f"scripts/{name}"]["policy"] == "preserve" for name in NON_DEFAULT_SCRIPTS)


def test_missing_product_value_commands_direct_users_to_kit(installed_target: Path) -> None:
    for command, action in (
        ("product-value-preregistration", "validate"),
        ("product-value-evidence", "verify"),
        ("product-value-acceptance", "validate"),
        ("product-value-freeze", "validate"),
    ):
        result = subprocess.run(
            [sys.executable, "-B", "scripts/omc.py", command, action],
            cwd=installed_target, capture_output=True, text=True,
        )
        assert result.returncode == 2, result.stderr
        assert "omc_kit" in result.stderr and "Traceback" not in result.stderr


@pytest.mark.parametrize("setup", [False, True])
@pytest.mark.parametrize("flags", [
    ["--with-omc-autopilot"], ["--with-research-tasks"],
    ["--with-omc-autopilot", "--with-research-tasks"],
])
def test_automation_options_share_scripts_only(tmp_path, setup, flags):
    command = [str(_SCRIPTS_DIR / "omc.py"), "setup"] if setup else [str(_INSTALL_PY)]
    subprocess.run([sys.executable, *command, "--target", str(tmp_path), *flags], check=True)
    entries = json.loads((tmp_path / ".omc/install-receipt.json").read_text())["entries"]
    for name in _AUTOMATION:
        assert (tmp_path / "scripts" / name).read_bytes() == (_SCRIPTS_DIR / name).read_bytes()
        assert entries[f"scripts/{name}"]["policy"] == "managed_exact"
    research = "--with-research-tasks" in flags
    for name in _RESEARCH_EXECUTION:
        assert (tmp_path / "scripts" / name).exists() == research
        assert (f"scripts/{name}" in entries) == research
    assert (tmp_path / "scripts/omc_observed_collect_batch.py").exists() == research
    assert bool(list((tmp_path / ".omc/tasks").glob("*.json"))) == research
    assert (tmp_path / ".agents/skills/omc-autopilot/SKILL.md").exists() == ("--with-omc-autopilot" in flags)


@pytest.mark.parametrize("args", [
    ["execute-sequence", "--request-file", "missing.json"],
    ["execute-n-child", "--grant-file", "grant", "--prompts-file", "prompts",
     "--dag-ledger", "dag", "--child-ledger", "child", "--provider-adapter", "adapter"],
    ["n-child-acceptance", "validate"],
])
def test_missing_research_execution_guides_install(installed_target, args):
    result = subprocess.run(
        [sys.executable, "-B", "scripts/omc.py", *args],
        cwd=installed_target, capture_output=True, text=True,
    )
    assert result.returncode == 2
    assert "--with-research-tasks" in result.stderr and "Traceback" not in result.stderr


@pytest.mark.parametrize('name', ['auto_prompt.py', 'compose_prompt.py', 'omc_utils.py', 'omc_state.py'])
def test_workflow_detects_runtime_drift(tmp_path, name):
    from omc_source_hash import workflow_available, optional_conflicts
    subprocess.run([sys.executable, str(_INSTALL_PY), '--target', str(tmp_path),
                    '--with-omc-workflow'], check=True, capture_output=True)
    assert workflow_available(tmp_path)
    (tmp_path/'scripts'/name).write_text('# changed')
    receipt = json.loads((tmp_path/'.omc/install-receipt.json').read_text())
    assert not workflow_available(tmp_path)
    assert 'scripts/'+name in optional_conflicts(tmp_path, receipt)


@pytest.mark.parametrize('changed', [False, True])
def test_preserved_peer_requires_official_content(tmp_path, changed):
    from omc_source_hash import peer_review_available, workflow_available, optional_conflicts
    cmd = [sys.executable, str(_INSTALL_PY), '--target', str(tmp_path), '--with-omc-workflow']
    subprocess.run(cmd, check=True, capture_output=True)
    path = tmp_path/'.omc/install-receipt.json'
    data = json.loads(path.read_text())
    rel = 'scripts/omc_peer_review.py'
    if changed:
        (tmp_path/rel).write_text('# user-owned')
    original = (tmp_path/rel).read_bytes()
    data.pop('compat_scripts')
    data['entries'][rel].update(policy='preserve', ownership='preserved', status='preserved', source_sha256='')
    path.write_text(json.dumps(data))
    subprocess.run(cmd+['--force'], check=True, capture_output=True)
    receipt = json.loads(path.read_text())
    assert (tmp_path/rel).read_bytes() == original and receipt['entries'][rel]['policy']=='preserve'
    assert workflow_available(tmp_path)
    assert peer_review_available(tmp_path) == (not changed)
    assert (rel in optional_conflicts(tmp_path, receipt)) == changed
