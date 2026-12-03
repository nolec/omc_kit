from __future__ import annotations

import hashlib
import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import omc_version
import omc_state
import omc_doctor
import omc_install_audit
import omc
import omc_skill_effectiveness_cohort as cohort
import install
from omc_source_hash import source_sha256


def test_source_kit_release_version_is_0_7_2() -> None:
    assert (Path(__file__).resolve().parents[1] / "VERSION").read_text(
        encoding="utf-8"
    ).strip() == "0.7.2"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _readiness_command(target: Path) -> str:
    script = shlex.quote(str((target / "scripts" / "omc.py").resolve()))
    resolved_target = shlex.quote(str(target.resolve()))
    return f"python3 {script} version --target {resolved_target}"


def _source_kit(root: Path, version: str = "0.1.0") -> Path:
    source = root / "kit"
    (source / "templates").mkdir(parents=True)
    (source / "scripts").mkdir()
    (source / "prompts").mkdir()
    (source / "VERSION").write_text(version + "\n", encoding="utf-8")
    (source / "scripts" / "install.py").write_text("# installer\n", encoding="utf-8")
    (source / "prompts" / "team.json").write_text("{}\n", encoding="utf-8")
    return source


def _installed_target(root: Path, source: Path, version: str = "0.1.0") -> Path:
    target = root / "project"
    managed = target / "scripts" / "omc.py"
    managed.parent.mkdir(parents=True)
    managed.write_text("# installed\n", encoding="utf-8")
    metadata = target / ".omc"
    metadata.mkdir()
    source_hash = source_sha256(source)
    (metadata / "install-source.json").write_text(
        json.dumps(
            {
                "source_kind": "external",
                "source_path": str(source),
                "source_sha256": source_hash,
            }
        ),
        encoding="utf-8",
    )
    (metadata / "install-receipt.json").write_text(
        json.dumps(
            {
                "schema_version": 2,
                "omc_version": version,
                "source_sha256": source_hash,
                "source_revision": None,
                "target": str(target.resolve()),
                "installed_at": "2026-08-21T00:00:00+00:00",
                "updated_at": "2026-08-21T00:00:00+00:00",
                "entries": {
                    "scripts/omc.py": {
                        "policy": "managed_exact",
                        "status": "updated",
                        "target_sha256": _sha256(managed),
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    return target


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("0.1.0", (0, 1, 0)), ("12.34.56\n", (12, 34, 56))],
)
def test_parse_version_accepts_stable_semver(raw: str, expected: tuple[int, int, int]):
    assert omc_version.parse_version(raw) == expected


@pytest.mark.parametrize("raw", ["", "1", "1.2", "v1.2.3", "1.2.3-alpha", "1.02.3"])
def test_parse_version_rejects_unsupported_versions(raw: str):
    with pytest.raises(omc_version.VersionContractError):
        omc_version.parse_version(raw)


def test_source_revision_is_optional_when_git_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    def unavailable(*args: object, **kwargs: object) -> None:
        raise OSError("git unavailable")

    monkeypatch.setattr(omc_version.subprocess, "run", unavailable)

    assert omc_version.source_revision(tmp_path) is None


def test_version_readiness_separates_release_source_and_integrity(tmp_path: Path):
    source = _source_kit(tmp_path)
    target = _installed_target(tmp_path, source)

    report = omc_version.version_readiness(
        target,
        source_path=str(source),
        install_integrity_status="ok",
    )

    assert report == {
        "installed_version": "0.1.0",
        "source_version": "0.1.0",
        "receipt_status": "current",
        "release_status": "up_to_date",
        "source_status": "unchanged",
        "install_integrity": "clean",
        "overall_status": "up_to_date",
    }


def test_version_readiness_reports_upgrade_and_source_modification(tmp_path: Path):
    source = _source_kit(tmp_path, "0.2.0")
    target = _installed_target(tmp_path, source, "0.1.0")
    receipt_path = target / ".omc" / "install-receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["source_sha256"] = "old-source"
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")

    report = omc_version.version_readiness(
        target,
        source_path=str(source),
        install_integrity_status="ok",
    )

    assert report["release_status"] == "upgrade_available"
    assert report["source_status"] == "modified"
    assert report["overall_status"] == "upgrade_available"


def test_version_readiness_keeps_source_unavailable_nonfatal(tmp_path: Path):
    source = _source_kit(tmp_path)
    target = _installed_target(tmp_path, source)

    report = omc_version.version_readiness(
        target,
        source_path=str(tmp_path / "missing"),
        install_integrity_status="ok",
    )

    assert report["installed_version"] == "0.1.0"
    assert report["source_version"] is None
    assert report["release_status"] == "source_unavailable"
    assert report["source_status"] == "unavailable"
    assert report["overall_status"] == "source_unavailable"


def test_version_readiness_accepts_v1_as_legacy_notice(tmp_path: Path):
    source = _source_kit(tmp_path)
    target = _installed_target(tmp_path, source)
    receipt_path = target / ".omc" / "install-receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt.pop("omc_version")
    receipt["schema_version"] = 1
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")

    report = omc_version.version_readiness(
        target,
        source_path=str(source),
        install_integrity_status="ok",
    )

    assert report["receipt_status"] == "legacy"
    assert report["release_status"] == "legacy_receipt"
    assert report["overall_status"] == "legacy_receipt"


def test_omc_version_json_surface(tmp_path: Path):
    source = _source_kit(tmp_path)
    target = _installed_target(tmp_path, source)

    proc = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).parent / "omc.py"),
            "version",
            "--target",
            str(target),
            "--json",
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert proc.returncode == 0, proc.stdout + proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["installed_version"] == "0.1.0"
    assert payload["overall_status"] == "up_to_date"


def test_omc_version_reports_source_workspace_without_install_drift(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    source = _source_kit(tmp_path)
    metadata = source / ".omc"
    metadata.mkdir()
    (metadata / "install-source.json").write_text(
        json.dumps(
            {
                "source_kind": "external",
                "source_path": str(source),
                "source_sha256": "stale-source-hash",
            }
        ),
        encoding="utf-8",
    )
    (metadata / "install-receipt.json").write_text(
        json.dumps(
            {
                "schema_version": 3,
                "omc_version": "0.1.0",
                "source_sha256": "stale-source-hash",
                "target": str(source.resolve()),
                "entries": {
                    "scripts/install.py": {
                        "policy": "managed_exact",
                        "status": "updated",
                        "ownership": "exclusive_managed",
                        "target_sha256": "stale-file-hash",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(omc, "_kit_root", lambda: source)
    monkeypatch.setattr(
        sys,
        "argv",
        ["omc.py", "version", "--target", str(source), "--json"],
    )

    assert omc.main() == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["workspace_kind"] == "source"
    assert payload["installed_version"] is None
    assert payload["source_version"] == "0.1.0"
    assert payload["overall_status"] == "development_source"


def test_doctor_is_authoritative_and_state_defers_readiness_check(tmp_path: Path):
    source = _source_kit(tmp_path)
    target = _installed_target(tmp_path, source)
    (source / "VERSION").write_text("0.2.0\n", encoding="utf-8")

    expected = omc_version.version_readiness(
        target,
        source_path=str(source),
        install_integrity_status="ok",
    )["overall_status"]
    doctor = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).parent / "omc_doctor.py"),
            "--target",
            str(target),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    state_output = omc_state.status(target)

    assert expected == "upgrade_available"
    assert f"OMC readiness: {expected}" in doctor.stdout
    assert "- readiness: unverified" in state_output
    assert f"- readiness_command: {_readiness_command(target)}" in state_output


def test_state_status_readiness_command_quotes_target_path(tmp_path: Path):
    target = tmp_path / "consumer project"
    target.mkdir()

    output = omc_state.status(target)

    assert f"- readiness_command: {_readiness_command(target)}" in output


def test_state_status_surfaces_raw_free_cohort_enrollment_without_raw_work(tmp_path: Path):
    target = tmp_path / "consumer"
    target.mkdir()
    cohort.enable_from_setup(target)

    output = omc_state.status(target)

    assert "- skill_cohort: ENABLED (setup), eligible_candidates: 0" in output
    assert str(target) not in next(
        line for line in output.splitlines() if line.startswith("- skill_cohort:")
    )


def test_state_status_readiness_command_runs_outside_target(tmp_path: Path):
    target = _installed_target(tmp_path, _source_kit(tmp_path))
    foreign_cwd = tmp_path / "foreign cwd"
    foreign_cwd.mkdir()
    output = omc_state.status(target)
    command = next(
        line.removeprefix("- readiness_command: ")
        for line in output.splitlines()
        if line.startswith("- readiness_command: ")
    )

    proc = subprocess.run(
        shlex.split(command),
        cwd=foreign_cwd,
        check=False,
        capture_output=True,
        text=True,
    )

    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_state_status_fast_path_does_not_run_install_audit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    target = _installed_target(tmp_path, _source_kit(tmp_path))

    def fail_if_called(project_root: Path) -> dict[str, object]:
        raise AssertionError(f"unexpected full install audit for {project_root}")

    monkeypatch.setattr(omc_install_audit, "audit_target", fail_if_called)

    output = omc_state.status(target)

    assert "- readiness: unverified" in output


def test_doctor_does_not_report_healthy_when_readiness_is_drifted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    monkeypatch.setattr(omc_doctor, "_build_checks", lambda root: [])
    monkeypatch.setattr(omc_doctor, "_run_status", lambda root: (True, ""))
    monkeypatch.setattr(
        omc_doctor,
        "_installation_readiness",
        lambda root: {
            "overall_status": "install_drifted",
            "release_status": "up_to_date",
            "source_status": "modified",
            "install_integrity": "drifted",
        },
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["omc_doctor.py", "--target", str(tmp_path)],
    )

    assert omc_doctor.main() == 0
    output = capsys.readouterr().out
    assert "OMC readiness: install_drifted" in output
    assert "OMC 설치 상태 이상 없음" not in output


def test_doctor_accepts_development_source_readiness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    monkeypatch.setattr(omc_doctor, "_build_checks", lambda root: [])
    monkeypatch.setattr(omc_doctor, "_run_status", lambda root: (True, ""))
    monkeypatch.setattr(
        omc_doctor,
        "_installation_readiness",
        lambda root: {
            "overall_status": "development_source",
            "release_status": "development_source",
            "source_status": "workspace",
            "install_integrity": "not_applicable",
        },
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["omc_doctor.py", "--target", str(tmp_path)],
    )

    assert omc_doctor.main() == 0
    output = capsys.readouterr().out
    assert "OMC readiness: development_source" in output
    assert "OMC 설치 상태 이상 없음" in output


def test_install_receipt_v3_preserves_original_install_time(tmp_path: Path):
    source = _source_kit(tmp_path)
    target = tmp_path / "project"
    receipt_path = target / ".omc" / "install-receipt.json"
    receipt_path.parent.mkdir(parents=True)
    receipt_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "created_at": "2026-08-01T00:00:00+00:00",
                "source_sha256": "old",
                "target": str(target.resolve()),
                "entries": {"scripts/omc.py": {"status": "updated"}},
            }
        ),
        encoding="utf-8",
    )

    receipt = install._write_install_receipt(
        target,
        source_identity=omc_version.capture_source_identity(source),
        entries={"scripts/omc.py": {"status": "updated"}},
    )

    assert receipt["schema_version"] == 3
    assert receipt["omc_version"] == "0.1.0"
    assert receipt["installed_at"] == "2026-08-01T00:00:00+00:00"
    assert receipt["updated_at"] != receipt["installed_at"]
    assert "created_at" not in receipt


def test_install_metadata_and_receipt_share_one_source_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    source = _source_kit(tmp_path)
    target = tmp_path / "project"
    identity = omc_version.SourceIdentity(
        version="0.1.0",
        sha256="frozen-source-hash",
        revision="a" * 40,
    )

    def unexpected_read(*args: object, **kwargs: object) -> None:
        raise AssertionError("source identity must not be read again")

    monkeypatch.setattr(install, "capture_source_identity", unexpected_read)
    monkeypatch.setattr(install, "_source_sha256", unexpected_read)

    install._write_install_source_metadata(
        target,
        source,
        source_identity=identity,
    )
    receipt = install._write_install_receipt(
        target,
        source_identity=identity,
        entries={},
    )
    metadata = json.loads(
        (target / ".omc" / "install-source.json").read_text(encoding="utf-8")
    )

    assert metadata["omc_version"] == receipt["omc_version"] == identity.version
    assert metadata["source_sha256"] == receipt["source_sha256"] == identity.sha256
    assert metadata["source_revision"] == receipt["source_revision"] == identity.revision


def test_auto_update_upgrades_matching_v1_receipt(tmp_path: Path):
    source = _source_kit(tmp_path)
    target = _installed_target(tmp_path, source)
    receipt_path = target / ".omc" / "install-receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["schema_version"] = 1
    receipt.pop("omc_version")
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")

    update = install._classify_auto_update(source, target)

    assert update["status"] == "update_available"


def test_source_version_file_is_not_a_managed_target_path(tmp_path: Path):
    source = _source_kit(tmp_path)
    target = tmp_path / "project"

    manifest = install._build_install_manifest(source, target)

    assert "VERSION" not in manifest


def test_root_help_prioritizes_user_workflows_and_hides_research_commands():
    result = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("omc.py")), "--help"],
        check=False,
        capture_output=True,
        text=True,
        timeout=2,
    )

    assert result.returncode == 0, result.stderr
    assert "Core workflows" in result.stdout
    assert "$omc-task" in result.stdout
    core, optional = result.stdout.split("Optional deployment validation:", 1)
    assert "$omc-ship" not in core
    assert "$omc-ship" in optional and "--with-omc-ship" in optional
    assert "orchestrate / autopilot / team" in result.stdout
    assert "Research commands are hidden" in result.stdout
    for hidden_command in (
        "execute-sequence",
        "execute-n-child",
        "n-child-acceptance",
        "product-value-preregistration",
        "product-value-evidence",
        "product-value-acceptance",
        "product-value-freeze",
    ):
        assert hidden_command not in result.stdout
    assert "version" in result.stdout
    assert "usage: omc.py prompt" not in result.stdout


def test_command_surface_registry_covers_every_direct_command_once():
    surfaces = omc.command_surfaces()
    direct_commands = set().union(*surfaces.values())

    assert set(surfaces) == {"core", "advanced", "research"}
    assert len(direct_commands) == sum(len(commands) for commands in surfaces.values())
    assert direct_commands == omc.direct_commands()
    assert {"setup", "quickstart", "run", "peer-review"} <= surfaces["core"]
    assert {"orchestrate", "autopilot", "team"} <= surfaces["advanced"]
    assert {"execute-n-child", "product-value-acceptance"} <= surfaces["research"]


def test_core_commands_are_not_misrouted_to_prompt_mode():
    quickstart = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("omc.py")), "quickstart"],
        check=False,
        capture_output=True,
        text=True,
        timeout=2,
    )
    run = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("omc.py")), "run"],
        check=False,
        capture_output=True,
        text=True,
        timeout=2,
    )

    assert quickstart.returncode == 0, quickstart.stderr
    assert "# OMC Quickstart KR" in quickstart.stdout
    assert "usage: omc.py prompt" not in run.stderr
    assert "usage: omc.py run" in run.stderr


def test_hidden_research_command_remains_directly_callable():
    result = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).with_name("omc.py")),
            "product-value-acceptance",
            "--help",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=2,
    )

    assert result.returncode == 0, result.stderr
    assert "usage: omc.py product-value-acceptance" in result.stdout


def test_readme_separates_agent_skill_workflow_from_research_cli():
    readme = Path(__file__).resolve().parents[1] / "README.md"
    text = readme.read_text(encoding="utf-8")

    default = text.split("## 일반 사용 경로", 1)[1].split("## 현재 지원 범위", 1)[0]
    omc = text.split("### OMC 단독 운영 예시", 1)[1].split("### 상태와 오케스트레이션 미리보기", 1)[0]
    assert "Superpowers" in default and "`$omc-ship`" not in default
    assert "$omc-task 계획에 따라 구현" in omc
    assert "`--with-omc-ship`" in omc and "`$omc-ship`" in omc
    assert "내부 research 명령" in text
    assert "관찰 표본에 포함하지 않습니다" in text


def test_release_contract_names_current_source_version():
    root=Path(__file__).resolve().parents[1]
    version=(root/'VERSION').read_text().strip()
    assert version=='0.7.2'
    assert (root/'docs/releases'/f'{version}.md').is_file()
    p=subprocess.run([sys.executable,str(root/'scripts/omc.py'),'version','--target',str(root),'--json'],capture_output=True,text=True,timeout=10)
    assert p.returncode==0,p.stderr
    assert json.loads(p.stdout)['source_version']==version
    assert omc_version.capture_source_identity(root).version==version
