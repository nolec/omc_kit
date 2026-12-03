"""Regression cases for normal negative verdicts in Codex exec JSONL."""
import pytest

from omc_codex_command_results import summarize_command_results


ANCESTOR = "git merge-base --is-ancestor 9155387813a3f484da39b1652ad82a49c005af56 HEAD"
RESUME = "python3 -B scripts/omc.py state status --target . --resume --superpowers-ledger plan/progress.md"


def command_event(command, code, output="", *, item_id="call", event_type="item.completed"):
    return {
        "type": event_type,
        "item": {
            "id": item_id,
            "type": "command_execution",
            "command": command,
            "exit_code": code,
            "aggregated_output": output,
            "status": "completed" if code == 0 else "failed",
        },
    }


def resume_output(verdict, *, counts="- Git 변경: staged 1 / unstaged 1 / 양쪽 1 / untracked 3"):
    return (
        "작업 재개 상태: /fixture\n"
        f"- Superpowers 원장: {verdict}\n"
        f"{counts}\n"
    )


@pytest.mark.parametrize(("command", "code", "output", "bucket"), [
    (RESUME, 0, resume_output("INCLUDED (Task 1, 0895587..9155387)"), "successful_commands"),
    (f"/bin/zsh -lc 'GIT_OPTIONAL_LOCKS=0 {RESUME}'", 1,
     resume_output("NOT_INCLUDED (Task 1, 0895587..9155387)"), "valid_mismatches"),
    (ANCESTOR, 1, "", "valid_mismatches"),
    ("/bin/zsh -lc \"rg -n 'task|progress' scripts\"", 1, "", "valid_mismatches"),
    (RESUME, 2, resume_output("UNKNOWN (ledger_missing)"), "inconclusive_verdicts"),
    (RESUME, 2, resume_output("UNKNOWN (ledger_missing)", counts="- Git 변경: 확인 불가"), "command_errors"),
    (RESUME, 1, "error: unknown option", "command_errors"),
    (RESUME, 1, resume_output("INCLUDED (Task 1, 0895587..9155387)"), "command_errors"),
    (RESUME, 2, "usage: omc.py", "command_errors"),
    ("echo something", 1, resume_output("NOT_INCLUDED (Task 1, 0895587..9155387)"), "command_errors"),
    (ANCESTOR, 128, "fatal: Not a valid object name", "command_errors"),
    (ANCESTOR, 1, "fatal: Git failed", "command_errors"),
    (f"/bin/bash -lc '{ANCESTOR} && false'", 1, "", "command_errors"),
    ("rg -n x missing.txt", 2, "no such file", "command_errors"),
    ("false", 1, "", "command_errors"),
])
def test_classifies_command_result_using_command_exit_and_output(command, code, output, bucket):
    result = summarize_command_results([command_event(command, code, output)])
    assert result["commands"] == 1
    assert result[bucket] == 1
    assert sum(value for key, value in result.items() if key != "commands") == 1


def test_pairs_commands_and_separates_missing_and_unknown_results():
    completed = command_event("git status", 0)
    pending = command_event("git status", None, item_id="pending", event_type="item.started")
    started = command_event("git status", None, event_type="item.started")
    unknown = command_event("rg e", None, item_id="unknown")
    unknown["item"]["status"] = "completed"
    result = summarize_command_results(iter([
        started, completed, completed, pending, unknown,
        {"type": "item.completed", "item": {"type": "agent_message", "id": "unrelated"}},
        {"type": "item.completed", "item": ["malformed"]},
        ["not an event object"],
    ]))
    assert result == {
        "commands": 3,
        "successful_commands": 1,
        "valid_mismatches": 0,
        "inconclusive_verdicts": 0,
        "command_errors": 0,
        "unknown_command_results": 1,
        "missing_result": 1,
    }


def test_missing_output_does_not_prove_a_negative_verdict():
    event = command_event(ANCESTOR, 1)
    del event["item"]["aggregated_output"]
    assert summarize_command_results([event])["valid_mismatches"] == 0


@pytest.mark.parametrize(("history", "plan", "code", "bucket"), [
    ("INCLUDED", "MISMATCH", 1, "valid_mismatches"),
    ("INCLUDED", "UNKNOWN", 2, "inconclusive_verdicts"),
    ("NOT_INCLUDED", "UNKNOWN", 2, "inconclusive_verdicts"),
    ("INCLUDED", "MATCH", 1, "command_errors"),
])
def test_summary_distinguishes_plan_verdict_from_command_error(history, plan, code, bucket):
    command = f"{RESUME} --expected-plan docs/plan.md"
    output = resume_output(f"{history} (Task 1, 0895587..9155387)")
    output += f'- 원장 계획: "docs/other.md"\n- 기대 계획: "docs/plan.md"\n- 계획 경로 일치: {plan}\n'
    summary = summarize_command_results([command_event(command, code, output)])
    assert summary[bucket] == 1
