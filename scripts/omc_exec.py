#!/usr/bin/env python3
from __future__ import annotations

import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import uuid
from typing import Any
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import omc_cost
import omc_utils

_DEFAULT_HEADLESS_TIMEOUT_SEC = 120
_MODEL_PROFILES = {"mini_default", "mini_high", "full_default"}
_ROUTING_POLICIES = {"cost_saver", "balanced", "quality_first"}
_CODEX_MODEL_MAP = {
    "mini_default": {"model": "gpt-5.4-mini", "reasoning_effort": None},
    "mini_high": {"model": "gpt-5.4-mini", "reasoning_effort": "high"},
    "full_default": {"model": "gpt-5.4", "reasoning_effort": None},
}
_GEMINI_MODEL_MAP = {
    "mini_default": "gemini-2.5-flash",
    "mini_high": "gemini-2.5-flash",
    "full_default": "gemini-3-flash-preview",
}
_CLAUDE_MODEL_MAP = {
    # Claude는 sonnet alias로 통일 — reasoning_effort 미지원
    "mini_default": "sonnet",
    "mini_high": "sonnet",
    "full_default": "sonnet",
}
_CODEX_REASONING_EFFORT_SUPPORTED: tuple[str, bool] | None = None


def _resolve_codex_binary() -> str:
    """Resolve Codex CLI without requiring an app-bundled macOS binary on PATH."""
    explicit = os.environ.get("OMC_CODEX_BIN", "").strip()
    if explicit:
        return explicit
    found = shutil.which("codex")
    if found:
        return found
    app_binary = Path("/Applications/ChatGPT.app/Contents/Resources/codex")
    if app_binary.is_file():
        return str(app_binary)
    return "codex"


HEADLESS_NETWORK_UNAVAILABLE_EXIT_CODE = 75
_HEADLESS_NETWORK_FAILURE_MARKERS = (
    "failed to lookup address information",
    "stream disconnected before completion",
    "error sending request for url",
    "backend-api/codex/responses",
    "reconnecting...",
)
_HEADLESS_DNS_FAILURE_MARKERS = (
    "failed to lookup address information",
    "nodename nor servname provided",
    "name or service not known",
)
_ROUTING_REASON_SUMMARIES = {
    "env_override": "OMC_MODEL_PROFILE override applied",
    "ship_requires_full": "ship work always uses full model",
    "review_severity_high": "high review severity forces full model",
    "high_risk": "high risk changes force full model",
    "retry_escalation": "repeated retries escalate to full model",
    "large_change_surface": "large change surface forces full model",
    "sensitive_review_surface": "sensitive review surface prefers full model",
    "preferred_profile": "preferred profile requested for this step",
    "plan_or_review_work": "plan/review/investigate work prefers broader context",
    "high_complexity": "high complexity work prefers broader context",
    "medium_change_surface": "medium change surface prefers broader context",
    "sensitive_path": "sensitive paths prefer broader context",
    "broader_context_signal": "request text signals broader context needs",
    "default_lightweight": "default lightweight task stays on mini default",
}

_POLICY_REASON_SUMMARIES = {
    "balanced_default": "balanced is the safe default",
    "explicit_lightweight": "explicit lightweight case allows cost saver",
    "ship_intent": "ship intent requires quality first",
    "high_risk": "high risk work requires quality first",
    "high_review_severity": "high review severity requires quality first",
    "retry_escalation": "repeated retries require quality first",
    "high_ambiguity_and_cost": "high ambiguity with high failure cost requires quality first",
}

_EXECUTOR_REASON_SUMMARIES = {
    "balanced_codex_default": "balanced task work stays on codex by default",
    "quality_first_claude": "quality-first planning work prefers claude for broader reasoning",
    "cost_saver_gemini": "cost-saver work prefers gemini for lower-cost execution",
}


def _normalize_text(value: str | None) -> str:
    return (value or "").strip().lower()


def _resolve_routing_policy() -> str:
    policy = _normalize_text(os.environ.get("OMC_ROUTING_POLICY"))
    if policy in _ROUTING_POLICIES:
        return policy
    return "balanced"


def _has_broader_context_signal(request_text: str) -> bool:
    text = _normalize_text(request_text)
    keywords = (
        "plan",
        "review",
        "investigate",
        "refactor",
        "architecture",
        "impact",
        "side effect",
        "broader context",
        "영향",
        "리팩터",
        "아키텍처",
        "계획",
        "리뷰",
        "디버그",
    )
    return any(keyword in text for keyword in keywords)


def _is_sensitive_path(path: str) -> bool:
    normalized = _normalize_text(path)
    sensitive_markers = (
        "scripts/",
        "/scripts/",
        "src/api/",
        "/api/",
        "src/state/",
        "/state/",
        "store",
        "types.ts",
        "schema",
    )
    return any(marker in normalized for marker in sensitive_markers)


def select_model_profile(
    *,
    task_kind: str,
    request_text: str,
    touched_files: list[str],
    retry_count: int,
    review_severity: str | None,
    complexity: str | None = None,
    risk: str | None = None,
    sensitive_paths: list[str] | None = None,
    preferred_profile: str | None = None,
) -> str:
    return _resolve_model_routing_decision(
        task_kind=task_kind,
        request_text=request_text,
        touched_files=touched_files,
        retry_count=retry_count,
        review_severity=review_severity,
        complexity=complexity,
        risk=risk,
        sensitive_paths=sensitive_paths,
        preferred_profile=preferred_profile,
    )["model_profile"]


def _resolve_model_routing_decision(
    *,
    task_kind: str,
    request_text: str,
    touched_files: list[str],
    retry_count: int,
    review_severity: str | None,
    complexity: str | None = None,
    risk: str | None = None,
    sensitive_paths: list[str] | None = None,
    preferred_profile: str | None = None,
) -> dict[str, object]:
    override = _normalize_text(os.environ.get("OMC_MODEL_PROFILE"))
    if override in _MODEL_PROFILES:
        return _build_routing_decision("env_override", override)

    policy = _resolve_routing_policy()
    kind = _normalize_text(task_kind)
    severity = _normalize_text(review_severity)
    normalized_complexity = _normalize_text(complexity) or "medium"
    normalized_risk = _normalize_text(risk) or "medium"
    metadata_sensitive_paths = [str(path) for path in (sensitive_paths or [])]
    effective_touched_files = [*touched_files, *metadata_sensitive_paths]
    touched_count = len(effective_touched_files)
    has_sensitive_path = any(_is_sensitive_path(path) for path in effective_touched_files)
    broader_signal = _has_broader_context_signal(request_text)

    if kind == "ship":
        return _build_routing_decision("ship_requires_full", "full_default")

    full_on_sensitive_review = kind in {"review", "investigate"} and has_sensitive_path and touched_count >= 3
    if policy == "cost_saver" and severity not in {"major", "critical", "high"}:
        full_on_sensitive_review = False
    if policy == "quality_first" and kind == "review" and (has_sensitive_path or broader_signal):
        full_on_sensitive_review = True

    if (
        severity in {"major", "critical", "high"}
        or normalized_risk == "high"
        or retry_count >= 2
        or touched_count >= 8
        or full_on_sensitive_review
    ):
        if severity in {"major", "critical", "high"}:
            return _build_routing_decision("review_severity_high", "full_default")
        if normalized_risk == "high":
            return _build_routing_decision("high_risk", "full_default")
        if retry_count >= 2:
            return _build_routing_decision("retry_escalation", "full_default")
        if touched_count >= 8:
            return _build_routing_decision("large_change_surface", "full_default")
        return _build_routing_decision("sensitive_review_surface", "full_default")

    preferred = _normalize_text(preferred_profile)
    if preferred in _MODEL_PROFILES:
        return _build_routing_decision("preferred_profile", preferred)

    if (
        kind in {"plan", "review", "investigate"}
        or normalized_complexity == "high"
        or touched_count >= 4
        or has_sensitive_path
        or broader_signal
    ):
        if kind in {"plan", "review", "investigate"}:
            return _build_routing_decision("plan_or_review_work", "mini_high")
        if normalized_complexity == "high":
            return _build_routing_decision("high_complexity", "mini_high")
        if touched_count >= 4:
            return _build_routing_decision("medium_change_surface", "mini_high")
        if has_sensitive_path:
            return _build_routing_decision("sensitive_path", "mini_high")
        return _build_routing_decision("broader_context_signal", "mini_high")

    return _build_routing_decision("default_lightweight", "mini_default")


def _build_routing_decision(reason_code: str, model_profile: str) -> dict[str, object]:
    reason_summary = _ROUTING_REASON_SUMMARIES.get(reason_code, reason_code.replace("_", " "))
    return {
        "model_profile": model_profile,
        "routing_reason_codes": [reason_code],
        "routing_reason_summary": reason_summary,
    }


def _resolve_policy_decision(
    *,
    task_kind: str,
    request_text: str,
    touched_files: list[str],
    retry_count: int,
    review_severity: str | None,
    complexity: str | None = None,
    risk: str | None = None,
    sensitive_paths: list[str] | None = None,
    ambiguity_level: str | None = None,
    failure_cost: str | None = None,
    operator_goal: str | None = None,
) -> dict[str, object]:
    normalized_ambiguity = _normalize_text(ambiguity_level) or "low"
    normalized_failure_cost = _normalize_text(failure_cost) or "medium"
    normalized_operator_goal = _normalize_text(operator_goal) or "balance"

    conflicting_speed_vs_quality = (
        normalized_operator_goal == "speed" and normalized_failure_cost == "high" and normalized_ambiguity == "high"
    )
    if conflicting_speed_vs_quality:
        return _build_policy_decision("balanced", "balanced_default", "low")

    if normalized_operator_goal == "quality" and normalized_failure_cost == "high":
        return _build_policy_decision("quality_first", "high_risk", "high")
    if normalized_ambiguity == "high" and normalized_failure_cost == "high":
        return _build_policy_decision("quality_first", "high_ambiguity_and_cost", "medium")

    if normalized_failure_cost == "low" and normalized_ambiguity == "low" and normalized_operator_goal == "speed":
        return _build_policy_decision("cost_saver", "explicit_lightweight", "high")

    return _build_policy_decision("balanced", "balanced_default", "high")


def _build_policy_decision(
    profile: str,
    reason_code: str,
    confidence: str,
) -> dict[str, object]:
    return {
        "recommended_policy_profile": profile,
        "policy_reason_codes": [reason_code],
        "policy_reason_summary": _POLICY_REASON_SUMMARIES.get(reason_code, reason_code.replace("_", " ")),
        "policy_confidence": confidence,
        "policy_override_allowed": confidence != "high",
        "user_selection_needed": confidence == "low",
    }


def classify_policy_comparison(
    *,
    recommended_policy_profile: str,
    outcome: str | None,
    retry_count: int,
    quality_failure: bool,
    cost_delta: str | None,
) -> dict[str, str]:
    """Classify an observed policy result without inventing cost evidence."""
    if not _normalize_text(outcome):
        return {"status": "pending", "reason": "observed outcome is missing"}

    profile = _normalize_text(recommended_policy_profile)
    if _normalize_text(outcome) != "success":
        return {"status": "pending", "reason": "observed outcome is not successful"}
    if profile == "quality_first" and not _normalize_text(cost_delta):
        return {"status": "pending", "reason": "cost evidence is missing"}
    if profile == "cost_saver" and (quality_failure or retry_count > 0):
        return {"status": "over_aggressive", "reason": "cost saver required recovery"}
    if profile == "quality_first" and _normalize_text(cost_delta) == "higher" and not quality_failure:
        return {
            "status": "over_conservative",
            "reason": "quality-first increased cost without quality failure",
        }
    return {
        "status": "hit",
        "reason": "observed outcome matches the selected policy direction",
    }


def build_executor_handoff_contract(
    *,
    policy_summary: dict[str, object],
    executor_summary: dict[str, object],
) -> dict[str, object]:
    """Create the recommendation-only boundary between policy and executor routing."""
    confidence = str(policy_summary.get("policy_confidence") or "low")
    selection_needed = str(policy_summary.get("user_selection_needed") or "no") == "yes"
    return {
        "recommended_policy_profile": str(policy_summary.get("recommended_policy_profile") or "balanced"),
        "policy_reason_summary": str(policy_summary.get("policy_reason_summary") or "").strip(),
        "policy_confidence": confidence,
        "user_selection_needed": selection_needed,
        "recommended_executor": str(executor_summary.get("recommended_executor") or "codex"),
        "executor_reason_summary": str(executor_summary.get("executor_reason_summary") or "").strip(),
        "executor_fallback": str(executor_summary.get("executor_fallback") or "").strip(),
        "recommendation_only": True,
        "execution_allowed": False,
    }


def validate_executor_handoff_contract(contract: dict[str, object]) -> list[str]:
    required = (
        "recommended_policy_profile",
        "policy_reason_summary",
        "policy_confidence",
        "user_selection_needed",
        "recommended_executor",
        "executor_reason_summary",
        "executor_fallback",
    )
    errors = [
        f"missing_{key}"
        for key in required
        if key not in contract
        or contract.get(key) is None
        or (isinstance(contract.get(key), str) and not str(contract.get(key)).strip())
    ]
    if contract.get("recommended_policy_profile") not in _ROUTING_POLICIES:
        errors.append("invalid_recommended_policy_profile")
    if contract.get("policy_confidence") not in {"low", "medium", "high"}:
        errors.append("invalid_policy_confidence")
    if not isinstance(contract.get("user_selection_needed"), bool):
        errors.append("invalid_user_selection_needed")
    if contract.get("recommendation_only") is not True:
        errors.append("recommendation_must_be_only")
    if contract.get("execution_allowed") is not False:
        errors.append("execution_must_be_disabled")
    return errors


def _resolve_executor_recommendation(
    *,
    task_kind: str,
    policy_profile: str,
) -> dict[str, str]:
    normalized_kind = _normalize_text(task_kind) or "task"
    normalized_policy = _normalize_text(policy_profile) or "balanced"

    if normalized_policy == "quality_first" and normalized_kind in {
        "plan",
        "review",
        "investigate",
    }:
        return _build_executor_recommendation("claude", "quality_first_claude", "codex")
    if normalized_policy == "cost_saver":
        return _build_executor_recommendation("gemini", "cost_saver_gemini", "codex")
    return _build_executor_recommendation("codex", "balanced_codex_default", "gemini")


def _build_executor_recommendation(
    recommended_executor: str,
    reason_code: str,
    fallback_executor: str,
) -> dict[str, str]:
    return {
        "recommended_executor": recommended_executor,
        "executor_reason_code": reason_code,
        "executor_reason_summary": _EXECUTOR_REASON_SUMMARIES.get(reason_code, reason_code.replace("_", " ")),
        "executor_fallback": fallback_executor,
    }


def _resolve_next_skill_surface(
    *,
    task_kind: str,
    complexity: str | None,
    risk: str | None,
    ambiguity_level: str | None,
    failure_cost: str | None,
    operator_goal: str | None,
    scope_fixed: bool,
    policy_decision: dict[str, object],
) -> dict[str, object]:
    normalized_kind = _normalize_text(task_kind) or "task"
    normalized_failure_cost = _normalize_text(failure_cost)
    normalized_operator_goal = _normalize_text(operator_goal)
    recommended_next_skill = normalized_kind
    if normalized_kind == "task" and (
        _normalize_text(complexity) == "high"
        or _normalize_text(risk) == "high"
        or _normalize_text(ambiguity_level) == "high"
        or (normalized_failure_cost == "high" and normalized_operator_goal == "quality")
        or not scope_fixed
    ):
        recommended_next_skill = "plan"
    requires_selection = bool(policy_decision["user_selection_needed"])
    if _normalize_text(risk) == "high":
        requires_selection = True
    return {
        "recommended_next_skill": recommended_next_skill,
        "user_selection_needed": requires_selection,
        "auto_execution_allowed": False,
    }


def build_policy_summary_input(
    *,
    policy_comparison_summary: str,
    policy_comparison_bottleneck_summary: str,
    next_priority_reason: str,
) -> dict[str, str]:
    return {
        "policy_comparison_summary": policy_comparison_summary,
        "policy_comparison_bottleneck_summary": policy_comparison_bottleneck_summary,
        "next_priority_reason": next_priority_reason,
    }


def resolve_policy_summary(
    *,
    task_kind: str,
    policy_input: dict[str, str],
    complexity: str | None = "medium",
    risk: str | None = "medium",
    ambiguity_level: str | None = "medium",
    failure_cost: str | None = "medium",
    operator_goal: str | None = "balance",
    scope_fixed: bool = True,
) -> dict[str, object]:
    decision = _resolve_policy_decision(
        task_kind=task_kind,
        request_text="\n".join(
            [
                str(policy_input.get("policy_comparison_summary", "")),
                str(policy_input.get("policy_comparison_bottleneck_summary", "")),
                str(policy_input.get("next_priority_reason", "")),
            ]
        ),
        touched_files=[],
        retry_count=0,
        review_severity=None,
        complexity=complexity,
        risk=risk,
        sensitive_paths=[],
        ambiguity_level=ambiguity_level,
        failure_cost=failure_cost,
        operator_goal=operator_goal,
    )
    executor_decision = _resolve_executor_recommendation(
        task_kind=task_kind,
        policy_profile=str(decision["recommended_policy_profile"]),
    )
    next_skill_surface = _resolve_next_skill_surface(
        task_kind=task_kind,
        complexity=complexity,
        risk=risk,
        ambiguity_level=ambiguity_level,
        failure_cost=failure_cost,
        operator_goal=operator_goal,
        scope_fixed=scope_fixed,
        policy_decision=decision,
    )
    handoff = build_executor_handoff_contract(
        policy_summary={
            "recommended_policy_profile": decision["recommended_policy_profile"],
            "policy_reason_summary": decision["policy_reason_summary"],
            "policy_confidence": decision["policy_confidence"],
            "user_selection_needed": "yes" if next_skill_surface["user_selection_needed"] else "no",
        },
        executor_summary=executor_decision,
    )
    handoff_errors = validate_executor_handoff_contract(handoff)
    return {
        "recommended_policy_profile": str(decision["recommended_policy_profile"]),
        "policy_reason_summary": str(decision["policy_reason_summary"]),
        "policy_confidence": str(decision["policy_confidence"]),
        "user_selection_needed": "yes" if next_skill_surface["user_selection_needed"] else "no",
        "recommended_next_skill": str(next_skill_surface["recommended_next_skill"]),
        "auto_execution_allowed": "yes" if next_skill_surface["auto_execution_allowed"] else "no",
        "recommended_executor": str(executor_decision["recommended_executor"]),
        "executor_reason_code": str(executor_decision["executor_reason_code"]),
        "executor_reason_summary": str(executor_decision["executor_reason_summary"]),
        "executor_fallback": str(executor_decision["executor_fallback"]),
        "executor_handoff_contract": handoff,
        "executor_handoff_errors": handoff_errors,
    }


def resolve_task_routing(
    *,
    task_kind: str,
    request_text: str,
    retry_count: int = 0,
    touched_files: list[str] | None = None,
    review_severity: str | None = None,
    complexity: str | None = None,
    risk: str | None = None,
    sensitive_paths: list[str] | None = None,
    preferred_profile: str | None = None,
    ambiguity_level: str | None = None,
    failure_cost: str | None = None,
    operator_goal: str | None = None,
    scope_fixed: bool = True,
) -> dict[str, object]:
    normalized_kind = _normalize_text(task_kind) or "task"
    normalized_files = list(touched_files or [])
    routing_decision = _resolve_model_routing_decision(
        task_kind=normalized_kind,
        request_text=request_text,
        touched_files=normalized_files,
        retry_count=retry_count,
        review_severity=review_severity,
        complexity=complexity,
        risk=risk,
        sensitive_paths=sensitive_paths,
        preferred_profile=preferred_profile,
    )
    policy_decision = _resolve_policy_decision(
        task_kind=normalized_kind,
        request_text=request_text,
        touched_files=normalized_files,
        retry_count=retry_count,
        review_severity=review_severity,
        complexity=complexity,
        risk=risk,
        sensitive_paths=sensitive_paths,
        ambiguity_level=ambiguity_level,
        failure_cost=failure_cost,
        operator_goal=operator_goal,
    )
    executor_decision = _resolve_executor_recommendation(
        task_kind=normalized_kind,
        policy_profile=str(policy_decision["recommended_policy_profile"]),
    )
    next_skill_surface = _resolve_next_skill_surface(
        task_kind=normalized_kind,
        complexity=complexity,
        risk=risk,
        ambiguity_level=ambiguity_level,
        failure_cost=failure_cost,
        operator_goal=operator_goal,
        scope_fixed=scope_fixed,
        policy_decision=policy_decision,
    )
    simple_auto_execute_allowed = (
        normalized_kind == "task"
        and str(complexity or "").strip().lower() == "low"
        and str(risk or "").strip().lower() == "low"
        and str(ambiguity_level or "").strip().lower() == "low"
        and str(failure_cost or "").strip().lower() == "low"
        and str(operator_goal or "").strip().lower() == "speed"
        and scope_fixed is True
        and not normalized_files
        and not sensitive_paths
        and bool(next_skill_surface["user_selection_needed"]) is False
    )
    return {
        "task_kind": normalized_kind,
        "routing_policy": _resolve_routing_policy(),
        "model_profile": str(routing_decision["model_profile"]),
        "routing_reason_codes": list(routing_decision["routing_reason_codes"]),
        "routing_reason_summary": str(routing_decision["routing_reason_summary"]),
        "recommended_policy_profile": str(policy_decision["recommended_policy_profile"]),
        "policy_reason_codes": list(policy_decision["policy_reason_codes"]),
        "policy_reason_summary": str(policy_decision["policy_reason_summary"]),
        "policy_confidence": str(policy_decision["policy_confidence"]),
        "policy_override_allowed": bool(policy_decision["policy_override_allowed"]),
        "user_selection_needed": bool(next_skill_surface["user_selection_needed"]),
        "recommended_next_skill": str(next_skill_surface["recommended_next_skill"]),
        "auto_execution_allowed": bool(next_skill_surface["auto_execution_allowed"]),
        "simple_auto_execute_allowed": simple_auto_execute_allowed,
        "recommended_executor": str(executor_decision["recommended_executor"]),
        "executor_reason_code": str(executor_decision["executor_reason_code"]),
        "executor_reason_summary": str(executor_decision["executor_reason_summary"]),
        "executor_fallback": str(executor_decision["executor_fallback"]),
    }


def _resolve_codex_profile_settings(model_profile: str) -> dict[str, str | None]:
    return _CODEX_MODEL_MAP.get(model_profile, _CODEX_MODEL_MAP["mini_default"])


def _is_tty_available() -> bool:
    term = os.environ.get("TERM", "").strip().lower()
    if term in {"", "dumb"}:
        return False
    return bool(sys.stdin.isatty() and sys.stdout.isatty())


def _detect_executor(preferred: str) -> str:
    if preferred != "auto":
        return preferred
    env_choice = os.environ.get("OMC_EXECUTOR", "").strip().lower()
    if env_choice in {"codex", "gemini", "claude"}:
        return env_choice
    if shutil.which("codex"):
        return "codex"
    if shutil.which("gemini"):
        return "gemini"
    if shutil.which("claude"):
        return "claude"
    return "codex"


def _codex_interactive_command(project_root: Path, prompt_text: str) -> list[str]:
    return [_resolve_codex_binary(), "-C", str(project_root), prompt_text]


def _codex_headless_command(
    project_root: Path,
    prompt_text: str,
    output_path: Path,
    *,
    model_profile: str = "mini_default",
    allow_reasoning_effort: bool = True,
    sandbox_mode: str = "workspace-write",
    strict_workspace: bool = False,
    model_override: str | None = None,
) -> list[str]:
    if sandbox_mode not in {"workspace-write", "read-only"}:
        raise ValueError(f"unsupported Codex sandbox mode: {sandbox_mode}")
    profile = _resolve_codex_profile_settings(model_profile)
    if model_override is not None and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}', model_override):
        raise ValueError('codex_model_override_invalid')
    cmd = [
        _resolve_codex_binary(),
        "exec",
        "--ephemeral",
        "--json",
        "-c",
        'approval_policy="never"',
        "-s",
        sandbox_mode,
        "-C",
        str(project_root),
        "-o",
        str(output_path),
        "--model",
        str(model_override or profile["model"]),
    ]
    reasoning_effort = profile.get("reasoning_effort")
    if allow_reasoning_effort and isinstance(reasoning_effort, str) and reasoning_effort.strip():
        cmd += ["--reasoning-effort", reasoning_effort]
    if strict_workspace:
        cmd += ['-c', 'sandbox_workspace_write.exclude_slash_tmp=true',
                '-c', 'sandbox_workspace_write.exclude_tmpdir_env_var=true']
    cmd.append(prompt_text)
    return cmd


def _gemini_command(prompt_text: str) -> list[str]:
    return ["gemini", "--prompt-interactive", prompt_text]


def _gemini_headless_command(prompt_text: str, *, model_profile: str = "mini_default") -> list[str]:
    model = _GEMINI_MODEL_MAP.get(model_profile, _GEMINI_MODEL_MAP["mini_default"])
    return ["gemini", "-p", prompt_text, "--output-format", "json", "-m", model]


def _claude_interactive_command(prompt_text: str) -> list[str]:
    return ["claude", prompt_text]


def _claude_headless_command(prompt_text: str, *, model_profile: str = "mini_default") -> list[str]:
    model = _CLAUDE_MODEL_MAP.get(model_profile, _CLAUDE_MODEL_MAP["mini_default"])
    return ["claude", "-p", prompt_text, "--output-format", "json", "--model", model]


# Gemini CLI에서 실제로 제공되는 도구 이름 목록 (gemini-cli-core tool-names.js 기준)
_GEMINI_KNOWN_TOOLS: frozenset[str] = frozenset(
    {
        "glob",
        "grep_search",
        "list_directory",
        "read_file",
        "read_many_files",
        "replace",
        "run_shell_command",
        "write_file",
        "write_todos",
        "google_web_search",
        "web_fetch",
        "save_memory",
        "ask_user",
        "activate_skill",
        "enter_plan_mode",
        "exit_plan_mode",
        "get_internal_docs",
    }
)


def _adapt_prompt_for_executor(prompt_text: str, *, executor: str) -> str:
    if executor != "gemini":
        return prompt_text
    tool_list = ", ".join(sorted(_GEMINI_KNOWN_TOOLS))
    adapter = (
        "# Gemini Executor Adapter\n\n"
        "- 현재 실행기는 Gemini CLI다.\n"
        f"- 사용 가능한 도구: {tool_list}\n"
        "- 위 목록에 없는 도구는 호출하지 않는다. 도구 이름을 추측하거나 가짜 tool call/error를 출력하지 않는다.\n"
        "- Codex 전용 도구/런타임 전제는 무시하고, 위 도구 목록 안에서 직접 작업한다.\n"
        "- 로컬 OMC 역할 컨펌은 이미 끝났으므로 역할 재컨펌을 다시 요구하지 않는다.\n"
        "- 작업을 시작할 때는 짧은 계획 후 바로 실행으로 들어간다.\n"
        "- 과도한 장문 thinking을 피한다. 먼저 3-5줄 핵심 결론을 제시하고, 필요한 경우에만 상세 분석을 이어간다.\n"
        "- 구현/수정 요청이면 설명을 길게 늘리지 말고 즉시 파일 탐색과 수정을 시작한다.\n"
    )
    return f"{adapter}\n\n---\n\n{prompt_text}"


def _manual_retry(executor: str, *, prompt_path: Path, project_root: Path) -> str:
    if executor == "gemini":
        return f'cd "{project_root}" && gemini --prompt-interactive "$(cat "{prompt_path}")"'
    if executor == "claude":
        return f'cd "{project_root}" && claude "$(cat "{prompt_path}")"'
    return f'"{_resolve_codex_binary()}" -C "{project_root}" "$(cat "{prompt_path}")"'


def _check_codex_auth() -> bool:
    """Quickly check if codex is authenticated."""
    try:
        # Use a fast, read-only command to check auth
        proc = subprocess.run(
            [_resolve_codex_binary(), "features"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode == 0:
            return True
        if "401 Unauthorized" in proc.stderr or "401 Unauthorized" in proc.stdout:
            return False
        return True  # Assume OK for other errors to avoid false positives
    except Exception:
        return True


def _codex_supports_reasoning_effort() -> bool:
    global _CODEX_REASONING_EFFORT_SUPPORTED
    binary = _resolve_codex_binary()
    if _CODEX_REASONING_EFFORT_SUPPORTED is not None and _CODEX_REASONING_EFFORT_SUPPORTED[0] == binary:
        return _CODEX_REASONING_EFFORT_SUPPORTED[1]
    try:
        proc = subprocess.run(
            [binary, "exec", "--help"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        help_text = (proc.stdout or "") + (proc.stderr or "")
        _CODEX_REASONING_EFFORT_SUPPORTED = (binary, "--reasoning-effort" in help_text)
    except Exception:
        _CODEX_REASONING_EFFORT_SUPPORTED = (binary, False)
    return _CODEX_REASONING_EFFORT_SUPPORTED[1]


def _codex_headless_preflight(*, timeout_sec: int = 10) -> tuple[bool, str]:
    """Verify the supported non-interactive Codex policy before a model call."""
    if not Path(_resolve_codex_binary()).exists() and shutil.which(_resolve_codex_binary()) is None:
        return False, "binary_missing"
    command = [
        _resolve_codex_binary(),
        "exec",
        "--strict-config",
        "-c",
        'approval_policy="never"',
        "--help",
    ]
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
    except subprocess.TimeoutExpired:
        return False, "preflight_timeout"
    except OSError:
        return False, "binary_unavailable"
    if proc.returncode == 0:
        return True, "ready"
    output = "\n".join(part for part in (proc.stdout, proc.stderr) if part).lower()
    if "config" in output or "approval_policy" in output:
        return False, "approval_policy_unsupported"
    return False, "codex_preflight_failed"


def _read_text_if_exists(path: Path) -> str:
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8").strip()


def _write_raw_output_if_requested(raw_text: str) -> None:
    raw_output_file = os.environ.get("OMC_RAW_OUTPUT_FILE", "").strip()
    if not raw_output_file:
        return
    try:
        Path(raw_output_file).write_text(raw_text, encoding="utf-8")
    except OSError:
        pass


def _resolve_executor_model(executor: str, model_profile: str) -> str:
    normalized_executor = _normalize_text(executor)
    normalized_profile = _normalize_text(model_profile) or "mini_default"
    if normalized_executor == "codex":
        settings = _resolve_codex_profile_settings(normalized_profile)
        return str(settings.get("model") or "")
    if normalized_executor == "gemini":
        return _GEMINI_MODEL_MAP.get(normalized_profile, _GEMINI_MODEL_MAP["mini_default"])
    if normalized_executor == "claude":
        return _CLAUDE_MODEL_MAP.get(normalized_profile, _CLAUDE_MODEL_MAP["mini_default"])
    return ""


def _decode_headless_output(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value or "")


def _is_headless_network_failure(raw_text: str) -> bool:
    text = _normalize_text(raw_text)
    if not text:
        return False
    return any(marker in text for marker in _HEADLESS_NETWORK_FAILURE_MARKERS)


def _is_headless_dns_failure(raw_text: str) -> bool:
    text = _normalize_text(raw_text)
    if not text:
        return False
    return any(marker in text for marker in _HEADLESS_DNS_FAILURE_MARKERS)


def _resolve_headless_network_fallback_executor(primary: str) -> str | None:
    normalized_primary = _normalize_text(primary)
    for candidate in ("gemini", "claude"):
        if candidate == normalized_primary:
            continue
        if shutil.which(candidate):
            return candidate
    return None


def _record_headless_cost(
    project_root: Path,
    *,
    executor: str,
    raw_output: str,
    model_profile: str,
    task_kind: str,
    receipt_id: str | None = None,
    model_override: str | None = None,
) -> dict[str, Any] | None:
    task_label = f"{task_kind or 'task'}: headless"
    try:
        return omc_cost.record(
            project_root,
            executor=executor,
            session_id=receipt_id,
            task_title=task_label,
            llm_json=raw_output,
            model=model_override or _resolve_executor_model(executor, model_profile),
        )
    except Exception as exc:
        print(f"[WARN] cost record failed: {exc}", file=sys.stderr)
        return None


def _resolve_codex_home() -> Path:
    raw = os.environ.get("CODEX_HOME", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".codex"


def _copy_codex_runtime_file(source_home: Path, runtime_home: Path, name: str) -> None:
    src = source_home / name
    if not src.exists():
        return
    dst = runtime_home / name
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _copy_codex_config_for_headless(
    source_home: Path,
    runtime_home: Path,
    *,
    model_profile: str = "mini_default",
) -> None:
    src = source_home / "config.toml"
    if not src.exists():
        return

    text = src.read_text(encoding="utf-8")
    try:
        parsed = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        (runtime_home / "config.toml").write_text(text, encoding="utf-8")
        return

    current_model = parsed.get("model")
    migrations = parsed.get("notice", {}).get("model_migrations", {})
    if isinstance(current_model, str) and isinstance(migrations, dict):
        migrated_model = migrations.get(current_model)
        if isinstance(migrated_model, str) and migrated_model.strip():
            text = re.sub(
                r'(?m)^model\s*=\s*"[^"]*"\s*$',
                f'model = "{migrated_model}"',
                text,
                count=1,
            )

    target_model = _resolve_codex_profile_settings(model_profile).get("model")
    if isinstance(target_model, str) and target_model.strip():
        if re.search(r'(?m)^model\s*=\s*"[^"]*"\s*$', text):
            text = re.sub(
                r'(?m)^model\s*=\s*"[^"]*"\s*$',
                f'model = "{target_model}"',
                text,
                count=1,
            )
        else:
            text = f'model = "{target_model}"\n{text}'

    (runtime_home / "config.toml").write_text(text, encoding="utf-8")


def _prepare_codex_headless_runtime(
    *,
    model_profile: str = "mini_default",
) -> tuple[tempfile.TemporaryDirectory[str], dict[str, str]]:
    source_home = _resolve_codex_home()
    runtime = tempfile.TemporaryDirectory(prefix="omc-codex-home-")
    runtime_home = Path(runtime.name)

    for name in ("auth.json", "version.json", "installation_id"):
        _copy_codex_runtime_file(source_home, runtime_home, name)
    _copy_codex_config_for_headless(source_home, runtime_home, model_profile=model_profile)

    env = os.environ.copy()
    env["CODEX_HOME"] = str(runtime_home)
    return runtime, env


def _extract_gemini_headless_text(stdout: str) -> str:
    text = stdout.strip()
    if not text:
        return ""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return text
    if isinstance(payload, dict):
        for key in ("response", "text", "content"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return text


def _run_codex_headless(
    project_root: Path,
    prompt_text: str,
    *,
    timeout_sec: int | float,
    model_profile: str = "mini_default",
    task_kind: str = "task",
    allow_fallback: bool = True,
    receipt_id: str | None = None,
    sandbox_mode: str = "workspace-write",
    strict_workspace: bool = False,
    model_override: str | None = None,
) -> int:
    if sandbox_mode not in {"workspace-write", "read-only"}:
        raise ValueError(f"unsupported Codex sandbox mode: {sandbox_mode}")
    if strict_workspace or sandbox_mode == "read-only":
        # Other provider CLIs do not expose an equivalent confinement contract.
        allow_fallback = False
    preflight_ok, preflight_reason = _codex_headless_preflight()
    if not preflight_ok:
        print(
            f"[!] Codex headless preflight failed: {preflight_reason}",
            file=sys.stderr,
        )
        return 78
    with tempfile.NamedTemporaryFile(prefix="omc-codex-last.", suffix=".txt", delete=False) as fp:
        output_path = Path(fp.name)
    runtime = None
    try:
        runtime, env = _prepare_codex_headless_runtime(model_profile=model_profile)
        cmd = _codex_headless_command(
            project_root,
            prompt_text,
            output_path,
            model_profile=model_profile,
            allow_reasoning_effort=_codex_supports_reasoning_effort(),
            sandbox_mode=sandbox_mode,
            **({'strict_workspace': True} if strict_workspace else {}),
            **({'model_override': model_override} if model_override else {}),
        )
        try:
            proc = subprocess.run(
                cmd,
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                env=env,
            )
        except subprocess.TimeoutExpired as exc:
            _record_headless_cost(
                project_root,
                executor="codex",
                raw_output="",
                model_profile=model_profile,
                task_kind=task_kind,
                receipt_id=receipt_id,
                **({'model_override': model_override} if model_override else {}),
            )
            partial_output = ""
            if isinstance(getattr(exc, "stdout", None), (bytes, str)):
                partial_output = _decode_headless_output(exc.stdout)
            if isinstance(getattr(exc, "stderr", None), (bytes, str)):
                partial_output = "\n".join(
                    part for part in (partial_output, _decode_headless_output(exc.stderr)) if part
                )
            if _is_headless_dns_failure(partial_output):
                print(
                    "[!] Codex headless DNS unavailable; skipping provider fallback.",
                    file=sys.stderr,
                )
                return HEADLESS_NETWORK_UNAVAILABLE_EXIT_CODE
            if allow_fallback and _is_headless_network_failure(partial_output):
                fallback_executor = _resolve_headless_network_fallback_executor("codex")
                if fallback_executor == "gemini":
                    print(
                        "[!] Codex headless network timeout detected. Falling back to Gemini.",
                        file=sys.stderr,
                    )
                    return _run_gemini_headless(
                        project_root,
                        prompt_text,
                        timeout_sec=timeout_sec,
                        model_profile=model_profile,
                        task_kind=task_kind,
                        receipt_id=receipt_id,
                    )
                if fallback_executor == "claude":
                    print(
                        "[!] Codex headless network timeout detected. Falling back to Claude.",
                        file=sys.stderr,
                    )
                    return _run_claude_headless(
                        project_root,
                        prompt_text,
                        timeout_sec=timeout_sec,
                        model_profile=model_profile,
                        task_kind=task_kind,
                        receipt_id=receipt_id,
                    )
                print(
                    "[!] Codex headless network unavailable during timeout.",
                    file=sys.stderr,
                )
            print(
                f"[!] Codex headless execution timed out after {timeout_sec}s",
                file=sys.stderr,
            )
            return 124
        raw_output = proc.stdout or ""
        _write_raw_output_if_requested(raw_output)
        _record_headless_cost(
            project_root,
            executor="codex",
            raw_output=raw_output,
            model_profile=model_profile,
            task_kind=task_kind,
            receipt_id=receipt_id,
            **({'model_override': model_override} if model_override else {}),
        )
        combined_output = "\n".join(part for part in [proc.stdout, proc.stderr] if part)
        fallback_executor = None
        if allow_fallback and proc.returncode != 0 and _is_headless_network_failure(combined_output):
            fallback_executor = _resolve_headless_network_fallback_executor("codex")

        if fallback_executor is None:
            output_text = _read_text_if_exists(output_path)
            if output_text:
                print(output_text)
            elif proc.stdout.strip():
                print(proc.stdout.strip())
            if proc.returncode != 0 and proc.stderr.strip():
                print(proc.stderr.strip(), file=sys.stderr)
        if proc.returncode != 0:
            if fallback_executor == "gemini":
                print(
                    "[!] Codex headless network failure detected. Falling back to Gemini.",
                    file=sys.stderr,
                )
                return _run_gemini_headless(
                    project_root,
                    prompt_text,
                    timeout_sec=timeout_sec,
                    model_profile=model_profile,
                    task_kind=task_kind,
                    receipt_id=receipt_id,
                )
            if fallback_executor == "claude":
                print(
                    "[!] Codex headless network failure detected. Falling back to Claude.",
                    file=sys.stderr,
                )
                return _run_claude_headless(
                    project_root,
                    prompt_text,
                    timeout_sec=timeout_sec,
                    model_profile=model_profile,
                    task_kind=task_kind,
                    receipt_id=receipt_id,
                )
            print(f"[!] Codex headless execution exited with code {proc.returncode}")
        return int(proc.returncode)
    finally:
        if runtime is not None:
            runtime.cleanup()
        output_path.unlink(missing_ok=True)


def _run_gemini_headless(
    project_root: Path,
    prompt_text: str,
    *,
    timeout_sec: int | float,
    model_profile: str = "mini_default",
    task_kind: str = "task",
    receipt_id: str | None = None,
) -> int:
    try:
        proc = subprocess.run(
            _gemini_headless_command(prompt_text, model_profile=model_profile),
            cwd=str(project_root),
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
    except subprocess.TimeoutExpired:
        _record_headless_cost(
            project_root,
            executor="gemini",
            raw_output="",
            model_profile=model_profile,
            task_kind=task_kind,
            receipt_id=receipt_id,
        )
        print(
            f"[!] Gemini headless execution timed out after {timeout_sec}s",
            file=sys.stderr,
        )
        return 124
    raw_output = proc.stdout or ""
    _write_raw_output_if_requested(raw_output)
    _record_headless_cost(
        project_root,
        executor="gemini",
        raw_output=raw_output,
        model_profile=model_profile,
        task_kind=task_kind,
        receipt_id=receipt_id,
    )
    text = _extract_gemini_headless_text(proc.stdout)
    if text:
        print(text)
    if proc.returncode != 0 and proc.stderr.strip():
        print(proc.stderr.strip(), file=sys.stderr)
    return int(proc.returncode)


def _run_claude_headless(
    project_root: Path,
    prompt_text: str,
    *,
    timeout_sec: int | float,
    model_profile: str = "mini_default",
    task_kind: str = "task",
    receipt_id: str | None = None,
) -> int:
    try:
        proc = subprocess.run(
            _claude_headless_command(prompt_text, model_profile=model_profile),
            cwd=str(project_root),
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
    except subprocess.TimeoutExpired:
        _record_headless_cost(
            project_root,
            executor="claude",
            raw_output="",
            model_profile=model_profile,
            task_kind=task_kind,
            receipt_id=receipt_id,
        )
        print(
            f"[!] Claude headless execution timed out after {timeout_sec}s",
            file=sys.stderr,
        )
        return 124
    raw_output = proc.stdout or ""
    _write_raw_output_if_requested(raw_output)
    _record_headless_cost(
        project_root,
        executor="claude",
        raw_output=raw_output,
        model_profile=model_profile,
        task_kind=task_kind,
        receipt_id=receipt_id,
    )
    if proc.stdout.strip():
        print(proc.stdout.strip())
    if proc.returncode != 0 and proc.stderr.strip():
        print(proc.stderr.strip(), file=sys.stderr)
    return int(proc.returncode)


def run_headless_executor_once(
    *,
    executor: str,
    prompt: str,
    project_root: str | Path,
    timeout_sec: int | float,
    sandbox_mode: str = "workspace-write",
) -> dict[str, Any]:
    """Run exactly one selected provider without fallback or retry."""
    root = Path(project_root)
    timeout = timeout_sec
    cost_log = root / ".omc" / "cost_log.jsonl"
    receipt_id = f"headless-{uuid.uuid4().hex}"
    stdout = io.StringIO()
    stderr = io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        if executor == "codex":
            returncode = _run_codex_headless(
                root,
                prompt,
                timeout_sec=timeout,
                task_kind="task",
                allow_fallback=False,
                receipt_id=receipt_id,
                sandbox_mode=sandbox_mode,
            )
        elif executor == "gemini":
            if sandbox_mode != "workspace-write":
                raise ValueError("read-only sandbox is only supported by the Codex executor")
            returncode = _run_gemini_headless(
                root,
                prompt,
                timeout_sec=timeout,
                task_kind="task",
                receipt_id=receipt_id,
            )
        elif executor == "claude":
            if sandbox_mode != "workspace-write":
                raise ValueError("read-only sandbox is only supported by the Codex executor")
            returncode = _run_claude_headless(
                root,
                prompt,
                timeout_sec=timeout,
                task_kind="task",
                receipt_id=receipt_id,
            )
        else:
            raise ValueError("unsupported executor")
    output = "".join((stdout.getvalue(), stderr.getvalue()))
    result: dict[str, Any] = {"returncode": returncode, "output": output}
    try:
        with cost_log.open("r", encoding="utf-8") as log_file:
            entries = [
                json.loads(line)
                for line in log_file
                if line.strip()
            ]
        entry = next(
            (
                candidate
                for candidate in reversed(entries)
                if isinstance(candidate, dict)
                and candidate.get("session_id") == receipt_id
            ),
            None,
        )
        if isinstance(entry, dict):
            input_tokens = entry.get("input_tokens")
            output_tokens = entry.get("output_tokens")
            if (
                isinstance(input_tokens, int)
                and not isinstance(input_tokens, bool)
                and input_tokens >= 0
                and isinstance(output_tokens, int)
                and not isinstance(output_tokens, bool)
                and output_tokens >= 0
            ):
                result["token_usage"] = {
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "total_tokens": input_tokens + output_tokens,
                }
    except (OSError, UnicodeError, json.JSONDecodeError):
        pass
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description="Execute an OMC-composed prompt with Codex/Gemini/Claude.")
    ap.add_argument("--target", type=Path, default=Path.cwd(), help="Project root.")
    ap.add_argument("--prompt-file", type=Path, required=True, help="Composed prompt markdown file.")
    ap.add_argument(
        "--executor",
        choices=["auto", "codex", "gemini", "claude"],
        default="auto",
        help="LLM CLI executor.",
    )
    ap.add_argument(
        "--execution-mode",
        choices=["interactive", "headless"],
        default="interactive",
        help="Use TUI handoff or non-interactive script mode.",
    )
    ap.add_argument(
        "--sandbox-mode",
        choices=["workspace-write", "read-only"],
        default="workspace-write",
        help="Codex filesystem sandbox for headless execution.",
    )
    ap.add_argument(
        "--disable-fallback",
        action="store_true",
        help="Do not fall back to another provider when Codex headless execution fails.",
    )
    ap.add_argument(
        "--timeout-sec",
        type=int,
        default=int(os.environ.get("OMC_EXEC_TIMEOUT_SEC", _DEFAULT_HEADLESS_TIMEOUT_SEC)),
        help="Timeout for headless execution mode.",
    )
    ap.add_argument('--strict-workspace', action='store_true',
                    help='단일 승인 작업: 임시 폴더 쓰기와 자동 로그인·provider fallback 금지')
    ap.add_argument('--codex-model', default=None, help='명시적으로 승인한 Codex 모델; 전역 프로필은 변경하지 않음')
    ap.add_argument(
        "--fresh-context",
        action="store_true",
        help="이전 세션 컨텍스트 없이 새 격리 컨텍스트로 실행 (critique/review 에이전트 격리용).",
    )
    ap.add_argument(
        "--model-profile",
        choices=sorted(_MODEL_PROFILES),
        default=None,
        help="Optional explicit model profile override.",
    )
    ap.add_argument(
        "--task-kind",
        choices=["task", "plan", "review", "investigate", "ship"],
        default="task",
        help="Task kind hint for model profile routing (default: task).",
    )
    ap.add_argument(
        "--touched-files",
        nargs="*",
        default=[],
        metavar="FILE",
        help="Files touched by this task — used for model profile escalation.",
    )
    args = ap.parse_args()

    project_root = omc_utils.project_root(args.target)
    prompt_path = args.prompt_file.resolve()
    if not prompt_path.is_file():
        ap.error("프롬프트 파일을 찾을 수 없습니다.")
    raw_prompt = prompt_path.read_text(encoding="utf-8")
    if not raw_prompt.strip():
        ap.error("빈 프롬프트로 실행기를 호출할 수 없습니다.")

    executor = _detect_executor(args.executor)
    if (args.strict_workspace or args.codex_model) and (executor != 'codex' or args.execution_mode != 'headless'):
        print('[!] strict-workspace는 Codex headless에서만 지원합니다.')
        return 2
    if args.execution_mode == "interactive" and not _is_tty_available():
        args.execution_mode = "headless"
    if args.fresh_context:
        # critique/review 에이전트 격리: 환경변수로 전달 (executor별 처리)
        os.environ["OMC_FRESH_CONTEXT"] = "1"
    prompt_text = _adapt_prompt_for_executor(
        raw_prompt,
        executor=executor,
    )
    resolved_routing = resolve_task_routing(
        task_kind=args.task_kind,
        request_text=prompt_text,
        touched_files=args.touched_files,
        retry_count=0,
        review_severity=None,
    )
    model_profile = args.model_profile or resolved_routing["model_profile"]

    if executor == "codex":
        if not Path(_resolve_codex_binary()).exists() and shutil.which(_resolve_codex_binary()) is None:
            print(f"codex CLI not found. Prompt preserved at: {prompt_path}")
            return 127

        # 1. Auth Check & Auto Login
        if not _check_codex_auth():
            if args.strict_workspace:
                print('[!] 단일 승인 실행의 Codex 인증이 없습니다. 자동 로그인하지 않습니다.')
                return 1
            print("\n[!] Codex authentication failed. Attempting login...")
            try:
                subprocess.run([_resolve_codex_binary(), "login"], check=True)
                print("[+] Login successful.\n")
            except subprocess.CalledProcessError:
                print("[-] Login failed or cancelled.")
                return 1

        if args.execution_mode == "headless":
            headless_kwargs = {
                "timeout_sec": args.timeout_sec,
                "model_profile": model_profile,
                "task_kind": args.task_kind,
            }
            if args.disable_fallback:
                headless_kwargs["allow_fallback"] = False
            if args.strict_workspace:
                headless_kwargs.update(strict_workspace=True, allow_fallback=False)
            if args.codex_model:
                headless_kwargs.update(model_override=args.codex_model, allow_fallback=False)
            if args.sandbox_mode != "workspace-write":
                headless_kwargs["sandbox_mode"] = args.sandbox_mode
            return _run_codex_headless(project_root, prompt_text, **headless_kwargs)

        # 2. Transition to Interactive CLI (TUI)
        # We use subprocess.run without capturing to hand over the terminal (TTY)
        print(f"🧭 Launching Codex CLI for {project_root.name}...")
        cmd = _codex_interactive_command(project_root, prompt_text)
        proc = subprocess.run(cmd, check=False)

        if proc.returncode != 0:
            print(f"\n[!] Codex CLI exited with code {proc.returncode}")
            print(f"Prompt preserved at: {prompt_path}")
        return int(proc.returncode)

    if executor == "gemini":
        if args.sandbox_mode != "workspace-write":
            print("read-only sandbox is only supported by the Codex executor", file=sys.stderr)
            return 2
        if not shutil.which("gemini"):
            print(f"gemini CLI not found. Prompt preserved at: {prompt_path}")
            return 127
        if args.execution_mode == "headless":
            return _run_gemini_headless(
                project_root,
                prompt_text,
                timeout_sec=args.timeout_sec,
                model_profile=model_profile,
                task_kind=args.task_kind,
            )
        proc = subprocess.run(_gemini_command(prompt_text), cwd=str(project_root), check=False)
        return int(proc.returncode)

    if args.sandbox_mode != "workspace-write":
        print("read-only sandbox is only supported by the Codex executor", file=sys.stderr)
        return 2
    if not shutil.which("claude"):
        print(f"claude CLI not found. Prompt preserved at: {prompt_path}")
        return 127

    if args.execution_mode == "headless":
        return _run_claude_headless(
            project_root,
            prompt_text,
            timeout_sec=args.timeout_sec,
            model_profile=model_profile,
            task_kind=args.task_kind,
        )

    proc = subprocess.run(_claude_interactive_command(prompt_text), cwd=str(project_root), check=False)
    return int(proc.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
