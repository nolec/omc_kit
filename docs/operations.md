# OMC Kit 운영 가이드

이 문서는 원본 저장소에서 설치와 검증을 관리하는 사람을 위한 안내입니다. [일상 작업](omc_quickstart.md)과 [선택 설치](next_project_pack.md)는 설치 프로젝트에서도 볼 수 있습니다.

## 설치와 상태 확인

[Git 복제 또는 ZIP 설치](https://github.com/nolec/omc_kit#설치)에서 만든 Kit의 가상환경을 활성화하세요. 아래 `setup`은 설치 목록 등록을 함께 사용하는 경로입니다. 기본 설치에는 `scripts/install.py`를 사용합니다.

### 원본 업데이트

Git 복제본은 Kit 루트에서 변경 사항을 확인하고 `git pull --ff-only`로 갱신합니다. ZIP은 새 폴더에 풀고 기존 원본을 보존합니다. 새 원본에 가상환경이 없으면 `python3 -m venv .venv`로 만드세요. 다음 명령은 갱신한 Kit에서 실행합니다.

```bash
target="/absolute/path/to/your-project"
source .venv/bin/activate
python3 -m pip install -r requirements.txt
python3 scripts/install.py --target "$target" --auto-update
python3 scripts/omc_install_audit.py --strict --json "$target"
```

충돌이 표시되면 강제 덮어쓰기 전에 변경 파일을 확인합니다. ZIP 원본 경로가 바뀌었다면 새 Kit에서 일반 재설치 후 대상 프로젝트의 `.omc/install-source.json`과 버전을 확인하세요.

### 설치 목록 등록과 점검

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

## 경험 검색 운영

공개 Kit의 범위는 프로젝트 지침과 스킬, 로컬 CLI입니다. 별도 파일럿에서 쓰는 세션 연결·실행 영수증 기반 누락 감시·주기적인 효과 분석은 공개판의 설치 요구 사항이나 점검 항목에 포함되지 않습니다.

1. **설치 지침** — 새로 생성한 `AGENTS.md`에는 경험 조회와 검증 메모 안내가 들어갑니다. 기존 파일에 추가하려면 지침 충돌을 확인하고 원본 Kit에서 `python3 scripts/install.py --target "$target" --with-experience-guidance`로 명시적으로 재설치합니다. 기존 파일이 필요하며 자동 업데이트와 함께 쓸 수 없습니다. 설치 후 엄격 감사를 다시 실행하세요.
2. **호출 확인** — 대상 프로젝트에서 아래 도움말과 실제 실행 기록을 확인합니다. 지침을 읽었다는 사실만으로 검색 성공을 판정하지 않습니다. 기본 설치에 새 훅을 추가할 필요는 없습니다.

```bash
python3 scripts/omc_lesson.py recall --help
python3 scripts/omc_lesson.py capture --help
```

| 조회 결과 | 운영 판단 |
|---|---|
| `matches` 또는 `history.matches` | 조회 인자를 유지하고 일반 항목은 `--inspect KEY`, 과거 자료는 `--inspect-history KEY`로 확인합니다. |
| `no_match` | 조건에 맞는 기록이 없습니다. 검색 자체가 실행되지 않은 경우와 구분합니다. |
| `incomplete`, `unavailable`, 키 불일치 | 경고와 출처를 확인합니다. 불확실한 자료를 적용하거나 다른 조회로 검증을 우회하지 않습니다. |
| 명시적 실험 `--focus` | `selected`만 상세 검토합니다. `ambiguous`는 동점, `suppressed`는 후보가 있으나 추천 보류, `no_match`는 후보 없음입니다. 선택 결과도 실행 권한을 부여하지 않습니다. |

## 경험 저장과 복구

대상 프로젝트 루트에서 `$omc-lesson`과 설치본의 `capture --help`를 기준으로 진행합니다. 아래 인자는 모두 `python3 scripts/omc_lesson.py capture` 뒤에 붙입니다. 각 단계에서 같은 프로젝트와 동일한 입력 JSON을 표준 입력으로 사용하세요.

| 단계 | 확인할 내용 |
|---|---|
| 미리보기 | 승인 옵션 없이 실행합니다. `scope=note+experience`는 직접 확인한 보고서를 포함합니다. `scope=experience`는 기존 메모를 `experience.ref`의 `note:ID`로 지정하고 보고서를 생략합니다. |
| 승인 | `candidate`일 때만 전체 필드와 근거, 부분 저장 가능성을 보여줍니다. 다음 응답에서 범위를 명시적으로 승인받은 뒤 `--approve DIGEST`에 후보의 `digest`를 사용합니다. |
| 상태 확인 | `review` 또는 중단 후에는 쓰기를 반복하지 않습니다. `--status DIGEST`에 원래 승인 지문을 전달합니다. `operation_id`와 승인 지문을 혼용하지 마세요. |
| 복구 | 완료된 단계와 남은 단계를 확인합니다. `recovery_digest`가 있고 미완료 범위를 다시 승인받은 경우에만 `--approve DIGEST --recover RECOVERY_DIGEST`를 사용합니다. |
| 보류 | 거절·무응답·중복·차단·근거 불일치 시 중단합니다. 이미 저장된 메모를 지우거나 다른 명령으로 재제안하지 않습니다. |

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

기본 WIP에는 남은 작업과 차단 사유를 기록합니다. 검증 위치만 필요하면 ID를 메모에 적고, 검증 판정까지 필요하면 [검증 참조](../README.md#wip에-검증-참조-저장)를 사용합니다. 실패 후 재검증한 경우 두 결과를 함께 남깁니다.

로컬 검증 기록에는 실행 시점, 대상 버전과 변경 상태, 설정 해시, 필수 항목별 결과, 미실행·예상 실패와 남은 차단 사유를 남깁니다. 사용자 경로와 원본 로그는 공개 문서에서 제외합니다. [릴리스 이력](../README.md#로드맵)의 수치만으로 현재 설치 상태를 판단하지 않습니다.
