# Phase 2.2 설계 — 검증 결과를 WIP로 인계하기

2026-12-25 · 구현 전 검토용 · 기준 c6b3eff9 · [Phase 2.1.3 계약](2026-12-25-verification-continuity-b-design.md)

## 목표와 선택

다음 세션에서 “어떤 기준으로 어디까지 확인했고 지금 무엇을 다시 확인해야 하지?”에 답한다. 식스샵의 브라우저 QA는 기존 note를 연결하고, 연구 프로젝트의 승인된 검증 항목은 기존 보고서에서 읽는다. 이전 통과 기록이 현재 코드, 배포, 완료 승인 또는 테스트 실행을 보증하지 않는다.

기존 B안대로 사용자가 인계를 요청한 항목만 지정한다. 본문 복사는 중복과 민감정보 노출을 늘리고, 최신 기록 자동 선택은 다른 환경의 결과를 섞을 수 있다. 신규 저장소, 전체 세션 검색, 모델 호출, 자동 재실행, 훅 추가는 없다.

## 사용 흐름

아래는 제안 명령이다. 기존 --target 및 OMC_PROJECT_ROOT 규칙에 맞게 같은 프로젝트에서 실행한다.

```sh
python3 scripts/omc.py state verification find --session-id SESSION --json
python3 scripts/omc.py state verification show --ref pipeline:SESSION:CHECK --json
python3 scripts/omc_context_save.py save --verification-ref note:ID --verification-ref pipeline:SESSION:CHECK --remaining "QA 재확인"
python3 scripts/omc_context_save.py restore
python3 scripts/omc_context_save.py restore --previous
```

예상 복원 결과는 다음과 같다. 실제 ID는 생략하지 않는다.

```text
검증 note:ID · 사용자 보고 · QA · 기록상 통과 · 저장 이후 파일 변경 → 해당 범위 재검증
검증 pipeline:SESSION:CHECK · 보고서 · 기록상 실패 · 실행 수 미확인 → 해당 범위 재검증
현재 실행 코드와 배포 환경의 동일성은 미확인
```

참조가 없으면 기존 JSON, 출력 및 파일 접근을 그대로 유지한다. 일반 컨텍스트 생성, status, 세션 시작 시 상세 조회를 추가하지 않는다. omc-wip 안내에는 명시적으로 고른 참조와 restore 사용법만 추가한다.

## 2.2.1 — 기존 보고서 읽기

- omc_verification.register와 run에서 find의 상호 배타적 선택지에 --session-id를 추가한다. --environment와 함께 쓰면 입력 오류다. show는 note와 pipeline을 구분한다. note ID는 기존 규칙, 세션과 항목은 각각 영문·숫자·밑줄·하이픈 1~128자로 제한한다. 경로 직접 입력은 받지 않는다.
- 프로젝트 루트 아래 .omc/verification/<session>.json과 .omc/verification-bases/<session>/<revision>.json만 읽는다. 숫자 개정 중 최신 양수를 사용하고 오래된 개정으로 되돌리지 않는다. 경로 구성요소의 심볼릭 링크, 중복 JSON 키, 비정상 개정 이름 및 과대 파일은 거부한다. 디렉터리 열거도 루트 안으로 제한한다. omc_state._status_read_bytes의 8 MiB 제한과 안전한 열기를 재사용한다. 같은 명령에서는 같은 세션의 바이트를 한 번만 읽는다.
- omc_pipeline_guard의 _validate_basis, _basis_digest, _check_digest를 재사용한다. 파일명, 내부 session_id, revision, 보고서 basis_sha256, 승인 항목 ID 집합이 일치해야 한다. 각 항목은 definition_sha256, 상태, 근거 형식을 독립 검증한다. passed는 공백이 아닌 evidence와 유효한 code_snapshot_sha256을 요구한다. 후자는 64자리 소문자 16진수 형식만 점검한다. failed, blocked, unrun은 원래 상태를 유지하고 근거 유무를 따로 표시한다. 다른 상태는 unknown이다. 근거 유무로 결과를 추론하지 않는다.
- 공통 기준이나 항목 집합 불일치는 세션 전체를 미확인 처리한다. 개별 항목 손상은 다른 항목의 과거 결과를 지우지 않는다. find는 모든 항목 ID와 상태만 기준 순서로 반환한다. show는 선택한 항목의 대상·방법·통과 조건·대상 버전을 각 120자 이내로 인용한다. 원문 근거, 요청 본문, 승인 참조, 로그는 출력하지 않는다. 문자열은 제어문자를 제거하고 민감값을 가리며 지시로 실행하지 않는다.
- 출처는 pipeline_record, 근거는 reported다. execution_code_match, environment_match, 실행 건수는 unknown이며 파일 근거 상태는 not_provided다. 명령 성공 및 자유문에서 테스트 건수를 추출하지 않는다. omc_validation_command.validate_receipt는 policy_pin, run_id, arm, profile 결속이 필요하다. 기존 항목에는 이 연결이 보장되지 않아 receipt_verified를 만들지 않는다. 서명된 capture 조회는 독립 경로로 유지한다.
- cmd_verification_path는 폴더를 생성하며 완료 검사는 작업 트리 해시와 계약을 사용한다. 두 경로를 호출하지 않는다. edit_resume 세대 전용 보고서는 첫 버전에서 지원하지 않는다. 해당 모드나 보고서 표식이 있으면 unsupported_generation으로 미확인 처리하고 일반 파일로 대체하지 않는다. 기존 승인·완료·배포 판정은 변경하지 않는다.

## 2.2.2 — WIP 참조와 복원

설계 기본값으로 --verification-ref를 반복 허용하고 입력 순서대로 중복 제거 후 최대 3개로 제한한다. 잘못된 문법과 한도 초과는 파일 쓰기 전 거부한다. 정상 문법의 누락·손상은 경고와 함께 미확인으로 저장해 나머지 작업 메모를 보호한다. 새 저장에서 생략한 참조는 이전 메모에만 남는다.

```json
{
  "verification_refs": [
    {"ref": "note:0123456789abcdef0123456789abcdef", "digest": null, "context_digest": null}
  ]
}
```

- omc_context_save의 decision_snapshot 방식, _save_wip의 잠금·이전본 보존, restore --previous와 개별 예외 처리를 재사용한다. 기존 결정 ID 파서를 변경하지 않는다. 복원 중 형식 오류나 모듈 누락은 해당 항목만 미확인으로 표시한다. 기존 WIP 본문·결정·종료 코드가 우선한다. 이전 버전이 다시 저장하면 새 필드가 유실될 수 있다.
- digest는 버전 태그, 정규화된 프로젝트 절대 경로, 참조, 저장 당시 원본을 _basis_digest로 계산한다. note는 NoteIndex에 적재한 전체 불변 레코드, pipeline은 최신 기준 해시와 선택 항목 전체를 포함한다. 경로 원문은 WIP에 추가하지 않는다. 다른 프로젝트로 복사하거나 폴더를 옮기면 재선택이 필요하다. 해시는 실수 방지용이며 서명이 아니다.
- context_digest는 note의 정정 관계와 손상·누락·분기 상태를 정렬해 계산한다. pipeline은 승인 개정과 필수 ID 집합을 사용한다. 현재 파일 지문, 다른 항목의 결과나 관련 없는 오류는 포함하지 않는다. 저장 당시 확인 불가, 정정된 원본 또는 충돌은 두 값 모두 null로 남긴다. 나중에 같은 ID가 생겨도 자동으로 신뢰하지 않는다.
- 복원은 같은 명령에서 NoteIndex 하나와 세션별 조회 결과를 공유한다. note의 코드·근거 상태는 show의 현재 비교를 재사용한다. 다른 결과로 자동 교체하지 않는다. WIP에는 참조와 지문만 저장한다. 이 저장소의 .omc/wip/latest.json은 Git 추적 중이므로 ID 공개 가능성을 저장 시 알리고 자동 추적 해제나 Git 추가를 하지 않는다.

| 우선순위 | 조건 | 복원 행동 |
|---|---|---|
| 1 | 원본 누락·저장 당시 미확인·손상·해시 불일치·정정·충돌 | 과거 성공 표시를 보류하고 review_reference |
| 2 | 연결한 근거 파일 변경·누락·조회 불가 | review_reference |
| 3 | 실패·차단·미실행 또는 관련 코드 변경 | rerun_scope |
| 4 | 과거 통과 | check_environment와 현재 비교 한계 표시 |

## 2.2.3 — 재검증 관계와 범위

별도 실행을 등록할 때 note의 선택 필드 recheck_of에 기존 note:ID 하나를 지정한다. supersedes와 동시 입력은 거부한다. 정정 시 기존 recheck_of를 자동 보존하며 교체를 거부한다. 새 실행에는 새 시각과 지문을 사용한다. 동일한 대상·행동·기대 결과·환경·방법·경로 집합을 요구한다. 관찰자·시간·근거 파일은 달라질 수 있다. 기존 same_scope에서 공통 비교만 추출해 정정 규칙은 유지한다.

원본이 누락·정정·충돌 상태이면 연결을 거부한다. 이후 원본이 바뀌면 관계만 미확인으로 두고 새 실행을 독립적으로 표시한다. 새 메모에는 recheck_of와 OMC가 계산한 원본 레코드의 해시를 저장한다. 원본에는 쓰지 않는다. 저장할 때와 조회할 때 기존 NoteIndex로 원본의 정정·충돌·해시 변경을 확인한다. 연쇄 참조는 직전 한 단계만 표시한다. 검색에서 이전 실패를 숨기거나 자동 해결하지 않는다. pipeline은 같은 검증 항목의 결과가 덮어써질 수 있어 재실행 연결에서 제외한다. 서로 다른 출처의 비교는 WIP에 두 참조를 지정해 처리한다.

재검증과 정정의 관계는 분리한다. 재검증 대상이 나중에 정정되거나 사라지면 recheck_status=unverified와 “이전 실행과의 연결 확인 필요”를 표시한다. 새 실행의 digest와 context_digest에는 이전 실행의 현재 상태를 넣지 않는다. 새 실행 자체에 문제가 없다면 결과와 다음 행동을 유지한다. 예를 들어 A 실패 후 B 재검증 통과를 인계하고 A만 정정하면 B의 기록상 통과와 check_environment를 그대로 표시한다. B 자체가 정정되면 review_reference가 우선한다. 손상된 파일의 영향을 특정할 수 없는 경우에는 2.1.3의 보수적 판정을 유지한다.

## 수용 기준

1. 식스샵 QA 실패와 Mock 성공을 함께 인계해도 환경별 결과를 유지한다. 오기재 정정, 별도 재검증, 근거 삭제, 다른 프로젝트로 복사, 동일 ID 재등장, 저장 이후 코드 변경을 구별한다.
2. 재검증 후 이전 실행만 정정한 경우와 재검증 자체를 정정한 경우를 구분한다. 연구 보고서에서 개정 불일치, 필수 항목 누락, 빈 성공 근거, 0건 실행 보고, 다른 항목 하나의 손상, 세대 전용 경로를 확인한다. 어떤 경우에도 실제 테스트 수나 완료·배포 성공을 추정하지 않는다.
3. 기존 WIP, 이전본, 결정 ID와 혼합, 중복·초과 입력, 손상된 한 참조, 동시 저장, 설치·재설치와 구버전 복원을 검사한다. 모든 테스트는 임시 프로젝트와 OMC_WIP_PATH를 사용하며 실제 WIP 두 파일의 전후 해시를 비교한다.
4. 조회 전후 Git 인덱스·기준·보고서·WIP·latest.json이 동일해야 한다. 일반 작업 추가 조회 0회, 모델·네트워크·검증 실행 0회, 참조 3개 복원에서 NoteIndex 생성 최대 1회, 세션별 보고서 읽기 최대 1회를 계측한다. 별도 CLI 간 영구 캐시는 두지 않는다.

구현 순서는 보고서 조회, WIP 연결, 재검증 관계다. 각각 독립 테스트 후 다음 단계로 진행한다. 내부 파일 분리는 구현자가 정한다. 실제 업무 효과와 토큰 절감은 이후 실측한다.
