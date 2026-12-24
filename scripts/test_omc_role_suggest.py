from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

import omc_exec
import omc_quality_gate


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "omc_role_suggest.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("omc_role_suggest", str(SCRIPT))
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("request_text", [
    "새 서비스 아이디어의 요구사항 정리부터 도와줘",
    "Superpowers로 기능 아이디어를 정리해줘",
    "기능 추가하려고",
    "버튼을 추가해줘",
    "이 기능 어떻게 구현할지 계획해줘",
    "브레인스토밍하고 구현 계획 세워줘",
])
def test_general_product_requests_do_not_recommend_omc_workflow_skills(request_text):
    hint = _load_module().suggest_orchestration(request_text)
    assert hint["recommended_skill"] == ""
    assert hint["response_mode"] == "answer-first"


def test_ambiguous_product_request_recommends_office_hours_for_explicit_omc_workflow():
    hint = _load_module().suggest_orchestration(
        "새 서비스 아이디어의 요구사항 정리부터 도와줘", omc_workflow=True
    )
    assert hint["recommended_skill"] == "$omc-office-hours"
    assert hint["response_mode"] == "answer-first"


@pytest.mark.parametrize("explicit", [False, True])
def test_installed_cli_requires_explicit_omc_workflow_for_office_hours(installed_omc_target, explicit):
    script = installed_omc_target / "scripts/omc_role_suggest.py"
    args = [sys.executable, "-B", str(script), "--text", "새 기능 아이디어 정리"]
    if explicit:
        args.append("--omc-workflow")
    result = subprocess.run([*args, "--format", "json"], cwd=installed_omc_target, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["recommended_skill"] == ("$omc-office-hours" if explicit else "")

    result = subprocess.run(args, cwd=installed_omc_target, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert ("추천 시작 스킬: $omc-office-hours" if explicit else "추천 시작 스킬: 없음") in result.stdout
    assert ("확인하려면:" in result.stdout) == explicit


def test_orchestration_hint_routes_review_request():
    mod = _load_module()

    hint = mod.suggest_orchestration("이 변경 diff 리뷰해줘")

    assert hint["response_mode"] == "review-first"
    assert hint["recommended_skill"] == ""
    assert hint["primary_role"] == "code_review"


def test_orchestration_hint_prioritizes_critique_over_review_wording():
    mod = _load_module()

    hint = mod.suggest_orchestration("이 계획 냉정하게 리뷰해줘")

    assert hint["response_mode"] == "review-first"
    assert hint["recommended_skill"] == "$omc-critique"
    assert hint["primary_role"] == "code_review"


def test_orchestration_hint_routes_critical_review_wording_to_critique():
    mod = _load_module()

    hint = mod.suggest_orchestration("비판적으로 코드 리뷰해줘")

    assert hint["response_mode"] == "review-first"
    assert hint["recommended_skill"] == "$omc-critique"
    assert hint["primary_role"] == "code_review"


def test_orchestration_hint_routes_plan_request():
    mod = _load_module()

    hint = mod.suggest_orchestration("이 기능 어떻게 구현할지 계획해줘", omc_workflow=True)

    assert hint["response_mode"] == "answer-first"
    assert hint["recommended_skill"] == "$omc-plan"
    assert hint["primary_role"] == "analysis"
    assert hint["task_kind_hint"] == "plan"


def test_orchestration_hint_routes_implementation_request():
    mod = _load_module()

    hint = mod.suggest_orchestration("로그인 버튼 컴포넌트 구현해줘", omc_workflow=True)

    assert hint["response_mode"] == "execute-first"
    assert hint["recommended_skill"] == "$omc-task"
    assert hint["primary_role"] == "senior_coding"
    assert hint["task_kind_hint"] == "task"


def test_orchestration_hint_routes_impact_and_plan_request_to_plan() -> None:
    mod = _load_module()

    hint = mod.suggest_orchestration("이 변경 영향도 보고 계획까지 잡아줘", omc_workflow=True)

    assert hint["response_mode"] == "answer-first"
    assert hint["recommended_skill"] == "$omc-plan"
    assert hint["primary_role"] == "analysis"


def test_orchestration_hint_routes_root_cause_and_fix_direction_to_investigate() -> None:
    mod = _load_module()

    hint = mod.suggest_orchestration("버그 원인 찾고 수정 방향 정리해줘")

    assert hint["response_mode"] == "answer-first"
    assert hint["recommended_skill"] == "$omc-investigate"
    assert hint["primary_role"] == "analysis"


def test_orchestration_hint_routes_plan_with_weakness_request_to_critique() -> None:
    mod = _load_module()

    hint = mod.suggest_orchestration("이 계획 맞는지 약점까지 봐줘")

    assert hint["response_mode"] == "review-first"
    assert hint["recommended_skill"] == "$omc-critique"
    assert hint["primary_role"] == "code_review"


def test_orchestration_hint_routes_explicit_bug_fix_request_to_task() -> None:
    mod = _load_module()

    hint = mod.suggest_orchestration("버그 수정해줘", omc_workflow=True)

    assert hint["response_mode"] == "execute-first"
    assert hint["recommended_skill"] == "$omc-task"
    assert hint["primary_role"] == "senior_coding"


def test_orchestration_hint_routes_bug_fix_with_test_addition_to_task() -> None:
    mod = _load_module()

    hint = mod.suggest_orchestration("버그 수정하고 테스트 추가해줘", omc_workflow=True)

    assert hint["response_mode"] == "execute-first"
    assert hint["recommended_skill"] == "$omc-task"
    assert hint["primary_role"] == "senior_coding"


def test_orchestration_hint_routes_work_breakdown_request_to_plan() -> None:
    mod = _load_module()

    hint = mod.suggest_orchestration("다음 1순위 작업을 더 잘게 쪼개서", omc_workflow=True)

    assert hint["response_mode"] == "answer-first"
    assert hint["recommended_skill"] == "$omc-plan"
    assert hint["primary_role"] == "analysis"
    assert hint["task_kind_hint"] == "plan"


def test_orchestration_hint_routes_progress_summary_request_to_status() -> None:
    mod = _load_module()

    hint = mod.suggest_orchestration("지금까지 뭐 했는지 정리해줘")

    assert hint["response_mode"] == "answer-first"
    assert hint["recommended_skill"] == "$omc-wip 상태"
    assert hint["primary_role"] == "analysis"


def test_orchestration_hint_prioritizes_review_over_status_wording() -> None:
    mod = _load_module()

    hint = mod.suggest_orchestration("지금 상태 확인하고 현재 변경 리뷰해줘")

    assert hint["response_mode"] == "review-first"
    assert hint["recommended_skill"] == ""
    assert hint["primary_role"] == "code_review"
    assert hint["task_kind_hint"] == "review"


def test_orchestration_hint_prioritizes_critique_over_status_wording() -> None:
    mod = _load_module()

    hint = mod.suggest_orchestration("지금 상태 보고 이 계획 맞는지 비판해줘")

    assert hint["response_mode"] == "review-first"
    assert hint["recommended_skill"] == "$omc-critique"
    assert hint["primary_role"] == "code_review"
    assert hint["task_kind_hint"] == "review"


def test_orchestration_hint_prioritizes_task_over_status_wording() -> None:
    mod = _load_module()

    hint = mod.suggest_orchestration("지금 상태 확인하고 이 버그 수정해줘", omc_workflow=True)

    assert hint["response_mode"] == "execute-first"
    assert hint["recommended_skill"] == "$omc-task"
    assert hint["primary_role"] == "senior_coding"
    assert hint["task_kind_hint"] == "task"


def test_orchestration_hint_prioritizes_plan_over_progress_summary_when_both_present() -> None:
    mod = _load_module()

    hint = mod.suggest_orchestration("지금까지 뭐 했는지 정리하고 다음 작업 계획해줘", omc_workflow=True)

    assert hint["response_mode"] == "answer-first"
    assert hint["recommended_skill"] == "$omc-plan"
    assert hint["primary_role"] == "analysis"
    assert hint["task_kind_hint"] == "plan"


def test_orchestration_hint_prioritizes_review_over_progress_summary_when_both_present() -> None:
    mod = _load_module()

    hint = mod.suggest_orchestration("지금까지 뭐 했는지 정리하고 현재 변경도 리뷰해줘")

    assert hint["response_mode"] == "review-first"
    assert hint["recommended_skill"] == ""
    assert hint["primary_role"] == "code_review"
    assert hint["task_kind_hint"] == "review"


def test_orchestration_hint_routes_git_change_sanity_check_to_review() -> None:
    mod = _load_module()

    hint = mod.suggest_orchestration("현재 git changes 변경 상태 보고 정말 괜찮은 변경인지 체크해줘")

    assert hint["response_mode"] == "review-first"
    assert hint["recommended_skill"] == ""
    assert hint["primary_role"] == "code_review"
    assert hint["task_kind_hint"] == "review"


def test_orchestration_hint_routes_plan_validation_wording_to_critique() -> None:
    mod = _load_module()

    hint = mod.suggest_orchestration("이 plan 제대로 진행된 거 맞아?")

    assert hint["response_mode"] == "review-first"
    assert hint["recommended_skill"] == "$omc-critique"
    assert hint["primary_role"] == "code_review"
    assert hint["task_kind_hint"] == "review"


def test_orchestration_hint_routes_plan_gate_explanation_request_to_critique() -> None:
    mod = _load_module()

    hint = mod.suggest_orchestration("plan으로 계획 세우고 task 했는데 왜 작업을 선언하라는거지")

    assert hint["response_mode"] == "review-first"
    assert hint["recommended_skill"] == "$omc-critique"
    assert hint["primary_role"] == "code_review"
    assert hint["task_kind_hint"] == "review"


def test_orchestration_hint_prioritizes_task_over_progress_summary_when_both_present() -> None:
    mod = _load_module()

    hint = mod.suggest_orchestration("지금까지 뭐 했는지 정리하고 버그 수정해줘", omc_workflow=True)

    assert hint["response_mode"] == "execute-first"
    assert hint["recommended_skill"] == "$omc-task"
    assert hint["primary_role"] == "senior_coding"
    assert hint["task_kind_hint"] == "task"


def test_general_deployment_uses_project_flow_even_with_ship_installed(installed_omc_target, monkeypatch):
    def unexpected_quality_lookup(_target):
        pytest.fail("A regular deployment request must not read OMC quality data")

    monkeypatch.setattr(omc_quality_gate, "status", unexpected_quality_lookup)
    hint = _load_module().suggest_orchestration(
        "현재 개선점을 말해주고 커밋해서 배포해줘", target=installed_omc_target
    )
    assert hint["response_mode"] == "answer-first"
    assert hint["recommended_skill"] == ""
    assert hint["primary_role"] == "directive"
    assert hint["task_kind_hint"] == "ship"
    assert hint["deployment_status"] == "project_flow"
    assert "프로젝트" in hint["deployment_guidance"]


def test_explicit_omc_ship_explains_missing_skill(tmp_path):
    hint = _load_module().suggest_orchestration("배포 준비해줘", target=tmp_path, omc_workflow=True)
    assert hint["recommended_skill"] == ""
    assert hint["deployment_status"] == "skill_missing"
    assert "--with-omc-ship" in hint["deployment_guidance"]


@pytest.mark.parametrize(
    "request_text, kind",
    [
        ("membership 기능 추가해줘", "task"),
        ("배포 환경변수 버그 수정해줘", "task"),
        ("배포가 실패한 원인 찾아줘", "investigate"),
        ("배포 방법 알려줘", None),
        ("how do we deploy this?", None),
        ("deployment settings 어디 있어", None),
        ("$omc-ship 설정은 어디 있어", None),
        ("배포해도 돼?", None),
        ("배포 준비 스크립트 수정해줘", "task"),
    ],
)
def test_deployment_mentions_do_not_trigger_ship(request_text, kind, tmp_path):
    hint = _load_module().suggest_orchestration(request_text, target=tmp_path, omc_workflow=True)
    if kind is not None:
        assert hint["task_kind_hint"] == kind
    assert hint["task_kind_hint"] != "ship"
    assert "deployment_status" not in hint


@pytest.mark.parametrize("request_text", [
    "OMC로 배포 준비해줘", "OMC 배포 준비", "OMC로 배포 검증해줘", "deploy with OMC", "$omc-ship",
])
def test_explicit_ship_phrasing_checks_ship_availability_without_a_flag(request_text, tmp_path):
    hint = _load_module().suggest_orchestration(request_text, target=tmp_path)
    assert hint["deployment_status"] == "skill_missing"


@pytest.mark.parametrize("request_text", ["배포", "배포해줘", "배포를 준비해줘", "please deploy this to production",
                                        "commit and deploy", "prepare the deployment", "deploy this to preview",
                                            "OMC 없이 배포해줘", "푸시 준비해줘"])
def test_deployment_actions_keep_project_flow(request_text, tmp_path):
    hint = _load_module().suggest_orchestration(request_text, target=tmp_path)
    assert hint["deployment_status"] == "project_flow"


@pytest.mark.parametrize("gate_status", [
    "unconfigured", "invalid", "unreadable", "approval_required",
    "approval_stale", "full_scope_approval_required", "stale", "ready",
])
def test_installed_ship_cli_reports_gate_without_writing(installed_omc_target, gate_status):
    target = installed_omc_target
    if gate_status == "invalid":
        (target / omc_quality_gate.CONFIG_PATH).write_text("{", encoding="utf-8")
    elif gate_status == "unreadable":
        (target / omc_quality_gate.CONFIG_PATH).write_bytes(bytes([255]))
    elif gate_status != "unconfigured":
        evidence = target / "package.json"
        evidence.write_text("{}\n", encoding="utf-8")
        config = {
            "schema_version": omc_quality_gate.CONFIG_SCHEMA,
            "base_ref": "HEAD",
            "evidence": [{"path": evidence.name, "sha256": hashlib.sha256(evidence.read_bytes()).hexdigest()}],
            "gates": [{"id": "test", "purpose": "test", "scope": "full", "required": True,
                       "argv": ["python3", "-m", "pytest"], "timeout_sec": 30}],
        }
        (target / omc_quality_gate.CONFIG_PATH).write_text(json.dumps(config), encoding="utf-8")
        if gate_status == "stale":
            evidence.write_text('{"changed":true}', encoding="utf-8")
        elif gate_status in {"ready", "approval_stale", "full_scope_approval_required"}:
            digest = omc_quality_gate.status(target)["config_sha256"]
            omc_quality_gate.approve(target, expected_config_sha256=digest, allow_full=True)
            if gate_status == "approval_stale":
                config["gates"][0]["timeout_sec"] = 45
                (target / omc_quality_gate.CONFIG_PATH).write_text(json.dumps(config), encoding="utf-8")
            elif gate_status == "full_scope_approval_required":
                receipt_path = target / omc_quality_gate.RECEIPT_PATH
                receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
                receipt["allow_full"] = False
                receipt_path.write_text(json.dumps(receipt), encoding="utf-8")

    def files():
        return {path: path.read_bytes() for path in target.rglob("*") if path.is_file()}

    before = files()
    args = [sys.executable, "-B", str(target / "scripts/omc_role_suggest.py"), "--target", str(target),
            "--text", "$omc-ship으로 배포 준비해줘"]
    result = subprocess.run([*args, "--format", "json"], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    hint = json.loads(result.stdout)
    assert hint["deployment_status"] == gate_status
    assert hint["recommended_skill"] == ("$omc-ship" if gate_status == "ready" else "")
    assert hint["response_mode"] == ("execute-first" if gate_status == "ready" else "answer-first")
    if gate_status == "stale":
        assert "package.json" in hint["deployment_guidance"]
    if gate_status == "ready":
        assert "리뷰" in hint["deployment_guidance"]

    plain = subprocess.run(args, cwd=ROOT, capture_output=True, text=True)
    assert plain.returncode == 0, plain.stderr
    assert hint["deployment_guidance"] in plain.stdout
    assert files() == before


def test_orchestration_hint_prioritizes_investigate_over_progress_summary_when_both_present() -> None:
    mod = _load_module()

    hint = mod.suggest_orchestration("지금까지 뭐 했는지 정리하고 이 버그 원인 먼저 찾아줘")

    assert hint["response_mode"] == "answer-first"
    assert hint["recommended_skill"] == "$omc-investigate"
    assert hint["primary_role"] == "analysis"
    assert hint["task_kind_hint"] == "investigate"


def test_orchestration_hint_routes_operator_experience_finish_request_to_plan() -> None:
    mod = _load_module()

    hint = mod.suggest_orchestration(
        "plan/task/review 흐름을 더 똑똑하게 하고 next-action 품질, reroute, output bloat, 과다 단계 진입 같은 사용감 개선 마무리하자", omc_workflow=True)

    assert hint["response_mode"] == "answer-first"
    assert hint["recommended_skill"] == "$omc-plan"
    assert hint["primary_role"] == "analysis"
    assert hint["task_kind_hint"] == "plan"


def test_orchestration_hint_routes_roadmap_next_work_question_to_plan() -> None:
    mod = _load_module()

    hint = mod.suggest_orchestration("현재 로드맵 기준으로 다음 작업 뭐지", omc_workflow=True)

    assert hint["response_mode"] == "answer-first"
    assert hint["recommended_skill"] == "$omc-plan"
    assert hint["primary_role"] == "analysis"
    assert hint["task_kind_hint"] == "plan"


def test_orchestration_hint_routes_remaining_roadmap_work_question_to_plan() -> None:
    mod = _load_module()

    hint = mod.suggest_orchestration("로드맵 기준 어떤 작업들이 남은거야", omc_workflow=True)

    assert hint["response_mode"] == "answer-first"
    assert hint["recommended_skill"] == "$omc-plan"
    assert hint["primary_role"] == "analysis"
    assert hint["task_kind_hint"] == "plan"


def test_orchestration_hint_prioritizes_task_over_roadmap_next_work_question() -> None:
    mod = _load_module()

    hint = mod.suggest_orchestration("현재 로드맵 기준으로 다음 작업 구현해줘", omc_workflow=True)

    assert hint["response_mode"] == "execute-first"
    assert hint["recommended_skill"] == "$omc-task"
    assert hint["primary_role"] == "senior_coding"
    assert hint["task_kind_hint"] == "task"


def test_json_output_includes_orchestration_fields():
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--text", "리뷰해줘", "--format", "json"],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        check=False,
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert "suggestions" in payload
    assert payload["response_mode"] == "review-first"
    assert payload["recommended_skill"] == ""
    assert payload["primary_role"] == "code_review"
    assert payload["task_kind_hint"] == "review"
    assert payload["routing_policy"] == "balanced"


def test_plain_output_prints_footer_once_for_multiple_suggestions() -> None:
    mod = _load_module()

    output = mod._fmt_plain(mod.suggest("버그 수정하고 테스트 추가해줘", top=3), "버그 수정하고 테스트 추가해줘")

    assert output.count("🧭 추천 모드:") == 1
    assert output.count("🧩 추천 시작 스킬:") == 1
    assert output.count("🎯 주역할:") == 1


def test_review_hint_stays_consistent_with_quality_first_routing(monkeypatch) -> None:
    mod = _load_module()
    monkeypatch.setenv("OMC_ROUTING_POLICY", "quality_first")

    hint = mod.suggest_orchestration("이 변경 영향 리뷰해줘")
    routing = omc_exec.resolve_task_routing(
        task_kind=hint["task_kind_hint"],
        request_text="변경 영향 검토",
        retry_count=0,
    )

    assert hint["recommended_skill"] == ""
    assert hint["task_kind_hint"] == "review"
    assert hint["routing_policy"] == "quality_first"
    assert routing["model_profile"] == "full_default"


def test_review_skill_requires_explicit_omc_workflow_or_request():
    mod = _load_module()
    for prompt in ("코드 리뷰해줘", "review this PR", "OMC 변경사항 검토해줘"):
        hint = mod.suggest_orchestration(prompt)
        assert hint["recommended_skill"] == ""
        assert hint["response_mode"] == "review-first"
        assert hint["primary_role"] == "code_review"
        assert mod.suggest_orchestration(prompt, omc_workflow=True)["recommended_skill"] == "$omc-review"
    for prompt in ("$omc-review", "OMC 코드 리뷰해줘", "OMC 리뷰 요청", "omc-review로 봐줘"):
        assert mod.suggest_orchestration(prompt)["recommended_skill"] == "$omc-review"
