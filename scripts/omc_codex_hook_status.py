"""Read the local Codex runtime's trust verdict for OMC project hooks."""
from __future__ import annotations

import json
import os
import select
import shutil
import subprocess
import time
from pathlib import Path

from omc_hook_contract import _notice_group, _task_goal_groups


def _codex_hook_response(codex: str, root: Path) -> object:
    """Query the local Codex runtime without starting a chat or approving hooks."""
    with subprocess.Popen(
        [codex, "app-server", "--listen", "stdio://"], cwd=root,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    ) as server:
        deadline = time.monotonic() + 3
        pending = bytearray()

        def send(message: dict) -> None:
            server.stdin.write(json.dumps(message).encode() + b"\n")
            server.stdin.flush()

        def receive(request_id: int) -> dict:
            while time.monotonic() < deadline:
                line, newline, remainder = pending.partition(b"\n")
                if newline:
                    pending[:] = remainder
                    message = json.loads(line)
                    if isinstance(message, dict) and message.get("id") == request_id and "method" not in message:
                        return message
                    continue
                if not select.select([server.stdout], [], [], max(0, deadline - time.monotonic()))[0]:
                    break
                chunk = os.read(server.stdout.fileno(), 65536)
                if not chunk or len(pending) + len(chunk) > 2 * 1024 * 1024:
                    break
                pending.extend(chunk)
            return {}

        try:
            send({"id": 1, "method": "initialize", "params": {
                "clientInfo": {"name": "omc-hook-status", "version": "1"},
                "capabilities": {"experimentalApi": True},
            }})
            if "result" not in receive(1):
                return None
            send({"method": "initialized"})
            send({"id": 2, "method": "hooks/list", "params": {"cwds": [str(root)]}})
            return receive(2).get("result")
        finally:
            server.stdin.close()
            try:
                server.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                server.kill()


def codex_hook_status(root: Path, *, wip_notice: bool, task_goal: bool) -> dict[str, str]:
    status = {"wip": "꺼짐", "task_goal": "꺼짐"}
    expected: dict[str, list[tuple[str, dict]]] = {}
    if wip_notice:
        expected["wip"] = [("sessionStart", _notice_group(root))]
    if task_goal:
        groups = _task_goal_groups(root)
        expected["task_goal"] = [("sessionStart", groups["SessionStart"]),
                                 ("userPromptSubmit", groups["UserPromptSubmit"])]
    if not expected:
        return status
    unavailable = "등록됨 · 신뢰 확인 불가 (Codex 설정 → Hooks에서 확인)"
    status.update(dict.fromkeys(expected, unavailable))
    # OMC's installed hook commands contain the canonical worktree path.
    codex = shutil.which("codex")
    if not codex:
        return status
    try:
        response = _codex_hook_response(os.path.abspath(codex), root)
    except (OSError, ValueError):
        return status
    entries = response.get("data") if isinstance(response, dict) else None
    if not isinstance(entries, list) or len(entries) != 1:
        return status
    entry = entries[0]
    if not isinstance(entry, dict) or entry.get("cwd") != str(root) or not isinstance(entry.get("hooks"), list):
        return status
    project_hooks = [hook for hook in entry["hooks"] if isinstance(hook, dict)
                     and hook.get("source") == "project"
                     and hook.get("sourcePath") == str(root / ".codex/hooks.json")
                     and hook.get("handlerType") == "command"]
    for feature, definitions in expected.items():
        matches = []
        for event, group in definitions:
            matching = [hook for hook in project_hooks if hook.get("eventName") == event
                        and hook.get("matcher") == group.get("matcher")
                        and hook.get("command") == group["hooks"][0]["command"]]
            matches.append(matching[0] if len(matching) == 1 else {})
        if any(hook.get("trustStatus") in ("untrusted", "modified") for hook in matches):
            status[feature] = "등록됨 · 신뢰 필요 (Codex 설정 → Hooks)"
        elif all(hook.get("trustStatus") == "trusted" and type(hook.get("enabled")) is bool for hook in matches):
            status[feature] = ("등록됨 · 신뢰됨" if all(hook["enabled"] for hook in matches)
                               else "등록됨 · Codex에서 꺼짐")
    return status
