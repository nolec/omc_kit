#!/usr/bin/env python3
"""
omc_autopilot.py — 멀티 LLM 자율 루프 (옵트인)

구조화된 태스크 파일(.omc/tasks/*.json)을 읽어 스텝을 순차 실행합니다.
각 스텝은 omc_exec.py를 경유해 Codex / Gemini / Claude 중 하나로 위임됩니다.
실패 시 max_retries 내 자동 재시도하며, 결과는 .omc/state/autopilot/에 저장됩니다.

태스크 파일 포맷 (.omc/tasks/<name>.json):
  {
    "id": "feat-login",
    "title": "설명",
    "executor": "auto",          // auto | codex | gemini | claude
    "max_retries": 2,            // 스텝 실패 시 재시도 횟수 (기본 1)
    "steps": [
      {
        "id": "s1",
        "title": "스텝 제목 (선택)",
        "prompt": "LLM에 전달할 프롬프트",
        "depends_on": [],         // 이 스텝 이전에 완료돼야 할 step id 목록
        "timeout_sec": 120        // 스텝별 타임아웃 (기본 120)
      }
    ]
  }

사용:
  python3 scripts/omc_autopilot.py run --task .omc/tasks/feat-login.json [--target .]
  python3 scripts/omc_autopilot.py new --id feat-login --title "설명" [--target .]
  python3 scripts/omc_autopilot.py status [--target .]
  python3 scripts/omc_autopilot.py status --task-id feat-login [--target .]
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import math
import os
import signal
import tempfile
import subprocess
import sys
import re
import shlex
import textwrap
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
if __name__ == "__main__":
    from omc_source_hash import automation_available
    if not automation_available(Path(__file__).resolve().parents[1]):
        print("Autopilot requires --with-omc-autopilot or --with-research-tasks.", file=sys.stderr)
        raise SystemExit(2)

import omc_utils
import omc_cost
import omc_exec
import omc_output_contract as omc_output
import omc_codex_output_readability as codex_readability
import omc_autopilot_safe as autopilot_safe
import omc_autopilot_workspace as autopilot_workspace
import omc_autopilot_workflow as autopilot_workflow
import omc_mission
import omc_orchestrator
from omc_decision_input import (
    build_next_priority_surface_input,
    build_run_overview_followup_input,
    resolve_next_priority,
    resolve_next_priority_from_input,
    resolve_run_overview_followup_from_input,
)

_TASKS_DIR = ".omc/tasks"
_AUTOPILOT_STATE_DIR = ".omc/state/autopilot"
_DEFAULT_TIMEOUT_SEC = 120
_DEFAULT_MAX_RETRIES = 1
_DEFAULT_STATUS_LIMIT = 20
_POLICY_WARNED_KEYS: set[str] = set()
_COMPATIBILITY_WARNED_COMMANDS: set[str] = set()

_KNOWN_TASK_KINDS = {"task", "plan", "review", "investigate", "ship"}
_KNOWN_COMPLEXITY = {"low", "medium", "high"}
_KNOWN_COMPLEXITY_CLASSES = {"single_task", "needs_plan", "needs_delegation"}


def _retry_allowed(step: dict, runtime: dict | None, *, attempt: int, max_retries: int) -> bool:
    if attempt > max_retries:
        return False
    failure_category = (runtime or {}).get("failure_category")
    if failure_category == "network_unavailable":
        return False
    if step.get("retry_on_timeout") is False and failure_category == "timeout":
        return False
    return True


def _decode_process_output(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value or "")


def _expected_observed_delta(task: dict) -> int:
    values = []
    task_value = task.get("expected_observed_delta")
    if isinstance(task_value, int) and not isinstance(task_value, bool):
        values.append(task_value)
    for step in task.get("steps", []):
        value = step.get("expected_observed_delta")
        if isinstance(value, int) and not isinstance(value, bool):
            values.append(value)
    return max(values or [0])


def _validate_step_output(step: dict, output: str) -> dict | None:
    limit = step.get("max_output_chars")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
        return None
    if len(output) <= limit:
        return None
    return {
        "label": "output_limit",
        "ok": False,
        "output": f"output length {len(output)} exceeds max_output_chars={limit}",
    }


def _resolve_observed_source_id(root: Path, selector: str) -> str | None:
    if selector != "latest_completed_observed_run":
        return None
    candidates = []
    for result_path in (root / ".omc" / "runs").glob("*/result.json"):
        try:
            payload = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if payload.get("status") != "completed":
            continue
        if _run_record_is_simulated(payload) or payload.get("dataset_excluded_from_readiness") is True:
            continue
        source_type = str(payload.get("benchmark_source_type") or "")
        if source_type not in {"observed_request", "observed_output"}:
            continue
        candidates.append(
            (
                str(payload.get("finished_at") or ""),
                result_path.parent.name,
            )
        )
    if not candidates:
        return None
    return max(candidates)[1]


def _validate_step_artifact(root: Path, step: dict) -> dict | None:
    output_path = str(step.get("output_path") or "").strip()
    if not output_path:
        return None
    root_resolved = root.resolve()
    target = (root / output_path).resolve()
    if root_resolved not in target.parents:
        return {"label": "artifact_path", "ok": False, "output": "output_path가 프로젝트 밖을 가리킵니다"}
    if not target.exists():
        return {"label": "artifact_missing", "ok": False, "output": f"artifact 없음: {output_path}"}
    limit = step.get("artifact_max_output_chars")
    if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0:
        try:
            length = len(target.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            return {"label": "artifact_read", "ok": False, "output": f"artifact 읽기 실패: {exc}"}
        if length > limit:
            return {
                "label": "artifact_output_limit",
                "ok": False,
                "output": f"artifact length {length} exceeds artifact_max_output_chars={limit}",
            }
    required_keys = step.get("artifact_required_keys") or []
    if required_keys:
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return {"label": "artifact_json", "ok": False, "output": f"artifact JSON 읽기 실패: {exc}"}
        if not isinstance(payload, dict) or any(key not in payload for key in required_keys):
            return {"label": "artifact_required_keys", "ok": False, "output": "artifact 필수 키 누락"}
    return None


def _extract_complexity_class(output: str) -> dict[str, str]:
    """Extract the strict complexity marker emitted by read-only analysis steps."""
    text = str(output or "")
    class_match = re.search(r"^\s*분류\s*:\s*`?([a-z_]+)`?\s*$", text, re.MULTILINE)
    reason_match = re.search(r"^\s*근거\s*:\s*(.+?)\s*$", text, re.MULTILINE)
    complexity_class = class_match.group(1) if class_match else ""
    reason = reason_match.group(1).strip() if reason_match else ""
    if complexity_class not in _KNOWN_COMPLEXITY_CLASSES or not reason:
        if complexity_class and complexity_class not in _KNOWN_COMPLEXITY_CLASSES:
            fallback_reason = f"unsupported complexity class: {complexity_class}"
        else:
            fallback_reason = "complexity classification marker missing or incomplete"
        return {"complexity_class": "ambiguous", "complexity_reason": fallback_reason}
    return {"complexity_class": complexity_class, "complexity_reason": reason}


_KNOWN_RISK = {"low", "medium", "high"}
_KNOWN_PROFILES = {"mini_default", "mini_high", "full_default"}
_KNOWN_ESCALATION_POLICIES = {"default", "conservative", "aggressive"}


def _load_allowed_git_subcommands(root: Path) -> set[str]:
    """Return read-only git subcommands allowed for expect checks.

    Policy can only narrow this set. It cannot expand beyond built-in safe commands.
    """
    default = {"status", "diff", "log", "rev-parse", "show", "branch", "remote"}
    policy_env = os.environ.get("OMC_POLICY_PATH")
    policy_path = Path(policy_env) if policy_env else (root / ".omc" / "policy.json")
    try:
        data = json.loads(policy_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except Exception as exc:
        warn_key = f"{policy_path}:{exc.__class__.__name__}:{exc}"
        if warn_key not in _POLICY_WARNED_KEYS:
            print(f"[AUTOPILOT] policy parse failed: {policy_path} ({exc})")
            _POLICY_WARNED_KEYS.add(warn_key)
        return default
    values = (
        data.get("autopilot", {}).get("allowed_git_subcommands")
        if isinstance(data, dict)
        else None
    )
    if not isinstance(values, list):
        return default
    normalized = {str(v).strip() for v in values if str(v).strip()}
    if not normalized:
        return default
    return default.intersection(normalized)


def _load_allowed_commands(root: Path) -> tuple[set[str], bool]:
    """Load allowlisted expect commands from policy.

    Returns:
      (commands, from_policy)
      - commands: effective allowlist
      - from_policy: True when policy explicitly set allowed_commands
    """
    default = {"pytest", "npm", "npx", "pnpm", "yarn", "uv", "git", "make", "echo", "true", "false"}
    policy_env = os.environ.get("OMC_POLICY_PATH")
    policy_path = Path(policy_env) if policy_env else (root / ".omc" / "policy.json")
    try:
      data = json.loads(policy_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
      return default, False
    except Exception as exc:
      warn_key = f"{policy_path}:{exc.__class__.__name__}:{exc}"
      if warn_key not in _POLICY_WARNED_KEYS:
          print(f"[AUTOPILOT] policy parse failed: {policy_path} ({exc})")
          _POLICY_WARNED_KEYS.add(warn_key)
      return default, False

    values = data.get("autopilot", {}).get("allowed_commands") if isinstance(data, dict) else None
    if not isinstance(values, list):
      return default, False
    normalized = {str(v).strip() for v in values if str(v).strip()}
    if not normalized:
      return default, True
    return default.union(normalized), True


def _resolve_expect_argv(cmd: str, allowed_commands: set[str]) -> tuple[list[str] | None, str | None]:
    """Parse expect command and return validated argv.

    Supports direct safe commands only.
    """
    if _contains_disallowed_shell_operator(cmd):
        return None, "허용되지 않은 셸 연산자가 포함되어 실행이 차단되었습니다."
    try:
        argv = shlex.split(cmd)
    except ValueError as exc:
        return None, f"[ERROR] 명령 파싱 실패: {exc}"
    if not argv:
        return None, "[ERROR] 빈 커맨드"

    if argv[0] not in allowed_commands:
        return None, f"허용되지 않은 커맨드: {argv[0]}"
    return argv, None


def _warn_expect_compatibility(cmd: str, policy_defined: bool) -> None:
    """Warn once for blocked legacy commands when policy extension is not configured."""
    if policy_defined:
        return
    try:
        argv = shlex.split(cmd)
    except ValueError:
        return
    if not argv:
        return
    compat_commands = {"python", "python3", "bash", "sh", "node"}
    name = argv[0]
    if name not in compat_commands or name in _COMPATIBILITY_WARNED_COMMANDS:
        return
    print(f"[AUTOPILOT] compatibility warning: '{name}' is blocked by default. "
          "Set .omc/policy.json autopilot.allowed_commands to opt in.")
    _COMPATIBILITY_WARNED_COMMANDS.add(name)


def _contains_disallowed_shell_operator(cmd: str) -> bool:
    """Return True when shell operators appear as executable tokens.

    Policy:
    - Block operator tokens (`;`, `&&`, `||`, `|`, `>`, `<`, `` ` ``) that
      could alter command flow or piping.
    - Allow literal characters inside quoted arguments such as:
      `pytest -k "^foo$"` or `python3 -c 'print("a|b")'`.
    """
    lexer = shlex.shlex(cmd, posix=True, punctuation_chars=";&|><`")
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        return True
    disallowed_tokens = {";", "&&", "||", "|", ">", ">>", "<", "<<", "`"}
    return any(token in disallowed_tokens for token in tokens)


def _normalize_step_metadata(step: dict) -> dict[str, object]:
    step_id = str(step.get("id", "")).strip().lower()
    explicit_task_kind = str(step.get("task_kind", "")).strip().lower()
    inferred_task_kind = step_id if step_id in _KNOWN_TASK_KINDS else "task"
    task_kind = explicit_task_kind if explicit_task_kind in _KNOWN_TASK_KINDS else inferred_task_kind

    complexity = str(step.get("complexity", "")).strip().lower()
    if complexity not in _KNOWN_COMPLEXITY:
        complexity = "medium"

    risk = str(step.get("risk", "")).strip().lower()
    if risk not in _KNOWN_RISK:
        risk = "medium"

    raw_sensitive_paths = step.get("sensitive_paths")
    if isinstance(raw_sensitive_paths, list):
        sensitive_paths = [str(item).strip() for item in raw_sensitive_paths if isinstance(item, str) and str(item).strip()]
    else:
        sensitive_paths = []

    preferred_profile_raw = str(step.get("preferred_profile", "")).strip().lower()
    preferred_profile = preferred_profile_raw if preferred_profile_raw in _KNOWN_PROFILES else None

    escalation_policy = str(step.get("escalation_policy", "")).strip().lower()
    if escalation_policy not in _KNOWN_ESCALATION_POLICIES:
        escalation_policy = "default"

    complexity_class_required = bool(step.get("complexity_class_required") is True)

    return {
        "task_kind": task_kind,
        "complexity": complexity,
        "risk": risk,
        "sensitive_paths": sensitive_paths,
        "preferred_profile": preferred_profile,
        "escalation_policy": escalation_policy,
        "complexity_class_required": complexity_class_required,
    }


def _read_env_int(name: str, default: int, minimum: int = 1) -> int:
    """Read integer environment variable with deterministic fallback."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        print(f"[AUTOPILOT] 잘못된 {name}='{raw}', 기본값 {default} 사용")
        return default
    if value < minimum:
        print(f"[AUTOPILOT] {name}는 {minimum} 이상이어야 합니다. 기본값 {default} 사용")
        return default
    return value


# ---------------------------------------------------------------------------
# 내부 유틸
# ---------------------------------------------------------------------------

def _now() -> str:
    return datetime.utcnow().strftime("%Y-%m-%dT%H%M%SZ")


def _state_path(root: Path, task_id: str) -> Path:
    d = root / _AUTOPILOT_STATE_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{task_id}.json"


def _load_state(root: Path, task_id: str) -> dict:
    p = _state_path(root, task_id)
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"task_id": task_id, "status": "pending", "steps": {}}


def _save_state(root: Path, task_id: str, state: dict) -> None:
    target = _state_path(root, task_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w",
        suffix=".tmp",
        prefix=f"{task_id}.",
        dir=str(target.parent),
        delete=False,
        encoding="utf-8",
    ) as tf:
        tf.write(json.dumps(state, ensure_ascii=False, indent=2))
        tf.flush()
        os.fsync(tf.fileno())
        temp_path = tf.name
    os.replace(temp_path, target)


def _recover_running_task_state_for_restart(state: dict) -> dict:
    """Convert only stale running task state into a fresh rerun baseline.

    A previous autopilot invocation may exit before it writes pipeline result or
    terminal status, leaving only the task state file in `running`. When a user
    explicitly reruns the same task, keep an audit trace but reset task-level
    timestamps so the new invocation is not reported as the old stale run.
    """
    if str(state.get("status") or "").lower() != "running":
        return state

    pid = state.get("pid")
    pid_state = _is_pid_running(pid if isinstance(pid, int) else None)
    if pid_state is True:
        raise RuntimeError(f"task already running with live pid: {pid}")
    if pid_state is None:
        raise RuntimeError(f"task running state exists but pid liveness is unknown: {pid}")
    stale_reason = (
        f"dead pid before re-run: {pid}"
        if isinstance(pid, int) and pid > 0
        else "missing pid before re-run"
    )

    recovered_at = _now()
    steps = state.get("steps")
    if not isinstance(steps, dict):
        steps = {}

    for step_state in steps.values():
        if isinstance(step_state, dict) and str(step_state.get("status") or "").lower() == "running":
            step_state["status"] = "hold"
            step_state["stale_reason"] = stale_reason

    steps["stale_recovery"] = {
        "status": "auto_hold",
        "reason": stale_reason,
        "recovered_at": recovered_at,
    }
    state["steps"] = steps
    state["previous_status"] = "running"
    state["stale_reason"] = stale_reason
    state["started_at"] = recovered_at
    state["finished_at"] = None
    return state


def _safe_current_branch(root: Path) -> str:
    try:
        proc = subprocess.run(
            ["git", "branch", "--show-current"],
            cwd=str(root),
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except Exception:
        return "-"
    branch = (proc.stdout or "").strip()
    return branch or "-"


def _step_state_is_simulated(step_state: object) -> bool:
    if not isinstance(step_state, dict):
        return False
    if step_state.get("simulated") is True:
        return True
    last_output = str(step_state.get("last_output") or "")
    return "[DRY-RUN]" in last_output


def _state_is_simulated(state: object) -> bool:
    if not isinstance(state, dict):
        return False
    if state.get("simulated") is True:
        return True
    steps = state.get("steps")
    if isinstance(steps, dict) and steps:
        return all(_step_state_is_simulated(step_state) for step_state in steps.values())
    return False


def _format_status_label(status: object, *, simulated: bool) -> str:
    label = str(status or "?")
    if simulated and label == "completed":
        return "completed (dry-run)"
    return label


def _run_record_is_simulated(record: object) -> bool:
    if not isinstance(record, dict):
        return False
    if record.get("simulated") is True or record.get("dry_run") is True:
        return True
    steps = record.get("steps")
    if isinstance(steps, dict) and steps:
        for step_state in steps.values():
            if _step_state_is_simulated(step_state):
                return True
    return False


def _staged_files(root: Path) -> list[str]:
    try:
        cp = subprocess.run(
            ["git", "diff", "--staged", "--name-only"],
            cwd=str(root),
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return []
    if cp.returncode != 0:
        return []
    return [line.strip() for line in cp.stdout.splitlines() if line.strip()]


def _detect_executor(preferred: str) -> str:
    import shutil
    if preferred and preferred != "auto":
        normalized = preferred.strip().lower()
        if normalized == "cursor":
            normalized = "codex"
        if normalized not in {"codex", "gemini", "claude"}:
            raise RuntimeError(f"executor not supported: {preferred}")
        if not shutil.which(normalized):
            raise RuntimeError(f"executor not found: {normalized}")
        return normalized
    env_choice = os.environ.get("OMC_EXECUTOR", "").strip().lower()
    if env_choice in {"codex", "gemini", "claude"}:
        if not shutil.which(env_choice):
            raise RuntimeError(f"executor not found: {env_choice}")
        return env_choice
    for exe in ("codex", "gemini", "claude"):
        if shutil.which(exe):
            return exe
    raise RuntimeError("executor not found: install one of codex/gemini/claude or set OMC_EXECUTOR")


def _resolve_order(steps: list[dict]) -> list[dict]:
    """의존성(depends_on)을 고려한 토폴로지 정렬."""
    id_map = {s["id"]: s for s in steps}
    visited: set[str] = set()
    visiting: set[str] = set()
    order: list[dict] = []

    def visit(step_id: str) -> None:
        if step_id not in id_map:
            raise ValueError(f"unknown dependency: {step_id}")
        if step_id in visited:
            return
        if step_id in visiting:
            raise ValueError(f"cycle detected at step: {step_id}")
        visiting.add(step_id)
        for dep in id_map.get(step_id, {}).get("depends_on", []):
            visit(dep)
        visiting.remove(step_id)
        visited.add(step_id)
        order.append(id_map[step_id])

    for s in steps:
        visit(s["id"])
    return order


# ---------------------------------------------------------------------------
# expect 검증 (하네스 패턴)
# ---------------------------------------------------------------------------

def _run_expect_checks(
    root: Path,
    expect: dict,
    *,
    dry_run: bool = False,
) -> list[dict]:
    """expect 설정에 따라 검증 커맨드를 실행합니다.

    expect 포맷:
      {
        "files": ["src/Login.tsx", "src/Login.test.tsx"],
        "checks": [
          {"cmd": "npx jest Login --passWithNoTests", "label": "테스트", "timeout_sec": 60},
          {"cmd": "npx tsc --noEmit", "label": "타입 체크"}
        ]
      }

    Returns:
        [{"label": ..., "ok": bool, "output": ...}, ...] — 각 검증 결과
    """
    results: list[dict] = []

    # 파일 존재 체크
    for file_path in expect.get("files", []):
        target = root / file_path
        ok = dry_run or target.exists()
        results.append({
            "label": f"file_exists: {file_path}",
            "ok": ok,
            "output": "" if ok else f"파일 없음: {target}",
        })

    allowed_commands, policy_commands_defined = _load_allowed_commands(root)
    allowed_git_subcommands = _load_allowed_git_subcommands(root)

    # 셸 커맨드 체크
    for check in expect.get("checks", []):
        cmd = check.get("cmd", "").strip()
        label = check.get("label", cmd[:40])
        if not isinstance(label, str) or not label.strip():
            label = cmd[:40]
        timeout = int(check.get("timeout_sec", 60))

        if not cmd:
            continue

        if dry_run:
            results.append({"label": label, "ok": True, "output": "[DRY-RUN]"})
            continue

        argv, parse_error = _resolve_expect_argv(cmd, allowed_commands)
        if parse_error:
            _warn_expect_compatibility(cmd, policy_commands_defined)
            results.append({"label": label, "ok": False, "output": parse_error})
            continue
        assert argv is not None
        if argv[0] == "git":
            if len(argv) < 2 or argv[1] not in allowed_git_subcommands:
                results.append({"label": label, "ok": False, "output": "허용되지 않은 git 서브커맨드"})
                continue
            if argv[1] == "remote":
                # read-only remote 조회만 허용: git remote, git remote -v, git remote --verbose
                if len(argv) == 2:
                    pass
                elif len(argv) == 3 and argv[2] in {"-v", "--verbose"}:
                    pass
                else:
                    results.append({"label": label, "ok": False, "output": "허용되지 않은 git remote 인자"})
                    continue

        try:
            proc = subprocess.run(
                argv,
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            ok = proc.returncode == 0
            output = ((proc.stdout or "") + (proc.stderr or "")).strip()
            # Only classify a direct Python script entrypoint that was absent;
            # exit 2 alone also represents ordinary test/argument failures.
            missing_file = (
                proc.returncode == 2
                and re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", Path(argv[0]).name, re.IGNORECASE) is not None
                and len(argv) > 1 and not argv[1].startswith("-")
                and not (root / argv[1]).exists()
                and "can't open file" in (proc.stderr or "")
                and "[Errno 2]" in (proc.stderr or "")
            )
            result = {"label": label, "ok": ok, "output": output[:500], "command": cmd, "argv": argv, "stdout": proc.stdout or "", "stderr": proc.stderr or "", "exit_code": proc.returncode, "execution_status": "unavailable" if missing_file else "executed"}
            if missing_file:
                result["reason_code"] = "missing_verification_file"
            results.append(result)
        except subprocess.TimeoutExpired:
            results.append({"label": label, "ok": False, "output": "[ERROR] 타임아웃", "command": cmd, "exit_code": None, "execution_status": "timeout"})
        except Exception as exc:
            results.append({"label": label, "ok": False, "output": f"[ERROR] {exc}", "command": cmd, "exit_code": None, "execution_status": "unavailable"})

    # Compare the original streams, never the display-truncated output.
    if not dry_run:
        import omc_quality_gate as quality_gate
        configured = [c for c in expect.get("checks", []) if c.get("cmd", "").strip()]
        command_results = results[len(expect.get("files", [])):]
        gates = []
        invalid_metadata = []
        for index, (check, result) in enumerate(zip(configured, command_results)):
            invalid = any(key in check and (not isinstance(check[key], str) or not check[key].strip())
                          for key in ("id", "label"))
            invalid_metadata.append(invalid)
            gate_id = f"invalid-check-{index}" if invalid else check.get("id") or check.get("label") or check["cmd"]
            gates.append({"id": gate_id,
                          "argv": result.get("argv"),
                          "status": "passed" if result["ok"] else "failed",
                          "returncode": result.get("exit_code"),
                          "stdout": result.get("stdout"), "stderr": result.get("stderr"),
                          "execution_status": result.get("execution_status"),
                          "reason": result.get("reason_code")})
        diagnosis = quality_gate.diagnose_failures(root, {"gates": gates})
        failed_rows = iter(diagnosis["gates"])
        for gate, result, invalid in zip(gates, command_results, invalid_metadata):
            if gate["status"] == "passed":
                continue
            row = dict(next(failed_rows))
            if invalid:
                row.update(classification="unknown", label="구분 불가", reason="invalid_diagnostic_metadata")
            if row["classification"] == "existing":
                action = "확인된 기존 실패를 해결하고 필수 검증을 다시 실행하세요."
            elif row["classification"] == "new":
                action = "이번 변경과 달라진 실패를 조사·수정한 뒤 필수 검증을 다시 실행하세요."
            elif result.get("reason_code") == "missing_verification_file":
                action = "검증 파일 경로·파일 존재를 확인하고 필수 검증을 다시 실행하세요."
            elif invalid:
                action = "검증 ID·label을 유효한 문자열로 수정하고 필수 검증을 다시 실행하세요."
            else:
                action = "기준 기록·실행 환경·검증 출력을 확인하고 필수 검증을 다시 실행하세요."
            row["remaining_action"] = action
            result["diagnosis"] = row
    return results


def _build_retry_prompt(
    original_prompt: str,
    attempt: int,
    failures: list[dict] | None = None,
    *,
    prev_verdict: str | None = None,
    prev_issues: str | None = None,
) -> str:
    """이전 시도 실패 컨텍스트 및/또는 직전 verdict를 프롬프트 앞에 주입합니다.

    - failures: 구체적 실패 목록 (기존 task retry 방식)
    - prev_verdict: critique/review 루프의 직전 VERDICT 값
    - prev_issues: 직전 critique가 지적한 이슈 텍스트 (재시도 시 맥락 제공)
    """
    # 내부 sentinel/object가 문자열화되어 사용자 프롬프트로 유출되는 것을 방지한다.
    safe_prev_verdict = prev_verdict.strip() if isinstance(prev_verdict, str) else ""
    if not failures and not safe_prev_verdict and not prev_issues:
        return original_prompt

    lines: list[str] = []

    if safe_prev_verdict:
        lines += [
            f"[재시도 {attempt}회차] 직전 VERDICT: {safe_prev_verdict}.",
            "이 판정을 극복하기 위해 다른 관점으로 재검토하세요.",
            "",
        ]

    if prev_issues:
        lines += [
            "[이전 critique 지적 사항 — 이 이슈들이 해소됐는지 반드시 확인하세요]",
            prev_issues,
            "",
        ]

    if failures:
        lines += [
            f"[이전 시도 {attempt}회 실패 — 아래 문제를 반드시 해결하세요]",
            "",
        ]
        for f in failures:
            lines.append(f"- {f['label']}: FAIL")
            if f.get("output"):
                snippet = "\n".join(f["output"].splitlines()[:5])
                lines.append(f"  출력: {snippet}")
        lines += ["", "위 문제를 해결하면서 아래 작업을 수행하세요:", ""]

    lines.append(original_prompt)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 스텝 실행
# ---------------------------------------------------------------------------

def _resolve_cost_model(executor: str, model_profile: str) -> str:
    normalized_executor = executor.strip().lower()
    normalized_profile = model_profile.strip().lower()
    if normalized_executor == "codex":
        settings = omc_exec._resolve_codex_profile_settings(normalized_profile)
        return str(settings.get("model") or "")
    if normalized_executor == "gemini":
        return omc_exec._GEMINI_MODEL_MAP.get(normalized_profile, "")
    if normalized_executor == "claude":
        return omc_exec._CLAUDE_MODEL_MAP.get(normalized_profile, "")
    return ""


def _extract_cost_info(executor: str, stdout: str, *, model_profile: str = "mini_default") -> dict | None:
    try:
        usage = omc_cost._parse_llm_usage(executor, stdout)
        if usage is None:
            # Gemini CLI -p --output-format json 형식: stats.models.*.tokens
            usage = _parse_gemini_cli_stats(stdout)
        if usage is None:
            return None
        cost_model = _resolve_cost_model(executor, model_profile)
        cost = None
        if omc_cost._supports_cost_estimation(executor, cost_model):
            cost = omc_cost._estimate_cost_usd(usage, cost_model)
        return {"token_usage": usage, "cost_estimate": cost}
    except Exception as exc:
        print(f"[COST] 파싱 실패 (무시됨): {exc}", file=sys.stderr)
        return None


def _parse_gemini_cli_stats(stdout: str) -> dict | None:
    try:
        data = json.loads(stdout)
        models = (data.get("stats") or {}).get("models") or {}
        total_input = total_output = 0
        for model_stats in models.values():
            tokens = model_stats.get("tokens") or {}
            total_input += int(tokens.get("prompt") or tokens.get("input") or 0)
            total_output += int(tokens.get("candidates") or 0)
        if total_input or total_output:
            return {
                "input_tokens": total_input,
                "output_tokens": total_output,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
            }
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
        pass
    return None


def _run_step(
    root: Path,
    step: dict,
    *,
    executor: str,
    timeout_sec: int,
    prompt_override: str | None = None,
    isolated: bool = False,
) -> tuple[int, str, dict | None, dict | None]:
    """omc_exec.py를 통해 스텝 프롬프트를 실행합니다.

    Args:
        isolated: True이면 fresh context로 실행합니다. 기본값은 False입니다.

    Returns:
        (returncode, output_text, cost_info, step_runtime)
    """
    exec_script = Path(__file__).resolve().parent / "omc_exec.py"
    if not exec_script.exists():
        return 1, f"[ERROR] omc_exec.py 없음: {exec_script}", None

    prompt = (prompt_override or step.get("prompt", "")).strip()
    if not prompt:
        return 1, "[ERROR] 스텝에 prompt가 없습니다.", None

    step_id = str(step.get("id", "")).strip().lower()
    metadata = _normalize_step_metadata(step)
    task_kind = str(metadata["task_kind"])
    retry_count = 2 if "retry" in step_id else 0
    routing = omc_exec.resolve_task_routing(
        task_kind=task_kind,
        request_text=prompt,
        retry_count=retry_count,
        complexity=str(metadata["complexity"]),
        risk=str(metadata["risk"]),
        sensitive_paths=list(metadata["sensitive_paths"]),
        preferred_profile=str(metadata["preferred_profile"]) if metadata["preferred_profile"] is not None else None,
        ambiguity_level=str(step.get("ambiguity_level") or "low"),
        failure_cost=str(step.get("failure_cost") or "medium"),
        operator_goal=str(step.get("operator_goal") or "balance"),
        scope_fixed=bool(step.get("scope_fixed") is not False),
    )
    task_kind = routing["task_kind"]
    model_profile = routing["model_profile"]
    routing_policy = routing["routing_policy"]
    routing_reason_codes = list(routing.get("routing_reason_codes") or [])
    routing_reason_summary = str(routing.get("routing_reason_summary") or "").strip()
    started_at = _now()
    started_monotonic = time.monotonic()

    def build_step_runtime(*, finished_at: str | None = None, failed_at: str | None = None) -> dict:
        step_runtime = {
            "executor": executor,
            "task_kind": task_kind,
            "domain": str(step.get("domain") or "unknown").strip() or "unknown",
            "model_profile": model_profile,
            "routing_policy": routing_policy,
            "policy_profile": str(routing.get("recommended_policy_profile") or "balanced"),
            "routing_reason_codes": routing_reason_codes,
            "routing_reason_summary": routing_reason_summary,
            "recommended_next_skill": str(routing.get("recommended_next_skill") or task_kind),
            "recommended_policy_profile": str(routing.get("recommended_policy_profile") or "balanced"),
            "policy_reason_summary": str(routing.get("policy_reason_summary") or "").strip(),
            "policy_confidence": str(routing.get("policy_confidence") or "low"),
            "user_selection_needed": bool(routing.get("user_selection_needed")),
            "auto_execution_allowed": bool(routing.get("auto_execution_allowed") is True),
            "comparison_id": str(step.get("comparison_id") or "").strip(),
            "variant": str(step.get("variant") or "").strip(),
            "environment_fingerprint": os.environ.get("OMC_ENVIRONMENT_FINGERPRINT", "").strip(),
            "elapsed_ms": int((time.monotonic() - started_monotonic) * 1000),
            "duration_ms": int((time.monotonic() - started_monotonic) * 1000),
            "started_at": started_at,
            "provider_call_count": 1,
            "tool_call_count": None,
            "tool_call_measurement_status": "unavailable",
            "timeout_sec": timeout_sec,
        }
        if finished_at:
            step_runtime["finished_at"] = finished_at
        if failed_at:
            step_runtime["failed_at"] = failed_at
        skill_path = step.get("skill_path")
        if isinstance(skill_path, list) and all(isinstance(item, str) and item.strip() for item in skill_path):
            step_runtime["skill_path"] = [item.strip() for item in skill_path]
            step_runtime["skill_count"] = len(skill_path)
        elif isinstance(step.get("skill_count"), (int, float)) and not isinstance(step.get("skill_count"), bool):
            step_runtime["skill_count"] = int(step["skill_count"])
        return step_runtime

    prompt_file = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            suffix=".md",
            prefix="omc_run_step_",
            delete=False,
            encoding="utf-8",
        ) as tf:
            tf.write(prompt)
            prompt_file = tf.name
        with tempfile.NamedTemporaryFile(
            mode="w",
            suffix=".json",
            prefix="omc_run_step_raw_",
            delete=False,
            encoding="utf-8",
        ) as raw_tf:
            raw_output_file = raw_tf.name

        cmd = [
            sys.executable,
            str(exec_script),
            "--target", str(root),
            "--prompt-file", str(prompt_file),
            "--executor", executor,
            "--model-profile", model_profile,
            "--execution-mode", "headless",
            "--timeout-sec", str(timeout_sec),
            "--task-kind", task_kind,
        ]
        if isolated:
            cmd.append("--fresh-context")

        env = os.environ.copy()
        env["OMC_RAW_OUTPUT_FILE"] = raw_output_file
        proc = subprocess.run(
            cmd,
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=timeout_sec + 30,
            env=env,
        )
        output = (proc.stdout or "") + (proc.stderr or "")
        raw_output = ""
        try:
            raw_output = Path(raw_output_file).read_text(encoding="utf-8")
        except OSError:
            raw_output = ""
        cost_info = _extract_cost_info(
            executor,
            raw_output or (proc.stdout or ""),
            model_profile=model_profile,
        )
        finished_at = _now()
        step_runtime = build_step_runtime(finished_at=finished_at)
        if (
            int(proc.returncode) == omc_exec.HEADLESS_NETWORK_UNAVAILABLE_EXIT_CODE
            or "dns unavailable" in output.lower()
        ):
            step_runtime.update(
                {
                    "failure_category": "network_unavailable",
                    "provider_exit_status": int(proc.returncode),
                }
            )
        return int(proc.returncode), output.strip(), cost_info, step_runtime
    except subprocess.TimeoutExpired as exc:
        partial_output = "\n".join(
            part.strip()
            for part in (_decode_process_output(exc.stdout), _decode_process_output(exc.stderr))
            if part.strip()
        )[:2000]
        output = "[ERROR] 타임아웃 초과"
        if partial_output:
            output = f"{output}\n{partial_output}"
        step_runtime = build_step_runtime(failed_at=_now())
        step_runtime.update(
            {
                "failure_category": "timeout",
                "provider_exit_status": "timeout",
                "partial_output": partial_output,
                "cost_metadata_status": "unavailable_due_timeout",
            }
        )
        return 1, output, None, step_runtime
    except Exception as exc:
        return 1, f"[ERROR] 실행 예외: {exc}", None, build_step_runtime(failed_at=_now())
    finally:
        if prompt_file:
            try:
                Path(prompt_file).unlink()
            except OSError:
                pass
        if "raw_output_file" in locals() and raw_output_file:
            try:
                Path(raw_output_file).unlink()
            except OSError:
                pass


def _collect_overview_run_records(root: Path) -> list[dict]:
    run_records: list[dict] = []
    seen_fingerprints: set[str] = set()

    current_path = root / _PIPELINE_RESULT_PATH
    if current_path.exists():
        try:
            current_data = json.loads(current_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            current_data = None
        if isinstance(current_data, dict):
            seen_fingerprints.add(_overview_run_fingerprint(current_data))
            run_records.append(current_data)

    runs_dir = root / _RUNS_DIR
    if runs_dir.exists():
        run_dirs = sorted(runs_dir.iterdir(), reverse=True)
        for d in run_dirs:
            result_path = d / "result.json"
            if not result_path.exists():
                continue
            try:
                data = json.loads(result_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            fingerprint = _overview_run_fingerprint(data)
            if fingerprint in seen_fingerprints:
                continue
            seen_fingerprints.add(fingerprint)
            run_records.append(data)

    return run_records


def _build_execution_metrics(state: dict) -> dict[str, object]:
    """Aggregate durable timing, attempt, call, and token metrics."""
    started = _parse_pipeline_timestamp(state.get("started_at"))
    finished = _parse_pipeline_timestamp(state.get("finished_at"))
    incomplete = state.get("status") != "completed" or finished is None
    duration_ms = (
        int((finished - started).total_seconds() * 1000)
        if started is not None and finished is not None
        else None
    )
    if isinstance(state.get("execution_duration_ms"), (int, float)) and not incomplete:
        duration_ms = int(state["execution_duration_ms"])
    attempt_count = 0
    provider_call_count = 0
    input_tokens = 0
    output_tokens = 0
    for step in (state.get("steps") or {}).values():
        if not isinstance(step, dict):
            continue
        attempts = step.get("attempts")
        if not isinstance(attempts, list):
            attempts = [step] if step.get("attempt") else []
        attempt_count += len(attempts)
        for attempt in attempts:
            if not isinstance(attempt, dict):
                continue
            provider_call_count += int(attempt.get("provider_call_count") or 0)
            usage = attempt.get("token_usage")
            if isinstance(usage, dict):
                input_tokens += int(usage.get("input_tokens") or 0)
                output_tokens += int(usage.get("output_tokens") or 0)
    return {
        "duration_ms": duration_ms,
        "incomplete": incomplete,
        "attempt_count": attempt_count,
        "retry_count": max(0, attempt_count - 1),
        "provider_call_count": provider_call_count,
        "tool_call_count": None,
        "tool_call_measurement_status": "unavailable",
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
    }


def _build_task_run_result(
    *,
    root: Path,
    task: dict,
    state: dict,
    executor: str,
) -> dict[str, object]:
    result: dict[str, object] = {
        "task_id": str(task.get("id") or state.get("task_id") or "").strip(),
        "instruction": str(
            task.get("instruction") or task.get("prompt") or task.get("title") or ""
        ).strip(),
        "mode": str(task.get("mode") or state.get("mode") or "task").strip(),
        "status": str(state.get("status") or "unknown"),
        "branch": _safe_current_branch(root),
        "executor": executor,
        "started_at": state.get("started_at"),
        "finished_at": state.get("finished_at"),
        "simulated": bool(state.get("simulated") is True),
        "completion_requires_real_runs": bool(state.get("completion_requires_real_runs") is True),
        "steps": state.get("steps", {}),
        "execution_metrics": _build_execution_metrics(state),
    }
    for key in (
        "title",
        "benchmark_source_type",
        "policy_pair",
        "comparison_scope",
        "baseline_response_sample",
        "candidate_response_sample",
        "dataset_excluded_from_readiness",
        "operational_validation_stage",
        "operational_validation_goal",
    ):
        value = task.get(key)
        if value not in (None, ""):
            result[key] = value
    delegation_cases = task.get("delegation_cases")
    if isinstance(delegation_cases, list):
        observed_cases = []
        for case in delegation_cases:
            if isinstance(case, dict):
                observed_cases.append(
                    omc_orchestrator.build_delegation_observed_record(case)
                )
            else:
                observed_cases.append(
                    {
                        "source_type": "delegation_observed",
                        "case_id": "unknown_case",
                        "evidence_status": "rejected",
                        "rejection_reason": "invalid_delegation_case",
                        "recommendation_only": True,
                        "execution_allowed": False,
                        "children": [],
                        "handoffs": [],
                    }
                )
        result["delegation_observed"] = observed_cases
    else:
        delegation_case = task.get("delegation_case")
        if isinstance(delegation_case, dict):
            result["delegation_observed"] = (
                omc_orchestrator.build_delegation_observed_record(delegation_case)
            )
    delegation_shadow = task.get("delegation_shadow")
    if isinstance(delegation_shadow, dict):
        result["delegation_shadow"] = (
            omc_orchestrator.build_delegation_shadow_record(delegation_shadow)
        )
    return result


# ---------------------------------------------------------------------------
# 커맨드: run
# ---------------------------------------------------------------------------

def _verification_status(results: list[dict]) -> str:
    if any(r.get("execution_status") in {"timeout", "unavailable"} for r in results):
        return "unavailable"
    return "passed" if all(r.get("ok") for r in results) else "failed"


def _model_report_verdict(output: str) -> str | None:
    """Decode provider envelopes for reporting only, never for admission."""
    # OMC's plain review headings are not JSON arrays. Keep malformed
    # provider envelopes fail-closed instead of falling back for every '['.
    if re.match(r"\[(?:치명|중대|경미|제안|확인 필요)\]", output.lstrip()):
        return _grep_verdict(output)
    if output.lstrip().startswith(("{", "[")):
        try:
            payload = json.loads(output)
        except json.JSONDecodeError:
            return None
        if not isinstance(payload, dict) or not isinstance(payload.get("result"), str):
            return None
        output = payload["result"]
    return _grep_verdict(output)


def _managed_final_report(state: dict, steps: list[dict]) -> dict:
    """Project executor evidence; a model verdict is never task admission."""
    report = {"status": "simulated" if state.get("simulated") else state.get("status", "unknown"), "steps": {}}
    for step in steps:
        ss = state.get("steps", {}).get(step["id"], {})
        evidence = ss.get("verification")
        if not isinstance(evidence, dict):
            evidence = {"status": "unknown", "checks": []}
            if ss.get("status") in {"blocked", "waiting_approval"} or ss.get("simulated"):
                evidence["status"] = "not_run"
        report["steps"][step["id"]] = {
            "status": ss.get("status", "unknown"),
            "attempt": ss.get("attempt"),
            "verification": evidence["status"],
            "checks": evidence.get("checks", []),
            "model_verdict": ss.get("model_verdict"),
            "failure_details": ss.get("failure_details", []),
            "blocked_by": ss.get("blocked_by"),
            "failure_category": ss.get("report_failure_category"),
            "timeout_sec": ss.get("report_timeout_sec"),
            "remaining_checks": (
                [str(c.get("command") or c.get("label")) for c in evidence.get("checks", []) if not c.get("ok")]
                if evidence.get("checks") else
                [f"file_exists: {f}" for f in (step.get("expect") or {}).get("files", [])]
                + [c.get("cmd", "") for c in (step.get("expect") or {}).get("checks", []) if c.get("cmd")]
            ) if evidence["status"] != "passed" else [],
        }
    return report


def _print_managed_report(report: dict) -> None:
    print(f"[AUTOPILOT REPORT] status={report['status']}")
    for sid, row in report["steps"].items():
        print(f"  {sid}: status={row['status']} attempt={row['attempt']} verification={row['verification']}")
        print("    검증 사실 (실행기 수집)")
        if row["blocked_by"]:
            print(f"    blocked_by={row['blocked_by']}")
        if row["failure_category"]:
            print(f"    failure_category={row['failure_category']} timeout_sec={row['timeout_sec']}")
        for check in row["checks"]:
            exit_code = check.get("exit_code")
            print(f"    {check.get('command') or check.get('label')}: exit={exit_code if exit_code is not None else '미수집'} ok={check.get('ok')}")
            for stream in ("stdout", "stderr"):
                value = check.get(stream)
                rendered = "미수집" if value is None else "출력 없음" if value == "" else json.dumps(value, ensure_ascii=False)
                print(f"      {stream}={rendered}")
            if check.get("diagnosis"):
                diagnosis = check["diagnosis"]
                print(f"      classification={diagnosis['classification']} · {diagnosis['label']}")
                print(f"      reason={diagnosis['reason']}")
                print(f"      남은 조치: {diagnosis['remaining_action']}")
            if check.get("reason_code"):
                print(f"      reason_code={check['reason_code']}")
            if not check.get("ok") and check.get("output") and check.get("stdout") is None and check.get("stderr") is None:
                print(f"      실행기 메시지: {check['output'][:500]}")
        for check in row["remaining_checks"]:
            print(f"    remaining: {check}")
        for failure in row["failure_details"]:
            if failure.get("label") == "LLM 실행 실패":
                print("    reason: LLM 실행 실패 (검증 미실행)")
            else:
                print(f"    reason: {failure.get('label')}: {failure.get('output', '')[:300]}")
        if row["model_verdict"]:
            print("    AI 판정 (참고용; 검증 사실 아님)")
            print(f"    model_verdict={row['model_verdict']} (reference only)")
        for failure in row["failure_details"]:
            if failure.get("label") == "LLM 실행 실패" and failure.get("output"):
                print("    AI 실행 실패 응답 (참고용; 검증 사실 아님)")
                print(f"      response={json.dumps(failure['output'], ensure_ascii=False)}")


def _recovery_binding(root: Path, task: dict, state: dict, step_id: str, evidence: Path) -> dict:
    evidence_bytes = evidence.read_bytes()
    payload = json.loads(evidence_bytes.decode("utf-8"))
    if not isinstance(payload, dict) or payload.get("judgment") != "not_executed" or not all(
        isinstance(payload.get(k), str) and payload[k].strip() for k in ("execution_id", "source", "checked_at")
    ):
        raise ValueError("recovery_evidence_invalid")
    from datetime import datetime
    checked_at = datetime.fromisoformat(payload["checked_at"].replace("Z", "+00:00"))
    if checked_at.tzinfo is None:
        raise ValueError("recovery_evidence_time_invalid")
    return {"root": str(root.resolve()), "task_id": task["id"], "task_sha256": autopilot_workflow.task_spec_sha256(task),
            "state_sha256": hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest(),
            "step_id": step_id, "evidence_path": str(evidence.resolve()),
            "evidence_sha256": hashlib.sha256(evidence_bytes).hexdigest()}


def _task_execution_lock(root: Path, task_id: str):
    from contextlib import contextmanager
    import fcntl
    @contextmanager
    def locked():
        path = root / ".omc/state/autopilot/locks" / (hashlib.sha256(task_id.encode()).hexdigest() + ".lock")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("task_execution_locked")
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
    return locked()


def _recovery_preflight(root: Path, task: dict, state: dict, step_id: str) -> None:
    if not isinstance(state, dict) or not isinstance(state.get("steps"), dict) or not all(isinstance(v, dict) for v in state["steps"].values()):
        raise ValueError("recovery_state_invalid")
    if autopilot_workflow.validate_task_spec(task):
        raise ValueError("recovery_task_invalid")
    if state.get("task_spec_sha256") != autopilot_workflow.task_spec_sha256(task):
        raise ValueError("recovery_task_changed")
    if not state.get("stale_reason") or state.get("status") != "manual_reconciliation_required":
        raise ValueError("recovery_state_not_reconciled")
    if state.get("recovery_intent"):
        raise ValueError("recovery_intent_already_consumed")
    steps = state.get("steps", {})
    selected = next((step for step in task["steps"] if step["id"] == step_id), None)
    if selected is None or steps.get(step_id, {}).get("status") != "hold":
        raise ValueError("recovery_step_not_held")
    if any(v.get("status") in {"hold", "running"} for k, v in steps.items() if k != step_id and isinstance(v, dict)):
        raise ValueError("recovery_other_uncertain_step")
    for step in _resolve_order(task["steps"]):
        recorded = steps.get(step["id"], {})
        if recorded.get("status") == "completed":
            predecessors = [steps.get(dep, {}).get("completion_receipt", {}).get("receipt_sha256") for dep in step.get("depends_on", [])]
            digest, error = autopilot_workflow.validate_completion_artifact(root, step)
            receipt = recorded.get("completion_receipt")
            if error or not all(predecessors) or not autopilot_workflow.completion_receipt_valid(receipt, task=task, step=step, predecessor_receipts=predecessors) or receipt.get("artifact_sha256") != digest:
                raise ValueError("recovery_completed_receipt_invalid")
    if any(steps.get(dep, {}).get("status") != "completed" for dep in selected.get("depends_on", [])):
        raise ValueError("recovery_dependency_incomplete")
    if not autopilot_workflow.approval_receipt_valid(root, task=task, step=selected):
        raise ValueError("recovery_original_approval_missing")
    if selected.get("expect_only") or selected.get("isolated"):
        raise ValueError("recovery_step_mode_unsupported")


def cmd_recovery_approve(root: Path, task_file: Path, step_id: str, evidence: Path, reviewer: str, confirm_not_executed: bool) -> int:
    try:
        task = json.loads(task_file.read_text(encoding="utf-8"))
        with _task_execution_lock(root, str(task["id"])):
            state = _load_state(root, str(task["id"]))
            previous_intent = state.get("recovery_intent")
            if previous_intent:
                state = _recover_running_task_state_for_restart(state)
                if state.get("steps", {}).get(step_id, {}).get("status") != "hold":
                    raise ValueError("recovery_new_uncertain_round_required")
                state.setdefault("recovery_history", []).append(previous_intent)
                state.pop("recovery_intent")
                state["status"] = "manual_reconciliation_required"
                state["recovery_round_at"] = _now()
            _recovery_preflight(root, task, state, step_id)
            if not confirm_not_executed or not reviewer.strip():
                raise ValueError("recovery_human_confirmation_required")
            binding = _recovery_binding(root, task, state, step_id, evidence)
            if previous_intent:
                _save_state(root, str(task["id"]), state)
            receipt = {"schema_version": "omc-recovery-approval/v1", "binding": binding, "reviewer": reviewer, "approved_at": _now()}
            path = root / ".omc/state/autopilot/recovery-approvals" / (str(task["id"]) + ".json")
            autopilot_workflow._atomic_write_json(path, receipt)
            print(f"[RECOVERY] 미실행 확인 승인 기록: {step_id}; 원본 단계 승인도 필요합니다.")
            print(f"  단계 상태: {step_id}: 재개 승인 기록됨—아직 실행하지 않음.")
            print(f"  지금 할 일: 원본 단계 승인과 근거를 확인하고 --recovery-step {step_id}로 실행하세요.")
            print(f"  승인된 실행 범위: {step_id} 한 단계. 후속 단계는 자동 실행하지 않습니다.")
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"[RECOVERY] 차단: {exc}")
        return 1


def cmd_run(root: Path, task_file: Path, *, dry_run: bool = False, resume_failed: bool = False, recovery_step: str | None = None, recovery_details: bool = False) -> int:
    try:
        task = json.loads(task_file.read_text(encoding="utf-8"))
        task_id = str(task.get("id") or task_file.stem)
        with _task_execution_lock(root, task_id):
            state = _load_state(root, task_id)
            if recovery_step:
                if dry_run:
                    raise ValueError("recovery_dry_run_unsupported")
                _recovery_preflight(root, task, state, recovery_step)
                path = root / ".omc/state/autopilot/recovery-approvals" / (task_id + ".json")
                receipt = json.loads(path.read_text(encoding="utf-8"))
                binding = receipt.get("binding", {})
                if receipt.get("schema_version") != "omc-recovery-approval/v1" or not receipt.get("reviewer") or binding != _recovery_binding(root, task, state, recovery_step, Path(binding.get("evidence_path", ""))):
                    raise ValueError("recovery_approval_binding_invalid")
                state["recovery_intent"] = {"consumed": True, "step_id": recovery_step, "approval": receipt, "recorded_at": _now()}
                _save_state(root, task_id, state)
                directory_fd = os.open(str(_state_path(root, task_id).parent), os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
                return _cmd_run_locked(root, task_file, recovery_step=recovery_step, task_snapshot=task, state_snapshot=state, recovery_details=recovery_details)
            if state.get("recovery_intent"):
                raise ValueError("recovery_intent_requires_manual_review")
            return _cmd_run_locked(root, task_file, dry_run=dry_run, resume_failed=resume_failed, task_snapshot=task, state_snapshot=state, recovery_details=recovery_details)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"[AUTOPILOT] 차단: {exc}")
        return 1


def _cmd_run_locked(
    root: Path,
    task_file: Path,
    *,
    dry_run: bool = False,
    resume_failed: bool = False,
    recovery_step: str | None = None,
    recovery_details: bool = False,
    task_snapshot: dict | None = None,
    state_snapshot: dict | None = None,
) -> int:
    """Run an autopilot task file and persist step-by-step execution state."""
    if task_snapshot is None and not task_file.exists():
        print(f"[AUTOPILOT] 태스크 파일 없음: {task_file}")
        return 1

    try:
        task = task_snapshot if task_snapshot is not None else json.loads(task_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"[AUTOPILOT] 태스크 파일 파싱 오류: {exc}")
        return 1

    workflow_v2 = task.get("schema_version") == autopilot_workflow.SCHEMA_VERSION
    if workflow_v2:
        workflow_errors = autopilot_workflow.validate_task_spec(task)
        if workflow_errors:
            print(f"[AUTOPILOT] workflow 계약 오류: {', '.join(workflow_errors)}")
            return 1
    task_spec_hash = autopilot_workflow.task_spec_sha256(task) if workflow_v2 else None

    task_id = task.get("id") or task_file.stem
    title = task.get("title", task_id)
    require_clean_scope = bool(task.get("require_clean_scope", False))
    executor_pref = task.get("executor", "auto")
    max_retries = int(task.get("max_retries", _DEFAULT_MAX_RETRIES))
    completion_requires_real_runs = bool(task.get("completion_requires_real_runs") is True)
    effective_resume_failed = resume_failed or bool(task.get("resume_failed") is True)
    steps_raw = task.get("steps", [])

    if not steps_raw:
        print(f"[AUTOPILOT] 스텝이 없습니다: {task_file}")
        return 1

    if require_clean_scope:
        staged_files = _staged_files(root)
        if staged_files:
            preview = ", ".join(staged_files[:3])
            if len(staged_files) > 3:
                preview += f" 외 {len(staged_files) - 3}개"
            print("[AUTOPILOT] clean scope required: 현재 staged 변경이 있어 observed 수집을 시작할 수 없습니다.")
            print(f"             staged: {preview}")
            return 1

    try:
        executor = _detect_executor(executor_pref)
    except RuntimeError as exc:
        print(f"[AUTOPILOT] {exc}")
        return 1
    try:
        steps = _resolve_order(steps_raw)
    except ValueError as exc:
        print(f"[AUTOPILOT] 태스크 의존성 오류: {exc}")
        return 1

    source_run_id = None
    source_selector = str(task.get("source_run_selector") or "").strip()
    if source_selector:
        source_run_id = _resolve_observed_source_id(root, source_selector)
        if not source_run_id:
            print(f"[AUTOPILOT] source selector 결과 없음: {source_selector}")
            return 1

    try:
        state = _recover_running_task_state_for_restart(state_snapshot if state_snapshot is not None else _load_state(root, task_id))
    except RuntimeError as exc:
        print(f"[AUTOPILOT] {exc}")
        return 1

    if workflow_v2:
        recorded_task_hash = state.get("task_spec_sha256")
        if recorded_task_hash and recorded_task_hash != task_spec_hash:
            state["status"] = "failed"
            state["failure_reason"] = "task_spec_hash_mismatch"
            _save_state(root, task_id, state)
            print("[AUTOPILOT] task spec hash mismatch — 기존 상태를 재사용할 수 없습니다.")
            return 1
        if state.get("stale_reason") and not recovery_step:
            state["status"] = "manual_reconciliation_required"
            state["failure_reason"] = "stale_external_execution_requires_reconciliation"
            _save_state(root, task_id, state)
            assessment = autopilot_workflow.recovery_assessment_facts(root, task, state)
            if not recovery_details:
                for line in autopilot_workflow.compact_recovery_summary(
                    task, assessment, record_path=str(_state_path(root, task_id).relative_to(root))
                ):
                    print(line)
                return 1
            print("[AUTOPILOT] 이전 실행의 중단 기록이 남아 있습니다. 중복 실행 방지를 위해 차단합니다.")
            narrative = autopilot_workflow.recovery_narrative(task, assessment)
            for line in narrative[:-1]:
                print("  " + line)
            for fact in assessment:
                requested_step = next(item for item in task['steps'] if item['id'] == fact['step_id'])
                print('  단계 요청 원문: ' + json.dumps(requested_step.get('prompt') or '요청 내용 없음', ensure_ascii=False))
                target = fact['target_path'] or '미지정'
                print(f"  비교 대상 [{fact['name']}]: 현재 파일 {fact['file_path']} → 선언된 목표 파일 {target} (작업 루트: {root})")
                comparison = fact['target_diff']
                if comparison['status'] == 'unavailable':
                    print(f"    변경 요약 불가: {comparison['reason']}")
                for line in comparison['summary_lines']:
                    print("    " + line)
            print("  " + narrative[-1])
            for fact in assessment:
                comparison = fact['target_diff']
                print(f"  상세 차이 [{fact['name']}]—선언된 목표와의 비교: {comparison['reason']}")
                for line in comparison['lines']:
                    print("    " + line)
            print("  차이 검토: 위 현재 내용 → 목표 내용을 확인하세요. 수정·재개는 별도 승인 단계이며 지금은 파일을 바꾸지 않습니다.")
            print("  OMC 확인 결과: " + " / ".join(fact["detail"] for fact in assessment))
            print("  차단 판단: 외부 작업 반영 여부를 확정할 수 없어 재실행을 막았습니다. 로컬 확인 결과만으로 미실행 승인을 만들지 않습니다.")
            recorded_steps = state.get("steps")
            recorded_steps = recorded_steps if isinstance(recorded_steps, dict) else {}
            completed = []
            uncertain = []
            artifacts = []
            diagnostics = []
            stage_labels = []
            for step in steps:
                step_id = str(step.get("id", ""))
                recorded = recorded_steps.get(step_id)
                recorded = recorded if isinstance(recorded, dict) else {}
                if recorded:
                    diagnostic_status = "수집됨" if isinstance(recorded.get("last_output_diagnostics"), dict) and recorded["last_output_diagnostics"] else "미수집"
                    diagnostics.append(f"{step_id}: 실행 응답 진단 {diagnostic_status}")
                if recorded.get("status") == "completed":
                    completed.append(step_id)
                if recorded.get("status") == "running" or (
                    recorded.get("status") == "hold" and recorded.get("stale_reason")
                ):
                    uncertain.append(step_id)
                status = recorded.get("status")
                label = (
                    "기록상 완료" if status == "completed" else
                    "실행 결과 불확실" if step_id in uncertain else
                    "대기—이번 재개에서 실행하지 않음" if status == "pending" else
                    "기록상 실패" if status == "failed" else
                    "확인 불가"
                )
                stage_labels.append(f"{step_id}: {label}")
                completion = step.get("completion")
                if isinstance(completion, dict) and completion.get("output_path"):
                    artifact_path = root / str(completion['output_path'])
                    try:
                        artifact_status = "존재" if artifact_path.is_file() else "없음"
                    except OSError:
                        artifact_status = "확인 불가"
                    artifacts.append(f"{step_id}: {completion['output_path']} [{artifact_status}]")
            display_title = task.get("title")
            display_title = display_title.strip() if isinstance(display_title, str) else ""
            print(f"  확인할 작업: {display_title or '제목 없음'} (작업 ID: {task_id})")
            print("  단계 상태: " + (" / ".join(stage_labels) or "확인 불가"))
            target = ", ".join(uncertain)
            if uncertain:
                print(f"  지금 할 일: {target}의 provider 실행 이력과 외부 결과를 대조하세요. 미실행을 확인하지 못하면 차단 유지.")
            else:
                print("  지금 할 일: 상태 기록에서 확인 불가 단계와 해당 실행을 식별한 뒤 provider 실행 이력과 외부 결과를 대조하세요. 차단 유지.")
            if len(uncertain) == 1:
                print(f"  승인할 실행 범위: 미실행 근거 확인 후 {uncertain[0]} 한 단계만 별도 승인할 수 있습니다. 후속 단계는 자동 실행하지 않습니다.")
            else:
                print("  승인할 실행 범위: 아직 한 단계를 특정할 수 없습니다. 불확실한 실행을 모두 대조해야 하며, 후속 단계는 자동 실행하지 않습니다.")
            print(f"  확인할 OMC 기록: {_state_path(root, task_id).resolve()}")
            print("  외부 실행 기록 위치: OMC에서 확인할 수 없음. 이 작업을 실행한 AI 도구의 대화·실행 내역과 실제 변경 결과를 확인하세요.")
            print("  확인 결과에 따른 행동:")
            print("    실행됨 → 다시 실행하지 마세요. 실제 결과를 확인하고 멈춘 상태를 유지하세요.")
            print("    실행 안 됨 → 미실행 근거를 확인한 사람이 한 단계 재개를 별도 승인해야 합니다. 기록·원본 승인 등 재개 조건도 충족해야 합니다.")
            print("    모름 → 멈춘 상태를 유지하세요. 파일이 없다는 이유만으로 다시 실행하지 마세요.")
            print("  기록상 완료: " + (", ".join(completed) or "확인 불가"))
            print("  기록상 완료는 현재 재검증 완료를 뜻하지 않습니다.")
            print("  실행 결과 불확실: " + (", ".join(uncertain) or "확인 불가"))
            print(f"  상태 기록: {_state_path(root, task_id).relative_to(root)} (작업 루트 기준)")
            print("  완료 산출물 위치(작업 루트 기준): " + (" / ".join(artifacts) or "확인 불가"))
            print("  산출물 존재 여부는 내용 검증이나 완료 판정이 아닙니다.")
            print("  OMC 실행 응답 진단(상태 기록의 steps.<단계>.last_output_diagnostics): " + (" / ".join(diagnostics) or "미수집—별도 확인 필요"))
            print("  실행 응답 진단은 provider의 원본 실행 기록이나 외부 작업 완료 증명이 아닙니다.")
            print("  외부 provider 실행 기록: 미수집—별도 확인 필요 (사용한 provider에서 해당 작업의 실행 이력과 외부 결과 확인)")
            print("  차단 유지 이유: 이전 provider 실행의 완료 여부를 확정하지 못했습니다.")
            print("  1. 상태 기록에서 단계별 상태와 이전 실행 기록을 확인하세요.")
            print("  2. provider의 실행 기록과 외부 작업 결과를 대조해 불확실한 단계가 실행됐는지 확인하세요.")
            print("  3. 근거 산출물을 현재 요구사항과 대조하고, 확인되지 않으면 차단을 유지하세요.")
            print("  자동 재시도하지 않습니다. 상태 삭제나 완료 표시 수정으로 차단을 해제하지 마세요.")
            print("  단일 단계 재개 V0: 해당 실행의 미실행 근거를 확인한 사람이 --recovery-evidence와 --confirm-not-executed로 별도 승인한 뒤 --recovery-step으로 재개하세요. 불명확하면 차단 유지.")
            return 1

    reuse_context = workflow_v2 and not dry_run and any(
        isinstance(value, dict) and value.get("status") == "completed"
        for value in state.get("steps", {}).values()
    )
    displayed_title = title
    if reuse_context:
        displayed_title = ''.join(char if char.isprintable() else ' ' for char in str(title))[:100]
    if not reuse_context:
        print(f"\n[AUTOPILOT] ▶ 태스크 시작: {displayed_title}")
        print(f"           executor={executor}  스텝={len(steps)}개  max_retries={max_retries}")
    if dry_run:
        print("           [DRY-RUN] 실제 실행 없이 계획만 출력합니다.\n")

    state["task_id"] = task_id
    state["task_file"] = str(task_file.relative_to(root)) if task_file.is_relative_to(root) else str(task_file)
    state["title"] = title
    state["executor"] = executor
    state["pid"] = os.getpid()
    state["started_at"] = state.get("started_at") or _now()
    state["status"] = "running"
    state["simulated"] = bool(dry_run)
    state.pop("final_report", None)
    if task_spec_hash:
        state["task_spec_sha256"] = task_spec_hash
    execution_started_monotonic = time.monotonic()
    if "completion_requires_real_runs" in task:
        state["completion_requires_real_runs"] = completion_requires_real_runs
    if "steps" not in state:
        state["steps"] = {}
    if source_run_id:
        state["source_run_id"] = source_run_id
        state["source_run_selector"] = source_selector
    # Persist the task-level running state before any step blocks on external execution.
    _save_state(root, task_id, state)
    observed_count_before: int | None = None
    if completion_requires_real_runs and not dry_run:
        observed_count_before = int(
            _build_overview_kpi_summary(_collect_overview_run_records(root))["observed_sample_count"]
        )

    failed_count = 0
    if recovery_step:
        max_retries = 0

    for step in steps:
        if recovery_step and step["id"] != recovery_step:
            continue
        sid = step["id"]
        step_title = step.get("title", sid)
        timeout_sec = int(step.get("timeout_sec", _DEFAULT_TIMEOUT_SEC))

        # dry-run으로만 완료된 step은 실제 실행에서 다시 돈다.
        existing_step_state = state["steps"].get(sid, {})
        if existing_step_state.get("status") == "completed":
            if workflow_v2 and not dry_run:
                predecessor_receipts = [
                    str(state["steps"][dep]["completion_receipt"]["receipt_sha256"])
                    for dep in step.get("depends_on", [])
                    if isinstance(state["steps"].get(dep), dict)
                    and isinstance(state["steps"][dep].get("completion_receipt"), dict)
                ]
                try:
                    current_artifact_hash, current_artifact_error = (
                        autopilot_workflow.validate_completion_artifact(root, step)
                    )
                except (OSError, RuntimeError):
                    current_artifact_hash, current_artifact_error = None, "completion_artifact_unreadable"
                receipt = existing_step_state.get("completion_receipt")
                if (
                    len(predecessor_receipts) != len(step.get("depends_on", []))
                    or current_artifact_error
                    or not isinstance(receipt, dict)
                    or receipt.get("artifact_sha256") != current_artifact_hash
                    or not autopilot_workflow.completion_receipt_valid(
                        existing_step_state.get("completion_receipt"),
                        task=task,
                        step=step,
                        predecessor_receipts=predecessor_receipts,
                    )
                ):
                    state["status"] = "failed"
                    state["failure_reason"] = "completion_receipt_missing_or_invalid"
                    _save_state(root, task_id, state)
                    issue = autopilot_workflow.completed_reuse_issue(
                        task=task, step=step, recorded=existing_step_state,
                        predecessor_receipts=predecessor_receipts,
                        artifact_hash=current_artifact_hash, artifact_error=current_artifact_error,
                    ) or {'code': 'receipt_invalid', 'label': '완료 기록 손상 또는 작업 불일치'}
                    comparison = autopilot_workflow.verified_target_diff(root, step)
                    for line in autopilot_workflow.completed_reuse_summary(
                        task, step, issue, comparison,
                        record_path=str(_state_path(root, task_id).relative_to(root)), details=recovery_details, recorded=existing_step_state,
                    ):
                        print(line)
                    return 1
            if dry_run or not _step_state_is_simulated(existing_step_state):
                if not workflow_v2 or dry_run or recovery_details:
                    print(f"  [SKIP] {sid}: {step_title} (이미 완료)")
                continue
            print(f"  [REPLAY] {sid}: {step_title} (dry-run 완료 상태라 실제 실행)")

        # 실패 스텝 재실행 정책:
        # - 기본값(False): 이전 실패 상태를 유지(기존 동작)
        # - resume_failed=True 또는 task.resume_failed=True: 이전 실패 스텝 재실행
        if state["steps"].get(sid, {}).get("status") == "failed":
            if not effective_resume_failed:
                print(f"  [SKIP] {sid}: {step_title} (이전 실패 — 재실행 없음)")
                failed_count += 1
                continue
            print(f"  [RETRY] {sid}: {step_title} (이전 실패 스텝 재실행)")

        # depends_on 검사 — 의존 스텝이 completed가 아니면 블록
        blocked = False
        for dep in step.get("depends_on", []):
            if state["steps"].get(dep, {}).get("status") != "completed":
                print(f"  [BLOCK] {sid}: 의존 스텝 '{dep}' 미완료 — 건너뜀")
                state["steps"][sid] = {"status": "blocked", "blocked_by": dep}
                failed_count += 1
                blocked = True
                break

        if blocked:
            _save_state(root, task_id, state)
            continue

        if workflow_v2 and not dry_run and not autopilot_workflow.approval_receipt_valid(
            root, task=task, step=step
        ):
            state["status"] = "waiting_step_approval"
            state["waiting_step_id"] = sid
            state["steps"][sid] = {
                "status": "waiting_approval",
                "approval_gate": step.get("approval_gate"),
            }
            _save_state(root, task_id, state)
            print(f"[AUTOPILOT] ⏸ {sid}: exact payload 승인이 필요합니다.")
            return autopilot_workflow.APPROVAL_REQUIRED_EXIT_CODE

        print(f"\n  [STEP {sid}] {step_title}")
        prompt_preview = textwrap.shorten(step.get("prompt", ""), width=80)
        print(f"  프롬프트: {prompt_preview}")

        expect_cfg = step.get("expect", {})
        if expect_cfg and not dry_run:
            expect_items = (
                expect_cfg.get("files", []) if isinstance(expect_cfg, dict) else []
            )
            checks = (
                expect_cfg.get("checks", []) if isinstance(expect_cfg, dict) else []
            )
            if expect_items or checks:
                print(f"  검증: 파일 {len(expect_items)}개, 커맨드 {len(checks)}개")

        step_state: dict = {
            "status": "running",
            "started_at": _now(),
            "attempt": 0,
            "attempts": [],
        }
        previous_step_state = state["steps"].get(sid, {})
        if isinstance(previous_step_state, dict):
            previous_stale_reason = previous_step_state.get("stale_reason")
            if isinstance(previous_stale_reason, str) and previous_stale_reason.strip():
                step_state["stale_reason"] = previous_stale_reason
        if dry_run:
            step_state["simulated"] = True
        # Persist the step-level running state before handing control to the executor.
        state["steps"][sid] = dict(step_state)
        _save_state(root, task_id, state)

        success = False
        last_failures: list[dict] = []  # 이전 attempt의 expect 실패 목록
        original_prompt = step.get("prompt", "")

        for attempt in range(1, max_retries + 2):
            step_state["attempt"] = attempt
            step_state["expect_results"] = []
            step_state["model_verdict"] = None
            step_state.pop("report_failure_category", None)
            step_state.pop("report_timeout_sec", None)
            configured = bool((step.get("expect") or {}).get("files") or (step.get("expect") or {}).get("checks"))
            step_state["verification"] = {"attempt": attempt, "status": "not_run" if configured or dry_run else "not_configured", "checks": []}

            # 재시도 시 실패 컨텍스트를 프롬프트에 주입
            active_prompt = (
                _build_retry_prompt(original_prompt, attempt - 1, last_failures)
                if last_failures else original_prompt
            )
            if source_run_id:
                active_prompt = f"{active_prompt}\nResolved source_run_id: {source_run_id}"
            # step 복사본에 수정된 프롬프트를 넣어 _run_step에 전달
            step_with_prompt = {**step, "prompt": active_prompt}
            cost_info = None
            step_runtime = None
            completion_snapshot_before = (
                autopilot_workflow.completion_artifact_snapshot(root, step)
                if workflow_v2 and not dry_run
                else None
            )

            if dry_run:
                print(f"  [DRY-RUN] 스텝 실행 시뮬레이션 (attempt {attempt})")
                rc, output = 0, "[DRY-RUN] 시뮬레이션 성공"
            elif bool(step.get("expect_only") is True):
                print(f"  실행 생략 (attempt {attempt}/{max_retries + 1}) — expect_only")
                rc, output, cost_info, step_runtime = 0, "[EXPECT-ONLY] executor skipped", None, None
            else:
                if last_failures:
                    print(f"  재시도 (attempt {attempt}) — 이전 실패 컨텍스트 주입됨")
                else:
                    print(f"  실행 중 (attempt {attempt}/{max_retries + 1})...")
                if workflow_v2:
                    step_state["execution_observation"] = autopilot_workflow.execution_observation(task=task, step=step, attempt=attempt)
                    state.setdefault("execution_attempt_ids", {})[sid] = step_state["execution_observation"]["attempt_id"]
                    step_state["execution_observation_sha256"] = autopilot_workflow.observation_digest(step_state["execution_observation"])
                    state["steps"][sid] = dict(step_state)
                    _save_state(root, task_id, state)
                    directory_fd = os.open(str(_state_path(root, task_id).parent), os.O_RDONLY)
                    try:
                        os.fsync(directory_fd)
                    finally:
                        os.close(directory_fd)
                rc, output, cost_info, step_runtime = _run_step(
                    root,
                    step_with_prompt,
                    executor=executor,
                    timeout_sec=timeout_sec,
                    isolated=bool(step.get("isolated", False)),
                )
                if workflow_v2:
                    step_state["execution_observation"].update(phase="returned", returncode=rc, returned_at=datetime.now(timezone.utc).isoformat())
                    step_state["execution_observation_sha256"] = autopilot_workflow.observation_digest(step_state["execution_observation"])
                    state["steps"][sid] = dict(step_state)
                    _save_state(root, task_id, state)
                if cost_info is not None:
                    step_state["token_usage"] = cost_info["token_usage"]
                    step_state["cost_estimate"] = cost_info["cost_estimate"]
                if step_runtime is not None:
                    runtime_to_store = (
                        autopilot_workflow.sanitize_step_runtime(step_runtime)
                        if workflow_v2
                        else step_runtime
                    )
                    step_state.update(runtime_to_store)

            if rc == 0 and not dry_run:
                step_state["model_verdict"] = _model_report_verdict(output)
            if workflow_v2:
                step_state["last_output_diagnostics"] = (
                    autopilot_workflow.output_diagnostics(output)
                )
            else:
                step_state["last_output"] = output[:2000]
            if bool(step.get("complexity_class_required") is True):
                step_state.update(_extract_complexity_class(output))

            attempt_record = {
                "attempt": attempt,
                "verification": step_state["verification"],
                "status": "completed" if rc == 0 else "failed",
                "started_at": (step_runtime or {}).get("started_at") or step_state["started_at"],
                "finished_at": (step_runtime or {}).get("finished_at") or (step_runtime or {}).get("failed_at") or _now(),
                "duration_ms": int((step_runtime or {}).get("duration_ms") or 0),
                "provider_call_count": int((step_runtime or {}).get("provider_call_count") or 0),
                "tool_call_count": (step_runtime or {}).get("tool_call_count"),
                "tool_call_measurement_status": (step_runtime or {}).get("tool_call_measurement_status", "unavailable"),
                **autopilot_workflow.output_diagnostics(output),
            }
            if cost_info is not None:
                attempt_record["token_usage"] = cost_info["token_usage"]
            step_state["attempts"].append(attempt_record)

            # LLM 실행 자체 실패
            if rc != 0:
                # Reporting metadata must not change the existing retry policy.
                if rc == 124 or (step_runtime or {}).get("failure_category") == "timeout":
                    step_state["report_failure_category"] = "timeout"
                    step_state["report_timeout_sec"] = (step_runtime or {}).get("timeout_sec", timeout_sec)
                last_failures = [{"label": "LLM 실행 실패", "output": output[:300]}]
                print(f"  ❌ LLM 실행 실패 (attempt {attempt}): {output[:150]}")
                if _retry_allowed(step, step_runtime, attempt=attempt, max_retries=max_retries):
                    print("  재시도합니다...")
                else:
                    print("  재시도하지 않습니다 (timeout 정책 또는 retry 한도)")
                    break
                continue

            artifact_failure = _validate_step_artifact(root, step)
            if artifact_failure:
                step_state["artifact_validation"] = artifact_failure
                last_failures = [artifact_failure]
                print(f"  ❌ artifact 검증 실패 (attempt {attempt}): {artifact_failure['output']}")
                if _retry_allowed(step, step_runtime, attempt=attempt, max_retries=max_retries):
                    print("  재시도합니다...")
                else:
                    print("  재시도하지 않습니다 (artifact 정책 또는 retry 한도)")
                    break
                continue

            output_failure = _validate_step_output(step, output)
            if output_failure:
                step_state["output_limit"] = output_failure
                last_failures = [output_failure]
                print(f"  ❌ 출력 제한 초과 (attempt {attempt}): {output_failure['output']}")
                if _retry_allowed(step, step_runtime, attempt=attempt, max_retries=max_retries):
                    print("  재시도합니다...")
                else:
                    print("  재시도하지 않습니다 (timeout 정책 또는 retry 한도)")
                    break
                continue

            required_verdicts = step.get("verdict_required") or []
            if required_verdicts and not step_verdict_allowed(output, list(required_verdicts)):
                verdict = _grep_verdict(output)
                step_state["verdict"] = verdict
                last_failures = [{
                    "label": "허용되지 않은 verdict",
                    "output": f"verdict={verdict or '미감지'}, allowed={required_verdicts}",
                }]
                print(f"  ❌ verdict 검증 실패: {last_failures[0]['output']}")
                if attempt <= max_retries:
                    print("  재시도합니다...")
                continue
            if required_verdicts:
                step_state["verdict"] = _grep_verdict(output)

            # expect 검증
            expect_cfg = step.get("expect") or {}
            if expect_cfg and not dry_run:
                check_results = _run_expect_checks(root, expect_cfg, dry_run=dry_run)
                step_state["expect_results"] = check_results
                step_state["verification"].update({"status": _verification_status(check_results) if check_results else "not_configured", "checks": check_results})
                failures = [r for r in check_results if not r["ok"]]
                if failures:
                    last_failures = failures
                    fail_labels = ", ".join(f["label"] for f in failures)
                    print(f"  ❌ expect 검증 실패 (attempt {attempt}): {fail_labels}")
                    for f in failures:
                        if f.get("output"):
                            print(f"     {f['label']}: {f['output'][:100]}")
                    if attempt <= max_retries:
                        print("  재시도합니다...")
                    continue
                else:
                    print(f"  ✅ expect 검증 통과 ({len(check_results)}개)")

            if workflow_v2 and not dry_run:
                artifact_sha256, completion_error = autopilot_workflow.validate_completion_artifact(root, step)
                completion_snapshot_after = autopilot_workflow.completion_artifact_snapshot(root, step)
                if completion_error is None and completion_snapshot_after == completion_snapshot_before:
                    completion_error = "completion_artifact_unchanged"
                if completion_error:
                    last_failures = [{"label": "completion receipt", "output": completion_error}]
                    step_state["completion_error"] = completion_error
                    print(f"  ❌ completion 검증 실패: {completion_error}")
                    if attempt <= max_retries:
                        continue
                    break
                predecessor_receipts = [
                    str(state["steps"][dep]["completion_receipt"]["receipt_sha256"])
                    for dep in step.get("depends_on", [])
                ]
                step_state["completion_receipt"] = autopilot_workflow.build_completion_receipt(
                    task=task,
                    step=step,
                    artifact_sha256=str(artifact_sha256),
                    predecessor_receipts=predecessor_receipts,
                )

            step_state["status"] = "completed"
            step_state["completed_at"] = _now()
            print(f"  ✅ 완료 (attempt {attempt})")
            success = True
            break

        if not success:
            step_state["status"] = "failed"
            step_state["failed_at"] = _now()
            failed_count += 1
            print(f"  [FAIL] {sid}: {max_retries + 1}번 시도 후 실패")

        step_state["failure_details"] = (
            [{"label": f.get("label"), **autopilot_workflow.output_diagnostics(str(f.get("output", "")))} for f in last_failures]
            if workflow_v2 and not success else last_failures if not success else []
        )
        state["steps"][sid] = step_state
        _save_state(root, task_id, state)

    # 최종 상태 기록
    all_done = all(
        state["steps"].get(s["id"], {}).get("status") == "completed"
        for s in steps
    )
    if recovery_step:
        state["recovery_intent"]["outcome"] = state["steps"].get(recovery_step, {}).get("status")
    state["status"] = "completed" if all_done else "failed"
    state["finished_at"] = _now()
    state["execution_duration_ms"] = int(
        (time.monotonic() - execution_started_monotonic) * 1000
    )
    if recovery_step:
        state["status"] = "manual_reconciliation_required"
        state["finished_at"] = _now()
        _save_state(root, task_id, state)
        print(f"[RECOVERY] 선택 단계 {recovery_step}: {state['recovery_intent']['outcome']}; 후속 자동 실행 없음. 새 대조 전 차단 유지.")
        outcome_label = {"completed": "이번 재개 검증 완료", "failed": "이번 재개 실패—결과 대조 필요"}.get(state['recovery_intent']['outcome'], "확인 불가—결과 대조 필요")
        print(f"  단계 상태: {recovery_step}: {outcome_label}")
        print("  지금 할 일: 선택 단계의 실행 결과와 산출물을 대조하세요. 전체 작업 완료를 뜻하지 않으며 차단을 유지합니다.")
        print(f"  승인된 실행 범위: {recovery_step} 한 단계. 후속 단계는 자동 실행하지 않습니다.")
        return 0 if state["recovery_intent"]["outcome"] == "completed" else 1
    if all_done and not dry_run:
        run_result = _build_task_run_result(root=root, task=task, state=state, executor=executor)
        _save_pipeline_result(root, run_result)
        if completion_requires_real_runs and observed_count_before is not None:
            observed_count_after = int(
                _build_overview_kpi_summary(_collect_overview_run_records(root))["observed_sample_count"]
            )
            expected_delta = _expected_observed_delta(task)
            observed_delta = observed_count_after - observed_count_before
            if observed_delta < max(expected_delta, 1):
                all_done = False
                state["status"] = "failed"
                state["observed_count_before"] = observed_count_before
                state["observed_count_after"] = observed_count_after
                state["expected_observed_delta"] = expected_delta
                state["failure_reason"] = (
                    "expected_observed_delta_unsatisfied"
                    if expected_delta
                    else "completion_requires_real_runs_unsatisfied"
                )
                state["finished_at"] = _now()
                run_result["status"] = "failed"
                run_result["failure_category"] = state["failure_reason"]
                run_result["observed_count_before"] = observed_count_before
                run_result["observed_count_after"] = observed_count_after
                run_result["expected_observed_delta"] = expected_delta
                run_result["next_kpi_blocker"] = "insufficient_observed_samples"
                run_result["readiness_status_line"] = (
                    "not ready: completion requires real observed runs but observed sample count did not increase"
                )
                _save_pipeline_result(root, run_result)
    state["final_report"] = _managed_final_report(state, steps)
    _save_state(root, task_id, state)

    print(f"\n[AUTOPILOT] {'✅ 태스크 완료' if all_done else '❌ 태스크 실패'}: {title}")
    print(
        f"           완료={sum(1 for s in state['steps'].values() if s.get('status') == 'completed')}  "
        f"실패/블록={failed_count}"
    )
    print(f"           상태 저장: {_state_path(root, task_id).relative_to(root)}")
    _print_managed_report(state["final_report"])
    return 0 if all_done else 1


# ---------------------------------------------------------------------------
# 커맨드: new
# ---------------------------------------------------------------------------

def cmd_new(root: Path, task_id: str, title: str) -> int:
    """예시 태스크 파일을 생성합니다."""
    tasks_dir = root / _TASKS_DIR
    tasks_dir.mkdir(parents=True, exist_ok=True)
    out = tasks_dir / f"{task_id}.json"

    if out.exists():
        print(f"[AUTOPILOT] 이미 존재합니다: {out.relative_to(root)}")
        return 1

    template = {
        "id": task_id,
        "title": title,
        "executor": "auto",
        "max_retries": 1,
        "steps": [
            {
                "id": "s1",
                "title": "첫 번째 스텝",
                "prompt": "여기에 LLM에 전달할 프롬프트를 작성하세요.",
                "depends_on": [],
                "timeout_sec": 120,
                "expect": {
                    "files": [],
                    "checks": [
                        {"cmd": "echo 'expect 검증 예시 — 실제 커맨드로 교체하세요'", "label": "샘플 체크", "timeout_sec": 10}
                    ]
                },
            },
            {
                "id": "s2",
                "title": "두 번째 스텝",
                "prompt": "s1 결과를 바탕으로 추가 작업을 수행하세요.",
                "depends_on": ["s1"],
                "timeout_sec": 120,
            },
        ],
    }
    out.write_text(json.dumps(template, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[AUTOPILOT] ✅ 태스크 파일 생성: {out.relative_to(root)}")
    print(f"            편집 후 실행: python3 scripts/omc_autopilot.py run --task {out.relative_to(root)}")
    return 0


def cmd_approve(
    root: Path,
    *,
    task_file: Path,
    step_id: str,
    payload_sha256: str,
) -> int:
    """Record an explicit exact-hash approval for one schema-v2 step."""
    try:
        task = json.loads(task_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[AUTOPILOT] 태스크 파일 읽기 실패: {exc}")
        return 1
    errors = autopilot_workflow.validate_task_spec(task)
    if errors:
        print(f"[AUTOPILOT] workflow 계약 오류: {', '.join(errors)}")
        return 1
    step = next((candidate for candidate in task["steps"] if candidate["id"] == step_id), None)
    if not isinstance(step, dict):
        print(f"[AUTOPILOT] 승인 대상 step 없음: {step_id}")
        return 1
    gate = step.get("approval_gate")
    if not isinstance(gate, dict):
        print(f"[AUTOPILOT] approval gate가 없는 step입니다: {step_id}")
        return 1
    if payload_sha256 != gate["payload_sha256"]:
        print("[AUTOPILOT] payload hash가 task spec과 일치하지 않습니다.")
        return 1
    receipt_path = autopilot_workflow.write_approval_receipt(
        root,
        task_id=str(task["id"]),
        task_spec_sha256=autopilot_workflow.task_spec_sha256(task),
        step_id=step_id,
        approval_id=str(gate["approval_id"]),
        payload_sha256=payload_sha256,
    )
    print(f"[AUTOPILOT] approval receipt 기록: {receipt_path.relative_to(root)}")
    return 0


# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 커맨드: pipeline-status
# ---------------------------------------------------------------------------

def _build_step_detail(ss: dict, rich_markup: bool = False) -> str:
    """pipeline-status 전용 — 단계 상세 정보 문자열을 생성한다."""
    parts = []
    if ss.get("output_preview"):
        parts.append(ss["output_preview"])
    if ss.get("verdict"):
        parts.append(f"VERDICT: {ss['verdict']}")
    if ss.get("error_message"):
        err = ss["error_message"]
        parts.append(f"[red]ERR: {err}[/red]" if rich_markup else f"ERR: {err}")
    return "  |  ".join(parts) or "-"


_STEP_ICON = {
    "completed": "✅",
    "failed": "❌",
    "running": "⏳",
    "skipped": "⏭ ",
    "blocked": "🔒",
    "auto_hold": "⏸",
}

_STATUS_ICON_MAP = {
    "completed": "✅",
    "failed": "❌",
    "running": "⏳",
    "aborted": "🛑",
    "canceled": "🚫",
    "cancelled": "🚫",
    "timeout": "⌛",
    "pending": "⏸",
    "paused": "⏸",
    "hold": "⏸",
    "held": "⏸",
    "blocked": "🔒",
    "auto_hold": "⏸",
}
# Backward-compat alias for older tests/callers.
_PIPELINE_STATUS_ICON = _STATUS_ICON_MAP


def _wait_for_pipeline_start_receipt(
    root: Path,
    *,
    expected_pid: int,
    expected_branch: str,
    expected_instruction: str,
    timeout: float,
) -> tuple[bool, str]:
    """Wait until the result file identifies the background launch we just started."""
    result_path = root / _PIPELINE_RESULT_PATH
    deadline = time.monotonic() + timeout
    last_reason = "result file missing"
    expected_instruction = expected_instruction[:200]

    while True:
        if result_path.exists():
            try:
                data = json.loads(result_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                last_reason = f"result file invalid: {exc}"
            else:
                mismatches = []
                if data.get("pid") != expected_pid:
                    mismatches.append(f"pid={data.get('pid')!r}")
                receipt_branch = data.get("requested_branch", data.get("branch"))
                if receipt_branch != expected_branch:
                    mismatches.append(f"requested_branch={receipt_branch!r}")
                if data.get("instruction") != expected_instruction:
                    mismatches.append("instruction mismatch")
                if not mismatches:
                    return True, "matched"
                last_reason = ", ".join(mismatches)

        if time.monotonic() >= deadline:
            return False, last_reason
        time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))


def cmd_pipeline_status(
    root: Path,
    watch: bool = False,
    interval: int = 2,
    recover: bool = False,
    *,
    expected_pid: int | None = None,
    expected_branch: str | None = None,
    expected_instruction: str | None = None,
    wait_start: float = 0,
) -> int:
    """pipeline_run_result.json 기반 파이프라인 진행 상황 출력.

    Args:
        watch: True이면 interval초 간격으로 화면 갱신
        interval: --watch 갱신 주기(초). 1 미만이면 exit 1.
    """
    if watch and interval < 1:
        print("[PIPELINE STATUS] --interval은 1 이상이어야 합니다.", file=sys.stderr)
        return 1
    if wait_start < 0:
        print("[PIPELINE STATUS] --wait-start는 0 이상이어야 합니다.", file=sys.stderr)
        return 1

    expectations = (expected_pid, expected_branch, expected_instruction)
    if any(value is not None for value in expectations):
        if not all(value is not None for value in expectations):
            print(
                "[PIPELINE STATUS] --expect-pid/--expect-branch/--expect-instruction은 함께 필요합니다.",
                file=sys.stderr,
            )
            return 1
        matched, reason = _wait_for_pipeline_start_receipt(
            root,
            expected_pid=expected_pid,
            expected_branch=expected_branch,
            expected_instruction=expected_instruction,
            timeout=wait_start,
        )
        if not matched:
            print(
                f"[PIPELINE STATUS] stale start receipt: 현재 실행을 확인하지 못했습니다 ({reason})",
                file=sys.stderr,
            )
            return 2
    elif wait_start:
        print("[PIPELINE STATUS] --wait-start에는 expect 옵션 3개가 필요합니다.", file=sys.stderr)
        return 1

    if watch:
        _clear = "\033[2J\033[H" if sys.stdout.isatty() else ""
        try:
            while True:
                if _clear:
                    print(_clear, end="")
                # 반환값 1(JSON 파싱 일시 오류)은 silent skip — 다음 tick에 재시도
                _cmd_pipeline_status_once(root, recover=recover)
                time.sleep(interval)
        except KeyboardInterrupt:
            print("\n[PIPELINE STATUS] 모니터링 종료")
            return 0
    return _cmd_pipeline_status_once(root, recover=recover)


def _cmd_pipeline_status_once(root: Path, recover: bool = False) -> int:
    """pipeline_run_result.json 기반 파이프라인 진행 상황 출력."""
    result_path = root / _PIPELINE_RESULT_PATH

    if not result_path.exists():
        print("[PIPELINE STATUS] 파이프라인 실행 기록 없음")
        return 0

    try:
        data = json.loads(result_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        print(f"[PIPELINE STATUS] 결과 파일 손상됨: {result_path} — {e}", file=sys.stderr)
        return 1

    if data.get("status") == "running":
        pid = data.get("pid")
        stale_reason = None
        pid_state_unknown = False
        if isinstance(pid, int):
            pid_running = _is_pid_running(pid)
            if pid_running is False:
                stale_reason = f"pipeline pid not running: {pid}"
            elif pid_running is None:
                pid_state_unknown = True
        else:
            stale_reason = "legacy running record without pid"
        if pid_state_unknown:
            print(f"[PIPELINE STATUS] stale 복구 보류: pid 상태 확인 불가(pid={pid})", file=sys.stderr)
        elif stale_reason:
            if recover:
                data["status"] = "hold"
                data["finished_at"] = _now()
                steps = data.get("steps")
                if isinstance(steps, dict):
                    steps["stale_recovery"] = {
                        "status": "auto_hold",
                        "reason": stale_reason,
                    }
                _save_pipeline_result(root, data)
            else:
                # 상태 조회는 read-only 유지: 자동 상태 변조 금지
                print(f"[PIPELINE STATUS] stale 감지(수동 복구 필요): {stale_reason}", file=sys.stderr)

    try:
        from rich.console import Console
        from rich.table import Table
        _use_rich = True
    except ImportError:
        _use_rich = False

    status = data.get("status", "?")
    status_icon = _STATUS_ICON_MAP.get(status, "❓")
    print(
        f"\n{status_icon} OMC Pipeline Status  [{status}]  mode={data.get('mode', '?')}\n"
        f"   branch={data.get('branch', '?')}  executor={data.get('executor', '?')}\n"
        f"   started={data.get('started_at', '-')}  finished={data.get('finished_at', '-')}\n"
    )

    steps = data.get("steps", {})
    if not steps:
        print("   (단계 기록 없음)")
        return 0

    if _use_rich:
        console = Console()
        table = Table(show_header=True, header_style="bold")
        table.add_column("단계", style="cyan", min_width=12)
        table.add_column("상태", min_width=10)
        table.add_column("상세", min_width=30)
        for step_name, ss in steps.items():
            s = ss.get("status", "?")
            icon = _STEP_ICON.get(s, "❓")
            table.add_row(step_name, f"{icon} {s}", _build_step_detail(ss, rich_markup=True))
        console.print(table)
    else:
        col_w = max((len(n) for n in steps), default=10) + 2
        print(f"  {'단계':<{col_w}} {'상태':<12} 상세")
        print(f"  {'-'*col_w} {'-'*12} {'-'*30}")
        for step_name, ss in steps.items():
            s = ss.get("status", "?")
            icon = _STEP_ICON.get(s, "❓")
            print(f"  {step_name:<{col_w}} {icon} {s:<10} {_build_step_detail(ss)}")

    print()
    return 0


# ---------------------------------------------------------------------------
# 커맨드: benchmark-report
# ---------------------------------------------------------------------------

def _parse_pipeline_timestamp(value: object) -> datetime | None:
    """Parse ISO-like timestamp to UTC datetime, returning None on invalid input."""
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _build_benchmark_report(data: dict) -> dict:
    """pipeline_run_result.json을 비교 가능한 최소 벤치마크 지표로 변환한다."""
    steps = data.get("steps") or {}
    if not isinstance(steps, dict):
        steps = {}

    started = _parse_pipeline_timestamp(data.get("started_at"))
    finished = _parse_pipeline_timestamp(data.get("finished_at"))
    missing_timestamps = [name for name, parsed in (("started_at", started), ("finished_at", finished)) if parsed is None]
    quality_failures: list[str] = []
    raw_started = data.get("started_at")
    raw_finished = data.get("finished_at")
    if raw_started and started is None:
        quality_failures.append("invalid_started_at")
    elif started is None:
        quality_failures.append("missing_started_at")
    if raw_finished and finished is None:
        quality_failures.append("invalid_finished_at")
    elif finished is None:
        quality_failures.append("missing_finished_at")
    duration_sec = (
        int((finished - started).total_seconds())
        if started is not None and finished is not None
        else None
    )

    total_steps = len(steps)
    completed_steps = sum(1 for step in steps.values() if step.get("status") == "completed")
    failed_statuses = {"blocked", "retry_exhausted", "timeout", "canceled", "paused", "failed", "aborted"}
    failed_steps = sum(
        1
        for step in steps.values()
        if str(step.get("status", "")).startswith("failed")
        or step.get("status") in failed_statuses
    )
    retry_step_count = sum(1 for name in steps if "retry" in name)
    retry_attempt_count = sum(
        max(0, int(step.get("attempt", 1) or 1) - 1)
        for step in steps.values()
        if str(step.get("attempt", "")).isdigit()
    )
    retry_count = retry_step_count + retry_attempt_count
    had_reroute = any(
        str(step.get("decision") or "").strip().lower() == "reroute"
        or bool(str(step.get("reroute_target") or "").strip())
        for step in steps.values()
        if isinstance(step, dict)
    )
    recovered_after_retry = retry_step_count > 0 and data.get("status") == "completed"

    comparison_cases: list[dict[str, object]] = []
    for step in steps.values():
        if not isinstance(step, dict):
            continue
        comparison_id = str(step.get("comparison_id") or "").strip()
        variant = str(step.get("variant") or "").strip()
        if not comparison_id or variant not in {"baseline", "candidate"}:
            continue
        token_usage = step.get("token_usage") or {}
        skill_path = step.get("skill_path")
        raw_skill_count = step.get("skill_count")
        if isinstance(raw_skill_count, (int, float)) and not isinstance(raw_skill_count, bool):
            skill_count = int(raw_skill_count)
        elif isinstance(skill_path, list) and skill_path:
            skill_count = len(skill_path)
        else:
            skill_count = 1
        case: dict[str, object] = {
            "comparison_id": comparison_id,
            "variant": variant,
            "model_profile": str(step.get("model_profile") or ""),
            "skill_count": skill_count,
            "success": step.get("status") == "completed",
        }
        for token_key in ("input_tokens", "output_tokens"):
            token_value = token_usage.get(token_key) if isinstance(token_usage, dict) else None
            if isinstance(token_value, (int, float)) and not isinstance(token_value, bool):
                case[token_key] = token_value
        elapsed_ms = step.get("elapsed_ms")
        if isinstance(elapsed_ms, (int, float)) and not isinstance(elapsed_ms, bool):
            case["elapsed_ms"] = elapsed_ms
        comparison_cases.append(case)

    final_verdict = None
    for step in reversed(list(steps.values())):
        if step.get("verdict"):
            final_verdict = step.get("verdict")
            break

    failure_category = None
    failure_class_breakdown: dict[str, int] = {}
    if data.get("status") != "completed":
        for name, step in steps.items():
            step_status = step.get("status")
            step_is_failure = _step_counts_as_failure(step if isinstance(step, dict) else {})
            if step_is_failure and failure_category is None:
                failure_category = f"{name}:{step_status or 'unknown'}"
            if step_is_failure:
                inferred_failure_class = _infer_failure_class(
                    step_name=str(name),
                    step=step if isinstance(step, dict) else {},
                    run_status=str(data.get("status") or ""),
                )
                if inferred_failure_class:
                    failure_class_breakdown[inferred_failure_class] = (
                        failure_class_breakdown.get(inferred_failure_class, 0) + 1
                    )
        if failure_category is None:
            failure_category = str(data.get("status") or "unknown")

    comparison_pairs: list[dict[str, object]] = []
    grouped_comparison_cases: dict[str, dict[str, dict[str, object]]] = {}
    for case in comparison_cases:
        grouped_comparison_cases.setdefault(str(case["comparison_id"]), {})[str(case["variant"])] = case
    for comparison_id, variants in sorted(grouped_comparison_cases.items()):
        baseline = variants.get("baseline")
        candidate = variants.get("candidate")
        if not baseline or not candidate:
            continue
        pair: dict[str, object] = {
            "comparison_id": comparison_id,
            "baseline_model_profile": baseline.get("model_profile", ""),
            "candidate_model_profile": candidate.get("model_profile", ""),
            "skill_count_delta": int(candidate.get("skill_count", 0)) - int(baseline.get("skill_count", 0)),
            "success_both": bool(baseline.get("success")) and bool(candidate.get("success")),
        }
        for field in ("input_tokens", "output_tokens", "elapsed_ms"):
            if field in baseline and field in candidate:
                pair[f"{field}_delta"] = candidate[field] - baseline[field]
        if "input_tokens_delta" in pair and "output_tokens_delta" in pair:
            pair["total_tokens_delta"] = pair["input_tokens_delta"] + pair["output_tokens_delta"]
        comparison_pairs.append(pair)

    def _avg_pair_field(field: str) -> float | int:
        values = [float(pair[field]) for pair in comparison_pairs if field in pair]
        return sum(values) / len(values) if values else 0

    comparison_pair_summary = {
        "pair_count": len(grouped_comparison_cases),
        "complete_pair_count": len(comparison_pairs),
        "avg_skill_count_delta": _avg_pair_field("skill_count_delta"),
        "avg_total_tokens_delta": _avg_pair_field("total_tokens_delta"),
        "avg_elapsed_ms_delta": _avg_pair_field("elapsed_ms_delta"),
    }

    complete_token_pairs = []
    for step in steps.values():
        usage = step.get("token_usage") if isinstance(step, dict) else None
        if not isinstance(usage, dict):
            continue
        input_value = usage.get("input_tokens")
        output_value = usage.get("output_tokens")
        if (
            isinstance(input_value, (int, float))
            and not isinstance(input_value, bool)
            and isinstance(output_value, (int, float))
            and not isinstance(output_value, bool)
        ):
            complete_token_pairs.append((input_value, output_value))

    input_tokens = (
        int(sum(input_value for input_value, _ in complete_token_pairs))
        if complete_token_pairs
        else None
    )
    output_tokens = (
        int(sum(output_value for _, output_value in complete_token_pairs))
        if complete_token_pairs
        else None
    )
    token_evidence_present = bool(complete_token_pairs)

    return {
        "status": data.get("status"),
        "pipeline_success": data.get("status") == "completed",
        "quality_success": final_verdict in {"APPROVE", "APPROVE WITH NOTES"},
        "mode": data.get("mode"),
        "executor": data.get("executor"),
        "branch": data.get("branch"),
        "operational_validation_stage": data.get("operational_validation_stage"),
        "operational_validation_goal": data.get("operational_validation_goal"),
        "started_at": data.get("started_at"),
        "finished_at": data.get("finished_at"),
        "duration_sec": duration_sec,
        "is_complete": data.get("status") == "completed" and not missing_timestamps,
        "missing_timestamps": missing_timestamps,
        "data_quality_status": quality_failures[0] if quality_failures else "ok",
        "data_quality_failures": quality_failures,
        "total_steps": total_steps,
        "completed_steps": completed_steps,
        "failed_steps": failed_steps,
        "retry_count": retry_count,
        "had_reroute": had_reroute,
        "recovered_after_retry": recovered_after_retry,
        "success_rate": (completed_steps / total_steps) if total_steps else 0,
        "final_verdict": final_verdict,
        "failure_category": failure_category,
        "failure_class_breakdown": failure_class_breakdown,
        "baseline_comparison_status": data.get("baseline_comparison_status"),
        "next_kpi_blocker": data.get("next_kpi_blocker"),
        "readiness_status_line": data.get("readiness_status_line"),
        "baseline_comparison_line": data.get("baseline_comparison_line"),
        "cost_estimate": None,
        "token_usage": None,
        "executor_cost_source": None,
        "total_cost_usd": (
            sum(s.get("cost_estimate") or 0 for s in steps.values() if isinstance(s.get("cost_estimate"), (int, float)))
            if any(isinstance(s.get("cost_estimate"), (int, float)) for s in steps.values())
            else None
        ),
        "input_tokens": input_tokens if token_evidence_present else None,
        "output_tokens": output_tokens if token_evidence_present else None,
        "total_tokens": (
            (input_tokens or 0) + (output_tokens or 0)
            if token_evidence_present
            else None
        ),
        "comparison_cases": comparison_cases,
        "comparison_pairs": comparison_pairs,
        "comparison_pair_summary": comparison_pair_summary,
        "policy_comparison": (
            data.get("observed_metrics", {}).get("policy_comparison")
            if isinstance(data.get("observed_metrics"), dict)
            else None
        ),
    }


def cmd_benchmark_report(
    root: Path,
    *,
    result_file: Path | None = None,
    output_format: str = "json",
) -> int:
    """Print normalized benchmark report from pipeline result JSON."""
    if output_format != "json":
        print("[BENCHMARK] 지원하지 않는 format입니다. v1은 json만 지원합니다.", file=sys.stderr)
        return 1

    path = result_file or _get_result_path(root)
    if not path.is_absolute():
        path = root / path
    if not path.exists():
        print(f"[BENCHMARK] 결과 파일 없음: {path}", file=sys.stderr)
        return 1

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"[BENCHMARK] 결과 파일 JSON 파싱 실패: {path} — {exc}", file=sys.stderr)
        return 1

    report = _build_benchmark_report(data)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


# 커맨드: status
# ---------------------------------------------------------------------------

def cmd_status(root: Path, task_id: str | None = None) -> int:
    """Print autopilot task history.

    Defaults:
    - OMC_AUTOPILOT_STATUS_LIMIT: 20 (show most recent N records)
    """
    state_dir = root / _AUTOPILOT_STATE_DIR
    if not state_dir.exists():
        print("[AUTOPILOT] 실행 기록 없음")
        return 0

    files = sorted(state_dir.glob("*.json"), reverse=True)
    if task_id:
        # task_id 조회는 recent limit보다 먼저 적용해 특정 실행 이력 누락을 방지한다.
        files = [f for f in files if f.stem == task_id]
        if not files:
            print(f"[AUTOPILOT] '{task_id}' 기록 없음")
            return 1
    else:
        limit = _read_env_int("OMC_AUTOPILOT_STATUS_LIMIT", _DEFAULT_STATUS_LIMIT, minimum=1)
        files = files[:limit]
    if not files:
        print("[AUTOPILOT] 실행 기록 없음")
        return 0

    for f in files:
        try:
            s = json.loads(f.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            print(f"[AUTOPILOT] JSON 파싱 실패: {f.name} — {exc}")
            continue
        simulated = _state_is_simulated(s)
        status_label = _format_status_label(s.get("status", "?"), simulated=simulated)
        status_icon = _STATUS_ICON_MAP.get(str(s.get("status", "")).lower(), "❓")
        print(f"\n{status_icon} [{status_label}] {s.get('title', f.stem)}")
        print(f"   id={s.get('task_id', f.stem)}  executor={s.get('executor', '?')}")
        print(f"   시작: {s.get('started_at', '-')}  완료: {s.get('finished_at', '-')}")
        for sid, ss in s.get("steps", {}).items():
            icon = _STATUS_ICON_MAP.get(str(ss.get("status", "")).lower(), "❓")
            step_label = _format_status_label(
                ss.get("status", "?"),
                simulated=_step_state_is_simulated(ss),
            )
            print(f"   {icon} {sid}: {step_label} (시도 {ss.get('attempt', '-')})")
    return 0



# ---------------------------------------------------------------------------
# 커맨드: runs
# ---------------------------------------------------------------------------

_RUNS_DIR = ".omc/runs"


def cmd_runs(
    root: Path,
    *,
    limit: int = 20,
    branch_filter: str | None = None,
    status_filter: str | None = None,
) -> int:
    """Print pipeline run history from .omc/runs/."""
    runs_dir = root / _RUNS_DIR
    if not runs_dir.exists():
        print("[RUNS] 실행 기록 없음")
        return 0

    run_dirs = sorted(runs_dir.iterdir(), reverse=True)
    entries: list[dict] = []
    for d in run_dirs:
        result_path = d / "result.json"
        if not result_path.exists():
            continue
        try:
            data = json.loads(result_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        data["_run_id"] = d.name
        if branch_filter and branch_filter not in (data.get("branch") or ""):
            continue
        if status_filter and status_filter != (data.get("status") or ""):
            continue
        entries.append(data)
        if len(entries) >= limit:
            break

    if not entries:
        print("[RUNS] 조건에 맞는 실행 기록 없음")
        return 0

    for e in entries:
        status = e.get("status", "?")
        icon = _STATUS_ICON_MAP.get(status.lower(), "❓")
        branch = e.get("branch", "-")
        executor = e.get("executor", "-")
        started = e.get("started_at", "-")
        steps = e.get("steps") or {}
        verdict = (steps.get("review") or {}).get("verdict")
        verdict_str = f"  verdict={verdict}" if verdict else ""
        cost = e.get("total_cost_usd")
        tokens = e.get("total_tokens")
        cost_str = f"  cost=${cost:.4f}" if isinstance(cost, (int, float)) else ""
        tokens_str = f"  tokens={tokens}" if tokens is not None else ""
        print(f"{icon} [{status}] {branch}  executor={executor}  started={started}{verdict_str}{cost_str}{tokens_str}")
        print(f"   run_id={e['_run_id']}")
    return 0


def _get_current_step_name(steps: object) -> str:
    if not isinstance(steps, dict) or not steps:
        return "-"
    for step_name, step_data in steps.items():
        if isinstance(step_data, dict) and step_data.get("status") == "running":
            return str(step_name)
    completed = [
        str(step_name)
        for step_name, step_data in steps.items()
        if isinstance(step_data, dict) and step_data.get("status") == "completed"
    ]
    if completed:
        return completed[-1]
    return str(next(iter(steps)))


def _infer_stale_reason(data: dict) -> str | None:
    stale_reason = data.get("stale_reason")
    if isinstance(stale_reason, str) and stale_reason.strip():
        return stale_reason.strip()
    if data.get("status") != "running":
        return None
    pid = data.get("pid")
    if isinstance(pid, int):
        pid_running = _is_pid_running(pid)
        if pid_running is False:
            return f"pipeline pid not running: {pid}"
        return None
    return None


def _recommend_next_action(status: str, *, stale: bool, failure_reason: str, current_step: str) -> str:
    decision_input = build_run_overview_followup_input(
        status=status,
        stale=stale,
        failure_reason=failure_reason,
        current_step=current_step,
    )
    next_action, _ = _resolve_run_overview_followup_from_input(decision_input)
    return next_action


def _resolve_run_overview_followup_from_input(decision_input: dict[str, object]) -> tuple[str, str]:
    return resolve_run_overview_followup_from_input(decision_input)


def _summarize_run_record(run_id: str, data: dict) -> dict[str, object]:
    status = str(data.get("status") or "unknown")
    steps = data.get("steps") or {}
    current_step = _get_current_step_name(steps)
    current_step_state = steps.get(current_step) if isinstance(steps, dict) else None
    stale_reason = _infer_stale_reason(data)
    stale = stale_reason is not None
    failure_reason = str(data.get("failure_category") or stale_reason or "-")
    return {
        "run_id": run_id,
        "branch": str(data.get("branch") or "-"),
        "executor": str(data.get("executor") or "-"),
        "status": status,
        "is_current": run_id == "current",
        "current_step": current_step,
        "current_step_model_profile": (
            str(current_step_state.get("model_profile") or "-")
            if isinstance(current_step_state, dict)
            else "-"
        ),
        "current_step_routing_reason": (
            str(current_step_state.get("routing_reason_summary") or "-")
            if isinstance(current_step_state, dict)
            else "-"
        ),
        "stale": stale,
        "failure_reason": failure_reason,
        "started_at": data.get("started_at"),
        "finished_at": data.get("finished_at"),
        "next_action": _recommend_next_action(
            status,
            stale=stale,
            failure_reason=failure_reason,
            current_step=current_step,
        ),
    }


def _overview_status_priority(summary: dict[str, object]) -> int:
    status = str(summary.get("status") or "unknown")
    stale = bool(summary.get("stale"))
    if stale and status == "running":
        return 0
    if status in _PIPELINE_HOLD_STATUSES:
        return 1
    if status in {"failed", "retry_exhausted", "timeout", "aborted"}:
        return 2
    if status == "running":
        return 3
    if status == "completed":
        return 4
    return 5


def _overview_timestamp_key(summary: dict[str, object]) -> float:
    for field in ("finished_at", "started_at"):
        parsed = _parse_pipeline_timestamp(summary.get(field))
        if parsed is not None:
            return -parsed.timestamp()
    return 0.0


def _sort_overview_summaries(summaries: list[dict[str, object]]) -> list[dict[str, object]]:
    return sorted(
        summaries,
        key=lambda summary: (
            _overview_status_priority(summary),
            0 if bool(summary.get("is_current")) else 1,
            _overview_timestamp_key(summary),
            str(summary.get("run_id") or ""),
        ),
    )


def _build_overview_kpi_summary(run_records: list[dict]) -> dict[str, object]:
    reports = [_build_benchmark_report(record) for record in run_records if isinstance(record, dict)]
    total_runs = len(reports)
    reroute_runs = sum(1 for report in reports if report.get("had_reroute") is True)
    recovered_runs = sum(1 for report in reports if report.get("recovered_after_retry") is True)
    observed_sample_count = 0
    accepted_observed_count = 0
    excluded_observed_count = 0
    rejected_observed_count = 0
    readiness_same_surface_count = 0
    distinct_policy_pairs: set[str] = set()
    rejected_observed_output_reasons: dict[str, int] = {}
    observed_reason_signal_kinds: set[str] = set()
    observed_cost_evidence_count = 0
    observed_quality_evidence_count = 0
    observed_paired_comparison_count = 0
    observed_token_evidence_count = 0
    observed_input_tokens = 0
    observed_output_tokens = 0
    baseline_comparison_not_ready_seen = False
    policy_comparison_status_counts: dict[str, int] = {}
    policy_comparison_reason_counts: dict[str, int] = {}
    for record, report in zip(run_records, reports):
        if not isinstance(record, dict):
            continue
        simulated_record = _run_record_is_simulated(record)
        if str(record.get("next_kpi_blocker") or "").strip() == "baseline_comparison_not_ready":
            baseline_comparison_not_ready_seen = True
        explicit_rejected_reasons = record.get("dataset_rejected_observed_output_reasons")
        if isinstance(explicit_rejected_reasons, dict):
            for key, raw_count in explicit_rejected_reasons.items():
                reason = str(key).strip()
                if not reason or not isinstance(raw_count, int):
                    continue
                rejected_observed_output_reasons[reason] = (
                    rejected_observed_output_reasons.get(reason, 0) + raw_count
                )
        source_type = str(record.get("benchmark_source_type") or "").strip()
        excluded_from_readiness = bool(record.get("dataset_excluded_from_readiness") is True)
        explicit_rejected_case_count = record.get("dataset_rejected_observed_output_case_count")
        rejected_case_count = explicit_rejected_case_count if isinstance(explicit_rejected_case_count, int) else 0
        rejection_reason = _overview_observed_output_rejection_reason(record)
        if rejection_reason:
            rejected_case_count += 1
        is_observed_record = source_type in {"observed_request", "observed_output"}
        if is_observed_record and not simulated_record:
            observed_sample_count += 1
        if rejected_case_count > 0:
            rejected_observed_count += rejected_case_count
        elif simulated_record and is_observed_record:
            pass
        elif excluded_from_readiness and is_observed_record:
            excluded_observed_count += 1
        elif is_observed_record:
            accepted_observed_count += 1
        if source_type == "observed_output":
            if rejection_reason:
                rejected_observed_output_reasons[rejection_reason] = rejected_observed_output_reasons.get(
                    rejection_reason, 0
                ) + 1
            observed_reason_signal_kinds.update(_overview_observed_reason_signal_kinds(record))
        observed_evidence_eligible = (
            is_observed_record
            and not simulated_record
            and not excluded_from_readiness
            and rejected_case_count == 0
        )
        policy_comparison = report.get("policy_comparison")
        if observed_evidence_eligible and isinstance(policy_comparison, dict):
            status = str(policy_comparison.get("status") or "").strip()
            reason = str(policy_comparison.get("reason") or "").strip()
            if status:
                policy_comparison_status_counts[status] = policy_comparison_status_counts.get(status, 0) + 1
            if reason:
                policy_comparison_reason_counts[reason] = policy_comparison_reason_counts.get(reason, 0) + 1
        if observed_evidence_eligible:
            if isinstance(report.get("total_tokens"), (int, float)):
                observed_token_evidence_count += 1
                observed_input_tokens += int(report.get("input_tokens") or 0)
                observed_output_tokens += int(report.get("output_tokens") or 0)
            if isinstance(report.get("total_cost_usd"), (int, float)):
                observed_cost_evidence_count += 1
            if report.get("quality_success") is True:
                observed_quality_evidence_count += 1
            pair_summary = report.get("comparison_pair_summary")
            if (
                str(record.get("comparison_scope") or "").strip() == "same_surface"
                and str(record.get("policy_pair") or "").strip()
                in {"baseline->candidate", "candidate->baseline"}
                and isinstance(pair_summary, dict)
                and isinstance(pair_summary.get("complete_pair_count"), int)
            ):
                observed_paired_comparison_count += int(pair_summary["complete_pair_count"])
        if (
            source_type == "observed_output"
            and not simulated_record
            and not excluded_from_readiness
            and rejected_case_count == 0
            and str(record.get("comparison_scope") or "").strip() == "same_surface"
        ):
            readiness_same_surface_count += 1
        policy_pair = str(record.get("policy_pair") or "").strip()
        if (
            policy_pair
            and not simulated_record
            and not excluded_from_readiness
            and rejected_case_count == 0
        ):
            distinct_policy_pairs.add(policy_pair)
    next_kpi_blocker = "none"
    readiness_status_line = (
        "not ready: "
        f"samples {observed_sample_count}/20, "
        f"same-surface {readiness_same_surface_count}/1, "
        f"policy pairs {len(distinct_policy_pairs)}/2"
    )
    if observed_sample_count < 20:
        next_kpi_blocker = "insufficient_observed_samples"
    elif readiness_same_surface_count < 1:
        next_kpi_blocker = "insufficient_same_surface_evidence"
    elif len(distinct_policy_pairs) < 2:
        next_kpi_blocker = "insufficient_policy_pairs"
    elif baseline_comparison_not_ready_seen:
        next_kpi_blocker = "baseline_comparison_not_ready"
        readiness_status_line = "not ready: baseline comparison input is not ready"
    else:
        readiness_status_line = "ready: baseline comparison wording can be enabled"
    baseline_comparison_status = "ready" if next_kpi_blocker == "none" else "deferred"
    cost_quality_validation_status = "ready"
    cost_quality_validation_blocker = "none"
    if observed_cost_evidence_count < 1:
        cost_quality_validation_status = "pending"
        cost_quality_validation_blocker = "cost_evidence_missing"
    elif observed_quality_evidence_count < 1:
        cost_quality_validation_status = "pending"
        cost_quality_validation_blocker = "quality_evidence_missing"
    elif observed_paired_comparison_count < 1:
        cost_quality_validation_status = "pending"
        cost_quality_validation_blocker = "paired_evidence_missing"
    deferred_reason_map = _overview_readiness_deferred_reason_map()
    if baseline_comparison_status == "ready":
        baseline_comparison_line = "ready: baseline comparison sample is available from observed runs"
        policy_comparison_summary = "policy comparison ready: baseline comparison wording can be enabled"
    else:
        deferred_reason = deferred_reason_map.get(
            next_kpi_blocker,
            "readiness requirements are not met",
        )
        baseline_comparison_line = f"deferred: {deferred_reason}"
        policy_comparison_summary = f"policy comparison pending: {deferred_reason}"
    if observed_reason_signal_kinds:
        policy_comparison_summary += "; reason signals observed"
        reason_signal_summary_line = "observed reason signals: " + ",".join(
            sorted(observed_reason_signal_kinds)
        )
    else:
        reason_signal_summary_line = "observed reason signals: none"
    next_priority_input = _build_overview_next_priority_input(
        blocker=next_kpi_blocker,
        observed_reason_signals_present=bool(observed_reason_signal_kinds),
        baseline_comparison_status=baseline_comparison_status,
    )
    next_priority_core = next_priority_input.get("core")
    if not isinstance(next_priority_core, dict):
        next_priority_core = {}
    next_priority_recommendation, next_priority_reason = _resolve_next_priority_from_overview_input(
        next_priority_input
    )
    operational_validation_readiness, operational_validation_reason = (
        _overview_operational_validation_readiness(
            blocker=next_kpi_blocker,
            observed_sample_count=observed_sample_count,
            same_surface_count=readiness_same_surface_count,
            distinct_policy_pair_count=len(distinct_policy_pairs),
        )
    )
    next_collection_focus = _overview_next_collection_focus(next_kpi_blocker)
    successful_costs = [
        float(report["total_cost_usd"])
        for record, report in zip(run_records, reports)
        if not _run_record_is_simulated(record)
        and report.get("pipeline_success") is True
        and isinstance(report.get("total_cost_usd"), (int, float))
    ]
    return {
        "total_runs": total_runs,
        "reroute_rate": (reroute_runs / total_runs) if total_runs else None,
        "retry_to_success_rate": (recovered_runs / reroute_runs) if reroute_runs else None,
        "cost_per_successful_task": (
            sum(successful_costs) / len(successful_costs)
            if successful_costs
            else None
        ),
        "observed_sample_count": observed_sample_count,
        "accepted_observed_count": accepted_observed_count,
        "excluded_observed_count": excluded_observed_count,
        "rejected_observed_count": rejected_observed_count,
        "readiness_same_surface_count": readiness_same_surface_count,
        "distinct_policy_pair_count": len(distinct_policy_pairs),
        "observed_cost_evidence_count": observed_cost_evidence_count,
        "observed_quality_evidence_count": observed_quality_evidence_count,
        "observed_paired_comparison_count": observed_paired_comparison_count,
        "measurement_basis": "token_only",
        "observed_token_evidence_count": observed_token_evidence_count,
        "observed_input_tokens": observed_input_tokens,
        "observed_output_tokens": observed_output_tokens,
        "observed_total_tokens": observed_input_tokens + observed_output_tokens,
        "cost_quality_validation_status": cost_quality_validation_status,
        "cost_quality_validation_blocker": cost_quality_validation_blocker,
        "policy_comparison_observed_count": sum(policy_comparison_status_counts.values()),
        "policy_comparison_status_counts": policy_comparison_status_counts,
        "policy_comparison_reason_counts": policy_comparison_reason_counts,
        "readiness_status_line": readiness_status_line,
        "baseline_comparison_status": baseline_comparison_status,
        "baseline_comparison_line": baseline_comparison_line,
        "policy_comparison_summary": policy_comparison_summary,
        "reason_signal_summary_line": reason_signal_summary_line,
        "next_priority_input_source_surface": str(
            next_priority_input.get("extension", {}).get("source_surface") or ""
        ),
        "next_priority_input_core": dict(next_priority_core),
        "next_priority_recommendation": next_priority_recommendation,
        "next_priority_reason": next_priority_reason,
        "operational_validation_readiness": operational_validation_readiness,
        "operational_validation_reason": operational_validation_reason,
        "next_kpi_blocker": next_kpi_blocker,
        "next_collection_focus": next_collection_focus,
        "rejected_observed_output_case_count": sum(rejected_observed_output_reasons.values()),
        "rejected_observed_output_reasons": rejected_observed_output_reasons,
    }


def _overview_readiness_deferred_reason_map() -> dict[str, str]:
    return {
        "insufficient_observed_samples": "need more observed samples",
        "insufficient_same_surface_evidence": "need more same-surface evidence",
        "insufficient_policy_pairs": "need more policy pair coverage",
        "baseline_comparison_not_ready": "baseline comparison input is not ready",
    }


def _overview_next_collection_focus(next_kpi_blocker: str) -> str:
    if next_kpi_blocker == "insufficient_observed_samples":
        return "collect_more_observed_runs"
    if next_kpi_blocker == "insufficient_same_surface_evidence":
        return "add_same_surface_observed_evidence"
    if next_kpi_blocker == "insufficient_policy_pairs":
        return "expand_policy_pair_coverage"
    if next_kpi_blocker == "baseline_comparison_not_ready":
        return "stabilize_baseline_comparison_inputs"
    return "maintain_policy_comparison_confidence"


def _overview_resolve_next_priority(
    *,
    blocker: str,
    observed_reason_signals_present: bool,
    baseline_comparison_status: str,
) -> tuple[str, str]:
    return resolve_next_priority(
        blocker=blocker,
        observed_reason_signals_present=observed_reason_signals_present,
        baseline_comparison_status=baseline_comparison_status,
    )


def _resolve_next_priority_from_overview_input(
    decision_input: dict[str, object]
) -> tuple[str, str]:
    return resolve_next_priority_from_input(decision_input)


def _build_overview_next_priority_input(
    *,
    blocker: str,
    observed_reason_signals_present: bool,
    baseline_comparison_status: str,
) -> dict[str, object]:
    return build_next_priority_surface_input(
        blocker=blocker,
        observed_reason_signals_present=observed_reason_signals_present,
        baseline_comparison_status=baseline_comparison_status,
        source_surface="overview_summary",
    )


def _overview_operational_validation_readiness(
    *,
    blocker: str,
    observed_sample_count: int,
    same_surface_count: int,
    distinct_policy_pair_count: int,
) -> tuple[str, str]:
    if (
        blocker == "none"
        and observed_sample_count >= 20
        and same_surface_count >= 1
        and distinct_policy_pair_count >= 2
    ):
        return "start-ready", "ready to start V4-B operational validation"
    return "not-ready", "need more observed evidence before starting V4-B operational validation"


def _format_overview_ratio(value: object) -> str:
    if not isinstance(value, (int, float)):
        return "n/a"
    return f"{value * 100:.1f}%"


def _format_overview_cost(value: object) -> str:
    if not isinstance(value, (int, float)):
        return "n/a"
    return f"${value:.4f}"


def _format_rejected_reason_counts(value: object) -> str:
    if not isinstance(value, dict) or not value:
        return "none"
    parts: list[str] = []
    for key in sorted(value):
        count = value.get(key)
        if isinstance(count, int):
            parts.append(f"{key}:{count}")
    return ",".join(parts) if parts else "none"


def _overview_observed_output_rejection_reason(record: dict) -> str | None:
    source_type = str(record.get("benchmark_source_type") or "").strip()
    if source_type != "observed_output":
        return None
    comparison_scope = str(record.get("comparison_scope") or "").strip()
    if comparison_scope not in {"same_surface", "cross_surface"}:
        return "invalid_comparison_scope"
    baseline_response_sample = str(record.get("baseline_response_sample") or "").strip()
    if not baseline_response_sample:
        return "missing_baseline_response_sample"
    candidate_response_sample = str(record.get("candidate_response_sample") or "").strip()
    if not candidate_response_sample:
        return "missing_candidate_response_sample"
    return None


def _overview_observed_reason_signal_kinds(record: dict) -> set[str]:
    source_type = str(record.get("benchmark_source_type") or "").strip()
    if source_type != "observed_output":
        return set()
    signal_kinds: set[str] = set()
    if str(record.get("response_mode") or "").strip() == "reroute":
        signal_kinds.add("reroute")
    if str(record.get("rerouted_from_response_mode") or "").strip():
        signal_kinds.add("reroute")
    return signal_kinds


def _overview_run_fingerprint(data: dict) -> str:
    return json.dumps(data, sort_keys=True, ensure_ascii=False)


def cmd_overview(root: Path, *, limit: int = 10) -> int:
    """Print a one-screen read-only overview for current and recent autopilot runs."""
    summaries: list[dict[str, object]] = []
    run_records: list[dict] = []
    seen_fingerprints: set[str] = set()

    current_path = root / _PIPELINE_RESULT_PATH
    if current_path.exists():
        try:
            current_data = json.loads(current_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            current_data = None
        if isinstance(current_data, dict):
            seen_fingerprints.add(_overview_run_fingerprint(current_data))
            run_records.append(current_data)
            summaries.append(_summarize_run_record("current", current_data))

    runs_dir = root / _RUNS_DIR
    if runs_dir.exists():
        run_dirs = sorted(runs_dir.iterdir(), reverse=True)
        for d in run_dirs:
            result_path = d / "result.json"
            if not result_path.exists():
                continue
            try:
                data = json.loads(result_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            fingerprint = _overview_run_fingerprint(data)
            if fingerprint not in seen_fingerprints:
                seen_fingerprints.add(fingerprint)
                run_records.append(data)
            if len(summaries) < limit:
                summaries.append(_summarize_run_record(d.name, data))

    if not summaries:
        print("[OVERVIEW] 실행 기록 없음")
        return 0

    summaries = _sort_overview_summaries(summaries)
    kpi_summary = _build_overview_kpi_summary(run_records)

    print("OMC Autopilot Overview")
    print(
        "KPI Summary "
        f"total_runs={kpi_summary['total_runs']}  "
        f"reroute_rate={_format_overview_ratio(kpi_summary['reroute_rate'])}  "
        f"retry_to_success_rate={_format_overview_ratio(kpi_summary['retry_to_success_rate'])}  "
        f"cost_per_successful_task={_format_overview_cost(kpi_summary['cost_per_successful_task'])}  "
        f"observed_samples={kpi_summary['observed_sample_count']}  "
        f"accepted_observed={kpi_summary['accepted_observed_count']}  "
        f"excluded_observed={kpi_summary['excluded_observed_count']}  "
        f"rejected_observed={kpi_summary['rejected_observed_count']}  "
        f"readiness_same_surface={kpi_summary['readiness_same_surface_count']}  "
        f"distinct_policy_pairs={kpi_summary['distinct_policy_pair_count']}  "
        f"readiness_status={kpi_summary['readiness_status_line']}  "
        f"baseline_comparison_status={kpi_summary['baseline_comparison_status']}  "
        f"next_kpi_blocker={kpi_summary['next_kpi_blocker']}  "
        f"next_collection_focus={kpi_summary['next_collection_focus']}  "
        f"rejected_observed_output={kpi_summary['rejected_observed_output_case_count']}  "
        f"rejected_reasons={_format_rejected_reason_counts(kpi_summary['rejected_observed_output_reasons'])}"
    )
    print(
        "Collected Summary "
        f"baseline_line={kpi_summary['baseline_comparison_line']}  "
        f"policy_summary={kpi_summary['policy_comparison_summary']}  "
        f"reason_signal={kpi_summary['reason_signal_summary_line']}"
    )
    print(
        "Next Priority "
        f"next_priority={kpi_summary['next_priority_recommendation']}  "
        f"reason={kpi_summary['next_priority_reason']}"
    )
    print(
        "Operational Validation "
        f"operational_validation_readiness={kpi_summary['operational_validation_readiness']}  "
        f"operational_validation_reason={kpi_summary['operational_validation_reason']}"
    )
    print(
        "Cost Quality Validation "
        f"basis={kpi_summary['measurement_basis']}  "
        f"input_tokens={kpi_summary['observed_input_tokens']}  "
        f"output_tokens={kpi_summary['observed_output_tokens']}  "
        f"total_tokens={kpi_summary['observed_total_tokens']}  "
        f"status={kpi_summary['cost_quality_validation_status']}  "
        f"blocker={kpi_summary['cost_quality_validation_blocker']}  "
        f"cost_evidence={kpi_summary['observed_cost_evidence_count']}  "
        f"quality_evidence={kpi_summary['observed_quality_evidence_count']}  "
        f"paired_evidence={kpi_summary['observed_paired_comparison_count']}"
    )
    print("run_id | branch | status | step | stale | failure_reason | next_action")
    print("-" * 78)
    for summary in summaries[:limit]:
        stale_text = "yes" if summary["stale"] else "no"
        print(
            f"{summary['run_id']} | {summary['branch']} | {summary['status']} | "
            f"{summary['current_step']} | {stale_text} | "
            f"{summary['failure_reason']} | next_action={summary['next_action']}"
            f" | routing={summary['current_step_model_profile']} "
            f"({summary['current_step_routing_reason']})"
        )
    return 0


# ---------------------------------------------------------------------------
# 커맨드: pipeline
# ---------------------------------------------------------------------------

_PIPELINE_RESULT_PATH = ".omc/pipeline_run_result.json"
_LITE_BENCHMARK_TASK_TIMEOUT_SEC = 300
_LITE_BENCHMARK_REVIEW_TIMEOUT_SEC = 180
_PIPELINE_HOLD_STATUSES = {"hold", "auto_hold", "blocked", "plan_hold", "plan_revise"}
_PIPELINE_TERMINAL_STATUSES = {
    "completed",
    "failed",
    "failed_branch",
    "failed_ambiguous_response",
    "failed_critique_loop",
    "retry_exhausted",
    "timeout",
    "aborted",
    "plan_hold",
    "plan_revise",
    "hold",
}


def _checkout_new_branch(root: Path, name: str, max_retry: int = 3) -> str:
    """브랜치를 보장한다: 존재하면 checkout, 없으면 생성한다.

    생성 충돌 시 suffix(-v2, -v3 ...)로 재시도한다.

    Returns:
        실제 checkout/생성된 브랜치 이름
    Raises:
        RuntimeError: max_retry 초과 시
    """
    existing = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{name}"],
        capture_output=True,
        text=True,
        cwd=str(root),
    )
    if existing.returncode == 0:
        switch = subprocess.run(
            ["git", "checkout", name],
            capture_output=True,
            text=True,
            cwd=str(root),
        )
        if switch.returncode == 0:
            return name
        raise RuntimeError(f"failed_branch_switch:{name}: {switch.stderr.strip()}")

    for attempt in range(1, max_retry + 1):
        candidate = name if attempt == 1 else f"{name}-v{attempt}"
        br = subprocess.run(
            ["git", "checkout", "-b", candidate],
            capture_output=True, text=True, cwd=str(root),
        )
        if br.returncode == 0:
            return candidate
        err = (br.stderr or "").strip()
        if "Operation not permitted" in err or "cannot lock ref" in err:
            raise RuntimeError(f"failed_branch_permission:{candidate}: {err}")
    raise RuntimeError(f"failed_branch:{name} (tried {max_retry} times)")


def _get_result_path(root: Path) -> Path:
    """OmC_PIPELINE_RESULT_PATH 환경변수 우선, 없으면 root 기준 기본값을 반환한다."""
    env_val = os.getenv("OmC_PIPELINE_RESULT_PATH", "").strip()
    if env_val:
        return Path(env_val)
    return root / _PIPELINE_RESULT_PATH


def _is_pid_running(pid: int | None) -> bool | None:
    """Return pid liveness status.

    Returns:
        True: alive or permission denied (EPERM)
        False: not running (ESRCH)
        None: unknown state due to other OS errors
    """
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # EPERM은 시그널 권한이 없을 뿐 프로세스는 존재한다.
        return True
    except OSError as e:
        print(f"[PIPELINE STATUS] pid 상태 확인 불가(pid={pid}): {e}", file=sys.stderr)
        return None
    return True


def _load_resume_state(root: Path) -> dict | None:
    """이전 pipeline_run_result.json을 읽어 재개 상태를 반환한다.

    Returns:
        dict: 이전 결과 데이터 (없으면 None)
    """
    path = _get_result_path(root)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _step_already_done(resume_data: dict | None, step: str) -> bool:
    """재개 데이터에서 특정 단계가 completed인지 확인한다."""
    if not resume_data:
        return False
    steps = resume_data.get("steps", {})
    return steps.get(step, {}).get("status") == "completed"


def _bounded_step_timeout(configured_timeout_sec: int, deadline: float) -> int:
    """Cap a step timeout by the remaining whole-pipeline budget."""
    remaining_sec = max(0, math.floor(deadline - time.time()))
    return min(configured_timeout_sec, remaining_sec)


def _compute_step_duration_sec(started_at: object, finished_at: object) -> int | None:
    started = _parse_pipeline_timestamp(started_at)
    finished = _parse_pipeline_timestamp(finished_at)
    if started is None or finished is None:
        return None
    return max(0, int((finished - started).total_seconds()))


def _mark_pipeline_heartbeat(result: dict) -> None:
    result["last_heartbeat_at"] = _now()


def _sync_pipeline_retry_count(result: dict) -> None:
    steps = result.get("steps") or {}
    if not isinstance(steps, dict):
        result["retry_count"] = 0
        return
    retry_step_count = sum(1 for name in steps if "retry" in str(name))
    retry_attempt_count = 0
    for step in steps.values():
        if not isinstance(step, dict):
            continue
        attempt = step.get("attempt")
        if isinstance(attempt, int) and attempt > 1:
            retry_attempt_count += attempt - 1
    result["retry_count"] = retry_step_count + retry_attempt_count


def _build_failure_metadata(
    *,
    step_name: str,
    status: str | None,
    verdict: str | None = None,
    reason_codes: list[str] | None = None,
    rc: int | None = None,
) -> dict[str, object]:
    name = step_name.strip().lower()
    normalized_status = str(status or "").strip().lower()
    normalized_verdict = str(verdict or "").strip().upper()
    normalized_reason_codes = [
        str(code).strip().lower()
        for code in (reason_codes or [])
        if str(code).strip()
    ]

    if any(
        code in {
            "bad_entry_skill",
            "reroute_loop",
            "metadata_missing",
            "block_without_reason_code",
            "ambiguous_response",
            "branch_setup_failed",
        }
        for code in normalized_reason_codes
    ):
        failure_class = "orchestration_failure"
    elif any(
        code in {"scope_violation", "quality_unresolved"}
        for code in normalized_reason_codes
    ):
        failure_class = "quality_failure"
    elif normalized_verdict in {"BLOCK", "REVISE"} and ("review" in name or "critique" in name):
        failure_class = "quality_failure"
    elif normalized_verdict == "HOLD" or normalized_status == "blocked":
        failure_class = "contract_failure"
    else:
        failure_class = "execution_failure"

    inferred_reason_codes: list[str] = []
    if normalized_verdict == "BLOCK":
        inferred_reason_codes.append("verdict_block")
    elif normalized_verdict == "REVISE":
        inferred_reason_codes.append("verdict_revise")
    elif normalized_verdict == "HOLD":
        inferred_reason_codes.append("verdict_hold")

    if normalized_status == "failed_critique_loop":
        inferred_reason_codes.append("same_verdict_streak")
    elif normalized_status == "retry_exhausted":
        inferred_reason_codes.append("retry_exhausted")
    elif normalized_status == "failed":
        inferred_reason_codes.append("step_failed")

    if rc is not None and rc != 0:
        inferred_reason_codes.append("nonzero_exit")

    final_reason_codes = reason_codes if reason_codes is not None else inferred_reason_codes
    deduped_reason_codes: list[str] = []
    for code in final_reason_codes:
        normalized_code = str(code).strip()
        if normalized_code and normalized_code not in deduped_reason_codes:
            deduped_reason_codes.append(normalized_code)

    return {
        "failure_class": failure_class,
        "reason_codes": deduped_reason_codes,
    }


def _infer_failure_class(*, step_name: str, step: dict, run_status: str | None) -> str | None:
    explicit = str(step.get("failure_class") or "").strip()
    if explicit:
        return explicit

    status = str(step.get("status") or "").strip().lower()
    verdict = str(step.get("verdict") or "").strip().upper()
    if status:
        return str(
            _build_failure_metadata(
                step_name=step_name,
                status=status,
                verdict=verdict,
            )["failure_class"]
        )

    if run_status and str(run_status).strip().lower() != "completed":
        return "execution_failure"
    return None


def _step_counts_as_failure(step: dict) -> bool:
    status = str(step.get("status") or "").strip().lower()
    verdict = str(step.get("verdict") or "").strip().upper()
    if status != "completed":
        return True
    return verdict in {"BLOCK", "HOLD", "REVISE"}


def _decide_escalation_action(
    *,
    failure_class: str | None,
    reason_codes: list[str] | None,
    retry_count: int,
    escalation_policy: str | None,
) -> dict[str, object]:
    return _decision_policy_entry(
        failure_class=failure_class,
        reason_codes=reason_codes,
        retry_count=retry_count,
        escalation_policy=escalation_policy,
    )


def _decision_policy_entry(
    *,
    failure_class: str | None,
    reason_codes: list[str] | None,
    retry_count: int,
    escalation_policy: str | None,
) -> dict[str, object]:
    normalized_policy = str(escalation_policy or "").strip().lower()
    if normalized_policy not in _KNOWN_ESCALATION_POLICIES:
        normalized_policy = "default"

    normalized_failure_class = str(failure_class or "").strip().lower()
    normalized_reason_codes = [
        str(code).strip().lower()
        for code in (reason_codes or [])
        if str(code).strip()
    ]

    if normalized_failure_class == "contract_failure":
        return {
            "decision": "hold",
            "decision_reason": "contract failure requires explicit hold",
            "reroute_target": None,
        }

    if normalized_failure_class == "orchestration_failure":
        if "block_without_reason_code" in normalized_reason_codes:
            return {
                "decision": "reroute",
                "decision_reason": "missing task block reason reroutes to planning",
                "reroute_target": "plan_retry",
            }
        if "reroute_loop" in normalized_reason_codes:
            return {
                "decision": "hold",
                "decision_reason": "orchestration reroute loop requires explicit hold",
                "reroute_target": None,
            }
        if any(code in {"bad_entry_skill", "metadata_missing"} for code in normalized_reason_codes):
            return {
                "decision": "reroute",
                "decision_reason": "orchestration failure reroutes to planning",
                "reroute_target": "plan_retry",
            }
        return {
            "decision": "hold",
            "decision_reason": "orchestration failure defaults to explicit hold",
            "reroute_target": None,
        }

    if normalized_failure_class == "quality_failure":
        if "verdict_block" in normalized_reason_codes:
            return {
                "decision": "hold",
                "decision_reason": "blocking quality failure requires explicit hold",
                "reroute_target": None,
            }
        if normalized_policy == "conservative":
            return {
                "decision": "hold",
                "decision_reason": "conservative policy holds on quality failure",
                "reroute_target": None,
            }
        return {
            "decision": "reroute",
            "decision_reason": "revisable quality failure reroutes to implementation",
            "reroute_target": "task_retry",
        }

    if normalized_failure_class == "execution_failure":
        if normalized_policy == "aggressive":
            return {
                "decision": "reroute",
                "decision_reason": "aggressive policy reroutes execution failure immediately",
                "reroute_target": "task_retry",
            }
        if retry_count >= 2 or "retry_exhausted" in normalized_reason_codes:
            return {
                "decision": "reroute",
                "decision_reason": "execution failure reached reroute threshold",
                "reroute_target": "task_retry",
            }
        return {
            "decision": "same",
            "decision_reason": "execution failure stays on current path before threshold",
            "reroute_target": None,
        }

    return {
        "decision": "hold",
        "decision_reason": "unknown failure defaults to hold",
        "reroute_target": None,
    }


def _persist_escalation_decision(step_payload: dict, decision: dict[str, object]) -> dict[str, object]:
    step_payload["decision"] = decision.get("decision")
    step_payload["decision_reason"] = decision.get("decision_reason")
    step_payload["reroute_target"] = decision.get("reroute_target")
    return step_payload


def _completed_retry_decision() -> dict[str, object]:
    return {
        "decision": "same",
        "decision_reason": "completed retry stays on current path",
        "reroute_target": None,
    }


def _failure_step_decision(
    *,
    step_name: str,
    step_payload: dict[str, object],
    retry_count: int,
) -> dict[str, object]:
    step_metadata = _pipeline_step_metadata(step_name)
    return _decision_policy_entry(
        failure_class=str(step_payload.get("failure_class") or ""),
        reason_codes=list(step_payload.get("reason_codes") or []),
        retry_count=retry_count,
        escalation_policy=str(step_metadata.get("escalation_policy") or "default"),
    )


def _recovery_target_from_decision(
    *,
    loop_step: str,
    decision_name: str,
    reroute_target: str,
    task_auto_retry_count: int,
    critique_auto_retry_count: int,
) -> str | None:
    if decision_name == "hold":
        return None
    if decision_name == "reroute" and reroute_target == "task_retry":
        return "task_retry" if task_auto_retry_count < _TASK_AUTO_RETRY_MAX else None
    if decision_name == "reroute" and reroute_target == "plan_retry":
        if critique_auto_retry_count < _CRITIQUE_AUTO_RETRY_MAX:
            return "plan_retry"
        return None
    if task_auto_retry_count < _TASK_AUTO_RETRY_MAX:
        return "task_retry"
    if critique_auto_retry_count < _CRITIQUE_AUTO_RETRY_MAX:
        return "plan_retry"
    return None


def _retry_step_payload(
    *,
    step_name: str,
    rc: int,
    started_at: str | None,
    finished_at: str | None,
    output_preview: str,
    retry_count: int,
) -> dict[str, object]:
    payload = _step_payload(
        "completed" if rc == 0 else "failed",
        started_at,
        finished_at,
        output_preview=output_preview,
        retry_count=retry_count,
        **(
            _build_failure_metadata(
                step_name=step_name,
                status="failed",
                rc=rc,
            )
            if rc != 0
            else {}
        ),
    )
    decision = (
        _completed_retry_decision()
        if rc == 0
        else _failure_step_decision(
            step_name=step_name,
            step_payload=payload,
            retry_count=retry_count,
        )
    )
    return _persist_escalation_decision(payload, decision)


def _task_retry_block_failure_payload(
    *,
    started_at: str | None,
    finished_at: str | None,
    output_preview: str,
    retry_count: int,
    reason_codes: list[str],
    output_tail: str = "",
    output_sha256: str = "",
) -> dict[str, object]:
    payload = _failed_step_payload(
        step_name="task_retry",
        status="failed",
        started_at=started_at,
        finished_at=finished_at,
        verdict="BLOCK",
        reason_codes=reason_codes,
        output_preview=output_preview,
        output_tail=output_tail,
        output_sha256=output_sha256,
        retry_count=retry_count,
    )
    if reason_codes and "block_without_reason_code" not in reason_codes:
        return _persist_escalation_decision(
            payload,
            {
                "decision": "hold",
                "decision_reason": "explicit task retry block requires hold",
                "reroute_target": None,
            },
        )
    return payload


def _failed_step_payload(
    *,
    step_name: str,
    status: str,
    started_at: str | None,
    finished_at: str | None,
    verdict: str | None = None,
    reason_codes: list[str] | None = None,
    rc: int | None = None,
    **extra: object,
) -> dict[str, object]:
    output_text = extra.pop("output_text", None)
    if isinstance(output_text, str):
        extra.update(autopilot_workflow.output_diagnostics(output_text))
    verdict_payload = {"verdict": verdict} if verdict else {}
    payload = _step_payload(
        status,
        started_at,
        finished_at,
        **extra,
        **verdict_payload,
        **_build_failure_metadata(
            step_name=step_name,
            status=status,
            verdict=verdict,
            reason_codes=reason_codes,
            rc=rc,
        ),
    )
    decision = _failure_step_decision(step_name=step_name, step_payload=payload, retry_count=0)
    return _persist_escalation_decision(payload, decision)


def _pipeline_step_metadata(step_name: str) -> dict[str, object]:
    return _normalize_step_metadata({"id": step_name})


def _step_payload(
    status: str,
    started_at: str | None,
    finished_at: str | None = None,
    **extra: object,
) -> dict:
    payload = {"status": status}
    if started_at is not None:
        payload["started_at"] = started_at
    if finished_at is not None:
        payload["finished_at"] = finished_at
        duration_sec = _compute_step_duration_sec(started_at, finished_at)
        if duration_sec is not None:
            payload["duration_sec"] = duration_sec
    payload.update(extra)
    output_preview = str(payload.get("output_preview") or "")
    source_match = re.search(
        r"^\[OUTPUT_CONTRACT_SOURCE\]\s+(raw_compliant|legacy_normalized)\s*$",
        output_preview,
        re.MULTILINE,
    )
    if source_match:
        payload["output_contract_source"] = source_match.group(1)
    return payload


def _build_pipeline_task_prompt(instruction: str, plan_output: str) -> str:
    """Bind the implementation request to the exact PLAN output."""
    return (
        "[자동화 모드] 사용자 확인 없이 즉시 실행하세요.\n\n"
        f"[원래 지시문]\n{instruction}\n\n"
        f"[확정 PLAN 산출물]\n{plan_output}\n\n"
        "위 PLAN의 범위와 완료 조건만 TDD로 구현하세요. PLAN 밖 완료 상태를 만들지 마세요.\n"
        "1. 실패하는 테스트 작성 후 `python3 scripts/omc_pipeline_guard.py red-done <파일>` 실행\n"
        "2. 구현 후 테스트 GREEN 확인\n"
        "3. `python3 scripts/omc_tdd_check.py --staged` exit 0 확인\n"
        "만약 `VERDICT: BLOCK`이면 마지막에 `REASON_CODE: bad_entry_skill|metadata_missing|reroute_loop` 중 하나를 출력하세요.\n"
        "반드시 마지막 줄에 `VERDICT: PROCEED` (성공) 또는 `VERDICT: BLOCK` (실패)를 출력하세요."
        + _CRITIQUE_QUALITY_HINT
    )


def _pipeline_plan_output_payload(plan_output: str) -> dict[str, str]:
    """Persist the exact PLAN output needed for a deterministic resume."""
    return {
        "output": plan_output,
        "output_sha256": hashlib.sha256(plan_output.encode("utf-8")).hexdigest(),
    }


def _resume_plan_output(resume_data: dict[str, object]) -> str:
    """Restore a hash-bound PLAN output or fail closed."""
    steps = resume_data.get("steps")
    plan_state = steps.get("plan") if isinstance(steps, dict) else None
    if not isinstance(plan_state, dict):
        raise ValueError("resume_plan_output_missing")
    plan_output = plan_state.get("output")
    expected_hash = plan_state.get("output_sha256")
    if not isinstance(plan_output, str) or not plan_output:
        raise ValueError("resume_plan_output_missing")
    observed_hash = hashlib.sha256(plan_output.encode("utf-8")).hexdigest()
    if not isinstance(expected_hash, str) or not hmac.compare_digest(observed_hash, expected_hash):
        raise ValueError("resume_plan_output_hash_mismatch")
    return plan_output


def _finalize_skipped_pr(result: dict, finished_at: str, *, benchmark: bool = False) -> None:
    """Mark the optional PR stage as skipped for local benchmark runs."""
    result["pr_url"] = None
    _apply_benchmark_provenance(result, benchmark)
    result["steps"]["pr"] = _step_payload(
        "skipped",
        finished_at,
        finished_at,
        reason="skip_pr",
    )
    result["status"] = "completed"


def _apply_benchmark_provenance(result: dict, benchmark: bool) -> None:
    """Persist benchmark provenance without changing normal run schemas."""
    if benchmark:
        result["benchmark"] = True


def _restore_benchmark_provenance(result: dict, previous_result: dict) -> None:
    """Carry benchmark provenance across resume without widening normal runs."""
    if previous_result.get("benchmark") is True:
        result["benchmark"] = True


def _build_pipeline_execution_metrics(result: dict) -> dict[str, object]:
    """파이프라인 모드와 실제 오케스트레이션 경로를 공통 schema로 정규화한다."""
    mode = str(result.get("mode") or "full").strip().lower()
    identity = result.get("pipeline_identity")
    frozen_path = identity.get("skill_path") if isinstance(identity, dict) else None
    if isinstance(frozen_path, list) and all(isinstance(item, str) for item in frozen_path):
        skill_path = list(frozen_path)
    else:
        skill_path = omc_orchestrator.build_pipeline_skill_path(
            mode=mode,
            request=str(result.get("instruction") or ""),
            mode_source="legacy_api",
        )
    duration_ms = None
    if result.get("status") in _PIPELINE_TERMINAL_STATUSES:
        raw_duration = result.get("execution_duration_ms")
        if isinstance(raw_duration, (int, float)) and not isinstance(raw_duration, bool):
            duration_ms = int(raw_duration)
    return {
        "mode": mode,
        "skill_path": skill_path,
        "duration_ms": duration_ms,
    }


def _build_pipeline_identity(
    *,
    instruction: str,
    mode: str,
    mode_source: str,
    skill_path: list[str],
    requested_branch: str,
) -> dict[str, object]:
    """Bind a pipeline run and every resume to its original stage decision."""
    return {
        "schema_version": "omc-pipeline-identity/v1",
        "instruction_sha256": hashlib.sha256(instruction.encode("utf-8")).hexdigest(),
        "mode": mode,
        "mode_source": mode_source,
        "skill_path": list(skill_path),
        "requested_branch": requested_branch,
    }


def _pipeline_identity_matches(previous: object, current: dict[str, object]) -> bool:
    """Only resume receipts bound to the exact current v1 pipeline identity."""
    if not isinstance(previous, dict):
        return False
    if previous.get("schema_version") != "omc-pipeline-identity/v1":
        return False
    return previous == current


def _build_capability_observations(data: dict) -> list[dict[str, object]]:
    """Build step-scoped capability observations without inferring environment data."""
    steps = data.get("steps") if isinstance(data.get("steps"), dict) else {}
    observations: list[dict[str, object]] = []
    environment_fingerprint = os.environ.get("OMC_ENVIRONMENT_FINGERPRINT", "").strip()
    root_executor = str(data.get("executor") or "").strip()

    for step_id, step in sorted(steps.items(), key=lambda item: str(item[0])):
        if not isinstance(step, dict) or step.get("simulated") is True:
            continue
        status = str(step.get("status") or "unknown").strip().lower()
        executor = str(step.get("executor") or root_executor).strip()
        task_kind = str(step.get("task_kind") or "unknown").strip() or "unknown"
        observed_at = str(
            step.get("finished_at") or step.get("completed_at") or step.get("failed_at") or ""
        ).strip()
        if not executor or task_kind == "unknown" or status not in {"completed", "failed"}:
            continue
        observation: dict[str, object] = {
            "step_id": str(step_id),
            "executor": executor,
            "task_kind": task_kind,
            "domain": str(step.get("domain") or "unknown").strip() or "unknown",
            "policy_profile": str(step.get("policy_profile") or "balanced").strip() or "balanced",
            "observed_at": observed_at,
            "status": status,
        }
        step_environment = str(step.get("environment_fingerprint") or environment_fingerprint).strip()
        if step_environment:
            observation["environment_fingerprint"] = step_environment
        else:
            observation["reason_codes"] = ["missing_environment_fingerprint"]
        observations.append(observation)
    return observations


_PIPELINE_MAX_RETRIES = 3
_PIPELINE_MAX_SAME_VERDICT = 2  # 동일 verdict 연속 허용 횟수
_VERDICT_PATTERN = (
    r"^VERDICT\s*:\s*(APPROVE WITH NOTES|PROCEED|APPROVE|BLOCK|REVISE|HOLD)\s*$"
)
_OUTPUT_CONTRACT_PILOT_STAGES = {
    "plan": "plan",
    "plan_retry": "plan",
    "task": "task",
    "task_retry": "task",
    "critique": "critique-code",
    "review": "review",
}

_LITE_BRANCH_PREFIXES = ("fix/", "hotfix/", "chore/", "docs/")
_LITE_INSTRUCTION_MAX_LEN = 50


def _build_observed_metrics(data: dict) -> dict[str, object] | None:
    """실제 observed 실행을 운영 KPI 수집용 최소 schema로 정규화한다."""
    source_type = str(data.get("benchmark_source_type") or "").strip()
    if source_type not in {"observed_request", "observed_output"}:
        return None

    report = _build_benchmark_report(data)
    steps = data.get("steps") if isinstance(data.get("steps"), dict) else {}
    model_profiles = [
        str(step.get("model_profile") or "").strip()
        for step in steps.values()
        if isinstance(step, dict) and str(step.get("model_profile") or "").strip()
    ]
    skill_paths = [
        [item.strip() for item in step["skill_path"]]
        for step in steps.values()
        if isinstance(step, dict)
        and isinstance(step.get("skill_path"), list)
        and all(isinstance(item, str) and item.strip() for item in step["skill_path"])
    ]
    elapsed_ms = sum(
        int(step["elapsed_ms"])
        for step in steps.values()
        if isinstance(step, dict)
        and isinstance(step.get("elapsed_ms"), (int, float))
        and not isinstance(step.get("elapsed_ms"), bool)
    )
    policy_profile = str(
        data.get("policy_profile") or data.get("recommended_policy_profile") or ""
    ).strip()
    outcome = data.get("outcome") if isinstance(data.get("outcome"), str) else None
    quality_failure = data.get("quality_failure") if isinstance(data.get("quality_failure"), bool) else None
    cost_delta = data.get("cost_delta") if isinstance(data.get("cost_delta"), str) else None
    exclusion_reason = ""
    if bool(data.get("dry_run")):
        exclusion_reason = "dry-run observed result"
    elif bool(data.get("neutral_seed")):
        exclusion_reason = "neutral seed is not an eligible observed sample"
    eligible = not exclusion_reason
    policy_comparison_input = {
        "policy_profile": policy_profile,
        "outcome": outcome,
        "retry_count": int(report.get("retry_count") or 0),
        "quality_failure": quality_failure,
        "cost_delta": cost_delta,
        "eligible": eligible,
        "exclusion_reason": exclusion_reason,
    }
    if not eligible:
        policy_comparison = {
            "status": "excluded",
            "reason": exclusion_reason,
        }
    elif not policy_profile:
        policy_comparison = {
            "status": "pending",
            "reason": "policy profile is missing",
        }
    elif quality_failure is None:
        policy_comparison = {
            "status": "pending",
            "reason": "quality evidence is missing",
        }
    else:
        policy_comparison = omc_exec.classify_policy_comparison(
            recommended_policy_profile=policy_profile,
            outcome=outcome,
            retry_count=policy_comparison_input["retry_count"],
            quality_failure=quality_failure,
            cost_delta=cost_delta,
        )
    return {
        "source_type": source_type,
        "policy_pair": str(data.get("policy_pair") or "").strip(),
        "pipeline_success": bool(report.get("pipeline_success")),
        "model_profiles": model_profiles,
        "skill_paths": skill_paths,
        "elapsed_ms": elapsed_ms,
        "total_tokens": report.get("total_tokens"),
        "retry_count": int(report.get("retry_count") or 0),
        "had_reroute": bool(report.get("had_reroute")),
        "recovered_after_retry": bool(report.get("recovered_after_retry")),
        "comparison_pair_summary": report.get("comparison_pair_summary") or {},
        "policy_comparison_input": policy_comparison_input,
        "policy_comparison": policy_comparison,
    }


def _detect_pipeline_mode(branch: str, instruction: str, mode_arg: str) -> str:
    """pipeline 모드를 결정한다.

    Args:
        branch: feature 브랜치 이름
        instruction: 작업 지시문
        mode_arg: CLI --mode 값 ("auto" | "lite" | "full")

    Returns:
        "lite" 또는 "full"
    """
    if mode_arg in ("lite", "full"):
        return mode_arg

    # auto 감지
    if not branch:
        return "full"  # 빈 브랜치는 안전 fallback
    for prefix in _LITE_BRANCH_PREFIXES:
        if branch.startswith(prefix):
            return "lite"
    if len(instruction) <= _LITE_INSTRUCTION_MAX_LEN:
        return "lite"
    return "full"


def _save_pipeline_result(root: Path, data: dict) -> None:
    out = _get_result_path(root)
    out.parent.mkdir(parents=True, exist_ok=True)
    run_id = data.get("__run_id")
    if not isinstance(run_id, str) or not run_id.strip():
        run_id = datetime.now().strftime("%Y%m%dT%H%M%S") + "-" + str(uuid.uuid4())[:8]
        data["__run_id"] = run_id
    task_id = str(data.get("task_id") or "").strip()
    has_source_type = str(data.get("benchmark_source_type") or "").strip()
    has_policy_pair = str(data.get("policy_pair") or "").strip()
    task_meta: dict[str, object] = {}
    source_type = has_source_type
    observed_output_needs_schema = source_type == "observed_output" and any(
        not str(data.get(key) or "").strip()
        for key in (
            "comparison_scope",
            "baseline_response_sample",
            "candidate_response_sample",
        )
    )
    if task_id and (not has_source_type or not has_policy_pair or observed_output_needs_schema):
        task_meta_path = root / ".omc" / "tasks" / f"{task_id}.json"
        try:
            task_meta = json.loads(task_meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            task_meta = {}
        if isinstance(task_meta, dict):
            if not has_source_type:
                benchmark_source_type = str(task_meta.get("benchmark_source_type") or "").strip()
                if benchmark_source_type:
                    data["benchmark_source_type"] = benchmark_source_type
            if not has_policy_pair:
                policy_pair = str(task_meta.get("policy_pair") or "").strip()
                if policy_pair:
                    data["policy_pair"] = policy_pair
    source_type = str(data.get("benchmark_source_type") or "").strip()
    if source_type == "observed_output":
        _populate_observed_output_schema(data, task_meta if isinstance(task_meta, dict) else {})
    capability_observations = _build_capability_observations(data)
    if capability_observations:
        data["capability_observations"] = capability_observations
    observed_metrics = _build_observed_metrics(data)
    if observed_metrics is not None:
        data["observed_metrics"] = observed_metrics
    serialized = {k: v for k, v in data.items() if not str(k).startswith("__")}
    payload = json.dumps(serialized, ensure_ascii=False, indent=2)
    # 원자적 쓰기 (tmpfile → replace)
    tmp = out.parent / (out.name + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(out)
    # run 이력 분리 저장 (.omc/runs/{run_id}/result.json)
    try:
        run_path = root / ".omc" / "runs" / run_id / "result.json"
        run_path.parent.mkdir(parents=True, exist_ok=True)
        run_tmp = run_path.parent / "result.json.tmp"
        run_tmp.write_text(payload, encoding="utf-8")
        run_tmp.replace(run_path)
    except Exception as e:
        print(f"[PIPELINE] ⚠️  runs 이력 저장 실패 (무시): {e}")


def _populate_observed_output_schema(data: dict, task_meta: dict[str, object]) -> None:
    required_keys = (
        "comparison_scope",
        "baseline_response_sample",
        "candidate_response_sample",
    )
    missing_from_data = [
        key for key in required_keys if not str(data.get(key) or "").strip()
    ]
    if missing_from_data:
        for key in missing_from_data:
            value = str(task_meta.get(key) or "").strip()
            if value:
                data[key] = value

    if all(str(data.get(key) or "").strip() for key in required_keys):
        return

    rejected_reasons: dict[str, int] = {}
    for key in required_keys:
        if str(data.get(key) or "").strip():
            continue
        rejected_reasons[f"missing_{key}"] = 1
    if rejected_reasons:
        data["dataset_rejected_observed_output_case_count"] = 1
        data["dataset_rejected_observed_output_reasons"] = rejected_reasons

    # observed_output benchmark payload is only valid when the full schema exists.
    for key in ("benchmark_source_type", "policy_pair", *required_keys):
        data.pop(key, None)





def _grep_verdict(output: str) -> str | None:
    """LLM 출력에서 VERDICT: <판정> 키워드를 추출한다."""
    m = re.search(_VERDICT_PATTERN, output, re.IGNORECASE | re.MULTILINE)
    if m:
        return m.group(1).upper()
    return None


def _quality_verdict_succeeded(step_name: str, verdict: str | None) -> bool:
    """Return whether a critique/review verdict completes its quality loop."""
    if step_name not in {"critique", "review"}:
        return False
    return verdict in {"PROCEED", "APPROVE", "APPROVE WITH NOTES"}


def _pilot_stage_for_step(step_name: str) -> str | None:
    return _OUTPUT_CONTRACT_PILOT_STAGES.get(str(step_name).strip().lower())


def _normalize_pipeline_output(
    *, step_name: str, output: str, executor: str | None = None
) -> str:
    """Normalize output-contract pilot stages without touching other steps."""
    stage = _pilot_stage_for_step(step_name)
    if stage is None:
        return output
    source = omc_output.contract_source(output, stage=stage)
    normalized = omc_output.normalize_output(output, stage=stage)
    if executor == "codex" and stage in {"plan", "task", "review"}:
        parsed = omc_output.parse_envelope(normalized)
        readability_outcome = (
            "blocked" if parsed["outcome"] in {"blocked", "unresolved"} else "ready"
        )
        errors = codex_readability.validate_output(
            normalized, stage=stage, outcome=readability_outcome
        )
        if errors:
            raise omc_output.OutputContractError(
                f"readability contract failed: {', '.join(errors)}"
            )
    marker = f"[OUTPUT_CONTRACT_SOURCE] {source}"
    return f"{marker}\n{normalized}"


def _attach_executor_stderr(output: str, stderr: str) -> str:
    """Preserve executor diagnostics without letting them alter the terminal contract."""
    diagnostics = [
        f"[EXECUTOR_STDERR] {line}"
        for line in str(stderr).splitlines()
        if line.strip()
    ]
    if not diagnostics:
        return output
    lines = str(output).splitlines()
    return "\n".join([*lines[:-2], *diagnostics, *lines[-2:]])


def _plan_requires_rework(verdict: str | None) -> bool:
    return verdict in {"HOLD", "REVISE"}


def _mark_plan_rework_payload(
    payload: dict[str, object],
    *,
    step_name: str,
    verdict: str,
) -> None:
    """Persist the actual Plan rework verdict and its matching failure metadata."""
    normalized_verdict = str(verdict).strip().upper()
    payload["verdict"] = normalized_verdict
    payload.update(
        _build_failure_metadata(
            step_name=step_name,
            status=str(payload.get("status") or ""),
            verdict=normalized_verdict,
        )
    )


def step_verdict_allowed(output: str, allowed_verdicts: list[str]) -> bool:
    verdict = _grep_verdict(output)
    allowed = {str(item).strip().upper() for item in allowed_verdicts if str(item).strip()}
    return verdict in allowed


_UNSET_VERDICT = object()  # prev_verdict 초기 sentinel — None 과 구분
# 반복 critique를 해결하지 못한 상태에서 plan을 다시 실행하면 같은 준비 왕복을
# 반복하므로, 사용자 HOLD로 넘기고 명시적 재설계를 기다린다.
_CRITIQUE_AUTO_RETRY_MAX = 0  # critique 루프 탈출 후 plan 자동 재진입 최대 횟수
_TASK_AUTO_RETRY_MAX = 2      # critique 루프 탈출 후 task 자동 재실행 최대 횟수
_PLAN_RETRY_REASON_CODE_PATTERN = re.compile(r"^REASON_CODE\s*:\s*(.+)$", re.IGNORECASE | re.MULTILINE)

# critique가 REVISE 판정을 반복하는 핵심 기준 — task 프롬프트에 사전 주입
_CRITIQUE_QUALITY_HINT = (
    "\n\n[critique 품질 기준 — 반드시 충족]\n"
    "- 예외·오류는 침묵 실패 없이 명시적으로 처리(로깅 또는 raise)\n"
    "- 상태 집합은 완전해야 함 (완료·실패 외 취소·타임아웃·보류 포함)\n"
    "- 최근성 윈도우: 전체 스캔 대신 최근 N개 또는 기간 기준 필터 제공\n"
    "- 모든 공개 함수에 타입 힌트와 docstring\n"
    "- 구현 전 TDD(RED→GREEN→REFACTOR) 절차 준수\n"
    "- 데이터 품질 실패(invalid_started_at 등)는 의사결정 흐름에서 명시적으로 분기 처리\n"
    "- 환경변수 의존 정책은 코드 내 기본값을 명시하고 환경마다 동일 판정 보장\n"
    "- 조건 분기마다 단위 테스트 + 운영 기본값을 docstring/주석으로 문서화\n"
)


def _extract_critique_issues(output: str) -> str:
    """critique 출력에서 VERDICT 줄 직전 최대 30줄을 이슈 텍스트로 추출한다.

    VERDICT 줄이 없으면 전체 텍스트를 반환한다.
    빈 입력이면 빈 문자열을 반환한다.
    """
    if not output:
        return ""
    lines = output.splitlines()
    verdict_idx = None
    for i, line in enumerate(lines):
        if re.search(r"VERDICT\s*:", line, re.IGNORECASE):
            verdict_idx = i
            break
    if verdict_idx is None:
        return output
    start = max(0, verdict_idx - 30)
    return "\n".join(lines[start:verdict_idx])


_TASK_BLOCK_REASON_CODE_KEYWORDS = (
    "bad_entry_skill",
    "metadata_missing",
    "reroute_loop",
    "test_failure",
    "tdd_gate_failure",
    "scope_violation",
    "quality_unresolved",
)

_TASK_RETRY_VERDICT_CONTRACT = (
    "반드시 마지막 줄에 `VERDICT: PROCEED` (성공) 또는 `VERDICT: BLOCK` (실패)를 출력하세요.\n"
    "BLOCK이면 바로 이전 줄에 `REASON_CODE: test_failure|tdd_gate_failure|scope_violation|"
    "quality_unresolved|bad_entry_skill|metadata_missing|reroute_loop` 중 하나를 출력하세요."
)


def _build_task_retry_prompt(
    *,
    instruction: str,
    issues: str,
    issue_source: str,
) -> str:
    """Build one retry prompt whose machine-readable output contract is last."""
    normalized_source = str(issue_source or "critique").strip().lower()
    source_label = "review" if normalized_source == "review" else "critique"
    issues_section = f"\n\n[{source_label} 지적 사항]\n{issues}\n" if issues else ""
    return (
        "[자동화 모드] 사용자 확인 없이 즉시 실행하세요.\n\n"
        f"{instruction}\n\n"
        f"이전 {source_label}에서 다음 문제가 지적됐습니다. 이를 수정해 재구현하세요."
        f"{issues_section}"
        "TDD로 구현하세요.\n"
        "1. 실패하는 테스트 작성 후 `python3 scripts/omc_pipeline_guard.py red-done <파일>` 실행\n"
        "2. 구현 후 테스트 GREEN 확인\n"
        "3. `python3 scripts/omc_tdd_check.py --staged` exit 0 확인\n"
        + _CRITIQUE_QUALITY_HINT
        + _TASK_RETRY_VERDICT_CONTRACT
    )


def _extract_task_reason_codes(output: str) -> list[str]:
    """Extract structured task BLOCK reason codes from provider output."""
    if not output:
        return []
    codes: list[str] = []
    for match in _PLAN_RETRY_REASON_CODE_PATTERN.finditer(output):
        raw_codes = match.group(1)
        for raw_code in re.split(r"[,\s]+", raw_codes):
            code = raw_code.strip().lower()
            if code in _TASK_BLOCK_REASON_CODE_KEYWORDS and code not in codes:
                codes.append(code)
    return codes


def _extract_orchestration_reason_codes(output: str) -> list[str]:
    """Backward-compatible alias for callers using the former parser name."""
    return _extract_task_reason_codes(output)


def _ensure_block_without_reason_code(
    *,
    step_name: str,
    verdict: str | None,
    reason_codes: list[str],
) -> list[str]:
    """task/task_retry가 이유 없는 BLOCK을 내면 공통 fallback reason code를 채운다."""
    if (
        str(step_name).strip().lower() in {"task", "task_retry"}
        and str(verdict or "").strip().upper() == "BLOCK"
        and not reason_codes
    ):
        return ["block_without_reason_code"]
    return reason_codes


def _bounded_output_evidence(
    output: str,
    *,
    preview_limit: int = 300,
    tail_limit: int = 1200,
) -> dict[str, str]:
    """Keep bounded audit evidence without persisting full provider output."""
    normalized = str(output or "")
    return {
        "output_preview": normalized[:preview_limit],
        "output_tail": normalized[-tail_limit:],
        "output_sha256": hashlib.sha256(normalized.encode("utf-8")).hexdigest(),
    }

def _get_critique_context(root: Path, max_diff_lines: int = 200) -> str:
    """staged diff + TDD 결과를 critique 컨텍스트로 반환한다.

    instruction(구현 의도) 없이 코드 자체만 포함해 critique 편향을 방지한다.
    """
    import subprocess as _sp

    diff_proc = _sp.run(
        ["git", "diff", "--staged", "--stat"],
        cwd=str(root), capture_output=True, text=True,
    )
    diff_detail = _sp.run(
        ["git", "diff", "--staged"],
        cwd=str(root), capture_output=True, text=True,
    )
    diff_text = diff_detail.stdout or "(staged 변경 없음)"
    diff_lines = diff_text.splitlines()
    if len(diff_lines) > max_diff_lines:
        diff_text = "\n".join(diff_lines[:max_diff_lines]) + f"\n... (이하 {len(diff_lines) - max_diff_lines}줄 생략)"

    tdd_proc = _sp.run(
        [__import__("sys").executable, "scripts/omc_tdd_check.py", "--staged"],
        cwd=str(root), capture_output=True, text=True,
    )
    tdd_result = (tdd_proc.stdout + tdd_proc.stderr).strip() or "(TDD 결과 없음)"

    return (
        f"[staged diff 요약]\n{diff_proc.stdout.strip() or '(없음)'}\n\n"
        f"[staged diff 전체]\n{diff_text}\n\n"
        f"[TDD 게이트 결과]\n{tdd_result}"
    )



# Explicit detached execution context. No ambient mode switch or latest-file lookup.
_DETACHED_EXECUTION = None


def _provider_record_dir(root, context):
    return Path(root).resolve()/'.omc/state/output-provider-records'/context['work_id']/context['report_id']


def _reserve_provider_capture(root, entry, context, argv):
    directory=_provider_record_dir(root,context)
    omc_output._local_file(root,directory/'request.json',must_exist=False)
    directory.parent.mkdir(parents=True,exist_ok=True);directory.mkdir(mode=0o700)
    request={'schema_version':'omc-provider-request/v1','context':context,
             'context_reference':{'path':str(entry['context']),'sha256':entry['context_sha256']},
             'argv':list(argv),'cwd':str(Path(root).resolve()),'started_epoch':time.time()}
    raw=omc_output._json_bytes(request)
    omc_output._write_record_file(directory/'request.json',raw)
    omc_output._read_pinned(root,directory/'request.json',hashlib.sha256(raw).hexdigest())
    return {'directory':directory,'request_sha256':hashlib.sha256(raw).hexdigest()}


def _finish_provider_capture(root, capture, stdout, stderr, return_code, timed_out, *, capture_error=None):
    directory=capture['directory'];streams={}
    for name,raw in [('stdout',stdout),('stderr',stderr)]:
        # A missing capture is unknown, never certified as an empty stream.
        captured=isinstance(raw,bytes)
        if raw is not None and not captured:raise omc_output.OutputContractError('provider_bytes_required')
        data=raw if captured else b''
        file=directory/(name+'.bin');omc_output._write_record_file(file,data)
        pin=hashlib.sha256(data).hexdigest();omc_output._read_pinned(root,file,pin)
        streams[name]={'file':file.name,'sha256':pin,'size':len(data),'captured':captured}
    value={'schema_version':'omc-provider-capture/v1','request_sha256':capture['request_sha256'],
           'return_code':return_code,'timed_out':timed_out,'streams':streams,
           'capture_complete':all(v['captured'] for v in streams.values()) and isinstance(return_code,int),
           'capture_error':capture_error,'finished_epoch':time.time(),
           'claim_boundary':'RAW_PROVIDER_RETURN_NOT_BUSINESS_VERDICT'}
    raw=omc_output._json_bytes(value);temp=directory/'result.tmp';final=directory/'result.json'
    omc_output._write_record_file(temp,raw)
    omc_output._read_pinned(root,temp,hashlib.sha256(raw).hexdigest())
    for v in streams.values():omc_output._read_pinned(root,directory/v['file'],v['sha256'])
    os.link(temp,final)
    return {'path':str(final),'sha256':hashlib.sha256(raw).hexdigest()}


def _verify_provider_capture(root, reference, context):
    directory=_provider_record_dir(root,context)
    file=omc_output._local_file(root,reference['path'])
    if file!=directory/'result.json':raise omc_output.OutputContractError('provider_record_location_mismatch')
    result=json.loads(omc_output._read_pinned(root,file,reference['sha256']))
    request=json.loads(omc_output._read_pinned(root,directory/'request.json',result['request_sha256']))
    if (result.get('schema_version')!='omc-provider-capture/v1' or request.get('context')!=context
            or request.get('cwd')!=str(Path(root).resolve()) or set(result['streams'])!={'stdout','stderr'}):
        raise omc_output.OutputContractError('provider_record_context_mismatch')
    for name,stream in result['streams'].items():
        if stream['file']!=name+'.bin':raise omc_output.OutputContractError('provider_stream_path_mismatch')
        data=omc_output._read_pinned(root,directory/stream['file'],stream['sha256'])
        if len(data)!=stream['size']:raise omc_output.OutputContractError('provider_stream_size_mismatch')
    return result


def _detached_step_context(root, step_name):
    execution=_DETACHED_EXECUTION
    if execution is None:return None
    if Path(root).resolve()!=execution['root']:raise omc_output.OutputContractError('execution_root_mismatch')
    if not execution['entries']:raise omc_output.OutputContractError('no_approved_output_attempt')
    entry=execution['entries'].pop(0)
    if entry['step_name']!=step_name:raise omc_output.OutputContractError('output_step_order_mismatch')
    ctx=omc_output.load_output_context(root,entry['context'],entry['context_sha256'])
    if ctx['stage']!=_pilot_stage_for_step(step_name):raise omc_output.OutputContractError('output_stage_mismatch')
    return entry,ctx


def consume_detached_step(root, entry, context, display, *, native_exit):
    manifest=omc_output.record_path(root,context)
    raw=omc_output._local_file(root,manifest).read_bytes()
    doc=omc_output.read_record(root,manifest,hashlib.sha256(raw).hexdigest(),context,display=display)
    # This is the outer provider's exit, not a nested completion CLI's exit.
    if native_exit!=0:raise omc_output.OutputContractError('output_delivery_exit_mismatch')
    if context['stage']=='task':
        if doc['source_kind']!='completion_gate':raise omc_output.OutputContractError('task_requires_completion_gate')
        from omc_pipeline_guard import evaluate_task_completion
        evaluation=evaluate_task_completion(Path(root),Path(doc['gate_binding']['verification_file']),expected_session_id=context['session_id'])
        if doc['machine_payload']['outcome']!=evaluation['outcome'] or not display.startswith(evaluation['first']+'\n'):
            raise omc_output.OutputContractError('task_evaluation_mismatch')
    return {**doc,'record_reference':{'path':str(manifest),'sha256':hashlib.sha256(raw).hexdigest()}}


def detached_pipeline_cli(root, execution_file, execution_pin, callback):
    """Capture program diagnostics separately; only the last confirmed view is shown.

    This opt-in API is also used by the public pipeline --output-execution flags.
    Captured diagnostics/records do not prove a native model obeyed the prompt.
    """
    import contextlib, io
    global _DETACHED_EXECUTION
    if _DETACHED_EXECUTION is not None:raise omc_output.OutputContractError('nested_detached_execution')
    raw=omc_output._read_pinned(root,execution_file,execution_pin)
    spec=json.loads(raw)
    if (spec.get('schema_version')!='omc-output-execution/v1' or spec.get('output_mode')!='detached_v1'
            or not isinstance(spec.get('entries'),list) or not spec['entries']):
        raise omc_output.OutputContractError('explicit_output_execution_required')
    try:
        from omc_workflow_validation import output_capabilities
        consumer_modes=output_capabilities()['output_modes']
    except (ImportError,AttributeError,KeyError):
        raise omc_output.OutputContractError('output_consumer_unsupported')
    if 'detached_v1' not in consumer_modes or 'detached_v1' not in omc_output.capabilities()['output_modes']:
        raise omc_output.OutputContractError('output_capability_unsupported')
    seen=set()
    for entry in spec['entries']:
        context=omc_output.load_output_context(root,entry['context'],entry['context_sha256'])
        key=(context['work_id'],context['report_id'])
        if key in seen or context['stage']!=_pilot_stage_for_step(entry['step_name']):
            raise omc_output.OutputContractError('ambiguous_output_execution')
        seen.add(key)
    first=spec['entries'][0];context=omc_output.load_output_context(root,first['context'],first['context_sha256'])
    # Exclusive diagnostics reservation happens before any provider call.
    dest=omc_output.record_path(root,context).parent.parent/(context['report_id']+'-diagnostics')
    omc_output._local_file(root,dest,must_exist=False);dest.mkdir(parents=True)
    stdout=io.StringIO();stderr=io.StringIO()
    _DETACHED_EXECUTION={'root':Path(root).resolve(),'entries':list(spec['entries']),'last':None,'delivery_failed':False,'transport_errors':[]}
    try:
        with contextlib.redirect_stdout(stdout),contextlib.redirect_stderr(stderr):
            result=callback()
        last=_DETACHED_EXECUTION['last'];delivery_failed=_DETACHED_EXECUTION['delivery_failed']
    finally:
        errors=_DETACHED_EXECUTION['transport_errors']
        _DETACHED_EXECUTION=None
        if errors:omc_output._write_record_file(dest/'errors.json',omc_output._json_bytes(errors))
        omc_output._write_record_file(dest/'stdout.txt',stdout.getvalue().encode('utf-8'))
        omc_output._write_record_file(dest/'stderr.txt',stderr.getvalue().encode('utf-8'))
    if delivery_failed or last is None or result not in (0,1):
        print('판정: 진행 보류\n기록 전달 또는 실행 종료를 확인하지 못했습니다.',file=sys.stderr)
        return 2 if delivery_failed or last is None else result
    # Recheck the last record/context before the final presentation boundary.
    omc_output._context(root,last['context'])
    ref=last['record_reference']
    omc_output.read_record(root,ref['path'],ref['sha256'],last['context'],display=last['display'])
    captured=_verify_provider_capture(root,last['provider_capture'],last['context'])
    if (captured['return_code']!=0 or captured['timed_out'] or not captured['capture_complete']):
        raise omc_output.OutputContractError('provider_delivery_unconfirmed')
    if result==0:omc_output._write_display(last['display'])
    else:print('판정: 진행 보류\n실행 원문을 별도 보존했습니다. 미충족 항목을 확인해 주세요.')
    return result


def _run_pipeline_step(
    root: Path,
    step_name: str,
    prompt: str,
    executor: str,
    timeout_sec: int,
    *,
    dry_run: bool = False,
    isolated: bool = False,
    sandbox_mode: str = "workspace-write",
    allow_fallback: bool = True,
    strict_workspace: bool = False,
    model_override: str | None = None,
) -> tuple[int, str]:
    """단일 파이프라인 스텝을 LLM으로 실행하고 (returncode, output)을 반환한다.

    isolated=True 이면 이전 세션 컨텍스트 없이 새 컨텍스트로 실행한다.
    critique/review 스텝에 사용해 task 대화 이력과 격리한다.
    """
    pilot_stage = _pilot_stage_for_step(step_name)
    try:detached=_detached_step_context(root,step_name)
    except (OSError,ValueError,KeyError,TypeError):
        return 2, '판정 기록의 실행 조건을 확인하지 못했습니다. 후속 진행을 보류합니다.'
    if detached:
        entry,context=detached
        prompt=(f"{prompt.rstrip()}\n\n별도 기록 모드 detached_v1. 사용자 최종 답변은 발행 CLI의 한글 stdout 바이트와 정확히 같아야 합니다. "
                f"실행 문맥: {entry['context']} / SHA-256: {entry['context_sha256']}. "
                "scripts/omc_output_contract.py publish(일반 선언) 또는 완료 가드의 --output-mode detached_v1 경로로 원문과 기계판정을 먼저 발행하세요. "
                "OMC_OUTPUT·VERDICT·기록 경로/해시는 최종 사용자 답변에 붙이지 마세요. 발행 실패 시 완료/승인을 주장하지 마세요.")
    if pilot_stage and not detached:
        prompt = f"{prompt.rstrip()}\n\n{omc_output.prompt_contract(pilot_stage)}"
        if executor == "codex" and pilot_stage in {"plan", "task", "review"}:
            prompt = f"{prompt}\n{codex_readability.prompt_contract(pilot_stage)}"
    if dry_run:
        if detached:return 2, "모의 실행은 실제 기록 발행으로 간주하지 않습니다."
        print(f"  [DRY-RUN] {step_name} 시뮬레이션")
        # review 스텝은 APPROVE, 그 외는 PROCEED (verdict 일관성)
        dry_verdict = "APPROVE" if step_name == "review" else "PROCEED"
        dry_output = f"[DRY-RUN] {step_name}\nVERDICT: {dry_verdict}"
        return 0, _normalize_pipeline_output(step_name=step_name, output=dry_output)

    exec_script = Path(__file__).resolve().parent / "omc_exec.py"
    if not exec_script.exists():
        return 1, f"[ERROR] omc_exec.py 없음"

    prompt_file = None
    provider_capture = None
    proc = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            suffix=".md",
            prefix="omc_pipeline_prompt_",
            delete=False,
            encoding="utf-8",
        ) as tf:
            tf.write(prompt)
            prompt_file = tf.name

        cmd = [
            sys.executable,
            str(exec_script),
            "--target", str(root),
            "--prompt-file", str(prompt_file),
            "--executor", executor,
            "--execution-mode", "headless",
            "--timeout-sec", str(timeout_sec),
            "--sandbox-mode", sandbox_mode,
        ]
        if not allow_fallback:
            cmd.append("--disable-fallback")
        if strict_workspace:
            cmd.append('--strict-workspace')
        if model_override:
            cmd.extend(['--codex-model', model_override])
        if step_name in {"review", "safe_review", "critique", "safe_critique"}:
            cmd += ["--task-kind", "review"]
        else:
            cmd += ["--task-kind", "task"]
        if detached:
            # Reserve against the frozen deadline; do not extend it to a minimum.
            remaining=int(context['deadline_epoch']-time.time())
            if remaining<=0:return 2, '기록 발행 마감 전에 실행을 마칠 예산이 없습니다.'
            timeout_sec=min(timeout_sec,remaining)
            cmd[cmd.index('--timeout-sec')+1]=str(timeout_sec)
        provider_capture=_reserve_provider_capture(root,entry,context,cmd) if detached else None
        if detached:omc_output._context(root,context)
        proc = subprocess.Popen(
            cmd, cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=not bool(detached), start_new_session=True,
        )
        timed_out = False

        def _kill_proc_group() -> None:
            nonlocal timed_out
            timed_out = True
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

        timer_seconds=min(timeout_sec,max(0,context['deadline_epoch']-time.time())) if detached else timeout_sec
        timer = threading.Timer(timer_seconds, _kill_proc_group)
        try:
            timer.start()
            stdout, stderr = proc.communicate()
        finally:
            timer.cancel()

        provider_reference=None
        if detached:
            provider_reference=_finish_provider_capture(root,provider_capture,stdout,stderr,proc.returncode,timed_out)
        if timed_out:
            if detached:_DETACHED_EXECUTION['delivery_failed']=True
            return 124, f"[ERROR] 타임아웃 ({timeout_sec}s) — 프로세스 그룹 종료"

        stdout_output = stdout.decode('utf-8') if detached else (stdout or "").strip()
        stderr_output = stderr.decode('utf-8',errors='replace') if detached else (stderr or "").strip()
        return_code = int(proc.returncode)
        if detached:
            try:
                omc_output._context(root,context)
                doc=consume_detached_step(root,entry,context,stdout_output,native_exit=return_code)
                captured=_verify_provider_capture(root,provider_reference,context)
                if not captured['capture_complete']:raise omc_output.OutputContractError('provider_capture_incomplete')
                _DETACHED_EXECUTION['last']={**doc,'context':context,'provider_capture':provider_reference}
                return return_code, doc['raw_source']
            except (OSError,ValueError,KeyError,TypeError) as exc:
                _DETACHED_EXECUTION['transport_errors'].append({'step':step_name,'exception_type':type(exc).__name__,'message':str(exc)})
                _DETACHED_EXECUTION['delivery_failed']=True
                return 2, '판정 기록과 실행 원문이 일치하지 않아 후속 진행을 보류합니다.'
        if return_code == 0 and pilot_stage:
            try:
                output = _normalize_pipeline_output(
                    step_name=step_name, output=stdout_output, executor=executor
                )
                output = _attach_executor_stderr(output, stderr_output)
            except omc_output.OutputContractError as exc:
                combined = f"{stdout_output}\n{stderr_output}".strip()
                return 65, f"{combined}\n[OUTPUT_CONTRACT_ERROR] {exc}"
        else:
            output = f"{stdout_output}\n{stderr_output}".strip()
        return return_code, output
    except Exception as exc:
        if detached:
            _DETACHED_EXECUTION['transport_errors'].append({'step':step_name,'exception_type':type(exc).__name__,'message':str(exc)})
            _DETACHED_EXECUTION['delivery_failed']=True
            if provider_capture is not None:
                failure={'exception_type':type(exc).__name__,'message':str(exc),
                         'provider_return_code':getattr(proc,'returncode',None),'capture_may_be_partial':True}
                try:omc_output._write_record_file(provider_capture['directory']/'error.json',omc_output._json_bytes(failure))
                except (OSError,ValueError):pass  # storage itself may be unavailable
            return 2, '실행 원문 보존 또는 기록 전달을 확인하지 못했습니다. 후속 진행을 보류합니다.'
        return 1, f"[ERROR] {exc}"
    finally:
        if prompt_file:
            try:
                Path(prompt_file).unlink()
            except OSError:
                pass



def _ensure_staged(root: Path, dry_run: bool, label: str = "TASK") -> None:
    """미staged 파일을 안전 범위에서만 자동 스테이징한다."""
    if dry_run:
        return
    unstaged = subprocess.run(
        ["git", "diff", "--name-only"],
        capture_output=True, text=True, cwd=str(root),
    ).stdout.strip()
    if not unstaged:
        return
    staged = subprocess.run(
        ["git", "diff", "--staged", "--name-only"],
        capture_output=True, text=True, cwd=str(root),
    ).stdout.strip()
    unstaged_files = [line.strip() for line in unstaged.splitlines() if line.strip()]
    deny_prefixes = (".omc/", ".cursor/", ".git/", ".claude/", ".gemini/")
    allow_prefixes = ("scripts/", "dashboard/", "src/", "tests/")
    extra_allow = os.environ.get("OMC_PIPELINE_STAGE_ALLOW_PREFIXES", "").strip()
    if extra_allow:
        dynamic = tuple(p.strip() for p in extra_allow.split(",") if p.strip())
        allow_prefixes = (*allow_prefixes, *dynamic)
    safe_files = [
        path for path in unstaged_files
        if path.startswith(allow_prefixes) and not path.startswith(deny_prefixes)
    ]
    blocked_files = [path for path in unstaged_files if path not in safe_files]

    if safe_files:
        subprocess.run(["git", "add", "--", *safe_files], cwd=str(root))
        level = "⚠️" if not staged else "ℹ️"
        print(f"[PIPELINE] {level} {label} 후 안전 파일만 자동 스테이징: {len(safe_files)}개")
    if blocked_files:
        print(f"[PIPELINE] ⚠️  {label} 후 자동 스테이징 제외 파일 감지({len(blocked_files)}개) — 수동 검토 필요")


def cmd_safe_pipeline(
    root: Path,
    *,
    instruction: str,
    contract_path: Path,
    executor_pref: str,
    max_time: int,
) -> int:
    """Run the Phase A pipeline in an isolated clone and promote only a branch ref."""
    try:
        contract = autopilot_workspace.load_work_contract(contract_path)
    except autopilot_workspace.AutopilotWorkspaceError as exc:
        print(f"[SAFE PIPELINE] blocked: {exc}", file=sys.stderr)
        return 1
    executor = _detect_executor(executor_pref)
    if executor != "codex" or contract["executor"] != "codex":
        print("[SAFE PIPELINE] blocked: executor_confinement_unsupported", file=sys.stderr)
        return 1

    try:
        approved_mission = omc_mission.load_mission_packet(
            contract_path.parent / contract['mission_packet_path']
        ) if contract.get('schema_version') == autopilot_workspace.WORK_CONTRACT_SCHEMA_VERSION_V2 else None
        if approved_mission is not None and approved_mission['packet_sha256'] != contract['mission_packet_sha256']:
            print('[SAFE PIPELINE] blocked: mission_packet_contract_mismatch', file=sys.stderr)
            return 1
        if approved_mission is not None and approved_mission['schema_version'] == omc_mission.SINGLE_APPROVAL_SCHEMA_VERSION:
            policy = approved_mission['execution']
            max_time = min(max_time, policy['max_time_sec'], int(policy['approval_expires_epoch'] - time.time()))
            if max_time < 1:
                print('[SAFE PIPELINE] blocked: single_approval_deadline_exceeded', file=sys.stderr)
                return 1
    except (KeyError, OSError, ValueError, omc_mission.MissionError) as exc:
        print(f'[SAFE PIPELINE] blocked: {exc}', file=sys.stderr)
        return 1
    deadline_monotonic = time.monotonic() + max_time
    stage_count = 3 if contract["pipeline_mode"] == "full" else 2
    stage_timeout = max(1, max_time // stage_count)

    def remaining_stage_timeout() -> int | None:
        remaining = deadline_monotonic - time.monotonic()
        if remaining < 1:
            return None
        return min(stage_timeout, int(remaining))

    def run_task(workspace_root: Path, prompt: str) -> tuple[int, str]:
        timeout = remaining_stage_timeout()
        if timeout is None:
            return 124, "[ERROR] pipeline_deadline_exceeded"
        return _run_pipeline_step(
            workspace_root,
            "safe_task",
            prompt,
            executor,
            timeout,
            isolated=True,
            sandbox_mode="workspace-write",
            allow_fallback=False,
            strict_workspace=bool(approved_mission is not None and approved_mission['schema_version'] == omc_mission.SINGLE_APPROVAL_SCHEMA_VERSION),
            model_override=(approved_mission.get('execution', {}).get('codex_model') if approved_mission else None),
        )

    def run_review(workspace_root: Path, prompt: str) -> tuple[int, str]:
        timeout = remaining_stage_timeout()
        if timeout is None:
            return 124, "[ERROR] pipeline_deadline_exceeded"
        return _run_pipeline_step(
            workspace_root,
            "safe_review",
            prompt,
            executor,
            timeout,
            isolated=True,
            sandbox_mode="read-only",
            allow_fallback=False,
            model_override=(approved_mission.get('execution', {}).get('codex_model') if approved_mission else None),
        )

    def run_critique(workspace_root: Path, prompt: str) -> tuple[int, str]:
        timeout = remaining_stage_timeout()
        if timeout is None:
            return 124, "[ERROR] pipeline_deadline_exceeded"
        return _run_pipeline_step(
            workspace_root,
            "safe_critique",
            prompt,
            executor,
            timeout,
            isolated=True,
            sandbox_mode="read-only",
            allow_fallback=False,
        )

    runs_parent = Path(
        os.environ.get(
            "OMC_AUTOPILOT_SAFE_RUNS",
            str(Path(tempfile.gettempdir()) / "omc-autopilot-safe-runs"),
        )
    ).resolve()
    result = autopilot_safe.run_safe_pipeline(
        source=root,
        contract_path=contract_path,
        instruction=instruction,
        task_runner=run_task,
        critique_runner=run_critique if contract["pipeline_mode"] == "full" else None,
        review_runner=run_review,
        workspace_parent=runs_parent,
        deadline_monotonic=deadline_monotonic,
        expected_contract_sha256=contract['contract_sha256'],
    )
    completed_stages = set(result.get("completed_stages") or [])
    stage_order = ["task", "verification"]
    if contract["pipeline_mode"] == "full":
        stage_order.append("critique")
    stage_order.append("review")
    stage_order.append("promotion")
    if approved_mission is not None and approved_mission['schema_version'] == omc_mission.SINGLE_APPROVAL_SCHEMA_VERSION:
        stage_order = ['red', 'task', 'verification', 'independent_verification', 'review', 'completion_gate', 'candidate']
    blocked_stage = next(
        (stage for stage in stage_order if stage not in completed_stages),
        None,
    )
    steps = {
        stage: {
            "status": (
                "completed"
                if stage in completed_stages
                else "blocked"
                if result.get("status") == "blocked" and stage == blocked_stage
                else "not_completed"
            )
        }
        for stage in stage_order
    }
    persisted = {
        **result,
        "instruction": instruction,
        "branch": (None if contract['promotion_policy'] == 'isolated_candidate_only'
                   else result.get("candidate_branch") or contract["candidate_branch"]),
        "mode": contract["pipeline_mode"],
        "safe_execution": True,
        "work_contract_sha256": contract["contract_sha256"],
        "steps": steps,
    }
    _save_pipeline_result(root, persisted)
    if result.get("status") == "candidate_ready":
        if contract['promotion_policy'] == 'isolated_candidate_only':
            print(f"[SAFE PIPELINE] isolated candidate ready: {result.get('isolated_workspace')} ({result.get('candidate_commit')})")
            return 0
        print(
            "[SAFE PIPELINE] candidate ready: "
            f"{result.get('candidate_branch')} ({result.get('candidate_commit')})"
        )
        return 0
    print(f"[SAFE PIPELINE] blocked: {result.get('reason_code')}", file=sys.stderr)
    return 1


def cmd_freeze_work_contract(
    root: Path,
    *,
    instruction: str,
    run_id: str,
    allowed_paths: list[str],
    allowed_operations: list[str],
    change_class: str,
    test_policy: str,
    verification_commands: list[list[str]],
    mode: str,
    branch: str,
    output: Path,
    mission_packet_path: Path,
    mission_approval_path: Path,
    mission_approval_session_id: str,
) -> int:
    """Bind an approved task scope to the current clean source identity."""
    resolved_root = root.resolve()
    resolved_output = output.resolve()
    if resolved_output == resolved_root or resolved_root in resolved_output.parents:
        print("[SAFE PIPELINE] blocked: work_contract_output_inside_source", file=sys.stderr)
        return 1
    identity = autopilot_workspace.source_identity(resolved_root)
    if identity["clean"] != "true":
        print("[SAFE PIPELINE] blocked: source_worktree_not_clean", file=sys.stderr)
        return 1
    resolved_packet = mission_packet_path.resolve()
    resolved_approval = mission_approval_path.resolve()
    try:
        packet_relative = resolved_packet.relative_to(resolved_output.parent)
        approval_relative = resolved_approval.relative_to(resolved_output.parent)
        packet = omc_mission.load_mission_packet(resolved_packet)
        if resolved_approval.is_symlink():
            raise omc_mission.MissionError("mission_approval_symlink")
        approval_bytes = resolved_approval.read_bytes()
        approval = json.loads(approval_bytes.decode("utf-8"))
        omc_mission.validate_mission_approval_receipt(
            approval,
            packet=packet,
            session_id=mission_approval_session_id,
        )
    except (ValueError, OSError, json.JSONDecodeError, omc_mission.MissionError) as exc:
        print(f"[SAFE PIPELINE] blocked: mission_contract_invalid:{exc}", file=sys.stderr)
        return 1
    instruction_sha256 = hashlib.sha256(instruction.encode("utf-8")).hexdigest()
    if packet["request_sha256"] != instruction_sha256:
        print("[SAFE PIPELINE] blocked: mission_request_identity_mismatch", file=sys.stderr)
        return 1
    if packet["base_commit"] != identity["head"]:
        print("[SAFE PIPELINE] blocked: mission_base_commit_mismatch", file=sys.stderr)
        return 1
    payload = {
        "schema_version": autopilot_workspace.WORK_CONTRACT_SCHEMA_VERSION_V2,
        "run_id": run_id,
        "instruction_sha256": instruction_sha256,
        "base_commit": identity["head"],
        "source_identity": identity,
        "allowed_paths": allowed_paths,
        "allowed_operations": allowed_operations,
        "change_class": change_class,
        "test_policy": test_policy,
        "verification_commands": verification_commands,
        "pipeline_mode": mode,
        "executor": "codex",
        "required_capabilities": ["workspace_write_confined"],
        "candidate_branch": branch,
        "promotion_policy": ("isolated_candidate_only" if packet['schema_version'] == omc_mission.SINGLE_APPROVAL_SCHEMA_VERSION else "branch_ref_only"),
        "mission_packet_path": packet_relative.as_posix(),
        "mission_packet_sha256": packet["packet_sha256"],
        "mission_approval_path": approval_relative.as_posix(),
        "mission_approval_sha256": hashlib.sha256(approval_bytes).hexdigest(),
        "mission_approval_session_id": mission_approval_session_id,
    }
    try:
        frozen = autopilot_workspace.freeze_work_contract(resolved_output, payload)
    except autopilot_workspace.AutopilotWorkspaceError as exc:
        print(f"[SAFE PIPELINE] blocked: {exc}", file=sys.stderr)
        return 1
    print(f"[SAFE PIPELINE] work contract: {resolved_output}")
    print(f"WORK_CONTRACT_SHA256: {frozen['contract_sha256']}")
    return 0

def cmd_pipeline(
    root: Path,
    instruction: str,
    branch: str,
    executor_pref: str = "auto",
    max_time: int = 7200,
    *,
    dry_run: bool = False,
    auto: bool = False,
    mode_arg: str | None = None,
    allow_dirty: bool = False,
    resume: bool = False,
    skip_pr: bool = False,
    benchmark: bool = False,
) -> int:
    """plan→task→conditional critique→review→PR 전체 자동화 파이프라인.

    Args:
        instruction: 사람이 작성한 작업 지시문
        branch: 생성할 feature 브랜치 이름
        executor_pref: LLM 실행기 (auto|codex|gemini|claude)
        max_time: 전체 파이프라인 최대 실행 시간(초)
        dry_run: 실제 LLM 호출 없이 흐름만 확인
        auto: 사람 게이트(plan 승인) 없이 자동 진행
    """
    started_at = _now()
    execution_started_monotonic = time.monotonic()
    executor = _detect_executor(executor_pref)
    effective_mode_arg = mode_arg or "auto"
    mode = _detect_pipeline_mode(branch, instruction, effective_mode_arg)
    mode_source = (
        "explicit"
        if effective_mode_arg in {"lite", "full"}
        else "legacy_api" if mode_arg is None else "auto"
    )
    pipeline_skill_path = omc_orchestrator.build_pipeline_skill_path(
        mode=mode,
        request=instruction,
        mode_source=mode_source,
    )
    pipeline_identity = _build_pipeline_identity(
        instruction=instruction,
        mode=mode,
        mode_source=mode_source,
        skill_path=pipeline_skill_path,
        requested_branch=branch,
    )
    result: dict = {
        "status": "running",
        "mode": mode,
        "requested_branch": branch,
        "branch": branch,
        "instruction": instruction[:200],
        "pipeline_identity": pipeline_identity,
        "executor": executor,
        "pid": os.getpid(),
        "started_at": started_at,
        "steps": {},
        "pr_url": None,
        "finished_at": None,
        "last_completed_step": None,
        "last_heartbeat_at": started_at,
        "retry_count": 0,
        "task_retry_counts": {"critique": 0, "review": 0},
        "resume_count": 0,
        "approval_required": False,
        "manual_gate_reason": None,
    }
    _apply_benchmark_provenance(result, benchmark)

    # ── resume 처리 ──────────────────────────────────────────────────────
    _resume_data: dict | None = None
    if resume:
        _resume_data = _load_resume_state(root)
        if _resume_data is None:
            print("[PIPELINE] ❌ --resume: 재개할 이전 결과 파일이 없습니다.")
            print(f"  ({root / _PIPELINE_RESULT_PATH} 없음)")
            return 1
        if _resume_data.get("status") == "completed":
            print("[PIPELINE] ✅ 이미 완료된 파이프라인입니다. (--resume 불필요)")
            print(f"  PR: {_resume_data.get('pr_url') or '없음'}")
            return 0
        if not _pipeline_identity_matches(
            _resume_data.get("pipeline_identity"),
            pipeline_identity,
        ):
            print("[PIPELINE] ❌ --resume: instruction/mode/skill path identity mismatch")
            return 2
        # 이전 steps를 현재 result에 복원
        result["steps"] = _resume_data.get("steps", {})
        result["retry_count"] = int(_resume_data.get("retry_count") or 0)
        resumed_counts = _resume_data.get("task_retry_counts")
        if isinstance(resumed_counts, dict):
            for quality_step in ("critique", "review"):
                resumed_value = resumed_counts.get(quality_step)
                if isinstance(resumed_value, int) and not isinstance(resumed_value, bool):
                    result["task_retry_counts"][quality_step] = max(0, resumed_value)
        result["resume_count"] = int(_resume_data.get("resume_count") or 0) + 1
        result["approval_required"] = bool(_resume_data.get("approval_required", False))
        result["manual_gate_reason"] = _resume_data.get("manual_gate_reason")
        result["last_heartbeat_at"] = _resume_data.get("last_heartbeat_at") or started_at
        _restore_benchmark_provenance(result, _resume_data)
        print(f"[PIPELINE] 🔄 resume: 이전 실행 결과 로드 완료")

    def save(status: str) -> None:
        result["status"] = status
        _mark_pipeline_heartbeat(result)
        _sync_pipeline_retry_count(result)
        if status in _PIPELINE_TERMINAL_STATUSES:
            result["finished_at"] = _now()
            result["execution_duration_ms"] = int(
                (time.monotonic() - execution_started_monotonic) * 1000
            )
        else:
            result["finished_at"] = None
        result["execution_metrics"] = _build_pipeline_execution_metrics(result)
        _save_pipeline_result(root, result)

    print(f"\n[PIPELINE] ▶ 시작: {instruction[:60]}")
    print(f"           브랜치={branch}  executor={executor}  dry_run={dry_run}")
    _mode_reason = (
        f"--mode {effective_mode_arg} 명시" if mode_source == "explicit"
        else f"브랜치={branch[:20]}, 지시문={len(instruction)}자"
    )
    print(f"           모드: {mode.upper()} (근거: {_mode_reason})")
    if mode_arg == "auto":
        print(f"           override: --mode {'full' if mode == 'lite' else 'lite'}")

    deadline = time.time() + max_time

    # ── 전제 조건: git 상태 체크 ──────────────────────────────────────────
    git_status = subprocess.run(
        ["git", "status", "--porcelain"],
        capture_output=True, text=True, cwd=str(root),
    )
    if git_status.stdout.strip():
        dirty_files = git_status.stdout.strip()
        dirty_count = len(dirty_files.splitlines())
        if not allow_dirty and not dry_run:
            print(f"[PIPELINE] ❌ uncommitted 변경 감지 ({dirty_count}개 파일)")
            print(f"  {dirty_files[:200]}")
            print("  → git commit -am 'wip' 또는 git stash 후 재실행")
            print("  → 또는 --allow-dirty 플래그 추가하면 강제 진행")
            return 1
        print(f"[PIPELINE] ⚠️  uncommitted 변경 있음 ({dirty_count}개) — {'--allow-dirty' if allow_dirty else 'dry-run'} 모드")
        print(f"  {dirty_files[:200]}")

    if not dry_run:
        print("[PIPELINE] ✅ git 상태 확인 완료")

        # 브랜치 생성 (충돌 시 suffix 재시도)
        try:
            actual_branch = _checkout_new_branch(root, branch, max_retry=3)
            if actual_branch != branch:
                print(f"[PIPELINE] ⚠️  브랜치 충돌 — {actual_branch} 으로 생성")
                branch = actual_branch
                result["branch"] = branch
            _branch_finished_at = _now()
            result["steps"]["branch"] = _step_payload(
                "completed",
                _branch_finished_at,
                _branch_finished_at,
                name=branch,
            )
            print(f"[PIPELINE] ✅ 브랜치 준비: {branch}")
        except RuntimeError as e:
            print(f"[PIPELINE] ❌ 브랜치 생성 실패: {e}")
            _branch_failed_at = _now()
            result["steps"]["branch"] = _failed_step_payload(
                step_name="branch",
                status="failed_branch",
                started_at=_branch_failed_at,
                finished_at=_branch_failed_at,
                reason_codes=["branch_setup_failed"],
                error=str(e),
            )
            save("failed_branch")
            return 1

    _preflight_finished_at = _now()
    result["steps"]["preflight"] = _step_payload(
        "completed",
        started_at,
        _preflight_finished_at,
    )
    _save_pipeline_result(root, result)

    # ── pipeline_guard: contract-done + session-start ────────────────────
    if not dry_run:
        guard = Path(__file__).resolve().parent / "omc_pipeline_guard.py"
        subprocess.run([sys.executable, str(guard), "session-start"], cwd=str(root))
        subprocess.run([sys.executable, str(guard), "contract-done",
                        "--content", f"pipeline: {instruction[:100]}"], cwd=str(root))
        # 타깃 프로젝트 guard 초기화 (omc_kit와 다른 경우에만)
        target_guard = root / "scripts" / "omc_pipeline_guard.py"
        if target_guard.exists() and target_guard.resolve() != guard.resolve():
            result_target = subprocess.run(
                [sys.executable, str(target_guard), "session-start"], cwd=str(root)
            )
            if result_target.returncode == 0:
                cd_result = subprocess.run(
                    [sys.executable, str(target_guard), "contract-done",
                     "--content", f"pipeline: {instruction[:100]}"],
                    cwd=str(root)
                )
                if cd_result.returncode != 0:
                    print("[PIPELINE] ⚠️  타깃 guard contract-done 실패 — 계속 진행")
            else:
                print("[PIPELINE] ⚠️  타깃 guard session-start 실패 — 계속 진행")

    STEP_TIMEOUT = 600  # 스텝별 기본 타임아웃 (초)

    # ── LITE 모드: plan/critique 스킵 ──────────────────────────────────
    if mode == "lite":
        print("\n[PIPELINE] ⚡ LITE 모드 — plan/critique 스킵")
        result["steps"]["preflight"]["mode"] = "lite"
        _save_pipeline_result(root, result)
        configured_lite_task_timeout_sec = (
            _LITE_BENCHMARK_TASK_TIMEOUT_SEC if benchmark else STEP_TIMEOUT * 2
        )
        configured_lite_review_timeout_sec = (
            _LITE_BENCHMARK_REVIEW_TIMEOUT_SEC if benchmark else STEP_TIMEOUT
        )
        # TASK 스텝으로 바로 진입
        task_prompt_lite = (
            "[자동화 모드] 사용자 확인 없이 즉시 실행하세요.\n\n"
            f"{instruction}\n\n"
            "TDD로 구현하세요.\n"
            "1. 실패하는 테스트 작성 후 `python3 scripts/omc_pipeline_guard.py red-done <파일>` 실행\n"
            "2. 구현 후 테스트 GREEN 확인\n"
            "반드시 마지막 줄에 `VERDICT: PROCEED` 또는 `VERDICT: BLOCK`을 출력하세요."
            + _CRITIQUE_QUALITY_HINT
        )
        if _step_already_done(_resume_data, "task"):
            print("[PIPELINE] ⏭ TASK 건너뜀 (이미 완료)")
        else:
            print("\n[PIPELINE] ▶ TASK 스텝 (LITE)...")
            task_started_at = _now()
            task_started_monotonic = time.monotonic()
            lite_task_timeout_sec = _bounded_step_timeout(
                configured_lite_task_timeout_sec,
                deadline,
            )
            if lite_task_timeout_sec == 0:
                result["steps"]["task"] = _failed_step_payload(
                    step_name="task",
                    status="timeout",
                    started_at=task_started_at,
                    finished_at=task_started_at,
                    reason_codes=["timeout", "pipeline_deadline_exhausted"],
                    rc=124,
                    output_preview="[ERROR] pipeline deadline exhausted before task",
                    timeout_sec=0,
                    duration_ms=0,
                )
                save("timeout")
                return 1
            task_rc, task_out = _run_pipeline_step(
                root,
                "task",
                task_prompt_lite,
                executor,
                lite_task_timeout_sec,
                dry_run=dry_run,
            )
            task_finished_at = _now()
            task_duration_ms = int((time.monotonic() - task_started_monotonic) * 1000)
            if task_rc == 0:
                result["steps"]["task"] = _step_payload(
                    "completed",
                    task_started_at,
                    task_finished_at,
                    output_preview=task_out[:300],
                )
            elif task_rc == 124:
                result["steps"]["task"] = _failed_step_payload(
                    step_name="task",
                    status="timeout",
                    started_at=task_started_at,
                    finished_at=task_finished_at,
                    reason_codes=["timeout"],
                    rc=task_rc,
                    output_preview=task_out[:300],
                    timeout_sec=lite_task_timeout_sec,
                    duration_ms=task_duration_ms,
                )
            else:
                result["steps"]["task"] = _failed_step_payload(
                    step_name="task",
                    status="failed",
                    started_at=task_started_at,
                    finished_at=task_finished_at,
                    rc=task_rc,
                    output_preview=task_out[:300],
                )
            if task_rc != 0:
                save("timeout" if task_rc == 124 else "failed")
                return 1

        # REVIEW 스텝 (retry 없음)
        review_prompt_lite = (
            f"다음 코드 변경을 리뷰하세요.\n지시문: {instruction[:200]}\n\n"
            "omc-review 스킬 포맷을 따르세요.\n"
            "반드시 마지막 줄에 `VERDICT: APPROVE` 또는 `VERDICT: BLOCK`을 출력하세요."
        )
        if _step_already_done(_resume_data, "review"):
            print("[PIPELINE] ⏭ REVIEW 건너뜀 (이미 완료)")
        else:
            print("\n[PIPELINE] ▶ REVIEW 스텝 (LITE, retry 없음)...")
            review_started_at = _now()
            review_started_monotonic = time.monotonic()
            lite_review_timeout_sec = _bounded_step_timeout(
                configured_lite_review_timeout_sec,
                deadline,
            )
            if lite_review_timeout_sec == 0:
                result["steps"]["review"] = _failed_step_payload(
                    step_name="review",
                    status="timeout",
                    started_at=review_started_at,
                    finished_at=review_started_at,
                    reason_codes=["timeout", "pipeline_deadline_exhausted"],
                    rc=124,
                    output_preview="[ERROR] pipeline deadline exhausted before review",
                    timeout_sec=0,
                    duration_ms=0,
                )
                save("timeout")
                return 1
            review_rc, review_out = _run_pipeline_step(
                root,
                "review",
                review_prompt_lite,
                executor,
                lite_review_timeout_sec,
                dry_run=dry_run,
            )
            review_finished_at = _now()
            review_duration_ms = int((time.monotonic() - review_started_monotonic) * 1000)
            if review_rc == 124:
                result["steps"]["review"] = _failed_step_payload(
                    step_name="review",
                    status="timeout",
                    started_at=review_started_at,
                    finished_at=review_finished_at,
                    reason_codes=["timeout"],
                    rc=review_rc,
                    output_preview=review_out[:300],
                    timeout_sec=lite_review_timeout_sec,
                    duration_ms=review_duration_ms,
                )
                save("timeout")
                return 1
        review_verdict = _grep_verdict(review_out)
        print(f"  VERDICT: {review_verdict or '미감지'}")
        if not _step_already_done(_resume_data, "review"):
            result["steps"]["review"] = (
                _step_payload(
                    "completed",
                    review_started_at,
                    review_finished_at,
                    verdict=review_verdict,
                )
                if review_verdict == "APPROVE"
                else _failed_step_payload(
                    step_name="review",
                    status="failed",
                    started_at=review_started_at,
                    finished_at=review_finished_at,
                    verdict=review_verdict,
                )
            )
        if review_verdict != "APPROVE":
            save("failed")
            return 1

        # PR 생성 (LITE)
        if skip_pr:
            _finalize_skipped_pr(result, _now(), benchmark=benchmark)
            save("completed")
            print("[PIPELINE] ⏭️  PR 생성 건너뜀 (--skip-pr)")
            print(f"\n[PIPELINE] ✅ LITE 완료  결과: {_PIPELINE_RESULT_PATH}")
            return 0

        pr_url = None
        if not dry_run:
            git_push = subprocess.run(
                ["git", "push", "-u", "origin", branch],
                capture_output=True, text=True, cwd=str(root),
            )
            if git_push.returncode == 0:
                pr_proc = subprocess.run(
                    ["gh", "pr", "create",
                     "--title", instruction[:72],
                     "--body", f"자동 생성 PR (LITE)\n\n지시문: {instruction[:300]}",
                     "--base", "main"],
                    capture_output=True, text=True, cwd=str(root),
                )
                if pr_proc.returncode == 0:
                    pr_url = pr_proc.stdout.strip()
                    print(f"[PIPELINE] ✅ PR 생성: {pr_url}")
                else:
                    print(f"[PIPELINE] ⚠️  PR 생성 실패: {pr_proc.stderr.strip()[:150]}")
                    result["steps"]["pr"] = {"status": "failed", "reason": "gh_create_failed"}
            else:
                print(f"[PIPELINE] ❌ git push 실패: {git_push.stderr.strip()[:150]}")
                result["steps"]["pr"] = {"status": "failed", "reason": "push_failed"}
                save("failed")
                return 1
        else:
            pr_url = "[DRY-RUN] PR URL"
        result["pr_url"] = pr_url
        result["steps"]["pr"] = {"status": "completed" if pr_url else "failed"}
        save("completed")
        print(f"\n[PIPELINE] ✅ LITE 완료  결과: {_PIPELINE_RESULT_PATH}")
        return 0

    # ── FULL 모드 ──────────────────────────────────────────────────────

    # ── PLAN 스텝 ────────────────────────────────────────────────────────
    plan_prompt = (
        f"다음 지시문에 대한 구현 계획을 작성하세요.\n\n{instruction}\n\n"
        "목표/범위/DoD/제약/실패조건을 각각 한 줄로 명시하세요.\n"
        "반드시 마지막 줄에 `VERDICT: PROCEED`, `VERDICT: HOLD`, 또는 `VERDICT: REVISE`를 출력하세요."
    )
    print("\n[PIPELINE] ▶ PLAN 스텝 실행 중...")
    if _step_already_done(_resume_data, "plan"):
        print("[PIPELINE] ⏭ PLAN 건너뜀 (이미 완료)")
        rc = 0
        assert _resume_data is not None
        if _step_already_done(_resume_data, "task"):
            try:
                out = _resume_plan_output(_resume_data)
            except ValueError:
                out = "[RESUME] completed task does not consume legacy plan output"
        else:
            try:
                out = _resume_plan_output(_resume_data)
            except ValueError:
                print("[PIPELINE] ⚠️ legacy PLAN artifact 없음 — exact PLAN 재생성")
                plan_started_at = _now()
                rc, out = _run_pipeline_step(
                    root,
                    "plan",
                    plan_prompt,
                    executor,
                    STEP_TIMEOUT,
                    dry_run=dry_run,
                )
                plan_finished_at = _now()
                result["steps"]["plan"] = (
                    _step_payload(
                        "completed",
                        plan_started_at,
                        plan_finished_at,
                        output_preview=out[:300],
                        **_pipeline_plan_output_payload(out),
                    )
                    if rc == 0
                    else _failed_step_payload(
                        step_name="plan",
                        status="failed",
                        started_at=plan_started_at,
                        finished_at=plan_finished_at,
                        rc=rc,
                        output_preview=out[:300],
                    )
                )
    else:
        plan_started_at = _now()
        rc, out = _run_pipeline_step(root, "plan", plan_prompt, executor, STEP_TIMEOUT, dry_run=dry_run)
        plan_finished_at = _now()
        result["steps"]["plan"] = (
            _step_payload(
                "completed",
                plan_started_at,
                plan_finished_at,
                output_preview=out[:300],
                **_pipeline_plan_output_payload(out),
            )
            if rc == 0
            else _failed_step_payload(
                step_name="plan",
                status="failed",
                started_at=plan_started_at,
                finished_at=plan_finished_at,
                rc=rc,
                output_preview=out[:300],
            )
        )
    _save_pipeline_result(root, result)

    if rc != 0:
        print(f"[PIPELINE] ❌ PLAN 실패")
        save("failed")
        return 1

    # PLAN VERDICT 판별 — HOLD/REVISE이면 구현 전에 중단
    plan_verdict = _grep_verdict(out)
    if _plan_requires_rework(plan_verdict):
        print(f"[PIPELINE] ❌ PLAN VERDICT: {plan_verdict} — 재설계 필요")
        result["steps"]["plan"]["verdict"] = plan_verdict
        save(f"plan_{plan_verdict.lower()}")
        return 1

    # 사람 게이트 (--auto 없으면)
    if not auto and not dry_run:
        print("\n[PIPELINE] ⏸  PLAN 완료 — 확인 후 계속하려면 Enter, 중단하려면 Ctrl-C:")
        result["approval_required"] = True
        result["manual_gate_reason"] = "plan_confirmation"
        save("running")
        try:
            input()
        except (EOFError, KeyboardInterrupt):
            print("[PIPELINE] 중단됨")
            save("aborted")
            return 1
        result["approval_required"] = False
        result["manual_gate_reason"] = None
        save("running")

    # ── TASK 스텝 ────────────────────────────────────────────────────────
    task_prompt = _build_pipeline_task_prompt(instruction, out)
    print("\n[PIPELINE] ▶ TASK 스텝 실행 중...")
    if _step_already_done(_resume_data, "task"):
        print("[PIPELINE] ⏭ TASK 건너뜀 (이미 완료)")
        task_rc = 0
        task_out = "[RESUME] task skipped"
    else:
        task_started_at = _now()
        task_rc, task_out = _run_pipeline_step(root, "task", task_prompt, executor, STEP_TIMEOUT * 2, dry_run=dry_run)
        # AMBIGUOUS_RESPONSE: verdict None 이면 1회 재시도
        if task_rc == 0 and _grep_verdict(task_out) is None:
            print("[PIPELINE] ⚠️  TASK verdict 미감지 (AMBIGUOUS) — 1회 재시도...")
            retry_prompt = task_prompt + "\n\n반드시 마지막 줄에 `VERDICT: PROCEED` 또는 `VERDICT: BLOCK`을 출력하세요."
            task_rc, task_out = _run_pipeline_step(root, "task", retry_prompt, executor, STEP_TIMEOUT * 2, dry_run=dry_run)
            if _grep_verdict(task_out) is None:
                print("[PIPELINE] ❌ TASK AMBIGUOUS_RESPONSE 2회 연속 — 중단")
                task_failed_at = _now()
                result["steps"]["task"] = _failed_step_payload(
                    step_name="task",
                    status="failed",
                    started_at=task_started_at,
                    finished_at=task_failed_at,
                    reason_codes=["ambiguous_response"],
                    output_preview=task_out[:300],
                )
                save("failed_ambiguous_response")
                return 1
        task_finished_at = _now()
        task_verdict = _grep_verdict(task_out)
        task_orchestration_reason_codes = _ensure_block_without_reason_code(
            step_name="task",
            verdict=task_verdict,
            reason_codes=_extract_orchestration_reason_codes(task_out),
        )
        if task_rc == 0 and task_verdict == "BLOCK" and task_orchestration_reason_codes:
            result["steps"]["task"] = _failed_step_payload(
                step_name="task",
                status="failed",
                started_at=task_started_at,
                finished_at=task_finished_at,
                verdict="BLOCK",
                reason_codes=task_orchestration_reason_codes,
                output_preview=task_out[:300],
            )
        else:
            result["steps"]["task"] = (
                _step_payload(
                    "completed",
                    task_started_at,
                    task_finished_at,
                    output_preview=task_out[:300],
                )
                if task_rc == 0
                else _failed_step_payload(
                    step_name="task",
                    status="failed",
                    started_at=task_started_at,
                    finished_at=task_finished_at,
                    rc=task_rc,
                    output_preview=task_out[:300],
                    output_text=task_out,
                )
            )
    result["last_completed_step"] = "task"
    _save_pipeline_result(root, result)

    if task_rc != 0:
        print("[PIPELINE] ❌ TASK 실패")
        save("failed")
        return 1

    _ensure_staged(root, dry_run, "TASK")

    # ── CRITIQUE/REVIEW 루프 ────────────────────────────────────────────
    critique_auto_retry_count = 0  # critique 루프 탈출 후 plan 자동 재진입 횟수
    task_auto_retry_count = 0       # 현재 품질 단계의 task 재실행 횟수
    task_stage_plan_retry_count = 0

    def _run_plan_retry_recovery(
        *,
        critique_issues: str,
        reason_label: str,
        counter_key: str,
    ) -> bool:
        """plan_retry 복구 실행을 공통화한다."""
        nonlocal critique_auto_retry_count, task_auto_retry_count, needs_ctx_refresh, task_stage_plan_retry_count
        if counter_key == "critique":
            critique_auto_retry_count += 1
            current_retry_count = critique_auto_retry_count
            retry_limit = _CRITIQUE_AUTO_RETRY_MAX
        else:
            task_stage_plan_retry_count += 1
            current_retry_count = task_stage_plan_retry_count
            retry_limit = 1
        if current_retry_count > retry_limit:
            print(f"[PIPELINE] ❌ PLAN 재실행 한도 초과 ({current_retry_count}/{retry_limit}) — HOLD")
            save("hold")
            return False
        print(f"[PIPELINE] 🔄 PLAN 재실행 ({current_retry_count}/{retry_limit}) — {reason_label}")
        issues_section = (
            f"\n\n[이전 critique 지적 사항]\n{critique_issues}\n"
            if critique_issues else ""
        )
        retry_plan_prompt = (
            f"{reason_label}에 의해 plan 재실행이 필요합니다.{issues_section}"
            f"\n지시문: {instruction[:200]}\n\n"
            "목표/범위/DoD/제약/실패조건을 각각 한 줄로 명시하세요.\n"
            "반드시 마지막 줄에 `VERDICT: PROCEED`, `VERDICT: HOLD`, 또는 `VERDICT: REVISE`를 출력하세요."
        )
        print("\n[PIPELINE] ▶ PLAN 재실행...")
        plan_retry_started_at = _now()
        plan_rc, plan_out = _run_pipeline_step(
            root, "plan_retry", retry_plan_prompt, executor, STEP_TIMEOUT, dry_run=dry_run
        )
        plan_retry_finished_at = _now()
        result["steps"]["plan_retry"] = _retry_step_payload(
            step_name="plan_retry",
            rc=plan_rc,
            started_at=plan_retry_started_at,
            finished_at=plan_retry_finished_at,
            output_preview=plan_out[:300],
            retry_count=current_retry_count,
        )
        result["last_completed_step"] = "plan_retry"
        _save_pipeline_result(root, result)
        if plan_rc != 0:
            print("[PIPELINE] ❌ PLAN 재실행 실패 — HOLD")
            save("hold")
            return False
        plan_retry_verdict = _grep_verdict(plan_out)
        if _plan_requires_rework(plan_retry_verdict):
            print("[PIPELINE] ❌ PLAN 재실행 — 재설계 필요")
            _mark_plan_rework_payload(
                result["steps"]["plan_retry"],
                step_name="plan_retry",
                verdict=str(plan_retry_verdict),
            )
            _save_pipeline_result(root, result)
            save("hold")
            return False
        task_auto_retry_count = 0  # plan_retry 후 task retry 기회 복원
        result["task_retry_counts"]["critique"] = 0
        needs_ctx_refresh = True  # plan_retry 후 새 diff 반영
        return True

    task_step = result["steps"].get("task", {})
    if (
        task_step.get("decision") == "reroute"
        and str(task_step.get("reroute_target") or "").strip() == "plan_retry"
    ):
        if _step_already_done(_resume_data, "plan_retry"):
            print("[PIPELINE] ⏭ TASK-stage PLAN 재실행 건너뜀 (resume: 이미 완료)")
        else:
            if not _run_plan_retry_recovery(
                critique_issues=str(task_step.get("critique_issues") or ""),
                reason_label="TASK orchestration failure",
                counter_key="task_stage",
            ):
                return 2
    elif task_step.get("decision") == "hold":
        save("hold")
        return 2

    # resume 시 task_retry가 어느 품질 단계에서 발생했는지 함께 복원한다.
    resumed_task_retry_counts = dict(result["task_retry_counts"])
    if _resume_data:
        if (
            not isinstance(_resume_data.get("task_retry_counts"), dict)
            and _step_already_done(_resume_data, "task_retry")
        ):
            resumed_task_retry = _resume_data.get("steps", {}).get("task_retry", {})
            resumed_source = str(resumed_task_retry.get("source_loop_step") or "critique")
            if resumed_source in resumed_task_retry_counts:
                resumed_count = resumed_task_retry.get("retry_count")
                resumed_task_retry_counts[resumed_source] = (
                    max(1, resumed_count)
                    if isinstance(resumed_count, int) and not isinstance(resumed_count, bool)
                    else 1
                )
        if _step_already_done(_resume_data, "plan_retry"):
            critique_auto_retry_count = 1
            resumed_task_retry_counts["critique"] = 0

    quality_loop_steps = tuple(
        stage
        for stage in ("critique", "review")
        if f"omc-{stage}" in pipeline_skill_path
    )
    for loop_step in quality_loop_steps:
        # critique의 교정 횟수가 review의 독립적인 교정 기회를 소진하면
        # review가 실제 수정 없이 HOLD되므로 품질 단계별로 예산을 분리한다.
        task_auto_retry_count = resumed_task_retry_counts[loop_step]
        retry_count = 0
        prev_verdict: object = _UNSET_VERDICT  # sentinel: 아직 verdict 없음
        same_verdict_streak = 0

        # isolated 컨텍스트: instruction 없이 diff+TDD 결과만 전달 → 편향 제거
        def _make_loop_prompt() -> str:
            """현재 staged diff를 읽어 critique/review 프롬프트를 생성한다.

            task_retry/plan_retry 후 루프 재진입 시 새 변경을 반영하기 위해 재호출한다.
            """
            ctx = _get_critique_context(root)
            step_label = "omc-critique 스킬(pre-mortem)" if loop_step == "critique" else "omc-review 스킬"
            return (
                f"아래 코드 변경을 {step_label}으로 검토하세요.\n"
                "구현 의도나 지시문은 제공하지 않습니다 — 코드와 테스트 결과 자체로만 판단하세요.\n\n"
                f"{ctx}\n\n"
                "반드시 마지막 줄에 `VERDICT: PROCEED` / `VERDICT: APPROVE` / "
                "`VERDICT: APPROVE WITH NOTES` / `VERDICT: REVISE` / "
                "`VERDICT: BLOCK` / `VERDICT: HOLD` 중 하나를 출력하세요."
            )

        base_loop_prompt = _make_loop_prompt()
        needs_ctx_refresh = False  # task_retry/plan_retry 후 True → 루프 상단에서 재생성

        prev_critique_issues: str = ""  # 직전 critique 지적 내용 — 다음 retry에 전달
        while retry_count <= _PIPELINE_MAX_RETRIES:
            loop_started_at = _now()
            if time.time() > deadline:
                print(f"[PIPELINE] ❌ 최대 실행 시간 초과 ({max_time}s)")
                timeout_payload = _step_payload(
                    "timeout",
                    loop_started_at,
                    _now(),
                    **_build_failure_metadata(
                        step_name=loop_step,
                        status="timeout",
                        reason_codes=["timeout"],
                    ),
                )
                timeout_decision = _decision_policy_entry(
                    failure_class=str(timeout_payload.get("failure_class") or ""),
                    reason_codes=list(timeout_payload.get("reason_codes") or []),
                    retry_count=retry_count,
                    escalation_policy=str(
                        _pipeline_step_metadata(loop_step).get("escalation_policy") or "default"
                    ),
                )
                result["steps"][loop_step] = _persist_escalation_decision(timeout_payload, timeout_decision)
                save("timeout")
                return 1

            # task_retry/plan_retry 후 재진입 시 staged diff 갱신
            if needs_ctx_refresh:
                base_loop_prompt = _make_loop_prompt()
                needs_ctx_refresh = False

            # 재시도 시 직전 verdict + 이전 지적 내용 주입
            loop_prompt = _build_retry_prompt(
                base_loop_prompt, retry_count,
                prev_verdict=prev_verdict,
                prev_issues=prev_critique_issues if retry_count > 0 else None,
            )

            print(f"\n[PIPELINE] ▶ {loop_step.upper()} 스텝 (시도 {retry_count + 1}/{_PIPELINE_MAX_RETRIES + 1})...")
            rc, out = _run_pipeline_step(
                root, loop_step, loop_prompt, executor, STEP_TIMEOUT,
                dry_run=dry_run, isolated=True,
            )
            loop_finished_at = _now()

            verdict = _grep_verdict(out)
            print(f"  VERDICT: {verdict or '미감지'}")

            # REVISE/HOLD 시 지적 내용 저장 → 다음 retry 프롬프트에 전달
            if verdict in ("REVISE", "HOLD"):
                _issues = _extract_critique_issues(out)
                if _issues:
                    prev_critique_issues = _issues

            if rc == 0 and _quality_verdict_succeeded(loop_step, verdict):
                result["steps"][loop_step] = _step_payload(
                    "completed",
                    loop_started_at,
                    loop_finished_at,
                    verdict=verdict,
                    attempt=retry_count + 1,
                )
                break

            # REVISE means the current diff must change. Re-reviewing the same
            # diff cannot resolve it, so persist the finding and enter the
            # shared task-retry recovery path immediately.
            if rc == 0 and verdict == "REVISE":
                print(f"[PIPELINE] 🔄 {loop_step.upper()} VERDICT: REVISE — TASK 교정으로 전환")
                critique_issues = _extract_critique_issues(out)
                if not critique_issues:
                    critique_issues = f"{loop_step} requested revision without parseable issue details"
                step_payload = _step_payload(
                    "revision_requested",
                    loop_started_at,
                    loop_finished_at,
                    verdict="REVISE",
                    last_output=out[:2000],
                    critique_issues=critique_issues,
                    attempt=retry_count + 1,
                    **_build_failure_metadata(
                        step_name=loop_step,
                        status="revision_requested",
                        verdict="REVISE",
                    ),
                )
                decision = _failure_step_decision(
                    step_name=loop_step,
                    step_payload=step_payload,
                    retry_count=retry_count,
                )
                result["steps"][loop_step] = _persist_escalation_decision(step_payload, decision)
                _save_pipeline_result(root, result)
                same_verdict_streak = _PIPELINE_MAX_SAME_VERDICT

            # T2: BLOCK 즉시 탈출 — 재시도 없이 바로 에스컬레이션
            elif rc == 0 and verdict == "BLOCK":
                print(f"[PIPELINE] ❌ {loop_step.upper()} VERDICT: BLOCK — 즉시 탈출")
                critique_issues = _extract_critique_issues(out)
                step_payload = _step_payload(
                    "failed_critique_loop",
                    loop_started_at,
                    loop_finished_at,
                    verdict="BLOCK",
                    streak=1,
                    last_output=out[:2000],
                    critique_issues=critique_issues,
                    attempt=retry_count + 1,
                    **_build_failure_metadata(
                        step_name=loop_step,
                        status="failed_critique_loop",
                        verdict="BLOCK",
                    ),
                )
                decision = _failure_step_decision(
                    step_name=loop_step,
                    step_payload=step_payload,
                    retry_count=retry_count,
                )
                result["steps"][loop_step] = _persist_escalation_decision(step_payload, decision)
                _save_pipeline_result(root, result)
                same_verdict_streak = _PIPELINE_MAX_SAME_VERDICT  # 에스컬레이션 트리거
                # 아래 에스컬레이션 블록으로 fall-through

            # 동일 verdict 연속 감지
            # T1: rc=0 + None(미감지)도 streak에 포함 — 인프라 오류(rc≠0)는 제외
            elif rc == 0 and verdict is None and prev_verdict is None:
                # prev_verdict == _UNSET_VERDICT(sentinel)이면 이 조건 불충족 → streak 미증가
                same_verdict_streak += 1
            elif verdict is not None and verdict == prev_verdict:
                same_verdict_streak += 1
            else:
                same_verdict_streak = 0
            prev_verdict = verdict

            if same_verdict_streak >= _PIPELINE_MAX_SAME_VERDICT:
                # BLOCK 즉시 탈출이 이미 result["steps"]를 저장했으면 덮어쓰지 않음
                if result["steps"].get(loop_step, {}).get("verdict") not in {"BLOCK", "REVISE"}:
                    print(f"[PIPELINE] ❌ {loop_step.upper()} 동일 verdict({verdict}) {same_verdict_streak + 1}회 연속 — 탈출")
                    critique_issues = _extract_critique_issues(out)
                    step_payload = _step_payload(
                        "failed_critique_loop",
                        loop_started_at,
                        loop_finished_at,
                        verdict=verdict,
                        streak=same_verdict_streak + 1,
                        last_output=out[:2000],
                        critique_issues=critique_issues,
                        attempt=retry_count + 1,
                        **_build_failure_metadata(
                            step_name=loop_step,
                            status="failed_critique_loop",
                            verdict=verdict,
                        ),
                    )
                    decision = _failure_step_decision(
                        step_name=loop_step,
                        step_payload=step_payload,
                        retry_count=retry_count,
                    )
                    result["steps"][loop_step] = _persist_escalation_decision(step_payload, decision)
                    _save_pipeline_result(root, result)
                else:
                    critique_issues = (
                        result["steps"].get(loop_step, {}).get("critique_issues")
                        or prev_critique_issues
                        or ""
                    )
                if not isinstance(critique_issues, str):
                    critique_issues = str(critique_issues)

                persisted_step = result["steps"].get(loop_step, {})
                decision_name = str(persisted_step.get("decision") or "").strip().lower()
                reroute_target = str(persisted_step.get("reroute_target") or "").strip()
                if loop_step == "critique" and decision_name == "hold":
                    save("hold")
                    return 2

                recovery_target = _recovery_target_from_decision(
                    loop_step=loop_step,
                    decision_name=decision_name,
                    reroute_target=reroute_target,
                    task_auto_retry_count=task_auto_retry_count,
                    critique_auto_retry_count=critique_auto_retry_count,
                )

                # ── critique 루프 탈출 시 복구 에스컬레이션 ─────────────────
                # 1순위: task_retry (critique_issues 반영) → critique 재진입
                # 2순위: plan_retry → critique 재진입
                # 소진 시: hold
                if recovery_target == "task_retry":
                    task_auto_retry_count += 1
                    result["task_retry_counts"][loop_step] = task_auto_retry_count
                    print(
                        f"[PIPELINE] 🔄 TASK 재실행 ({task_auto_retry_count}/{_TASK_AUTO_RETRY_MAX})"
                        " — critique 이슈 반영"
                    )
                    task_retry_prompt = _build_task_retry_prompt(
                        instruction=instruction,
                        issues=critique_issues,
                        issue_source=loop_step,
                    )
                    print("\n[PIPELINE] ▶ TASK 재실행 (critique 이슈 반영)...")
                    task_retry_started_at = _now()
                    task_retry_rc, task_retry_out = _run_pipeline_step(
                        root, "task_retry", task_retry_prompt, executor, STEP_TIMEOUT * 2, dry_run=dry_run
                    )
                    task_retry_finished_at = _now()
                    result["steps"]["task_retry"] = _retry_step_payload(
                        step_name="task_retry",
                        rc=task_retry_rc,
                        started_at=task_retry_started_at,
                        finished_at=task_retry_finished_at,
                        output_preview=task_retry_out[:300],
                        retry_count=task_auto_retry_count,
                    )
                    result["steps"]["task_retry"]["source_loop_step"] = loop_step
                    result["last_completed_step"] = "task_retry"
                    _save_pipeline_result(root, result)
                    if task_retry_rc != 0:
                        print("[PIPELINE] ❌ TASK 재실행 실패 — HOLD")
                        save("hold")
                        return 2
                    task_retry_verdict = _grep_verdict(task_retry_out)
                    task_retry_orchestration_reason_codes = _ensure_block_without_reason_code(
                        step_name="task_retry",
                        verdict=task_retry_verdict,
                        reason_codes=_extract_task_reason_codes(task_retry_out),
                    )
                    if task_retry_verdict == "BLOCK":
                        print("[PIPELINE] ❌ TASK 재실행 VERDICT: BLOCK — HOLD")
                        task_retry_evidence = _bounded_output_evidence(task_retry_out)
                        result["steps"]["task_retry"] = _task_retry_block_failure_payload(
                            started_at=task_retry_started_at,
                            finished_at=task_retry_finished_at,
                            output_preview=task_retry_evidence["output_preview"],
                            output_tail=task_retry_evidence["output_tail"],
                            output_sha256=task_retry_evidence["output_sha256"],
                            retry_count=task_auto_retry_count,
                            reason_codes=task_retry_orchestration_reason_codes,
                        )
                        result["steps"]["task_retry"]["source_loop_step"] = loop_step
                        _save_pipeline_result(root, result)
                        save("hold")
                        return 2
                    # critique 루프 재진입: 카운터·스트릭 초기화
                    retry_count = 0
                    prev_verdict = _UNSET_VERDICT  # 재진입 후 첫 None 오분류 방지
                    same_verdict_streak = 0
                    prev_critique_issues = ""  # 재진입 시 지적 내용 초기화
                    _ensure_staged(root, dry_run, "TASK_RETRY")
                    needs_ctx_refresh = True  # task_retry 후 새 diff 반영
                    continue

                # 2순위: plan 자동 재진입 (최대 1회)
                if recovery_target == "plan_retry":
                    if not _run_plan_retry_recovery(
                        critique_issues=critique_issues,
                        reason_label="이전 critique",
                        counter_key="critique",
                    ):
                        return 2
                    # critique 루프 재진입: 카운터·스트릭 초기화
                    retry_count = 0
                    prev_verdict = _UNSET_VERDICT  # 재진입 후 첫 None 오분류 방지
                    same_verdict_streak = 0
                    continue

                save("hold")
                return 2

            retry_count += 1
            if retry_count > _PIPELINE_MAX_RETRIES:
                print(f"[PIPELINE] ❌ {loop_step.upper()} retry 소진 ({_PIPELINE_MAX_RETRIES}회)")
                critique_issues = prev_critique_issues or _extract_critique_issues(out)
                if not critique_issues:
                    critique_issues = f"{loop_step} retry exhausted without parseable critique issues"
                step_payload = _step_payload(
                    "retry_exhausted",
                    loop_started_at,
                    loop_finished_at,
                    verdict=verdict,
                    last_output=out[:300],
                    critique_issues=critique_issues[:2000],
                    attempt=retry_count,
                    **_build_failure_metadata(
                        step_name=loop_step,
                        status="retry_exhausted",
                        verdict=verdict,
                    ),
                )
                decision = _failure_step_decision(
                    step_name=loop_step,
                    step_payload=step_payload,
                    retry_count=retry_count,
                )
                result["steps"][loop_step] = _persist_escalation_decision(step_payload, decision)
                _save_pipeline_result(root, result)

                persisted_step = result["steps"].get(loop_step, {})
                decision_name = str(persisted_step.get("decision") or "").strip().lower()
                reroute_target = str(persisted_step.get("reroute_target") or "").strip()
                if loop_step == "critique" and decision_name == "hold":
                    save("hold")
                    return 2

                # retry_exhausted → 복구 경로는 헬퍼에서 단일 결정
                recovery_target = _recovery_target_from_decision(
                    loop_step=loop_step,
                    decision_name=decision_name,
                    reroute_target=reroute_target,
                    task_auto_retry_count=task_auto_retry_count,
                    critique_auto_retry_count=critique_auto_retry_count,
                )
                if recovery_target == "task_retry":
                    task_auto_retry_count += 1
                    result["task_retry_counts"][loop_step] = task_auto_retry_count
                    print(
                        f"[PIPELINE] 🔄 TASK 재실행 ({task_auto_retry_count}/{_TASK_AUTO_RETRY_MAX})"
                        " — retry_exhausted 복구"
                    )
                    task_retry_prompt = _build_task_retry_prompt(
                        instruction=instruction,
                        issues=critique_issues,
                        issue_source=loop_step,
                    )
                    print("\n[PIPELINE] ▶ TASK 재실행 (retry_exhausted 복구)...")
                    task_retry_started_at = _now()
                    task_retry_rc, task_retry_out = _run_pipeline_step(
                        root, "task_retry", task_retry_prompt, executor, STEP_TIMEOUT * 2, dry_run=dry_run
                    )
                    task_retry_finished_at = _now()
                    result["steps"]["task_retry"] = _retry_step_payload(
                        step_name="task_retry",
                        rc=task_retry_rc,
                        started_at=task_retry_started_at,
                        finished_at=task_retry_finished_at,
                        output_preview=task_retry_out[:300],
                        retry_count=task_auto_retry_count,
                    )
                    result["steps"]["task_retry"]["source_loop_step"] = loop_step
                    _save_pipeline_result(root, result)
                    task_retry_verdict = _grep_verdict(task_retry_out)
                    task_retry_orchestration_reason_codes = _ensure_block_without_reason_code(
                        step_name="task_retry",
                        verdict=task_retry_verdict,
                        reason_codes=_extract_task_reason_codes(task_retry_out),
                    )
                    if task_retry_rc == 0 and task_retry_verdict not in ("BLOCK", None):
                        # critique 루프 재진입
                        retry_count = 0
                        prev_verdict = _UNSET_VERDICT
                        same_verdict_streak = 0
                        prev_critique_issues = ""
                        needs_ctx_refresh = True  # task_retry 후 새 diff 반영
                        continue
                    if task_retry_verdict == "BLOCK":
                        task_retry_evidence = _bounded_output_evidence(task_retry_out)
                        result["steps"]["task_retry"] = _task_retry_block_failure_payload(
                            started_at=task_retry_started_at,
                            finished_at=task_retry_finished_at,
                            output_preview=task_retry_evidence["output_preview"],
                            output_tail=task_retry_evidence["output_tail"],
                            output_sha256=task_retry_evidence["output_sha256"],
                            retry_count=task_auto_retry_count,
                            reason_codes=task_retry_orchestration_reason_codes,
                        )
                        result["steps"]["task_retry"]["source_loop_step"] = loop_step
                        _save_pipeline_result(root, result)
                        if result["steps"]["task_retry"].get("decision") == "hold":
                            print("[PIPELINE] ❌ TASK 재실행 VERDICT: BLOCK — HOLD")
                            save("hold")
                            return 2
                    # task_retry 실패/BLOCK → retry_exhausted 유지
                    print("[PIPELINE] ❌ TASK 재실행 실패 또는 BLOCK — retry_exhausted")

                if recovery_target == "plan_retry":
                    critique_auto_retry_count += 1
                    print(f"[PIPELINE] 🔄 CRITIQUE 자동 재진입 ({critique_auto_retry_count}/{_CRITIQUE_AUTO_RETRY_MAX}) — plan 재실행")
                    issues_section = (
                        f"\n\n[이전 critique 지적 사항]\n{critique_issues}\n"
                        if critique_issues else ""
                    )
                    retry_plan_prompt = (
                        f"이전 critique에서 다음 문제가 지적됐습니다. 이를 반영해 구현 계획을 수정하세요.{issues_section}"
                        f"\n지시문: {instruction[:200]}\n\n"
                        "목표/범위/DoD/제약/실패조건을 각각 한 줄로 명시하세요.\n"
                        "반드시 마지막 줄에 `VERDICT: PROCEED`, `VERDICT: HOLD`, 또는 `VERDICT: REVISE`를 출력하세요."
                    )
                    print("\n[PIPELINE] ▶ PLAN 재실행 (critique 이슈 반영)...")
                    plan_retry_started_at = _now()
                    plan_rc, plan_out = _run_pipeline_step(
                        root, "plan_retry", retry_plan_prompt, executor, STEP_TIMEOUT, dry_run=dry_run
                    )
                    plan_retry_finished_at = _now()
                    result["steps"]["plan_retry"] = _retry_step_payload(
                        step_name="plan_retry",
                        rc=plan_rc,
                        started_at=plan_retry_started_at,
                        finished_at=plan_retry_finished_at,
                        output_preview=plan_out[:300],
                        retry_count=critique_auto_retry_count,
                    )
                    _save_pipeline_result(root, result)
                    if plan_rc != 0:
                        print("[PIPELINE] ❌ PLAN 재실행 실패 — HOLD")
                        save("hold")
                        return 2
                    plan_retry_verdict = _grep_verdict(plan_out)
                    if _plan_requires_rework(plan_retry_verdict):
                        print("[PIPELINE] ❌ PLAN 재실행 — 재설계 필요")
                        _mark_plan_rework_payload(
                            result["steps"]["plan_retry"],
                            step_name="plan_retry",
                            verdict=str(plan_retry_verdict),
                        )
                        _save_pipeline_result(root, result)
                        save("hold")
                        return 2
                    retry_count = 0
                    prev_verdict = _UNSET_VERDICT
                    same_verdict_streak = 0
                    task_auto_retry_count = 0
                    result["task_retry_counts"][loop_step] = 0
                    needs_ctx_refresh = True
                    continue

                save("retry_exhausted")
                return 1

            print(f"  재시도 중...")

        _save_pipeline_result(root, result)

    # ── PR 생성 ──────────────────────────────────────────────────────────
    if skip_pr:
        _finalize_skipped_pr(result, _now(), benchmark=benchmark)
        save("completed")
        print("[PIPELINE] ⏭️  PR 생성 건너뜀 (--skip-pr)")
        print(f"\n[PIPELINE] ✅ 완료  결과: {_PIPELINE_RESULT_PATH}")
        return 0

    pr_url = None
    if not dry_run:
        pr_started_at = _now()
        git_push = subprocess.run(
            ["git", "push", "-u", "origin", branch],
            capture_output=True, text=True, cwd=str(root),
        )
        if git_push.returncode == 0:
            pr_proc = subprocess.run(
                ["gh", "pr", "create",
                 "--title", instruction[:72],
                 "--body", f"자동 생성 PR\n\n지시문: {instruction[:300]}",
                 "--base", "main"],
                capture_output=True, text=True, cwd=str(root),
            )
            if pr_proc.returncode == 0:
                pr_url = pr_proc.stdout.strip()
                print(f"[PIPELINE] ✅ PR 생성: {pr_url}")
            else:
                print(f"[PIPELINE] ⚠️  PR 생성 실패: {pr_proc.stderr.strip()[:150]}")
        else:
            print(f"[PIPELINE] ❌ git push 실패: {git_push.stderr.strip()[:150]}")
            pr_finished_at = _now()
            result["steps"]["pr"] = _step_payload(
                "failed",
                pr_started_at,
                pr_finished_at,
                reason="push_failed",
            )
            save("failed")
            return 1
    else:
        pr_started_at = _now()
        pr_url = "[DRY-RUN] PR URL"
        print(f"[PIPELINE] [DRY-RUN] PR 생성 시뮬레이션")

    result["pr_url"] = pr_url
    pr_finished_at = _now()
    result["steps"]["pr"] = _step_payload(
        "completed" if pr_url else "failed",
        pr_started_at,
        pr_finished_at,
    )
    save("completed")
    print(f"\n[PIPELINE] ✅ 완료  결과: {_PIPELINE_RESULT_PATH}")
    return 0

# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> int:
    """CLI entrypoint for omc_autopilot.py."""
    ap = argparse.ArgumentParser(description="OMC 멀티 LLM 자율 루프 (옵트인)")
    ap.add_argument("--target", type=Path, default=Path.cwd())
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="태스크 파일 실행")
    p_run.add_argument("--task", type=Path, required=True, help="태스크 JSON 파일 경로")
    p_run.add_argument("--recovery-step", help="승인한 단일 중단 단계 재개")
    p_run.add_argument("--recovery-details", action="store_true", help="중단 복구의 상세 근거·경로·차이 표시")
    p_run.add_argument("--dry-run", action="store_true", help="실제 LLM 호출 없이 계획만 출력")
    p_run.add_argument(
        "--resume-failed",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="이전 failed 스텝을 재실행할지 여부 (기본: 미재실행)",
    )

    p_recover = sub.add_parser("recovery-approve", help="미실행 근거 확인 후 단일 단계 재개 승인")
    p_recover.add_argument("--task", type=Path, required=True)
    p_recover.add_argument("--step-id", required=True)
    p_recover.add_argument("--evidence", type=Path, required=True)
    p_recover.add_argument("--reviewer", required=True)
    p_recover.add_argument("--confirm-not-executed", action="store_true")

    p_new = sub.add_parser("new", help="예시 태스크 파일 생성")
    p_new.add_argument("--id", dest="task_id", required=True, help="태스크 ID (파일명)")
    p_new.add_argument("--title", required=True, help="태스크 제목")

    p_approve = sub.add_parser("approve", help="schema v2 step의 exact payload 승인 기록")
    p_approve.add_argument("--task", type=Path, required=True, help="태스크 JSON 파일 경로")
    p_approve.add_argument("--step-id", required=True, help="승인할 step ID")
    p_approve.add_argument("--payload-sha256", required=True, help="승인할 exact payload SHA-256")

    p_status = sub.add_parser("status", help="실행 기록 조회")
    p_status.add_argument("--task-id", default=None, help="특정 태스크 ID 조회")

    p_pipeline = sub.add_parser("pipeline", help="full-pipeline 자동화 (plan→task→conditional critique→review→PR)")
    p_pipeline.add_argument("--output-execution",type=Path)
    p_pipeline.add_argument("--output-execution-sha256")
    p_pipeline.add_argument("--instruction", required=True, help="작업 지시문")
    p_pipeline.add_argument("--branch", default="feat/autopilot", help="생성할 feature 브랜치 이름")
    p_pipeline.add_argument("--executor", default="auto", help="LLM 실행기 (auto|codex|gemini|claude)")
    p_pipeline.add_argument("--max-time", type=int, default=7200, help="전체 최대 실행 시간(초)")
    p_pipeline.add_argument("--dry-run", action="store_true", help="실제 LLM 호출 없이 흐름 확인")
    p_pipeline.add_argument("--auto", action="store_true", help="사람 게이트 없이 완전 자동 실행")
    p_pipeline.add_argument("--mode", choices=["auto", "lite", "full"], default="auto",
                            help="파이프라인 모드 (auto: 자동감지, lite: 토큰 절약, full: 전체)")
    p_pipeline.add_argument("--force", action="store_true",
                            help="짧은 지시문 경고 무시하고 강제 실행")
    p_pipeline.add_argument("--allow-dirty", action="store_true",
                            help="uncommitted 변경이 있어도 강제 실행")
    p_pipeline.add_argument("--resume", action="store_true",
                            help="이전 실행 결과에서 실패 단계부터 재개")
    p_pipeline.add_argument("--skip-pr", action="store_true",
                            help="PR 생성만 건너뛰고 파이프라인 telemetry를 완료로 기록")
    p_pipeline.add_argument("--benchmark", action="store_true",
                            help="benchmark 전용 실행으로 표시")
    p_pipeline.add_argument(
        "--work-contract",
        type=Path,
        default=None,
        help="Phase A frozen work contract를 사용해 격리·범위 제한 pipeline 실행",
    )

    p_check_contract = sub.add_parser('check-work-contract', help='모델 실행 없는 읽기 전용 V0 준비 확인')
    p_check_contract.add_argument('--instruction', required=True)
    p_check_contract.add_argument('--work-contract', type=Path, required=True)
    p_check_contract.add_argument('--workspace-parent', type=Path, required=True)

    p_freeze_contract = sub.add_parser(
        "freeze-work-contract",
        help="현재 clean commit과 승인된 Autopilot 작업 범위를 불변 contract로 동결",
    )
    p_freeze_contract.add_argument("--instruction", required=True)
    p_freeze_contract.add_argument("--run-id", required=True)
    p_freeze_contract.add_argument("--allowed-path", action="append", required=True)
    p_freeze_contract.add_argument(
        "--allowed-operation",
        action="append",
        choices=["create", "modify", "delete"],
        required=True,
    )
    p_freeze_contract.add_argument(
        "--change-class",
        choices=["document_only", "implementation", "synthetic", "benchmark_maintenance"],
        required=True,
    )
    p_freeze_contract.add_argument(
        "--test-policy", choices=["optional", "required"], required=True
    )
    p_freeze_contract.add_argument(
        "--verify-command-json",
        action="append",
        default=[],
        help='검증 argv JSON 배열. 예: ["pytest","-q"]',
    )
    p_freeze_contract.add_argument("--mode", choices=["lite", "full"], required=True)
    p_freeze_contract.add_argument("--branch", required=True)
    p_freeze_contract.add_argument("--output", type=Path, required=True)
    p_freeze_contract.add_argument("--mission-packet", type=Path, required=True)
    p_freeze_contract.add_argument("--mission-approval", type=Path, required=True)
    p_freeze_contract.add_argument("--mission-approval-session-id", required=True)


    p_pipeline_status = sub.add_parser("pipeline-status", help="pipeline 실행 결과 상태 조회")
    p_pipeline_status.add_argument("--watch", action="store_true", help="N초 간격으로 화면을 갱신하며 실시간 모니터링")
    p_pipeline_status.add_argument("--interval", type=int, default=2, help="--watch 갱신 주기(초, 기본 2, 최소 1)")
    p_pipeline_status.add_argument("--recover", action="store_true", help="stale running 상태를 hold로 수동 복구")
    p_pipeline_status.add_argument("--expect-pid", type=int, default=None, help="방금 시작한 pipeline PID")
    p_pipeline_status.add_argument("--expect-branch", default=None, help="방금 시작한 pipeline 브랜치")
    p_pipeline_status.add_argument("--expect-instruction", default=None, help="방금 시작한 pipeline 지시문")
    p_pipeline_status.add_argument("--wait-start", type=float, default=0, help="일치하는 시작 receipt 대기 시간(초)")

    p_benchmark_report = sub.add_parser("benchmark-report", help="pipeline 결과를 벤치마크 리포트 JSON으로 출력")
    p_benchmark_report.add_argument("--result-file", type=Path, default=None, help="읽을 pipeline result JSON 경로")
    p_benchmark_report.add_argument("--format", choices=["json"], default="json", help="출력 형식 (v1: json)")

    p_runs = sub.add_parser("runs", help="pipeline 실행 이력 조회 (.omc/runs/)")
    p_runs.add_argument("--limit", type=int, default=20, help="표시할 최대 개수 (기본: 20)")
    p_runs.add_argument("--branch", dest="branch_filter", default=None, help="브랜치 이름 필터")
    p_runs.add_argument("--status", dest="status_filter", default=None, help="상태 필터 (completed/failed 등)")

    p_overview = sub.add_parser("overview", help="read-only autopilot 관제 요약")
    p_overview.add_argument("--limit", type=int, default=10, help="표시할 최대 run 개수 (기본: 10)")

    args = ap.parse_args()
    if args.cmd == "pipeline" and (args.output_execution or args.output_execution_sha256):
        if not args.output_execution or not args.output_execution_sha256:
            print("출력 기록 실행 문맥과 해시가 모두 필요합니다.",file=sys.stderr);return 2
        original=list(sys.argv)
        def invoke():
            argv=list(original)
            for flag in ("--output-execution","--output-execution-sha256"):
                i=argv.index(flag);del argv[i:i+2]
            sys.argv=argv
            try:return main()
            finally:sys.argv=original
        try:return detached_pipeline_cli(omc_utils.project_root(args.target),args.output_execution,args.output_execution_sha256,invoke)
        except (OSError,ValueError,TypeError,KeyError):
            print("기록 전달을 확인하지 못했습니다. 후속 진행을 보류합니다.",file=sys.stderr);return 2

    root = omc_utils.project_root(args.target)

    if args.cmd == "recovery-approve":
        return cmd_recovery_approve(root, args.task.resolve(), args.step_id, args.evidence.resolve(), args.reviewer, args.confirm_not_executed)
    if args.cmd == "run":
        task_file = args.task if args.task.is_absolute() else (root / args.task)
        return cmd_run(
            root,
            task_file,
            dry_run=args.dry_run,
            resume_failed=args.resume_failed,
            recovery_step=args.recovery_step,
            recovery_details=args.recovery_details,
        )
    if args.cmd == "new":
        return cmd_new(root, args.task_id, args.title)
    if args.cmd == "approve":
        task_file = args.task if args.task.is_absolute() else (root / args.task)
        return cmd_approve(
            root,
            task_file=task_file,
            step_id=args.step_id,
            payload_sha256=args.payload_sha256,
        )
    if args.cmd == "status":
        return cmd_status(root, args.task_id)
    if args.cmd == 'check-work-contract':
        result = autopilot_safe.check_work_contract(root, args.work_contract, args.instruction, args.workspace_parent)
        result.update(explanation={'READY_STATIC': '정적 준비 확인 통과. 실행 승인은 별도입니다.',
            'BLOCKED': '계약 또는 경로 설정 충돌로 실행을 보류합니다.',
            'UNVERIFIED': '정적으로 확인할 수 없어 실행을 보류합니다.',
            'ERROR': '준비 확인 중 입출력 오류가 발생했습니다.'}[result['status']],
            target=str(root), environment_policy='호출별 외부 HOME/TMPDIR/XDG_CACHE_HOME 및 pytest 경로',
            unexecuted=['모델', 'baseline', '승인 소비', 'clone', 'run 생성'])
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0 if result['status']=='READY_STATIC' else 2 if result['status']=='ERROR' else 1
    if args.cmd == "freeze-work-contract":
        verification_commands: list[list[str]] = []
        try:
            for raw_command in args.verify_command_json:
                parsed = json.loads(raw_command)
                if not isinstance(parsed, list):
                    raise ValueError("verification command must be an argv array")
                verification_commands.append(parsed)
        except (json.JSONDecodeError, ValueError) as exc:
            print(f"[SAFE PIPELINE] invalid verification command: {exc}", file=sys.stderr)
            return 1
        output = args.output if args.output.is_absolute() else root / args.output
        return cmd_freeze_work_contract(
            root,
            instruction=args.instruction,
            run_id=args.run_id,
            allowed_paths=args.allowed_path,
            allowed_operations=args.allowed_operation,
            change_class=args.change_class,
            test_policy=args.test_policy,
            verification_commands=verification_commands,
            mode=args.mode,
            branch=args.branch,
            output=output,
            mission_packet_path=args.mission_packet,
            mission_approval_path=args.mission_approval,
            mission_approval_session_id=args.mission_approval_session_id,
        )
    if args.cmd == "pipeline-status":
        return cmd_pipeline_status(
            root,
            watch=args.watch,
            interval=args.interval,
            recover=args.recover,
            expected_pid=args.expect_pid,
            expected_branch=args.expect_branch,
            expected_instruction=args.expect_instruction,
            wait_start=args.wait_start,
        )
    if args.cmd == "benchmark-report":
        return cmd_benchmark_report(root, result_file=args.result_file, output_format=args.format)
    if args.cmd == "runs":
        return cmd_runs(root, limit=args.limit, branch_filter=args.branch_filter, status_filter=args.status_filter)
    if args.cmd == "overview":
        return cmd_overview(root, limit=args.limit)
    if args.cmd == "pipeline":
        # pre-flight 검증
        if args.skip_pr and not args.benchmark:
            print("[PIPELINE] ❌ --skip-pr는 --benchmark과 함께 사용해야 합니다", file=sys.stderr)
            return 1
        checked_instruction = args.instruction.strip()
        if not checked_instruction:
            print("[PIPELINE] ❌ --instruction이 비어있습니다.", file=sys.stderr)
            return 1
        args.branch = args.branch.strip()
        if not args.branch:
            print("[PIPELINE] ❌ --branch가 비어있습니다.", file=sys.stderr)
            return 1
        if len(checked_instruction) < 10 and not args.force:
            print(
                f"[PIPELINE] ⚠️  지시문이 너무 짧습니다 ({len(checked_instruction)}자).\n"
                "           구체적인 지시문을 작성하거나 --force로 강제 실행하세요.",
                file=sys.stderr,
            )
            return 1
        if args.work_contract is not None:
            if args.dry_run:
                print(
                    "[SAFE PIPELINE] --dry-run은 아직 지원하지 않습니다. 실제 실행 없이 contract만 검증하려면 별도 검증 명령을 사용하세요.",
                    file=sys.stderr,
                )
                return 1
            if args.allow_dirty or args.resume or args.skip_pr or args.benchmark:
                print(
                    "[SAFE PIPELINE] --allow-dirty/--resume/--skip-pr/--benchmark는 지원하지 않습니다",
                    file=sys.stderr,
                )
                return 1
            contract_path = (
                args.work_contract
                if args.work_contract.is_absolute()
                else root / args.work_contract
            )
            return cmd_safe_pipeline(
                root,
                instruction=args.instruction,
                contract_path=contract_path,
                executor_pref=args.executor,
                max_time=args.max_time,
            )
        return cmd_pipeline(
            root,
            instruction=checked_instruction,
            branch=args.branch,
            executor_pref=args.executor,
            max_time=args.max_time,
            dry_run=args.dry_run,
            auto=args.auto,
            mode_arg=args.mode,
            allow_dirty=args.allow_dirty,
            resume=args.resume,
            skip_pr=args.skip_pr,
            benchmark=args.benchmark,
        )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
