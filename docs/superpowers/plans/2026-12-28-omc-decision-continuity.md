# Decision continuity Implementation Plan

> **For agentic workers:** Use superpowers-executing-plans for inline execution.

**Goal** Preserve local decision identity and distinguish partial retrieval.
**Architecture** Reuse the Lesson CLI, ranking, marker parser and WIP snapshots. Python standard library and pytest.

- [x] Add failing CLI cases in scripts/test_omc_decision.py for scope, mixed records, unavailable roots, unsafe inputs, replacement graphs and bounded output.
- [x] Add the opt-in report to scripts/omc_lesson.py and clarify WIP status in scripts/omc_context_save.py. Verify existing search and snapshot behavior.
- [x] Run configured pytest suites, compare all 13 installed targets read-only, inspect Git scope. No installation, migration or publication.

## Execution record
- Initial seven new cases failed before implementation and passed after it. A separate nonstandard retraction suffix case failed before the follow-up fix. Final targeted Decision suite passed all 33 cases.
- The full scripts run collected 7,602 cases before the last suffix case was added. Of these 7,443 passed, 44 failed and 115 skipped. All 44 passed on rerun with isolated Git environment, separate evidence paths and the installed browser. A further 54 optional browser cases passed. Remaining exclusions were 58 external Ad integration cases, two historical inputs and one RED scaffold.
- All 13 installation integrity checks passed. Existing search and Lesson diagnostics matched. Strict freshness flagged the uninstalled source change at every target. One project reported 41 unreadable or incompatible records. No migration.
- Additional offline publication check blocked two uncommitted runtime scripts. Preserve its allowlist. Isolated installation with these two scripts passed 231 contracts and smoke. This does not establish publication approval.

## STEP 1.1 · 공통 검증과 호환성
- [x] 일반 검색, 보고서, 상세 조회, WIP에 같은 형식 및 안전성 검사를 적용했다. 새 사례 14개를 추가했다. 결정·스킬 계약 56건 통과.
- [x] 설치본 13곳의 관리 파일과 영수증을 격리해 기존·신규 CLI, 스킬 지침, WIP 조합과 업데이트를 확인했다. 스킬 확인은 명령 계약에 한정한다. 실제 모델의 지침 준수는 미측정이다. 실제 프로젝트 파일 180개는 그대로다. 형식이 다른 기록 41개는 unsupported로 보존했다.
- [x] 전체 7,617건을 두 번 실행했다. 첫 실행 7,489건 통과와 Git 환경 불일치 13건 실패, 두 번째 7,501건 통과와 설치 직후 소스 해시 불일치 1건 실패다. 양쪽 모두 115건을 건너뛰었다. Git 설정 격리 후 관련 27건 통과. 설치 감사는 고정 복사본과 현재 작업본에서 각각 재실행해 통과했다. 단일 실행 전체 성공은 미확인이다.
- [x] 추가 브라우저 54건은 처음에 1건 캡처 시간 초과 후 같은 기준으로 전체 재실행해 통과했다. 외부 Ad 58건, 과거 입력 2건, RED 1건은 제외했다. Agensi 53건 통과. tools 129건 통과와 미커밋 공개 후보 차단 1건이다. 허용 목록은 유지했다. 격리한 실행 파일 2개와 스킬 2개로 설치 계약 231건 및 스모크를 통과했다. 실제 설치·커밋·공개는 수행하지 않았다.
