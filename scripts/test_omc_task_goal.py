import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

import pytest


SCRIPT = Path(__file__).with_name("omc_task_goal.py").resolve()
SESSION = "example-session"
GOAL_DIR = Path(".omc/state/task-goals")
REQUEST = {
    "objective": "모바일 날짜 줄바꿈 수정",
    "in_scope": "날짜 표시 파일",
    "out_of_scope": "공통 컴포넌트",
    "done_when": "모바일에서도 날짜가 한 줄",
    "source": "user_request",
    "expected_revision": 0,
}


def hooks_for(script):
    handler = {"type": "command", "command": f"python3 -B {shlex.quote(str(script))} hook", "timeout": 8}
    return {"hooks": {"UserPromptSubmit": [{"hooks": [handler]}],
                      "SessionStart": [{"matcher": "compact", "hooks": [handler]}]}}


@pytest.fixture
def checkout(tmp_path):
    def make(name):
        root = tmp_path / name
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / "scripts").mkdir()
        (root / ".codex").mkdir()
        (root / ".codex/hooks.json").write_text(json.dumps(hooks_for(root / "scripts" / SCRIPT.name)))
        if SCRIPT.exists():
            (root / "scripts" / SCRIPT.name).write_bytes(SCRIPT.read_bytes())
            (root / "scripts/omc_hook_contract.py").write_bytes(SCRIPT.with_name("omc_hook_contract.py").read_bytes())
        return root
    return make


def invoke(root, *args, session=SESSION, target=None, data=None):
    env = dict(os.environ)
    env.pop("CODEX_THREAD_ID", None)
    if session is not None:
        env["CODEX_THREAD_ID"] = session
    script = root / "scripts" / SCRIPT.name
    if not script.is_file():
        script = SCRIPT
    command = [sys.executable, "-B", str(script), *args]
    if args[0] != "hook":
        command += ["--target", str(target or root)]
    return subprocess.run(command, cwd=root, env=env, input=json.dumps(data), text=True, capture_output=True)


def set_goal(root, data=REQUEST, **options):
    return invoke(root, "set", "--file", "-", data=data, **options)


def show(root, **options):
    result = invoke(root, "show", **options)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def goal_file(root, session=SESSION):
    return root / GOAL_DIR / (hashlib.sha256(session.encode()).hexdigest() + ".json")


def test_goal_is_bound_to_session_and_worktree(checkout):
    root = checkout("one")
    other = checkout("two")
    session = "../../example-session"
    result = set_goal(root, session=session)
    assert result.returncode == 0, result.stderr
    assert show(root, session=session)["objective"] == REQUEST["objective"]
    assert show(root)["status"] == show(other, session=session)["status"] == "missing"
    assert list((root / GOAL_DIR).glob("*.json")) == [goal_file(root, session)]
    assert goal_file(root, session).stat().st_mode & 0o777 == 0o600


def test_goal_rejects_stale_revision_and_invalid_plan(checkout, tmp_path):
    root = checkout("one")
    plan = root / "plan.md"
    plan.write_text("Approved")
    outside = tmp_path / "outside.md"
    outside.write_text("Other worktree plan")
    (root / "link.md").symlink_to(outside)
    payload = dict(REQUEST, source="approved_plan")
    for path in ["../outside.md", str(outside), "link.md"]:
        assert set_goal(root, dict(payload, plan_path=path)).returncode == 1
    assert set_goal(root, dict(payload, plan_path="plan.md")).returncode == 0
    assert set_goal(root, dict(REQUEST, objective="stale writer")).returncode == 1
    assert show(root)["objective"] == REQUEST["objective"]
    plan.write_text("Changed")
    assert show(root)["status"] == "plan_changed"
    assert set_goal(root, dict(REQUEST, expected_revision=1)).returncode == 0


def test_goal_commands_require_enabled_worktree_and_identity(checkout):
    root = checkout("one")
    other = checkout("two")
    assert set_goal(root, target=other).returncode == 1
    assert set_goal(root, session=None).returncode == 1
    assert not (root / GOAL_DIR).exists()
    assert set_goal(root).returncode == 0
    (root / ".codex/hooks.json").write_text('{"hooks":{}}')
    assert invoke(root, "finish", "--expected-revision", "1").returncode == 1
    assert set_goal(root, dict(REQUEST, expected_revision=1)).returncode == 1


def test_goal_keeps_wip_and_handles_missing_or_corrupt_state(checkout):
    root = checkout("one")
    wip = root / ".omc/wip/latest.json"
    wip.parent.mkdir(parents=True)
    wip.write_bytes(b"existing WIP")
    ledger = root / ".omc/previous-ledger.json"
    ledger.write_bytes(b"existing ledger")
    assert show(root)["status"] == "missing"
    assert not (root / GOAL_DIR).exists()
    assert set_goal(root).returncode == 0
    assert invoke(root, "finish", "--expected-revision", "1").returncode == 0
    assert show(root)["status"] == "finished"
    assert show(root)["revision"] == 2
    assert wip.read_bytes() == b"existing WIP"
    assert ledger.read_bytes() == b"existing ledger"
    goal_file(root).write_bytes(b"damaged")
    assert show(root)["status"] == "unavailable"
    assert set_goal(root).returncode == 1


def test_goal_storage_refuses_linked_state_and_record(checkout, tmp_path):
    root = checkout("one")
    (root / ".omc").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    state = root / ".omc/state"
    state.symlink_to(outside)
    assert set_goal(root).returncode == 1
    assert list(outside.iterdir()) == []
    state.unlink()
    assert set_goal(root).returncode == 0
    record = goal_file(root)
    record.unlink()
    protected = outside / "protected"
    protected.write_text("unchanged")
    record.symlink_to(protected)
    assert set_goal(root).returncode == 1
    assert protected.read_text() == "unchanged"


def hook(root, event="UserPromptSubmit", *, session=SESSION, cwd=None, source=None, prompt=""):
    return invoke(root, "hook", session=None, data={
        "hook_event_name": event,
        "session_id": session,
        "cwd": str(cwd or root),
        "source": source,
        "prompt": prompt,
    })


def context(result, event):
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)["hookSpecificOutput"]
    assert output["hookEventName"] == event
    assert len(output["additionalContext"]) <= 800
    return output["additionalContext"]


def test_unbound_prompt_guides_only_actionable_goal_capture(checkout):
    root = checkout("one")
    text = context(hook(root, prompt="Do not store this original prompt"), "UserPromptSubmit")
    assert "clearly actionable" in text
    assert "questions" in text
    assert "explicitly approved" in text
    assert "omc_task_goal.py set" in text
    assert "Do not store this original prompt" not in text
    assert not (root / GOAL_DIR).exists()
    assert not hook(root, "SessionStart", source="compact").stdout


def test_bound_goal_reinjected_after_prompt_and_compact(checkout):
    root = checkout("one")
    other = checkout("two")
    assert set_goal(root).returncode == 0
    followup = context(hook(root), "UserPromptSubmit")
    after_compact = context(hook(root, "SessionStart", source="compact"), "SessionStart")
    assert after_compact == followup
    assert REQUEST["objective"] in followup
    assert "latest explicit" in followup
    assert "deferred checks" in followup
    assert not hook(root, "SessionStart", source="compact", session="other").stdout
    assert not hook(root, "SessionStart", source="compact", cwd=other).stdout
    assert not hook(root, "SessionStart", source="startup").stdout
    assert not hook(root, "PreToolUse").stdout
    assert invoke(root, "finish", "--expected-revision", "1").returncode == 0
    assert not hook(root, "SessionStart", source="compact").stdout


def test_compact_drops_stale_plan_text_and_corrupt_record(checkout):
    root = checkout("one")
    plan = root / "plan.md"
    plan.write_text("Approved")
    assert set_goal(root, dict(REQUEST, source="approved_plan", plan_path="plan.md")).returncode == 0
    plan.unlink()
    output = context(hook(root, "SessionStart", source="compact"), "SessionStart")
    assert "reconfirm" in output.lower()
    assert REQUEST["objective"] not in output
    goal_file(root).write_bytes(b".")
    assert not hook(root).stdout
    assert not hook(root, "SessionStart", source="compact").stdout


def test_incomplete_record_does_not_emit_active_goal(checkout):
    root = checkout("one")
    assert set_goal(root).returncode == 0
    path = goal_file(root)
    record = json.loads(path.read_bytes())
    del record["out_of_scope"]
    path.write_text(json.dumps(record))
    assert show(root)["status"] == "unavailable"
    result = hook(root)
    assert result.returncode == 0 and not result.stdout and not result.stderr


def test_rejects_plan_under_nested_git_root(checkout):
    root = checkout("one")
    nested = root / "other"
    subprocess.run(["git", "init", "-q", str(nested)], check=True)
    (nested / "plan.md").write_text("Separate Git root")
    result = set_goal(root, dict(REQUEST, source="approved_plan", plan_path="other/plan.md"))
    assert result.returncode == 1
    assert not goal_file(root).exists()


def test_context_keeps_size_bound_with_multi_digit_revision(checkout):
    root = checkout("one")
    (root / "plan.md").write_text("Approved")
    assert set_goal(root, dict(REQUEST, source="approved_plan", plan_path="plan.md")).returncode == 0
    path = goal_file(root)
    data = json.loads(path.read_bytes())
    data["revision"] = 2**63 - 2
    fields = ("objective", "in_scope", "out_of_scope", "done_when")
    data["objective"] += "X" * (420 - len(json.dumps({k: data[k] for k in fields}, ensure_ascii=False)))
    path.write_text(json.dumps(data))
    text = context(hook(root), "UserPromptSubmit")
    assert f'revision": {data["revision"]}' in text
    assert data["objective"] in text


def test_concurrent_writers_use_revision_check(checkout):
    from concurrent.futures import ThreadPoolExecutor

    root = checkout("one")
    assert set_goal(root).returncode == 0
    with ThreadPoolExecutor(max_workers=2) as pool:
        updates = list(pool.map(lambda title: set_goal(root, dict(REQUEST, objective=title, expected_revision=1)),
                                ["first writer", "second writer"]))
    assert sorted(update.returncode for update in updates) == [0, 1]
    assert show(root)["revision"] == 2


def test_pending_write_observes_disable_before_input_arrives(checkout):
    root = checkout("one")
    fifo = root / "goal.pipe"
    os.mkfifo(fifo)
    script = root / "scripts" / SCRIPT.name
    with subprocess.Popen(
        [sys.executable, "-B", str(script), "set", "--target", str(root), "--file", str(fifo)],
        cwd=root, env={**os.environ, "CODEX_THREAD_ID": SESSION},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as command:
        with fifo.open("w") as writer:
            hooks = root / ".codex/hooks.json"
            hooks.write_text('{"hooks":{}}')
            json.dump(REQUEST, writer)
        _, stderr = command.communicate(timeout=5)
    assert command.returncode == 1, stderr
    assert not goal_file(root).exists()
