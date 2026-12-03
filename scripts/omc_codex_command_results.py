"""Summarize shell-command outcomes from one decoded Codex exec JSONL stream."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import PurePosixPath
import re
import shlex

_COMMAND_CATEGORIES = (
    "successful_commands", "valid_mismatches", "inconclusive_verdicts",
    "command_errors", "unknown_command_results",
)
_SHELLS = {"sh", "bash", "zsh"}
_SHELL_SEPARATORS = set(";&|<>()")
_IGNORABLE_ENV = {"GIT_OPTIONAL_LOCKS=0", "PYTHONDONTWRITEBYTECODE=1"}
_COMMIT = re.compile(r"[0-9a-f]{4,64}")
_LEDGER_RANGE = r" \(Task \d+, [0-9a-f]{7,64}\.\.[0-9a-f]{7,64}\)"
_LEDGER_MISMATCH = re.compile(r"- Superpowers 원장: NOT_INCLUDED" + _LEDGER_RANGE)
_LEDGER_CHECKED = re.compile(r"- Superpowers 원장: (?:INCLUDED|NOT_INCLUDED)" + _LEDGER_RANGE)
_LEDGER_UNKNOWN = re.compile(r"- Superpowers 원장: UNKNOWN \([a-z_]+\)")
_GIT_COUNTS = re.compile(r"- Git 변경: staged \d+ / unstaged \d+ / 양쪽 \d+ / untracked \d+")


def _single_command(command: object) -> list[str]:
    """Read one command from the event without executing or expanding shell syntax."""
    if not isinstance(command, str):
        return []
    try:
        outer_argv = shlex.split(command)
        if (len(outer_argv) == 3 and PurePosixPath(outer_argv[0]).name in _SHELLS
                and outer_argv[1] in {"-c", "-lc"}):
            command = outer_argv[2]
        if "\n" in command or "\r" in command:
            return []
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|<>()")
        lexer.whitespace_split = True
        lexer.commenters = ""
        argv = list(lexer)
    except ValueError:
        return []
    if any(token and set(token) <= _SHELL_SEPARATORS for token in argv):
        return []
    while argv and argv[0] in _IGNORABLE_ENV:
        argv.pop(0)
    return argv


def _git_ancestor_check(argv: list[str]) -> bool:
    if not argv or PurePosixPath(argv[0]).name != "git":
        return False
    arguments = argv[1:]
    if arguments[:1] == ["--no-optional-locks"]:
        arguments = arguments[1:]
    return (len(arguments) == 4 and arguments[:2] == ["merge-base", "--is-ancestor"]
            and all(ref == "HEAD" or _COMMIT.fullmatch(ref) is not None for ref in arguments[2:]))


def _resume_check(argv: list[str]) -> bool:
    if not argv or not re.fullmatch(r"python(?:3(?:\.\d+)?)?", PurePosixPath(argv[0]).name):
        return False
    arguments = argv[1:]
    if arguments[:1] == ["-B"]:
        arguments = arguments[1:]
    return (len(arguments) >= 3
            and PurePosixPath(arguments[0]) == PurePosixPath("scripts/omc.py")
            and arguments[1:3] == ["state", "status"]
            and "--resume" in arguments[3:]
            and any(flag == "--superpowers-ledger" or flag.startswith("--superpowers-ledger=")
                    for flag in arguments[3:]))


def _resume_verdict(output: str, pattern: re.Pattern[str]) -> bool:
    lines = output.strip().splitlines()
    return (bool(lines) and lines[0].startswith("작업 재개 상태: ")
            and sum(line.startswith("- Superpowers 원장: ") for line in lines) == 1
            and any(pattern.fullmatch(line) for line in lines)
            and any(_GIT_COUNTS.fullmatch(line) for line in lines))


def _plan_verdict(argv: list[str], output: str, verdict: str) -> bool:
    return (
        any(flag == "--expected-plan" or flag.startswith("--expected-plan=") for flag in argv[1:])
        and f"- 계획 경로 일치: {verdict}" in output.splitlines()
        and _resume_verdict(output, _LEDGER_CHECKED)
    )


def _command_outcome(item: Mapping[str, object]) -> str:
    code = item.get("exit_code")
    status = item.get("status")
    if type(code) is not int:
        return "command_errors" if status == "failed" else "unknown_command_results"
    if code == 0:
        return "command_errors" if status == "failed" else "successful_commands"

    # A nonzero exit is a verdict only when the command and its recorded
    # output match a known contract. Missing output cannot establish one.
    output = item.get("aggregated_output")
    if not isinstance(output, str):
        return "command_errors"
    argv = _single_command(item.get("command"))
    if code == 1:
        ripgrep_query = len(argv) >= 2 and PurePosixPath(argv[0]).name == "rg"
        if (_git_ancestor_check(argv) or ripgrep_query) and not output.strip():
            return "valid_mismatches"
    if _resume_check(argv):
        if code == 1 and (_resume_verdict(output, _LEDGER_MISMATCH) or _plan_verdict(argv, output, "MISMATCH")):
            return "valid_mismatches"
        if code == 2 and (_resume_verdict(output, _LEDGER_UNKNOWN) or _plan_verdict(argv, output, "UNKNOWN")):
            return "inconclusive_verdicts"
    return "command_errors"


def summarize_command_results(events: Iterable[object]) -> dict[str, int]:
    """Count distinct shell calls by item ID and report incomplete evidence separately.

    Pass the decoded events for a single Codex exec run. The caller owns file
    parsing and retention. Only shell command items contribute to the counts.
    """
    started: set[str] = set()
    completed: dict[str, Mapping[str, object]] = {}
    for event in events:
        if not isinstance(event, Mapping):
            continue
        item = event.get("item")
        if not isinstance(item, Mapping) or item.get("type") != "command_execution":
            continue
        item_id = item.get("id")
        if not isinstance(item_id, str) or not item_id:
            continue
        if event.get("type") == "item.started":
            started.add(item_id)
        elif event.get("type") == "item.completed":
            completed[item_id] = item
    counts = Counter(_command_outcome(item) for item in completed.values())
    missing = started.difference(completed)
    return {
        "commands": len(started.union(completed)),
        **{key: counts[key] for key in _COMMAND_CATEGORIES},
        "missing_result": len(missing),
    }
