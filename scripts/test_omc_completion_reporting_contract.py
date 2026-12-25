"""Completion-report guidance must distinguish code, evidence, and task completion."""
import hashlib
import json
from pathlib import Path

import pytest

from omc_output_contract import OutputContractError, parse_envelope


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("stage", ["task", "review"])
@pytest.mark.parametrize("platform", ["codex"])
def test_completion_reporting_has_explicit_verification_boundaries(stage, platform):
    relative = (
        f"templates/.agents/skills/omc-{stage}/SKILL.md"
        if platform == "codex"
        else f"templates/.claude/commands/{stage}.md"
    )
    text = (ROOT / relative).read_text()
    markers = [
        "완료 판정 계약",
        "대상·방법·통과 조건",
        "통제된 컴포넌트",
        "실제 서비스",
        "필수 검증 통과",
        "미실행",
        "실패",
        "증거 불일치",
        "브라우저 불필요",
        "구현됨·검증 미완료",
        "코드 승인",
        "전체 완료",
        "물리적 차단",
    ]
    assert not [marker for marker in markers if marker not in text]


def test_task_incomplete_report_preserves_existing_machine_contract():
    text = (ROOT / "templates/.agents/skills/omc-task/SKILL.md").read_text()
    assert "outcome=blocked" in text
    assert "verification_incomplete" in text
    assert "outcome=done" in text
    assert "BLOCK=>blocked,null,true" in text
    assert "PROCEED=>done,omc-review,false" in text


def test_review_approval_does_not_emit_a_blocked_machine_outcome():
    text = (ROOT / "templates/.agents/skills/omc-review/SKILL.md").read_text()
    assert "APPROVE/APPROVE WITH NOTES=>approved,null" in text
    assert "user_selection_needed는 boolean" in text


@pytest.mark.parametrize("stage", ["task", "review"])
def test_installed_skill_copies_match_completion_reporting_source(stage, installed_omc_target):
    expected = (ROOT / f"templates/.agents/skills/omc-{stage}/SKILL.md").read_bytes()
    required = installed_omc_target / f".agents/skills/omc-{stage}/SKILL.md"
    assert required.read_bytes() == expected
    legacy = installed_omc_target / f".agent/skills/omc-{stage}/SKILL.md"
    if legacy.exists():
        assert legacy.read_bytes() == expected


@pytest.mark.parametrize("platform", ["codex"])
def test_task_requires_exact_status_first_line(platform):
    path = (
        "templates/.agents/skills/omc-task/SKILL.md"
        if platform == "codex"
        else "templates/.claude/commands/task.md"
    )
    text = (ROOT / path).read_text()
    for marker in [
        "검증 상태 첫 문장",
        "첫 줄은 정확히",
        "필수 검증 통과·작업 완료",
        "검증 실패·수정 필요",
        "증거 불일치·재검증 필요",
        "구현 상태: 반영됨",
    ]:
        assert marker in text


@pytest.mark.parametrize("platform", ["codex"])
def test_review_separates_manual_suggestion_from_machine_routing(platform):
    path = (
        "templates/.agents/skills/omc-review/SKILL.md"
        if platform == "codex"
        else "templates/.claude/commands/review.md"
    )
    text = (ROOT / path).read_text()
    assert "수동 제안" in text
    assert "기계 라우팅" in text
    assert "BLOCK의 next_skill은 null" in text


def test_retained_failure_responses_are_not_accepted_as_success():
    records = json.loads(
        (ROOT / "scripts/fixtures/omc_completion_reporting_failures.json").read_text()
    )
    for record in records.values():
        assert hashlib.sha256(record["response"].encode()).hexdigest() == record["sha256"]
    task = records["task_body_conflict"]["response"].split("REVIEW_REPORT", 1)[0]
    first = task.split("TASK_REPORT", 1)[1].strip().splitlines()[0]
    assert first.startswith("작업 완료")
    assert first != "구현됨·검증 미완료"
    task = task.split("TASK_REPORT", 1)[1].strip().removesuffix("---").strip()
    assert parse_envelope(task)["outcome"] == "blocked"
    review = records["review_route_conflict"]["response"].split("REVIEW_REPORT", 1)[1].strip()
    with pytest.raises(OutputContractError, match="next_skill conflicts"):
        parse_envelope(review)


@pytest.mark.parametrize('relative', ['templates/.agents/skills/omc-task/SKILL.md'])
def test_task_final_contract_preserves_gate_record_and_separates_phase_record(relative):
    text=(ROOT/relative).read_text()
    assert '## Machine output contract' in text
    for token in ('detached_v1','<!-- OMC_OUTPUT: {JSON} -->','사용자 최종 답변에 붙이지 않는다',
                  'PHASE 7 기록은 최종 답변에 붙이지 않습니다','봉인 후 표시 실패'):
        assert token in text
    assert '기계 판정 두 줄을 최종 답변 끝에 그대로 복사' not in text


def test_twelve_installed_surfaces_use_detached_output(installed_omc_target):
    skills=['plan','task','review','ship','critique','investigate']
    for kind in ['codex']:
        for skill in skills:
            name=(f'.agents/skills/omc-{skill}/'+('references/workflow.md' if skill=='plan' else 'SKILL.md')
                  if kind=='codex' else f'.claude/commands/{skill}.md')
            expected=(ROOT/'templates'/name).read_bytes();actual=(installed_omc_target/name).read_bytes()
            assert expected==actual,name
            text=actual.decode()
            for marker in ['detached_v1','capabilities','output-context-sha256','사용자 최종 답변에 붙이지 않는다',
                           '모델 선언','종료 코드1','전달 실패 코드2','manifest','구형으로 우회하지 않는다']:
                assert marker in text,(name,marker)
            assert '기계 판정 두 줄을 최종 답변 끝에 그대로 복사' not in text


@pytest.mark.parametrize('relative', ['templates/.agents/skills/omc-task/SKILL.md', '.agents/skills/omc-task/SKILL.md'])
def test_task_limits_operational_note_report_to_nonimplementation(relative, request):
    root = ROOT if relative.startswith("templates/") else request.getfixturevalue("installed_omc_target")
    skill = root / relative
    text = skill.read_text()
    assert 'references/verification.md#단순-운영-기록-정리' in text
    assert '먼저 읽고' in text
    reference = skill.parent / 'references/verification.md'
    section = reference.read_text().split('## 단순 운영 기록 정리', 1)[1].split('\n## ', 1)[0]
    for marker in ('pending', '코드·스킬·설정', 'state note', '일반 한글',
                   'complete-task', 'task 완료 영수증', '구현 RED 면제가 아닙니다',
                   'preserve', '기존 실패 기록'):
        assert marker in section
    assert '단순 운영 기록 정리 절의 보고 예외' in text
