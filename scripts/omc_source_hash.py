#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import os
import json
from pathlib import Path
from typing import Iterator


_EXCLUDED_DIRECTORIES = {
    ".git",
    ".omc",
    ".benchmarks",
    ".codex-artifacts",
    ".private-artifacts",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
    ".nox",
    ".venv",
    "venv",
    "htmlcov",
    "node_modules",
    "__pycache__",
}
_EXCLUDED_FILES = {".DS_Store", ".coverage", "coverage.xml", "junit.xml"}
_EXCLUDED_SUFFIXES = {".pyc", ".pyo"}
# Research tasks invoke these tools, but ordinary installations do not need them.
RESEARCH_TASK_SCRIPTS = frozenset({
    "omc_sequence.py",
    "omc_n_child_scheduler.py",
    "omc_n_child_acceptance.py",
    "omc_observed_collect_batch.py",
    "omc_skill_benchmark.py",
})
AUTOMATION_SCRIPTS = frozenset({
    "omc_autopilot.py",
    "omc_autopilot_safe.py",
    "omc_autopilot_workflow.py",
    "omc_autopilot_workspace.py",
    "omc_codex_output_readability.py",
    "omc_mission.py",
    "omc_orchestrator.py",
    # The orchestrator imports executor_shadow, which uses scope normalization.
    "omc_executor_shadow.py",
    "omc_scope.py",
})
EXEC_SCRIPTS = frozenset({"omc_exec.py", "omc_cost.py"})
WORKFLOW_SCRIPTS = EXEC_SCRIPTS | {"omc_chat.py", "omc_peer_review.py"}
NON_DEFAULT_SCRIPTS = WORKFLOW_SCRIPTS | RESEARCH_TASK_SCRIPTS | AUTOMATION_SCRIPTS | frozenset({
    "auto_prompt.py",
    "omc_absolute_acceptability_pilot.py",
    "omc_ad_integration_runner.py",
    "omc_ad_native_supervisor.py",
    "omc_ad_validation_runtime.py",
    "omc_changeset_suggest.py",
    "omc_claude_incremental_value.py",
    "omc_closure.py",
    "omc_closure_decision.py",
    "omc_codex_command_results.py",
    "omc_codex_subscription_adapter.py",
    "omc_decision_policy_feasibility.py",
    "omc_health.py",
    "omc_openai_responses_transport.py",
    "omc_peer_trace.py",
    "omc_plan_gold_signoff.py",
    "omc_product_value_acceptance.py",
    "omc_product_value_arm_adapter.py",
    "omc_product_value_corpus_preflight.py",
    "omc_product_value_corpus_v2.py",
    "omc_product_value_environment_probe.py",
    "omc_product_value_evidence_bundle.py",
    "omc_product_value_preregistration.py",
    "omc_product_value_v4_decomposition.py",
    "omc_product_value_v4_freeze.py",
    "omc_provider_backend_conformance.py",
    "omc_provider_exec_adapter.py",
    "omc_provider_transport_probe.py",
    "omc_review_adapter.py",
    "omc_review_adjudicator_runner.py",
    "omc_review_baseline_builder.py",
    "omc_review_blind.py",
    "omc_review_candidate_builder.py",
    "omc_review_compare.py",
    "omc_review_execution_bundle.py",
    "omc_review_orchestration.py",
    "omc_review_provider_batch.py",
    "omc_review_runner.py",
    "omc_review_v6_adjudication.py",
    "omc_review_v6_screening.py",
    "omc_task_review_pilot.py",
    "omc_termination_observer.py",
    "omc_work_packet_feasibility.py",
})
DEPLOYED_SCRIPT_EXTRAS = {
    "compose_prompt.py",
    "install.py",
    "omc.py",
}
DEPLOYED_DOCUMENTS = {
    "kit_map.md",
    "next_project_pack.md",
    "omc_quality_gates.md",
    "omc_versioning.md",
    "omc_explicit_workflow.md",
    "omc_quickstart.md",
    "omc_workflow.md",
    "quickstart_kr.md",
}
OMC_WORKFLOW_SKILLS = frozenset({
    "omc-ceo-review",
    "omc-critique",
    "omc-investigate",
    "omc-office-hours",
    "omc-plan",
    "omc-retro",
    "omc-review",
    "omc-task",
})
OPTIONAL_CODEX_SKILLS = OMC_WORKFLOW_SKILLS | frozenset({
    "omc-autopilot",
    "omc-benchmark",
    "omc-cleanup",
    "omc-dashboard",
    "omc-ship",
    "pr-create",
})
SOURCE_ONLY_DOCUMENTS = {
    "agent_behavior.md",
    "omc_n_child_acceptance.md",
    "verification_checklist.md",
}
DEPLOYED_PROMPTS = {
    "MODE_AUTOPILOT.md",
    "MODE_DEEP_INTERVIEW.md",
    "MODE_RALPH.md",
    "MODE_TEAM.md",
    "MODE_ULTRAWORK.md",
    "README.md",
    "ROLE_ANALYSIS_ASSISTANT.md",
    "ROLE_CODE_REVIEW_ASSISTANT.md",
    "ROLE_DIRECTIVE_ASSISTANT.md",
    "ROLE_ORCHESTRATOR.md",
    "ROLE_SEARCH_ASSISTANT.md",
    "ROLE_SENIOR_CODING_ASSISTANT.md",
    "team.json",
}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_candidate_file(source_kit: Path, path: Path) -> bool:
    relative = path.relative_to(source_kit)
    return (
        path.is_file()
        and not any(part in _EXCLUDED_DIRECTORIES for part in relative.parts)
        and path.name not in _EXCLUDED_FILES
        and not path.name.startswith(".coverage.")
        and path.suffix not in _EXCLUDED_SUFFIXES
    )


# Independent of files found in the consumer checkout.
BASE_SCRIPTS = frozenset(DEPLOYED_SCRIPT_EXTRAS) | frozenset({
    "omc_codex_hook_status.py",
    "omc_completion_observation.py",
    "omc_context.py",
    "omc_context_save.py",
    "omc_decision_input.py",
    "omc_doctor.py",
    "omc_domain.py",
    "omc_edit_resume.py",
    "omc_git_hooks.py",
    "omc_guard.py",
    "omc_home_observation.py",
    "omc_hook_contract.py",
    "omc_hooks.py",
    "omc_hub_push.py",
    "omc_install_audit.py",
    "omc_installation_registry.py",
    "omc_lesson.py",
    "omc_native_command.py",
    "omc_native_red_evidence.py",
    "omc_observation_install_continuity.py",
    "omc_observed_completion.py",
    "omc_output_contract.py",
    "omc_pipeline_guard.py",
    "omc_pipeline_history.py",
    "omc_plan_benchmark.py",
    "omc_plan_candidate_universe.py",
    "omc_plan_context_selection.py",
    "omc_plan_pilot.py",
    "omc_plan_runtime_pilot.py",
    "omc_preregistration_registry.py",
    "omc_quality_gate.py",
    "omc_review_snapshot.py",
    "omc_rfc3161_timestamp.py",
    "omc_role_suggest.py",
    "omc_run.py",
    "omc_scope_check.py",
    "omc_setup_gitignore.py",
    "omc_ship_preflight.py",
    "omc_skill_check.py",
    "omc_skill_effectiveness_cohort.py",
    "omc_skill_effectiveness_cohort_v3.py",
    "omc_source_hash.py",
    "omc_state.py",
    "omc_sync_ssot.py",
    "omc_tdd_check.py",
    "omc_test_suite.py",
    "omc_utils.py",
    "omc_validation_command.py",
    "omc_verification.py",
    "omc_version.py",
    "omc_visual_check.py",
    "omc_wip_notice.py",
    "omc_work_class_lock.py",
    "omc_workflow_preflight.py",
    "omc_workflow_validation.py",
    "omc_workspace_entry.py",
})
PROFILE_FLAGS = ("research_tasks", "autopilot", "workflow")


def script_names(*, research_tasks=False, autopilot=False, workflow=False, compat=()):
    if not set(compat) <= WORKFLOW_SCRIPTS:
        raise ValueError("invalid compatibility scripts")
    names = set(BASE_SCRIPTS).union(compat)
    if research_tasks or autopilot:
        names.update(AUTOMATION_SCRIPTS)
    if research_tasks:
        names.update(RESEARCH_TASK_SCRIPTS, EXEC_SCRIPTS)
    if workflow or autopilot:
        names.update(WORKFLOW_SCRIPTS, {"auto_prompt.py"})
    return names


def receipt_options(receipt):
    """Use explicit selections or positive managed evidence from older receipts."""
    flags = receipt.get("script_profile", {})
    entries = receipt.get("entries", {})
    if not isinstance(entries, dict) or not isinstance(flags, dict) or set(flags) - set(PROFILE_FLAGS):
        raise ValueError("invalid install profile")
    owned = {name for name, entry in entries.items() if isinstance(entry, dict)
             and entry.get("policy") == "managed_exact" and entry.get("status") == "updated"}
    research = any("scripts/" + n in owned for n in RESEARCH_TASK_SCRIPTS)
    inferred = dict(research_tasks=research,
                    workflow="scripts/auto_prompt.py" in owned,
                    autopilot=".agents/skills/omc-autopilot/SKILL.md" in owned or
                    (not research and "scripts/omc_autopilot.py" in owned))
    for key in PROFILE_FLAGS:
        if key in flags and type(flags[key]) is not bool:
            raise ValueError("invalid install profile flag")
        inferred[key] = flags.get(key, inferred[key])
    retained = compatibility_scripts(receipt)
    if retained:
        inferred["compat"] = retained
    return inferred


def compatibility_scripts(receipt):
    """Retain the complete pre-split base without granting optional features."""
    recorded = receipt.get("compat_scripts")
    if "compat_scripts" in receipt:
        if recorded == []:
            return ()
        if recorded != sorted(WORKFLOW_SCRIPTS):
            raise ValueError("invalid compatibility scripts")
    entries = receipt.get("entries", {})
    if receipt.get("schema_version") == 3 and all(
        valid_script_entry(receipt, n, entries.get("scripts/" + n), legacy=True)
        for n in WORKFLOW_SCRIPTS
    ):
        return tuple(sorted(WORKFLOW_SCRIPTS))
    if recorded or (receipt.get("schema_version") == 3 and
                    any("scripts/" + n in entries for n in WORKFLOW_SCRIPTS)):
        raise ValueError("incomplete compatibility scripts")
    return ()


def installed_options(target):
    path = target / ".omc/install-receipt.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("invalid install receipt")
        options = receipt_options(data)
        if options.get("compat") and data.get("target") != str(target.resolve()):
            raise ValueError("compatibility target mismatch")
        return options
    except (OSError, ValueError) as exc:
        raise ValueError("manifest_policy_error:invalid-install-receipt") from exc


def is_deployed_script_name(
    name: str, *, research_tasks: bool = False, autopilot: bool = False, workflow: bool = False
) -> bool:
    return name in script_names(research_tasks=research_tasks, autopilot=autopilot, workflow=workflow)


def _raise_scan_error(error: OSError) -> None:
    raise error


def _iter_template_files(source_kit: Path) -> Iterator[Path]:
    templates = source_kit / "templates"
    if not templates.is_dir():
        return
    for root, directories, files in os.walk(templates, onerror=_raise_scan_error):
        directories[:] = sorted(
            name for name in directories if name not in _EXCLUDED_DIRECTORIES
            and name not in {".claude", ".gemini", ".cursor", ".agent"}
        )
        root_path = Path(root)
        for name in sorted(files):
            path = root_path / name
            if _is_candidate_file(source_kit, path) and path.name not in {"CLAUDE.md", "GEMINI.md", ".cursorignore", "pre-commit", "post-commit"}:
                yield path


def _iter_installable_source_files(source_kit: Path) -> Iterator[Path]:
    version = source_kit / "VERSION"
    if _is_candidate_file(source_kit, version):
        yield version

    yield from _iter_template_files(source_kit)

    scripts = source_kit / "scripts"
    if scripts.is_dir():
        for path in scripts.iterdir():
            if is_deployed_script_name(path.name, research_tasks=True, workflow=True) and _is_candidate_file(source_kit, path):
                yield path

    for parent, names in (("docs", DEPLOYED_DOCUMENTS), ("prompts", DEPLOYED_PROMPTS)):
        for name in names:
            path = source_kit / parent / name
            if _is_candidate_file(source_kit, path):
                yield path


def source_sha256(source_kit: Path) -> str:
    return profile_sha256(source_kit, None)


def profile_sha256(source_kit: Path, names) -> str:
    digest = hashlib.sha256()
    for path in sorted(_iter_installable_source_files(source_kit)):
        if names is not None and path.parent == source_kit / "scripts" and path.name not in names:
            continue
        digest.update(str(path.relative_to(source_kit)).encode("utf-8"))
        digest.update(_sha256_file(path).encode("ascii"))
    return digest.hexdigest()


def check_script_inventory(root: Path) -> None:
    actual = {p.name for p in (root / "scripts").glob("omc_*.py")}
    unknown = actual - BASE_SCRIPTS - NON_DEFAULT_SCRIPTS
    required = script_names(research_tasks=True, workflow=True)
    missing = {n for n in required if not (root / "scripts" / n).is_file()}
    if unknown or missing or BASE_SCRIPTS & NON_DEFAULT_SCRIPTS:
        raise ValueError(f"Script inventory mismatch: unknown={sorted(unknown)}, missing={sorted(missing)}")



    import ast
    import re
    skill = root / "templates/.agents/skills/omc-autopilot/SKILL.md"
    commands = skill.read_text(encoding="utf-8")
    guard = "scripts/omc_source_hash.py --check-autopilot"
    launch = "nohup python3 scripts/omc_autopilot.py pipeline"
    if guard not in commands or launch not in commands or commands.index(guard) > commands.index(launch):
        raise ValueError("Autopilot skill must check selection before launch")
    skill_scripts = set(re.findall(r"scripts/([a-z_0-9]+[.]py)", commands))
    if not skill_scripts <= script_names(autopilot=True):
        raise ValueError(f"Missing skill scripts: {skill_scripts - script_names(autopilot=True)}")
    local = {p.stem for p in (root / "scripts").glob("*.py")}
    dependencies = {}
    for name in required:
        tree = ast.parse((root / "scripts" / name).read_text(encoding="utf-8"))
        modules = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules.add(node.module)
        dependencies[name] = {m + ".py" for m in modules if m in local or m.startswith("omc_")}
    if RESEARCH_TASK_SCRIPTS & AUTOMATION_SCRIPTS or BASE_SCRIPTS & {"auto_prompt.py"}:
        raise ValueError("Overlapping installation profiles")
    if not {"omc_autopilot.py", "omc_orchestrator.py"} <= AUTOMATION_SCRIPTS:
        raise ValueError("Missing automation dispatch dependency")
    for flags in range(8):
        names = script_names(**{k: bool(flags & (1 << i)) for i, k in enumerate(PROFILE_FLAGS)})
        expected = set(BASE_SCRIPTS)
        if flags & 1:
            expected.update(RESEARCH_TASK_SCRIPTS, {"omc_exec.py", "omc_cost.py"})
        if flags & 3:
            expected.update(AUTOMATION_SCRIPTS)
        if flags & 6:
            expected.update({"auto_prompt.py", "omc_chat.py", "omc_peer_review.py", "omc_exec.py", "omc_cost.py"})
        if names != expected or len(names) != (59, 75, 73, 78, 64, 78, 73, 78)[flags] or (flags & 6 and not SHELL_RUNTIME <= names):
            raise ValueError(f"Invalid installation profile {flags}: {names ^ expected}")
        for name in names:
            missing = (dependencies[name] | runtime_scripts(name, dict(autopilot=bool(flags & 2)))) - names
            if missing:
                raise ValueError(f"{name} missing dependencies: {sorted(missing)}")


WORKFLOW_RUNTIME = {"omc.py", "omc_cost.py", "omc_exec.py", "omc_chat.py", "compose_prompt.py"}


SHELL_RUNTIME = WORKFLOW_RUNTIME | {"omc_peer_review.py", "omc_review_snapshot.py", "omc_source_hash.py"}


_EXEC_RUNTIME = {"omc_exec.py", "omc_cost.py", "omc_utils.py"}
_SHADOW_RUNTIME = _EXEC_RUNTIME | {"omc_executor_shadow.py", "omc_scope.py"}
_RESEARCH_RUNTIME = {
    "omc_sequence.py": _SHADOW_RUNTIME,
    "omc_n_child_scheduler.py": _SHADOW_RUNTIME,
    "omc_n_child_acceptance.py": _SHADOW_RUNTIME | {"omc_n_child_scheduler.py"},
    "omc_skill_benchmark.py": _EXEC_RUNTIME | {"omc_decision_input.py"},
}


def runtime_scripts(name, options):
    """Resolve by entry point. Research shares automation without requiring Workflow."""
    needed = {name}
    if name == "omc_peer_review.py":
        needed.add("omc_review_snapshot.py")
    if name in AUTOMATION_SCRIPTS:
        needed.update(AUTOMATION_SCRIPTS, _EXEC_RUNTIME,
                      {"omc_decision_input.py", "omc_output_contract.py"})
        if options.get("autopilot"):
            needed.add("auto_prompt.py")
    if "auto_prompt.py" in needed:
        needed.update(WORKFLOW_RUNTIME, {"omc_utils.py", "omc_state.py", "omc_workspace_entry.py"})
    needed.update(_RESEARCH_RUNTIME.get(name, ()))
    return needed


def valid_script_entry(receipt, name, entry, *, legacy=False):
    from omc_setup_gitignore import classify_receipt_entry_ownership

    if not isinstance(entry, dict):
        return False
    if not isinstance(entry.get("ownership", ""), str):
        return False
    owner = classify_receipt_entry_ownership(receipt, "scripts/" + name, entry)
    if entry.get("policy") == "preserve":
        allowed = name in BASE_SCRIPTS or (name in WORKFLOW_SCRIPTS and (legacy or name in compatibility_scripts(receipt)))
        return allowed and entry.get("status") == "preserved" and owner == "preserved"
    return (entry.get("policy") == "managed_exact" and entry.get("status") == "updated"
            and owner == "exclusive_managed")


def _runtime_conflicts(root, receipt, names):
    folder = root / "scripts"
    entries = receipt["entries"] if receipt is not None else {}
    problems = []
    for name in sorted(names):
        rel = "scripts/" + name
        path = folder / name
        if folder.is_symlink() or path.is_symlink() or not path.is_file():
            problems.append(rel)
            continue
        if receipt is None:
            continue
        entry = entries.get(rel)
        if not valid_script_entry(receipt, name, entry):
            problems.append(rel)
            continue
        # A preserved target digest only proves the local file stayed unchanged.
        expected = (entry.get("kit_sha256") if entry["policy"] == "preserve"
                    else entry.get("target_sha256"))
        if not expected or path.stat().st_nlink != 1 or _sha256_file(path) != expected:
            problems.append(rel)
    return problems


def optional_conflicts(root: Path, receipt: dict) -> list[str]:
    options = receipt_options(receipt)
    # Retention alone grants no execution rights and must not block base upgrades.
    selected = script_names(**{k: options[k] for k in PROFILE_FLAGS}) - BASE_SCRIPTS
    required = set().union(*(runtime_scripts(name, options) for name in selected))
    if required and receipt.get("target") not in (None, str(root.resolve())):
        return [".omc/install-receipt.json"]
    return _runtime_conflicts(root, receipt, required)


def conflict_guidance(receipt, conflicts):
    options = receipt_options(receipt)
    affected = []
    for key, label, names in (
        ("workflow", "Workflow", {"auto_prompt.py", "omc_peer_review.py"}),
        ("autopilot", "Autopilot", AUTOMATION_SCRIPTS),
        ("research_tasks", "Research", RESEARCH_TASK_SCRIPTS | AUTOMATION_SCRIPTS),
    ):
        if not options[key] and not (key == "workflow" and options["autopilot"]):
            continue
        if ".omc/install-receipt.json" in conflicts or any("scripts/" + dep in conflicts for name in names for dep in runtime_scripts(name, options)):
            affected.append(label)
    return (f"local_conflict [{', '.join(affected)}] {', '.join(conflicts)} — "
            "기존 파일을 백업하고 Kit 원본과 비교하세요. 보존 파일은 강제 설치로 인수하지 않습니다. "
            "별도 깨끗한 대상에 같은 옵션으로 설치한 뒤 사용자 변경을 수동 이관하세요.")


def script_enabled(root: Path, name: str, *, dependencies=()) -> bool:
    path = root / ".omc/install-receipt.json"
    try:
        if not path.exists() and not path.is_symlink():
            if not (root / "templates/run").is_file() or not (root / "scripts/install.py").is_file():
                return False
            receipt, options = None, {}
        else:
            if path.is_symlink():
                return False
            receipt = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(receipt, dict) or receipt.get("target") not in (None, str(root.resolve())):
                return False
            options = receipt_options(receipt)
            if name not in script_names(**options):
                return False
        return not _runtime_conflicts(root, receipt, runtime_scripts(name, options).union(dependencies))
    except (OSError, ValueError, TypeError, KeyError, ImportError):
        return False


def peer_review_available(root: Path) -> bool:
    return workflow_available(root) and script_enabled(root, "omc_peer_review.py")


def automation_available(root: Path) -> bool:
    return script_enabled(root, "omc_autopilot.py")


def workflow_available(root: Path) -> bool:
    return script_enabled(root, "auto_prompt.py")


if __name__ == "__main__":
    import sys
    root = Path(__file__).resolve().parents[1]
    if sys.argv[1:] == ["--check-autopilot"]:
        sys.exit(0 if automation_available(root) else 2)
    if sys.argv[1:] == ["--check-workflow"]:
        sys.exit(0 if workflow_available(root) else 2)
    check_script_inventory(root)
