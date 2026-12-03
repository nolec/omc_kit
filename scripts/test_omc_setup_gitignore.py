from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from install import _prune_stale_managed_outputs
from omc_setup_gitignore import (
    MigrationStateError,
    _git_exclude_path,
    apply_git_migration,
    classify_ownership,
    prune_unchanged_legacy,
    rollback_git_migration,
    dry_run_git_migration,
    refresh_managed_gitignore,
    update_managed_gitignore,
)


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=root, check=False, capture_output=True, text=True
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _valid_install_receipt(root: Path) -> dict[str, object]:
    return {
        "schema_version": 3,
        "target": str(root.resolve()),
        "entries": {
            "scripts/omc.py": {
                "policy": "managed_exact",
                "ownership": "exclusive_managed",
                "status": "updated",
            }
        },
    }


def test_classify_ownership_separates_exclusive_merged_and_preserved() -> None:
    assert classify_ownership("scripts/omc.py", "managed_exact") == "exclusive_managed"
    assert (
        classify_ownership(".agents/skills/omc-plan/SKILL.md", "managed_exact")
        == "exclusive_managed"
    )
    assert classify_ownership("AGENTS.md", "managed_generated") == "merged_host"
    assert classify_ownership("CODEX.md", "managed_exact") == "merged_host"
    assert classify_ownership("CONVENTIONS.md", "managed_exact") == "merged_host"
    assert (
        classify_ownership(".claude/settings.json", "managed_generated")
        == "merged_host"
    )
    assert classify_ownership(".omc/lessons/local.md", "preserve") == "preserved"


def test_update_managed_gitignore_is_exclusive_only_and_idempotent(
    tmp_path: Path,
) -> None:
    assert _git(tmp_path, "init").returncode == 0
    gitignore = tmp_path / ".gitignore"
    gitignore.write_text(".venv/\n", encoding="utf-8")
    receipt = {
        "entries": {
            "scripts/omc.py": {
                "policy": "managed_exact",
                "ownership": "exclusive_managed",
            },
            "AGENTS.md": {"policy": "managed_generated", "ownership": "merged_host"},
            ".omc/lessons/local.md": {"policy": "preserve", "ownership": "preserved"},
        }
    }

    first = update_managed_gitignore(tmp_path, receipt)
    second = update_managed_gitignore(tmp_path, receipt)

    assert first == second
    assert "scripts/omc.py" in first
    assert ".omc/install-receipt.json" in first
    content = _git_exclude_path(tmp_path).read_text(encoding="utf-8")
    assert content.count("# OMC-KIT:BEGIN") == 1
    assert "/scripts/omc.py" in content
    assert "AGENTS.md" not in content
    assert "local.md" not in content
    assert gitignore.read_text(encoding="utf-8") == ".venv/\n"


@pytest.mark.parametrize("has_managed_block", [False, True])
def test_reinstall_only_adds_missing_git_rules(tmp_path: Path, has_managed_block: bool) -> None:
    assert _git(tmp_path, "init").returncode == 0
    gitignore = tmp_path / ".gitignore"
    shared = b"/covered.md\r\n!/keep-visible.md\r\n"
    gitignore.write_bytes(shared)
    exclude = _git_exclude_path(tmp_path)
    local = b"# local rule\r\n/local-note\r\n"
    before = local
    if has_managed_block:
        before += b"# OMC-KIT:BEGIN\r\n/retired-rule\r\n# OMC-KIT:END\r\n"
    exclude.write_bytes(before)
    receipt = {
        "schema_version": 3,
        "entries": {
            name: {"policy": "managed_exact", "ownership": "exclusive_managed"}
            for name in ("covered.md", "new-managed.md", "keep-visible.md")
        },
    }

    update_managed_gitignore(tmp_path, receipt, preserve_existing=True)

    assert gitignore.read_bytes() == shared
    after = exclude.read_bytes()
    assert after.startswith(local)
    if has_managed_block:
        assert b"/retired-rule\r\n" in after
        assert after.count(b"# OMC-KIT:BEGIN") == 1
    assert b"/covered.md" not in after
    assert b"/keep-visible.md" not in after
    assert b"/new-managed.md\r\n" in after
    assert _git(tmp_path, "check-ignore", "new-managed.md").returncode == 0
    assert _git(tmp_path, "check-ignore", ".omc/wip/latest.json").returncode == 0
    assert _git(tmp_path, "check-ignore", ".omc/wip/latest.previous.json").returncode == 0
    assert _git(tmp_path, "check-ignore", ".omc/wip/.omc-save/attempt/new.json").returncode == 0
    assert _git(tmp_path, "check-ignore", ".omc/wip/shared.md").returncode == 1
    assert _git(tmp_path, "check-ignore", "keep-visible.md").returncode == 1
    timestamp = exclude.stat().st_mtime_ns
    update_managed_gitignore(tmp_path, receipt, preserve_existing=True)
    assert exclude.read_bytes() == after
    assert exclude.stat().st_mtime_ns == timestamp


def test_update_managed_gitignore_hides_only_setup_created_merged_hosts(
    tmp_path: Path,
) -> None:
    assert _git(tmp_path, "init").returncode == 0
    receipt = {
        "schema_version": 3,
        "entries": {
            "AGENTS.md": {
                "policy": "managed_generated",
                "ownership": "merged_host",
                "setup_created": True,
            },
            "CODEX.md": {
                "policy": "managed_generated",
                "ownership": "merged_host",
                "setup_created": False,
            },
        },
    }

    paths = update_managed_gitignore(tmp_path, receipt)

    content = _git_exclude_path(tmp_path).read_text(encoding="utf-8")
    assert "AGENTS.md" in paths
    assert "/AGENTS.md" in content
    assert "CODEX.md" not in paths
    assert "/CODEX.md" not in content


def test_update_managed_gitignore_preserves_existing_omc_visibility_for_current_entries(
    tmp_path: Path,
) -> None:
    assert _git(tmp_path, "init").returncode == 0
    exclude = _git_exclude_path(tmp_path)
    exclude.write_text(
        "# local rule\n"
        "# OMC-KIT:BEGIN\n"
        "# Generated by omc_kit setup; do not edit this block.\n"
        "/AGENTS.md\n"
        "/.omc/quality-gates.json\n"
        "/removed-omc-file.txt\n"
        "# OMC-KIT:END\n",
        encoding="utf-8",
    )
    receipt = {
        "schema_version": 3,
        "entries": {
            "AGENTS.md": {
                "policy": "managed_generated",
                "ownership": "merged_host",
                "setup_created": False,
            },
            ".omc/quality-gates.json": {
                "policy": "preserve",
                "ownership": "preserved",
                "setup_created": False,
            },
        },
    }

    update_managed_gitignore(tmp_path, receipt)

    content = exclude.read_text(encoding="utf-8")
    assert content.count("# OMC-KIT:BEGIN") == 1
    assert "/AGENTS.md" in content
    assert "/.omc/quality-gates.json" in content
    assert "/removed-omc-file.txt" not in content
    assert "# local rule" in content
    assert receipt["entries"]["AGENTS.md"]["setup_created"] is True
    assert receipt["entries"][".omc/quality-gates.json"]["setup_created"] is False


def test_update_managed_gitignore_hides_consumer_runtime_without_hiding_quality_gate(
    tmp_path: Path,
) -> None:
    assert _git(tmp_path, "init").returncode == 0

    paths = update_managed_gitignore(tmp_path, {"schema_version": 3, "entries": {}})

    content = _git_exclude_path(tmp_path).read_text(encoding="utf-8")
    assert ".omc/install-receipt.json" in paths
    assert "/.omc/install-receipt.json" in content
    assert "/.omc/state/" in content
    assert "/.omc/context/" in content
    assert "/.omc/wip/latest.json" in content
    assert "quality-gates.json" not in content


def test_refresh_managed_gitignore_hides_only_omc_local_artifacts(
    tmp_path: Path,
) -> None:
    assert _git(tmp_path, "init").returncode == 0
    gitignore = tmp_path / ".gitignore"
    gitignore.write_text("project-local.txt\n", encoding="utf-8")
    exclude = _git_exclude_path(tmp_path)
    exclude.write_text("# user rule\n/user-local.txt\n", encoding="utf-8")
    omc = tmp_path / ".omc"
    omc.mkdir()
    receipt = omc / "install-receipt.json"
    receipt.write_text(
        json.dumps(_valid_install_receipt(tmp_path))
        + "\n",
        encoding="utf-8",
    )
    quality_gate = omc / "quality-gates.json"
    quality_gate.write_text("{}\n", encoding="utf-8")
    observation_policy = omc / "observation-policy.json"
    observation_policy.write_text("{}\n", encoding="utf-8")
    receipt_before = receipt.read_bytes()
    quality_gate_before = quality_gate.read_bytes()
    observation_policy_before = observation_policy.read_bytes()
    gitignore_before = gitignore.read_bytes()

    report = refresh_managed_gitignore(tmp_path)

    assert report["action"] == "refresh"
    assert receipt.read_bytes() == receipt_before
    assert quality_gate.read_bytes() == quality_gate_before
    assert observation_policy.read_bytes() == observation_policy_before
    assert gitignore.read_bytes() == gitignore_before
    assert "# user rule" in exclude.read_text(encoding="utf-8")
    assert _git(tmp_path, "check-ignore", ".omc/state/session.json").returncode == 0
    assert (
        _git(
            tmp_path,
            "check-ignore",
            "scripts/__pycache__/omc_guard.cpython-313.pyc",
        ).returncode
        == 0
    )
    assert (
        _git(
            tmp_path,
            "check-ignore",
            "scripts/__pycache__/app.cpython-313.pyc",
        ).returncode
        == 1
    )
    assert (
        _git(tmp_path, "check-ignore", ".omc/quality-gates.json").returncode
        == 1
    )
    assert (
        _git(tmp_path, "check-ignore", ".omc/observation-policy.json").returncode
        == 1
    )


def test_refresh_managed_gitignore_fails_closed_without_mutation(
    tmp_path: Path,
) -> None:
    assert _git(tmp_path, "init").returncode == 0
    omc = tmp_path / ".omc"
    omc.mkdir()
    receipt = omc / "install-receipt.json"
    receipt.write_text('{"schema_version":', encoding="utf-8")
    exclude = _git_exclude_path(tmp_path)
    exclude.write_text("# user rule\n", encoding="utf-8")
    before = exclude.read_bytes()

    with pytest.raises(MigrationStateError, match="invalid install receipt"):
        refresh_managed_gitignore(tmp_path)

    assert exclude.read_bytes() == before

    receipt.write_text(
        json.dumps(_valid_install_receipt(tmp_path)),
        encoding="utf-8",
    )
    exclude.write_text("# OMC-KIT:BEGIN\n/damaged\n", encoding="utf-8")
    before = exclude.read_bytes()

    with pytest.raises(
        MigrationStateError, match="damaged OMC-KIT ignore marker block"
    ):
        refresh_managed_gitignore(tmp_path)

    assert exclude.read_bytes() == before


@pytest.mark.parametrize(
    "receipt_content",
    [
        None,
        json.dumps({"schema_version": 3, "entries": []}),
        json.dumps({"schema_version": 3, "entries": {"scripts/omc.py": []}}),
        json.dumps({"schema_version": 999, "entries": {}}),
    ],
    ids=["missing", "invalid-entries", "invalid-entry", "invalid-schema"],
)
def test_refresh_cli_reports_invalid_receipt_without_traceback(
    tmp_path: Path, receipt_content: str | None
) -> None:
    assert _git(tmp_path, "init").returncode == 0
    if receipt_content is not None:
        omc = tmp_path / ".omc"
        omc.mkdir()
        receipt_payload = json.loads(receipt_content)
        receipt_payload.setdefault("target", str(tmp_path.resolve()))
        (omc / "install-receipt.json").write_text(
            json.dumps(receipt_payload),
            encoding="utf-8",
        )

    result = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).with_name("omc_setup_gitignore.py")),
            "refresh",
            "--target",
            str(tmp_path),
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr == "[setup-ignore] invalid install receipt\n"
    assert "Traceback" not in result.stderr


def test_refresh_managed_gitignore_preserves_exclude_when_publish_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _git(tmp_path, "init").returncode == 0
    omc = tmp_path / ".omc"
    omc.mkdir()
    (omc / "install-receipt.json").write_text(
        json.dumps(_valid_install_receipt(tmp_path)),
        encoding="utf-8",
    )
    exclude = _git_exclude_path(tmp_path)
    exclude.write_text("# user rule\n/user-local.txt\n", encoding="utf-8")
    before = exclude.read_bytes()

    def fail_replace(self: Path, target: Path) -> Path:
        raise OSError("simulated publish failure")

    monkeypatch.setattr(Path, "replace", fail_replace)

    with pytest.raises(MigrationStateError, match="unable to update git exclude"):
        refresh_managed_gitignore(tmp_path)

    assert exclude.read_bytes() == before


@pytest.mark.parametrize(
    "receipt_payload",
    [
        {
            "schema_version": 3,
            "entries": {
                "project.txt": {
                    "policy": "preserve",
                    "ownership": "exclusive_managed",
                    "status": "preserved",
                }
            },
        },
        {
            "schema_version": 3,
            "target": "/different/repository",
            "entries": _valid_install_receipt(Path("/different/repository"))[
                "entries"
            ],
        },
    ],
    ids=["ownership-policy-conflict", "target-mismatch"],
)
def test_refresh_rejects_semantically_invalid_receipt_before_write(
    tmp_path: Path, receipt_payload: dict[str, object]
) -> None:
    assert _git(tmp_path, "init").returncode == 0
    omc = tmp_path / ".omc"
    omc.mkdir()
    receipt_payload.setdefault("target", str(tmp_path.resolve()))
    (omc / "install-receipt.json").write_text(
        json.dumps(receipt_payload),
        encoding="utf-8",
    )
    exclude = _git_exclude_path(tmp_path)
    exclude.write_text("# user rule\n", encoding="utf-8")
    before = exclude.read_bytes()

    with pytest.raises(MigrationStateError, match="invalid install receipt"):
        refresh_managed_gitignore(tmp_path)

    assert exclude.read_bytes() == before


def test_refresh_preserves_primary_error_when_temp_cleanup_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _git(tmp_path, "init").returncode == 0
    omc = tmp_path / ".omc"
    omc.mkdir()
    (omc / "install-receipt.json").write_text(
        json.dumps(_valid_install_receipt(tmp_path)),
        encoding="utf-8",
    )
    exclude = _git_exclude_path(tmp_path)
    exclude.write_text("# user rule\n", encoding="utf-8")
    before = exclude.read_bytes()

    def fail_replace(self: Path, target: Path) -> Path:
        raise OSError("simulated publish failure")

    def fail_unlink(self: Path, missing_ok: bool = False) -> None:
        raise OSError("simulated cleanup failure")

    monkeypatch.setattr(Path, "replace", fail_replace)
    monkeypatch.setattr(Path, "unlink", fail_unlink)

    with pytest.raises(MigrationStateError, match="unable to update git exclude"):
        refresh_managed_gitignore(tmp_path)

    assert exclude.read_bytes() == before


def test_managed_exclude_compacts_only_reserved_namespaces(tmp_path: Path) -> None:
    assert _git(tmp_path, "init").returncode == 0
    receipt = {
        "schema_version": 3,
        "entries": {
            "scripts/omc_guard.py": {
                "policy": "managed_exact",
                "ownership": "exclusive_managed",
            },
            "scripts/host.py": {
                "policy": "managed_exact",
                "ownership": "exclusive_managed",
            },
            ".agents/skills/omc-plan/SKILL.md": {
                "policy": "managed_exact",
                "ownership": "exclusive_managed",
            },
            ".agents/skills/custom/SKILL.md": {
                "policy": "managed_exact",
                "ownership": "exclusive_managed",
            },
        },
    }

    update_managed_gitignore(tmp_path, receipt)

    content = _git_exclude_path(tmp_path).read_text(encoding="utf-8")
    assert "/scripts/omc_*.py" in content
    assert "/scripts/omc_guard.py" not in content
    assert "/.agents/skills/omc-*/" in content
    assert "/.agents/skills/omc-plan/SKILL.md" not in content
    assert "/scripts/host.py" in content
    assert "/.agents/skills/custom/SKILL.md" in content


def test_setup_moves_legacy_gitignore_block_to_local_exclude(tmp_path: Path) -> None:
    assert _git(tmp_path, "init").returncode == 0
    gitignore = tmp_path / ".gitignore"
    gitignore.write_text(
        ".venv/\n\n"
        "# OMC-KIT:BEGIN\n"
        "# Generated by omc_kit setup; do not edit this block.\n"
        "/scripts/omc.py\n"
        "# OMC-KIT:END\n\n"
        "local/\n",
        encoding="utf-8",
    )
    migration = tmp_path / ".omc" / "setup-git-migration.json"
    migration.parent.mkdir()
    migration.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "untracked": ["scripts/omc.py"],
                "gitignore_existed": True,
                "gitignore_before": ".venv/\n\nlocal/\n",
                "gitignore_after_sha256": _sha256(gitignore),
            }
        ),
        encoding="utf-8",
    )
    receipt = {
        "schema_version": 3,
        "entries": {
            "scripts/omc.py": {
                "policy": "managed_exact",
                "ownership": "exclusive_managed",
            }
        },
    }

    update_managed_gitignore(tmp_path, receipt, sync_migration_receipt=True)

    assert gitignore.read_text(encoding="utf-8") == ".venv/\n\nlocal/\n"
    assert "/scripts/omc.py" in _git_exclude_path(tmp_path).read_text(encoding="utf-8")
    upgraded = json.loads(migration.read_text(encoding="utf-8"))
    assert upgraded["schema_version"] == 3
    assert "exclude_after_sha256" in upgraded


@pytest.mark.parametrize("control", ["\n", "\r", "\t", "\x00", "\x1f", "\x7f"])
def test_receipt_paths_with_control_characters_are_never_managed(
    tmp_path: Path, control: str
) -> None:
    assert _git(tmp_path, "init").returncode == 0
    injected = f"scripts/omc_fake.py{control}.env"
    receipt = {
        "schema_version": 2,
        "entries": {injected: {"policy": "managed_exact"}},
    }

    paths = update_managed_gitignore(tmp_path, receipt)

    assert injected not in paths
    assert ".env" not in _git_exclude_path(tmp_path).read_text(encoding="utf-8")


def test_v2_receipt_keeps_ambiguous_root_files_for_manual_review(
    tmp_path: Path,
) -> None:
    assert _git(tmp_path, "init").returncode == 0
    for relative_path in ("scripts/omc.py", "CODEX.md"):
        path = tmp_path / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(relative_path, encoding="utf-8")
    assert _git(tmp_path, "add", "scripts/omc.py", "CODEX.md").returncode == 0
    receipt = {
        "schema_version": 2,
        "entries": {
            "scripts/omc.py": {"policy": "managed_exact"},
            "CODEX.md": {"policy": "managed_exact"},
        },
    }

    report = dry_run_git_migration(tmp_path, receipt)

    assert report["untrack"] == ["scripts/omc.py"]
    assert report["merged_host"] == ["CODEX.md"]
    assert report["manual_review"] == []


def test_apply_and_rollback_preserve_files_and_restore_tracking(tmp_path: Path) -> None:
    assert _git(tmp_path, "init").returncode == 0
    managed = tmp_path / "scripts" / "omc.py"
    managed.parent.mkdir()
    managed.write_text("print('managed')\n", encoding="utf-8")
    host = tmp_path / "AGENTS.md"
    host.write_text("project rules\n", encoding="utf-8")
    gitignore = tmp_path / ".gitignore"
    gitignore.write_text(".venv/\n", encoding="utf-8")
    assert _git(tmp_path, "add", "scripts/omc.py", "AGENTS.md").returncode == 0
    receipt = {
        "entries": {
            "scripts/omc.py": {
                "policy": "managed_exact",
                "ownership": "exclusive_managed",
            },
            "AGENTS.md": {"policy": "managed_generated", "ownership": "merged_host"},
        }
    }

    report = apply_git_migration(tmp_path, receipt)

    assert report["untracked"] == ["scripts/omc.py"]
    assert managed.is_file()
    assert _git(tmp_path, "ls-files", "scripts/omc.py").stdout == ""
    assert _git(tmp_path, "ls-files", "AGENTS.md").stdout.strip() == "AGENTS.md"

    restored = rollback_git_migration(tmp_path)
    assert restored == ["scripts/omc.py"]
    assert (
        _git(tmp_path, "ls-files", "scripts/omc.py").stdout.strip() == "scripts/omc.py"
    )


def test_repeated_apply_preserves_original_rollback_receipt(tmp_path: Path) -> None:
    assert _git(tmp_path, "init").returncode == 0
    managed = tmp_path / "scripts" / "omc.py"
    managed.parent.mkdir()
    managed.write_text("print('managed')\n", encoding="utf-8")
    gitignore = tmp_path / ".gitignore"
    gitignore.write_text(".venv/\n", encoding="utf-8")
    assert _git(tmp_path, "add", "scripts/omc.py").returncode == 0
    receipt = {
        "entries": {
            "scripts/omc.py": {
                "policy": "managed_exact",
                "ownership": "exclusive_managed",
            }
        }
    }

    apply_git_migration(tmp_path, receipt)
    apply_git_migration(tmp_path, receipt)

    assert rollback_git_migration(tmp_path) == ["scripts/omc.py"]
    assert (
        _git(tmp_path, "ls-files", "scripts/omc.py").stdout.strip() == "scripts/omc.py"
    )
    assert gitignore.read_text(encoding="utf-8") == ".venv/\n"
    assert not (tmp_path / ".omc" / "setup-git-migration.json").exists()


def test_apply_treats_receipt_paths_as_literals(tmp_path: Path) -> None:
    assert _git(tmp_path, "init").returncode == 0
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    unrelated = scripts / "app.py"
    unrelated.write_text("print('host')\n", encoding="utf-8")
    assert _git(tmp_path, "add", "scripts/app.py").returncode == 0
    receipt = {
        "schema_version": 3,
        "entries": {
            "scripts/*.py": {
                "policy": "managed_exact",
                "ownership": "exclusive_managed",
            }
        },
    }

    report = apply_git_migration(tmp_path, receipt)

    assert report["untracked"] == []
    assert (
        _git(tmp_path, "ls-files", "scripts/app.py").stdout.strip() == "scripts/app.py"
    )
    assert "/scripts/\\*.py" in _git_exclude_path(tmp_path).read_text(encoding="utf-8")
    assert _git(tmp_path, "check-ignore", "scripts/app.py").returncode == 1


def test_setup_refreshes_active_migration_without_losing_rollback(
    tmp_path: Path,
) -> None:
    assert _git(tmp_path, "init").returncode == 0
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    first = scripts / "omc.py"
    second = scripts / "omc_guard.py"
    first.write_text("print('first')\n", encoding="utf-8")
    second.write_text("print('second')\n", encoding="utf-8")
    gitignore = tmp_path / ".gitignore"
    gitignore.write_text(".venv/\n", encoding="utf-8")
    assert (
        _git(tmp_path, "add", "scripts/omc.py", "scripts/omc_guard.py").returncode == 0
    )
    first_receipt = {
        "schema_version": 3,
        "entries": {
            "scripts/omc.py": {
                "policy": "managed_exact",
                "ownership": "exclusive_managed",
            }
        },
    }
    second_receipt = {
        "schema_version": 3,
        "entries": {
            **first_receipt["entries"],
            "scripts/omc_guard.py": {
                "policy": "managed_exact",
                "ownership": "exclusive_managed",
            },
        },
    }

    apply_git_migration(tmp_path, first_receipt)
    update_managed_gitignore(tmp_path, second_receipt, sync_migration_receipt=True)
    apply_git_migration(tmp_path, second_receipt)

    assert rollback_git_migration(tmp_path) == [
        "scripts/omc.py",
        "scripts/omc_guard.py",
    ]
    assert gitignore.read_text(encoding="utf-8") == ".venv/\n"


def test_setup_upgrades_v1_migration_receipt_and_preserves_rollback(
    tmp_path: Path,
) -> None:
    assert _git(tmp_path, "init").returncode == 0
    managed = tmp_path / "scripts" / "omc.py"
    managed.parent.mkdir()
    managed.write_text("print('managed')\n", encoding="utf-8")
    gitignore = tmp_path / ".gitignore"
    gitignore.write_text(
        ".venv/\n\n"
        "# OMC-KIT:BEGIN\n"
        "# Generated by omc_kit setup; do not edit this block.\n"
        "/scripts/omc.py\n"
        "# OMC-KIT:END\n\n"
        "local/\n",
        encoding="utf-8",
    )
    migration = tmp_path / ".omc" / "setup-git-migration.json"
    migration.parent.mkdir()
    migration.write_text(
        json.dumps({"schema_version": 1, "untracked": ["scripts/omc.py"]}),
        encoding="utf-8",
    )
    receipt = {
        "schema_version": 3,
        "entries": {
            "scripts/omc.py": {
                "policy": "managed_exact",
                "ownership": "exclusive_managed",
            }
        },
    }

    update_managed_gitignore(tmp_path, receipt, sync_migration_receipt=True)

    upgraded = json.loads(migration.read_text(encoding="utf-8"))
    assert upgraded["schema_version"] == 3
    assert upgraded["exclude_existed"] is True
    assert "exclude_after_sha256" in upgraded
    assert rollback_git_migration(tmp_path) == ["scripts/omc.py"]
    assert gitignore.read_text(encoding="utf-8") == ".venv/\n\nlocal/\n"


def test_v1_migration_without_managed_block_fails_closed(tmp_path: Path) -> None:
    assert _git(tmp_path, "init").returncode == 0
    gitignore = tmp_path / ".gitignore"
    gitignore.write_text(".venv/\n", encoding="utf-8")
    migration = tmp_path / ".omc" / "setup-git-migration.json"
    migration.parent.mkdir()
    migration.write_text(
        json.dumps({"schema_version": 1, "untracked": []}),
        encoding="utf-8",
    )

    with pytest.raises(MigrationStateError, match="legacy migration receipt"):
        update_managed_gitignore(
            tmp_path,
            {"schema_version": 3, "entries": {}},
            sync_migration_receipt=True,
        )


def test_setup_preserves_user_gitignore_edit_after_local_exclude_migration(
    tmp_path: Path,
) -> None:
    assert _git(tmp_path, "init").returncode == 0
    managed = tmp_path / "scripts" / "omc.py"
    managed.parent.mkdir()
    managed.write_text("print('managed')\n", encoding="utf-8")
    assert _git(tmp_path, "add", "scripts/omc.py").returncode == 0
    receipt = {
        "schema_version": 3,
        "entries": {
            "scripts/omc.py": {
                "policy": "managed_exact",
                "ownership": "exclusive_managed",
            }
        },
    }
    apply_git_migration(tmp_path, receipt)
    migration_path = tmp_path / ".omc" / "setup-git-migration.json"
    receipt_before = migration_path.read_text(encoding="utf-8")
    gitignore = tmp_path / ".gitignore"
    gitignore.write_text("local/\n", encoding="utf-8")

    update_managed_gitignore(tmp_path, receipt, sync_migration_receipt=True)

    assert gitignore.read_text(encoding="utf-8") == "local/\n"
    assert migration_path.read_text(encoding="utf-8") == receipt_before


def test_rollback_preserves_gitignore_changed_after_apply(
    tmp_path: Path,
) -> None:
    assert _git(tmp_path, "init").returncode == 0
    managed = tmp_path / "scripts" / "omc.py"
    managed.parent.mkdir()
    managed.write_text("print('managed')\n", encoding="utf-8")
    assert _git(tmp_path, "add", "scripts/omc.py").returncode == 0
    receipt = {
        "schema_version": 3,
        "entries": {
            "scripts/omc.py": {
                "policy": "managed_exact",
                "ownership": "exclusive_managed",
            }
        },
    }
    apply_git_migration(tmp_path, receipt)
    gitignore = tmp_path / ".gitignore"
    gitignore.write_text("local-change/\n", encoding="utf-8")

    assert rollback_git_migration(tmp_path) == ["scripts/omc.py"]

    assert gitignore.read_text(encoding="utf-8") == "local-change/\n"
    assert (
        _git(tmp_path, "ls-files", "scripts/omc.py").stdout.strip() == "scripts/omc.py"
    )


def test_rollback_refuses_to_overwrite_local_exclude_changed_after_apply(
    tmp_path: Path,
) -> None:
    assert _git(tmp_path, "init").returncode == 0
    managed = tmp_path / "scripts" / "omc.py"
    managed.parent.mkdir()
    managed.write_text("print('managed')\n", encoding="utf-8")
    assert _git(tmp_path, "add", "scripts/omc.py").returncode == 0
    receipt = {
        "schema_version": 3,
        "entries": {
            "scripts/omc.py": {
                "policy": "managed_exact",
                "ownership": "exclusive_managed",
            }
        },
    }
    apply_git_migration(tmp_path, receipt)
    exclude = _git_exclude_path(tmp_path)
    exclude.write_text(exclude.read_text(encoding="utf-8") + "local-change/\n")

    with pytest.raises(ValueError, match="git exclude changed after migration"):
        rollback_git_migration(tmp_path)

    assert _git(tmp_path, "ls-files", "scripts/omc.py").stdout == ""
    assert (tmp_path / ".omc" / "setup-git-migration.json").is_file()


def test_git_exclude_path_supports_linked_worktree(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    worktree = tmp_path / "worktree"
    repo.mkdir()
    assert _git(repo, "init").returncode == 0
    assert _git(repo, "config", "user.email", "omc@example.com").returncode == 0
    assert _git(repo, "config", "user.name", "OMC Test").returncode == 0
    (repo / "README.md").write_text("fixture\n", encoding="utf-8")
    assert _git(repo, "add", "README.md").returncode == 0
    assert _git(repo, "commit", "-m", "fixture").returncode == 0
    assert (
        _git(
            repo, "worktree", "add", str(worktree), "-b", "fixture-worktree"
        ).returncode
        == 0
    )

    exclude = _git_exclude_path(worktree)

    expected = _git(worktree, "rev-parse", "--git-path", "info/exclude").stdout.strip()
    expected_path = Path(expected)
    if not expected_path.is_absolute():
        expected_path = (worktree / expected_path).resolve()
    assert exclude == expected_path


def test_prune_legacy_removes_only_hash_matching_files(tmp_path: Path) -> None:
    unchanged = tmp_path / "scripts" / "omc_old.py"
    modified = tmp_path / "scripts" / "omc_modified.py"
    unchanged.parent.mkdir()
    unchanged.write_text("old\n", encoding="utf-8")
    modified.write_text("changed\n", encoding="utf-8")
    previous = {
        "entries": {
            "scripts/omc_old.py": {
                "policy": "managed_exact",
                "ownership": "exclusive_managed",
                "target_sha256": _sha256(unchanged),
            },
            "scripts/omc_modified.py": {
                "policy": "managed_exact",
                "ownership": "exclusive_managed",
                "target_sha256": hashlib.sha256(b"original\n").hexdigest(),
            },
        }
    }

    report = prune_unchanged_legacy(tmp_path, previous, {"entries": {}})

    assert report["deleted"] == ["scripts/omc_old.py"]
    assert report["modified_legacy"] == ["scripts/omc_modified.py"]
    assert not unchanged.exists()
    assert modified.exists()


def test_prune_legacy_preserves_v2_ambiguous_merged_file(tmp_path: Path) -> None:
    codex = tmp_path / "CODEX.md"
    codex.write_text("project rules\n", encoding="utf-8")
    previous = {
        "schema_version": 2,
        "entries": {
            "CODEX.md": {
                "policy": "managed_exact",
                "target_sha256": _sha256(codex),
            }
        },
    }

    report = prune_unchanged_legacy(
        tmp_path, previous, {"schema_version": 3, "entries": {}}
    )

    assert report["deleted"] == []
    assert report["manual_review"] == ["CODEX.md"]
    assert codex.exists()


def test_installer_force_prune_preserves_merged_host(tmp_path: Path) -> None:
    codex = tmp_path / "CODEX.md"
    codex.write_text("project rules\n", encoding="utf-8")
    digest = _sha256(codex)
    manifest = {
        "CODEX.md": {
            "policy": "managed_exact",
            "ownership": "merged_host",
            "previously_managed": True,
            "registered_current_install": False,
            "previous_target_sha256": digest,
        }
    }

    removed = _prune_stale_managed_outputs(tmp_path, manifest, force=True)

    assert removed == 0
    assert codex.exists()
    assert "CODEX.md" in manifest
