#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import runpy
import subprocess
import sys
from pathlib import Path


def _kit_root() -> Path:
    base = Path(__file__).resolve().parents[1]
    direct_install = base / "scripts" / "install.py"
    # Prefer base if it has templates/ (i.e. we are inside the real kit)
    if direct_install.exists() and (base / "templates").is_dir():
        return base

    # Last resort: return base even without templates
    if direct_install.exists():
        return base

    return base


def _run_optional_script(script: Path, argv: list[str]) -> int:
    from omc_source_hash import AUTOMATION_SCRIPTS, script_enabled
    if not script_enabled(script.parent.parent, script.name):
        option = "--with-research-tasks"
        if script.name in AUTOMATION_SCRIPTS:
            option += " 또는 --with-omc-autopilot"
        print(f"선택 기능에는 {option} 설치가 필요합니다.", file=sys.stderr)
        return 2
    return _run_script(script, argv)


def _run_script(script: Path, argv: list[str]) -> int:
    if not script.exists():
        if script.name in {"omc_sequence.py", "omc_n_child_scheduler.py", "omc_n_child_acceptance.py"}:
            print("순차·병렬 실행에는 --with-research-tasks 설치가 필요합니다.", file=sys.stderr)
            return 2
        if script.name.startswith("omc_product_value_"):
            print("제품 가치 실험은 원본 omc_kit에서 실행하세요.", file=sys.stderr)
            return 2
        if script.name == "omc_peer_review.py":
            print("Peer review requires --with-omc-workflow.", file=sys.stderr)
            return 2
        raise FileNotFoundError(script)
    sys.argv = [str(script), *argv]
    script_dir = str(script.parent.resolve())
    inserted = False
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
        inserted = True
    try:
        runpy.run_path(str(script), run_name="__main__")
    except SystemExit as exc:
        code = exc.code
        if code in (None, 0):
            return 0
        if isinstance(code, int):
            return code
        raise
    finally:
        if inserted and sys.path and sys.path[0] == script_dir:
            sys.path.pop(0)
    return 0


def _auto_prompt_args(args: argparse.Namespace, *, mode: str) -> list[str]:
    cmd: list[str] = ["--mode", mode, "--out", str(args.out)]
    if args.request is not None:
        cmd.extend(["--request", args.request])
    elif args.request_file is not None:
        cmd.extend(["--request-file", str(args.request_file)])
    else:
        raise SystemExit("Provide request text as a positional argument or via --request-file")
    if getattr(args, "no_confirm", False):
        pass
    else:
        cmd.append("--confirm")
    if getattr(args, "assume_confirm", False):
        cmd.append("--assume-confirm")
    if getattr(args, "friction_mode", None):
        cmd.extend(["--friction-mode", args.friction_mode])
    if getattr(args, "confirm_style", None):
        cmd.extend(["--confirm-style", args.confirm_style])
    if getattr(args, "quiet_write", False):
        cmd.append("--quiet-write")
    if getattr(args, "context_mode", None):
        cmd.extend(["--context-mode", args.context_mode])
    for name in ("workspace_intent", "workspace_parent", "workspace_ticket", "workspace_ticket_sha256", "workspace_path", "workspace_work_id"):
        value = getattr(args, name, None)
        if value is not None:
            cmd.extend(["--" + name.replace("_", "-"), str(value)])
    if getattr(args, "work_class", None):
        cmd.extend(["--work-class", args.work_class])
    for b in args.base:
        cmd.extend(["--base", str(b)])
    for t in args.team:
        cmd.extend(["--team", str(t)])
    if args.profile is not None:
        cmd.extend(["--profile", args.profile])
    if args.roles is not None:
        cmd.extend(["--roles", args.roles])
    if args.top is not None:
        cmd.extend(["--top", str(args.top)])
    return cmd


def _quickstart_text() -> str:
    return """# OMC Quickstart KR

1. 기본 설치 상태 확인
   python3 scripts/omc.py state status --target .
   python3 scripts/omc.py doctor --target .

2. 단독 작업 선택 설치 (원본 omc_kit에서 실행)
   python3 scripts/install.py --target /path/to/project --with-omc-workflow

3. 대상 프로젝트에서 프롬프트 생성 (모델 호출 없음)
   python3 scripts/omc.py "작업 요청" --out prompt.md

4. 실행기 호출 (별도 CLI 설치 및 인증 필요)
   ./run omc --executor codex "작업 요청"
   ./run omc-chat
   ./run omc --executor gemini "작업 요청"

5. 태스크 파일 실행과 작업 조율은 --with-omc-autopilot 또는 --with-research-tasks로 설치합니다.
"""


_COMMAND_SURFACES = {
    "core": frozenset(
        {
            "setup",
            "setup-ignore",
            "hook",
            "domain",
            "doctor",
            "verify-install",
            "version",
            "guard",
            "quickstart",
            "workspace-entry",
            "run",
            "completion-report",
            "skill-cohort",
            "installation-registry",
            "peer-review",
            "scope-check",
            "state",
            "prompt",
        }
    ),
    "advanced": frozenset(
        {
            "autopilot",
            "orchestrate",
            "team",
            "ulw",
            "ralph",
            "deep-interview",
        }
    ),
    "research": frozenset(
        {
            "execute-sequence",
            "execute-n-child",
            "n-child-acceptance",
            "product-value-preregistration",
            "product-value-evidence",
            "product-value-acceptance",
            "product-value-freeze",
        }
    ),
}


def command_surfaces() -> dict[str, frozenset[str]]:
    """Return the ownership classification for every direct CLI command."""
    return dict(_COMMAND_SURFACES)


def direct_commands() -> set[str]:
    """Return commands that must bypass natural-language prompt routing."""
    return set().union(*_COMMAND_SURFACES.values())


_ROOT_HELP_EPILOG = """Core workflows:
  setup / doctor / verify-install  Install and verify OMC in a project.
  state status                    Inspect the current OMC session and run state.

Optional standalone workflow (--with-omc-workflow):
  $omc-task / $omc-review         Implement an approved plan or review changes.
  prompt / team / ulw / ralph / deep-interview / autopilot  Compose prompts without invoking a model.

Optional deployment validation:
  $omc-ship                       Install with --with-omc-ship and invoke for OMC deployment validation.

Advanced workflows:
  orchestrate / autopilot / team  For orchestrate and autopilot --task-file, install
                                  --with-omc-autopilot or --with-research-tasks.
  quickstart                      Print the Korean getting-started guide.

Research commands are hidden from this overview but remain callable directly.
"""


def _hide_suppressed_subcommands(action: argparse._SubParsersAction) -> None:
    # argparse keeps suppressed subcommands in its display-only choice actions.
    action._choices_actions[:] = [
        choice for choice in action._choices_actions if choice.help != argparse.SUPPRESS
    ]


def _project_root(target: Path | None = None) -> Path:
    return (target or Path.cwd()).resolve()


def _run_guarded(project_root: Path, *, label: str, command: list[str]) -> int:
    kit = _kit_root()
    guard_script = kit / "scripts" / "omc_guard.py"
    run_script = kit / "scripts" / "omc_run.py"

    guard_code = _run_script(guard_script, ["require", "--target", str(project_root), "--for", label])
    if guard_code != 0:
        return guard_code

    wrapped = [sys.executable, str(run_script), "--target", str(project_root), "--label", label, "--", *command]
    proc = subprocess.run(wrapped, cwd=str(project_root), check=False)
    return int(proc.returncode)


def main() -> int:
    argv = sys.argv[1:]
    if argv[:2] == ["state", "verification"]:
        return _run_script(_kit_root() / "scripts" / "omc_state.py", argv[1:])
    if argv and argv[0] == "workspace-entry":
        return _run_script(_kit_root() / "scripts" / "omc_workspace_entry.py", argv[1:])
    commands = direct_commands()
    if not argv:
        argv = ["prompt", *argv]
    elif argv[0] not in {"-h", "--help"} and (
        argv[0].startswith("-") or argv[0] not in commands
    ):
        argv = ["prompt", *argv]
    sys.argv = [sys.argv[0], *argv]

    ap = argparse.ArgumentParser(
        description="OMC-style single entrypoint for the OMC kit.",
        epilog=_ROOT_HELP_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = ap.add_subparsers(dest="command", required=True, metavar="COMMAND")

    sub.add_parser("workspace-entry", help="Prepare an independent workspace without initializing the source.")

    setup = sub.add_parser("setup", help="Install the kit into the current or target project.")
    setup.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    setup.add_argument("--force", action="store_true", help="Overwrite existing files.")
    wip_notice = setup.add_mutually_exclusive_group()
    wip_notice.add_argument("--with-wip-notice", dest="wip_notice", action="store_true", default=None)
    wip_notice.add_argument("--without-wip-notice", dest="wip_notice", action="store_false")
    setup.add_argument("--with-omc-workflow", action="store_true", help="Install standalone OMC workflow skills and prompt generation.")
    setup.add_argument("--with-omc-autopilot", action="store_true", help="Install the autopilot skill, workflow and automation scripts.")
    setup.add_argument("--with-omc-benchmark", action="store_true", help="Install the optional omc-benchmark skill.")
    setup.add_argument("--with-omc-cleanup", action="store_true", help="Install the optional read-only omc-cleanup skill.")
    setup.add_argument("--with-omc-dashboard", action="store_true", help="Install the optional omc-dashboard skill.")
    setup.add_argument("--with-omc-ship", action="store_true", help="Install the optional omc-ship skill.")
    setup.add_argument("--with-pr-create", action="store_true", help="Install pr-create and its omc-ship prerequisite.")
    setup.add_argument("--with-research-tasks", action="store_true", help="Install research tasks and their automation scripts.")
    setup.add_argument("--with-shared-lessons", action="store_true", help="Install bundled shared lessons.")
    setup.add_argument(
        "--skip-session-start",
        action="store_true",
        help="Skip running the session_start lifecycle hook after setup.",
    )
    setup.add_argument("--skill-cohort-v2-activation-id")
    setup.add_argument("--skill-cohort-v2-activation-at")
    setup.add_argument("--skill-cohort-v2-roster", type=Path)

    setup_ignore = sub.add_parser(
        "setup-ignore",
        help="Inspect, refresh, apply, or roll back Git ignore state for setup-owned files.",
    )
    setup_ignore.add_argument(
        "action", choices=["dry-run", "refresh", "apply", "rollback"]
    )
    setup_ignore.add_argument("--target", type=Path, default=Path.cwd())

    installation_registry = sub.add_parser(
        "installation-registry",
        help="Manage the explicitly enabled user-local installation registry.",
    )
    installation_registry.add_argument("action", choices=["enable", "status", "audit-legacy"])

    skill_cohort = sub.add_parser(
        "skill-cohort",
        help="Manage or report explicitly enabled raw-free skill-effectiveness cohorts.",
    )
    skill_cohort_sub = skill_cohort.add_subparsers(dest="skill_cohort_command", required=True)
    skill_cohort_enable = skill_cohort_sub.add_parser("enable")
    skill_cohort_enable.add_argument("--target", type=Path, required=True)
    skill_cohort_report = skill_cohort_sub.add_parser("report")
    skill_cohort_report.add_argument("--source", type=Path, action="append", required=True)
    skill_cohort_report.add_argument("--generation", choices=["v1", "v2"], default="v1")
    skill_cohort_report.add_argument("--roster", type=Path)
    skill_cohort_roster = skill_cohort_sub.add_parser("create-v2-roster")
    skill_cohort_roster.add_argument("--target", type=Path, action="append", required=True)
    skill_cohort_roster.add_argument("--output", type=Path, required=True)
    skill_cohort_roster.add_argument("--activation-id", required=True)
    skill_cohort_roster.add_argument("--activation-at", required=True)
    skill_cohort_review = skill_cohort_sub.add_parser("record-review")
    skill_cohort_review.add_argument("--target", type=Path, required=True)
    skill_cohort_review.add_argument("--verdict", required=True)
    skill_cohort_review.add_argument("--taxonomy", required=True)
    skill_cohort_review.add_argument("--generation", choices=["auto", "v1", "v2"], default="auto")
    skill_cohort_followup = skill_cohort_sub.add_parser("record-followup")
    skill_cohort_followup.add_argument("--target", type=Path, required=True)
    skill_cohort_followup.add_argument("--outcome", required=True)
    skill_cohort_followup.add_argument("--generation", choices=["auto", "v1", "v2"], default="auto")

    hook = sub.add_parser("hook", help="Run OMC lifecycle hooks.")
    hook.add_argument("event", choices=["session_start", "session_end", "pre_compact", "post_compact"])
    hook.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")

    domain = sub.add_parser("domain", help="Create or update project-local domain OMC overlays.")
    domain_sub = domain.add_subparsers(dest="domain_command", required=True)
    domain_init = domain_sub.add_parser("init", help="Create project_prompts/team.local.json and a role prompt.")
    domain_init.add_argument("domain", help="Domain name, e.g. crypto, ipo, legal, support.")
    domain_init.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    domain_init.add_argument("--force", action="store_true", help="Overwrite generated role prompt/readme.")

    doctor = sub.add_parser("doctor", help="Check common OMC setup and UX dependencies.")
    doctor.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")

    verify_install = sub.add_parser(
        "verify-install",
        help="Verify setup integrity and current source freshness.",
    )
    verify_install.add_argument(
        "--target", type=Path, default=Path.cwd(), help="Target repository root."
    )

    version = sub.add_parser("version", help="Show installed and source OMC versions.")
    version.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    version.add_argument("--json", action="store_true", help="Print machine-readable JSON.")

    guard = sub.add_parser("guard", help="Check whether the latest OMC session is confirmed.")
    guard.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    guard.add_argument("--for", dest="command_name", required=True, help="Human-readable command name.")

    sub.add_parser("quickstart", help="Print the Korean OMC quickstart.")

    run_cmd = sub.add_parser("run", help="Run any guarded command through the OMC run lifecycle (omc_run.py).")
    run_cmd.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    run_cmd.add_argument("--label", required=True, help="Human-readable command label for OMC tracking.")
    run_cmd.add_argument("--summary", default=None, help="Short run summary.")
    run_cmd.add_argument("command", nargs=argparse.REMAINDER, help="Command to execute (put after --).")

    completion_report = sub.add_parser(
        "completion-report",
        help="Aggregate raw-free completion observations from explicitly selected local repositories.",
    )
    completion_report.add_argument(
        "--source",
        type=Path,
        action="append",
        required=True,
        help="Absolute opted-in repository path; repeat for each source.",
    )

    orchestrate = sub.add_parser("orchestrate", help="Create a read-only orchestration plan.")
    orchestrate.add_argument("--request", required=True, help="Natural-language request to classify and decompose.")
    orchestrate.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    orchestrate.add_argument("--dry-run", action="store_true", help="Required safety marker; never executes stages.")
    orchestrate.add_argument("--execute-simple", action="store_true", help="Opt in to gated simple-task autopilot execution.")

    execute_sequence = sub.add_parser(
        "execute-sequence",
        help=argparse.SUPPRESS,
    )
    execute_sequence.add_argument("--request-file", type=Path, required=True)
    execute_sequence.add_argument("--target", type=Path, default=Path.cwd())

    execute_n_child = sub.add_parser(
        "execute-n-child",
        help=argparse.SUPPRESS,
    )
    execute_n_child.add_argument("--grant-file", type=Path, required=True)
    execute_n_child.add_argument("--prompts-file", type=Path, required=True)
    execute_n_child.add_argument("--target", type=Path, default=Path.cwd())
    execute_n_child.add_argument("--dag-ledger", type=Path, required=True)
    execute_n_child.add_argument("--child-ledger", type=Path, required=True)
    execute_n_child.add_argument("--provider-adapter", type=Path, required=True)

    n_child_acceptance = sub.add_parser(
        "n-child-acceptance",
        help=argparse.SUPPRESS,
    )
    n_child_acceptance.add_argument(
        "acceptance_command",
        choices=("prepare", "validate", "run", "finalize"),
    )
    n_child_acceptance.add_argument("--manifest", type=Path)
    n_child_acceptance.add_argument("--acceptance-id")
    n_child_acceptance.add_argument("--packet-root", type=Path)
    n_child_acceptance.add_argument("--source-root", type=Path)
    n_child_acceptance.add_argument("--artifact-root", type=Path)
    n_child_acceptance.add_argument("--provider-adapter", type=Path)
    n_child_acceptance.add_argument("--out", type=Path)

    product_value_preregistration = sub.add_parser(
        "product-value-preregistration",
        help=argparse.SUPPRESS,
    )
    product_value_preregistration.add_argument(
        "preregistration_command",
        choices=(
            "prepare",
            "prepare-v2",
            "prepare-v3",
            "prepare-v4",
            "prepare-v5",
            "prepare-v6",
            "validate",
            "registry-record",
            "prepare-receipt",
            "receipt-record",
            "validate-registration",
        ),
    )
    product_value_preregistration.add_argument("--batch-id")
    product_value_preregistration.add_argument("--workloads", type=Path)
    product_value_preregistration.add_argument("--manifest", type=Path)
    product_value_preregistration.add_argument("--observed-from")
    product_value_preregistration.add_argument("--observed-through")
    product_value_preregistration.add_argument("--registration-authority", type=Path)
    product_value_preregistration.add_argument("--execution-contract", type=Path)
    product_value_preregistration.add_argument("--artifact-lineage", type=Path)
    product_value_preregistration.add_argument("--evidence-contract", type=Path)
    product_value_preregistration.add_argument("--repository-root", type=Path)
    product_value_preregistration.add_argument("--registry-commit")
    product_value_preregistration.add_argument("--registry-path")
    product_value_preregistration.add_argument("--required-ancestor-commit")
    product_value_preregistration.add_argument("--registration-evidence", type=Path)
    product_value_preregistration.add_argument("--registration-receipt", type=Path)
    product_value_preregistration.add_argument(
        "--expected-registration-receipt-sha256"
    )
    product_value_preregistration.add_argument("--trusted-root", type=Path)
    product_value_preregistration.add_argument("--approved-trusted-root-sha256")
    product_value_preregistration.add_argument("--out", type=Path)

    product_value_evidence = sub.add_parser(
        "product-value-evidence",
        help=argparse.SUPPRESS,
    )
    product_value_evidence.add_argument(
        "evidence_command",
        choices=(
            "publish",
            "verify",
            "prepare-closure",
            "validate-closure",
            "record-closure",
        ),
    )
    product_value_evidence.add_argument("--evidence-root", type=Path)
    product_value_evidence.add_argument("--batch-id")
    product_value_evidence.add_argument("--artifacts", type=Path)
    product_value_evidence.add_argument("--preregistration-sha256")
    product_value_evidence.add_argument("--registry-record", type=Path)
    product_value_evidence.add_argument("--registry-path")
    product_value_evidence.add_argument("--registry-commit")
    product_value_evidence.add_argument("--diagnostic-receipt-sha256")
    product_value_evidence.add_argument("--closure-authority-sha256")
    product_value_evidence.add_argument("--closed-at")
    product_value_evidence.add_argument("--final-decision-deadline")
    product_value_evidence.add_argument("--subject", type=Path)
    product_value_evidence.add_argument("--receipt", type=Path)
    product_value_evidence.add_argument("--out", type=Path)

    product_value_acceptance = sub.add_parser(
        "product-value-acceptance",
        help=argparse.SUPPRESS,
    )
    product_value_acceptance.add_argument(
        "acceptance_command",
        choices=(
            "validate",
            "run-pilot",
            "run-confirmatory",
            "prepare-authority-subjects",
            "record-authority-receipts",
            "finalize",
        ),
    )
    product_value_acceptance.add_argument("--manifest", type=Path)
    product_value_acceptance.add_argument("--evidence-root", type=Path)
    product_value_acceptance.add_argument("--bundle-batch-id")
    product_value_acceptance.add_argument("--registration-context", type=Path)
    product_value_acceptance.add_argument("--packet-root", type=Path)
    product_value_acceptance.add_argument("--source-roots", type=Path)
    product_value_acceptance.add_argument("--artifact-root", type=Path)
    product_value_acceptance.add_argument("--arm-adapter", type=Path)
    product_value_acceptance.add_argument("--scheduler", type=Path)
    product_value_acceptance.add_argument("--executor-shadow", type=Path)
    product_value_acceptance.add_argument("--provider-adapter", type=Path)
    product_value_acceptance.add_argument("--authority-receipts", type=Path)
    product_value_acceptance.add_argument("--out", type=Path)

    product_value_freeze = sub.add_parser(
        "product-value-freeze",
        help=argparse.SUPPRESS,
    )
    product_value_freeze.add_argument(
        "freeze_command", choices=("prepare-inputs", "prepare", "validate")
    )
    for option in (
        "corpus_root",
        "execution_specs",
        "environment_specs",
        "provider_snapshot",
        "limits",
        "input_root",
        "acceptance_runner",
        "arm_adapter",
        "scheduler",
        "executor_shadow",
        "provider_adapter",
        "candidate_root",
        "out",
    ):
        product_value_freeze.add_argument(
            f"--{option.replace('_', '-')}", type=Path
        )

    peer_review = sub.add_parser("peer-review", help="Run peer-review of the latest uncommitted changes.")
    peer_review.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    peer_review.add_argument("--async-mode", action="store_true", help="Run in background.")

    scope_check = sub.add_parser("scope-check", help="Compare explicit paths with staged Git paths, read-only.")
    scope_check.add_argument("--target", type=Path, default=Path.cwd())
    scope_check.add_argument("--expected-path", action="append", default=[])

    state = sub.add_parser("state", help="Manage persistent .omc state.")
    state_sub = state.add_subparsers(dest="state_command", required=True)
    state_sub.add_parser("verification", help="Record or inspect local verification notes.")
    state_init = state_sub.add_parser("init", help="Initialize .omc state files.")
    state_init.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    state_init.add_argument("--force", action="store_true", help="Rebuild derived files.")

    state_record = state_sub.add_parser("record", help="Record a prompt/session entry.")
    state_record.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    state_record.add_argument("--mode", required=True, help="OMC mode name.")
    state_record.add_argument("--title", required=True, help="Mode title.")
    state_record.add_argument("--request", required=True, help="Request text.")
    state_record.add_argument("--roles", required=True, help="Comma-separated role ids.")
    state_record.add_argument(
        "--work-class",
        choices=["implementation", "synthetic", "document_only", "benchmark_maintenance"],
    )
    state_record.add_argument("--completion-action", choices=["start", "continue", "preserve", "preserve-if-present"])
    state_record.add_argument("--work-id")
    state_record.add_argument("--prompt-path", type=str, default=None, help="Prompt output path.")
    state_record.add_argument("--confirm", action="store_true", help="Record the session as already confirmed/active.")
    state_record.add_argument(
        "--confirmation-source",
        type=str,
        default=None,
        help="Optional confirmation source label when --confirm is used.",
    )
    state_record.add_argument("--keep", type=int, default=80, help="Maximum stored entries.")

    state_sync = state_sub.add_parser("sync-session", help="Record a skill-driven session as confirmed/active.")
    state_sync.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    state_sync.add_argument("--mode", required=True, help="OMC mode name.")
    state_sync.add_argument("--title", required=True, help="Mode title.")
    state_sync.add_argument("--request", required=True, help="Request text.")
    state_sync.add_argument("--roles", required=True, help="Comma-separated role ids.")
    state_sync.add_argument(
        "--work-class",
        choices=["implementation", "synthetic", "document_only", "benchmark_maintenance"],
    )
    state_sync.add_argument("--completion-action", choices=["start", "continue", "preserve", "preserve-if-present"])
    state_sync.add_argument("--work-id")
    state_sync.add_argument("--prompt-path", type=str, default=None, help="Prompt output path.")
    state_sync.add_argument("--keep", type=int, default=80, help="Maximum stored entries.")

    state_note = state_sub.add_parser("note", help="Append a persistent note.")
    state_note.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    state_note.add_argument("--kind", default="note", help="Note kind label.")
    state_note.add_argument("--text", required=True, help="Note text.")
    state_note.add_argument("--keep", type=int, default=80, help="Maximum stored entries.")

    state_compact = state_sub.add_parser("compact", help="Prune history and rewrite the notepad.")
    state_compact.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    state_compact.add_argument("--keep", type=int, default=25, help="Entries to preserve.")

    state_status = state_sub.add_parser("status", help="Show current state summary.")
    state_status.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    state_status.add_argument("--resume", action="store_true", help="Show WIP, ledger and Git status together, read-only.")
    state_status.add_argument("--superpowers-ledger", type=Path, help="Explicit Superpowers progress.md path within the repository.")
    state_status.add_argument("--expected-plan", type=Path, help="Expected plan path, relative to --target or absolute.")

    state_complete = state_sub.add_parser("complete", help="Record a verified receipt for the latest commit.")
    state_complete.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")

    state_capture_start = state_sub.add_parser("capture-start", help="Freeze a commit capture verification plan.")
    state_capture_start.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    state_capture_start.add_argument("--verification-plan", type=Path, required=True)

    state_capture_verify = state_sub.add_parser("capture-verify", help="Run the frozen capture verification plan.")
    state_capture_verify.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")

    state_capture_finish = state_sub.add_parser("capture-finish", help="Finalize a commit capture rehearsal.")
    state_capture_finish.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    state_capture_finish.add_argument(
        "--outcome",
        required=True,
        choices=["accepted", "correction_required", "abandoned"],
    )
    state_capture_finish.add_argument("--correction-file", type=Path, default=None)

    state_capture_status = state_sub.add_parser("capture-status", help="Show fail-closed capture status JSON.")
    state_capture_status.add_argument("--session-id")
    state_capture_status.add_argument("--commit", help="Full Git commit ID for a local receipt lookup.")
    state_capture_status.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")

    state_confirm = state_sub.add_parser("confirm", help="Mark the latest or a specific session as confirmed.")
    state_confirm.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    state_confirm.add_argument("--session-id", type=str, default=None, help="Specific session id to confirm.")
    state_confirm.add_argument("--skip-tdd", action="store_true", help="TDD 게이트 체크를 건너뜀 (사용자 명시 승인 필요).")

    state_session_status = state_sub.add_parser("session-status", help="Update session lifecycle status.")
    state_session_status.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    state_session_status.add_argument("--status", required=True, choices=["active", "waiting_input", "blocked", "superseded"])
    state_session_status.add_argument("--session-id", type=str, default=None)
    state_session_status.add_argument("--reason", type=str, default=None)
    state_session_status.add_argument("--superseded-by", type=str, default=None)

    state_decision_open = state_sub.add_parser("decision-open", help="Open an advisory local-commit decision.")
    state_decision_open.add_argument("--target", type=Path, default=Path.cwd())
    state_decision_open.add_argument("--decision-id", required=True)
    state_decision_open.add_argument("--action", required=True)
    state_decision_open.add_argument("--options-json", required=True)
    state_decision_open.add_argument("--ttl-seconds", type=int, default=1800)

    state_decision_resolve = state_sub.add_parser("decision-resolve", help="Resolve an advisory decision.")
    state_decision_resolve.add_argument("--target", type=Path, default=Path.cwd())
    state_decision_resolve.add_argument("--response", required=True)

    state_decision_consume = state_sub.add_parser("decision-consume", help="Consume an advisory decision.")
    state_decision_consume.add_argument("--target", type=Path, default=Path.cwd())
    state_decision_consume.add_argument("--decision-id", required=True)
    state_decision_consume.add_argument("--receipt-output", type=Path, default=None)
    state_decision_consume_current = state_sub.add_parser(
        "decision-consume-current",
        help="Consume the current pre-commit-authorized local decision.",
    )
    state_decision_consume_current.add_argument(
        "--target", type=Path, default=Path.cwd()
    )

    state_run_start = state_sub.add_parser("run-start", help="Mark a guarded command as running.")
    state_run_start.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    state_run_start.add_argument("--command-name", required=True, help="Human-readable command name.")
    state_run_start.add_argument("--summary", type=str, default=None, help="Short run summary.")

    state_run_update = state_sub.add_parser("run-update", help="Update active run progress.")
    state_run_update.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    state_run_update.add_argument("--run-id", required=True, help="Run id to update.")
    state_run_update.add_argument("--phase", type=str, default=None, help="Current phase label.")
    state_run_update.add_argument("--message", type=str, default=None, help="Progress message.")
    state_run_update.add_argument("--metrics-json", type=str, default=None, help="JSON object for progress metrics.")

    state_run_finish = state_sub.add_parser("run-finish", help="Mark a guarded command as completed/failed.")
    state_run_finish.add_argument("--target", type=Path, default=Path.cwd(), help="Target repository root.")
    state_run_finish.add_argument("--run-id", required=True, help="Run id to finish.")
    state_run_finish.add_argument("--status", required=True, choices=["completed", "failed", "aborted"])
    state_run_finish.add_argument("--message", type=str, default=None, help="Final result message.")
    state_run_finish.add_argument("--result-json", type=str, default=None, help="JSON object for final result.")

    for name in ["prompt", "autopilot", "team", "ulw", "ralph", "deep-interview"]:
        sp = sub.add_parser(name, help=f"Compose a prompt in {name} mode.")
        sp.add_argument("request", nargs="?", default=None, help="Request text.")
        sp.add_argument("--request-file", type=Path, default=None, help="Read request text from file.")
        sp.add_argument(
            "--work-class",
            choices=["implementation", "synthetic", "document_only", "benchmark_maintenance"],
            default=None,
            help="Explicit coding-session work class.",
        )
        sp.add_argument("--workspace-intent", choices=["read", "start", "status", "continue"])
        sp.add_argument("--workspace-parent", type=Path)
        sp.add_argument("--workspace-ticket", type=Path)
        sp.add_argument("--workspace-ticket-sha256")
        sp.add_argument("--workspace-path", type=Path)
        sp.add_argument("--workspace-work-id")
        sp.add_argument("--out", type=Path, default=Path("/tmp/prompt.md"))
        sp.add_argument("--no-confirm", action="store_true", help="Skip the interactive role confirmation step.")
        sp.add_argument(
            "--assume-confirm",
            action="store_true",
            help="Confirm the recommended roles automatically without interactive input.",
        )
        sp.add_argument(
            "--friction-mode",
            type=str,
            choices=["auto", "strict", "light"],
            default="auto",
            help="Control OMC overhead. `light` skips confirm and shrinks prompt for short/simple requests.",
        )
        sp.add_argument(
            "--confirm-style",
            type=str,
            choices=["full", "compact"],
            default="full",
            help="How to render the interactive role confirmation UI.",
        )
        sp.add_argument("--quiet-write", action="store_true", help="Do not print the output path when writing a prompt file.")
        sp.add_argument(
            "--context-mode",
            type=str,
            choices=["full", "lean"],
            default="full",
            help="How much static prompt context to include.",
        )
        sp.add_argument("--base", type=Path, action="append", default=[], help="Base prompt markdown file(s).")
        sp.add_argument("--team", type=Path, action="append", default=[], help="Team JSON file(s).")
        sp.add_argument("--profile", type=str, default=None, help="Profile id in team.json.")
        sp.add_argument("--roles", type=str, default=None, help="Comma-separated role ids in team.json.")
        sp.add_argument("--top", type=int, default=None, help="When auto-selecting, how many roles to include.")
        if name == "autopilot":
            sp.add_argument("--recovery-step", help="별도 승인한 중단 단계 하나 재개")
            sp.add_argument("--recovery-details", action="store_true", help="중단 복구의 상세 근거·경로·차이 표시")
            sp.add_argument("--recovery-evidence", type=Path, help="미실행 근거 JSON; 재개 승인 기록만 생성")
            sp.add_argument("--recovery-reviewer", help="근거 확인자")
            sp.add_argument("--confirm-not-executed", action="store_true")
            sp.add_argument(
                "--task-file",
                type=Path,
                default=None,
                help="태스크 JSON 파일 경로. 지정 시 구조화된 자율 루프로 실행합니다.",
            )
            sp.add_argument(
                "--dry-run",
                action="store_true",
                help="태스크 파일 실행 시 실제 LLM 호출 없이 계획만 출력합니다.",
            )

    _hide_suppressed_subcommands(sub)
    args = ap.parse_args()
    kit = _kit_root()

    if args.command == "setup":
        install = kit / "scripts" / "install.py"
        init_state = kit / "scripts" / "omc_state.py"
        hook_script = kit / "scripts" / "omc_hooks.py"
        target = args.target.resolve()
        activation_id = args.skill_cohort_v2_activation_id
        activation_at = args.skill_cohort_v2_activation_at
        roster_path = args.skill_cohort_v2_roster
        if len({bool(activation_id), bool(activation_at), roster_path is not None}) != 1:
            ap.error("--skill-cohort-v2-activation-id, --skill-cohort-v2-activation-at, and --skill-cohort-v2-roster must be supplied together")
        cohort_script = kit / "scripts" / "omc_skill_effectiveness_cohort.py"
        cohort_preflight_code = _run_script(
            cohort_script,
            ["preflight-from-setup", "--target", str(target)],
        )
        if cohort_preflight_code != 0:
            raise SystemExit(cohort_preflight_code)
        if activation_id:
            cohort_v2_preflight_code = _run_script(
                cohort_script,
                [
                    "preflight-v2-from-setup", "--target", str(target),
                    "--activation-id", activation_id, "--activation-at", activation_at,
                    "--roster", str(roster_path),
                ],
            )
            if cohort_v2_preflight_code != 0:
                raise SystemExit(cohort_v2_preflight_code)
        install_args = ["--target", str(target)]
        if args.force:
            install_args.append("--force")
        if args.wip_notice is not None:
            install_args.append("--with-wip-notice" if args.wip_notice else "--without-wip-notice")
        if args.with_omc_workflow:
            install_args.append("--with-omc-workflow")
        if args.with_omc_autopilot:
            install_args.append("--with-omc-autopilot")
        if args.with_omc_benchmark:
            install_args.append("--with-omc-benchmark")
        if args.with_omc_cleanup:
            install_args.append("--with-omc-cleanup")
        if args.with_omc_dashboard:
            install_args.append("--with-omc-dashboard")
        if args.with_omc_ship:
            install_args.append("--with-omc-ship")
        if args.with_pr_create:
            install_args.append("--with-pr-create")
        if args.with_research_tasks:
            install_args.append("--with-research-tasks")
        if args.with_shared_lessons:
            install_args.append("--with-shared-lessons")
        install_code = _run_script(install, install_args)
        if install_code != 0:
            raise SystemExit(install_code)
        init_code = _run_script(init_state, ["init", "--target", str(target), *(["--force"] if args.force else [])])
        if init_code != 0:
            raise SystemExit(init_code)
        audit_script = kit / "scripts" / "omc_install_audit.py"
        verify_code = _run_script(audit_script, ["--strict", str(target)])
        if verify_code != 0:
            raise SystemExit(verify_code)
        registry_script = kit / "scripts" / "omc_installation_registry.py"
        registry_code = _run_script(
            registry_script,
            ["record-successful-setup", "--target", str(target), "--source-kit", str(kit)],
        )
        if registry_code != 0:
            raise SystemExit(registry_code)
        cohort_code = _run_script(
            cohort_script,
            ["enable-from-setup", "--target", str(target)],
        )
        if cohort_code != 0:
            raise SystemExit(cohort_code)
        if activation_id:
            cohort_v2_code = _run_script(
                cohort_script,
                [
                    "enable-v2-from-setup", "--target", str(target),
                    "--activation-id", activation_id, "--activation-at", activation_at,
                    "--roster", str(roster_path),
                ],
            )
            if cohort_v2_code != 0:
                raise SystemExit(cohort_v2_code)
        # Setup never invokes lifecycle commands; they require explicit use.
        return 0

    if args.command == "setup-ignore":
        migration_script = kit / "scripts" / "omc_setup_gitignore.py"
        return _run_script(
            migration_script,
            [args.action, "--target", str(args.target.resolve())],
        )

    if args.command == "installation-registry":
        registry_script = kit / "scripts" / "omc_installation_registry.py"
        return _run_script(registry_script, [args.action])

    if args.command == "skill-cohort":
        cohort_script = kit / "scripts" / "omc_skill_effectiveness_cohort.py"
        if args.skill_cohort_command == "enable":
            return _run_script(
                cohort_script,
                ["enable", "--target", str(args.target)],
            )
        if args.skill_cohort_command == "create-v2-roster":
            return _run_script(
                cohort_script,
                [
                    "create-v2-roster",
                    *(part for target in args.target for part in ("--target", str(target))),
                    "--output", str(args.output),
                    "--activation-id", args.activation_id,
                    "--activation-at", args.activation_at,
                ],
            )
        if args.skill_cohort_command == "record-review":
            return _run_script(
                cohort_script,
                [
                    "record-pending-review", "--target", str(args.target),
                    "--verdict", args.verdict, "--taxonomy", args.taxonomy,
                    "--generation", args.generation,
                ],
            )
        if args.skill_cohort_command == "record-followup":
            return _run_script(
                cohort_script,
                [
                    "record-pending-followup", "--target", str(args.target),
                    "--outcome", args.outcome, "--generation", args.generation,
                ],
            )
        cohort_args = ["report"]
        cohort_args.extend(["--generation", args.generation])
        if args.roster is not None:
            cohort_args.extend(["--roster", str(args.roster)])
        for source in args.source:
            cohort_args.extend(["--source", str(source)])
        return _run_script(cohort_script, cohort_args)

    if args.command == "hook":
        hook_script = kit / "scripts" / "omc_hooks.py"
        return _run_script(hook_script, [args.event, "--target", str(args.target)])

    if args.command == "domain":
        domain_script = kit / "scripts" / "omc_domain.py"
        if args.domain_command == "init":
            return _run_script(
                domain_script,
                [
                    "init",
                    args.domain,
                    "--target",
                    str(args.target),
                    *(["--force"] if args.force else []),
                ],
            )

    if args.command == "doctor":
        doctor_script = kit / "scripts" / "omc_doctor.py"
        return _run_script(doctor_script, ["--target", str(args.target)])

    if args.command == "verify-install":
        audit_script = kit / "scripts" / "omc_install_audit.py"
        return _run_script(audit_script, ["--strict", str(args.target.resolve())])

    if args.command == "version":
        import omc_install_audit

        audit = omc_install_audit.audit_target(
            args.target.resolve(),
            trusted_source_root=kit,
        )
        report = audit["version_readiness"]
        if args.json:
            print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        else:
            print(f"OMC installed: {report['installed_version'] or 'unknown'}")
            print(f"OMC source:    {report['source_version'] or 'unavailable'}")
            print(f"Release:       {report['release_status']}")
            print(f"Source:        {report['source_status']}")
            print(f"Integrity:     {report['install_integrity']}")
            print(f"Overall:       {report['overall_status']}")
        return 2 if report["overall_status"] == "invalid" else 0

    if args.command == "guard":
        guard_script = kit / "scripts" / "omc_guard.py"
        return _run_script(guard_script, ["require", "--target", str(args.target), "--for", args.command_name])

    if args.command == "quickstart":
        print(_quickstart_text())
        return 0

    if args.command == "run":
        run_script = kit / "scripts" / "omc_run.py"
        command = list(args.command_args) if hasattr(args, "command_args") else list(args.command)
        if command and command[0] == "--":
            command = command[1:]
        run_args = ["--target", str(args.target.resolve()), "--label", args.label]
        if args.summary:
            run_args += ["--summary", args.summary]
        return _run_script(run_script, [*run_args, "--", *command])

    if args.command == "completion-report":
        observation_script = kit / "scripts" / "omc_observed_completion.py"
        report_args: list[str] = ["completion-report"]
        for source in args.source:
            report_args.extend(["--source", str(source)])
        return _run_script(observation_script, report_args)

    if args.command == "peer-review":
        from omc_source_hash import peer_review_available
        if not peer_review_available(kit):
            ap.error("Peer review requires --with-omc-workflow.")
        peer_review_script = kit / "scripts" / "omc_peer_review.py"
        return _run_script(peer_review_script, ["--target", str(args.target), *(["--async-mode"] if getattr(args, "async_mode", False) else [])])

    if args.command == "execute-sequence":
        sequence_script = kit / "scripts" / "omc_sequence.py"
        return _run_optional_script(
            sequence_script,
            [
                "--request-file",
                str(args.request_file),
                "--target",
                str(args.target.resolve()),
            ],
        )

    if args.command == "execute-n-child":
        scheduler_script = kit / "scripts" / "omc_n_child_scheduler.py"
        return _run_optional_script(
            scheduler_script,
            [
                "--grant-file",
                str(args.grant_file.resolve()),
                "--prompts-file",
                str(args.prompts_file.resolve()),
                "--target",
                str(args.target.resolve()),
                "--dag-ledger",
                str(args.dag_ledger.resolve()),
                "--child-ledger",
                str(args.child_ledger.resolve()),
                "--provider-adapter",
                str(args.provider_adapter.resolve()),
            ],
        )

    if args.command == "n-child-acceptance":
        acceptance_script = kit / "scripts" / "omc_n_child_acceptance.py"
        forwarded = [args.acceptance_command]
        if args.manifest is not None:
            forwarded.extend(["--manifest", str(args.manifest.resolve())])
        if args.acceptance_id is not None:
            forwarded.extend(["--acceptance-id", args.acceptance_id])
        for option in (
            "packet_root",
            "source_root",
            "artifact_root",
            "provider_adapter",
            "out",
        ):
            value = getattr(args, option)
            if value is not None:
                forwarded.extend([f"--{option.replace('_', '-')}", str(value.resolve())])
        return _run_optional_script(
            acceptance_script,
            forwarded,
        )

    if args.command == "product-value-preregistration":
        preregistration_script = kit / "scripts" / "omc_product_value_preregistration.py"
        forwarded = [args.preregistration_command]
        if args.batch_id is not None:
            forwarded.extend(["--batch-id", args.batch_id])
        for option in (
            "observed_from",
            "observed_through",
            "registry_commit",
            "registry_path",
            "required_ancestor_commit",
            "expected_registration_receipt_sha256",
            "approved_trusted_root_sha256",
        ):
            value = getattr(args, option)
            if value is not None:
                forwarded.extend([f"--{option.replace('_', '-')}", value])
        for option in (
            "workloads",
            "manifest",
            "registration_authority",
            "execution_contract",
            "artifact_lineage",
            "evidence_contract",
            "repository_root",
            "registration_evidence",
            "registration_receipt",
            "trusted_root",
            "out",
        ):
            value = getattr(args, option)
            if value is not None:
                forwarded.extend([
                    f"--{option.replace('_', '-')}",
                    str(value.resolve()),
                ])
        return _run_script(preregistration_script, forwarded)

    if args.command == "product-value-evidence":
        evidence_script = kit / "scripts" / "omc_product_value_evidence_bundle.py"
        forwarded = [args.evidence_command]
        if args.evidence_command in {
            "publish",
            "verify",
            "prepare-closure",
            "validate-closure",
            "record-closure",
        }:
            forwarded.extend(["--repository-root", str(kit.resolve())])
        for option in (
            "evidence_root",
            "batch_id",
            "artifacts",
            "preregistration_sha256",
            "registry_record",
            "registry_path",
            "registry_commit",
            "diagnostic_receipt_sha256",
            "closure_authority_sha256",
            "closed_at",
            "final_decision_deadline",
            "subject",
            "receipt",
            "out",
        ):
            value = getattr(args, option)
            if value is not None:
                rendered = (
                    str(value.resolve()) if isinstance(value, Path) else str(value)
                )
                forwarded.extend([f"--{option.replace('_', '-')}", rendered])
        return _run_script(evidence_script, forwarded)

    if args.command == "product-value-acceptance":
        acceptance_script = kit / "scripts" / "omc_product_value_acceptance.py"
        forwarded = [args.acceptance_command]
        for option in (
            "manifest",
            "evidence_root",
            "bundle_batch_id",
            "registration_context",
            "packet_root",
            "source_roots",
            "artifact_root",
            "arm_adapter",
            "scheduler",
            "executor_shadow",
            "provider_adapter",
            "authority_receipts",
            "out",
        ):
            value = getattr(args, option)
            if value is not None:
                rendered = str(value.resolve()) if isinstance(value, Path) else str(value)
                forwarded.extend([f"--{option.replace('_', '-')}", rendered])
        return _run_script(acceptance_script, forwarded)

    if args.command == "product-value-freeze":
        freeze_script = kit / "scripts" / "omc_product_value_v4_freeze.py"
        forwarded = [args.freeze_command]
        for option in (
            "corpus_root",
            "execution_specs",
            "environment_specs",
            "provider_snapshot",
            "limits",
            "input_root",
            "acceptance_runner",
            "arm_adapter",
            "scheduler",
            "executor_shadow",
            "provider_adapter",
            "candidate_root",
            "out",
        ):
            value = getattr(args, option)
            if value is not None:
                forwarded.extend([
                    f"--{option.replace('_', '-')}",
                    str(value.resolve()),
                ])
        return _run_script(freeze_script, forwarded)

    if args.command == "scope-check":
        forwarded = ["--target", str(args.target.resolve())]
        for path in args.expected_path:
            forwarded.append("--expected-path=" + path)
        return _run_script(kit / "scripts" / "omc_scope_check.py", forwarded)

    if args.command == "state":
        state_script = kit / "scripts" / "omc_state.py"
        hook_script = kit / "scripts" / "omc_hooks.py"
        args.target = args.target.resolve()
        if args.state_command == "init":
            return _run_script(state_script, ["init", "--target", str(args.target), *(["--force"] if args.force else [])])
        if args.state_command == "record":
            return _run_script(
                state_script,
                [
                    "record",
                    "--target",
                    str(args.target),
                    "--mode",
                    args.mode,
                    "--title",
                    args.title,
                    "--request",
                    args.request,
                    "--roles",
                    args.roles,
                    *(["--work-class", args.work_class] if args.work_class else []),
                    *(["--completion-action", args.completion_action] if args.completion_action else []),
                    *(["--work-id", args.work_id] if args.work_id else []),
                    *(["--prompt-path", args.prompt_path] if args.prompt_path is not None else []),
                    *(["--confirm"] if args.confirm else []),
                    *(["--confirmation-source", args.confirmation_source] if args.confirmation_source else []),
                    "--keep",
                    str(args.keep),
                ],
            )
        if args.state_command == "note":
            return _run_script(
                state_script,
                [
                    "note",
                    "--target",
                    str(args.target),
                    "--kind",
                    args.kind,
                    "--text",
                    args.text,
                    "--keep",
                    str(args.keep),
                ],
            )
        if args.state_command == "sync-session":
            return _run_script(
                state_script,
                [
                    "sync-session",
                    "--target",
                    str(args.target),
                    "--mode",
                    args.mode,
                    "--title",
                    args.title,
                    "--request",
                    args.request,
                    "--roles",
                    args.roles,
                    *(["--work-class", args.work_class] if args.work_class else []),
                    *(["--completion-action", args.completion_action] if args.completion_action else []),
                    *(["--work-id", args.work_id] if args.work_id else []),
                    *(["--prompt-path", args.prompt_path] if args.prompt_path is not None else []),
                    "--keep",
                    str(args.keep),
                ],
            )
        if args.state_command == "compact":
            pre_code = _run_script(hook_script, ["pre_compact", "--target", str(args.target)])
            if pre_code != 0:
                raise SystemExit(pre_code)
            compact_code = _run_script(state_script, ["compact", "--target", str(args.target), "--keep", str(args.keep)])
            if compact_code != 0:
                raise SystemExit(compact_code)
            return _run_script(hook_script, ["post_compact", "--target", str(args.target)])
        if args.state_command == "status":
            forwarded = ["status", "--target", str(args.target)]
            if args.resume:
                forwarded.append("--resume")
            if args.superpowers_ledger is not None:
                forwarded.append("--superpowers-ledger=" + str(args.superpowers_ledger))
            if args.expected_plan is not None:
                forwarded.append("--expected-plan=" + str(args.expected_plan))
            return _run_script(state_script, forwarded)
        if args.state_command == "complete":
            return _run_script(state_script, ["complete", "--target", str(args.target)])
        if args.state_command == "capture-start":
            return _run_script(
                state_script,
                [
                    "capture-start",
                    "--target",
                    str(args.target),
                    "--verification-plan",
                    str(args.verification_plan.resolve()),
                ],
            )
        if args.state_command == "capture-verify":
            return _run_script(state_script, ["capture-verify", "--target", str(args.target)])
        if args.state_command == "capture-finish":
            forwarded = [
                "capture-finish",
                "--target",
                str(args.target),
                "--outcome",
                args.outcome,
            ]
            if args.correction_file is not None:
                forwarded.extend(["--correction-file", str(args.correction_file.resolve())])
            return _run_script(state_script, forwarded)
        if args.state_command == "capture-status":
            forwarded = ["capture-status", "--target", str(args.target)]
            for name in ("session_id", "commit"):
                value = getattr(args, name)
                if value is not None:
                    forwarded.append("--" + name.replace("_", "-") + "=" + value)
            return _run_script(state_script, forwarded)
        if args.state_command == "confirm":
            # TDD 게이트: 컨펌 전에 staged 파일 TDD 체크
            tdd_script = args.target / "scripts" / "omc_tdd_check.py"
            if not tdd_script.exists():
                tdd_script = Path(__file__).parent / "omc_tdd_check.py"
            if tdd_script.exists():
                import subprocess as _sp
                tdd_result = _sp.run(
                    ["python3", str(tdd_script), "--staged"],
                    cwd=str(args.target),
                )
                if tdd_result.returncode != 0:
                    print()
                    print("===========================================================")
                    print(" TDD GATE: confirm 차단")
                    print(" staged 파일 중 테스트 없는 구현 파일이 있습니다.")
                    print(" 테스트를 먼저 작성하거나 --skip-tdd 플래그를 사용하세요.")
                    print(" python3 scripts/omc.py state confirm --skip-tdd")
                    print("===========================================================")
                    if not getattr(args, "skip_tdd", False):
                        return 6
            return _run_script(
                state_script,
                ["confirm", "--target", str(args.target), *(["--session-id", args.session_id] if args.session_id else [])],
            )
        if args.state_command == "session-status":
            return _run_script(
                state_script,
                [
                    "session-status",
                    "--target",
                    str(args.target),
                    "--status",
                    args.status,
                    *(["--session-id", args.session_id] if args.session_id else []),
                    *(["--reason", args.reason] if args.reason else []),
                    *(["--superseded-by", args.superseded_by] if args.superseded_by else []),
                ],
            )
        if args.state_command == "decision-open":
            return _run_script(
                state_script,
                [
                    "decision-open",
                    "--target",
                    str(args.target),
                    "--decision-id",
                    args.decision_id,
                    "--action",
                    args.action,
                    "--options-json",
                    args.options_json,
                    "--ttl-seconds",
                    str(args.ttl_seconds),
                ],
            )
        if args.state_command == "decision-resolve":
            return _run_script(
                state_script,
                [
                    "decision-resolve",
                    "--target",
                    str(args.target),
                    "--response",
                    args.response,
                ],
            )
        if args.state_command == "decision-consume":
            consume_args = [
                "decision-consume",
                "--target",
                str(args.target),
                "--decision-id",
                args.decision_id,
            ]
            if args.receipt_output is not None:
                consume_args.extend(["--receipt-output", str(args.receipt_output)])
            return _run_script(
                state_script,
                consume_args,
            )
        if args.state_command == "decision-consume-current":
            return _run_script(
                state_script,
                [
                    "decision-consume-current",
                    "--target",
                    str(args.target),
                ],
            )
        if args.state_command == "run-start":
            return _run_script(
                state_script,
                [
                    "run-start",
                    "--target",
                    str(args.target),
                    "--command",
                    args.command_name,
                    *(["--summary", args.summary] if args.summary else []),
                ],
            )
        if args.state_command == "run-update":
            return _run_script(
                state_script,
                [
                    "run-update",
                    "--target",
                    str(args.target),
                    "--run-id",
                    args.run_id,
                    *(["--phase", args.phase] if args.phase else []),
                    *(["--message", args.message] if args.message else []),
                    *(["--metrics-json", args.metrics_json] if args.metrics_json else []),
                ],
            )
        if args.state_command == "run-finish":
            return _run_script(
                state_script,
                [
                    "run-finish",
                    "--target",
                    str(args.target),
                    "--run-id",
                    args.run_id,
                    "--status",
                    args.status,
                    *(["--message", args.message] if args.message else []),
                    *(["--result-json", args.result_json] if args.result_json else []),
                ],
            )
        raise SystemExit(f"Unknown state command: {args.state_command}")

    request = args.request
    if request is None and args.request_file is not None:
        request = args.request_file.read_text(encoding="utf-8")

    # autopilot + --task-file → omc_autopilot.py 자율 루프로 라우팅
    if args.command == "autopilot" and getattr(args, "task_file", None) is not None:
        autopilot_script = kit / "scripts" / "omc_autopilot.py"
        if not autopilot_script.exists():
            ap.error("자동 실행·작업 조율에는 --with-omc-autopilot 또는 --with-research-tasks 설치가 필요합니다.")
        ap_args = ["run", "--task", str(args.task_file.resolve())]
        if args.recovery_evidence is not None:
            if not args.recovery_step or not args.recovery_reviewer or not args.confirm_not_executed or args.dry_run:
                ap.error("재개 승인에는 --recovery-step, --recovery-reviewer, --confirm-not-executed가 필요합니다")
            ap_args = ["recovery-approve", "--task", str(args.task_file.resolve()), "--step-id", args.recovery_step,
                       "--evidence", str(args.recovery_evidence.resolve()), "--reviewer", args.recovery_reviewer, "--confirm-not-executed"]
        elif args.recovery_step:
            ap_args += ["--recovery-step", args.recovery_step]
        elif args.recovery_reviewer or args.confirm_not_executed:
            ap.error("재개 승인에는 --recovery-evidence가 필요합니다")
        if args.recovery_details:
            if args.recovery_evidence is not None:
                ap.error("--recovery-details는 실행 조회에 사용하며 재개 승인과 함께 사용할 수 없습니다")
            ap_args.append('--recovery-details')
        if getattr(args, "dry_run", False):
            ap_args.append("--dry-run")
        if hasattr(args, "target"):
            ap_args += ["--target", str(args.target.resolve())]
        return _run_optional_script(autopilot_script, ap_args)

    if args.command == "orchestrate":
        orchestrator_script = kit / "scripts" / "omc_orchestrator.py"
        if not orchestrator_script.exists():
            ap.error("자동 실행·작업 조율에는 --with-omc-autopilot 또는 --with-research-tasks 설치가 필요합니다.")
        ap_args = ["--request", args.request, "--target", str(args.target.resolve())]
        if args.dry_run:
            ap_args.append("--dry-run")
        if args.execute_simple:
            ap_args.append("--execute-simple")
        return _run_optional_script(orchestrator_script, ap_args)

    if request is None:
        raise SystemExit("Provide request text as a positional argument or via --request-file")

    auto_prompt = kit / "scripts" / "auto_prompt.py"
    from omc_source_hash import workflow_available
    if not workflow_available(kit):
        ap.error("프롬프트 생성에는 원본 omc_kit에서 --with-omc-workflow 옵션으로 설치가 필요합니다.")
    mode = "auto" if args.command == "prompt" else args.command
    return _run_script(auto_prompt, _auto_prompt_args(args, mode=mode))


if __name__ == "__main__":
    raise SystemExit(main())
