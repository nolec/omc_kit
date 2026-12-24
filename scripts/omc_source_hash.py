#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import os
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
NON_DEFAULT_SCRIPTS = RESEARCH_TASK_SCRIPTS | AUTOMATION_SCRIPTS | frozenset({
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


def is_deployed_script_name(
    name: str, *, research_tasks: bool = False, autopilot: bool = False, workflow: bool = False
) -> bool:
    if name == "auto_prompt.py":
        return workflow or autopilot
    if name in AUTOMATION_SCRIPTS:
        return autopilot or research_tasks
    if name in NON_DEFAULT_SCRIPTS:
        return research_tasks and name in RESEARCH_TASK_SCRIPTS
    return name.startswith("omc_") or name in DEPLOYED_SCRIPT_EXTRAS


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
    digest = hashlib.sha256()
    for path in sorted(_iter_installable_source_files(source_kit)):
        digest.update(str(path.relative_to(source_kit)).encode("utf-8"))
        digest.update(_sha256_file(path).encode("ascii"))
    return digest.hexdigest()
