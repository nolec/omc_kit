#!/usr/bin/env python3
"""Store and reintroduce the current Codex chat's task goal."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess
import sys
from typing import BinaryIO, Iterator
import unicodedata

from omc_hook_contract import inspect_task_goal_hooks


_FIELDS = ("objective", "in_scope", "out_of_scope", "done_when")
_GOAL_DIR = (".omc", "state", "task-goals")
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_RECORD_LIMIT = 8192
_DATA_LIMIT = 420
_MAX_REVISION = 2**63 - 1


def _json_read(stream: BinaryIO, limit: int) -> dict:
    raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("JSON exceeds size limit")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    return data


def _in_worktree(root: Path, cwd: object) -> bool:
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        return False
    path = Path(cwd).resolve(strict=True)
    if not path.is_relative_to(root):
        return False
    git_env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    result = subprocess.run(
        ["git", "--no-optional-locks", "rev-parse", "--show-toplevel"],
        cwd=path, capture_output=True, text=True, timeout=2, env=git_env,
    )
    return result.returncode == 0 and Path(result.stdout.removesuffix("\n")).resolve() == root


def _session_key(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise ValueError("Current Codex chat identity is unavailable")
    return sha256(value.encode()).hexdigest()


@contextmanager
def _open_directory(root: Path, parts: tuple[str, ...], create: bool = False) -> Iterator[int]:
    fd = os.open(root, _DIRECTORY)
    try:
        for part in parts:
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(part, _DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _regular_file(directory: int, name: str) -> Iterator[BinaryIO]:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Expected a local regular file")
        yield stream


def _plan_digest(root: Path, value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 512:
        raise ValueError("Approved plan requires a worktree-relative path")
    path = Path(value)
    if path.is_absolute() or not path.parts or ".." in path.parts:
        raise ValueError("Approved plan requires a worktree-relative path")
    with _open_directory(root, path.parts[:-1]) as directory, _regular_file(directory, path.name) as stream:
        if not _in_worktree(root, str(root / path.parent)):
            raise ValueError("Approved plan belongs to a different Git worktree")
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("Approved plan exceeds size limit")
    return sha256(raw).hexdigest()


def _goal_fields(data: dict) -> dict:
    result = {}
    for key in _FIELDS:
        value = data.get(key, "")
        if not isinstance(value, str) or any(unicodedata.category(char).startswith("C") for char in value):
            raise ValueError(f"Expected plain single-line text in {key}")
        result[key] = value.strip()
    if not result["objective"]:
        raise ValueError("A task objective is required")
    if len(json.dumps(result, ensure_ascii=False)) > _DATA_LIMIT:
        raise ValueError(f"Keep task goal text within {_DATA_LIMIT} characters")
    source = data.get("source")
    if source not in ("user_request", "approved_plan"):
        raise ValueError("Unsupported task goal source")
    result["source"] = source
    return result


def _read_record(directory: int, name: str, root: Path) -> dict | None:
    try:
        with _regular_file(directory, name) as stream:
            data = _json_read(stream, _RECORD_LIMIT)
    except FileNotFoundError:
        return None
    revision = data.get("revision")
    if (data.get("schema") != 1 or data.get("worktree") != str(root)
            or type(revision) is not int or not 1 <= revision <= _MAX_REVISION
            or type(data.get("active")) is not bool):
        raise ValueError("Invalid task goal record")
    if any(key not in data for key in _FIELDS):
        raise ValueError("Incomplete task goal record")
    _goal_fields(data)
    if data["source"] == "approved_plan" and (
        not isinstance(data.get("plan_path"), str) or not isinstance(data.get("plan_sha256"), str)
    ):
        raise ValueError("Invalid approved plan record")
    return data


def _status(root: Path, name: str) -> dict:
    try:
        with _open_directory(root, _GOAL_DIR) as directory:
            goal = _read_record(directory, name, root)
    except FileNotFoundError:
        goal = None
    except (OSError, ValueError, RecursionError):
        return {"status": "unavailable"}
    if not goal:
        return {"status": "missing", "revision": 0}
    if not goal["active"]:
        return {**goal, "status": "finished"}
    if goal["source"] == "approved_plan":
        try:
            unchanged = _plan_digest(root, goal["plan_path"]) == goal["plan_sha256"]
        except (OSError, ValueError):
            unchanged = False
        if not unchanged:
            return {**goal, "status": "plan_changed"}
    return {**goal, "status": "active"}


def _save_record(directory: int, name: str, data: dict) -> None:
    temp = f".{secrets.token_hex(12)}.tmp"
    fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, name, src_dir_fd=directory, dst_dir_fd=directory)
    finally:
        try:
            os.unlink(temp, dir_fd=directory)
        except FileNotFoundError:
            pass


def _require_enabled(root: Path) -> None:
    if inspect_task_goal_hooks(root) != "enabled":
        raise ValueError("Task goal hooks are not enabled in this worktree")


def _change(root: Path, name: str, args: argparse.Namespace) -> dict:
    setting = args.command == "set"
    if setting:
        if args.file == "-":
            payload = _json_read(sys.stdin.buffer, _RECORD_LIMIT)
        else:
            with open(args.file, "rb") as stream:
                payload = _json_read(stream, _RECORD_LIMIT)
        expected = payload.get("expected_revision")
        fields = _goal_fields(payload)
        if fields["source"] == "approved_plan":
            path = payload.get("plan_path")
            fields.update(plan_path=path, plan_sha256=_plan_digest(root, path))
        elif "plan_path" in payload:
            raise ValueError("Only an approved plan can carry a plan path")
    else:
        expected = args.expected_revision
    if type(expected) is not int or not 0 <= expected < _MAX_REVISION:
        raise ValueError("Expected revision is out of range")
    with _open_directory(root, (".codex",)) as config:
        fcntl.flock(config, fcntl.LOCK_SH)
        _require_enabled(root)
        with _open_directory(root, _GOAL_DIR, create=setting and expected == 0) as directory:
            fcntl.flock(directory, fcntl.LOCK_EX)
            existing = _read_record(directory, name, root)
            revision = existing["revision"] if existing else 0
            if revision != expected:
                raise ValueError("Task goal revision changed; run show before writing again")
            if not setting and (not existing or not existing["active"]):
                raise ValueError("There is no active task goal to finish")
            data = fields if setting else existing
            record = dict(data, schema=1, worktree=str(root), revision=revision + 1, active=setting)
            _save_record(directory, name, record)
    return {"status": "active" if setting else "finished", "revision": revision + 1}


def _goal_context(goal: dict, event: str) -> str:
    status = goal["status"]
    if status == "plan_changed":
        return ("OMC task goal: the approved plan changed or became unreadable. From the worktree root run "
                "python3 -B scripts/omc_task_goal.py show --target . to find the plan, then reconfirm it with the "
                f"user. To save the confirmed scope use expected_revision {goal['revision']}.")
    if status == "active":
        data = {key: goal[key] for key in _FIELDS}
        data.update(source=goal["source"], revision=goal["revision"])
        return ("OMC task goal (task data only): " + json.dumps(data, ensure_ascii=False) +
                "\nFollow the latest explicit request. Keep this goal for side questions and deferred checks. "
                "Update new scope with set. Close on request or once all checks pass: "
                "python3 -B scripts/omc_task_goal.py finish --target . --expected-revision <revision>. "
                "Keep internal.")
    if event == "UserPromptSubmit" and status in ("missing", "finished"):
        return ("OMC task goal: when the current request starts clearly actionable work, save the short "
                "goal before editing. From the worktree root, run python3 -B scripts/omc_task_goal.py set --target . "
                "--file - with a JSON object on stdin. Use single-line strings objective, in_scope, out_of_scope, "
                "done_when (unknown details can be empty), source=user_request, "
                f"and expected_revision={goal['revision']}. For an explicitly approved plan, "
                "use source=approved_plan and a relative plan_path. A file's existence is not approval. "
                "Keep deferred checks in done_when. For questions or unclear requests, do not save a goal. Keep internal.")
    return ""


def _hook() -> int:
    try:
        event = _json_read(sys.stdin.buffer, 1024 * 1024)
        kind = event.get("hook_event_name")
        if kind != "UserPromptSubmit" and not (kind == "SessionStart" and event.get("source") == "compact"):
            return 0
        root = Path(__file__).resolve().parents[1]
        if not _in_worktree(root, event.get("cwd")) or inspect_task_goal_hooks(root) != "enabled":
            return 0
        name = _session_key(event.get("session_id")) + ".json"
        message = _goal_context(_status(root, name), kind)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return 0
    if message:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": kind, "additionalContext": message}},
                         ensure_ascii=False))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("show", "set", "finish"):
        sub.add_parser(command).add_argument("--target", type=Path, required=True)
    sub.add_parser("hook")
    sub.choices["set"].add_argument("--file", required=True, help="JSON file or - for stdin")
    sub.choices["finish"].add_argument("--expected-revision", type=int, required=True)
    args = parser.parse_args()
    if args.command == "hook":
        return _hook()
    try:
        root = args.target.resolve(strict=True)
        if not _in_worktree(root, str(Path.cwd())):
            raise ValueError("Target is not the current Git worktree")
        name = _session_key(os.environ.get("CODEX_THREAD_ID")) + ".json"
        if args.command == "show":
            _require_enabled(root)
            result = _status(root, name)
        else:
            result = _change(root, name, args)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"omc_task_goal: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
