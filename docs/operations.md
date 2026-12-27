# OMC Kit 운영 가이드

이 문서는 원본 저장소에서 설치와 검증을 관리하는 사람을 위한 안내입니다. [일상 작업](omc_quickstart.md)과 [선택 설치](next_project_pack.md)는 설치 프로젝트에서도 볼 수 있습니다.

## 설치와 상태 확인

원본 저장소에서 대상 경로를 지정합니다. 첫 줄의 경로는 실제 프로젝트 루트로 바꾸세요. 이미 설치한 곳을 점검만 한다면 두 번째 줄은 건너뜁니다.

```bash
target=/absolute/path/to/project
python3 scripts/omc.py setup --target "$target"
python3 scripts/omc_install_audit.py --strict --json "$target"
python3 scripts/omc_doctor.py --target "$target"
```

- 여러 저장소는 감사 명령에 대상 경로를 차례로 전달합니다. 설치 목록을 사용하는 경우 `python3 scripts/omc.py installation-registry status`로 등록 기능 상태를 확인합니다.
- 감사 결과의 `verification_status`, `source_freshness_status`, `quality_gate_readiness`를 각각 확인합니다. 설치 영수증 검사, 원본과의 동기화, 게이트 준비 여부는 서로 다른 판단입니다.
- 기존 영수증과 로컬 수정이 충돌하면 차이를 먼저 확인합니다. 기본 설치에서 세션 초기화나 Git 훅 활성화를 전제로 하지 않습니다.

## 품질 게이트

이 절부터 명령은 **설치 프로젝트 루트**에서 실행합니다. Kit 자체의 출하 검사는 [별도 계약](quality_gate_contract.md)을 따릅니다.

```bash
python3 scripts/omc_quality_gate.py --target . status
```

| 상태 | 다음 작업 |
| --- | --- |
| `unconfigured` | CI와 프로젝트 검증 명령을 확인하고 [설정 제안 절차](omc_quality_gates.md)를 따릅니다. |
| `invalid` | 출력의 `reason`을 읽고 설정 형식, 근거 파일과 해시를 대조합니다. |
| `approval_required`, `approval_stale`, `full_scope_approval_required` | 명령, 범위, 변경된 근거와 전체 실행 비용을 재검토한 뒤 승인합니다. |
| `ready` | 실행할 수 있습니다. 결과는 아직 확인되지 않았습니다. |

`.omc/quality-gates.json`의 명령과 실행 환경을 확인한 뒤 검사를 실행합니다. 이 명령은 프로젝트가 지정한 프로그램을 실제로 실행합니다.

```bash
python3 scripts/omc_quality_gate.py --target . run
```

전체 `status`와 각 항목의 `id`, `required`, `status`, 종료 코드, 출력을 함께 확인합니다. 필수 검사가 하나라도 통과하지 못하면 전체 결과는 `blocked`입니다. 필수 사전 검사가 실패했다면 실행되지 않은 후속 항목도 확인합니다.

예를 들어 현재 코드의 회귀 검사, 과거 버전 호환성, 현재 원본 무결성을 각각 필수 항목으로 운영할 수 있습니다. 과거 버전에서 재현에 성공해도 현재 파일과 등록된 해시가 다르면 전체 판정은 차단됩니다. 등록 근거를 바꾸기 전에 변경 의도와 재검증 범위를 확인합니다. 같은 테스트를 두 항목의 통과 수에 중복 집계하지 않습니다.

## 커밋 범위와 완료 기록

```bash
git diff --cached --name-status --no-renames
git diff --cached
python3 scripts/omc.py scope-check --target . --expected-path src/example.py
```

예시 경로를 실제 커밋 대상 파일로 바꿉니다. 테스트와 OMC 파일을 커밋에서 제외하는 로컬 정책을 사용할 때는 삭제·이름 변경도 확인합니다. 무시 규칙은 이미 추적하거나 스테이징한 파일을 자동으로 제외하지 않습니다. 개인 전역 ignore와 커밋 차단기는 설치 환경별 설정입니다.

잘못 스테이징한 파일은 기존 부분 스테이징과 사용자 작업을 확인한 뒤 해당 경로만 `git restore --staged -- 경로`로 제외합니다. 작업 파일은 남지만 인덱스의 부분 선택은 해제됩니다. 다시 staged diff를 확인하세요.

OMC 완료 기록을 사용하는 작업에서는 설치 감사의 `completion_hook`과 실제 완료 기록을 대조합니다. 기본 설치만으로 자동 기록을 가정하지 않습니다. 훅이 없거나 기록에 실패했다면 대상 세션과 최신 커밋을 먼저 확인합니다. 해당 작업의 커밋이 맞을 때만 아래 명령으로 완료 기록을 남깁니다.

```bash
python3 scripts/omc.py state complete --target .
python3 scripts/omc.py state status --target .
```

완료 기록을 만들기 위해 같은 변경을 다시 커밋하지 않습니다.

## 로컬 디스크 정리와 Git 보호

`omc-cleanup`은 읽기 전용 점검 스킬입니다. 아래 절차는 별도 로컬 도구 `~/.local/bin/omc-safe-clean`과 해당 정리 정책이 있는 환경에만 적용됩니다. 도구가 없거나 차단하면 대상을 보존합니다.

1. 이번 작업에서 생성했고 재생성 가능하며 사용이 끝난 개별 파일과 빈 폴더만 확인합니다. 원본, 백업, 복구 자료, 공유 캐시는 보존합니다.
2. 모든 깊이에서 대소문자와 관계없이 `.git` 파일·디렉터리 및 상위 경로를 제외합니다. `.git`과 `.omc` 내부로 내려가지 않습니다. 연결 작업 트리, 서브모듈, bare 저장소와 별도 객체 저장소도 보호합니다.
3. 심볼릭 링크를 따라가지 않고 실제 절대 경로를 확인합니다. `~/.local/bin/omc-safe-clean -- "$path"`로 사전 점검해 경로와 `REVIEW` 값을 사람이 대조합니다.
4. 정리 권한이 있는 경우에만 검토한 값을 사용해 `~/.local/bin/omc-safe-clean --apply "$review" -- "$path"`를 실행합니다. 여러 경로는 동일한 순서를 유지합니다. 불일치 시 재발급하거나 우회하지 않습니다.

## 인계와 검증 이력

기본 WIP에는 남은 작업과 차단 사유를 기록합니다. 검증 위치만 필요하면 ID를 메모에 적고, 검증 판정까지 필요하면 [검증 참조](../README.md#WIP에-검증-참조-저장)를 사용합니다. 실패 후 재검증한 경우 두 결과를 함께 남깁니다.

로컬 검증 기록에는 실행 시점, 대상 버전과 변경 상태, 설정 해시, 필수 항목별 결과, 미실행·예상 실패와 남은 차단 사유를 남깁니다. 사용자 경로와 원본 로그는 공개 문서에서 제외합니다. [릴리스 이력](../README.md#로드맵)의 수치만으로 현재 설치 상태를 판단하지 않습니다.
