#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
from collections.abc import Callable
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
import re
import selectors
import shlex
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

if __name__ == "__main__" and sys.argv[1:2] == ["status"]:
    sys.dont_write_bytecode = True

sys.path.insert(0, str(Path(__file__).resolve().parent))
import omc_utils  # noqa: E402
import omc_review_snapshot  # noqa: E402
from omc_decision_input import (  # noqa: E402
    build_status_followup_input,
    resolve_status_followup_from_input,
)

_LOCK_REGISTRY: dict[str, dict[str, object]] = {}
_CAPTURE_OUTPUT_LIMIT = 1024 * 1024
_CAPTURE_FIELDS = {
    "READY": {
        "schema_version", "status", "session_id", "work_id", "request_sha256",
        "baseline_commit", "repository_root_sha256", "verification_plan",
        "verification_plan_sha256", "work_class_lock_sha256", "started_at",
        "capture_sha256", "signoff",
    },
    "VERIFIED": {
        "schema_version", "status", "session_id", "work_id",
        "start_capture_sha256", "verification_passed", "verified_tree",
        "observed_tree", "tree_unchanged", "results", "completed_at",
        "capture_sha256", "signoff",
    },
    "COMPLETE": {
        "schema_version", "status", "capture_validity", "claim", "session_id",
        "work_id", "start_capture_sha256", "verification_capture_sha256",
        "completion_sha256", "baseline_commit", "followup_commit", "changed_paths",
        "verification_passed", "user_outcome", "correction_evidence", "captured_at",
        "completion_session_id", "completion_request_sha256",
        "completion_lineage_sha256", "root_session_id", "session_ids",
        "rework_count", "capture_sha256", "signoff",
    },
}
_CAPTURE_RESULT_FIELDS = {
    "argv", "timeout_sec", "exit_code", "timed_out", "output_overflow",
    "stdout_path", "stdout_size", "stdout_sha256", "stderr_path", "stderr_size",
    "stderr_sha256", "started_at", "completed_at",
}


def _now() -> datetime:
    return datetime.now(timezone.utc).astimezone()


def _iso_now() -> str:
    return _now().isoformat(timespec="seconds")


def _find_constitution(project_root: Path) -> str | None:
    """프로젝트의 근간이 되는 규칙 문서를 우선순위대로 찾아 내용을 반환합니다."""
    candidates = [
        project_root / "CONTRACT.md",
        project_root / "AGENTS.md",
    ]
    for path in candidates:
        if path.exists():
            content = path.read_text(encoding="utf-8").strip()
            # 너무 길면 상단 100줄만 가져오거나 요약하는 등의 처리가 필요할 수 있으나,
            # 일단 전체를 가져오되 요약본에서는 가독성을 위해 적절히 처리합니다.
            lines = content.splitlines()
            if len(lines) > 50:
                return "\n".join(lines[:50]) + "\n\n...(truncated for brevity, see " + path.name + ")"
            return content
    return None


def _slug_now() -> str:
    return _now().strftime("%Y%m%dT%H%M%S")



def _omc_root(project_root: Path) -> Path:
    return project_root / ".omc"


def _state_dir(project_root: Path) -> Path:
    return _omc_root(project_root) / "state"


def _sessions_dir(project_root: Path) -> Path:
    return _state_dir(project_root) / "sessions"


def _memory_path(project_root: Path) -> Path:
    return _omc_root(project_root) / "project-memory.json"


def _notepad_path(project_root: Path) -> Path:
    return _omc_root(project_root) / "notepad.md"


def _summary_path(project_root: Path) -> Path:
    return _omc_root(project_root) / "summary.md"


def _latest_path(project_root: Path) -> Path:
    return _state_dir(project_root) / "latest.json"


def _pending_completion_path(project_root: Path) -> Path:
    return _state_dir(project_root) / "pending-completion.json"


def _hooks_path(project_root: Path) -> Path:
    return _omc_root(project_root) / "hooks.json"


def _compact_dir(project_root: Path) -> Path:
    return _state_dir(project_root) / "compactions"


def _policy_path(project_root: Path) -> Path:
    return _omc_root(project_root) / "policy.json"


def _lock_path(project_root: Path) -> Path:
    return _state_dir(project_root) / ".lock"


def _session_path(project_root: Path, session_id: str) -> Path:
    return _sessions_dir(project_root) / session_id / "session.json"


def _runs_dir(project_root: Path) -> Path:
    return _state_dir(project_root) / "runs"


def _run_path(project_root: Path, run_id: str) -> Path:
    return _runs_dir(project_root) / f"{run_id}.json"


def _read_json(path: Path, default: dict) -> dict:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def _atomic_write_text(path: Path, text: str) -> None:
    # Freeze the prior lifecycle before any session/pending/owner write.
    for ancestor in path.parents:
        if ancestor.name == '.omc':
            from omc_edit_resume import frozen
            if frozen(ancestor.parent):
                raise ValueError('expired_work_lifecycle_frozen')
            break
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


@contextmanager
def _omc_lock(project_root: Path):
    path = _lock_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    key = str(path.resolve())
    state = _LOCK_REGISTRY.get(key)
    if state is None:
        fh = path.open("a+", encoding="utf-8")
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        state = {"fh": fh, "depth": 1}
        _LOCK_REGISTRY[key] = state
    else:
        state["depth"] = int(state["depth"]) + 1
    try:
        yield
    finally:
        state = _LOCK_REGISTRY.get(key)
        if state is None:
            return
        depth = int(state["depth"]) - 1
        if depth > 0:
            state["depth"] = depth
            return
        fh = state["fh"]
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        fh.close()
        _LOCK_REGISTRY.pop(key, None)


def _write_json(path: Path, payload: dict) -> None:
    _atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _receipt_matches(path: Path, data: bytes) -> bool:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return False
    try:
        file_stat = os.fstat(fd)
        if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_size != len(data):
            return False
        existing = bytearray()
        while len(existing) < len(data):
            chunk = os.read(fd, len(data) - len(existing))
            if not chunk:
                break
            existing.extend(chunk)
        return bytes(existing) == data
    finally:
        os.close(fd)


def _write_immutable_receipt(path: Path, receipt: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("mission_receipt_path_untrusted")
    data = (
        json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    fd, temporary_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    temporary_path = Path(temporary_name)
    try:
        try:
            offset = 0
            while offset < len(data):
                written = os.write(fd, data[offset:])
                if written <= 0:
                    raise OSError("mission_receipt_write_incomplete")
                offset += written
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            os.link(temporary_path, path, follow_symlinks=False)
        except FileExistsError as exc:
            if not _receipt_matches(path, data):
                raise ValueError("mission_receipt_already_exists") from exc
    finally:
        try:
            os.unlink(temporary_path)
        except FileNotFoundError:
            pass
    directory_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def _ensure_tree(project_root: Path) -> None:
    omc_root = _omc_root(project_root)
    state_dir = _state_dir(project_root)
    sessions_dir = _sessions_dir(project_root)
    omc_root.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    sessions_dir.mkdir(parents=True, exist_ok=True)
    _runs_dir(project_root).mkdir(parents=True, exist_ok=True)
    _compact_dir(project_root).mkdir(parents=True, exist_ok=True)

    memory_path = _memory_path(project_root)
    if not memory_path.exists():
        _write_json(
            memory_path,
            {
                "version": 1,
                "created_at": _iso_now(),
                "updated_at": _iso_now(),
                "entries": [],
            },
        )

    notepad_path = _notepad_path(project_root)
    if not notepad_path.exists():
        _atomic_write_text(
            notepad_path,
            "# OMC Notepad\n\n- 생성됨: 아직 기록 없음\n",
        )

    summary_path = _summary_path(project_root)
    if not summary_path.exists():
        _atomic_write_text(
            summary_path,
            "# OMC Summary\n\n- 생성됨: 아직 요약 없음\n",
        )

    latest_path = _latest_path(project_root)
    if not latest_path.exists():
        _write_json(
            latest_path,
            {
                "version": 1,
                "updated_at": _iso_now(),
                "latest_session_id": None,
                "latest_confirmed_session_id": None,
                "latest_confirmed_roles": [],
                "latest_confirmed_request": None,
                "latest_confirmation": {"status": "none"},
                "active_run_id": None,
                "latest_run_id": None,
            },
        )

    hooks_path = _hooks_path(project_root)
    if not hooks_path.exists():
        _write_json(
            hooks_path,
            {
                "version": 1,
                "hooks": {
                    "session_start": [
                        {"type": "shell", "command": "python3 scripts/omc_context.py --target ."},
                        {"type": "builtin", "name": "refresh_notepad"},
                        {
                            "type": "shell",
                            "name": "omc_status_check",
                            "command": "python3 scripts/omc.py state status",
                            "description": "새 세션 시작 시 OMC 상태 자동 출력 — LLM이 confirmed 여부를 즉시 파악",
                        },
                        {
                            "type": "shell",
                            "name": "role_reminder",
                            "command": "echo '[OMC] 역할 선언 필수: analysis(읽기전용) | directive(파일수정/실행) | analysis+directive(둘다)'",
                            "description": "역할 구분을 LLM에게 상기시킴",
                        },
                    ],
                    "session_end": [
                        {"type": "builtin", "name": "refresh_notepad"},
                        {"type": "builtin", "name": "auto_compact"},
                    ],
                    "pre_compact": [{"type": "builtin", "name": "snapshot_memory"}],
                    "post_compact": [{"type": "builtin", "name": "refresh_notepad"}],
                },
            },
        )

    policy_path = _policy_path(project_root)
    if not policy_path.exists():
        _write_json(
            policy_path,
            {
                "version": 1,
                "enforce_confirm": True,
                "auto_compact_threshold_count": 50,
                "auto_compact_keep_entries": 25,
                "notes": "Mutating commands should be blocked until the latest OMC session is confirmed.",
            },
        )
    else:
        # 기존 policy.json에 auto_compact 키가 없으면 비침습적으로 추가
        try:
            existing = _read_json(policy_path, {})
            updated = False
            if "auto_compact_threshold_count" not in existing:
                existing["auto_compact_threshold_count"] = 50
                updated = True
            if "auto_compact_keep_entries" not in existing:
                existing["auto_compact_keep_entries"] = 25
                updated = True
            if updated:
                _write_json(policy_path, existing)
        except Exception:
            pass


def _git_info(project_root: Path) -> dict[str, object]:
    def run_git(*args: str) -> str | None:
        proc = subprocess.run(
            ["git", "-C", str(project_root), *args],
            check=False,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            return None
        return proc.stdout.strip() or None

    head = run_git("rev-parse", "HEAD")
    branch = run_git("branch", "--show-current")
    last_commit = run_git("log", "-1", "--pretty=%s")
    dirty_lines = run_git("status", "--short")
    dirty_count = len([line for line in (dirty_lines or "").splitlines() if line.strip()])
    return {
        "head": head,
        "branch": branch,
        "last_commit": last_commit,
        "dirty_count": dirty_count,
    }


def _read_completion_object(path: Path) -> tuple[dict | None, str | None]:
    """Strict reads for completion collection only; preserve ambiguous inputs."""
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return None, 'missing'
    except OSError:
        return None, 'read_failed'
    if not stat.S_ISREG(mode):
        return None, 'input_invalid'
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return None, 'input_invalid'
            raw = stream.read()
    except OSError:
        return None, 'read_failed'
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError):
        return None, 'json_invalid'
    if not isinstance(value, dict):
        return None, 'fields_invalid'
    return value, None


def record_completion_receipt(project_root: Path) -> dict[str, object]:
    """Bind HEAD to the explicitly pending coding session in constant time."""
    with _omc_lock(project_root):
        def failure(reason: str, code: str) -> dict[str, object]:
            return {'status': 'error', 'reason': reason, 'reason_code': code}

        pending_path = _pending_completion_path(project_root)
        pending, read_error = _read_completion_object(pending_path)
        if read_error == 'missing':
            return {'status': 'skipped', 'reason': 'no pending completion',
                    'reason_code': 'no_pending_completion'}
        if read_error:
            return failure('pending completion cannot be read', 'pending_' + read_error)

        def run_git(*args: str, text: bool = True) -> subprocess.CompletedProcess:
            return subprocess.run(
                ["git", "-C", str(project_root), *args],
                check=False,
                capture_output=True,
                text=text,
            )

        pending_v1_fields = {
            "schema_version",
            "session_id",
            "baseline_head",
            "request_sha256",
        }
        pending_v2_fields = pending_v1_fields | {
            "work_class",
            "work_class_locked_at",
        }
        pending_v3_fields = pending_v2_fields | {
            "work_id", "root_session_id", "session_ids", "rework_count",
        }
        pending_schema = pending.get("schema_version")
        expected_pending_fields = (
            pending_v1_fields if pending_schema == 1 else (
                pending_v2_fields if pending_schema == 2 else pending_v3_fields
            )
        )
        if (
            type(pending_schema) is not int or pending_schema not in {1, 2, 3}
            or set(pending) != expected_pending_fields
        ):
            return failure('pending completion is invalid', 'pending_fields_invalid')

        session_id = pending.get("session_id")
        if (not isinstance(session_id, str) or not session_id or session_id in {'.', '..'}
                or '/' in session_id or '\\' in session_id):
            return failure('pending completion is invalid', 'pending_fields_invalid')
        session_path = _session_path(project_root, session_id)
        session, read_error = _read_completion_object(session_path)
        if read_error:
            return failure('completion session cannot be read', 'session_' + read_error)
        confirmation = session.get("confirmation")
        role_ids = session.get("role_ids")
        request = session.get("request")
        git = session.get("git")
        work_class = session.get("work_class")
        work_class_locked_at = session.get("created_at")
        if (
            session.get("session_id") != session_id
            or not isinstance(confirmation, dict)
            or confirmation.get("status") != "confirmed"
            or not isinstance(role_ids, list)
            or "senior_coding" not in role_ids
            or not isinstance(request, str)
            or not request.strip()
            or not isinstance(git, dict)
            or git.get("head") != pending.get("baseline_head")
            or _canonical_sha256(request) != pending.get("request_sha256")
        ):
            return failure('pending completion does not match session', 'pending_session_mismatch')
        if pending_schema in {2, 3} and (
            work_class not in _COMPLETION_WORK_CLASSES
            or work_class != pending.get("work_class")
            or not isinstance(work_class_locked_at, str)
            or work_class_locked_at != pending.get("work_class_locked_at")
        ):
            return failure('pending completion does not match session', 'pending_session_mismatch')
        if pending_schema == 3 and not _pending_completion_matches_session(
            project_root,
            pending,
            current_head=pending.get("baseline_head"),
        ):
            return failure('pending completion is invalid', 'pending_lineage_invalid')

        followup_result = run_git("rev-parse", "--verify", "HEAD^{commit}")
        if followup_result.returncode != 0:
            return failure('git commit cannot be resolved', 'completion_git_unresolved')
        followup = followup_result.stdout.strip()
        session_head = run_git("rev-parse", "--verify", f"{git['head']}^{{commit}}")
        if session_head.returncode != 0:
            return failure('pending completion does not match commit parent', 'completion_parent_mismatch')
        # A valid unchanged baseline is ordinary absence, including a root commit.
        # Keep the pending work available for its eventual followup commit.
        if followup == session_head.stdout.strip():
            return {'status': 'skipped', 'reason': 'no followup commit',
                    'reason_code': 'no_followup_commit'}
        baseline_result = run_git("rev-parse", "--verify", "HEAD^1^{commit}")
        if baseline_result.returncode != 0:
            return failure('git commit cannot be resolved', 'completion_git_unresolved')
        baseline = baseline_result.stdout.strip()
        if session_head.stdout.strip() != baseline:
            return failure('pending completion does not match commit parent', 'completion_parent_mismatch')
        receipt_path = session_path.parent / "completion.json"
        if receipt_path.exists():
            return {"status": "skipped", "reason": "completion receipt already exists"}

        changed_result = run_git(
            "diff",
            "--name-only",
            "-z",
            baseline,
            followup,
            text=False,
        )
        if changed_result.returncode != 0:
            return failure('changed paths cannot be resolved', 'completion_paths_unresolved')
        changed_paths = sorted(
            path.decode("utf-8")
            for path in changed_result.stdout.split(b"\0")
            if path
        )
        if not changed_paths:
            return {"status": "skipped", "reason": "followup commit has no changed paths"}

        receipt = {
            "schema_version": 2 if pending_schema == 3 else pending_schema,
            "session_id": str(session_id),
            "request_sha256": _canonical_sha256(request),
            "baseline_commit": baseline,
            "followup_commit": followup,
            "completed_at": _iso_now(),
            "changed_paths": changed_paths,
            "provider_outputs_available": False,
        }
        if pending_schema in {2, 3}:
            receipt.update({
                "work_class": work_class,
                "work_class_locked_at": work_class_locked_at,
            })
        if pending_schema == 3:
            _write_json(session_path.parent / "completion-lineage.json", {
                "schema_version": 1,
                "evidence_status": "informational_unverified",
                "session_id": str(session_id),
                "work_id": pending["work_id"],
                "root_session_id": pending["root_session_id"],
                "session_ids": pending["session_ids"],
                "rework_count": pending["rework_count"],
            })
        _write_json(receipt_path, receipt)
        pending_path.unlink(missing_ok=True)
        return {"status": "ok", "path": str(receipt_path), "receipt": receipt}


def _canonical_sha256(value: object) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _capture_dir(project_root: Path, session_id: str) -> Path:
    return _sessions_dir(project_root) / session_id / "capture"


def _regular_bytes(path: Path) -> bytes:
    nofollow = getattr(os, "O_NOFOLLOW", None)
    if nofollow is None:
        raise ValueError("nofollow unavailable")
    try:
        descriptor = os.open(path, os.O_RDONLY | nofollow)
    except OSError as error:
        if error.errno == getattr(os, "ELOOP", 62):
            raise ValueError("input not regular file") from error
        raise ValueError("input not regular file") from error
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError("input not regular file")
        chunks: list[bytes] = []
        while chunk := os.read(descriptor, 65536):
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(descriptor)


def _exclusive_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        offset = 0
        while offset < len(payload):
            offset += os.write(descriptor, payload[offset:])
        os.fsync(descriptor)
    except Exception:
        os.close(descriptor)
        path.unlink(missing_ok=True)
        raise
    else:
        os.close(descriptor)
        parent = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)


def _capture_public_key(private_key: Ed25519PrivateKey) -> str:
    raw = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return base64.b64encode(raw).decode("ascii")


def _capture_canonical(document: dict[str, object]) -> bytes:
    return json.dumps(
        document,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _capture_digest(document: dict[str, object]) -> str:
    payload = json.loads(json.dumps(document))
    payload["capture_sha256"] = ""
    payload["signoff"]["signature"] = ""
    return hashlib.sha256(_capture_canonical(payload)).hexdigest()


def _seal_capture(
    document: dict[str, object],
    *,
    private_key: Ed25519PrivateKey,
) -> dict[str, object]:
    sealed = json.loads(json.dumps(document))
    sealed["signoff"] = {
        "signer": "work-class-capture-v1",
        "signer_public_key": _capture_public_key(private_key),
        "signature": "",
    }
    sealed["capture_sha256"] = _capture_digest(sealed)
    payload = json.loads(json.dumps(sealed))
    payload["signoff"]["signature"] = ""
    sealed["signoff"]["signature"] = base64.b64encode(
        private_key.sign(_capture_canonical(payload))
    ).decode("ascii")
    return sealed


def _verify_capture(document: object, trusted_public_key: str) -> dict[str, object]:
    if not isinstance(document, dict):
        raise ValueError("capture receipt invalid")
    expected_fields = _CAPTURE_FIELDS.get(document.get("status"))
    signoff = document.get("signoff")
    if (
        expected_fields is None
        or set(document) != expected_fields
        or document.get("schema_version") != 1
        or not isinstance(signoff, dict)
        or set(signoff) != {"signer", "signer_public_key", "signature"}
        or signoff.get("signer") != "work-class-capture-v1"
        or signoff.get("signer_public_key") != trusted_public_key
        or document.get("capture_sha256") != _capture_digest(document)
    ):
        raise ValueError("capture receipt invalid")
    if document["status"] == "READY":
        _validate_verification_plan(document.get("verification_plan"))
    if document["status"] == "VERIFIED":
        results = document.get("results")
        if (
            not isinstance(results, list)
            or not results
            or any(not isinstance(item, dict) or set(item) != _CAPTURE_RESULT_FIELDS for item in results)
        ):
            raise ValueError("capture receipt invalid")
    payload = json.loads(json.dumps(document))
    payload["signoff"]["signature"] = ""
    try:
        Ed25519PublicKey.from_public_bytes(
            base64.b64decode(trusted_public_key, validate=True)
        ).verify(
            base64.b64decode(str(signoff.get("signature")), validate=True),
            _capture_canonical(payload),
        )
    except (InvalidSignature, TypeError, ValueError) as error:
        raise ValueError("capture receipt invalid") from error
    return document


def _capture_keys(
    project_root: Path,
    *,
    signer_private_key: Ed25519PrivateKey | None = None,
    trusted_public_key: str | None = None,
) -> tuple[Ed25519PrivateKey, str]:
    if signer_private_key is None or trusted_public_key is None:
        import omc_work_class_lock

        configuration = omc_work_class_lock.resolve_configuration(project_root)
        if configuration is None:
            raise ValueError("capture signer unavailable")
        trusted_public_key = configuration["trusted_public_key"]
        signer_private_key = omc_work_class_lock.load_private_key(project_root)
    if signer_private_key is None or _capture_public_key(signer_private_key) != trusted_public_key:
        raise ValueError("capture signer mismatch")
    return signer_private_key, trusted_public_key


def _capture_trusted_key(
    project_root: Path,
    trusted_public_key: str | None,
) -> str:
    if trusted_public_key is not None:
        return trusted_public_key
    import omc_work_class_lock

    configuration = omc_work_class_lock.resolve_configuration(project_root)
    if configuration is None:
        raise ValueError("capture signer unavailable")
    return configuration["trusted_public_key"]


def _capture_session(
    project_root: Path,
    *,
    prefer_existing: bool = False,
) -> dict[str, object]:
    latest = _read_json(_latest_path(project_root), {})
    pending = _read_json(_pending_completion_path(project_root), {})
    session_ids: list[str] = []
    if prefer_existing:
        capture_sessions = sorted(
            path.parent.parent.name
            for path in _sessions_dir(project_root).glob("*/capture/start.json")
        )
        active_sessions = [
            session_id
            for session_id in capture_sessions
            if not (_capture_dir(project_root, session_id) / "terminal.json").exists()
        ]
        if len(active_sessions) > 1:
            raise ValueError("capture session ambiguous")
        if active_sessions:
            session_ids.extend(active_sessions)
        elif capture_sessions:
            session_ids.append(capture_sessions[-1])
    pending_session_id = pending.get("session_id")
    latest_session_id = latest.get("latest_confirmed_session_id")
    if isinstance(pending_session_id, str):
        session_ids.append(pending_session_id)
    if isinstance(latest_session_id, str):
        session_ids.append(latest_session_id)
    session_id = next((item for item in session_ids if item), None)
    if session_id is None:
        raise ValueError("confirmed session required")
    session = _read_json(_session_path(project_root, session_id), {})
    if (
        session.get("session_id") != session_id
        or session.get("confirmation", {}).get("status") != "confirmed"
        or not isinstance(session.get("work_id"), str)
        or not session["work_id"]
        or not isinstance(session.get("request"), str)
    ):
        raise ValueError("confirmed session invalid")
    return session


def _validate_verification_plan(document: object) -> dict[str, object]:
    if (
        not isinstance(document, dict)
        or set(document) != {"schema_version", "commands"}
        or document.get("schema_version") != 1
        or not isinstance(document.get("commands"), list)
        or not document["commands"]
    ):
        raise ValueError("verification plan invalid")
    for command in document["commands"]:
        if (
            not isinstance(command, dict)
            or set(command) != {"argv", "timeout_sec"}
            or not isinstance(command.get("argv"), list)
            or not command["argv"]
            or not all(isinstance(arg, str) and arg for arg in command["argv"])
            or not isinstance(command.get("timeout_sec"), int)
            or isinstance(command["timeout_sec"], bool)
            or not 1 <= command["timeout_sec"] <= 3600
        ):
            raise ValueError("verification plan invalid")
    return document


def start_capture(
    project_root: Path,
    verification_plan_path: Path,
    *,
    signer_private_key: Ed25519PrivateKey | None = None,
    trusted_public_key: str | None = None,
) -> dict[str, object]:
    project_root = project_root.resolve()
    private_key, public_key = _capture_keys(
        project_root,
        signer_private_key=signer_private_key,
        trusted_public_key=trusted_public_key,
    )
    plan_bytes = _regular_bytes(verification_plan_path)
    try:
        plan = _validate_verification_plan(json.loads(plan_bytes.decode("utf-8")))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("verification plan invalid") from error
    session = _capture_session(project_root)
    session_id = str(session["session_id"])
    capture_dir = _capture_dir(project_root, session_id)
    destination = capture_dir / "start.json"
    if destination.exists():
        raise ValueError("capture already started")
    active_captures = [
        path
        for path in _sessions_dir(project_root).glob("*/capture/start.json")
        if not (path.parent / "terminal.json").exists()
    ]
    if active_captures:
        raise ValueError("capture already active")
    git = session.get("git")
    baseline_prefix = git.get("head") if isinstance(git, dict) else None
    head = subprocess.run(
        ["git", "-C", str(project_root), "rev-parse", "HEAD^{commit}"],
        check=False,
        capture_output=True,
        text=True,
    )
    dirty = subprocess.run(
        [
            "git", "-C", str(project_root), "status", "--porcelain",
            "--untracked-files=all", "--", ".", ":(exclude).omc",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if (
        head.returncode != 0
        or not isinstance(baseline_prefix, str)
        or not head.stdout.strip().startswith(baseline_prefix)
        or dirty.returncode != 0
        or bool(dirty.stdout.strip())
    ):
        raise ValueError("retrospective capture forbidden")
    lock_path = _sessions_dir(project_root) / session_id / "work_class_lock.json"
    try:
        import omc_plan_candidate_universe as candidate_universe

        lock = json.loads(_regular_bytes(lock_path).decode("utf-8"))
        candidate_universe._validate_work_class_lock_receipt_envelope(
            lock, expected_status="frozen"
        )
        candidate_universe._verify_document(
            lock,
            digest_field="receipt_sha256",
            trusted_public_keys={public_key},
            expected_digest=str(lock.get("receipt_sha256")),
            expected_signer="independent-work-class-lock-v1",
            label="work class lock receipt",
        )
    except (OSError, TypeError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        raise ValueError("work class lock invalid") from error
    if (
        not isinstance(lock, dict)
        or lock.get("session_id") != session_id
        or lock.get("request_sha256") != _canonical_sha256(session["request"])
        or lock.get("baseline_commit") != head.stdout.strip()
        or lock.get("signoff", {}).get("signer_public_key") != public_key
    ):
        raise ValueError("work class lock invalid")
    receipt = _seal_capture(
        {
            "schema_version": 1,
            "status": "READY",
            "session_id": session_id,
            "work_id": session["work_id"],
            "request_sha256": _canonical_sha256(session["request"]),
            "baseline_commit": head.stdout.strip(),
            "repository_root_sha256": hashlib.sha256(str(project_root).encode()).hexdigest(),
            "verification_plan": plan,
            "verification_plan_sha256": hashlib.sha256(plan_bytes).hexdigest(),
            "work_class_lock_sha256": lock.get("receipt_sha256"),
            "started_at": _iso_now(),
            "capture_sha256": "",
            "signoff": {},
        },
        private_key=private_key,
    )
    _exclusive_bytes(
        destination,
        json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True).encode() + b"\n",
    )
    return receipt


def _run_bounded_command(
    argv: list[str],
    *,
    cwd: Path,
    timeout_sec: int,
) -> tuple[int, bytes, bytes, bool, bool]:
    process = subprocess.Popen(
        argv,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    selector = selectors.DefaultSelector()
    assert process.stdout is not None and process.stderr is not None
    selector.register(process.stdout, selectors.EVENT_READ, "stdout")
    selector.register(process.stderr, selectors.EVENT_READ, "stderr")
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    deadline = time.monotonic() + timeout_sec
    overflow = False
    timed_out = False

    def terminate_group() -> None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    while selector.get_map():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            timed_out = True
            terminate_group()
            break
        events = selector.select(min(remaining, 0.1))
        if not events and process.poll() is not None:
            events = [(key, selectors.EVENT_READ) for key in selector.get_map().values()]
        for key, _ in events:
            chunk = os.read(key.fileobj.fileno(), 65536)
            if not chunk:
                selector.unregister(key.fileobj)
                continue
            buffers[key.data].extend(chunk)
            if len(buffers[key.data]) > _CAPTURE_OUTPUT_LIMIT:
                overflow = True
                terminate_group()
                break
        if overflow:
            break
    if overflow or timed_out:
        process.wait()
    else:
        process.wait()
    selector.close()
    return (
        process.returncode,
        bytes(buffers["stdout"][:_CAPTURE_OUTPUT_LIMIT]),
        bytes(buffers["stderr"][:_CAPTURE_OUTPUT_LIMIT]),
        timed_out,
        overflow,
    )


def _candidate_tree(project_root: Path) -> str:
    unstaged = subprocess.run(
        ["git", "-C", str(project_root), "diff", "--quiet", "--"],
        check=False,
    )
    untracked = subprocess.run(
        [
            "git", "-C", str(project_root), "ls-files", "--others",
            "--exclude-standard", "-z", "--", ".", ":(exclude).omc",
        ],
        check=False,
        capture_output=True,
    )
    tree = subprocess.run(
        ["git", "-C", str(project_root), "write-tree"],
        check=False,
        capture_output=True,
        text=True,
    )
    if (
        unstaged.returncode != 0
        or untracked.returncode != 0
        or bool(untracked.stdout)
        or tree.returncode != 0
        or not re.fullmatch(r"[0-9a-f]{40}", tree.stdout.strip())
    ):
        raise ValueError("verification tree invalid")
    return tree.stdout.strip()


def _validate_capture_context(
    project_root: Path,
    session: dict[str, object],
    start: dict[str, object],
    trusted_public_key: str,
) -> None:
    expected_request_sha256 = _canonical_sha256(session.get("request"))
    expected_root_sha256 = hashlib.sha256(str(project_root).encode()).hexdigest()
    session_git = session.get("git")
    session_head = session_git.get("head") if isinstance(session_git, dict) else None
    if (
        start.get("session_id") != session.get("session_id")
        or start.get("work_id") != session.get("work_id")
        or start.get("request_sha256") != expected_request_sha256
        or start.get("repository_root_sha256") != expected_root_sha256
        or not isinstance(session_head, str)
        or not str(start.get("baseline_commit", "")).startswith(session_head)
    ):
        raise ValueError("capture context invalid")

    try:
        import omc_plan_candidate_universe as candidate_universe

        lock_path = (
            _sessions_dir(project_root)
            / str(session["session_id"])
            / "work_class_lock.json"
        )
        lock = json.loads(_regular_bytes(lock_path).decode("utf-8"))
        candidate_universe._validate_work_class_lock_receipt_envelope(
            lock, expected_status="frozen"
        )
        candidate_universe._verify_document(
            lock,
            digest_field="receipt_sha256",
            trusted_public_keys={trusted_public_key},
            expected_digest=str(lock.get("receipt_sha256")),
            expected_signer="independent-work-class-lock-v1",
            label="work class lock receipt",
        )
    except (OSError, TypeError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        raise ValueError("capture context invalid") from error
    if (
        lock.get("session_id") != session.get("session_id")
        or lock.get("request_sha256") != expected_request_sha256
        or lock.get("baseline_commit") != start.get("baseline_commit")
        or lock.get("receipt_sha256") != start.get("work_class_lock_sha256")
    ):
        raise ValueError("capture context invalid")


def verify_capture(
    project_root: Path,
    *,
    signer_private_key: Ed25519PrivateKey | None = None,
    trusted_public_key: str | None = None,
) -> dict[str, object]:
    project_root = project_root.resolve()
    private_key, public_key = _capture_keys(
        project_root,
        signer_private_key=signer_private_key,
        trusted_public_key=trusted_public_key,
    )
    session = _capture_session(project_root, prefer_existing=True)
    capture_dir = _capture_dir(project_root, str(session["session_id"]))
    result_path = capture_dir / "verification.json"
    if result_path.exists():
        raise ValueError("capture verification already recorded")
    start = _verify_capture(
        json.loads(_regular_bytes(capture_dir / "start.json").decode("utf-8")),
        public_key,
    )
    _validate_capture_context(project_root, session, start, public_key)
    current_head = subprocess.run(
        ["git", "-C", str(project_root), "rev-parse", "HEAD^{commit}"],
        check=False,
        capture_output=True,
        text=True,
    )
    if current_head.returncode != 0 or current_head.stdout.strip() != start.get("baseline_commit"):
        raise ValueError("capture context invalid")
    candidate_tree_before = _candidate_tree(project_root)
    results: list[dict[str, object]] = []
    for index, command in enumerate(start["verification_plan"]["commands"]):
        started_at = _iso_now()
        try:
            exit_code, stdout, stderr, timed_out, overflow = _run_bounded_command(
                command["argv"], cwd=project_root, timeout_sec=command["timeout_sec"]
            )
        except OSError as error:
            exit_code, stdout, stderr, timed_out, overflow = 127, b"", str(error).encode(), False, False
        stdout_name = f"verification-{index:03d}.stdout"
        stderr_name = f"verification-{index:03d}.stderr"
        _exclusive_bytes(capture_dir / stdout_name, stdout)
        _exclusive_bytes(capture_dir / stderr_name, stderr)
        results.append({
            "argv": command["argv"],
            "timeout_sec": command["timeout_sec"],
            "exit_code": exit_code,
            "timed_out": timed_out,
            "output_overflow": overflow,
            "stdout_path": stdout_name,
            "stdout_size": len(stdout),
            "stdout_sha256": hashlib.sha256(stdout).hexdigest(),
            "stderr_path": stderr_name,
            "stderr_size": len(stderr),
            "stderr_sha256": hashlib.sha256(stderr).hexdigest(),
            "started_at": started_at,
            "completed_at": _iso_now(),
        })
    commands_passed = all(
        item["exit_code"] == 0
        and item["timed_out"] is False
        and item["output_overflow"] is False
        for item in results
    )
    try:
        observed_tree: str | None = _candidate_tree(project_root)
    except ValueError:
        observed_tree = None
    tree_unchanged = observed_tree == candidate_tree_before
    passed = commands_passed and tree_unchanged
    receipt = _seal_capture(
        {
            "schema_version": 1,
            "status": "VERIFIED",
            "session_id": start["session_id"],
            "work_id": start["work_id"],
            "start_capture_sha256": start["capture_sha256"],
            "verification_passed": passed,
            "verified_tree": candidate_tree_before,
            "observed_tree": observed_tree,
            "tree_unchanged": tree_unchanged,
            "results": results,
            "completed_at": _iso_now(),
            "capture_sha256": "",
            "signoff": {},
        },
        private_key=private_key,
    )
    _exclusive_bytes(
        result_path,
        json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True).encode() + b"\n",
    )
    return receipt


def _validate_verification_artifacts(
    capture_dir: Path, result: dict[str, object], *, read_root: Path | None = None,
) -> None:
    for item in result.get("results", []):
        if not isinstance(item, dict):
            raise ValueError("verification artifact invalid")
        for stream in ("stdout", "stderr"):
            path = capture_dir / str(item.get(f"{stream}_path", ""))
            if read_root is None:
                data = _regular_bytes(path)
            else:
                name = item.get(f"{stream}_path")
                if not isinstance(name, str) or not re.fullmatch(rf"verification-[0-9]+\.{stream}", name):
                    raise ValueError("verification artifact path invalid")
                data = _status_read_bytes(path, read_root)
                if data is None:
                    raise ValueError("verification artifact missing")
            if (
                len(data) != item.get(f"{stream}_size")
                or hashlib.sha256(data).hexdigest() != item.get(f"{stream}_sha256")
            ):
                raise ValueError("verification artifact invalid")


def _completion_bundle(
    project_root: Path,
    start: dict[str, object],
    trusted_public_key: str,
) -> tuple[dict[str, object], bytes, dict[str, object], bytes, dict[str, object]]:
    candidates: list[tuple[dict[str, object], bytes, dict[str, object], bytes, dict[str, object]]] = []
    lineage_fields = {
        "schema_version", "evidence_status", "session_id", "work_id",
        "root_session_id", "session_ids", "rework_count",
    }
    for lineage_path in _sessions_dir(project_root).glob("*/completion-lineage.json"):
        try:
            lineage_bytes = _regular_bytes(lineage_path)
            lineage = json.loads(lineage_bytes.decode("utf-8"))
        except (OSError, TypeError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
            continue
        if not isinstance(lineage, dict) or lineage.get("work_id") != start.get("work_id"):
            continue
        if (
            set(lineage) != lineage_fields
            or lineage.get("schema_version") != 1
            or lineage.get("evidence_status") != "informational_unverified"
            or lineage.get("root_session_id") != start.get("session_id")
            or not isinstance(lineage.get("session_ids"), list)
            or not lineage["session_ids"]
            or lineage["session_ids"][0] != start.get("session_id")
            or lineage["session_ids"][-1] != lineage.get("session_id")
            or any(not isinstance(item, str) or not item for item in lineage["session_ids"])
            or len(lineage["session_ids"]) != len(set(lineage["session_ids"]))
            or isinstance(lineage.get("rework_count"), bool)
            or lineage.get("rework_count") != len(lineage["session_ids"]) - 1
        ):
            raise ValueError("completion lineage invalid")
        completion_session = _read_json(
            _session_path(project_root, str(lineage["session_id"])), {}
        )
        completion_path = lineage_path.parent / "completion.json"
        try:
            completion_bytes = _regular_bytes(completion_path)
            completion = json.loads(completion_bytes.decode("utf-8"))
        except (OSError, TypeError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
            raise ValueError("completion lineage invalid") from error
        if (
            not isinstance(completion, dict)
            or completion_session.get("session_id") != lineage.get("session_id")
            or completion_session.get("work_id") != start.get("work_id")
            or completion.get("session_id") != completion_session.get("session_id")
            or completion.get("request_sha256")
            != _canonical_sha256(completion_session.get("request"))
            or any(
                _read_json(_session_path(project_root, item), {}).get("work_id")
                != start.get("work_id")
                for item in lineage["session_ids"]
            )
        ):
            raise ValueError("completion lineage invalid")
        signed_session_ids: list[str] = []
        current_session_id: object = lineage.get("session_id")
        expected_index = len(lineage["session_ids"]) - 1
        while isinstance(current_session_id, str):
            link_path = (
                _sessions_dir(project_root)
                / current_session_id
                / "work_class_lock.json"
            )
            try:
                link = json.loads(_regular_bytes(link_path).decode("utf-8"))
                import omc_plan_candidate_universe as candidate_universe

                candidate_universe._validate_work_class_lock_receipt_envelope(
                    link, expected_status="frozen"
                )
                candidate_universe._verify_document(
                    link,
                    digest_field="receipt_sha256",
                    trusted_public_keys={trusted_public_key},
                    expected_digest=str(link.get("receipt_sha256")),
                    expected_signer="independent-work-class-lock-v1",
                    label="completion lineage lock",
                )
            except (OSError, TypeError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
                raise ValueError("completion lineage invalid") from error
            if (
                not isinstance(link, dict)
                or link.get("schema_version") != 2
                or link.get("session_id") != current_session_id
                or link.get("work_id") != start.get("work_id")
                or link.get("root_session_id") != start.get("session_id")
                or link.get("lineage_index") != expected_index
            ):
                raise ValueError("completion lineage invalid")
            signed_session_ids.append(current_session_id)
            current_session_id = link.get("previous_session_id")
            expected_index -= 1
        signed_session_ids.reverse()
        if expected_index != -1 or signed_session_ids != lineage["session_ids"]:
            raise ValueError("completion lineage invalid")
        candidates.append(
            (completion, completion_bytes, lineage, lineage_bytes, completion_session)
        )
    if len(candidates) != 1:
        raise ValueError("completion lineage invalid")
    return candidates[0]


def finish_capture(
    project_root: Path,
    *,
    outcome: str,
    correction_file: Path | None = None,
    signer_private_key: Ed25519PrivateKey | None = None,
    trusted_public_key: str | None = None,
) -> dict[str, object]:
    project_root = project_root.resolve()
    private_key, public_key = _capture_keys(
        project_root,
        signer_private_key=signer_private_key,
        trusted_public_key=trusted_public_key,
    )
    if outcome not in {"accepted", "correction_required", "abandoned"}:
        raise ValueError("capture outcome invalid")
    if (outcome == "correction_required") != (correction_file is not None):
        raise ValueError("correction evidence required")
    correction = None
    if correction_file is not None:
        data = _regular_bytes(correction_file)
        if not data.strip():
            raise ValueError("correction evidence required")
        correction = {"present": True, "byte_length": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    session = _capture_session(project_root, prefer_existing=True)
    capture_dir = _capture_dir(project_root, str(session["session_id"]))
    terminal_path = capture_dir / "terminal.json"
    if terminal_path.exists():
        raise ValueError("capture already finalized")
    start = _verify_capture(
        json.loads(_regular_bytes(capture_dir / "start.json").decode("utf-8")), public_key
    )
    _validate_capture_context(project_root, session, start, public_key)
    result = _verify_capture(
        json.loads(_regular_bytes(capture_dir / "verification.json").decode("utf-8")), public_key
    )
    _validate_verification_artifacts(capture_dir, result)
    completion, completion_bytes, lineage, lineage_bytes, completion_session = (
        _completion_bundle(project_root, start, public_key)
    )
    baseline = completion.get("baseline_commit") if isinstance(completion, dict) else None
    followup = completion.get("followup_commit") if isinstance(completion, dict) else None
    changed_paths = completion.get("changed_paths") if isinstance(completion, dict) else None
    actual = subprocess.run(
        ["git", "-C", str(project_root), "diff", "--name-only", "-z", str(baseline), str(followup), "--"],
        check=False,
        capture_output=True,
    )
    actual_paths = sorted(part.decode() for part in actual.stdout.split(b"\0") if part)
    current_head = subprocess.run(
        ["git", "-C", str(project_root), "rev-parse", "HEAD^{commit}"],
        check=False,
        capture_output=True,
        text=True,
    )
    followup_parent = subprocess.run(
        ["git", "-C", str(project_root), "rev-parse", f"{followup}^"],
        check=False,
        capture_output=True,
        text=True,
    )
    followup_tree = subprocess.run(
        ["git", "-C", str(project_root), "rev-parse", f"{followup}^{{tree}}"],
        check=False,
        capture_output=True,
        text=True,
    )
    binding_valid = (
        isinstance(completion, dict)
        and completion.get("session_id") == completion_session.get("session_id")
        and completion.get("request_sha256")
        == _canonical_sha256(completion_session.get("request"))
        and baseline == start["baseline_commit"]
        and isinstance(followup, str)
        and current_head.returncode == 0
        and current_head.stdout.strip() == followup
        and followup_parent.returncode == 0
        and followup_parent.stdout.strip() == baseline
        and followup_tree.returncode == 0
        and followup_tree.stdout.strip() == result.get("verified_tree")
        and actual.returncode == 0
        and isinstance(changed_paths, list)
        and sorted(changed_paths) == actual_paths
        and bool(actual_paths)
        and result.get("start_capture_sha256") == start["capture_sha256"]
    )
    if not binding_valid:
        raise ValueError("completion binding invalid")
    validity = "VALID" if result["verification_passed"] is True else "INVALID"
    receipt = _seal_capture(
        {
            "schema_version": 1,
            "status": "COMPLETE",
            "capture_validity": validity,
            "claim": "CAPTURE_REHEARSAL",
            "session_id": start["session_id"],
            "work_id": start["work_id"],
            "start_capture_sha256": start["capture_sha256"],
            "verification_capture_sha256": result["capture_sha256"],
            "completion_sha256": hashlib.sha256(completion_bytes).hexdigest(),
            "completion_session_id": completion_session["session_id"],
            "completion_request_sha256": completion["request_sha256"],
            "completion_lineage_sha256": hashlib.sha256(lineage_bytes).hexdigest(),
            "root_session_id": lineage["root_session_id"],
            "session_ids": lineage["session_ids"],
            "rework_count": lineage["rework_count"],
            "baseline_commit": baseline,
            "followup_commit": followup,
            "changed_paths": changed_paths,
            "verification_passed": result["verification_passed"],
            "user_outcome": outcome,
            "correction_evidence": correction,
            "captured_at": _iso_now(),
            "capture_sha256": "",
            "signoff": {},
        },
        private_key=private_key,
    )
    _exclusive_bytes(
        terminal_path,
        json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True).encode() + b"\n",
    )
    return receipt


def _validate_capture_verification_binding(start: dict, verification: dict) -> None:
    if (
        start.get("status") != "READY"
        or verification.get("status") != "VERIFIED"
        or verification.get("session_id") != start.get("session_id")
        or verification.get("work_id") != start.get("work_id")
        or verification.get("start_capture_sha256") != start.get("capture_sha256")
    ):
        raise ValueError("capture receipt binding invalid")


def _commit_verification_lookup(
    root: Path, session_id: str, commit_tree: str, trusted_public_key: str | None,
) -> dict[str, object]:
    summary = {"tree_comparison": "UNKNOWN", "passed_for_commit": None}
    capture_dir = _capture_dir(root, session_id)
    try:
        verification = _status_read_json(capture_dir / "verification.json", root)
        if verification is None:
            return {**summary, "tree_comparison": "NO_EVIDENCE"}
        key = _capture_trusted_key(root, trusted_public_key)
        start = _verify_capture(_status_read_json(capture_dir / "start.json", root), key)
        verification = _verify_capture(verification, key)
        _validate_capture_verification_binding(start, verification)
        if start["session_id"] != session_id:
            raise ValueError("capture session mismatch")
        _validate_verification_artifacts(capture_dir, verification, read_root=root)
        verified_tree = verification.get("verified_tree")
        if not isinstance(verified_tree, str) or not re.fullmatch(r"[0-9a-f]{40}", verified_tree):
            raise ValueError("verification tree invalid")
        recorded_passed = verification.get("verification_passed")
        if type(recorded_passed) is not bool:
            raise ValueError("verification result invalid")
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return {**summary, "reason": "verification_record_unavailable_or_invalid"}

    matches = verified_tree == commit_tree
    unchanged = (verification.get("tree_unchanged") is True
                 and verification.get("observed_tree") == verified_tree)
    return {
        "tree_comparison": "MATCH" if matches else "MISMATCH",
        "commit_tree": commit_tree,
        "verified_tree": verified_tree,
        "recorded_passed": recorded_passed,
        "tree_unchanged": unchanged,
        "passed_for_commit": recorded_passed and unchanged if matches else None,
    }


def completion_lookup(
    root: Path, session_id: str, commit: str, *, trusted_public_key: str | None = None,
) -> dict[str, object]:
    """Compare one local receipt with an explicit commit, without writing state."""
    result = {"claim": "LOCAL_COMPLETION_RECORD", "session_id": session_id,
              "commit": commit, "status": "UNKNOWN",
              "verification": {"tree_comparison": "UNKNOWN", "passed_for_commit": None}}
    oid = r"(?:[0-9a-f]{40}|[0-9a-f]{64})"
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", session_id) or not re.fullmatch(oid, commit):
        return {**result, "reason": "invalid_session_or_commit"}
    if any(key in os.environ for key in (
        "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT",
    )):
        return {**result, "reason": "git_environment_override"}

    def git(*args: str) -> bytes:
        return subprocess.check_output(
            ["git", "--no-replace-objects", "--no-optional-locks", "-C", str(root), *args],
            stderr=subprocess.DEVNULL, timeout=5,
        )

    try:
        if git("rev-parse", "--show-toplevel") != os.fsencode(root) + b"\n":
            return {**result, "reason": "target_not_repository_root"}
        if git("rev-parse", "--verify", commit + "^{commit}").strip() != commit.encode("ascii"):
            return {**result, "reason": "commit_unresolved"}
        commit_tree = git("rev-parse", "--verify", commit + "^{tree}").strip().decode("ascii")
        result["verification"] = _commit_verification_lookup(
            root, session_id, commit_tree, trusted_public_key,
        )
        receipt = _status_read_json(_session_path(root, session_id).parent / "completion.json", root)
        if receipt is None:
            return {**result, "status": "NO_RECORD"}
        recorded = receipt.get("followup_commit")
        baseline = receipt.get("baseline_commit")
        paths = receipt.get("changed_paths")
        if (type(receipt.get("schema_version")) is not int
                or receipt["schema_version"] not in {1, 2}
                or receipt.get("session_id") != session_id
                or not isinstance(recorded, str) or not re.fullmatch(oid, recorded)
                or not isinstance(baseline, str) or not re.fullmatch(oid, baseline)
                or not isinstance(paths, list) or not paths
                or any(not isinstance(path, str) or not path for path in paths)):
            return {**result, "reason": "invalid_receipt"}
        parent = git("rev-parse", "--verify", recorded + "^1").strip().decode("ascii")
        changed = git("diff", "--no-ext-diff", "--no-textconv", "--name-only", "-z",
                      baseline, recorded, "--")
        if parent != baseline or sorted(os.fsdecode(p) for p in changed.split(b"\0") if p) != sorted(paths):
            return {**result, "reason": "receipt_git_binding_mismatch"}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {**result, "reason": "record_or_git_unavailable"}
    return {**result, "status": "MATCH" if commit == recorded else "MISMATCH",
            "recorded_commit": recorded}


def capture_status(
    project_root: Path,
    *,
    trusted_public_key: str | None = None,
) -> dict[str, object]:
    project_root = project_root.resolve()
    try:
        public_key = _capture_trusted_key(project_root, trusted_public_key)
        session = _capture_session(project_root, prefer_existing=True)
        capture_dir = _capture_dir(project_root, str(session["session_id"]))
        start_path = capture_dir / "start.json"
        if not start_path.exists():
            return {"status": "NOT_STARTED", "capture_validity": "INCOMPLETE", "session_id": session["session_id"], "work_id": session["work_id"], "verification_passed": None, "user_outcome": None, "reason": None, "claim": "CAPTURE_REHEARSAL"}
        start = _verify_capture(json.loads(_regular_bytes(start_path).decode("utf-8")), public_key)
        _validate_capture_context(project_root, session, start, public_key)
        terminal_path = capture_dir / "terminal.json"
        verification_path = capture_dir / "verification.json"
        current = start
        status = "READY"
        validity = "INCOMPLETE"
        verification_passed = None
        user_outcome = None
        if verification_path.exists():
            current = _verify_capture(json.loads(_regular_bytes(verification_path).decode("utf-8")), public_key)
            _validate_capture_verification_binding(start, current)
            _validate_verification_artifacts(capture_dir, current)
            if (
                not terminal_path.exists()
                and current.get("tree_unchanged") is True
                and _candidate_tree(project_root) != current.get("verified_tree")
            ):
                raise ValueError("verification tree changed")
            status = "VERIFIED"
            verification_passed = current["verification_passed"]
        if terminal_path.exists():
            verification = current
            current = _verify_capture(json.loads(_regular_bytes(terminal_path).decode("utf-8")), public_key)
            if (
                status != "VERIFIED"
                or current.get("session_id") != start.get("session_id")
                or current.get("work_id") != start.get("work_id")
                or current.get("start_capture_sha256") != start.get("capture_sha256")
                or current.get("verification_capture_sha256") != verification.get("capture_sha256")
            ):
                raise ValueError("capture receipt binding invalid")
            completion, completion_bytes, lineage, lineage_bytes, completion_session = (
                _completion_bundle(project_root, start)
            )
            expected_validity = (
                "VALID" if verification.get("verification_passed") is True else "INVALID"
            )
            if (
                current.get("completion_sha256")
                != hashlib.sha256(completion_bytes).hexdigest()
                or current.get("completion_lineage_sha256")
                != hashlib.sha256(lineage_bytes).hexdigest()
                or current.get("completion_session_id")
                != completion_session.get("session_id")
                or current.get("completion_request_sha256")
                != completion.get("request_sha256")
                or current.get("root_session_id") != lineage.get("root_session_id")
                or current.get("session_ids") != lineage.get("session_ids")
                or current.get("rework_count") != lineage.get("rework_count")
                or current.get("baseline_commit") != completion.get("baseline_commit")
                or current.get("followup_commit") != completion.get("followup_commit")
                or current.get("changed_paths") != completion.get("changed_paths")
                or current.get("verification_passed")
                != verification.get("verification_passed")
                or current.get("capture_validity") != expected_validity
            ):
                raise ValueError("capture receipt binding invalid")
            status = "COMPLETE"
            validity = current["capture_validity"]
            verification_passed = current["verification_passed"]
            user_outcome = current["user_outcome"]
        return {"status": status, "capture_validity": validity, "session_id": start["session_id"], "work_id": start["work_id"], "verification_passed": verification_passed, "user_outcome": user_outcome, "reason": None, "claim": "CAPTURE_REHEARSAL"}
    except (AttributeError, KeyError, OSError, TypeError, ValueError, json.JSONDecodeError, UnicodeDecodeError) as error:
        return {"status": "BLOCKED", "capture_validity": "INVALID", "session_id": None, "work_id": None, "verification_passed": None, "user_outcome": None, "reason": str(error), "claim": "CAPTURE_REHEARSAL"}


_COMPLETION_PRESERVING_DIRECTIVE_TITLES = {
    "omc-ship",
    "roadmap-sync-commit",
    "roadmap-and-commit",
}
_COMPLETION_PRESERVING_ANALYSIS_TITLES = {"omc-investigate"}
_COMPLETION_WORK_CLASSES = {
    "implementation",
    "synthetic",
    "document_only",
    "benchmark_maintenance",
}


def _resolve_work_class(
    work_class: str | None,
    role_ids: list[str],
) -> str | None:
    if "senior_coding" not in role_ids:
        if work_class is not None:
            raise ValueError("work class requires a senior_coding session")
        return None
    resolved = work_class or "implementation"
    if resolved not in _COMPLETION_WORK_CLASSES:
        raise ValueError("work class is invalid")
    return resolved


def _sync_pending_completion(project_root: Path, session: dict[str, object]) -> None:
    role_ids = session.get("role_ids")
    if not isinstance(role_ids, list):
        return
    # record_session validates explicit preservation against the pending work.
    # A non-lineage session must neither replace nor delete that original receipt.
    if session.get("completion_action") in {"preserve", "preserve-if-present"}:
        return
    if "senior_coding" in role_ids:
        completion_action = session.get("completion_action", "start")
        if completion_action == "start":
            from omc_pipeline_guard import begin_work
            begin_work(project_root, session)
        git = session.get("git")
        request = session.get("request")
        work_class = session.get("work_class")
        created_at = session.get("created_at")
        if (
            isinstance(git, dict)
            and isinstance(git.get("head"), str)
            and isinstance(request, str)
            and work_class in _COMPLETION_WORK_CLASSES
            and isinstance(created_at, str)
        ):
            pending_path = _pending_completion_path(project_root)
            existing = _read_json(pending_path, {})
            if completion_action == "continue":
                if (
                    not _pending_completion_matches_session(
                        project_root,
                        existing,
                        current_head=git["head"],
                    )
                    or existing.get("work_id") != session.get("work_id")
                ):
                    raise ValueError("completion continuation does not match pending work")
                root_session_id = existing["root_session_id"]
                session_ids = [*existing["session_ids"], session["session_id"]]
            else:
                root_session_id = session["session_id"]
                session_ids = [session["session_id"]]
            _write_json(
                pending_path,
                {
                    "schema_version": 3,
                    "session_id": session["session_id"],
                    "baseline_head": git["head"],
                    "request_sha256": _canonical_sha256(request),
                    "work_class": work_class,
                    "work_class_locked_at": created_at,
                    "work_id": session["work_id"],
                    "root_session_id": root_session_id,
                    "session_ids": session_ids,
                    "rework_count": len(session_ids) - 1,
                },
            )
        else:
            _pending_completion_path(project_root).unlink(missing_ok=True)
        return
    preserves_task_completion = (
        "code_review" in role_ids
        or (
            "analysis" in role_ids
            and session.get("title") in _COMPLETION_PRESERVING_ANALYSIS_TITLES
        )
        or (
            "directive" in role_ids
            and session.get("title") in _COMPLETION_PRESERVING_DIRECTIVE_TITLES
        )
    )
    if not preserves_task_completion:
        _pending_completion_path(project_root).unlink(missing_ok=True)


def _pending_completion_matches_session(
    project_root: Path,
    pending: dict[str, object],
    *,
    current_head: object,
) -> bool:
    schema = pending.get("schema_version")
    v1_fields = {"schema_version", "session_id", "baseline_head", "request_sha256"}
    v2_fields = v1_fields | {"work_class", "work_class_locked_at"}
    v3_fields = v2_fields | {
        "work_id", "root_session_id", "session_ids", "rework_count",
    }
    expected_fields = {1: v1_fields, 2: v2_fields, 3: v3_fields}.get(schema)
    if expected_fields is None or set(pending) != expected_fields:
        return False
    session_id = pending.get("session_id")
    if not isinstance(session_id, str) or pending.get("baseline_head") != current_head:
        return False
    session = _read_json(_session_path(project_root, session_id), {})
    confirmation = session.get("confirmation")
    role_ids = session.get("role_ids")
    request = session.get("request")
    git = session.get("git")
    if (
        session.get("session_id") != session_id
        or not isinstance(confirmation, dict)
        or confirmation.get("status") != "confirmed"
        or not isinstance(role_ids, list)
        or "senior_coding" not in role_ids
        or not isinstance(request, str)
        or not request.strip()
        or not isinstance(git, dict)
        or git.get("head") != current_head
        or _canonical_sha256(request) != pending.get("request_sha256")
    ):
        return False
    if schema == 1:
        return True
    if not (
        session.get("work_class") in _COMPLETION_WORK_CLASSES
        and session.get("work_class") == pending.get("work_class")
        and session.get("created_at") == pending.get("work_class_locked_at")
    ):
        return False
    if schema == 2:
        return True

    work_id = pending.get("work_id")
    root_session_id = pending.get("root_session_id")
    session_ids = pending.get("session_ids")
    rework_count = pending.get("rework_count")
    if (
        not isinstance(work_id, str)
        or not work_id
        or session.get("work_id") != work_id
        or not isinstance(root_session_id, str)
        or not root_session_id
        or not isinstance(session_ids, list)
        or not session_ids
        or any(not isinstance(item, str) or not item for item in session_ids)
        or len(session_ids) != len(set(session_ids))
        or session_ids[0] != root_session_id
        or session_ids[-1] != session_id
        or isinstance(rework_count, bool)
        or not isinstance(rework_count, int)
        or rework_count != len(session_ids) - 1
    ):
        return False
    return all(
        (lineage_session := _read_json(_session_path(project_root, item), {})).get(
            "session_id"
        ) == item
        and lineage_session.get("work_id") == work_id
        for item in session_ids
    )


def _record_skill_effectiveness_candidate(
    project_root: Path, session: dict[str, object]
) -> str | dict[str, object] | None:
    """Best-effort local observation; never copies the session request into the cohort."""
    skill_id = session.get("title")
    work_id = session.get("work_id")
    if skill_id not in {"omc-plan", "omc-task", "omc-review"} or not isinstance(work_id, str):
        return None
    v2_enabled = False
    v3_enabled = False
    v3_activation_id: str | None = None
    cohort: object | None = None
    try:
        import omc_skill_effectiveness_cohort as cohort_module
        from omc_version import _looks_like_source_kit, capture_source_identity

        cohort = cohort_module

        v2_config = cohort_module.v2_config_path(project_root)
        v2_enabled = v2_config.exists() or v2_config.is_symlink()
        import omc_skill_effectiveness_cohort_v3 as v3_module
        v3_config = v3_module.config_path(project_root)
        v3_enabled = (v3_config.exists() or v3_config.is_symlink()
                      or (project_root / ".omc" / v3_module.TRANSITION_NAME).exists()
                      or (project_root / ".omc" / v3_module.TRANSITION_NAME).is_symlink())
        if v3_enabled:
            # Select v3 before validating its operational binding; a failure must
            # not append to the preserved historical v2 ledger.
            try:
                selected_v3 = not v2_enabled or v3_module.prefers_v3(project_root)
            except v3_module.V3Error:
                v2_enabled = False
                raise
            if selected_v3:
                v2_enabled = False
                v3_settings = v3_module._config(project_root)
                if not v3_settings["enabled"]:
                    return None
                v3_activation_id = v3_settings["activation_id"]
                try:
                    v3_module.record_candidate(project_root, session_id=str(session["session_id"]))
                except v3_module.V3Error as error:
                    if str(error) == "candidate_out_of_scope":
                        return None
                    if str(error) != "candidate_duplicate":
                        raise
                return {"status": "recorded", "activation_id": v3_activation_id}
            v3_enabled = False
        if not v2_enabled and not cohort_module.config_path(project_root).exists():
            return None
        routing = session.get("routing")
        profile = routing.get("policy_profile") if isinstance(routing, dict) else None
        try:
            source_kit = Path(__file__).resolve().parents[1]
            if not _looks_like_source_kit(source_kit):
                raise ValueError("source_kit_unavailable")
            source = capture_source_identity(source_kit)
            source_identity = {"version": source.version, "sha256": source.sha256}
        except Exception:
            receipt_path = project_root / ".omc" / "install-receipt.json"
            if receipt_path.is_symlink() or not receipt_path.is_file():
                raise ValueError("installed_source_identity_invalid")
            receipt = _read_json(receipt_path, {})
            version = receipt.get("omc_version")
            digest = receipt.get("source_sha256")
            if (
                not isinstance(version, str)
                or not version
                or not isinstance(digest, str)
                or re.fullmatch(r"[0-9a-f]{64}", digest) is None
            ):
                raise ValueError("installed_source_identity_invalid")
            source_identity = {"version": version, "sha256": digest}
        record = cohort_module.record_v2_candidate if v2_enabled else cohort_module.record_candidate
        record(
            project_root, work_id=work_id, skill_id=skill_id,
            policy_profile=profile if profile in {"lite", "full"} else "unknown",
            source_identity=source_identity,
        )
        return "recorded" if v2_enabled else None
    except Exception as error:
        # Cohort capture is observational only. Product work remains usable and a
        # later cohort report never upgrades absent evidence into a success.
        if v2_enabled and isinstance(error, getattr(cohort, "SkillCohortError", ())):
            return "integrity_invalid"
        if v3_enabled:
            reason = str(error) if isinstance(error, v3_module.V3Error) else "capture_failed"
            return {"status": "integrity_invalid", "reason_code": reason,
                    "activation_id": v3_activation_id}
        return "missing" if v2_enabled else None


def _persist_cohort_capture_status_best_effort(
    project_root: Path, session: dict[str, object], status: str | dict[str, object],
) -> dict[str, object]:
    if isinstance(status, str) and status in {"recorded", "missing", "integrity_invalid"}:
        return _persist_v2_capture_status_best_effort(project_root, session, status)
    if not isinstance(status, dict):
        return session
    try:
        with _omc_lock(project_root):
            return _update_session_entry(
                project_root, session_id=str(session["session_id"]),
                mutate=lambda stored: stored.update({"cohort_capture_v3": status}),
            )
    except Exception:
        return session


def _persist_v2_capture_status(
    project_root: Path, session: dict[str, object], status: str,
) -> dict[str, object]:
    if status not in {"recorded", "missing", "integrity_invalid"}:
        raise ValueError("invalid v2 cohort capture status")
    session_id = session.get("session_id")
    if not isinstance(session_id, str):
        raise ValueError("v2 cohort session id missing")
    with _omc_lock(project_root):
        return _update_session_entry(
            project_root,
            session_id=session_id,
            mutate=lambda stored: stored.update({"cohort_capture_v2": {"status": status}}),
        )


def _persist_v2_capture_status_best_effort(
    project_root: Path, session: dict[str, object], status: str,
) -> dict[str, object]:
    try:
        return _persist_v2_capture_status(project_root, session, status)
    except Exception:
        # Capture status is observational; a status-write failure must not make
        # the user's session command fail. The ledger remains the evidence source.
        return session


def _git_scope_snapshot(
    project_root: Path, *, git_env: dict[str, str] | None = None,
    status_options: tuple[str, ...] = (),
) -> dict[str, list[str]] | None:
    try:
        proc = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-C", str(project_root),
             "status", "--porcelain=v1", "-z", *status_options],
            check=False,
            capture_output=True,
            timeout=5,
            env={**(os.environ if git_env is None else git_env), "GIT_OPTIONAL_LOCKS": "0"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None

    staged: list[str] = []
    unstaged: list[str] = []
    omc_artifacts: list[str] = []
    untracked: list[str] = []
    unmerged: list[str] = []

    records = iter(proc.stdout.split(b'\0'))
    for raw_line in records:
        if not raw_line:
            continue
        status_code = raw_line[:2].decode('ascii', errors='replace')
        path = os.fsdecode(raw_line[3:])
        if 'R' in status_code or 'C' in status_code:
            next(records, None)  # porcelain -z emits the source path next
        if not path:
            continue
        if path.startswith(".omc/"):
            omc_artifacts.append(path)
        if status_code == "??":
            untracked.append(path)
            continue
        if status_code in {"DD", "AU", "UD", "UA", "DU", "AA", "UU"}:
            unmerged.append(path)
        if status_code[0] != " ":
            staged.append(path)
        if len(status_code) > 1 and status_code[1] != " ":
            unstaged.append(path)

    return {
        "staged": sorted(dict.fromkeys(staged)),
        "unstaged": sorted(dict.fromkeys(unstaged)),
        "omc_artifacts": sorted(dict.fromkeys(omc_artifacts)),
        "untracked": sorted(dict.fromkeys(untracked)),
        "unmerged": sorted(dict.fromkeys(unmerged)),
    }


def _is_local_commit_runtime_artifact(path: str) -> bool:
    return omc_review_snapshot.is_runtime_artifact(path)


def _decode_null_delimited_paths(payload: bytes) -> list[str]:
    return [
        path.decode("utf-8", errors="surrogateescape")
        for path in payload.split(b"\0")
        if path
    ]


def _local_commit_scope_snapshot(project_root: Path) -> dict[str, object]:
    """Capture the local commit candidate independent of staged placement."""
    tracked = subprocess.run(
        ["git", "-C", str(project_root), "diff", "--name-only", "-z", "HEAD"],
        check=False,
        capture_output=True,
    )
    untracked_result = subprocess.run(
        ["git", "-C", str(project_root), "ls-files", "--others", "--exclude-standard", "-z"],
        check=False,
        capture_output=True,
    )
    if tracked.returncode != 0 or untracked_result.returncode != 0:
        raise ValueError("target is not a git repository")

    tracked_paths = [
        path
        for path in _decode_null_delimited_paths(tracked.stdout)
        if not _is_local_commit_runtime_artifact(path)
    ]
    untracked_paths = [
        path
        for path in _decode_null_delimited_paths(untracked_result.stdout)
        if not _is_local_commit_runtime_artifact(path)
    ]
    paths = sorted(set(tracked_paths + untracked_paths))
    untracked: list[dict[str, str]] = []
    for path in untracked_paths:
        candidate = project_root / path
        digest = "missing"
        if candidate.is_file():
            digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
        untracked.append({"path": path, "sha256": digest})

    diff_bytes = b""
    if tracked_paths:
        diff = subprocess.run(
            ["git", "-C", str(project_root), "diff", "HEAD", "--binary", "--", *sorted(set(tracked_paths))],
            check=False,
            capture_output=True,
        )
        if diff.returncode != 0:
            raise ValueError("failed to read local commit scope")
        diff_bytes = diff.stdout
    payload = {
        "paths": paths,
        "entries": {
            path: _working_tree_commit_entry(project_root, path) for path in paths
        },
        "tracked_diff_sha256": hashlib.sha256(diff_bytes).hexdigest(),
        "untracked": sorted(untracked, key=lambda item: item["path"]),
    }
    return payload


def _git_blob_oid(project_root: Path, *, path: str, content: bytes) -> str:
    result = subprocess.run(
        ["git", "-C", str(project_root), "hash-object", f"--path={path}", "--stdin"],
        check=False,
        input=content,
        capture_output=True,
        text=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        raise ValueError(f"cannot hash local commit content: {path}")
    return result.stdout.decode("ascii").strip()


def _tracked_index_mode(project_root: Path, path: str) -> str | None:
    result = subprocess.run(
        ["git", "-C", str(project_root), "ls-files", "-s", "-z", "--", path],
        check=False,
        capture_output=True,
    )
    if result.returncode != 0 or not result.stdout:
        return None
    metadata = result.stdout.split(b"\t", 1)[0].split()
    return metadata[0].decode("ascii") if metadata else None


def _working_tree_commit_entry(project_root: Path, path: str) -> dict[str, str]:
    candidate = project_root / path
    if candidate.is_symlink():
        content = str(candidate.readlink()).encode("utf-8", errors="surrogateescape")
        return {
            "mode": "120000",
            "type": "blob",
            "oid": _git_blob_oid(project_root, path=path, content=content),
        }
    if not candidate.exists():
        return {"mode": "missing", "type": "missing", "oid": "missing"}
    if candidate.is_dir():
        result = subprocess.run(
            ["git", "-C", str(candidate), "rev-parse", "--verify", "HEAD^{commit}"],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0 or not result.stdout.strip():
            raise ValueError(f"unsupported local commit path: {path}")
        return {"mode": "160000", "type": "commit", "oid": result.stdout.strip()}
    if not candidate.is_file():
        raise ValueError(f"unsupported local commit path: {path}")

    indexed_mode = _tracked_index_mode(project_root, path)
    filemode = subprocess.run(
        ["git", "-C", str(project_root), "config", "--bool", "core.filemode"],
        check=False,
        capture_output=True,
        text=True,
    )
    honors_filemode = filemode.returncode != 0 or filemode.stdout.strip() != "false"
    if indexed_mode and not honors_filemode:
        mode = indexed_mode
    else:
        mode = "100755" if candidate.stat().st_mode & 0o111 else "100644"
    return {
        "mode": mode,
        "type": "blob",
        "oid": _git_blob_oid(project_root, path=path, content=candidate.read_bytes()),
    }


def _commit_tree_entry(project_root: Path, *, head: str, path: str) -> dict[str, str]:
    result = subprocess.run(
        ["git", "-C", str(project_root), "ls-tree", "-z", head, "--", path],
        check=False,
        capture_output=True,
    )
    if result.returncode != 0:
        raise ValueError(f"cannot read committed content: {path}")
    if not result.stdout:
        return {"mode": "missing", "type": "missing", "oid": "missing"}
    metadata = result.stdout.split(b"\t", 1)[0].split()
    if len(metadata) != 3:
        raise ValueError(f"invalid committed content metadata: {path}")
    return {
        "mode": metadata[0].decode("ascii"),
        "type": metadata[1].decode("ascii"),
        "oid": metadata[2].decode("ascii"),
    }


def _local_commit_scope_fingerprint(project_root: Path) -> str:
    payload = _local_commit_scope_snapshot(project_root)
    canonical = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _git_commit(project_root: Path) -> str:
    result = subprocess.run(
        ["git", "-C", str(project_root), "rev-parse", "--verify", "HEAD^{commit}"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0 or not result.stdout.strip():
        raise ValueError("git HEAD cannot be resolved")
    return result.stdout.strip()


def _committed_paths(project_root: Path, *, base_head: str, head: str) -> list[str]:
    result = subprocess.run(
        ["git", "-C", str(project_root), "diff", "--name-only", "-z", base_head, head],
        check=False,
        capture_output=True,
    )
    if result.returncode != 0:
        raise ValueError("committed local scope cannot be resolved")
    return sorted(
        path
        for path in _decode_null_delimited_paths(result.stdout)
        if not _is_local_commit_runtime_artifact(path)
    )


def _normalize_decision_response(value: str) -> str:
    return re.sub(r"\s+", "", value).casefold()


def _decision_history(latest: dict[str, object]) -> list[dict[str, object]]:
    history = latest.get("decision_history")
    return [dict(item) for item in history if isinstance(item, dict)] if isinstance(history, list) else []


def open_pending_decision(
    project_root: Path,
    *,
    decision_id: str,
    action: str,
    options: list[dict[str, object]],
    ttl_seconds: int = 1800,
) -> dict[str, object]:
    """Open a single-session acknowledgement for a supported local action."""
    supported_binding_actions = {
        "closure_accept",
        "mission_accept",
        "task_review_pilot_start",
    }
    if action not in {"local_commit", *supported_binding_actions}:
        raise ValueError("unsupported pending decision action")
    if not decision_id.strip():
        raise ValueError("decision_id is required")
    if not 1 <= ttl_seconds <= 3600:
        raise ValueError("ttl_seconds must be between 1 and 3600")
    if not options:
        raise ValueError("at least one decision option is required")

    normalized_options: list[dict[str, object]] = []
    seen_aliases: set[str] = set()
    for raw in options:
        if not isinstance(raw, dict):
            raise ValueError("each option must be a JSON object")
        option_id = str(raw.get("id", "")).strip()
        aliases = raw.get("aliases")
        if not option_id or not isinstance(aliases, list) or not aliases:
            raise ValueError("each option requires id and aliases")
        normalized_aliases = []
        for alias in aliases:
            normalized = _normalize_decision_response(str(alias))
            if not normalized or normalized in seen_aliases:
                raise ValueError("decision aliases must be non-empty and unique")
            seen_aliases.add(normalized)
            normalized_aliases.append(str(alias))
        raw_paths = raw.get("paths")
        if raw_paths is None:
            normalized_paths = None
        elif not isinstance(raw_paths, list) or not raw_paths:
            raise ValueError("option paths must be a non-empty JSON array")
        else:
            normalized_paths = sorted(
                {
                    str(path)
                    for path in raw_paths
                    if isinstance(path, str) and str(path)
                }
            )
            if len(normalized_paths) != len(raw_paths):
                raise ValueError("option paths must be non-empty unique strings")
        normalized_options.append(
            {
                "id": option_id,
                "aliases": normalized_aliases,
                "value": raw.get("value"),
                "paths": normalized_paths,
            }
        )
    if action in supported_binding_actions and len(normalized_options) != 1:
        raise ValueError(f"{action} requires exactly one option")
    if action in supported_binding_actions and (
        normalized_options[0]["paths"] is not None
        or not isinstance(normalized_options[0]["value"], dict)
    ):
        raise ValueError(f"{action} requires one binding object without paths")
    if action == "local_commit" and len(normalized_options) > 1 and any(
        option["paths"] is None for option in normalized_options
    ):
        raise ValueError("each option requires paths when multiple options are present")

    with _omc_lock(project_root):
        _ensure_tree(project_root)
        latest = _read_json(_latest_path(project_root), {})
        session_id = str(latest.get("latest_confirmed_session_id") or "")
        latest_confirmation = latest.get("latest_confirmation")
        if (
            not session_id
            or latest.get("latest_session_id") != session_id
            or not isinstance(latest_confirmation, dict)
            or latest_confirmation.get("status") != "confirmed"
        ):
            raise ValueError("a current confirmed session is required")
        now = _now()
        if action == "local_commit":
            scope = _local_commit_scope_snapshot(project_root)
            available_paths = set(scope["paths"])
            for option in normalized_options:
                option_paths = option["paths"]
                if option_paths is None:
                    option_paths = list(scope["paths"])
                    option["paths"] = option_paths
                if not set(option_paths).issubset(available_paths):
                    raise ValueError("option paths must belong to the current local commit scope")
        elif action == "closure_accept":
            binding = normalized_options[0]["value"]
            expected_keys = {
                "session_id",
                "task_id",
                "request_digest",
                "contract_sha256",
                "scope_sha256",
                "verification_receipt_sha256",
                "accepted_residual_issue_ids",
                "accepted_residual_issues_sha256",
            }
            if set(binding) != expected_keys or binding["session_id"] != session_id:
                raise ValueError("closure_accept binding is invalid")
            scope = {"paths": [], "entries": {}}
        elif action == "mission_accept":
            binding = normalized_options[0]["value"]
            expected_keys = {
                "session_id",
                "request_sha256",
                "base_commit",
                "mission_packet_sha256",
            }
            if set(binding) != expected_keys or binding["session_id"] != session_id:
                raise ValueError("mission_accept binding is invalid")
            digest_values = (
                binding["request_sha256"],
                binding["mission_packet_sha256"],
            )
            if any(
                not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
                for value in digest_values
            ) or not isinstance(binding["base_commit"], str) or not re.fullmatch(
                r"[0-9a-f]{40}", binding["base_commit"]
            ):
                raise ValueError("mission_accept binding is invalid")
            scope = {"paths": [], "entries": {}}
        else:
            binding = normalized_options[0]["value"]
            expected_keys = {
                "session_id",
                "roster_sha256",
                "pilot_contract_sha256",
                "source_commit",
            }
            if set(binding) != expected_keys or binding["session_id"] != session_id:
                raise ValueError("task_review_pilot_start binding is invalid")
            digest_values = (
                binding["roster_sha256"],
                binding["pilot_contract_sha256"],
            )
            if any(
                not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
                for value in digest_values
            ) or not isinstance(binding["source_commit"], str) or not re.fullmatch(
                r"[0-9a-f]{40}", binding["source_commit"]
            ):
                raise ValueError("task_review_pilot_start binding is invalid")
            scope = {"paths": [], "entries": {}}
        history = _decision_history(latest)
        current = latest.get("pending_decision")
        if isinstance(current, dict) and current.get("status") in {"pending", "acknowledged"}:
            superseded = dict(current)
            superseded["status"] = "superseded"
            superseded["superseded_at"] = now.isoformat(timespec="seconds")
            history.append(superseded)
        decision = {
            "schema_version": 1,
            "decision_id": decision_id.strip(),
            "session_id": session_id,
            "action": action,
            "options": normalized_options,
            "options_hash": hashlib.sha256(
                json.dumps(normalized_options, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest(),
            "base_head": _git_commit(project_root) if action == "local_commit" else None,
            "scope_paths": scope["paths"],
            "scope_entries": scope["entries"],
            "scope_fingerprint": hashlib.sha256(
                json.dumps(scope, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest(),
            "status": "pending",
            "selected_option": None,
            "created_at": now.isoformat(timespec="seconds"),
            "expires_at": (now + timedelta(seconds=ttl_seconds)).isoformat(timespec="seconds"),
            "acknowledged_at": None,
            "consumed_at": None,
            "authorization": False,
        }
        latest["pending_decision"] = decision
        latest["decision_history"] = history[-20:]
        latest["updated_at"] = _iso_now()
        _write_json(_latest_path(project_root), latest)
        return decision


def resolve_pending_decision(project_root: Path, *, response: str) -> dict[str, object]:
    with _omc_lock(project_root):
        _ensure_tree(project_root)
        latest = _read_json(_latest_path(project_root), {})
        decision = latest.get("pending_decision")
        if not isinstance(decision, dict):
            return {"resolved": False, "reason": "no_pending_decision"}
        if decision.get("action") not in {
            "local_commit",
            "closure_accept",
            "mission_accept",
            "task_review_pilot_start",
        }:
            return {"resolved": False, "reason": "unsupported_action"}
        if decision.get("status") != "pending":
            return {"resolved": False, "reason": "decision_not_pending"}
        if decision.get("session_id") != latest.get("latest_confirmed_session_id"):
            decision["status"] = "superseded"
            _write_json(_latest_path(project_root), latest)
            return {"resolved": False, "reason": "session_changed"}
        try:
            expires_at = datetime.fromisoformat(str(decision.get("expires_at")))
        except ValueError:
            expires_at = _now() - timedelta(seconds=1)
        if expires_at <= _now():
            decision["status"] = "expired"
            _write_json(_latest_path(project_root), latest)
            return {"resolved": False, "reason": "expired"}
        if (
            decision.get("action") == "local_commit"
            and decision.get("scope_fingerprint") != _local_commit_scope_fingerprint(project_root)
        ):
            return {"resolved": False, "reason": "scope_changed"}

        normalized = _normalize_decision_response(response)
        matches = []
        for option in decision.get("options", []):
            if not isinstance(option, dict):
                continue
            aliases = {_normalize_decision_response(str(alias)) for alias in option.get("aliases", [])}
            if normalized in aliases:
                matches.append(option)
        if len(matches) != 1:
            return {"resolved": False, "reason": "response_not_unique"}

        selected = matches[0]
        selected_paths = selected.get("paths")
        scope_entries = decision.get("scope_entries")
        if decision.get("action") == "local_commit" and (
            not isinstance(selected_paths, list) or not isinstance(scope_entries, dict)
        ):
            return {"resolved": False, "reason": "invalid_option_scope"}
        decision["status"] = "acknowledged"
        decision["selected_option"] = selected.get("id")
        decision["selected_value"] = selected.get("value")
        if decision.get("action") == "local_commit":
            decision["selected_scope_paths"] = list(selected_paths)
            decision["selected_scope_entries"] = {
                path: scope_entries[path]
                for path in selected_paths
                if isinstance(path, str) and path in scope_entries
            }
        decision["acknowledged_at"] = _iso_now()
        latest["updated_at"] = _iso_now()
        _write_json(_latest_path(project_root), latest)
        return {
            "resolved": True,
            "reason": "acknowledged",
            "decision_id": decision.get("decision_id"),
            "action": decision.get("action"),
            "selected_option": selected.get("id"),
            "selected_value": selected.get("value"),
        }


def authorize_pending_local_commit(project_root: Path) -> dict[str, object]:
    """Validate the staged commit against the acknowledged decision snapshot."""
    with _omc_lock(project_root):
        _ensure_tree(project_root)
        latest = _read_json(_latest_path(project_root), {})
        decision = latest.get("pending_decision")
        if not isinstance(decision, dict):
            return {"authorized": False, "reason": "no_pending_decision"}

        reason = "authorized"
        if decision.get("action") != "local_commit":
            reason = "unsupported_action"
        elif decision.get("status") != "acknowledged":
            reason = "decision_not_acknowledged"
        elif (
            decision.get("session_id") != latest.get("latest_session_id")
            or decision.get("session_id") != latest.get("latest_confirmed_session_id")
        ):
            reason = "session_changed"
        else:
            try:
                expires_at = datetime.fromisoformat(str(decision.get("expires_at")))
            except (TypeError, ValueError):
                expires_at = _now() - timedelta(seconds=1)
            if expires_at <= _now():
                reason = "expired"

        selected_paths = {
            str(path)
            for path in decision.get("selected_scope_paths", [])
            if isinstance(path, str)
        }
        selected_entries = decision.get("selected_scope_entries")
        if reason == "authorized" and (
            not selected_paths or not isinstance(selected_entries, dict)
        ):
            reason = "invalid_option_scope"

        staged_paths: list[str] = []
        staged_tree = ""
        if reason == "authorized":
            staged_result = subprocess.run(
                [
                    "git",
                    "-C",
                    str(project_root),
                    "diff",
                    "--cached",
                    "--name-only",
                    "-z",
                    "HEAD",
                ],
                check=False,
                capture_output=True,
            )
            tree_result = subprocess.run(
                ["git", "-C", str(project_root), "write-tree"],
                check=False,
                capture_output=True,
                text=True,
            )
            if staged_result.returncode != 0 or tree_result.returncode != 0:
                reason = "staged_scope_unavailable"
            else:
                staged_paths = sorted(
                    path
                    for path in _decode_null_delimited_paths(staged_result.stdout)
                    if not _is_local_commit_runtime_artifact(path)
                )
                staged_tree = tree_result.stdout.strip()
                if not staged_paths or set(staged_paths) != selected_paths:
                    reason = "staged_scope_changed"

        if reason == "authorized" and any(
            selected_entries.get(path)
            != _commit_tree_entry(project_root, head=staged_tree, path=path)
            for path in staged_paths
        ):
            reason = "staged_content_changed"

        checked_at = _iso_now()
        if reason == "authorized":
            decision["authorization"] = {
                "action": "local_commit",
                "checked_at": checked_at,
                "decision_id": decision.get("decision_id"),
                "staged_paths": staged_paths,
                "staged_tree": staged_tree,
            }
        else:
            decision["authorization"] = False
            decision["last_authorization_failure"] = {
                "checked_at": checked_at,
                "reason": reason,
            }
        latest["updated_at"] = checked_at
        _write_json(_latest_path(project_root), latest)
        return {
            "authorized": reason == "authorized",
            "reason": reason,
            "decision_id": decision.get("decision_id"),
            "action": decision.get("action"),
        }


def consume_pending_decision(
    project_root: Path,
    *,
    decision_id: str,
    receipt_output: Path | None = None,
) -> dict[str, object]:
    with _omc_lock(project_root):
        _ensure_tree(project_root)
        latest = _read_json(_latest_path(project_root), {})
        decision = latest.get("pending_decision")
        if not isinstance(decision, dict) or decision.get("decision_id") != decision_id:
            return {"consumed": False, "reason": "decision_not_found"}
        if decision.get("status") != "acknowledged":
            return {"consumed": False, "reason": "decision_not_acknowledged"}
        if (
            decision.get("session_id") != latest.get("latest_session_id")
            or decision.get("session_id") != latest.get("latest_confirmed_session_id")
        ):
            return {"consumed": False, "reason": "session_changed"}
        try:
            expires_at = datetime.fromisoformat(str(decision.get("expires_at")))
        except (TypeError, ValueError):
            expires_at = _now() - timedelta(seconds=1)
        if expires_at <= _now():
            decision["status"] = "expired"
            _write_json(_latest_path(project_root), latest)
            return {"consumed": False, "reason": "expired"}
        options = decision.get("options")
        if not isinstance(options, list):
            return {"consumed": False, "reason": "decision_options_changed"}
        current_options_hash = hashlib.sha256(
            json.dumps(
                options,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        if current_options_hash != decision.get("options_hash"):
            return {"consumed": False, "reason": "decision_options_changed"}
        selected_options = [
            option
            for option in options
            if isinstance(option, dict)
            and option.get("id") == decision.get("selected_option")
        ]
        if len(selected_options) != 1:
            return {"consumed": False, "reason": "decision_binding_changed"}
        if decision.get("action") in {
            "closure_accept",
            "mission_accept",
            "task_review_pilot_start",
        }:
            binding = decision.get("selected_value")
            if (
                not isinstance(binding, dict)
                or selected_options[0].get("value") != binding
            ):
                return {"consumed": False, "reason": "decision_binding_changed"}
            action = str(decision.get("action"))
            if action in {"mission_accept", "task_review_pilot_start"} and receipt_output is None:
                return {
                    "consumed": False,
                    "reason": (
                        "mission_receipt_output_required"
                        if action == "mission_accept"
                        else "task_review_pilot_start_receipt_output_required"
                    ),
                }
            consumed_at = _iso_now()
            receipt = {
                "schema_version": (
                    "omc-closure-acceptance-receipt/v1"
                    if action == "closure_accept"
                    else (
                        "omc-autopilot-mission-approval/v1"
                        if action == "mission_accept"
                        else "omc-task-review-pilot-start/v1"
                    )
                ),
                "decision_id": decision_id,
                "session_id": decision.get("session_id"),
                "action": action,
                "status": "consumed",
                "binding": binding,
            }
            if action == "task_review_pilot_start":
                receipt["consumed_at"] = consumed_at
            digest_field = "binding_sha256"
            digest_value = hashlib.sha256(
                json.dumps(
                    binding,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            if action == "closure_accept":
                receipt[digest_field] = digest_value
            elif action == "mission_accept":
                receipt.pop("session_id")
                receipt["receipt_sha256"] = hashlib.sha256(
                    json.dumps(
                        receipt,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("utf-8")
                ).hexdigest()
                if receipt_output is not None:
                    output = (
                        receipt_output
                        if receipt_output.is_absolute()
                        else project_root / receipt_output
                    )
                    _write_immutable_receipt(output, receipt)
            else:
                receipt["receipt_sha256"] = hashlib.sha256(
                    json.dumps(
                        receipt,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("utf-8")
                ).hexdigest()
                output = (
                    receipt_output
                    if receipt_output.is_absolute()
                    else project_root / receipt_output
                )
                _write_immutable_receipt(output, receipt)
            decision["status"] = "consumed"
            decision["consumed_at"] = consumed_at
            decision["acceptance_receipt"] = receipt
            latest["updated_at"] = _iso_now()
            _write_json(_latest_path(project_root), latest)
            return {
                "consumed": True,
                "decision_id": decision_id,
                "action": action,
                "acceptance_receipt": receipt,
            }
        base_head = str(decision.get("base_head") or "")
        head = _git_commit(project_root)
        if not base_head or head == base_head:
            return {"consumed": False, "reason": "commit_not_observed"}
        committed_paths = _committed_paths(project_root, base_head=base_head, head=head)
        scope_paths = {
            str(path)
            for path in decision.get("selected_scope_paths", [])
            if isinstance(path, str)
        }
        if not committed_paths or not set(committed_paths).issubset(scope_paths):
            return {"consumed": False, "reason": "commit_scope_mismatch"}
        scope_entries = decision.get("selected_scope_entries")
        if not isinstance(scope_entries, dict) or any(
            scope_entries.get(path) != _commit_tree_entry(project_root, head=head, path=path)
            for path in committed_paths
        ):
            return {"consumed": False, "reason": "commit_content_mismatch"}
        decision["status"] = "consumed"
        decision["consumed_at"] = _iso_now()
        decision["commit_head"] = head
        decision["committed_paths"] = committed_paths
        latest["updated_at"] = _iso_now()
        _write_json(_latest_path(project_root), latest)
        return {"consumed": True, "decision_id": decision_id, "action": decision.get("action")}


def consume_current_pending_decision(project_root: Path) -> dict[str, object]:
    latest = _read_json(_latest_path(project_root), {})
    decision = latest.get("pending_decision")
    if not isinstance(decision, dict) or decision.get("status") != "acknowledged":
        return {"consumed": False, "reason": "no_acknowledged_decision"}
    authorization = decision.get("authorization")
    if not isinstance(authorization, dict) or authorization.get("action") != "local_commit":
        return {"consumed": False, "reason": "decision_not_authorized"}
    try:
        expires_at = datetime.fromisoformat(str(decision.get("expires_at")))
    except (TypeError, ValueError):
        expires_at = _now() - timedelta(seconds=1)
    if expires_at <= _now():
        return {"consumed": False, "reason": "expired"}
    decision_id = str(decision.get("decision_id") or "")
    if not decision_id:
        return {"consumed": False, "reason": "decision_not_found"}
    if authorization.get("decision_id") != decision_id:
        return {"consumed": False, "reason": "authorization_mismatch"}
    tree_result = subprocess.run(
        ["git", "-C", str(project_root), "rev-parse", "--verify", "HEAD^{tree}"],
        check=False,
        capture_output=True,
        text=True,
    )
    if tree_result.returncode != 0 or not tree_result.stdout.strip():
        return {"consumed": False, "reason": "commit_tree_unavailable"}
    if authorization.get("staged_tree") != tree_result.stdout.strip():
        return {"consumed": False, "reason": "authorization_tree_mismatch"}
    return consume_pending_decision(project_root, decision_id=decision_id)


def _format_scope_bucket(paths: list[str], *, empty: str = "없음", limit: int = 4) -> str:
    if not paths:
        return empty
    sample = paths[:limit]
    text = ", ".join(sample)
    if len(paths) > limit:
        text += f" 외 {len(paths) - limit}개"
    return f"{len(paths)}개 ({text})"


def _format_recent_runs_bucket(runs: list[dict[str, object]], *, limit: int = 3) -> str:
    if not runs:
        return "없음"
    items: list[str] = []
    for entry in runs[:limit]:
        items.append(f"{entry.get('command_name', '')}({entry.get('status', '')})")
    text = ", ".join(items)
    if len(runs) > limit:
        text += f" 외 {len(runs) - limit}개"
    return text


def _excerpt(text: str, limit: int = 120) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1].rstrip() + "…"


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _request_kind(request: str, project_root: Path | None = None) -> str:
    t = _normalize(request)
    if any(k in t for k in ["디버", "debug", "버그", "error", "exception", "trace", "stack", "재현", "원인"]):
        return "debug"
    if any(k in t for k in ["리뷰", "review", "code review", "diff", "pull request", "merge request", "검토"]):
        return "review"
    if any(k in t for k in ["설계", "design", "아키텍처", "구조", "interface", "api"]):
        return "design"
    # 도메인 키워드는 policy.json의 "domain_keywords" 배열에서 읽어옵니다 (하드코딩 금지)
    if project_root is not None:
        policy = _read_json(_policy_path(project_root), {})
        domain_kws = [str(k).lower() for k in policy.get("domain_keywords", [])]
        if domain_kws and any(k in t for k in domain_kws):
            return "domain"
    if any(k in t for k in ["문서", "docs", "레퍼", "reference", "찾아", "검색", "조사", "탐색"]):
        return "research"
    return "build"


def _blocked_questions(request_kind: str) -> list[str]:
    templates = {
        "debug": [
            "재현 절차 1개와 실제 에러/로그를 같이 볼까요?",
            "기대 동작과 현재 오동작을 한 줄씩 고정할까요?",
        ],
        "review": [
            "검토 대상 파일이나 diff 범위를 먼저 고정할까요?",
            "버그/리스크 중심인지 스타일/구조까지 볼지 정할까요?",
        ],
        "design": [
            "포함 범위와 제외 범위를 먼저 고정할까요?",
            "완료 조건을 인터페이스/데이터 계약 기준으로 잡을까요?",
        ],
        "domain": [
            "라이브 실행 없이 분석/검증만 할지 먼저 고정할까요?",
            "지표 정의, 비용 가정, 검증 구간 중 무엇부터 볼지 정할까요?",
        ],
        "research": [
            "찾아야 하는 대상과 산출 형태를 먼저 고정할까요?",
            "요약만 필요한지, 링크/근거까지 필요한지 정할까요?",
        ],
        "build": [
            "목표와 완료 조건을 한 줄씩 먼저 고정할까요?",
            "포함 범위와 제외 범위를 먼저 정할까요?",
        ],
    }
    return templates.get(request_kind, templates["build"])


def _handoff_focus(request_kind: str) -> tuple[str, str]:
    templates = {
        "debug": (
            "재현 경로와 실제 로그를 먼저 고정",
            "에러 재현 1건과 기대/실제 동작 차이를 바로 확인",
        ),
        "review": (
            "검토 범위와 기준을 먼저 고정",
            "대상 diff/파일과 버그 중심 여부를 먼저 확정",
        ),
        "design": (
            "범위와 데이터 계약을 먼저 고정",
            "포함/제외 범위와 완료 조건을 먼저 합의",
        ),
        "domain": (
            "검증 범위와 비용 가정을 먼저 고정",
            "라이브 실행 없이 분석/검증만 할지와 비용 가정을 먼저 확정",
        ),
        "research": (
            "조사 범위와 산출 형식을 먼저 고정",
            "요약만 필요한지 근거/링크까지 필요한지 먼저 확정",
        ),
        "build": (
            "완료 조건과 범위를 먼저 고정",
            "바로 구현할지, 먼저 설계/검토할지 우선순위를 정리",
        ),
    }
    return templates.get(request_kind, templates["build"])


def _entry_summary(entry: dict[str, object]) -> str:
    kind = str(entry.get("kind", "entry"))
    if kind == "session":
        role_ids = ",".join([str(r) for r in (entry.get("role_ids") or [])])
        status = str(entry.get("lifecycle", {}).get("status", "unknown"))
        return f"{entry.get('created_at', '')} | {status} | {entry.get('mode', '')} | {role_ids} | {_excerpt(str(entry.get('request', '')))}"
    if kind == "run":
        return (
            f"{entry.get('created_at', '')} | {entry.get('status', '')} | "
            f"{entry.get('command_name', '')} | {_excerpt(str(entry.get('summary', '')))}"
        )
    if kind == "note":
        return f"{entry.get('created_at', '')} | {entry.get('note_kind', 'note')} | {_excerpt(str(entry.get('text', '')))}"
    return f"{entry.get('created_at', '')} | {kind}"


def _result_summary_bits(entry: dict[str, object]) -> list[str]:
    result = entry.get("result")
    if not isinstance(result, dict):
        return []
    bits: list[str] = []
    for key in ["trades", "win_rate_pct", "avg_net_pnl_pct", "avg_net_pct", "profit_factor", "best_val_loss"]:
        if key in result:
            bits.append(f"{key}={result[key]}")
    return bits


def _recent_runs(
    entries: list[dict[str, object]],
    *,
    session_id: str | None = None,
    statuses: tuple[str, ...] = ("completed",),
    limit: int = 3,
) -> list[dict[str, object]]:
    runs = [
        entry
        for entry in entries
        if entry.get("kind") == "run" and str(entry.get("status")) in set(statuses)
    ]
    if session_id is not None:
        runs = [entry for entry in runs if str(entry.get("session_id")) == str(session_id)]
    return list(reversed(runs))[:limit]


def _pipeline_history_run_count(project_root: Path) -> int:
    runs_dir = project_root / ".omc" / "runs"
    if not runs_dir.exists():
        return 0
    count = 0
    for run_dir in runs_dir.iterdir():
        if not run_dir.is_dir():
            continue
        if (run_dir / "result.json").exists():
            count += 1
    return count


def _display_run_count(project_root: Path, state_runs: list[dict[str, object]]) -> int:
    return len(state_runs) + _pipeline_history_run_count(project_root)


def _failed_run_summary(entry: dict[str, object], *, request_kind: str) -> tuple[str, str]:
    result = entry.get("result")
    result_dict = result if isinstance(result, dict) else {}
    returncode = result_dict.get("returncode")
    error = result_dict.get("error")
    stderr_tail = result_dict.get("stderr_tail")
    
    if error:
        reason = _excerpt(str(error), 120)
    elif stderr_tail:
        reason = f"exit_code={returncode} | tail: {_excerpt(str(stderr_tail).strip(), 100)}"
    elif returncode is not None:
        reason = f"exit_code={returncode}"
    else:
        reason = _excerpt(str(entry.get("progress_message", "failed")), 120)

    decision_input = build_status_followup_input(
        request_kind=request_kind,
        returncode=returncode if isinstance(returncode, int) else None,
    )
    _, next_step = resolve_status_followup_from_input(decision_input)
    return reason, next_step


def _run_outcome_line(entry: dict[str, object]) -> str:
    status = str(entry.get("status", "unknown"))
    progress = _excerpt(str(entry.get("progress_message", "")), 120)
    if status == "failed":
        result = entry.get("result")
        result_dict = result if isinstance(result, dict) else {}
        stderr_tail = result_dict.get("stderr_tail")
        if "error" in result_dict:
            progress = _excerpt(str(result_dict["error"]), 120)
        elif stderr_tail:
            progress = f"exit_code={result_dict.get('returncode')} | {stderr_tail.strip()}"
        elif "returncode" in result_dict:
            progress = f"exit_code={result_dict['returncode']}"
    return progress


def _distinct_recent_notes(notes: list[dict[str, object]], limit: int = 3) -> list[dict[str, object]]:
    def priority(entry: dict[str, object]) -> int:
        return {
            "blocked_hint": 100,
            "handoff": 90,
            "hook": 20,
        }.get(str(entry.get("note_kind", "")), 50)

    seen: set[tuple[str, str]] = set()
    ranked: list[tuple[int, int, dict[str, object]]] = []
    recent = list(reversed(notes[-8:]))
    for idx, entry in enumerate(recent):
        key = (str(entry.get("note_kind", "")), str(entry.get("text", "")))
        if key in seen:
            continue
        seen.add(key)
        ranked.append((priority(entry), -idx, entry))
    ranked.sort(reverse=True)
    return [entry for _, _, entry in ranked[:limit]]


def _should_skip_note(entries: list[dict[str, object]], *, note_kind: str, text: str) -> bool:
    for entry in reversed(entries):
        if entry.get("kind") != "note":
            continue
        return str(entry.get("note_kind", "")) == note_kind and str(entry.get("text", "")) == text.strip()
    return False


def _latest_pending_session(sessions: list[dict[str, object]]) -> dict[str, object] | None:
    return next(
        (
            entry
            for entry in reversed(sessions)
            if str(entry.get("confirmation", {}).get("status", "pending")) != "confirmed"
            and str(entry.get("lifecycle", {}).get("status", "")) not in {"superseded", "blocked"}
        ),
        None,
    )


def _session_entries(project_root: Path) -> list[dict[str, object]]:
    memory = _read_json(
        _memory_path(project_root),
        {"version": 1, "created_at": _iso_now(), "updated_at": _iso_now(), "entries": []},
    )
    entries = list(memory.get("entries", []))
    return [entry for entry in entries if entry.get("kind") == "session"]


def _load_session_entry(project_root: Path, session_id: str | None) -> dict[str, object] | None:
    if not session_id:
        return None
    path = _session_path(project_root, str(session_id))
    if not path.exists():
        return None
    return _read_json(path, {})


def _load_run_entry(project_root: Path, run_id: str | None) -> dict[str, object] | None:
    if not run_id:
        return None
    path = _run_path(project_root, str(run_id))
    if not path.exists():
        return None
    return _read_json(path, {})


def _compact_entries_with_note_policy(entries: list[dict[str, object]], *, keep_entries: int) -> list[dict[str, object]]:
    trimmed = list(entries[-keep_entries:]) if len(entries) > keep_entries else list(entries)
    last_idx_by_kind: dict[str, int] = {}
    for idx, entry in enumerate(trimmed):
        if entry.get("kind") == "note":
            kind = str(entry.get("note_kind", "note"))
            last_idx_by_kind[kind] = idx

    note_kinds_to_prune = {"handoff", "blocked_hint", "hook"}
    kept: list[dict[str, object]] = []
    for idx, entry in enumerate(trimmed):
        if entry.get("kind") != "note":
            kept.append(entry)
            continue
        note_kind = str(entry.get("note_kind", "note"))
        if note_kind in note_kinds_to_prune and last_idx_by_kind.get(note_kind) != idx:
            continue
        kept.append(entry)
    return kept


def _latest_run_for_session(
    runs: list[dict[str, object]],
    *,
    session_id: str | None,
    statuses: tuple[str, ...] = ("completed", "failed", "aborted"),
) -> dict[str, object] | None:
    if not session_id:
        return None
    return next(
        (
            entry
            for entry in reversed(runs)
            if str(entry.get("session_id")) == str(session_id) and str(entry.get("status")) in set(statuses)
        ),
        None,
    )


def _format_handoff_note(session: dict[str, object], *, project_root: Path) -> str:
    memory = _read_json(
        _memory_path(project_root),
        {"version": 1, "created_at": _iso_now(), "updated_at": _iso_now(), "entries": []},
    )
    request = str(session.get("request", ""))
    request_kind = _request_kind(request, project_root)
    recent_runs = _recent_runs(
        list(memory.get("entries", [])),
        session_id=str(session.get("session_id")),
        statuses=("failed", "completed", "aborted"),
        limit=2,
    )
    last_run_line = "none"
    next_line = next_priority
    if recent_runs:
        run = recent_runs[0]
        bits = _result_summary_bits(run)
        suffix = f" | {', '.join(bits)}" if bits else ""
        last_run_line = f"{run.get('command_name', '')} ({run.get('status', '')}) | {_run_outcome_line(run)}{suffix}"
        if str(run.get("status")) == "failed":
            _, next_line = _failed_run_summary(run, request_kind=request_kind)
    return "\n".join(
        [
            f"[이전 요청] {_excerpt(request, 180)}",
            f"[요청 유형] {request_kind}",
            f"[최근 결과] {last_run_line}",
            f"[handoff 포인트] {focus}",
            f"[다음 1순위] {next_line}",
        ]
    )


def _format_blocked_note(session: dict[str, object], *, reason: str | None) -> str:
    role_ids = ", ".join([str(r) for r in (session.get("role_ids") or [])])
    request = str(session.get("request", ""))
    request_kind = _request_kind(request)
    questions = _blocked_questions(request_kind)
    return "\n".join(
        [
            f"[blocked] {_excerpt(reason or 'Execution blocked pending confirmation.', 180)}",
            f"[대기 요청] {_excerpt(request, 180)}",
            f"[요청 유형] {request_kind}",
            f"[추천 역할] {role_ids or 'none'}",
            "[질문 템플릿] 아래 역할로 진행할까요? 그대로면 Enter, 수정이면 `+role,-role` 또는 `a,b,c`",
            f"[후속 질문 1] {questions[0]}",
            f"[후속 질문 2] {questions[1]}",
            "[다음 액션] `./run omc \"작업 요청\"`를 다시 열어 confirm 하거나 `python scripts/omc.py state confirm --target .` 실행",
        ]
    )


def _render_notepad(project_root: Path, memory: dict) -> str:
    entries = list(memory.get("entries", []))
    sessions = [entry for entry in entries if entry.get("kind") == "session"]
    runs = [entry for entry in entries if entry.get("kind") == "run"]
    notes = [entry for entry in entries if entry.get("kind") == "note"]
    latest_meta = _read_json(_latest_path(project_root), {"latest_session_id": None, "latest_confirmed_session_id": None})
    latest_session = _load_session_entry(project_root, str(latest_meta.get("latest_session_id")))
    if latest_session is None:
        latest_session = sessions[-1] if sessions else None
    latest_confirmed = next(
        (entry for entry in reversed(sessions) if str(entry.get("confirmation", {}).get("status", "pending")) == "confirmed"),
        None,
    )
    if latest_confirmed is None:
        latest_confirmed = _load_session_entry(project_root, str(latest_meta.get("latest_confirmed_session_id")))
    latest_pending = _latest_pending_session(sessions)
    if latest_pending and str(latest_pending.get("lifecycle", {}).get("status")) not in {"waiting_input", "blocked", "superseded"}:
        latest_pending = None
    # active run은 latest meta를 SSOT로 사용한다.
    # 과거 비정상 종료로 남은 stale running 엔트리를 summary가 active로 오인하지 않도록 방지.
    active_run = _load_run_entry(project_root, str(latest_meta.get("active_run_id")))
    if active_run is not None and str(active_run.get("status")) != "running":
        active_run = None
    latest_run = runs[-1] if runs else None
    git = _git_info(project_root)

    lines: list[str] = ["# OMC Notepad", ""]
    lines.append(f"- project: `{project_root.name}`")
    lines.append(f"- updated_at: {_iso_now()}")
    if git.get("head"):
        branch = git.get("branch") or "detached"
        lines.append(
            f"- git: `{branch}` @ `{git['head']}`"
            + (f" (dirty {git['dirty_count']})" if git.get("dirty_count") else "")
        )
    if git.get("last_commit"):
        lines.append(f"- last_commit: {_excerpt(str(git['last_commit']), 80)}")

    if latest_session:
        lines.append(f"- current_mode: `{latest_session.get('mode', '')}`")
        role_ids = ", ".join([str(r) for r in (latest_session.get("role_ids") or [])])
        lines.append(f"- current_roles: `{role_ids}`")
        lines.append(f"- current_request: {_excerpt(str(latest_session.get('request', '')))}")
        conf = latest_session.get("confirmation", {})
        lifecycle = latest_session.get("lifecycle", {})
        lines.append(f"- current_confirmation: `{conf.get('status', 'pending')}`")
        lines.append(f"- current_session_status: `{lifecycle.get('status', 'unknown')}`")
        if lifecycle.get("reason"):
            lines.append(f"- current_session_reason: {_excerpt(str(lifecycle.get('reason', '')), 140)}")
            if lifecycle.get("status") == "active":
                lines.append("- current_session_note: `정리 필요`")
    if latest_confirmed:
        confirmed_roles = ", ".join([str(r) for r in (latest_confirmed.get("role_ids") or [])])
        lines.append(f"- confirmed_roles: `{confirmed_roles}`")
        lines.append(f"- confirmed_request: {_excerpt(str(latest_confirmed.get('request', '')))}")
    if latest_pending:
        pending_roles = ", ".join([str(r) for r in (latest_pending.get("role_ids") or [])])
        lines.append(f"- pending_roles: `{pending_roles}`")
        lines.append(f"- pending_request: {_excerpt(str(latest_pending.get('request', '')))}")
        pending_lifecycle = latest_pending.get("lifecycle", {})
        lines.append(f"- pending_session_status: `{pending_lifecycle.get('status', 'unknown')}`")
    if active_run:
        lines.append(f"- active_run: `{active_run.get('command_name', '')}`")
        lines.append(f"- active_run_status: `{active_run.get('status', '')}`")
        if active_run.get("phase"):
            lines.append(f"- active_run_phase: `{active_run.get('phase')}`")
        if active_run.get("progress_message"):
            lines.append(f"- active_run_progress: {_excerpt(str(active_run.get('progress_message', '')))}")
    elif latest_run:
        lines.append(f"- latest_run: `{latest_run.get('command_name', '')}` ({latest_run.get('status', '')})")

    lines.append("")
    lines.append("## Recent Sessions")
    if sessions:
        for entry in sessions[-5:][::-1]:
            lines.append(f"- {_entry_summary(entry)}")
    else:
        lines.append("- none")

    if notes:
        lines.append("")
        lines.append("## Recent Notes")
        for entry in notes[-5:][::-1]:
            lines.append(f"- {_entry_summary(entry)}")

    if runs:
        lines.append("")
        lines.append("## Recent Runs")
        for entry in runs[-5:][::-1]:
            lines.append(f"- {_entry_summary(entry)}")

    return "\n".join(lines).rstrip() + "\n"


def _render_summary(project_root: Path, memory: dict) -> str:
    entries = list(memory.get("entries", []))
    sessions = [entry for entry in entries if entry.get("kind") == "session"]
    runs = [entry for entry in entries if entry.get("kind") == "run"]
    notes = [entry for entry in entries if entry.get("kind") == "note"]
    latest_meta = _read_json(_latest_path(project_root), {"latest_session_id": None, "latest_confirmed_session_id": None})
    latest_session = _load_session_entry(project_root, str(latest_meta.get("latest_session_id")))
    if latest_session is None:
        latest_session = sessions[-1] if sessions else None
    latest_confirmed = next(
        (entry for entry in reversed(sessions) if str(entry.get("confirmation", {}).get("status", "pending")) == "confirmed"),
        None,
    )
    if latest_confirmed is None:
        latest_confirmed = _load_session_entry(project_root, str(latest_meta.get("latest_confirmed_session_id")))
    latest_pending = _latest_pending_session(sessions)
    if latest_pending and str(latest_pending.get("lifecycle", {}).get("status")) not in {"waiting_input", "blocked", "superseded"}:
        latest_pending = None
    # active run은 latest meta를 SSOT로 사용한다.
    # 과거 비정상 종료로 남은 stale running 엔트리를 summary가 active로 오인하지 않도록 방지.
    active_run = _load_run_entry(project_root, str(latest_meta.get("active_run_id")))
    if active_run is not None and str(active_run.get("status")) != "running":
        active_run = None
    latest_confirmed_run = _latest_run_for_session(
        runs,
        session_id=str(latest_confirmed.get("session_id")) if latest_confirmed else None,
    )
    if latest_confirmed_run is None:
        latest_confirmed_run = _load_run_entry(project_root, str(latest_meta.get("latest_run_id")))
    recent_finished_runs = [
        entry for entry in reversed(runs) if str(entry.get("status")) in {"completed", "failed", "aborted"}
    ][:2]
    recent_notes = _distinct_recent_notes(notes, limit=2)
    latest_confirmed_request_meta = latest_meta.get("latest_confirmed_request")
    confirmed_request = (
        _excerpt(str(latest_confirmed_request_meta), 120)
        if latest_confirmed_request_meta
        else (_excerpt(str(latest_confirmed.get("request", "")), 120) if latest_confirmed else "none")
    )
    pending_request = _excerpt(str(latest_pending.get("request", "")), 120) if latest_pending else "none"
    same_request = confirmed_request != "none" and confirmed_request == pending_request

    lines: list[str] = ["# OMC Summary", ""]
    lines.append(f"- project: `{project_root.name}`")
    lines.append(f"- updated_at: {_iso_now()}")

    constitution = _find_constitution(project_root)
    if constitution:
        lines.append("")
        lines.append("## Project Constitution")
        lines.append(constitution)

    confirmed_roles_meta = latest_meta.get("latest_confirmed_roles") or []
    if latest_confirmed or confirmed_roles_meta:
        role_ids = ", ".join([str(r) for r in (confirmed_roles_meta if confirmed_roles_meta else (latest_confirmed.get("role_ids") or []))])
        lines.append(f"- confirmed_roles: `{role_ids}`")
        lines.append(f"- current_focus: {confirmed_request}")

    if latest_pending and not same_request:
        pending_roles = ", ".join([str(r) for r in (latest_pending.get("role_ids") or [])])
        lines.append(f"- pending_roles: `{pending_roles}`")
        lines.append(f"- pending_focus: {pending_request}")
    if latest_confirmed_run:
        lines.append(
            f"- confirmed_run_context: `{latest_confirmed_run.get('command_name', '')}` "
            f"{latest_confirmed_run.get('status', '')} | {_excerpt(_run_outcome_line(latest_confirmed_run), 100)}"
        )

    if latest_session and latest_session.get("lifecycle", {}).get("status") in {"blocked", "waiting_input", "superseded"}:
        lifecycle = latest_session.get("lifecycle", {})
        lines.append(f"- session_status: `{lifecycle.get('status', 'unknown')}`")
        if lifecycle.get("reason"):
            lines.append(f"- session_status_reason: {_excerpt(str(lifecycle.get('reason', '')), 180)}")

    if active_run:
        lines.append(f"- active_run: `{active_run.get('command_name', '')}`")
        lines.append(f"- active_phase: `{active_run.get('phase', '')}`")
        lines.append(f"- active_progress: {_excerpt(str(active_run.get('progress_message', '')), 180)}")
    elif recent_finished_runs:
        latest_run = recent_finished_runs[0]
        lines.append(
            f"- latest_outcome: `{latest_run.get('command_name', '')}` {latest_run.get('status', '')} | "
            f"{_excerpt(_run_outcome_line(latest_run), 100)}"
        )

    lines.append("")
    lines.append("## Key Context")
    if latest_confirmed:
        lines.append(f"- Confirmed Request: {confirmed_request}")
    else:
        lines.append("- Confirmed Request: none")
    if latest_pending:
        if same_request:
            lines.append("- Pending Request: same as confirmed")
        else:
            lines.append(f"- Pending Request: {pending_request}")
    else:
        lines.append("- Pending Request: none")

    if len(recent_finished_runs) > 1:
        lines.append("")
        lines.append("## Recent Outcomes")
        for entry in recent_finished_runs[1:]:
            metric_bits: list[str] = []
            metrics = entry.get("metrics", {})
            if isinstance(metrics, dict):
                for key in ["epoch", "best_val_loss"]:
                    if key in metrics:
                        metric_bits.append(f"{key}={metrics[key]}")
            metric_bits.extend(_result_summary_bits(entry))
            suffix = f" | {', '.join(metric_bits)}" if metric_bits else ""
            lines.append(
                f"- {entry.get('command_name', '')}: {entry.get('status', '')} | "
                f"{_excerpt(_run_outcome_line(entry), 100)}{suffix}"
            )

    if recent_notes:
        lines.append("")
        lines.append("## Notes")
        for entry in recent_notes:
            lines.append(f"- {_excerpt(str(entry.get('text', '')), 110)}")

    lines.append("")
    lines.append("## Token Policy")
    lines.append("- Use this summary as the primary OMC context block.")
    lines.append("- Consult full notepad/history only when current summary is insufficient.")
    return "\n".join(lines).rstrip() + "\n"


def _rewrite_notepad(project_root: Path) -> None:
    memory = _read_json(
        _memory_path(project_root),
        {"version": 1, "created_at": _iso_now(), "updated_at": _iso_now(), "entries": []},
    )
    _atomic_write_text(_notepad_path(project_root), _render_notepad(project_root, memory))
    _atomic_write_text(_summary_path(project_root), _render_summary(project_root, memory))


def init_state(project_root: Path, *, force: bool = False) -> None:
    with _omc_lock(project_root):
        _ensure_tree(project_root)
        if force:
            _rewrite_notepad(project_root)


def _upsert_memory_entry(project_root: Path, entry: dict[str, object], *, keep_entries: int = 80) -> None:
    memory_path = _memory_path(project_root)
    memory = _read_json(
        memory_path,
        {"version": 1, "created_at": _iso_now(), "updated_at": _iso_now(), "entries": []},
    )
    entries = list(memory.get("entries", []))
    replaced = False
    for idx, existing in enumerate(entries):
        if (
            existing.get("kind") == entry.get("kind")
            and entry.get("kind") == "run"
            and existing.get("run_id") == entry.get("run_id")
        ):
            entries[idx] = entry
            replaced = True
            break
        if (
            existing.get("kind") == entry.get("kind")
            and entry.get("kind") == "session"
            and existing.get("session_id") == entry.get("session_id")
        ):
            entries[idx] = entry
            replaced = True
            break
    if not replaced:
        entries.append(entry)
    if len(entries) > keep_entries:
        entries = entries[-keep_entries:]
    memory["entries"] = entries
    memory["updated_at"] = _iso_now()
    _write_json(memory_path, memory)


def _update_session_entry(
    project_root: Path,
    *,
    session_id: str,
    mutate: Callable[[dict], None],
    keep_entries: int = 80,
) -> dict[str, object]:
    session_path = _session_path(project_root, session_id)
    if not session_path.exists():
        raise FileNotFoundError(session_path)
    session = _read_json(session_path, {})
    mutate(session)
    _write_json(session_path, session)
    _upsert_memory_entry(project_root, session, keep_entries=keep_entries)
    return session


def record_session(
    project_root: Path,
    *,
    mode: str,
    title: str,
    request: str,
    role_ids: list[str],
    prompt_path: str | None = None,
    base_paths: list[str] | None = None,
    team_paths: list[str] | None = None,
    confirmed: bool = False,
    confirmation_source: str | None = None,
    routing: dict[str, object] | None = None,
    work_class: str | None = None,
    completion_action: str | None = None,
    work_id: str | None = None,
    keep_entries: int = 80,
) -> dict[str, object]:
    with _omc_lock(project_root):
        _ensure_tree(project_root)
        prev_latest = _read_json(
            _latest_path(project_root),
            {
                "latest_session_id": None,
                "latest_confirmed_session_id": None,
                "latest_confirmed_roles": [],
                "latest_confirmed_request": None,
            },
        )
        prev_latest_session_id = prev_latest.get("latest_session_id")
        decision_history = _decision_history(prev_latest)
        previous_decision = prev_latest.get("pending_decision")
        if isinstance(previous_decision, dict) and previous_decision.get("status") in {"pending", "acknowledged"}:
            superseded_decision = dict(previous_decision)
            superseded_decision["status"] = "superseded"
            superseded_decision["superseded_at"] = _iso_now()
            decision_history.append(superseded_decision)
        session_id = f"{_slug_now()}-{uuid.uuid4().hex[:8]}"
        resolved_work_class = _resolve_work_class(work_class, role_ids)
        preserves_completion = (
            "code_review" in role_ids
            or ("analysis" in role_ids and title in _COMPLETION_PRESERVING_ANALYSIS_TITLES)
            or ("directive" in role_ids and title in _COMPLETION_PRESERVING_DIRECTIVE_TITLES)
        )
        resolved_completion_action = completion_action or (
            "start" if "senior_coding" in role_ids
            else "preserve-if-present" if preserves_completion else None
        )
        if resolved_completion_action not in {None, "start", "continue", "preserve", "preserve-if-present"}:
            raise ValueError("completion action is invalid")
        if resolved_completion_action == "continue" and not work_id:
            raise ValueError("work id is required for completion continuation")
        if resolved_completion_action == "start" and work_id:
            raise ValueError("work id is generated for completion start")
        existing_completion = _read_json(_pending_completion_path(project_root), {})
        if resolved_completion_action == "preserve" and not existing_completion:
            raise ValueError("completion preserve requires pending work")
        git_snapshot = _git_info(project_root)
        current_head = git_snapshot.get("head")
        if (
            resolved_completion_action in {"preserve", "preserve-if-present"}
            and existing_completion
            and not _pending_completion_matches_session(
                project_root,
                existing_completion,
                current_head=current_head,
            )
        ):
            if existing_completion.get("baseline_head") != current_head:
                raise ValueError("completion preserve does not match pending baseline")
            raise ValueError("completion preserve does not match pending session")
        if resolved_completion_action == "continue" and (
            not _pending_completion_matches_session(
                project_root,
                existing_completion,
                current_head=current_head,
            )
            or existing_completion.get("work_id") != work_id
        ):
            raise ValueError("completion continuation does not match pending work")
        if (
            resolved_completion_action == "continue"
            and existing_completion.get("work_class") != resolved_work_class
        ):
            raise ValueError("completion continuation work class mismatch")
        resolved_work_id = work_id or (
            uuid.uuid4().hex
            if resolved_completion_action == "start"
            else existing_completion.get("work_id")
            if resolved_completion_action in {"preserve", "preserve-if-present"}
            and isinstance(existing_completion.get("work_id"), str)
            else None
        )
        lineage_root_session_id = None
        lineage_previous_session_id = None
        lineage_index = None
        if "senior_coding" in role_ids and resolved_completion_action == "start":
            lineage_root_session_id = session_id
            lineage_index = 0
        elif "senior_coding" in role_ids and resolved_completion_action == "continue":
            lineage_root_session_id = existing_completion["root_session_id"]
            lineage_previous_session_id = existing_completion["session_id"]
            lineage_index = len(existing_completion["session_ids"])
        entry = {
            "kind": "session",
            "session_id": session_id,
            "created_at": _iso_now(),
            "mode": mode,
            "title": title,
            "request": request.strip(),
            "role_ids": list(role_ids),
            "work_class": resolved_work_class,
            "completion_action": resolved_completion_action,
            "work_id": resolved_work_id,
            "lineage_root_session_id": lineage_root_session_id,
            "lineage_previous_session_id": lineage_previous_session_id,
            "lineage_index": lineage_index,
            "prompt_path": prompt_path,
            "base_paths": list(base_paths or []),
            "team_paths": list(team_paths or []),
            "routing": dict(routing or {}),
            "confirmation": {
                "status": "confirmed" if confirmed else "pending",
                "confirmed_at": _iso_now() if confirmed else None,
                "source": confirmation_source if confirmed else None,
            },
            "lifecycle": {
                "status": "active" if confirmed else "waiting_input",
                "updated_at": _iso_now(),
                "reason": None if confirmed else "Awaiting role confirmation.",
                "superseded_by": None,
            },
            "git": git_snapshot,
        }

        session_dir = _sessions_dir(project_root) / session_id
        session_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(session_dir / "request.md", request.strip() + "\n")
        _write_json(session_dir / "session.json", entry)

        _upsert_memory_entry(project_root, entry, keep_entries=keep_entries)

        if prev_latest_session_id and str(prev_latest_session_id) != session_id:
            try:
                set_session_status(
                    project_root,
                    session_id=str(prev_latest_session_id),
                    status="superseded",
                    reason=f"Superseded by newer session {session_id}.",
                    superseded_by=session_id,
                )
            except FileNotFoundError:
                pass

        latest = {
            "version": 1,
            "updated_at": _iso_now(),
            "latest_session_id": session_id,
            "latest_mode": mode,
            "latest_roles": list(role_ids),
            "latest_request": request.strip(),
            "latest_confirmed_session_id": session_id if confirmed else prev_latest.get("latest_confirmed_session_id"),
            "latest_confirmed_roles": list(role_ids) if confirmed else prev_latest.get("latest_confirmed_roles", []),
            "latest_confirmed_request": request.strip() if confirmed else prev_latest.get("latest_confirmed_request"),
            "latest_skill": title if confirmed else prev_latest.get("latest_skill"),
            "latest_confirmation": {
                "status": "confirmed" if confirmed else "pending",
                "confirmed_at": entry["confirmation"]["confirmed_at"],
                "source": confirmation_source if confirmed else None,
            },
            "decision_history": decision_history[-20:],
            "active_run_id": prev_latest.get("active_run_id"),
            "latest_run_id": prev_latest.get("latest_run_id"),
        }
        _write_json(_latest_path(project_root), latest)
        if confirmed:
            _sync_pending_completion(project_root, entry)
        _rewrite_notepad(project_root)
    # The cohort appender acquires the same project lock.  It must run after
    # the session transaction releases its lock because the CLI entrypoint
    # loads this file as __main__ while the cohort imports omc_state by name.
    if confirmed:
        capture_status = _record_skill_effectiveness_candidate(project_root, entry)
        if capture_status is not None:
            entry = _persist_cohort_capture_status_best_effort(project_root, entry, capture_status)
    return entry


def confirm_session(project_root: Path, *, session_id: str | None = None) -> dict[str, object]:
    with _omc_lock(project_root):
        _ensure_tree(project_root)
        latest = _read_json(_latest_path(project_root), {"latest_session_id": None})
        resolved_session_id = session_id or latest.get("latest_session_id")
        if not resolved_session_id:
            raise ValueError("No OMC session exists yet. Run `scripts/omc.py \"...\"` first.")

        session_path = _session_path(project_root, str(resolved_session_id))
        if not session_path.exists():
            raise FileNotFoundError(session_path)

        session = _update_session_entry(
            project_root,
            session_id=str(resolved_session_id),
            mutate=lambda s: (
                s.update(
                    {
                        "confirmation": {
                            **dict(s.get("confirmation", {})),
                            "status": "confirmed",
                            "confirmed_at": _iso_now(),
                            "source": dict(s.get("confirmation", {})).get("source") or "state.confirm",
                        },
                        "lifecycle": {
                            **dict(s.get("lifecycle", {})),
                            "status": "active",
                            "updated_at": _iso_now(),
                            "reason": "Session confirmed and active.",
                            "superseded_by": None,
                        },
                    }
                )
            ),
        )
        confirmation = session.get("confirmation", {})

        latest["version"] = 1
        latest["updated_at"] = _iso_now()
        latest["latest_confirmed_session_id"] = resolved_session_id
        latest["latest_confirmed_roles"] = list(session.get("role_ids", []))
        latest["latest_confirmed_request"] = session.get("request")
        latest["latest_confirmation"] = dict(confirmation)
        _write_json(_latest_path(project_root), latest)
        _sync_pending_completion(project_root, session)
        _rewrite_notepad(project_root)
    # Pending sessions become observable only at confirmation time.  As with
    # record_session(), append after releasing the state lock.
    capture_status = _record_skill_effectiveness_candidate(project_root, session)
    if capture_status is not None:
        session = _persist_cohort_capture_status_best_effort(project_root, session, capture_status)
    return session


def set_session_status(
    project_root: Path,
    *,
    status: str,
    session_id: str | None = None,
    reason: str | None = None,
    superseded_by: str | None = None,
) -> dict[str, object]:
    with _omc_lock(project_root):
        _ensure_tree(project_root)
        latest = _read_json(_latest_path(project_root), {"latest_session_id": None})
        resolved_session_id = session_id or latest.get("latest_session_id")
        if not resolved_session_id:
            raise ValueError("No OMC session exists yet.")

        before = _read_json(_session_path(project_root, str(resolved_session_id)), {})
        prev_lifecycle = dict(before.get("lifecycle", {}))
        prev_status = str(prev_lifecycle.get("status", ""))
        prev_reason = prev_lifecycle.get("reason")

        session = _update_session_entry(
            project_root,
            session_id=str(resolved_session_id),
            mutate=lambda s: s.update(
                {
                    "lifecycle": {
                        **dict(s.get("lifecycle", {})),
                        "status": status,
                        "updated_at": _iso_now(),
                        "reason": reason,
                        "superseded_by": superseded_by,
                    }
                }
            ),
        )
        changed = (prev_status != status) or (prev_reason != reason)
        if changed and status == "blocked":
            append_note(
                project_root,
                note_kind="blocked_hint",
                text=_format_blocked_note(session, reason=reason),
            )
        if changed and status == "superseded":
            append_note(
                project_root,
                note_kind="handoff",
                text=_format_handoff_note(session, project_root=project_root),
            )
        _rewrite_notepad(project_root)
        return session


def start_run(
    project_root: Path,
    *,
    command_name: str,
    summary: str | None = None,
    keep_entries: int = 80,
) -> dict[str, object]:
    with _omc_lock(project_root):
        _ensure_tree(project_root)
        latest = _read_json(_latest_path(project_root), {"latest_confirmed_session_id": None})
        run_id = f"run-{_slug_now()}-{uuid.uuid4().hex[:8]}"
        run = {
            "kind": "run",
            "run_id": run_id,
            "session_id": latest.get("latest_confirmed_session_id"),
            "command_name": command_name,
            "summary": (summary or command_name).strip(),
            "status": "running",
            "phase": "starting",
            "created_at": _iso_now(),
            "started_at": _iso_now(),
            "updated_at": _iso_now(),
            "finished_at": None,
            "progress_message": "Command started.",
            "metrics": {},
            "result": None,
            "git": _git_info(project_root),
        }
        _write_json(_run_path(project_root, run_id), run)
        _upsert_memory_entry(project_root, run, keep_entries=keep_entries)
        latest["version"] = 1
        latest["updated_at"] = _iso_now()
        latest["active_run_id"] = run_id
        latest["latest_run_id"] = run_id
        _write_json(_latest_path(project_root), latest)
        _rewrite_notepad(project_root)
        return run


def update_run(
    project_root: Path,
    *,
    run_id: str,
    phase: str | None = None,
    message: str | None = None,
    metrics: dict[str, object] | None = None,
    keep_entries: int = 80,
) -> dict[str, object]:
    with _omc_lock(project_root):
        _ensure_tree(project_root)
        path = _run_path(project_root, run_id)
        if not path.exists():
            raise FileNotFoundError(path)
        run = _read_json(path, {})
        if phase is not None:
            run["phase"] = phase
        if message is not None:
            run["progress_message"] = message.strip()
        if metrics:
            merged = dict(run.get("metrics", {}))
            merged.update(metrics)
            run["metrics"] = merged
        run["updated_at"] = _iso_now()
        _write_json(path, run)
        _upsert_memory_entry(project_root, run, keep_entries=keep_entries)
        _rewrite_notepad(project_root)
        return run


def finish_run(
    project_root: Path,
    *,
    run_id: str,
    status: str,
    message: str | None = None,
    result: dict[str, object] | None = None,
    keep_entries: int = 80,
) -> dict[str, object]:
    with _omc_lock(project_root):
        _ensure_tree(project_root)
        path = _run_path(project_root, run_id)
        if not path.exists():
            raise FileNotFoundError(path)
        run = _read_json(path, {})
        run["status"] = status
        run["phase"] = "finished"
        if message is not None:
            run["progress_message"] = message.strip()
        run["result"] = dict(result or {})
        run["updated_at"] = _iso_now()
        run["finished_at"] = _iso_now()
        _write_json(path, run)
        _upsert_memory_entry(project_root, run, keep_entries=keep_entries)
        latest = _read_json(_latest_path(project_root), {"active_run_id": None})
        latest["version"] = 1
        latest["updated_at"] = _iso_now()
        if latest.get("active_run_id") == run_id:
            latest["active_run_id"] = None
        latest["latest_run_id"] = run_id
        _write_json(_latest_path(project_root), latest)
        _rewrite_notepad(project_root)
        return run


def append_note(project_root: Path, *, note_kind: str, text: str, keep_entries: int = 80) -> dict[str, object]:
    with _omc_lock(project_root):
        _ensure_tree(project_root)
        entry = {
            "kind": "note",
            "note_kind": note_kind,
            "created_at": _iso_now(),
            "text": text.strip(),
        }

        memory_path = _memory_path(project_root)
        memory = _read_json(
            memory_path,
            {"version": 1, "created_at": _iso_now(), "updated_at": _iso_now(), "entries": []},
        )
        entries = list(memory.get("entries", []))
        if _should_skip_note(entries, note_kind=note_kind, text=text):
            return entry
        entries.append(entry)
        if len(entries) > keep_entries:
            entries = entries[-keep_entries:]
        memory["entries"] = entries
        memory["updated_at"] = _iso_now()
        _write_json(memory_path, memory)
        _rewrite_notepad(project_root)
        return entry


def compact_state(project_root: Path, *, keep_entries: int = 25) -> dict[str, object]:
    with _omc_lock(project_root):
        _ensure_tree(project_root)
        memory_path = _memory_path(project_root)
        latest_meta = _read_json(_latest_path(project_root), {"latest_session_id": None, "latest_confirmed_session_id": None})
        memory = _read_json(
            memory_path,
            {"version": 1, "created_at": _iso_now(), "updated_at": _iso_now(), "entries": []},
        )
        entries = list(memory.get("entries", []))
        entries = _compact_entries_with_note_policy(entries, keep_entries=keep_entries)
        existing_session_ids = {
            str(entry.get("session_id"))
            for entry in entries
            if entry.get("kind") == "session" and entry.get("session_id")
        }
        essential_sessions: list[dict[str, object]] = []
        for session_id in [
            latest_meta.get("latest_confirmed_session_id"),
            latest_meta.get("latest_session_id"),
        ]:
            sid = str(session_id) if session_id else None
            if not sid or sid in existing_session_ids:
                continue
            loaded = _load_session_entry(project_root, sid)
            if loaded:
                essential_sessions.append(loaded)
                existing_session_ids.add(sid)
        entries.extend(essential_sessions)
        memory["entries"] = entries
        memory["updated_at"] = _iso_now()
        _write_json(memory_path, memory)
        snapshot = {
            "created_at": _iso_now(),
            "kept_entries": len(entries),
            "latest_session_id": _read_json(_latest_path(project_root), {}).get("latest_session_id"),
        }
        snapshot_path = _compact_dir(project_root) / f"compact-{_slug_now()}.json"
        _write_json(snapshot_path, snapshot)
        _rewrite_notepad(project_root)
        return {
            "kept_entries": len(entries),
            "notepad": str(_notepad_path(project_root)),
            "summary": str(_summary_path(project_root)),
            "snapshot": str(snapshot_path),
        }


_LEDGER_EXIT_CODES = {"INCLUDED": 0, "NOT_INCLUDED": 1, "UNKNOWN": 2}


def _status_git_env() -> dict[str, str] | None:
    if any(key in os.environ for key in (
        "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_GRAFT_FILE", "GIT_SHALLOW_FILE",
    )):
        return None
    # Ignore command-level config inherited from Codex for the selected checkout.
    env = {
        key: value for key, value in os.environ.items()
        if key not in ("GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS")
        and not key.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))
    }
    env.update(GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")
    return env


def _status_git(root: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "--no-replace-objects", "--no-optional-locks", "-C", str(root), *args],
        capture_output=True, timeout=5, check=False, env=env,
    )


def superpowers_ledger_status(root: Path, ledger: Path, *, include_plan: bool = False) -> dict[str, object]:
    """Check the last recorded completion against the selected repository."""
    report: dict[str, object] = {"status": "UNKNOWN", "ledger": str(ledger)}
    try:
        path = ledger if ledger.is_absolute() else root / ledger
        relative = path.relative_to(root)
        if not relative.parts or ".." in relative.parts:
            return {**report, "reason": "ledger_outside_repository"}
        data = _status_read_bytes(path, root)
        if data is None:
            return {**report, "reason": "ledger_missing"}
        lines = data.decode("utf-8").splitlines()
        header = re.fullmatch(r"# SDD ledger — plan: (\S.*)", lines[0]) if lines else None
        if header is None:
            return {**report, "reason": "ledger_header_invalid"}
        if include_plan:
            report["recorded_plan"] = header.group(1)
        last = next((line for line in reversed(lines)
                     if re.match(r"^Task [0-9]+: complete\b", line)), None)
        if last is None:
            return {**report, "reason": "no_completed_task"}
        match = re.fullmatch(
            r"Task ([0-9]+): complete \(commits ([0-9a-f]{7,64})\.\.([0-9a-f]{7,64}), tests: .+\)",
            last,
        )
        if match is None:
            return {**report, "reason": "last_completion_range_invalid"}
        task, base_prefix, end_prefix = match.groups()
        report.update(task=task, recorded_base=base_prefix, recorded_end=end_prefix)
        env = _status_git_env()
        if env is None:
            return {**report, "reason": "git_environment_override"}

        def git(*args: str) -> subprocess.CompletedProcess:
            return _status_git(root, env, *args)

        def output(*args: str) -> bytes:
            result = git(*args)
            result.check_returncode()
            return result.stdout

        def resolve_commit(prefix: str) -> str:
            objects = output("rev-parse", "--disambiguate=" + prefix).splitlines()
            if len(objects) != 1 or output("cat-file", "-t", objects[0].decode("ascii")).strip() != b"commit":
                raise ValueError("recorded_commit_not_unique")
            return objects[0].decode("ascii")

        def ancestor(base: str, end: str) -> bool:
            result = git("merge-base", "--is-ancestor", base, end)
            if result.returncode != 1:
                result.check_returncode()
            return result.returncode == 0

        if output("rev-parse", "--show-toplevel") != os.fsencode(root) + b"\n":
            return {**report, "reason": "target_not_repository_root"}
        grafts = Path(os.fsdecode(output("rev-parse", "--git-path", "info/grafts").removesuffix(b"\n")))
        if os.path.lexists(root / grafts):
            return {**report, "reason": "git_grafts_present"}
        head = output("rev-parse", "--verify", "HEAD^{commit}").strip().decode("ascii")
        base, end = resolve_commit(base_prefix), resolve_commit(end_prefix)
        report.update(head=head, range_base=base, range_end=end)
        if not ancestor(base, end):
            return {**report, "reason": "recorded_range_not_verified"}
        if ancestor(end, head):
            return {**report, "status": "INCLUDED"}
        if output("rev-parse", "--is-shallow-repository").strip() != b"false":
            return {**report, "reason": "history_incomplete"}
        return {**report, "status": "NOT_INCLUDED"}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {**report, "reason": "ledger_or_git_unavailable"}


def _resume_wip(root: Path, path: Path) -> tuple[str, dict[str, str] | None]:
    from omc_context_save import _decode_wip

    try:
        raw = _status_read_bytes(path, root)
        if raw is None:
            return "없음", None
        memo = _decode_wip(raw)
        return f'저장됨 ({json.dumps(memo["saved_at"], ensure_ascii=False)})', memo
    except (OSError, ValueError, RecursionError):
        return "손상 또는 읽기 불가", None


def _print_resume_plan(root: Path, recorded: object, expected: Path | None) -> int:
    print(f"- 원장 계획: {json.dumps(recorded, ensure_ascii=False) if isinstance(recorded, str) else '확인 불가'}")
    if expected is None:
        return 0

    print(f"- 기대 계획: {json.dumps(str(expected), ensure_ascii=False)}")
    if not isinstance(recorded, str) or any(char in recorded + str(expected) for char in "\0\r\n"):
        print("- 계획 경로 일치: UNKNOWN")
        return 2

    # Compare path spellings relative to the selected worktree without opening either plan.
    matches = os.path.normpath(root / recorded) == os.path.normpath(root / expected)
    print(f"- 계획 경로 일치: {'MATCH' if matches else 'MISMATCH'}")
    return 0 if matches else 1


def _print_resume_status(root: Path, ledger: Path | None, *, expected_plan: Path | None = None) -> int:
    from omc_context_save import _previous_path, _restore_history

    path = root / ".omc/wip/latest.json"
    latest_status, latest = _resume_wip(root, path)
    previous_status, previous = _resume_wip(root, _previous_path(path))
    print(f"작업 재개 상태: {root}")
    print(f"- 최신 WIP: {latest_status}")
    print(f"- 이전 WIP: {previous_status}")

    env = _status_git_env()
    is_root = False
    if env is not None:
        try:
            top = _status_git(root, env, "rev-parse", "--show-toplevel")
            is_root = top.returncode == 0 and top.stdout == os.fsencode(root) + b"\n"
        except (OSError, subprocess.SubprocessError):
            pass

    memo = latest if latest is not None else previous
    saved = memo.get("commit", "") if memo is not None else ""
    head, relationship = _restore_history(root, saved, ignore_command_config=True) if is_root else ("", "확인 불가")
    print(f"- 현재 HEAD: {head or '확인 불가'}")
    if memo is not None:
        memo_label = "최신 WIP" if latest is not None else "이전 WIP"
        saved_label = saved if re.fullmatch(r"[a-f0-9]{4,64}", saved) else "확인 불가"
        restore = "restore" if latest is not None else "restore --previous"
        print(f"- 저장 커밋과 현재 HEAD ({memo_label}): {relationship} (저장 커밋: {saved_label})")
        print(f"- 메모 보기: python3 scripts/omc_context_save.py {restore}")

    ledger_code = 0
    if ledger is None:
        print("- Superpowers 원장: 미지정")
    else:
        print(f"- 원장 경로: {json.dumps(str(ledger), ensure_ascii=False)}")
        report = superpowers_ledger_status(root, ledger, include_plan=True)
        plan_code = _print_resume_plan(root, report.get("recorded_plan"), expected_plan)
        ledger_state = report["status"]
        if ledger_state == "UNKNOWN":
            print(f'- Superpowers 원장: UNKNOWN ({report["reason"]})')
        else:
            print(f'- Superpowers 원장: {ledger_state} (Task {report["task"]}, '
                  f'{report["recorded_base"]}..{report["recorded_end"]})')
        ledger_code = max(_LEDGER_EXIT_CODES[ledger_state], plan_code)

    scope = None
    if is_root and env is not None and "GIT_INDEX_FILE" not in env:
        scope = _git_scope_snapshot(
            root, git_env=env, status_options=("--untracked-files=all", "--ignore-submodules=none"),
        )
    if scope is None:
        print("- Git 변경: 확인 불가")
        return 2
    unmerged = set(scope["unmerged"])
    staged = set(scope["staged"]) - unmerged
    unstaged = set(scope["unstaged"]) - unmerged
    print(f'- Git 변경: staged {len(staged)} / unstaged {len(unstaged)} '
          f'/ 양쪽 {len(staged & unstaged)} / untracked {len(scope["untracked"])}')
    if unmerged:
        print(f"- 미해결 병합 충돌: {len(unmerged)}")
    return ledger_code


def status(project_root: Path) -> str:
    try:
        return _status_read_only(project_root)
    except (OSError, ValueError, UnicodeError, TypeError, AttributeError, KeyError) as exc:
        from omc_edit_resume import RETIREMENT_PENDING
        try:
            marker_present = _status_path_present(project_root / RETIREMENT_PENDING, project_root)
        except (OSError, ValueError):
            marker_present = False
        lifecycle = 'FROZEN' if marker_present else '확인 불가'
        return f"OMC state: {project_root}\n- lifecycle: {lifecycle}\n- 상태 확인 불가: 읽기 오류 또는 손상 ({type(exc).__name__})"


def _status_path_present(path: Path, root: Path) -> bool:
    relative = path.relative_to(root)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    opened = []
    try:
        directory = os.open(root, flags)
        opened.append(directory)
        for part in relative.parts[:-1]:
            try:
                directory = os.open(part, flags, dir_fd=directory)
            except FileNotFoundError:
                return False
            opened.append(directory)
        try:
            os.stat(relative.parts[-1], dir_fd=directory, follow_symlinks=False)
            return True
        except FileNotFoundError:
            return False
    finally:
        for fd in reversed(opened):
            os.close(fd)


def _status_read_json(path: Path, root: Path, *, jsonl: bool = False) -> dict | list[str] | None:
    raw = _status_read_bytes(path, root)
    if raw is None:
        return None
    if jsonl:
        return raw.decode('utf-8').splitlines()
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError('state_object_required')
    return data


def _status_read_bytes(path: Path, root: Path) -> bytes | None:
    """Bounded, nonblocking regular-file read; reject symlinked state paths."""
    relative = path.relative_to(root)
    nofollow = getattr(os, 'O_NOFOLLOW', 0)
    if not nofollow or not hasattr(os, 'O_DIRECTORY'):
        raise ValueError('safe_state_read_unsupported')
    directories = []
    try:
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | nofollow)
        directories.append(directory)
        for part in relative.parts[:-1]:
            try:
                directory = os.open(part, os.O_RDONLY | os.O_DIRECTORY | nofollow, dir_fd=directory)
            except FileNotFoundError:
                return None
            directories.append(directory)
        try:
            fd = os.open(relative.parts[-1], os.O_RDONLY | nofollow | getattr(os, 'O_NONBLOCK', 0), dir_fd=directory)
        except FileNotFoundError:
            return None
        try:
            return _status_bytes_from_fd(fd)
        finally:
            os.close(fd)
    finally:
        for descriptor in reversed(directories):
            os.close(descriptor)


def _status_bytes_from_fd(fd: int) -> bytes:
    info = os.fstat(fd)
    limit = 8 * 1024 * 1024
    if not stat.S_ISREG(info.st_mode):
        raise ValueError('state_not_bounded_regular_file')
    if info.st_size > limit:
        raise ValueError('state_too_large')
    with os.fdopen(fd, 'rb', closefd=False) as source:
        raw = source.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('state_too_large')
    return raw


def _status_pipeline_run_count(root: Path) -> int:
    """Count only contained, regular run results without following links."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptors = []
    try:
        directory = os.open(root, flags)
        descriptors.append(directory)
        for part in ('.omc', 'runs'):
            try:
                directory = os.open(part, flags, dir_fd=directory)
            except FileNotFoundError:
                return 0
            descriptors.append(directory)
        count = 0
        for name in os.listdir(directory):
            try:
                child = os.open(name, flags, dir_fd=directory)
            except NotADirectoryError:
                info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode):
                    raise ValueError('run_directory_symlink')
                continue
            try:
                try:
                    info = os.stat('result.json', dir_fd=child, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError('run_result_not_regular')
                count += 1
            finally:
                os.close(child)
        return count
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def _status_read_only(project_root: Path) -> str:
    from omc_edit_resume import RETIREMENT_PENDING, slot_path
    marker = project_root / RETIREMENT_PENDING
    marker_present = _status_path_present(marker, project_root)
    known_frozen = marker_present
    governance = []
    for source in (project_root / '.omc/pipeline_session.json', project_root / '.omc/state/pending-completion.json'):
        try:
            governance.append(_status_read_json(source, project_root))
        except (OSError, ValueError, UnicodeError):
            frozen_text = '\n- lifecycle: FROZEN (읽기 전용; 만료 작업 기록 보존)' if known_frozen else ''
            return f"OMC state: {project_root}{frozen_text}\n- 상태 확인 불가: 손상 또는 읽기 실패 ({source})"
    state, pending = governance
    work_id = (state or {}).get('owner_work_id') or (pending or {}).get('work_id')
    lifecycle_unknown = False
    if work_id is not None:
        if not isinstance(work_id, str) or not work_id:
            lifecycle_unknown = True
        else:
            slot = slot_path(project_root, work_id)
            known_frozen = known_frozen or _status_path_present(slot, project_root)
            if state:
                try:
                    expired = time.time() - state.get('started_at', 0) > 28800
                except (TypeError, ValueError):
                    lifecycle_unknown = True
                else:
                    if expired and pending is not None:
                        known_frozen = True
                    elif expired and not known_frozen:
                        lifecycle_unknown = True
    lifecycle_frozen = known_frozen
    frozen_note = '\n- lifecycle: FROZEN (읽기 전용; 만료 작업 기록 보존)' if lifecycle_frozen else ''
    # Status is observation only: never initialise or regenerate user files.
    core = (_memory_path(project_root), _latest_path(project_root), _policy_path(project_root))
    for path in (project_root / '.omc', project_root / '.omc' / 'state', *core):
        if path.is_symlink():
            return f"OMC state: {project_root}{frozen_note}\n- 상태 확인 불가: 심볼릭 링크 ({path})"
    missing = []
    values = {}
    for path in core:
        try:
            data = _status_read_json(path, project_root)
            if data is None:
                missing.append(path.name)
                continue
            if path == _memory_path(project_root) and not isinstance(data.get('entries'), list):
                raise ValueError('entries required')
            values[path] = data
        except (OSError, ValueError, UnicodeError):
            return f"OMC state: {project_root}{frozen_note}\n- 상태 확인 불가: 손상 또는 읽기 실패 ({path})"
    memory = values.get(_memory_path(project_root), {'entries': []})
    entries = list(memory.get("entries", []))
    sessions = [entry for entry in entries if entry.get('kind') == 'session']
    runs = [entry for entry in entries if entry.get("kind") == "run"]
    notes = [entry for entry in entries if entry.get("kind") == "note"]
    latest_pending = _latest_pending_session(sessions)
    latest_meta = values.get(_latest_path(project_root), {})
    missing_references = []
    def referenced(key: str, kind: str) -> dict | None:
        identity = latest_meta.get(key)
        if identity is None:
            return None
        if not isinstance(identity, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,200}', identity):
            raise ValueError('state_id_invalid')
        path = _session_path(project_root, identity) if kind == 'session' else _run_path(project_root, identity)
        result = _status_read_json(path, project_root)
        if result is None:
            missing_references.append(key)
        return result
    active_run = referenced('active_run_id', 'run')
    if active_run is not None and str(active_run.get("status")) != "running":
        active_run = None
    latest_run = referenced('latest_run_id', 'run')
    recent_finished_runs = [
        entry for entry in reversed(runs) if str(entry.get("status")) in {"completed", "failed", "aborted"}
    ]
    latest = referenced('latest_session_id', 'session')
    if latest is None and not latest_meta.get('latest_session_id') and _latest_path(project_root).name not in missing:
        latest = entries[-1] if entries else None
    git_scope = _git_scope_snapshot(project_root)
    pipeline_history_run_count = _status_pipeline_run_count(project_root)
    display_run_count = len(runs) + pipeline_history_run_count
    lines = [f"OMC state: {project_root}"]
    if missing:
        lines.append('- 상태 일부 없음: ' + ', '.join(missing) + ' (관련 상태 확인 불가)')
    if lifecycle_frozen:
        lines.append('- lifecycle: FROZEN (읽기 전용; 만료 작업 기록 보존)')
        lines.append('- recovery: 명시적 retire-expired-work 후 별도 새 작업 등록; 이전 작업 완료·승인 아님')
    elif lifecycle_unknown:
        lines.append('- lifecycle: 확인 불가 (완료 영수증과 Git 확인 필요; 해제 아님)')
    memory_available = _memory_path(project_root).name not in missing
    latest_available = _latest_path(project_root).name not in missing
    lines.append(f"- memory entries: {len(entries) if memory_available else '확인 불가'}")
    lines.append(f"- sessions: {len(sessions) if memory_available else '확인 불가'}")
    lines.append(f"- runs: {display_run_count if memory_available else '확인 불가'}")
    if pipeline_history_run_count:
        lines.append(f"- pipeline_history_runs(.omc/runs): {pipeline_history_run_count}")
    lines.append(f"- notes: {len(notes) if memory_available else '확인 불가'}")
    if 'latest_session_id' in missing_references:
        lines.append('- latest: 확인 불가 (참조된 세션 파일 없음)')
    elif latest:
        lines.append(f"- latest: {_entry_summary(latest)}")
        latest_lifecycle = dict(latest.get("lifecycle", {}))
        if latest_lifecycle.get("reason"):
            lines.append(f"- latest_session_reason: {_excerpt(str(latest_lifecycle.get('reason', '')), 140)}")
            if latest_lifecycle.get("status") == "active":
                lines.append("- latest_session_note: 정리 필요")
    policy = values.get(_policy_path(project_root), {})
    lines.append(f"- latest_session_id: {latest_meta.get('latest_session_id') if latest_available else '확인 불가'}")
    lines.append(f"- latest_confirmed_session_id: {latest_meta.get('latest_confirmed_session_id') if latest_available else '확인 불가'}")
    lines.append(f"- latest_pending_session_id: {latest_pending.get('session_id') if latest_pending else ('None' if memory_available else '확인 불가')}")
    lines.append(f"- latest_pending_request: {_excerpt(str(latest_pending.get('request', '')), 120) if latest_pending else ('None' if memory_available else '확인 불가')}")
    lines.append(f"- active_run_id: {latest_meta.get('active_run_id') if latest_available else '확인 불가'}")
    lines.append(f"- latest_run_id: {latest_meta.get('latest_run_id') if latest_available else '확인 불가'}")
    if active_run:
        lines.append(f"- active_run: `{active_run.get('command_name', '')}` ({active_run.get('status', '')})")
    elif latest_run:
        lines.append(f"- latest_run: `{latest_run.get('command_name', '')}` ({latest_run.get('status', '')})")
    if 'active_run_id' in missing_references or 'latest_run_id' in missing_references:
        lines.append('- 참조 실행: 확인 불가 (실행 파일 없음)')
    if recent_finished_runs:
        lines.append(f"- recent_runs: {_format_recent_runs_bucket(recent_finished_runs)}")
    lines.append(f"- enforce_confirm: {policy.get('enforce_confirm', '확인 불가')}")
    try:
        import omc_skill_effectiveness_cohort as cohort

        config = _status_read_json(cohort.config_path(project_root), project_root)
        if config is None:
            cohort_status = {'state': 'DISABLED'}
        else:
            config = cohort._validate_config_data(config)
            ledger = _status_read_json(cohort.ledger_path(project_root), project_root, jsonl=True)
            events = cohort._validate_event_lines(config, ledger or [])
            cohort_status = {
                'state': 'ENABLED',
                'enrollment_source': config.get('enrollment_source', 'manual'),
                'eligible_candidates': sum(event['event_type'] == 'candidate' for event in events),
            }
        if cohort_status["state"] == "ENABLED":
            lines.append(
                "- skill_cohort: ENABLED "
                f"({cohort_status['enrollment_source']}), eligible_candidates: "
                f"{cohort_status['eligible_candidates']}"
            )
        elif cohort_status["state"] == "INTEGRITY_INVALID":
            lines.append(
                "- skill_cohort: INTEGRITY_INVALID "
                f"({cohort_status['reason_code']})"
            )
        else:
            lines.append("- skill_cohort: DISABLED")
    except Exception:
        lines.append("- skill_cohort: INTEGRITY_INVALID (status_unavailable)")
    lines.append("- readiness: unverified")
    lines.append(
        "- readiness_reason: authoritative install audit is intentionally deferred"
    )
    readiness_script = shlex.quote(
        str((project_root / "scripts" / "omc.py").resolve())
    )
    readiness_target = shlex.quote(str(project_root.resolve()))
    lines.append(
        f"- readiness_command: python3 {readiness_script} version --target "
        f"{readiness_target}"
    )
    if git_scope is None:
        lines.append('- Git 상태: 확인 불가')
    else:
        lines.append(f"- Git staged: {_format_scope_bucket(git_scope['staged'])}")
        lines.append(f"- Git unstaged: {_format_scope_bucket(git_scope['unstaged'])}")
        lines.append(f"- .omc 실행 아티팩트: {_format_scope_bucket(git_scope['omc_artifacts'])}")
        lines.append(f"- Git untracked: {_format_scope_bucket(git_scope['untracked'])}")
    lines.append('- 요청 범위: 미확인 (Git 상태만으로 승인 범위를 판단하지 않음)')
    lines.append(f"- summary: {_summary_path(project_root)}")
    lines.append(f"- notepad: {_notepad_path(project_root)}")
    lines.append(f"- project-memory: {_memory_path(project_root)}")
    lines.append(f"- sessions-dir: {_sessions_dir(project_root)}")
    return "\n".join(lines)


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Persist and compact OMC-style project state.")
    sub = ap.add_subparsers(dest="command", required=True)
    if sys.argv[1:2] == ["verification"]:
        import omc_verification
        omc_verification.register(sub)
    else:
        sub.add_parser("verification", help="Record or inspect local verification notes.")

    init = sub.add_parser("init", help="Create the .omc state tree.")
    init.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    init.add_argument("--force", action="store_true", help="Rebuild derived files.")

    record = sub.add_parser("record", help="Record a prompt/session entry.")
    record.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    record.add_argument("--mode", required=True, help="OMC mode name.")
    record.add_argument("--title", required=True, help="Mode title.")
    record.add_argument("--request", required=True, help="Request text.")
    record.add_argument("--roles", required=True, help="Comma-separated role ids.")
    record.add_argument("--work-class", choices=sorted(_COMPLETION_WORK_CLASSES))
    record.add_argument("--completion-action", choices=["start", "continue", "preserve", "preserve-if-present"])
    record.add_argument("--work-id")
    record.add_argument("--prompt-path", type=str, default=None, help="Prompt output path.")
    record.add_argument("--base", action="append", default=[], help="Base prompt path(s).")
    record.add_argument("--team", action="append", default=[], help="Team file path(s).")
    record.add_argument("--confirm", action="store_true", help="Record the session as already confirmed/active.")
    record.add_argument(
        "--confirmation-source",
        type=str,
        default=None,
        help="Optional confirmation source label when --confirm is used.",
    )
    record.add_argument("--keep", type=int, default=80, help="Maximum stored entries.")

    sync_session = sub.add_parser("sync-session", help="Record a skill-driven session as confirmed/active.")
    sync_session.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    sync_session.add_argument("--mode", required=True, help="OMC mode name.")
    sync_session.add_argument("--title", required=True, help="Mode title.")
    sync_session.add_argument("--request", required=True, help="Request text.")
    sync_session.add_argument("--roles", required=True, help="Comma-separated role ids.")
    sync_session.add_argument("--work-class", choices=sorted(_COMPLETION_WORK_CLASSES))
    sync_session.add_argument("--completion-action", choices=["start", "continue", "preserve", "preserve-if-present"])
    sync_session.add_argument("--work-id")
    sync_session.add_argument("--prompt-path", type=str, default=None, help="Prompt output path.")
    sync_session.add_argument("--base", action="append", default=[], help="Base prompt path(s).")
    sync_session.add_argument("--team", action="append", default=[], help="Team file path(s).")
    sync_session.add_argument("--keep", type=int, default=80, help="Maximum stored entries.")

    note = sub.add_parser("note", help="Append a persistent note.")
    note.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    note.add_argument("--kind", default="note", help="Note kind label.")
    note.add_argument("--text", required=True, help="Note text.")
    note.add_argument("--keep", type=int, default=80, help="Maximum stored entries.")

    compact = sub.add_parser("compact", help="Prune history and rewrite the notepad.")
    compact.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    compact.add_argument("--keep", type=int, default=25, help="Entries to preserve.")

    status_cmd = sub.add_parser("status", help="Show current state summary.")
    status_cmd.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    status_cmd.add_argument("--resume", action="store_true", help="Show WIP, ledger and Git status together, read-only.")
    status_cmd.add_argument("--superpowers-ledger", type=Path, help="Explicit Superpowers progress.md path within the repository.")
    status_cmd.add_argument("--expected-plan", type=Path, help="Expected plan path, relative to --target or absolute.")

    complete = sub.add_parser("complete", help="Record a verified receipt for the latest commit.")
    complete.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")

    capture_start = sub.add_parser("capture-start", help="Freeze a commit capture verification plan.")
    capture_start.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    capture_start.add_argument("--verification-plan", type=Path, required=True)

    capture_verify = sub.add_parser("capture-verify", help="Run the frozen capture verification plan.")
    capture_verify.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")

    capture_finish = sub.add_parser("capture-finish", help="Finalize a commit capture rehearsal.")
    capture_finish.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    capture_finish.add_argument(
        "--outcome",
        required=True,
        choices=["accepted", "correction_required", "abandoned"],
    )
    capture_finish.add_argument("--correction-file", type=Path, default=None)

    capture_status_cmd = sub.add_parser("capture-status", help="Show fail-closed capture status JSON.")
    capture_status_cmd.add_argument("--session-id")
    capture_status_cmd.add_argument("--commit", help="Full Git commit ID for a local receipt lookup.")
    capture_status_cmd.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")

    confirm = sub.add_parser("confirm", help="Mark the latest or a specific session as confirmed.")
    confirm.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    confirm.add_argument("--session-id", type=str, default=None, help="Specific session id to confirm.")

    session_status_cmd = sub.add_parser("session-status", help="Update session lifecycle status.")
    session_status_cmd.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    session_status_cmd.add_argument("--status", required=True, choices=["active", "waiting_input", "blocked", "superseded"])
    session_status_cmd.add_argument("--session-id", type=str, default=None, help="Specific session id to update.")
    session_status_cmd.add_argument("--reason", type=str, default=None, help="Short status reason.")
    session_status_cmd.add_argument("--superseded-by", type=str, default=None, help="Newer session id when superseded.")

    decision_open = sub.add_parser("decision-open", help="Open an advisory local-commit decision.")
    decision_open.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    decision_open.add_argument("--decision-id", required=True)
    decision_open.add_argument("--action", required=True)
    decision_open.add_argument("--options-json", required=True, help="JSON array of id/aliases/value options.")
    decision_open.add_argument("--ttl-seconds", type=int, default=1800)

    decision_resolve = sub.add_parser("decision-resolve", help="Resolve the current advisory decision.")
    decision_resolve.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    decision_resolve.add_argument("--response", required=True)

    decision_consume = sub.add_parser("decision-consume", help="Consume an acknowledged local-commit decision.")
    decision_consume.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    decision_consume.add_argument("--decision-id", required=True)
    decision_consume.add_argument(
        "--receipt-output",
        type=Path,
        default=None,
        help="Required for mission_accept; persists an immutable JSON receipt.",
    )
    decision_consume_current = sub.add_parser(
        "decision-consume-current",
        help="Consume the pre-commit-authorized local decision after commit.",
    )
    decision_consume_current.add_argument(
        "--target", type=Path, default=Path.cwd(), help="Target repository root."
    )

    run_start = sub.add_parser("run-start", help="Mark a guarded command as running.")
    run_start.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    run_start.add_argument("--command-name", dest="command_name", required=True, help="Human-readable command name.")
    run_start.add_argument("--summary", default=None, help="Short description for the run.")

    run_update = sub.add_parser("run-update", help="Update active run progress.")
    run_update.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    run_update.add_argument("--run-id", required=True, help="Run id to update.")
    run_update.add_argument("--phase", default=None, help="Current phase label.")
    run_update.add_argument("--message", default=None, help="Progress message.")
    run_update.add_argument("--metrics-json", default=None, help="JSON object string for metrics.")

    run_finish = sub.add_parser("run-finish", help="Mark a guarded command as completed/failed.")
    run_finish.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    run_finish.add_argument("--run-id", required=True, help="Run id to finish.")
    run_finish.add_argument("--status", required=True, choices=["completed", "failed", "aborted"], help="Final run status.")
    run_finish.add_argument("--message", default=None, help="Final result message.")
    run_finish.add_argument("--result-json", default=None, help="JSON object string for result payload.")

    return ap


def main() -> int:
    ap = _parser()
    args = ap.parse_args()

    if args.command == "verification":
        import omc_verification
        return omc_verification.run(args, _status_read_bytes)

    if args.command == "init":
        init_state(omc_utils.project_root(args.target), force=bool(args.force))
        print(f"Initialized: {_omc_root(omc_utils.project_root(args.target))}")
        return 0

    if args.command == "record":
        record_session(
            omc_utils.project_root(args.target),
            mode=args.mode,
            title=args.title,
            request=args.request,
            role_ids=[x.strip() for x in args.roles.split(",") if x.strip()],
            work_class=args.work_class,
            completion_action=args.completion_action,
            work_id=args.work_id,
            prompt_path=args.prompt_path,
            base_paths=[str(p) for p in args.base],
            team_paths=[str(p) for p in args.team],
            confirmed=bool(args.confirm),
            confirmation_source=(args.confirmation_source or "state.record") if args.confirm else None,
            keep_entries=int(args.keep),
        )
        print(status(omc_utils.project_root(args.target)))
        return 0

    if args.command == "sync-session":
        record_session(
            omc_utils.project_root(args.target),
            mode=args.mode,
            title=args.title,
            request=args.request,
            role_ids=[x.strip() for x in args.roles.split(",") if x.strip()],
            work_class=args.work_class,
            completion_action=args.completion_action,
            work_id=args.work_id,
            prompt_path=args.prompt_path,
            base_paths=[str(p) for p in args.base],
            team_paths=[str(p) for p in args.team],
            confirmed=True,
            confirmation_source="skill_sync",
            keep_entries=int(args.keep),
        )
        print(status(omc_utils.project_root(args.target)))
        return 0

    if args.command == "note":
        append_note(
            omc_utils.project_root(args.target),
            note_kind=args.kind,
            text=args.text,
            keep_entries=int(args.keep),
        )
        print(status(omc_utils.project_root(args.target)))
        return 0

    if args.command == "compact":
        result = compact_state(omc_utils.project_root(args.target), keep_entries=int(args.keep))
        print(f"Compacted to {result['kept_entries']} entries: {result['notepad']}")
        return 0

    if args.command == "status":
        if args.expected_plan is not None and (not args.resume or args.superpowers_ledger is None):
            ap.error("--expected-plan requires --resume and --superpowers-ledger")
        if args.resume:
            return _print_resume_status(
                args.target.resolve(), args.superpowers_ledger, expected_plan=args.expected_plan,
            )
        if args.superpowers_ledger is not None:
            report = superpowers_ledger_status(args.target.resolve(), args.superpowers_ledger)
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return _LEDGER_EXIT_CODES[report["status"]]
        print(status(omc_utils.project_root(args.target)))
        return 0

    if args.command == "complete":
        try:
            result = record_completion_receipt(omc_utils.project_root(args.target))
        except (OSError, ValueError, TypeError, UnicodeError):
            result = {'status': 'error', 'reason': 'completion record collection failed',
                      'reason_code': 'completion_collection_failed'}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if result['status'] == 'error' else 0

    if args.command in {"capture-start", "capture-verify", "capture-finish"}:
        try:
            project_root = omc_utils.project_root(args.target)
            if args.command == "capture-start":
                result = start_capture(project_root, args.verification_plan)
            elif args.command == "capture-verify":
                result = verify_capture(project_root)
            else:
                result = finish_capture(
                    project_root,
                    outcome=args.outcome,
                    correction_file=args.correction_file,
                )
        except (
            AttributeError,
            KeyError,
            OSError,
            TypeError,
            ValueError,
            json.JSONDecodeError,
            UnicodeDecodeError,
        ) as error:
            print(json.dumps({"status": "BLOCKED", "reason": str(error)}, ensure_ascii=False))
            return 2
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        return 0

    if args.command == "capture-status":
        if args.commit is not None or args.session_id is not None:
            result = completion_lookup(args.target.resolve(), args.session_id or "", args.commit or "")
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return {"MATCH": 0, "MISMATCH": 1, "NO_RECORD": 1, "UNKNOWN": 2}[result["status"]]
        result = capture_status(omc_utils.project_root(args.target))
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        return 2 if result.get("status") == "BLOCKED" else 0

    if args.command == "confirm":
        session = confirm_session(omc_utils.project_root(args.target), session_id=args.session_id)
        print(f"Confirmed session: {session.get('session_id')}")
        print(status(omc_utils.project_root(args.target)))
        return 0

    if args.command == "session-status":
        session = set_session_status(
            omc_utils.project_root(args.target),
            status=args.status,
            session_id=args.session_id,
            reason=args.reason,
            superseded_by=args.superseded_by,
        )
        print(f"Updated session: {session.get('session_id')} status={session.get('lifecycle', {}).get('status')}")
        print(status(omc_utils.project_root(args.target)))
        return 0

    if args.command == "decision-open":
        try:
            options = json.loads(args.options_json)
            if not isinstance(options, list):
                raise ValueError("options_json must be a JSON array")
            decision = open_pending_decision(
                omc_utils.project_root(args.target),
                decision_id=args.decision_id,
                action=args.action,
                options=options,
                ttl_seconds=int(args.ttl_seconds),
            )
        except (json.JSONDecodeError, OSError, TypeError, ValueError) as exc:
            print(json.dumps({"opened": False, "reason": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps({"opened": True, **decision}, ensure_ascii=False))
        return 0

    if args.command == "decision-resolve":
        try:
            result = resolve_pending_decision(
                omc_utils.project_root(args.target), response=args.response
            )
        except (OSError, ValueError) as exc:
            result = {"resolved": False, "reason": str(exc)}
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result.get("resolved") is True else 2

    if args.command == "decision-consume":
        try:
            result = consume_pending_decision(
                omc_utils.project_root(args.target),
                decision_id=args.decision_id,
                receipt_output=args.receipt_output,
            )
        except (OSError, ValueError) as exc:
            result = {"consumed": False, "reason": str(exc)}
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result.get("consumed") is True else 2

    if args.command == "decision-consume-current":
        try:
            result = consume_current_pending_decision(
                omc_utils.project_root(args.target)
            )
        except (OSError, ValueError) as exc:
            result = {"consumed": False, "reason": str(exc)}
        print(json.dumps(result, ensure_ascii=False))
        if result.get("consumed") is True:
            return 0
        return 0 if result.get("reason") == "no_acknowledged_decision" else 2

    if args.command == "run-start":
        run = start_run(omc_utils.project_root(args.target), command_name=args.command_name, summary=args.summary)
        print(run["run_id"])
        return 0

    if args.command == "run-update":
        metrics = json.loads(args.metrics_json) if args.metrics_json else None
        run = update_run(
            omc_utils.project_root(args.target),
            run_id=args.run_id,
            phase=args.phase,
            message=args.message,
            metrics=metrics,
        )
        print(f"Updated run: {run.get('run_id')} phase={run.get('phase')}")
        return 0

    if args.command == "run-finish":
        result = json.loads(args.result_json) if args.result_json else None
        run = finish_run(
            omc_utils.project_root(args.target),
            run_id=args.run_id,
            status=args.status,
            message=args.message,
            result=result,
        )
        print(f"Finished run: {run.get('run_id')} status={run.get('status')}")
        return 0

    raise SystemExit(f"Unknown command: {args.command}")


# ---------------------------------------------------------------------------
# 공개 API — omc_guard.py / omc_hooks.py 등 외부 모듈용
# private(_) 함수를 직접 호출하지 말고 여기서 정의된 함수를 사용하세요.
# ---------------------------------------------------------------------------

def read_latest(project_root: Path) -> dict:
    """최신 세션 메타(latest.json)를 반환합니다."""
    init_state(project_root)
    return _read_json(
        _latest_path(project_root),
        {"version": 1, "latest_session_id": None, "latest_confirmed_session_id": None},
    )


def read_policy(project_root: Path) -> dict:
    """policy.json을 반환합니다."""
    return _read_json(_policy_path(project_root), {})


def read_hooks(project_root: Path) -> dict:
    """hooks.json을 반환합니다."""
    init_state(project_root)
    return _read_json(
        _hooks_path(project_root),
        {"version": 1, "hooks": {}},
    )


def read_memory(project_root: Path) -> dict:
    """memory.json을 반환합니다."""
    return _read_json(
        _memory_path(project_root),
        {"version": 1, "created_at": _iso_now(), "updated_at": _iso_now(), "entries": []},
    )


def get_compact_dir(project_root: Path) -> Path:
    """compact 스냅샷 저장 디렉토리를 반환합니다."""
    return _compact_dir(project_root)


def make_slug_now() -> str:
    """현재 시각 기반 슬러그를 반환합니다."""
    return _slug_now()


def refresh_notepad(project_root: Path) -> Path:
    """notepad.md를 재생성하고 경로를 반환합니다."""
    _rewrite_notepad(project_root)
    return _notepad_path(project_root)


def get_session_entries(project_root: Path) -> list:
    """memory.json의 세션 엔트리 목록을 반환합니다."""
    return _session_entries(project_root)


if __name__ == "__main__":
    raise SystemExit(main())
