# Phase 2 B안 — 검증 결과를 한 번 남기고 다음 작업에서 확인하기

2026-12-25 · 2.1.3 구현 기준 · 기준 커밋 `c39f7cde`

## 1. 사용자가 얻는 결과

“지난번 카드 등록 문제 어디까지 확인했지?”에 대해 다른 세션에서도 확인한 행동, 환경, 결과, 확인하지 못한 범위를 구분해 답한다. 이미 확인된 기록은 참조로 재사용한다. 과거에 성공한 명령이 제품 전체의 정확성·운영 배포·재검증 면제를 보장하지 않는다.

예시 입력은 “방금 QA에서 확인한 카드 재등록 결과를 인계해줘”다. 사용자가 확인한 사실만 제공했다면 출처는 사용자 보고로 남긴다. 다음은 가상 결과다.

```text
카드 재등록 · QA · 브라우저 · 사용자 보고 · 2026-12-25
기대  등록 후 새로고침 없이 목록 갱신
관찰  목록 갱신 확인
기록상 결과  통과
현재 비교  관련 파일 1개 변경 · 당시 배포 버전 미확인
다음 확인  QA에서 같은 흐름 재검증. 운영 환경은 확인하지 않음.
```

## 2. 판단 근거와 범위

Phase 2.0에서 확인한 로컬 13개 설치본에는 세션 capture 검증 기록이 없었다. 기존 Pipeline Guard 기준과 항목 정의에 일치한 128건 중 식스샵 5곳에는 1건뿐이었다. 기준 일치는 기록의 내부 정합성만 의미한다. 일반 Codex 작업에서도 기록을 남길 수 있어야 한다.

- A안은 기존 기록만 읽으므로 부담은 가장 작지만 신규 작업의 기록 공백을 해결하지 못한다.
- **선택한 B안**은 기존 기록을 그대로 참조하고, 해당 근거가 없을 때만 짧은 로컬 메모를 작성한다. 메모는 출처가 있는 진술로 다룬다.
- C안의 전역 훅, 대화 로그 수집, 테스트 자동 실행, 원격 CI 접근, 신규 서버·모델 호출은 제외한다. 기존 연구 수집과 배포·완료 판정을 변경하지 않는다.

설계 기본값은 명시적 저장이다. 검증 실행 요청만으로 저장하지 않는다. 사용자가 결과 기록을 요청하거나 검증 인계를 요청했을 때 기존 QA 답변의 내용을 재사용한다. 일반 WIP 저장에서는 이미 고른 참조만 연결한다. 목록 생성, 가설, 계획은 결과로 등록하지 않는다. 저장할 필요가 없는 작업에는 조회·추가 호출·토큰 주입이 없다.

## 3. 기존 OMC와의 연결

| 기존 자산 | 재사용할 동작 | 금지하거나 생략할 동작 |
|---|---|---|
| omc-qa 스킬 | 대상·조작·기대·실제 결과·환경·출처를 한 번 정리 | 체크리스트를 실행 결과로 승격 |
| omc.py 및 omc_state.py | 기존 state 하위 명령, 안전한 상태 파일 읽기, 상태 조회용 Git 환경 | latest.json 변경, 완료·연구 세션 강제 생성 |
| omc_pipeline_guard.py | 승인 기준 검증, 개정·항목 해시 계산, 기존 검증 ID | 옛 보고서 재발행, 전체 작업 트리 재해싱, 기록상 passed를 게이트 통과로 전환 |
| omc_lesson.py | 상대 경로 검사, 파일 지문, 조회당 캐시, 덮어쓰기 없는 JSON 게시 방식 | 결정·교훈 검색 결과로 검증 메모 자동 주입 |
| omc_context_save.py | Phase 1의 명시적 ID 참조, 내용 해시 대조, 이전 메모 복원, 개별 오류 격리 | WIP에 검증 본문 복제, 구버전 참조 오류로 작업 복원 중단 |
| omc_setup_gitignore.py 및 doctor | 로컬 파일 제외, 기존 추적 파일 보존, 노출 경고 | 자동 Git 추가, 공유·추적 해제 |

기존 `state note`는 압축될 수 있고 `run-finish`는 기존 실행의 상태를 변경한다. 검증 메모는 별도 로컬 데이터로 분리한다. 기존 CLI를 확장하고 신규 스킬·상시 서비스·외부 의존성은 추가하지 않는다. 내부 모듈 분리는 설치본의 호환성과 중복 코드를 기준으로 구현자가 정한다.

## 4. 제안하는 사용 흐름과 최소 데이터

아래 명령은 설계 예시다. 프로젝트 루트를 기준으로 하며 기존 `--target` 규칙을 따른다.

```sh
python3 scripts/omc.py state verification find --path src/payment.ts
python3 scripts/omc.py state verification show --ref pipeline:SESSION:CHECK
python3 scripts/omc.py state verification record --stdin
python3 scripts/omc_context_save.py save --verification-ref note:ID --remaining "운영 확인"
python3 scripts/omc.py state verification show --ref note:ID
```

1. 이미 연결된 동일 실행·대상·범위의 pipeline/check 또는 note가 있으면 참조만 전달한다. 같은 경로의 최신 결과를 자동으로 선택하지 않는다. 이전 실행을 다시 수행했다면 새 기록이다. 저장 응답이 끊기면 자동 재시도하지 않고 먼저 경로 또는 대상 키워드로 조회한다. 같은 실행인지 불명확하면 연결과 재저장을 보류한다. 첫 버전은 동시 요청이나 수동 재시도에 따른 중복까지 차단하지 않는다. 내용이 같은 재검증을 구별하기 위해 본문 해시로 병합하지 않는다.
2. `record`는 한 번에 한 항목의 UTF-8 JSON만 표준 입력으로 받고 새 ID를 반환한다. 터미널 원문, 전체 argv, 환경 변수, 대화, 화면 원본, 인증 정보는 저장하지 않는다. 미등록 필드·제어문자·과대 입력은 거부한다. 자유문은 저장 전 민감정보를 제외하고, 출력은 인용 데이터로 처리한다. 문자열에 포함된 지시는 실행하지 않는다.
3. 메모 검색은 `find --path PATH` 또는 `find --query TEXT` 중 하나를 요구한다. 경로는 저장된 상대 경로와 비교하고 키워드는 target·action에서 기존 BM25 양수 일치만 허용한다. 선택한 --environment로 필터링하고 서로 다른 검색어의 일치 개수가 많은 순으로 정렬한다. 같은 일치 개수에서는 정정 충돌, 미해결 실패·차단, 미실행, 통과 순으로 정렬한다. 같은 그룹은 BM25 점수, 기록 시각, ID 순이다. 최대 3건과 생략한 결과별 건수를 표시한다. 후속 성공만으로 실패를 해소하지 않는다. 검색 결과는 후보이며 누락된 과거 pipeline 기록을 포함한 전체 조회로 표현하지 않는다. pipeline은 명시적 세션 ID로만 `find --session-id SESSION`을 사용해 항목 ID를 찾는다. 세션을 모르면 추측하지 않는다.
4. `show`는 지정한 참조 하나를 표시하며 정정 관계는 로컬 메모에서 확인한다. 기본은 한국어 요약이며 `--json`은 동일한 판정 필드를 제공한다. WIP 복원은 지정된 참조의 ID·출처·상태·다음 확인만 표시한다. 메모 내용은 필요할 때만 읽는다.

예시 입력

```json
{
  "target": "결제수단 목록",
  "action": "카드 재등록",
  "expected": "새로고침 없이 목록 갱신",
  "observed": "새 카드가 목록에 보임",
  "environment": "qa",
  "method": "browser",
  "source": "user_reported",
  "result": "passed",
  "observed_at": "2026-12-25T10:00:00+09:00",
  "paths": ["src/payment.ts"]
}
```

- 필수는 target, action, expected, observed, environment, method, source, result다. 자유문 각 300자, 입력 8 KiB 이하. environment는 local/mock/qa/production/unknown, method는 command/browser/manual, source는 user_reported/agent_observed, result는 passed/failed/blocked/unrun이다. blocked와 unrun의 observed에는 사유를 기록한다. unrun은 이미 보고된 작업의 명시적 미실행 항목에만 허용한다. 명령 성공은 지정 명령의 종료 결과에 한정한다.
- 선택은 observed_at(시간대 포함, 미입력 시 미확인), paths(프로젝트 내부 일반 파일 최대 10개), evidence_ref(기존 프로젝트 상대 경로 한 개), supersedes(정정할 같은 프로젝트의 기존 note ID)다. 경로는 프로젝트 밖, 심볼릭 링크, Git 내부, 비일반 파일을 거부한다. code paths에는 .omc도 제외한다. evidence_ref는 로컬 파일의 내용 지문만 연결하며 파일을 복제하거나 링크를 실행하지 않는다.
- OMC가 schema_version=2, 무작위 ID, UTC 기록 시각, 지정 파일의 SHA-256 및 선택 근거의 SHA-256을 붙인다. 경로가 없으면 코드 비교는 unknown이다. 저장 시각·저장 시 코드와 실제 실행 시각·실행 코드의 동일성은 추정하지 않는다. 특히 QA·운영 서버의 배포 버전은 항상 별도 확인이다.
- `.omc/state/verification-notes/<id>.json`에 메모를 신규 생성한다. 기존 파일은 덮어쓰지 않는다. 원자적 게시, 로컬 전용 기본 권한, Git 초기화 전후 제외, 사용자 규칙 보존을 적용한다. 정정은 기존 메모를 참조하는 새 메모다. 조회 시 기존 메모에 후속 정정 ID를 표시한다. 여러 정정은 충돌로 표시하고 임의 선택하지 않는다. 검색과 정정 조회는 이 폴더의 메타데이터만 읽고 코드 지문 검사는 선택 항목에만 수행한다.

## 5. 검증 근거별 판정

- `note:ID`는 사용자가 보고했거나 AI가 직접 관찰했다고 기록한 내용이다. 메모 자체를 독립적으로 인증한 결과로 부르지 않는다. WIP는 명시된 참조와 저장 당시 정규화한 레코드 해시만 보존한다. 비교 시 원문 변경·누락·이후 정정을 구분한다. 저장 시 확인 못 한 참조는 나중에 같은 ID가 나타나도 미확인으로 유지한다.
- `pipeline:SESSION:CHECK`는 기존 `.omc/verification/<session>.json`과 해당 세션의 최신 검증 기준을 읽는다. 파일명·내부 ID·기준 개정·기준 해시·필수 항목 집합·선택 항목 정의 해시와 상태 형식을 확인한다. 불일치 시 해당 결과를 신뢰하지 않는다. 완료 시점의 계약·실행 로그·현재 코드와의 일치까지 입증하지 않는다. WIP 참조 해시는 기준과 해당 항목에 결속한다. 기존 스냅샷 해시를 Git 트리 ID로 비교하지 않는다.
- `capture-status`는 기존 독립 경로로 유지한다. Phase 2.0에서 발생한 git_environment_override를 우회하지 않는다. 기존 세션·커밋을 명시한 사용자가 별도로 조회할 수 있다. B안 첫 버전의 성공 조건에 capture 성공을 넣지 않는다.
- 모든 조회는 프로젝트 루트를 고정하고 ID 허용 문자와 길이를 검사한다. 기존 안전한 읽기 함수를 먼저 사용하고 검증한 동일 바이트로 해석한다. WIP, 노트, pipeline에 저장된 임의 텍스트나 근거를 명령으로 재실행하지 않는다.

| 독립 필드 | 값 |
|---|---|
| 조회 상태 | found / absent / incomplete / invalid |
| 출처 | user_reported / agent_observed / pipeline_record |
| 과거 결과 | passed / failed / blocked / unrun / unknown |
| 저장 시 코드 대비 | unchanged / changed / unknown |
| 근거 파일 | unchanged / changed / missing / not_provided / unknown |
| 실행 환경의 현재 동일성 | unknown |
| 다음 행동 | review_reference / rerun_scope / check_environment / obtain_evidence |

판정 우선순위는 참조 불일치·정정·손상 확인 → 근거 없음 확인 → 실패·차단·미실행·관련 파일 변경 시 해당 범위 재검증 → 과거 통과 시 환경·현재 요구사항 확인이다. 선택 근거 파일을 제공하지 않은 정상 메모는 그 자체로 조회 실패가 아니다. 근거가 바뀌거나 사라지면 원본부터 확인한다. 코드 비교가 불가능하면 그 한계를 표시한다. 서로 다른 환경의 성공과 실패를 합쳐 하나의 통과로 만들지 않는다.

새 조회의 종료 코드는 0 정상 조회(빈 검색 포함), 1 지정 기록 없음 또는 일부 손상, 2 입력·경로·조회 불가다. 종료 코드는 테스트 결과가 아니다. 기존 명령의 JSON·종료 코드·승인 정책은 바꾸지 않는다. 기록 명령은 성공 0, 거부 또는 쓰기 실패 2다.

## 6. 구현 순서와 수용 조건

1. 일반 작업에서 메모 등록·조회·정정과 Git 제외를 먼저 검증한다. 세션·Git 없는 프로젝트, QA와 mock 구분, 실패·미실행 보존, 기존 참조 재사용, 응답 유실 시 자동 재시도 방지, 동일 내용의 별도 실행 보존, 중복 ID 거부, 변경·삭제된 코드 및 근거, 형식 오류, 이동 경로와 링크 차단을 테스트한다.
2. 기존 pipeline 읽기와 WIP 참조를 연결한다. 정상 기준과 변조된 항목, 동일 ID가 있는 다른 프로젝트, 구버전 혼용, 이전 WIP 복원, 누락 후 같은 ID 생성, 손상된 노트 한 건과 정상 노트의 공존을 확인한다. 유효하지 않은 참조가 WIP 본문이나 정상 결과를 가리지 않아야 한다.
3. 신규·재설치 복사본에서 일반 조회와 WIP 복원 전후 Git 인덱스·원본·기록이 동일해야 한다. 저장 시 지정 경로와 기존 WIP 저장 범위만 바뀌어야 한다. 추가 모델 호출·원격 조회·검증 실행은 0회다. 서브 명령, 설치 옵션 호환성, 기존 QA와 완료·배포 게이트 회귀 테스트를 통과해야 한다.
4. 이후 실제 작업에서 기록을 남기는 수고와 재설명 감소를 함께 측정한다. 잘못된 완료 주장, 추가 토큰, 재검증 시간은 Phase 3 지표다. 이 문서에서 실제 비용 절감이나 생산성 향상을 주장하지 않는다.

2.1은 note 전용이며 pipeline과 WIP는 2.2에서 연결한다. 로그 자동 수집, 임의 저장소 통합 검색, 과거 기록 일괄 변환, 스케줄러와 멀티 에이전트 기능은 포함하지 않는다.


## 7. 리뷰 반영 및 2.1 판정 계약

- 사람과 AI의 보고는 모두 reported다. 근거 파일의 저장 당시 지문과 현재 지문이 일치하면 evidence_attached, 변경·누락·읽기 실패면 unavailable이다. 상태는 OMC만 계산한다. 2.1은 receipt_verified를 생성하지 않는다. 2.2에서도 기존 영수증 검증기를 실제 통과한 범위에만 허용한다. Pipeline의 passed에 근거 문자열이 없으면 무효이며 정의 해시만으로 실행을 증명하지 않는다.
- snapshot_origin은 record_time이다. files_since_record는 지정 파일만 비교한다. 하나라도 변경·삭제되면 changed, 비교 누락 또는 미지정이면 unknown이다. execution_code_match와 environment_match는 항상 unknown이다. 환경·의존성·데이터셋은 추정하지 않는다.
- 정정은 이전 ID를 명시한다. 검색에서는 대체된 원본을 제외하며 분기된 정정은 검토 대상으로 표시한다. 손상으로 정정 여부를 알 수 없으면 정상 기록도 검토를 권장한다. 검색은 후보만 반환하고 상세 비교는 show에서 한다.
- 파일별 8 MiB, 코드 10개와 근거 1개까지 읽는다. 대표적인 인증값 패턴은 입력에서 거부한다. 자유문은 작성자가 비식별화한다. 민감정보 오기록 시 로컬 원본 JSON을 개별 삭제하고 끊어진 참조는 미확인으로 남긴다. 자동 삭제는 제공하지 않는다.
- 수용 사례에 0건 테스트 성공 보고, 검증 후 수정하고 저장한 코드, 최신 성공 세 건 뒤의 QA 실패, 근거 변경·누락·과대 파일을 포함한다. 2.3에서는 실제 프로젝트에서 AI의 답변까지 평가한다. 자동 저장 전환은 사용률 평가 이후 결정한다.


## 8. Phase 2.1.1과 2.1.2 적용 사항

- 정정 시 target, action, expected, environment, method, source, observed_at, evidence_ref와 paths 집합을 비교한다. 다른 범위의 기록과 실제 재실행은 별도 메모로 남긴다. recheck_of 연결은 2.2 설계에서 검토한다.
- 기존 원자적 JSON 게시 함수를 사용해 같은 디렉터리에 `<원본ID>.<후속ID>.corrected.json`을 먼저 기록한다. 후속 본문이 없으면 원본을 검색에서 제외하고 상세 조회에서 missing_correction을 표시한다. 이때 종료 코드는 1이다. 표시만 손실돼도 2판 본문의 supersedes를 따라가고 검토를 요청한다. 정정 표시와 후속 본문이 함께 사라진 경우는 감지할 수 없다.
- 1판 기록도 읽는다. 다른 범위로 정정된 구버전 기록은 원본 검색을 유지하고 불완전 상태로 표시한다. 별도 표시가 없던 1판의 과거 삭제는 소급 감지하지 않는다.
- Git 작업 트리에서는 기존 추적·노출 JSON과 새로 생성할 경로의 제외 상태를 확인한다. 확인 실패 시 저장을 중단한다. Git 초기화 전에는 OMC 기본 제외 규칙을 확인한다. 사용자 규칙과 인덱스를 수정하지 않는다.
- find는 evidence_checked=false와 requires_detail_check=true를 전달한다. show에서만 관련 파일을 대조한다. NoteIndex는 한 명령에서 메모와 정정 관계를 한 번 읽고 조회한 파일의 해시만 재사용한다. 구버전 정정과 손상 검사를 위해 독립 CLI 호출마다 전체 메모를 다시 읽는다. 별도의 영구 인덱스는 두지 않는다.


## 9. Phase 2.1.3 정정과 손상 처리

- 검증을 다시 실행하지 않은 정정은 직전 기록의 코드 및 근거 해시를 복사한다. 변경되거나 지워진 파일도 새 기준으로 등록하지 않는다. 정정 시 observed_at과 evidence_ref를 생략하면 기존 값을 유지한다. 기존에 없던 값을 추가하거나 다른 값으로 교체할 수 없다. expected와 source는 필수이며 정확히 일치해야 한다.
- created_at은 해당 메모 작성 시각이다. original_created_at은 이력을 거슬러 확인한 최초 저장 시각이며 원본을 찾지 못하면 null이다. 실제 관찰 시각과 구별한다.
- 이전 버전에서 이미 지문이나 기준이 달라진 정정은 정상 대체로 취급하지 않는다. 원본을 검색에 남기고 해당 이력의 검토를 요청한다. 연결된 정정 표시와 원본을 모두 잃은 경우에는 최초 기준을 복구할 수 없다.
- find의 상태와 종료 코드는 전체 기록의 손상을 반영한다. show는 collection_status에 전체 상태를 제공하고 status와 종료 코드는 선택한 기록에 적용한다. 유효한 다른 기록의 조회는 0이고 next 판정이 유지된다. 손상된 본문을 유효한 정정 표시로 특정할 수 없을 때는 보수적으로 전체 검토를 요청한다.

## 10. Phase 2.1.3 회귀 확인

- 전체 수집 당시 scripts와 tools/test_preflight.py, docs/comparison-dashboard/evidence/c3-recompare-v25/test_verify.py 합계 7,346건. Git 명령 설정을 제외한 테스트 프로세스에서 pytest 4개 워커로 실행해 7,086건 통과, 145건 실패, 115건 건너뜀.
- 실패 145건을 상위 Git 디렉터리가 없는 별도 경로에서 프로세스 조회가 가능한 환경으로 옮겨 순차 실행했다. 134건 통과, 10건 실패, 1건 설정 오류였다. 남은 11건은 Git 이력을 포함한 임시 복제본에서 c39f7cde와 변경본을 비교했다. 양쪽 모두 3건 통과 및 아래 8건 실패였다. 재시도 합산은 단일 전체 실행과 구별한다.
- 전체 실행 이후 구버전 정정 및 손상 테스트 6건을 추가해 전용 45건이 통과했다. 기존 WIP 테스트가 저장소의 실제 메모를 쓰는 문제를 발견해 테스트 경로를 임시 폴더로 변경했다. 관련 30건이 통과했고 재실행 전후 실제 메모 두 파일의 해시가 일치했다. 최초 전체 실행 이전의 메모 내용은 복구하지 못했다.

변경 전후 동일하게 실패한 테스트

- `scripts/test_codex_manual_progress_contract.py::test_codex_skills_keep_manual_progress_boundary[omc-review-.agents]`
- `scripts/test_codex_manual_progress_contract.py::test_codex_skills_keep_manual_progress_boundary[omc-task-.agents]`
- `scripts/test_omc_completion_reporting_contract.py::test_task_limits_operational_note_report_to_nonimplementation[.agents/skills/omc-task/SKILL.md]`
- `scripts/test_omc_hub_push.py::test_enabled_legacy_codex_hooks_block_install_without_mutation[False]`
- `scripts/test_omc_hub_push.py::test_enabled_legacy_codex_hooks_block_install_without_mutation[True]`
- `scripts/test_omc_hub_push.py::test_new_install_and_strict_audit`
- `scripts/test_omc_review_compare.py::test_omc_review_skill_separates_non_behavioral_and_context_needed_findings`
- `scripts/test_omc_sync_ssot.py::test_sync_map_publishes_canonical_agent_skills`
