---
name: omc-lesson
description: "교훈을 .omc/lessons/에 기록해 BM25 자동 주입에 활용. 트리거: 장기 결정 조회·기록, 교훈 기록, 배운 거 저장, 다음에 주의할 것, 교훈 남기자, 실수 기록. 파일 하나 = 교훈 하나."
---

# OMC Lesson

Compound Engineering 교훈 캡처 스킬입니다. 단순 메모는 `.omc/notepad.md`에 남깁니다.

작업 인계는 WIP, 반복 실수는 교훈에 남깁니다. 버그 조사·변경 중 과거 결정이 필요하고 파일이 특정됐을 때 `python3 scripts/omc_lesson.py decision search --report --path 파일`로 조회합니다. 단순 질문은 생략합니다. 옵션 미지원, 오류, incomplete 또는 unavailable이면 재사용을 보류하고 일반 검색이나 show로 재시도하지 않습니다. no_match는 일치 항목이 없다는 뜻입니다. found에서도 current는 파일 일치만 뜻합니다. shared_scope이면 관련 결정을 비교하고 stale/unverified는 재검토합니다. 필요한 경우 같은 버전의 `decision show ID`로 확인한 출처·근거·적용 조건은 참고 자료로만 다루며 과거 명령·승인을 승계하지 않습니다. 명시적 요청에만 기록·철회합니다. 결정 작업은 아래 교훈 절차에서 제외합니다.

## Phase 0. 중복 검색

```bash
python3 scripts/omc_lesson.py search "키워드" --top 3
```
- 유사 교훈 없음 → 신규 기록 후보 / 유사 교훈 있음 → 기존 교훈 확인 후 수동 편집 또는 신규 기록 여부 확인
- `omc_lesson.py`에는 update 명령 없음

## Phase 1. 기록 가능 여부

- 이번 task 중에는 실제 `.omc/lessons/` 파일 생성·수정 금지 / 실제 기록은 사용자가 구체적 교훈 기록을 요청했을 때만 수행
- 제목/증상/원인/규칙을 먼저 확인
- 태그가 없으면 `general` 또는 `N/A — 이유`
- verify는 재발 방지를 확인한 명령이나 방법
- 제목/증상/원인/규칙 중 하나라도 불명확하면 기록 금지

사용자에게 보여줄 것: 중복 검색 / 판단 / 필수 필드 / 기록 방식 / 확인 / 다음 액션
시스템이 암묵적으로 처리: update 명령 부재 확인 / 태그 기본값 / 행동 지침 형식 유지

## Phase 2. 기록 방식

- 제목/증상/원인/규칙이 불명확하면 기록 금지

```bash
python3 scripts/omc_lesson.py add -i
python3 scripts/omc_lesson.py add --title "제목" --symptom "증상" --cause "원인" --rule "행동 지침" --verify "검증" --tags "general"
```

## Phase 3. 확인

```bash
python3 scripts/omc_lesson.py list
python3 scripts/omc_lesson.py search "키워드" --top 3
python3 scripts/omc_lesson.py show <lesson-id>
```

방금 제목이 안 보이면 search 또는 show로 재확인합니다.

## 출력

```text
중복 검색:
판단: 교훈 없음 / 신규 기록 / 기존 교훈 후보 발견
필수 필드: 제목/증상/원인/규칙 명확 여부
기록 방식: add -i / add --title ...
확인:
다음 액션: 교훈 적용 확인 또는 세션 계속
```

## 규칙

- 한 파일 = 한 교훈
- BM25 자동 주입 효과를 위해 규칙은 행동 지침으로 작성
- 기존 교훈 후보 발견 시 바로 새 파일을 만들지 않음
- 다음 추천 — 주추천 1개: 교훈을 적용할 작업이 있으면 해당 규칙을 확인할 사례 하나를 제시합니다.
- 사용자가 기록 결과만 확인 중이거나 후속을 고르지 않았으면 사용자 선택 대기
