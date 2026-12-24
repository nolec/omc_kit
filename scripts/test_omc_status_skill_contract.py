"""
omc-wip status skill contract regression tests.

Status is a read-only diagnostic skill. It must detect stale OMC context,
separate execution artifacts from source changes, and recommend the next
workflow step without mutating session or git state.
"""
from __future__ import annotations

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MAX_NON_EMPTY_LINES = 41

REQUIRED_STATUS_SKILL_PATHS = [
    ROOT / ".agents" / "skills" / "omc-wip" / "references" / "status.md",
    ROOT / "templates" / ".agents" / "skills" / "omc-wip" / "references" / "status.md",
]
OPTIONAL_STATUS_SKILL_PATHS = [
    ROOT / ".agent" / "skills" / "omc-wip" / "references" / "status.md",
]

REQUIRED_SEQUENCE = [
    "조회 전용",
    "같은 저장소",
    "재사용",
    "python3 scripts/omc.py state status --target .",
    "종료 코드가 0이어도",
    "같은 파일",
    "OMC 미설치",
    "git -c core.fsmonitor=false status --short --branch --untracked-files=all",
    "git -c core.fsmonitor=false diff --stat HEAD",
    "git -c core.fsmonitor=false log --oneline -5",
    ".omc/notepad.md",
    "세션 불일치",
    "stale",
    "소스/스킬 변경",
    ".omc 실행 아티팩트",
    "untracked",
    "OMC 세션",
    "Git 상태",
    "변경 분류",
    "차단/주의",
    "다음 액션",
    "최신 요청 확인",
    "코드 리뷰 요청",
    "첫 미완료 작업 확인",
    "배포 조건 확인",
    "추가 작업 없음",
]

REQUIRED_BEHAVIOR_MARKERS = [
    "현재 사용자 요청",
    "latest request",
    "confirmed_request",
    "pending_request",
    "N/A",
    "이유",
    "요청 범위",
    "staged",
    "확인 불가",
    "커밋 대상 아님",
    "이벤트가 있을 때만",
    "reroute 이유",
    "delay 이유",
    "재개 조건",
    "다음 액션: 현재 필요한 행동 한 가지",
]

REQUIRED_FOCUS_MARKERS = [
    "사용자에게 보여줄 것",
    "시스템이 암묵적으로 처리",
]

REQUIRED_SAFETY_MARKERS = [
    "조회 전용 안전 항목",
    "read-only",
    "커밋 대상 아님",
    "다음 액션",
]

REQUIRED_RECOMMENDATION_MARKERS = [
    "## 다음 추천",
    "주추천 1개",
    "최신 요청 확인",
    "코드 리뷰 요청",
    "첫 미완료 작업 확인",
    "배포 조건 확인",
    "추가 작업 없음",
    "사용자 선택 대기",
    "자동으로 진행하지는 않습니다.",
]

MUTATING_COMMAND_PATTERNS = [
    r"python3 scripts/omc\.py state confirm",
    r"python3 scripts/omc\.py state init",
    r"python3 scripts/omc\.py hook session_start",
    r"\bgit add\b",
    r"\bgit commit\b",
    r"\bgit push\b",
    r"\bdeploy\b",
]

VALID_STATUS_SAMPLE = """
OMC 세션: latest request와 현재 사용자 요청 불일치 — stale 세션 불일치
Git 상태: main...origin/main [ahead 8]
변경 분류: Git staged 3개, unstaged 2개, 요청 범위 미확인, .omc 실행 아티팩트만 있음, untracked 있음
차단/주의: 기존 변경의 소유 범위 확인 필요
요청 범위: 미확인
reroute 이유: stale 세션이라 지금 task/review로 가면 요청 문맥이 엇갈린다
delay 이유: 요청 범위가 확인되지 않아 ship 판단을 보류한다
재개 조건: 현재 요청 재정렬 후 커밋 범위를 다시 확정한다
다음 액션: 최신 요청 확인
"""

VALID_STATUS_SAMPLE_WITHOUT_REROUTE = """
OMC 세션: latest request와 현재 사용자 요청 일치
Git 상태: main...origin/main [ahead 8]
변경 분류: Git staged 3개, unstaged 없음, 요청 범위 미확인, .omc 실행 아티팩트만 있음, untracked 없음
차단/주의: 요청 범위 미확인으로 기존 변경 보존
다음 액션: 사용자 선택 대기
"""

INVALID_STATUS_SAMPLE = """
현재 확정된 작업: resume hang retry
다음 1액션: 계속 진행
"""


def _read(path: Path) -> str:
    assert path.exists(), f"missing status skill path: {path.relative_to(ROOT)}"
    return path.read_text(encoding="utf-8")


def _collect_status_skill_texts(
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


def _validate_status_output(sample: str) -> list[str]:
    required_patterns = {
        "session": r"OMC 세션:\s*\S",
        "git": r"Git 상태:\s*\S",
        "classification": r"변경 분류:.*staged.*unstaged.*요청 범위.*\.omc 실행 아티팩트.*untracked",
        "warning": r"차단/주의:\s*\S",
        "next_action": r"다음 액션:.*(?:코드 리뷰 요청|최신 요청 확인|첫 미완료 작업 확인|배포 조건 확인|추가 작업 없음|사용자 선택 대기)",
    }
    failures = [
        name
        for name, pattern in required_patterns.items()
        if not re.search(pattern, sample, re.S)
    ]
    reroute_present = bool(re.search(r"reroute 이유:\s*\S", sample))
    delay_present = bool(re.search(r"delay 이유:\s*\S", sample))
    resume_present = bool(re.search(r"재개 조건:\s*\S", sample))
    conditional_count = sum((reroute_present, delay_present, resume_present))
    if conditional_count not in (0, 3):
        failures.append("conditional_reroute_bundle")
    return failures


def test_status_skill_paths_are_identical():
    texts = _collect_status_skill_texts(
        root=ROOT,
        required_paths=REQUIRED_STATUS_SKILL_PATHS,
        optional_paths=OPTIONAL_STATUS_SKILL_PATHS,
    )
    canonical = texts[".agents/skills/omc-wip/references/status.md"]
    mismatched = [name for name, text in texts.items() if text != canonical]
    assert not mismatched, f"omc-wip status skill copies differ: {mismatched}"


def test_ignored_live_agent_status_path_is_optional(tmp_path: Path):
    canonical = tmp_path / ".agents" / "skills" / "omc-wip" / "references" / "status.md"
    template_codex = tmp_path / "templates" / ".agents" / "skills" / "omc-wip" / "references" / "status.md"
    ignored_live_agent = tmp_path / ".agent" / "skills" / "omc-wip" / "references" / "status.md"

    for path in (canonical, template_codex):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("same", encoding="utf-8")

    texts = _collect_status_skill_texts(
        root=tmp_path,
        required_paths=(canonical, template_codex),
        optional_paths=(ignored_live_agent,),
    )
    assert texts == {
        ".agents/skills/omc-wip/references/status.md": "same",
        "templates/.agents/skills/omc-wip/references/status.md": "same",
    }


def test_status_skill_stays_short_enough_to_scan():
    text = _read(REQUIRED_STATUS_SKILL_PATHS[0])
    non_empty_lines = [line for line in text.splitlines() if line.strip()]
    assert len(non_empty_lines) <= MAX_NON_EMPTY_LINES, (
        f"omc-wip status has {len(non_empty_lines)} non-empty lines"
    )


def test_status_skill_avoids_duplicate_stale_wording():
    text = _read(REQUIRED_STATUS_SKILL_PATHS[0])
    assert text.count("세션 불일치") <= 2, "duplicate stale wording should be trimmed"


def test_status_skill_preserves_required_execution_order():
    text = _read(REQUIRED_STATUS_SKILL_PATHS[0])
    cursor = -1
    missing_or_reordered: list[str] = []

    for marker in REQUIRED_SEQUENCE:
        next_pos = text.find(marker, cursor + 1)
        if next_pos == -1:
            missing_or_reordered.append(marker)
        else:
            cursor = next_pos

    assert not missing_or_reordered, f"missing or reordered markers: {missing_or_reordered}"


def test_status_skill_preserves_required_behavior_markers():
    text = _read(REQUIRED_STATUS_SKILL_PATHS[0])
    missing = [marker for marker in REQUIRED_BEHAVIOR_MARKERS if marker not in text]
    assert not missing, f"missing behavior markers: {missing}"


def test_status_skill_explains_visible_vs_implicit_work():
    text = _read(REQUIRED_STATUS_SKILL_PATHS[0])
    missing = [marker for marker in REQUIRED_FOCUS_MARKERS if marker not in text]
    assert not missing, f"missing focus markers: {missing}"


def test_status_skill_declares_read_only_safety_markers():
    text = _read(REQUIRED_STATUS_SKILL_PATHS[0])
    missing = [marker for marker in REQUIRED_SAFETY_MARKERS if marker not in text]
    assert not missing, f"missing status safety markers: {missing}"


def test_status_skill_preserves_next_step_recommendation_rules():
    text = _read(REQUIRED_STATUS_SKILL_PATHS[0])
    missing = [marker for marker in REQUIRED_RECOMMENDATION_MARKERS if marker not in text]
    assert not missing, f"missing status recommendation markers: {missing}"


def test_status_skill_prioritizes_current_bottleneck_over_default_pipeline():
    text = _read(REQUIRED_STATUS_SKILL_PATHS[0])
    for marker in [
        "현재 병목 > 기본 파이프라인",
        "요청 stale 또는 문맥 엇갈림 → 최신 요청 확인",
        "사용자가 상태만 확인 중이거나 다음 단계를 아직 고르지 않음 → 사용자 선택 대기",
        "요청 범위가 확인되고 품질 확인이 병목이면 → 코드 리뷰 요청",
        "리뷰 통과 + 배포 의도 명시 + ship 차단 없음 → 배포 조건 확인",
    ]:
        assert marker in text


def test_status_skill_does_not_suggest_mutating_commands():
    text = _read(REQUIRED_STATUS_SKILL_PATHS[0])
    forbidden = [
        pattern for pattern in MUTATING_COMMAND_PATTERNS if re.search(pattern, text)
    ]
    assert not forbidden, f"status skill must stay read-only, found: {forbidden}"


def test_valid_status_output_fixture_has_required_structure():
    assert _validate_status_output(VALID_STATUS_SAMPLE) == []


def test_valid_status_output_fixture_allows_no_reroute_block():
    assert _validate_status_output(VALID_STATUS_SAMPLE_WITHOUT_REROUTE) == []


def test_invalid_status_output_fixture_exposes_weak_status_report():
    failures = _validate_status_output(INVALID_STATUS_SAMPLE)
    assert {"session", "git", "classification", "warning", "next_action"}.issubset(
        set(failures)
    )


def test_status_does_not_use_a_separate_untracked_listing():
    for path in REQUIRED_STATUS_SKILL_PATHS:
        assert "ls-files --others" not in _read(path)


def test_status_does_not_route_to_optional_reviewer():
    for path in REQUIRED_STATUS_SKILL_PATHS:
        assert "omc-review" not in _read(path)
