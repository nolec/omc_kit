"""
omc-task skill contract regression tests.

The task skill is intentionally short, but it must still preserve the
execution gates that keep OMC from becoming a loose prompt template.
"""
from __future__ import annotations

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MAX_NON_EMPTY_LINES = 55

REQUIRED_TASK_SKILL_PATHS = [
    ROOT / "templates" / ".agents" / "skills" / "omc-task" / "SKILL.md",
]
OPTIONAL_TASK_SKILL_PATHS = [
    ROOT / ".agent" / "skills" / "omc-task" / "SKILL.md",
]

REQUIRED_SEQUENCE = [
    "python3 scripts/omc_guard.py sync-require --target . --mode autopilot --title \"omc-task\" --request \"<현재 작업 한 줄 요약>\" --roles senior_coding --work-class \"<implementation|synthetic|document_only|benchmark_maintenance>\" --completion-action \"<start|continue|preserve>\" --for \"task\"",
    "Guard 실행 전에 작업 성격을 분류",
    "필수 체크",
    "CONTRACT 등록",
    "RED 등록",
    "TDD 게이트",
    "PHASE 1",
    "CONTRACT",
    "PHASE 2",
    "DESIGN",
    "PHASE 3",
    "RED",
    "python3 scripts/omc_pipeline_guard.py red-done <테스트파일>",
    "PHASE 4",
    "GREEN",
    "PHASE 5",
    "REFACTOR",
    "PHASE 6",
    "python3 scripts/omc_tdd_check.py --staged",
    "PHASE 7",
    "COMPOUND ENGINEERING",
    "$omc-review",
    "다음 추천",
    "주추천 1개",
    "자동으로 진행하지는 않습니다.",
]

REQUIRED_FOCUS_MARKERS = [
    "사용자에게 보여줄 단계",
    "시스템이 암묵적으로 처리",
]

REQUIRED_DECISION_OUTPUT_MARKERS = [
    "decision",
    "risk",
    "next_action",
    "구현 상태",
    "변경 위험도",
    "다음 스킬 1개",
]

REQUIRED_DECISION_TABLE_MARKERS = [
    "공통 결정표",
    "stage",
    "outcome",
    "user_selection_needed",
]

REQUIRED_SAFETY_MARKERS = [
    "안전 필수 항목",
    "CONTRACT",
    "RED",
    "TDD GATE",
    "Handoff",
    "작은 후속 수정",
    "범위 분리",
    "OMC_REQUIRE_WORK_CLASS_LOCK",
    "OMC_WORK_CLASS_LOCK_PRIVATE_KEY_FILE",
    "OMC_TRUSTED_WORK_CLASS_LOCK_PUBLIC_KEY",
    "work_id",
    "continue",
    "preserve",
]


def _read(path: Path) -> str:
    assert path.exists(), f"missing task skill path: {path.relative_to(ROOT)}"
    return path.read_text(encoding="utf-8")


def _collect_task_skill_texts(
    *,
    root: Path,
    required_paths: tuple[Path, ...] | list[Path],
    optional_paths: tuple[Path, ...] | list[Path],
) -> dict[str, str]:
    texts = {path.relative_to(root).as_posix(): _read(path) for path in required_paths}
    texts.update(
        {
            path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
            for path in optional_paths
            if path.exists()
        }
    )
    return texts


def test_task_skill_paths_are_identical():
    """Live, mirror, and template copies must stay in lockstep."""
    texts = _collect_task_skill_texts(
        root=ROOT,
        required_paths=REQUIRED_TASK_SKILL_PATHS,
        optional_paths=OPTIONAL_TASK_SKILL_PATHS,
    )
    canonical = texts["templates/.agents/skills/omc-task/SKILL.md"]
    mismatched = [name for name, text in texts.items() if text != canonical]
    assert not mismatched, f"omc-task skill copies differ: {mismatched}"


def test_workspace_entry_guidance_is_preserved_in_repository_skills(installed_omc_target):
    """Distributed guidance must retain isolation, replay and fresh TDD rules."""
    for relative in ("omc-task/SKILL.md", "omc-plan/references/workflow.md"):
        live = installed_omc_target / ".agents/skills" / relative
        template = ROOT / "templates/.agents/skills" / relative
        text = live.read_text(encoding="utf-8")
        assert live.read_bytes() == template.read_bytes(), relative
        for marker in ("workspace-entry", "--intent start", "--intent continue",
                       "ticket", "WORKSPACE_READY", "새 CONTRACT", "실제 실패"):
            assert marker in text, (relative, marker)


def test_repository_plan_guidance_contract_without_installation():
    import test_omc_state_record_confirm as state_contract
    state_contract.test_generated_plan_guidance_pins_review_route_and_render_contract(
        None, "repository"
    )


def test_repository_task_guidance_contract_without_installation():
    import test_omc_state_record_confirm as state_contract
    state_contract.test_guidance_tier_rules_apply_without_unconditional_red(ROOT / "templates")


def test_task_skill_preserves_exact_live_capture_command():
    """Compression must retain every required capture argument."""
    expected = (
        "python3 scripts/omc_completion_observation.py live-capture --target . "
        "--report <임시보고> --verification-output <임시검증> [--unrun <항목>]"
    )
    for path in REQUIRED_TASK_SKILL_PATHS:
        assert expected in _read(path), path


def test_ignored_live_agent_skill_path_is_optional(tmp_path: Path):
    """Clean checkouts may not have the ignored .agent live mirror."""
    canonical = tmp_path / ".agents" / "skills" / "omc-task" / "SKILL.md"
    template_codex = tmp_path / "templates" / ".agents" / "skills" / "omc-task" / "SKILL.md"
    ignored_live_agent = tmp_path / ".agent" / "skills" / "omc-task" / "SKILL.md"

    for path in (canonical, template_codex):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("same", encoding="utf-8")

    texts = _collect_task_skill_texts(
        root=tmp_path,
        required_paths=(canonical, template_codex),
        optional_paths=(ignored_live_agent,),
    )
    assert texts == {
        ".agents/skills/omc-task/SKILL.md": "same",
        "templates/.agents/skills/omc-task/SKILL.md": "same",
    }


def _task_sections(text):
    sections = {'core': [], 'transfer': [], 'prebound': [], 'workspace': []}
    current = 'core'
    fence = None
    for line in text.splitlines():
        marker = re.match(r'^(`{3,}|~{3,})(.*)$', line)
        if marker:
            run, tail = marker.groups()
            if fence is None: fence = (run[0], len(run))
            elif run[0] == fence[0] and len(run) >= fence[1] and not tail.strip(): fence = None
        if fence is None and re.match(r'^#{1,3} ', line):
            current = ('workspace' if line == '## Codex 자동 독립 작업 준비 (A)'
                       else 'transfer' if line == '## 검증된 동일 커밋 이관의 별도 완료 경로'
                       else 'prebound' if line == '### 사전 승인된 비교 실행의 진입'
                       else 'core')
        sections[current].append(line)
    return tuple('\n'.join(sections[key]) for key in ('core', 'transfer', 'prebound', 'workspace'))


def test_task_skill_stays_short_enough_to_scan():
    text = _workflow_without_output_protocol(_read(REQUIRED_TASK_SKILL_PATHS[0]))
    core, transfer, prebound, workspace = _task_sections(text)
    assert workspace and len([line for line in workspace.splitlines() if line.strip()]) <= 12
    for marker in ('workspace-entry', '--intent start', '--intent continue',
                   'ticket', 'WORKSPACE_READY', '새 CONTRACT', '실제 실패'):
        assert marker in workspace
    assert transfer and len([line for line in transfer.splitlines() if line.strip()]) <= 36
    for marker in ('complete-transfer', 'register-transfer', 'RED', '보존'):
        assert marker in transfer
    assert prebound and len([line for line in prebound.splitlines() if line.strip()]) <= 12
    for marker in ('task-context', 'policy_sha256', 'basis_sha256', '실패는 중단'):
        assert marker in prebound
    assert len([line for line in core.splitlines() if line.strip()]) <= MAX_NON_EMPTY_LINES


def test_task_skill_preserves_required_execution_order():
    """Shortening the skill must not reorder or drop safety gates."""
    text = _read(REQUIRED_TASK_SKILL_PATHS[0])
    cursor = -1
    missing_or_reordered: list[str] = []

    for marker in REQUIRED_SEQUENCE:
        next_pos = text.find(marker, cursor + 1)
        if next_pos == -1:
            missing_or_reordered.append(marker)
        else:
            cursor = next_pos

    assert not missing_or_reordered, f"missing or reordered markers: {missing_or_reordered}"


def test_task_skill_explains_visible_vs_implicit_steps():
    """The shortened skill should distinguish user-visible gates from implicit work."""
    text = _read(REQUIRED_TASK_SKILL_PATHS[0])
    missing = [marker for marker in REQUIRED_FOCUS_MARKERS if marker not in text]
    assert not missing, f"missing focus markers: {missing}"


def test_task_skill_declares_decision_risk_next_action_contract():
    text = _read(REQUIRED_TASK_SKILL_PATHS[0])
    missing = [marker for marker in REQUIRED_DECISION_OUTPUT_MARKERS if marker not in text]
    assert not missing, f"missing decision output markers: {missing}"


def test_task_skill_declares_common_decision_table_axes():
    text = _read(REQUIRED_TASK_SKILL_PATHS[0])
    missing = [marker for marker in REQUIRED_DECISION_TABLE_MARKERS if marker not in text]
    assert not missing, f"missing task decision table markers: {missing}"


def test_task_skill_declares_non_negotiable_safety_markers():
    """Compression must still keep visible safety gates and range-separation rules."""
    text = _read(REQUIRED_TASK_SKILL_PATHS[0])
    missing = [marker for marker in REQUIRED_SAFETY_MARKERS if marker not in text]
    assert not missing, f"missing safety markers: {missing}"


def test_task_skill_recommendations_cover_success_and_unknown_failures():
    text = _read(REQUIRED_TASK_SKILL_PATHS[0])
    required_markers = [
        "다음 추천",
        "우선순위",
        "구현 완료 + 게이트 통과",
        "$omc-review",
        "사용자 선택 대기",
        "실패 원인 불명",
        "$omc-investigate",
        "자동으로 진행하지는 않습니다.",
    ]
    missing = [marker for marker in required_markers if marker not in text]
    assert not missing, f"missing task recommendation markers: {missing}"


def test_task_skill_next_recommendation_lines_each_resolve_to_one_action():
    text = _read(REQUIRED_TASK_SKILL_PATHS[0])
    lines = []
    in_section = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("## 다음 추천"):
            in_section = True
            continue
        if in_section and line.startswith("## "):
            break
        if in_section and (
            "구현 완료 + 게이트 통과" in line
            or "구현 완료 + 사용자가 일단 결과만 확인하려는 상태" in line
            or "실패 원인 불명" in line
        ):
            lines.append(line)
    assert lines, "expected task recommendation lines"
    for line in lines:
        actions = re.findall(r"(\$omc-[a-z-]+|사용자 선택 대기)", line)
        assert len(actions) == 1, f"line must resolve to one action: {line}"


def test_task_skill_prioritizes_current_bottleneck_over_default_pipeline():
    text = _read(REQUIRED_TASK_SKILL_PATHS[0])
    for marker in [
        "현재 병목 > 기본 파이프라인",
        "구현 완료 + 게이트 통과면 `$omc-review`",
        "구현 완료 + 사용자가 일단 결과만 확인하려는 상태면 내부 라우팅은 사용자 선택 대기",
        "화면에는 `결과를 확인한 뒤 리뷰 진행 여부를 알려주세요.`",
        "실패 원인 불명 → `$omc-investigate`",
    ]:
        assert marker in text


def _workflow_without_output_protocol(text):
    body, separator, protocol = text.partition('\n## Machine output contract\n')
    assert separator and text.count('\n## Machine output contract\n') == 1
    assert len([line for line in protocol.splitlines() if line.strip()]) <= 9
    for marker in ('detached_v1', 'omc-output/v1', 'publish', 'complete-task',
                   '사용자 최종 답변에 붙이지 않는다', 'legacy_inline',
                   '출력 실패', '구형으로 우회하지 않는다'):
        assert marker in protocol, marker
    return '\n'.join(line for line in body.splitlines() if not line.startswith('기계 기록의 단계:'))


def test_task_copies_require_detached_output_contract():
    for path in REQUIRED_TASK_SKILL_PATHS:
        _workflow_without_output_protocol(_read(path))


def test_task_peer_heading_sections_do_not_hide_later_core_requirements():
    assert '_task_sections' in globals(), 'peer heading partition is missing'
    text='intro\n## Codex 자동 독립 작업 준비 (A)\nworkspace\n## 검증된 동일 커밋 이관의 별도 완료 경로\ntransfer\n```bash\n# comment\ncomplete-transfer\n```\n## 승인된 비구현 캐시 정리의 완료 경로\nmaintenance\n'
    core,transfer,prebound,workspace=_task_sections(text)
    assert 'workspace' in workspace and 'maintenance' not in workspace
    assert 'maintenance' in core and 'transfer' not in core
    assert 'transfer' in transfer and 'maintenance' not in transfer
    assert '# comment' in transfer and 'complete-transfer' in transfer


def test_release_preparation_details_are_required_reference():
    for path in REQUIRED_TASK_SKILL_PATHS:
        text = _read(path)
        assert '최종 후보 준비' in text and 'references/verification.md' in text
        assert '릴리스 의도' in text and '먼저 읽' in text
        detail = (path.parent / 'references/verification.md').read_text().split('## 최종 후보 준비 — 릴리스 의도가 있을 때', 1)[1]
        for marker in ('최종 커밋', 'expected-path', 'validate-ship=READY',
                       '설정 승인은 검사 실행 승인이 아니며', '해시만으로 과거 문서',
                       'prepare/check', '과거 receipt·원문을 삭제하거나 포인터를 복사',
                       '실제 모델의 안내 준수'):
            assert marker in detail
