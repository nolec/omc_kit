"""
omc-review skill contract regression tests.

The review skill can be short, but it must still preserve scope collection,
evidence, severity buckets, and the verdict contract.
"""
from __future__ import annotations

from pathlib import Path
import re
import pytest


ROOT = Path(__file__).resolve().parents[1]
MAX_NON_EMPTY_LINES = 57

REQUIRED_REVIEW_SKILL_PATHS = [
    ROOT / ".agents" / "skills" / "omc-review" / "SKILL.md",
    ROOT / "templates" / ".agents" / "skills" / "omc-review" / "SKILL.md",
]
OPTIONAL_REVIEW_SKILL_PATHS = [
    ROOT / ".agent" / "skills" / "omc-review" / "SKILL.md",
]

REQUIRED_SEQUENCE = [
    "python3 scripts/omc.py state sync-session --target . --mode autopilot --title \"omc-review\" --request \"<현재 작업 한 줄 요약>\" --roles code_review",
    "omc_review_snapshot.py capture-review",
    "git status -sb",
    "git diff HEAD",
    "git ls-files --others --exclude-standard",
    "find . -newer .git/index",
    "python3 scripts/omc.py state status --target .",
    "필수 체크",
    "범위 확정",
    "파일:라인 근거",
    "검증 커맨드",
    "리뷰 범위",
    "파일을 직접 읽고",
    ".omc/runs",
    ".omc/lessons",
    "pipeline_run_result",
    "C1",
    "C2",
    "C3",
    "C4",
    "C5",
    "C6",
    "C7",
    "REVIEW RESULT",
    "[치명]",
    "[중대]",
    "[경미]",
    "[제안]",
    "파일:라인",
    "BLOCK",
    "REVISE",
    "APPROVE WITH NOTES",
    "APPROVE",
    "다음 추천",
    "주추천 1개",
    "자동으로 진행하지는 않습니다.",
]

REQUIRED_FOCUS_MARKERS = [
    "리뷰어가 사용자에게 바로 보여줄 것",
    "시스템이 암묵적으로 처리",
]

REQUIRED_DECISION_OUTPUT_MARKERS = [
    "decision",
    "risk",
    "next_action",
    "판정 결과",
    "리스크 요약",
    "다음 행동 1개",
]

REQUIRED_DECISION_TABLE_MARKERS = [
    "공통 결정표",
    "stage",
    "outcome",
    "user_selection_needed",
    "ship_intent_explicit",
]

REQUIRED_SAFETY_MARKERS = [
    "안전 필수 항목",
    "파일:라인",
    "VERDICT",
    "[치명]",
    "[중대]",
    "[경미]",
    "[제안]",
]

REQUIRED_COMPLETION_MARKERS = [
    "출력이 길어져도",
    "검증 커맨드",
    "판정",
    "VERDICT",
    "다음 추천",
    "생략하지 않습니다.",
]

REQUIRED_RAW_FREE_OUTCOME_MARKERS = [
    "raw-free cohort",
    "수용 / 수정 필요 / 보류",
    "record-followup",
    "추정하지 않는다",
]

REQUIRED_REVISE_MARKERS = [
    "REVISE/BLOCK",
    "REVISE/BLOCK면 수정 방향 포함",
]

VALID_REVISE_REVIEW_RECOMMENDATION_SAMPLE = """
판정: REVISE
VERDICT: REVISE
다음 추천:
- 주추천 1개, 우선순위: REVISE/BLOCK면 `우선 수정할 항목`
- APPROVE/APPROVE WITH NOTES + 배포 준비 명시 + ship_intent_explicit=yes면 `배포 준비 점검`
- APPROVE/APPROVE WITH NOTES + 배포 준비 미명시 또는 user_selection_needed=yes면 사용자 선택 대기
- 자동으로 진행하지는 않습니다.
"""

VALID_REVIEW_DECISION_OUTPUT_SAMPLE = """
decision: REVISE / APPROVE (판정 결과)
risk: HIGH / MED / LOW (리스크 요약)
next_action: 우선 수정할 항목 / 배포 준비 점검 / 사용자 선택 대기 (다음 행동 1개)
"""

VALID_REVIEW_DECISION_TABLE_SAMPLE = """
공통 결정표:
- stage: review
- outcome: revise / done
- user_selection_needed: yes / no
- ship_intent_explicit: yes / no
"""


def _read(path: Path) -> str:
    assert path.exists(), f"missing review skill path: {path.relative_to(ROOT)}"
    return path.read_text(encoding="utf-8")


def _collect_review_skill_texts(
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


def _extract_primary_recommendation(sample: str) -> str:
    in_section = False
    for raw_line in sample.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("다음 추천"):
            in_section = True
            continue
        if not in_section or not line.startswith("-"):
            continue
        if "사용자 선택 대기" in line:
            return "사용자 선택 대기"
        match = re.search(r"(우선 수정할 항목|배포 준비 점검)", line)
        if match:
            return match.group(1)
    raise AssertionError("primary recommendation not found")


def test_review_skill_paths_are_identical():
    texts = _collect_review_skill_texts(
        root=ROOT,
        required_paths=REQUIRED_REVIEW_SKILL_PATHS,
        optional_paths=OPTIONAL_REVIEW_SKILL_PATHS,
    )
    canonical = texts[".agents/skills/omc-review/SKILL.md"]
    mismatched = [name for name, text in texts.items() if text != canonical]
    assert not mismatched, f"omc-review skill copies differ: {mismatched}"


def test_approval_recording_entrypoint_includes_observation_branch():
    for path in REQUIRED_REVIEW_SKILL_PATHS:
        entrypoint = _read(path).split("## 필수 체크", 1)[0]
        assert "--cohort-session-id" in entrypoint
        assert "--cohort-taxonomy" in entrypoint
        assert "explicit_review_link_required" in entrypoint
        assert "REVIEW_RECORDED_OBSERVATION_UNOBSERVED" in entrypoint
        assert "FROZEN_INVALID" in entrypoint
        assert "덮어쓰지" in entrypoint


def test_ignored_live_agent_review_path_is_optional(tmp_path: Path):
    canonical = tmp_path / ".agents" / "skills" / "omc-review" / "SKILL.md"
    template_codex = tmp_path / "templates" / ".agents" / "skills" / "omc-review" / "SKILL.md"
    ignored_live_agent = tmp_path / ".agent" / "skills" / "omc-review" / "SKILL.md"

    for path in (canonical, template_codex):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("same", encoding="utf-8")

    texts = _collect_review_skill_texts(
        root=tmp_path,
        required_paths=(canonical, template_codex),
        optional_paths=(ignored_live_agent,),
    )
    assert texts == {
        ".agents/skills/omc-review/SKILL.md": "same",
        "templates/.agents/skills/omc-review/SKILL.md": "same",
    }


def test_review_skill_stays_short_enough_to_scan():
    text = _workflow_without_output_protocol(_read(REQUIRED_REVIEW_SKILL_PATHS[0]))
    non_empty_lines = [line for line in text.splitlines() if line.strip()]
    assert len(non_empty_lines) <= MAX_NON_EMPTY_LINES


def test_review_skill_exposes_pending_bound_raw_free_outcome_prompt():
    text = _read(REQUIRED_REVIEW_SKILL_PATHS[0])

    for marker in REQUIRED_RAW_FREE_OUTCOME_MARKERS:
        assert marker in text


def test_review_skill_records_an_immutable_candidate_receipt():
    text = _read(REQUIRED_REVIEW_SKILL_PATHS[0])

    for marker in (
        "show-review-diff",
        "seal-review-output",
        "omc_review_snapshot.py record-review",
        "--review-evidence",
        "candidate_scope_sha256",
        "review receipt",
    ):
        assert marker in text


def test_review_skill_preserves_required_execution_order():
    text = _read(REQUIRED_REVIEW_SKILL_PATHS[0])
    cursor = -1
    missing_or_reordered: list[str] = []

    for marker in REQUIRED_SEQUENCE:
        next_pos = text.find(marker, cursor + 1)
        if next_pos == -1:
            missing_or_reordered.append(marker)
        else:
            cursor = next_pos

    assert not missing_or_reordered, f"missing or reordered markers: {missing_or_reordered}"


def test_review_skill_explains_visible_vs_implicit_work():
    text = _read(REQUIRED_REVIEW_SKILL_PATHS[0])
    missing = [marker for marker in REQUIRED_FOCUS_MARKERS if marker not in text]
    assert not missing, f"missing focus markers: {missing}"


def test_review_skill_declares_decision_risk_next_action_contract():
    text = _read(REQUIRED_REVIEW_SKILL_PATHS[0])
    missing = [marker for marker in REQUIRED_DECISION_OUTPUT_MARKERS if marker not in text]
    assert not missing, f"missing review decision markers: {missing}"


def test_review_skill_is_provider_neutral_and_does_not_require_external_findings():
    text = _read(REQUIRED_REVIEW_SKILL_PATHS[0])
    assert "외부 리뷰 findings" not in text
    assert "omc_review_findings.py" not in text


def test_review_skill_declares_common_decision_table_axes():
    text = _read(REQUIRED_REVIEW_SKILL_PATHS[0])
    missing = [marker for marker in REQUIRED_DECISION_TABLE_MARKERS if marker not in text]
    assert not missing, f"missing review decision table markers: {missing}"


def test_review_skill_declares_non_negotiable_review_contract():
    text = _read(REQUIRED_REVIEW_SKILL_PATHS[0])
    missing = [marker for marker in REQUIRED_SAFETY_MARKERS if marker not in text]
    assert not missing, f"missing review safety markers: {missing}"


def test_review_skill_forces_completion_section_even_for_long_output():
    text = _read(REQUIRED_REVIEW_SKILL_PATHS[0])
    missing = [marker for marker in REQUIRED_COMPLETION_MARKERS if marker not in text]
    assert not missing, f"missing completion markers: {missing}"


def test_review_skill_requires_fix_direction_for_revise_and_block():
    text = _read(REQUIRED_REVIEW_SKILL_PATHS[0])
    missing = [marker for marker in REQUIRED_REVISE_MARKERS if marker not in text]
    assert not missing, f"missing revise markers: {missing}"


def test_review_skill_recommendations_match_verdict_buckets():
    text = _read(REQUIRED_REVIEW_SKILL_PATHS[0])
    required_markers = [
        "다음 추천",
        "우선순위",
        "REVISE/BLOCK",
        "우선 수정할 항목",
        "APPROVE/APPROVE WITH NOTES",
        "배포 준비 명시",
        "배포 준비 점검",
        "사용자 선택 대기",
        "배포 준비 미명시",
        "자동으로 진행하지는 않습니다.",
    ]
    missing = [marker for marker in required_markers if marker not in text]
    assert not missing, f"missing review recommendation markers: {missing}"


def test_review_skill_next_recommendation_lines_each_resolve_to_one_action():
    text = _read(REQUIRED_REVIEW_SKILL_PATHS[0])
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
            "REVISE/BLOCK" in line or "APPROVE/APPROVE WITH NOTES" in line
        ):
            lines.append(line)
    assert lines, "expected review recommendation lines"
    for line in lines:
        actions = re.findall(r"(우선 수정할 항목|배포 준비 점검|사용자 선택 대기)", line)
        assert len(actions) == 1, f"line must resolve to one action: {line}"


def test_review_recommendation_fixture_identifies_revision():
    assert _extract_primary_recommendation(VALID_REVISE_REVIEW_RECOMMENDATION_SAMPLE) == "우선 수정할 항목"


def test_valid_review_decision_output_fixture_declares_review_specific_meaning():
    for marker in REQUIRED_DECISION_OUTPUT_MARKERS:
        assert marker in VALID_REVIEW_DECISION_OUTPUT_SAMPLE


def test_valid_review_decision_table_fixture_declares_common_axes():
    for marker in REQUIRED_DECISION_TABLE_MARKERS:
        assert marker in VALID_REVIEW_DECISION_TABLE_SAMPLE


def test_review_recommendation_fixture_keeps_single_next_action_per_state():
    sample = """
다음 추천:
- REVISE/BLOCK면 `우선 수정할 항목`
- APPROVE/APPROVE WITH NOTES + 배포 준비 명시 + ship_intent_explicit=yes면 `배포 준비 점검`
- APPROVE/APPROVE WITH NOTES + 배포 준비 미명시 또는 user_selection_needed=yes면 사용자 선택 대기
"""
    lines = [line.strip() for line in sample.splitlines() if line.strip().startswith("-")]
    for line in lines:
        actions = re.findall(r"(우선 수정할 항목|배포 준비 점검|사용자 선택 대기)", line)
        assert len(actions) == 1, f"line must resolve to one action: {line}"


def test_review_skill_prioritizes_current_bottleneck_over_default_pipeline():
    text = _read(REQUIRED_REVIEW_SKILL_PATHS[0])
    for marker in [
        "현재 병목 > 기본 파이프라인",
        "REVISE/BLOCK면 `우선 수정할 항목`",
        "배포 준비 명시 + ship_intent_explicit=yes면 `배포 준비 점검`",
        "배포 준비 미명시 또는 user_selection_needed=yes면 내부 라우팅은 사용자 선택 대기",
        "화면에는 실제 선택",
    ]:
        assert marker in text


def _workflow_without_output_protocol(text):
    body, separator, protocol = text.partition('\n## Machine output contract\n')
    assert separator and text.count('\n## Machine output contract\n') == 1
    protocol, _, example = protocol.partition('\n## Codex 판정 생성 예제\n')
    example = example.split('\n## Codex 외부 원문 발행 예제\n',1)[0]
    assert len([line for line in protocol.splitlines() if line.strip()]) <= 9
    if example:
        match=re.search(r'<!-- OMC_DECISION_CALL:BEGIN -->\s*```python\n(.*?)\n```\s*<!-- OMC_DECISION_CALL:END -->',example,re.S)
        assert match and example.count('<!-- OMC_DECISION_CALL:BEGIN -->')==1
        assert len(match.group(1).splitlines()) <= 24
        assert len([line for line in example.splitlines() if line.strip()]) <= 29
    for marker in ('detached_v1', 'omc-output/v1', 'publish', 'complete-task',
                   '사용자 최종 답변에 붙이지 않는다', 'legacy_inline',
                   '출력 실패', '구형으로 우회하지 않는다'):
        assert marker in protocol, marker
    return '\n'.join(line for line in body.splitlines() if not line.startswith('기계 기록의 단계:'))


def test_review_copies_require_detached_output_contract():
    for path in REQUIRED_REVIEW_SKILL_PATHS:
        _workflow_without_output_protocol(_read(path))


def test_tracked_antigravity_review_matches_current_template():
    deployed = ROOT / '.agents/skills/omc-review/SKILL.md'
    template = ROOT / 'templates/.agents/skills/omc-review/SKILL.md'
    assert deployed.read_bytes() == template.read_bytes()
    assert deployed.stat().st_mode & 0o777 == template.stat().st_mode & 0o777


def test_review_source_preparation_keeps_budget_and_full_contract():
    text=_workflow_without_output_protocol(_read(REQUIRED_REVIEW_SKILL_PATHS[0]))
    assert len([line for line in text.splitlines() if line.strip()])<=57
    for marker in ('capture-review','seal-review-output','record-review','validate-ship'):
        assert marker in _read(REQUIRED_REVIEW_SKILL_PATHS[0])


def test_conditional_review_preparation_and_mission_require_full_reference():
    for path in REQUIRED_REVIEW_SKILL_PATHS:
        text = _read(path)
        assert 'references/release-and-mission.md' in text and '먼저 읽고' in text
        detail = (path.parent / 'references/release-and-mission.md').read_text()
        for marker in ('expected-path', 'validate-ship=READY', 'proposal-validate',
                       '설정 승인은 검사 실행 승인이 아니며', 'prepare/check',
                       '단일 작업 V0', '부모 실행기', '완료 가드', '자동 진입 금지'):
            assert marker in detail


def _decision_call_example():
    texts=[_read(path) for path in REQUIRED_REVIEW_SKILL_PATHS]
    assert texts[0]==texts[1]
    match=re.search(r'<!-- OMC_DECISION_CALL:BEGIN -->\s*```python\n(.*?)\n```\s*<!-- OMC_DECISION_CALL:END -->',texts[0],re.S)
    assert match,'review must contain the actual capability/render invocation example'
    return match.group(1)


def test_review_uses_derived_decision_and_real_example():
    code=_decision_call_example()
    assert 'capabilities' in code and 'render_decision' in code and 'render-decision' in code


def test_review_decision_example_runs_real_cli(tmp_path):
    import subprocess,sys,json
    cli=ROOT/'scripts/omc_output_contract.py'
    r=subprocess.run([sys.executable,'-B','-c',_decision_call_example(),str(cli),
        '--stage','review','--verdict','APPROVE','--risk','low','--user-selection-needed','false'],
        cwd=tmp_path,capture_output=True,text=True,timeout=10)
    assert r.returncode==0,r.stderr
    payload=json.loads(r.stdout.split('OMC_OUTPUT: ',1)[1].split(' -->',1)[0])
    assert payload['next_skill'] is None and payload['user_selection_needed'] is False
    assert list(tmp_path.iterdir())==[]


@pytest.mark.parametrize('kind',['missing','false','string','integer','bad_json','failed','bad_modes','bad_schema'])
def test_review_example_rejects_unsupported_protocol(tmp_path,kind):
    import subprocess,sys,json
    cap={'schema_version':'omc-output-record/v1','output_modes':['legacy_inline','detached_v1']}
    if kind!='missing':cap['render_decision']={'false':False,'string':'true','integer':1}.get(kind,True)
    if kind=='bad_modes':cap['output_modes']='detached_v1'
    if kind=='bad_schema':cap['schema_version']='unknown'
    log=tmp_path/'calls.jsonl';cli=tmp_path/'legacy.py'
    cli.write_text('import sys,json\nfrom pathlib import Path\np=Path('+repr(str(log))+')\nwith p.open("a") as f:f.write(json.dumps(sys.argv[1:])+"\\n")\n'
        +'print('+repr('invalid json' if kind=='bad_json' else json.dumps(cap))+')\nraise SystemExit('+str(7 if kind=='failed' else 0)+')\n')
    r=subprocess.run([sys.executable,'-B','-c',_decision_call_example(),str(cli),
        '--stage','review','--verdict','APPROVE','--risk','low','--user-selection-needed','true'],
        cwd=tmp_path,capture_output=True,text=True,timeout=10)
    assert r.returncode==2 and not r.stdout,r.stdout+r.stderr
    assert '지원' in r.stderr
    assert [json.loads(line) for line in log.read_text().splitlines()]==[['capabilities']]
    assert not (tmp_path/'.omc').exists()


def _source_example():
    text=(ROOT/'templates/.agents/skills/omc-review/SKILL.md').read_text()
    match=re.search(r'<!-- OMC_SOURCE_CALL:BEGIN -->\s*```python\n(.*?)\n```\s*<!-- OMC_SOURCE_CALL:END -->',text,re.S)
    assert match,'missing executable source staging example'
    return match.group(1)


def test_source_staging_example_real_cli(tmp_path):
    import subprocess,sys,json,hashlib,time,importlib.util
    cli=ROOT/'scripts/omc_output_contract.py'
    spec=importlib.util.spec_from_file_location('source_example_contract',cli);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    state=tmp_path/'.omc/state';state.mkdir(parents=True)
    (state/'latest.json').write_text(json.dumps({'latest_confirmed_session_id':'s'}))
    source=tmp_path.parent/(tmp_path.name+'-external.txt')
    stage='review'
    kw=dict(stage=stage,risk='low',user_selection_needed=True)
    if stage=='review':kw['verdict']='APPROVE'
    else:kw.update(verdict='PROCEED',reason_code='all_gates_passed')
    source.write_text('검증 근거\n'+m.render_decision(**kw));before=source.read_bytes()
    r=subprocess.run([sys.executable,'-B','-c',_source_example(),str(cli),str(tmp_path),stage,'example',str(source),hashlib.sha256(before).hexdigest(),'60'],capture_output=True,text=True)
    assert r.returncode==0,r.stderr
    assert '판정:' in r.stdout and 'OMC_OUTPUT' not in r.stdout
    assert source.read_bytes()==before
    manifest=tmp_path/'.omc/state/output-records/s/example/manifest.json'
    assert manifest.is_file()


def test_source_staging_example_unsupported_stops_before_prepare(tmp_path):
    import subprocess,sys,json
    log=tmp_path/'calls';cli=tmp_path/'old.py'
    cli.write_text('import sys,json\nfrom pathlib import Path\nwith Path('+repr(str(log))+').open("a") as f:f.write(json.dumps(sys.argv[1:])+"\\n")\nprint(json.dumps({"output_modes":["detached_v1"]}))\n')
    r=subprocess.run([sys.executable,'-B','-c',_source_example(),str(cli),str(tmp_path),'review','r','/missing','0'*64,'60'],capture_output=True,text=True)
    assert r.returncode==2 and not r.stdout and '지원' in r.stderr
    assert [json.loads(x) for x in log.read_text().splitlines()]==[['capabilities']]
    assert not (tmp_path/'.omc').exists()


def test_review_copy_check_rejects_changed_codex_appendix(monkeypatch):
    canonical = (ROOT/'templates/.agents/skills/omc-review/SKILL.md').read_text()
    assert '\n## Codex ' in canonical
    texts = {'.agents/skills/omc-review/SKILL.md': canonical,
             'templates/.agents/skills/omc-review/SKILL.md': canonical,
             '.agent/skills/omc-review/SKILL.md': canonical + '\nchanged appendix\n'}
    monkeypatch.setattr(__import__(__name__), '_collect_review_skill_texts', lambda **kwargs: texts)
    with pytest.raises(AssertionError, match='skill copies differ'):
        test_review_skill_paths_are_identical()
