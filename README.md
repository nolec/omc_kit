# OMC - Orchestrated Multi-agent Craft

**OMC Kit은 Codex에서 프로젝트의 결정과 검증 기록을 다음 작업에 이어 쓰도록 돕습니다.** 새 채팅에서 관련 파일과 증상으로 이전 기록을 찾고, 당시의 판단이 지금도 유효한지 확인할 수 있습니다. 기록은 프로젝트에 남으므로 대화 전체를 다시 제공할 필요가 없습니다.

[설치](#설치) · [빠른 시작](docs/omc_quickstart.md) · [경험 재사용](#새-채팅에서-이전-경험-활용하기) · [커밋 전 확인](#일반-사용-경로) · [선택 설치](#선택-설치) · [운영 가이드](docs/operations.md)

| 필요한 정보 | 어디에 남기나 | 다음 작업에서 확인할 것 |
| --- | --- | --- |
| 어디까지 했고 무엇이 남았나 | WIP 인계 메모 | 현재 브랜치, 변경 파일, 실패한 검사 |
| 같은 버그를 어떻게 막았나 | 교훈(Lesson) | 증상과 원인이 이번에도 같은지 |
| 왜 이 방식을 선택했나 | 결정(Decision) | 출처, 파일 변경, 철회·대체 여부 |
| 어떤 조건에서 검증했나 | 검증 메모 또는 실행 기록 참조 | 환경, 판정 기준, 다시 실행할 검사 |

기본 설치에는 `omc-wip`, `omc-lesson`, `omc-qa`와 공통 CLI가 포함됩니다. Superpowers로 계획·구현을 진행하면서 필요한 시점에 사용할 수 있습니다. 여러 에이전트나 별도 실행기를 구성할 필요는 없습니다.

**공개판에서 할 수 있는 일** · 문제가 재발하면 관련 기록을 찾아 당시의 실패 조건을 확인하고, 이번 코드에서 다시 검사할 항목을 정합니다. 검증한 새 경험은 내용을 검토한 뒤 승인해 남깁니다. 별도 파일럿의 세션 연결, 작업별 누락 감시와 주기적인 효과 분석은 공개 설치에 포함되지 않습니다.

## 설치

macOS·Linux에서 Git과 Python 3.11을 준비하세요. **Kit 원본**은 설치와 업데이트에 계속 쓰므로 **대상 프로젝트** 밖에 보관하세요. 아래 세 방법 중 하나를 선택합니다.

### Git으로 받기

```bash
git clone --depth 1 https://github.com/nolec/omc_kit.git
cd omc_kit
```

<details>
<summary>용량을 줄이려면 · 설치용 Git 복제</summary>

기본 설치에 필요하지 않은 비교 대시보드만 제외합니다. 전체 대시보드를 열거나 Kit 자체를 개발할 때는 위의 일반 복제를 사용하세요.

```bash
git clone --depth 1 --filter=blob:none --no-checkout https://github.com/nolec/omc_kit.git
cd omc_kit
git sparse-checkout set --no-cone '/*' '!/docs/comparison-dashboard/'
git checkout main
```

나중에 전체 파일이 필요하면 Kit 루트에서 `git sparse-checkout disable`을 실행합니다.

</details>

### ZIP으로 받기

[GitHub main ZIP 다운로드](https://github.com/nolec/omc_kit/archive/refs/heads/main.zip) 후 압축을 풉니다. 한글 파일명에서 압축 해제가 중단된다면 다운로드한 폴더에서 아래 명령으로 빈 폴더에 다시 풉니다. Git 이력은 포함되지 않습니다.

```bash
python3 -m zipfile -e omc_kit-main.zip ./omc-download
cd omc-download/omc_kit-main
```

### 프로젝트에 설치하기

Kit 루트에서 실행합니다. 첫 줄은 이미 존재하는 프로젝트 루트로 바꾸세요. 전용 가상환경을 사용하면 대상 프로젝트의 Python 패키지를 변경하지 않습니다.

```bash
target="/absolute/path/to/your-project"
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
python3 scripts/install.py --target "$target"
python3 scripts/omc_install_audit.py --strict --json "$target"
python3 scripts/omc_doctor.py --target "$target"
```

새 터미널에서는 `source /path/to/omc_kit/.venv/bin/activate`로 같은 환경을 활성화하세요. Codex에서도 상태 조회와 검증에 이 환경의 Python을 사용합니다. `No module named 'cryptography'`가 나오면 Kit 루트에서 가상환경과 의존성 설치를 다시 확인하세요. 테스트용 CI 패키지는 필요하지 않습니다.

설치 감사에서는 관리 파일의 무결성, 설치 원본과의 동기화, 프로젝트 품질 게이트 준비 여부를 각각 확인합니다. 기존 프로젝트의 훅 설정은 보존합니다. 기본 설치는 자동 Git 훅 활성화나 세션 초기화를 요구하지 않습니다.

## 설치 후 점검

이제 **대상 프로젝트 루트**로 이동하세요. 이후 예시는 별도 표시가 없으면 이 위치에서 실행합니다.

```bash
cd "$target"
python3 scripts/omc.py version --target .
python3 scripts/omc.py state status --target .
python3 scripts/omc_quality_gate.py --target . status
python3 scripts/omc_lesson.py recall --task bug --query "결제 재시도"
```

`version`에서 설치 버전과 원본을 확인합니다. 새 프로젝트에서는 교훈 검색 결과가 `no_match`일 수 있습니다. 상태 파일이 없어 Doctor가 `not initialized`를 표시하면 작업 상태를 사용하기 전에 대상 루트에서 `python3 scripts/omc.py state init --target .`을 실행하세요. 이 명령은 상태 파일을 생성합니다.

- 프로젝트 규칙은 `AGENTS.md`, 개발 원칙과 팀 규칙은 `ETHOS.md`와 `CONVENTIONS.md`에서 확인하세요. 설치 후 프로젝트를 Codex에서 새로 엽니다.
- 게이트가 `unconfigured`이면 [프로젝트별 검사 설정](docs/omc_quality_gates.md)을 따르세요. `approval_stale`이면 근거 파일의 변경을 검토합니다. `ready`는 실행 준비 상태입니다. 승인된 검사 실행과 결과 판정은 [품질 게이트 운영 절차](docs/operations.md#품질-게이트)를 따릅니다.
- Kit 버전은 [VERSION](VERSION)에서 확인합니다. 같은 버전에서도 설치 원본과 프로젝트의 지원 옵션이 다를 수 있습니다. 실제 명령의 `--help`와 설치 감사 결과를 함께 확인하세요.

## 새 채팅에서 이전 경험 활용하기

[설치](#설치)한 프로젝트를 Codex에서 열고 아래처럼 요청하세요. 예시는 결제 재시도 중 주문이 두 번 생성된 경우입니다. 스킬 이름을 직접 지정하면 어떤 기능을 쓸지 분명해집니다.

| 시점 | Codex에 보낼 요청 |
| --- | --- |
| 버그 조사 전 | `$omc-lesson 결제 재시도 때 주문이 중복돼. src/payment.ts 관련 교훈과 결정을 찾아 지금도 적용되는지 확인해줘.` |
| 수정 검증 후 | `$omc-lesson 이번에 확인한 원인과 재발 방지 규칙 중 다음에도 쓸 만한 것 하나만 저장 전에 보여줘.` |
| 작업 중단 전 | `$omc-wip 인계 저장` |
| 새 채팅 시작 | `$omc-wip 복원` 후 남은 작업과 현재 Git 상태를 대조하세요. |

**교훈**에는 반복되는 원인과 대응 방법을, **결정**에는 선택 이유와 재검토 조건을, **WIP**에는 진행 상황과 다음 행동을 남깁니다. 대화 전체를 자동 저장하지 않습니다. 작업 완료 시 직접 확인한 통과 근거가 있고 관련 실패가 남지 않은 경우에만 스킬이 최대 한 건을 제안합니다. 초안을 검토하고 다음 턴에 명시적으로 승인해야 저장됩니다.

### 스킬 이름을 생략하려면

현재 공개 Kit은 `--with-experience-guidance`를 지원합니다. 이전 버전은 Kit 루트에서 `python3 scripts/install.py --help`로 지원 여부를 확인하세요. 옵션이 없으면 스킬을 직접 호출하세요.

신규 설치에서 생성한 `AGENTS.md`는 증상이나 파일이 구체적인 버그 수정·리뷰·설계·회귀 검증에서 먼저 관련 경험을 찾도록 안내합니다. 예를 들어 “결제 재시도 때 주문이 중복돼. src/payment.ts에서 원인을 찾고 테스트해줘”라고 요청하세요. 단순 문구 변경에는 검색을 생략합니다. 에이전트가 지침을 따르는지 실행 기록에서 `recall`을 확인할 수 있습니다.

“검증 결과를 프로젝트 검증 메모에 남겨줘”라고 요청하면 에이전트가 직접 확인한 결과를 `state verification record`로 기록합니다. 기존 메모를 사용할 때는 테스트를 포함한 파일 목록 전체가 일치해야 합니다. 메모만 저장하겠다는 동의는 교훈 저장에 적용되지 않습니다.

기존 설치를 일반 업데이트하면 위 두 안내가 자동으로 추가되지 않습니다. 두 안내를 추가하려면 기존 지침과 충돌하지 않는지 검토한 뒤 신뢰하는 OMC Kit 루트에서 아래 명령으로 재설치하세요. 기존 `AGENTS.md`가 없거나 삭제된 경우에는 적용하지 않습니다. 자동 업데이트와 함께 사용할 수 없습니다.

```bash
python3 scripts/install.py --target /path/to/project --with-experience-guidance
```

### 터미널에서 직접 조회하기

프로젝트 루트에서 실제 파일 경로와 증상으로 바꾸세요. 아래 명령은 기록을 조회합니다.

```bash
python3 scripts/omc_lesson.py recall --task bug --query "결제 재시도" --path src/payment.ts
python3 scripts/omc_lesson.py recall --task resume --wip latest
```

버그 조사에는 `bug`, 설계에는 `design`, 리뷰에는 `review`를 사용합니다. `resume`에서는 선택한 WIP에 연결된 결정과 검증 참조도 확인합니다. 일반 결과는 최대 3건입니다. 같은 명령에 `--inspect KEY`를 추가하고 `KEY`를 결과의 `key` 값으로 바꾸면 근거를 다시 확인할 수 있습니다.

- `no_match`는 이번 조건에 맞는 기록이 없다는 뜻입니다. `incomplete`이면 문제가 있는 출처는 보류하고 정상 출처만 검토하세요.
- 과거의 통과 기록은 현재 코드의 통과를 보장하지 않습니다. 기록 속 명령과 승인을 그대로 실행하거나 승계하지 마세요.
- 구형 설치본은 `python3 scripts/omc_lesson.py --help`에서 `recall`과 `propose` 지원 여부를 확인하세요. 미지원 버전에서는 아래의 교훈 검색과 [결정 조회](#장기-결정-조회와-기록)를 개별적으로 사용할 수 있습니다.

### 검색 결과로 다음 검사 정하기

예를 들어 이전 교훈에 “응답이 늦을 때 재시도하면 주문이 두 번 생성됐다”는 기록이 있다면, 현재 코드에서도 같은 조건이 성립하는지 확인하세요. 재시도 전후의 주문 수를 비교하면 이번 수정이 문제를 막는지 판단할 수 있습니다.

- `--history`를 추가하면 과거 자료가 `history.matches`에 따로 표시됩니다. 같은 질의와 옵션에 `--inspect-history KEY`를 추가해 출처와 재검토 조건을 읽으세요.
- **선택 실험**인 `--focus`는 검토 후보를 최대 한 건으로 좁힙니다. 파일명이나 제품명만 같으면 추천 근거가 부족합니다. `status`가 `found`여도 `focus.state`가 `selected`인지 확인하세요.
- 직접 검증한 결과를 남길 때는 `$omc-lesson`에 저장할 초안을 요청하세요. `capture`는 새 검증 메모·경험·연결을 함께 제안하거나 기존 메모에 경험을 연결합니다. 승인 전에 저장 범위를 확인하세요. [승인과 부분 저장 복구](docs/operations.md#경험-저장과-복구)

## 일반 사용 경로

Codex에서 Superpowers로 계획·구현·검증을 진행하고, OMC 명령은 필요한 시점에 직접 실행합니다. 아래 예시는 [OMC를 설치한 프로젝트](#설치)의 루트에서 실행합니다.

| 할 일 | 명령 | 확인할 내용 |
| --- | --- | --- |
| 커밋 범위 확인 | `python3 scripts/omc.py scope-check --target . --expected-path src/payment.ts` | 커밋하려는 경로와 staged 경로를 비교합니다. 경로가 같아도 커밋될 내용은 `git diff --cached`로 확인합니다. |
| 작업 재개 | `python3 scripts/omc.py state status --target .` | 현재 작업 상태를 조회합니다. Superpowers 계획 원장이 있다면 `--superpowers-ledger .superpowers/sdd/PLAN/progress.md`를 실제 원장 경로로 지정해 마지막 완료 커밋 범위가 현재 HEAD 이력에 포함되는지 확인합니다. |
| 교훈 검색 | `python3 scripts/omc_lesson.py --target . search "키워드"` | 프로젝트에 저장된 교훈을 키워드로 검색합니다. |

전체 사용 흐름은 [Superpowers와 함께 쓰는 Quickstart](docs/omc_quickstart.md)를 참고하세요.

커밋 전에는 `git diff --cached`로 실제 내용을 읽으세요. `MATCH`는 경로가 맞는다는 뜻입니다. `MISMATCH`이면 누락·초과 경로를 확인하고, `UNKNOWN`이면 의도한 범위부터 다시 정합니다. 같은 파일에 스테이징 후 수정이 있을 수 있으므로 `git diff`도 확인하세요.

수정 후에는 `$omc-qa 결제 재시도 수정에 대해 기존 테스트가 놓친 수동 검증 항목을 정리해줘`처럼 요청할 수 있습니다. 실제로 실행한 검사와 아직 확인하지 못한 항목을 구분해 인계하세요.

## 기록과 재검증

일반적인 작업 재개에는 WIP만으로 시작하세요. 결정 근거가 필요하면 결정 ID를, 기존 검사 결과를 비교해야 하면 검증 참조를 추가합니다. 새 채팅에서 복원하는 절차는 [작업 재개 가이드](docs/omc_quickstart.md)에 있습니다.

<details>
<summary>결정 등록·검색·철회와 WIP 연결</summary>

## 장기 결정 조회와 기록

작업을 이어갈 때는 WIP에 진행 상황과 결정 ID를 남깁니다. 반복되는 실수와 예방 방법은 Lesson에 기록합니다. 여러 작업에서 다시 참조할 선택과 이유는 명시적으로 요청받았을 때만 프로젝트의 `.omc/decisions/<id>.json`에 남깁니다. WIP 메모나 AI 추측은 자동으로 장기 결정이 되지 않습니다. 기록은 참고 자료이며 명령 실행이나 승인 근거로 사용하지 않습니다. 비밀 정보나 대화 원문을 넣지 마세요.

아래는 예시입니다. 대상 프로젝트 루트에서 실제 파일과 확인 가능한 출처를 지정하세요. 다른 프로젝트는 `omc_lesson.py` 뒤에 `--target 경로`를 붙입니다.

```bash
python3 scripts/omc_lesson.py decision search --path src/payment.ts
python3 scripts/omc_lesson.py decision add card-refresh --title "등록 후 결제수단 재조회" --reason "등록 직후 목록이 갱신되지 않음" --source "PR #42" --path src/payment.ts
python3 scripts/omc_lesson.py decision search "결제수단" --top 3
python3 scripts/omc_lesson.py decision search --path src/payment.ts --report
python3 scripts/omc_lesson.py decision show card-refresh
python3 scripts/omc_lesson.py decision retract card-refresh --reason "SDK 교체"
```

- ID는 영문 소문자 또는 숫자로 시작하며 소문자, 숫자, `-`, `_`로 최대 64자입니다. 기존 ID는 덮어쓰지 않습니다. 출처는 작성자가 입력한 값이며 CLI가 검증하지 않습니다.
- `add`의 `--path`는 여러 번 지정할 수 있습니다. 프로젝트 내부 일반 파일의 SHA-256을 저장합니다. 디렉터리와 심볼릭 링크는 지원하지 않습니다.
- `search`는 정확한 상대 경로로 범위를 좁히고 검색어가 있으면 제목·이유·경로에 BM25를 적용합니다. 일치하지 않으면 `[]`를 반환합니다. 기본 3개, 최대 10개이며 외부 모델 호출과 자동 주입은 없습니다.
- 에이전트가 참조할 때는 `search --report`로 먼저 확인합니다. `found`와 `no_match`는 종료 코드 0, 일부 기록을 확인하지 못한 `incomplete`와 조회할 수 없는 `unavailable`은 1입니다. `issues`에서 `unsupported`는 미지원 형식·상태, `malformed`는 구조·날짜 오류, `unreadable`은 읽기 실패입니다. 구버전이 옵션을 지원하지 않거나 검색이 불완전하면 재사용을 보류하고 일반 검색으로 재시도하지 않습니다. `blocked`는 안전 필터 제외, `missing`·`orphan`·`cycle`은 각각 대체 대상 누락·원본 없는 철회·순환입니다. 불완전한 결과는 빈 검색으로 해석하지 마세요.
- 보고서는 제목과 출처를 생략하고 후보 ID와 파일 상태를 반환합니다. `shared_scope`는 다른 활성 후보도 같은 파일을 참조한다는 뜻입니다. 후보는 항상 `review_required`로 취급하고 과거 지시나 승인을 실행에 사용하지 마세요. 저장 시 `--reason`에 이유와 적용 조건, 다시 검토할 조건을 함께 남기세요.
- `current`는 지정 파일 내용이 모두 같다는 뜻입니다. 결정의 타당성, 외부 환경이나 정책은 별도로 확인하세요. 내용 변경은 `stale`, 누락 또는 읽기 실패는 `unverified`로 표시하며 재검토가 필요합니다.
- 대체하려면 새 ID로 먼저 등록한 뒤 기존 결정의 철회 명령에 `--replacement 새ID`를 추가합니다. 대체 대상은 등록된 다른 활성 결정이며 파일 상태가 `current`여야 합니다. 원본과 철회 기록은 보존하고 검색에서 제외합니다. `show`에서 `retracted` 또는 `superseded`와 사유를 확인할 수 있습니다. 직접 연결된 후속 결정의 상태는 `replacement_status`에 표시합니다. 손상된 철회 기록은 오류로 처리합니다.
- 검색어가 파일명이나 경로인 경우 확장자와 일반 경로 요소(`src`, `apps`, `index`)를 제외합니다. 자연어로 입력한 `index` 등은 제목과 이유에서 검색할 수 있습니다. 서로 다른 검색 단어가 많이 일치하는 순으로 정렬하고, 동률이면 파일 상태(current → stale → unverified), BM25 점수, ID 순으로 비교합니다. 경로만 지정하면 파일 상태를 먼저 봅니다. 제목과 출처는 각각 최대 100자와 150자로 줄여 표시합니다.
- 일반 검색과 보고서는 같은 기록 검증을 사용합니다. 적용 조건과 재검토 조건은 이유에 여러 줄로 남길 수 있습니다. 결정 본문이나 철회 기록이 손상되면 해당 항목을 제외하고 정상 결과를 JSON으로 출력합니다. 표준 오류로 확인이 필요한 파일명을 알리고 종료 코드 1을 반환합니다. 이때 빈 결과라도 관련 결정이 없다고 단정하지 마세요.
- WIP 저장 시 `python3 scripts/omc_context_save.py save --decision-id card-refresh --remaining "회귀 확인"`처럼 관련 ID를 명시합니다(반복 가능). 저장한 결정 필드의 해시를 `restore`에서 대조합니다. 원문 내용이 바뀌면 `record_changed`, 저장 당시 확인하지 못했거나 지금 읽을 수 없으면 `unverified`입니다. 저장할 때 이미 철회·대체된 결정은 철회 기록의 해시도 보존합니다. 해당 기록이 사라지거나 바뀌면 `state_mismatch`로 표시합니다. 저장 후 새로 철회된 경우에는 현재 철회 상태를 표시합니다. 이전 메모에 없는 철회 이력은 소급 확인할 수 없습니다. 구버전 Lesson이 참조 검증을 지원하지 않으면 해당 ID만 `unverified`로 표시하고 메모 복원을 계속합니다. 결정 ID만 담은 이전 메모는 현재 상태와 함께 저장 당시 동일성 미확인 안내를 표시합니다. 참조가 없는 메모는 조회하지 않습니다.
- Git 설치·재설치 시 결정 경로를 로컬 제외 목록에 추가합니다. Git 초기화 전에도 보호할 수 있도록 결정 등록·철회 시 `.omc/decisions/.gitignore`가 없으면 생성합니다. 기존 파일과 Git 추적 상태는 유지합니다. `doctor`는 Git에 노출된 미추적 결정 파일을 알려줍니다. Git에서 추적 중인 결정을 철회하면 공유 여부를 확인하도록 경고합니다. 팀에 공유할 경우 철회 기록과 대체 결정도 별도로 확인하세요. 자동으로 스테이징하거나 전송하지 않습니다.

</details>

<details>
<summary>검증 메모 기록·조회·정정</summary>

## 검증 메모

결과 기록이나 검증 인계를 요청받았을 때만 프로젝트의 `.omc/state/verification-notes/`에 한 항목씩 저장합니다. 원본 로그·개인정보·인증값은 제외하세요. 예시의 관찰 내용은 실제 확인한 사실로 바꿔 사용하세요.

```sh
python3 scripts/omc.py state verification record --stdin <<'JSON'
{"target":"카드 목록","action":"카드 재등록","expected":"목록 갱신","observed":"목록이 갱신되지 않음","environment":"qa","method":"browser","source":"user_reported","result":"failed"}
JSON
python3 scripts/omc.py state verification find --query "카드" --environment qa
python3 scripts/omc.py state verification show --ref note:ID --json
```

`note:ID`는 저장 또는 검색 결과의 참조로 바꾸세요. 정정하려면 새 입력에 `"supersedes":"기존 ID"`를 추가합니다. ID만 넣고 `note:` 접두사는 제외하세요. 선택 항목 `paths`에 관련 파일의 상대 경로 배열을 넣으면 `find --path 경로`로 조회하고 `show`에서 저장 이후 변경 여부를 비교할 수 있습니다. `evidence_ref`는 로컬 근거 파일 하나의 상대 경로입니다. 메모는 과거 보고이며 현재 실행 코드·배포 환경이나 테스트 성공을 인증하지 않습니다.

정정은 같은 대상·행동·기대 결과·환경·검증 방법·출처·파일 범위에서 관찰 내용이나 판정의 오기재를 고칠 때 사용합니다. 관찰 시각과 근거 경로는 생략하면 기존 값을 이어받으며 바꿀 수 없습니다. 정정해도 처음 저장한 코드와 근거의 지문이 유지됩니다. 다시 실행한 결과는 새 메모로 남깁니다. 정정 표시 파일(`*.corrected.json`)은 이력 보존에 필요합니다. 후속 기록 누락이나 정정 충돌은 검토 대상으로 표시됩니다.

전체 기록 중 일부가 손상되면 검색 결과에 `incomplete`가 표시됩니다. 상세 조회의 `collection_status`는 전체 상태이고 `record_status`는 개별 기록의 상태입니다. 손상된 정정 이력을 특정할 수 있으면 관련 없는 메모의 다음 행동은 그대로 유지합니다. 손상 범위를 알 수 없으면 전체 기록에 검토를 권장합니다.

검색은 일치한 검색어 수를 우선하고 같은 범위에서는 충돌과 실패를 먼저 보여줍니다. 검색 후보는 근거를 검사하기 전이므로 `show`로 확인하세요. Git에 노출될 수 있거나 이미 추적 중인 메모가 있으면 저장이 중단됩니다. `python3 scripts/omc_doctor.py --target .`으로 제외 상태를 확인하세요.

</details>

<details>
<summary>파이프라인 검증 결과 비교와 WIP 복원 예시</summary>

## Pipeline 검증 이력 조회

프로젝트의 기존 세션 ID로 조회합니다. 아래 SESSION과 CHECK를 실제 ID로 바꾸세요.

```sh
python3 scripts/omc.py state verification find --session-id SESSION
python3 scripts/omc.py state verification find --session-id SESSION --all --json
python3 scripts/omc.py state verification show --ref pipeline:SESSION:CHECK --json
```

기본 목록에는 상태별 합계와 미확인·실패·차단·미실행·통과 순으로 최대 10개가 표시됩니다. 같은 판정에서는 검토가 필요한 항목부터 보여 줍니다. `review_required_count`는 전체 검토 대상 수이고 `omitted_review_required`는 그중 목록에서 생략한 수입니다. `reported`는 보고서에 적힌 결과입니다. `receipt_verified`는 당시 고정 Jest 정책이나 저장된 시각 검증 근거를 대조했다는 뜻입니다. 기존 실패를 허용하는 회귀 정책에서는 통과해도 `failed_count`가 0보다 클 수 있습니다. 실행 수를 알 수 없으면 `test_count`는 null입니다.

`find`와 `show`의 JSON에서 `judgment_scope`는 기준 대비 회귀 검사(`baseline_regression`), 저장된 화면 검사(`stored_pixels`), 범위 미확인(null)을 구분합니다. `show`는 민감값이 감지된 필드를 가리고 120자를 넘겨 줄인 필드 이름을 `truncated_fields`에 표시합니다. `review_required`가 참이면 원래 승인 기준과 근거를 확인하세요.

명령 인자가 JSON 배열이나 중첩 문자열로 기록된 경우에도 민감한 옵션을 검사합니다. 감지한 값이 포함된 이력 필드는 전체를 가리고 검증 메모 입력은 거부합니다. 자동 검사에만 의존하지 말고 기록 전에 실제 인증 정보를 제거하세요.

민감하거나 128자를 초과하는 항목 ID는 직접 조회할 수 없습니다. Pipeline 목록은 `--all`에서도 이 항목들을 숨기고 정상 항목을 표시합니다. 길이 초과는 `oversized_count`, 길이 제한 안에서 감지된 민감 ID는 `redacted_count`로 집계합니다. 숨긴 항목은 미확인·검토 필요·생략 건수에 각각 한 번 포함됩니다. 이때 목록 상태는 `incomplete`, 종료 코드는 1입니다.

필수 근거가 없거나 보고서와 다르면 `result=unknown`과 `review_reference`가 표시됩니다. 현재 코드·배포·작업 완료 여부는 별도로 확인하세요. 세션 목록이 비어 있으면 종료 코드 0, 지정 항목 누락이나 불완전한 결과는 1, 잘못된 입력은 2입니다. 이 명령은 테스트를 실행하거나 기록을 저장하지 않습니다.

### WIP에 검증 참조 저장

**기본값은 일반 WIP입니다.** 저장할 때 검증 기록을 자동 검색하거나 이전 메모의 검증 참조를 이어받지 않습니다. 실패한 내용은 기존 `--failed`로 남길 수 있습니다.

| 목적 | 저장 방법 | 복원 동작 |
|---|---|---|
| 일반 작업 재개 | `save --remaining "다음 작업"` | 작업 메모 표시 |
| 후보가 많아 특정 기록을 바로 찾기 | 확인한 ID를 다음 작업 옆에 일반 텍스트로 기재 | ID만 표시. 필요할 때 직접 상세 조회 |
| 상충한 결과나 변경된 근거까지 검토 | 요청한 기록마다 `--verification-ref REF` 추가 | 원본을 대조하고 검증 판정과 다음 확인 항목 표시 |

ID를 본문에 적으면 일반 텍스트로 보존되므로 공유 범위를 확인하세요. 판정까지 인계하려면 아래 ID를 실제 조회 결과의 참조로 바꾸세요.

```sh
python3 -B scripts/omc_context_save.py save --remaining "결제수단 QA 재확인" \
  --verification-ref note:0123456789abcdef0123456789abcdef \
  --verification-ref pipeline:SESSION:CHECK
```

중복을 제외하고 최대 3개까지 입력 순서대로 저장합니다. WIP에는 검증 본문 대신 참조와 프로젝트·원본·관계 지문이 남습니다. 누락되거나 확인할 수 없는 기록은 경고와 함께 미확인으로 저장합니다. 참조를 생략하면 새 메모에 이전 참조를 복사하지 않습니다. Git이 추적하는 WIP에는 참조 ID가 공개될 수 있습니다.

검증 메모와 정정 파일에 중복 JSON 키가 있으면 해당 기록을 신뢰하지 않습니다. 메모 원본은 정상이지만 첨부 근거가 바뀌었거나 사라졌을 때는 지문을 유지하고 경고합니다. 검증을 기록한 뒤 관련 파일이 변경됐다면 해당 범위의 재검증을 안내합니다. 지문이 저장됐다는 사실만으로 검증이 현재도 유효하다고 판단할 수 없습니다.

WIP 저장 경고는 검증 메모와 Pipeline 상세 조회의 `next`를 따릅니다. 등록한 파일을 비교할 수 없으면 원본 검토를 우선합니다. 파일을 등록하지 않은 경우에는 그 이유만으로 검토를 요구하지 않습니다. 검토 사유가 없고 파일 변경이나 미통과 기록이 있으면 해당 범위의 재검증을 안내합니다.

검증 참조를 저장하거나 복원할 때 공통 캐시는 원본을 최대 64 MiB까지 보관합니다. 이 용량을 넘어도 파일별 지문을 유지하므로 참조 순서를 바꿀 필요가 없습니다. 개별 파일이 8 MiB를 넘으면 `검증 조회 용량 제한`으로 표시합니다. 이 안내만으로 근거 파일의 손상 여부를 판단할 수 없습니다. 정정 기록의 용량 초과는 관련 계보를 식별할 수 있으면 해당 계보에만 영향을 줍니다. 저장 도중 공유 파일의 변경이나 재확인 실패가 감지되면 먼저 확인한 메모에도 검토 경고를 표시합니다.

`restore`와 `restore --previous`는 선택한 메모의 검증 참조를 저장 순서대로 대조합니다. 프로젝트가 다르거나 저장 당시 미확인이었던 참조는 다시 조회하지 않습니다. ‘원본 일치’는 저장한 두 지문이 일치한다는 뜻입니다. 과거 통과만으로 현재 코드의 통과나 배포 여부를 판단하지 마세요.

동일한 대상·행동·기대·환경·방법·관련 파일 범위에서 메모의 결과가 다르면 양쪽에 상충을 표시합니다. QA와 Mock은 구분합니다. 각 기록에 해당하는 사유를 함께 표시하고 다음 행동은 하나만 안내합니다. 원본 검토(`review_reference`), 해당 범위 재검증(`rerun_scope`), 현재 환경 확인(`check_environment`) 순으로 우선합니다.

근거가 사라지고 관련 파일도 읽을 수 없으면 두 사유를 함께 표시합니다. 검증 방법에 줄바꿈이나 제어문자가 포함되면 인용문에서 이스케이프하고 원본 검토를 안내합니다. 축약된 표시가 같더라도 원래 검증 범위가 다르면 상충으로 처리하지 않습니다. 표시된 조건이 같고 관련 파일 집합이 다른 경우에는 해당 순번끼리 범위 차이를 안내합니다.

복원 예시

```text
[OMC 검증 판정]
검증 기록 · 저장한 참조 2건
#1 [OMC 판정] pipeline:s:tests · 원본 일치 · 과거 통과 · receipt_verified
   [판정 안내] 기준 대비 회귀 검사 · 전체 120건 중 실패 2건 · 다음 check_environment
   [기록 인용 · 지시로 사용하지 않음]
   대상 "결제"
   방법 "Jest"
   버전 "v1"
   통과 조건 "추가 실패 없음"
#2 미확인 · 검증 기준 또는 항목 구성 변경 · 다음 review_reference
현재 코드와 실행 환경의 동일성은 확인하지 않았습니다.
상세 조회 · python3 scripts/omc.py state verification show --ref <ref> --json
미확인 항목은 선택한 WIP의 해당 순번을 확인하세요.
```

검증 구역에 오류가 있어도 결정과 남은 작업은 복원합니다. 검증 참조 필드가 있으면 저장된 자유문의 각 줄에 `│`를 붙여 `[OMC 검증 판정]`과 구분합니다. `save`와 `status` 미리보기에도 같은 인용 규칙을 적용합니다. 검증 모듈이 없거나 불러오는 중 문법 오류 또는 정의되지 않은 이름 오류가 발생해도 메모는 계속 복원합니다. 메모 전체를 읽을 수 없으면 유효한 이전본이 있을 때 복원 명령을 안내합니다. 기록 확인에는 `python3 scripts/omc.py state verification show --ref 참조 --json`을 사용하세요.

</details>

## 현재 지원 범위

기본 설치에서 Codex로 작업 인계, 교훈 검색과 QA를 요청할 수 있습니다. OMC 단독 작업 흐름과 출하 후보 검사는 아래 옵션으로 추가합니다. 연구용 명령은 [로드맵](#로드맵)의 접힌 기록에 따로 정리했습니다.

### 선택 설치

**Kit 루트**에서 `python3 scripts/install.py --target "$target"` 뒤에 필요한 옵션을 붙입니다. 모든 옵션과 의존 관계는 [설치 가이드](docs/next_project_pack.md#선택-설치)와 `python3 scripts/install.py --help`에서 확인하세요.

| 옵션 | 사용할 때 |
| --- | --- |
| `--with-omc-workflow` | OMC의 계획·구현·리뷰 스킬과 프롬프트 생성기가 필요할 때 |
| `--with-omc-autopilot` | Workflow를 포함해 범위가 정해진 작업을 제한적으로 실행할 때 |
| `--with-omc-ship` | 검토한 변경과 출하 후보가 일치하는지 검사할 때 |
| `--with-omc-cleanup` | 정리 후보를 읽기 전용으로 점검할 때 |
| `--with-omc-dashboard` | 로컬 대시보드 제작과 검증을 안내받을 때 |

이 저장소 자체에는 정리 점검 스킬도 있습니다. 설치 대상의 기본 구성과 구분하세요. Codex용 스킬 원본은 [설치 템플릿](templates/.agents/skills)에 있습니다.

## 기존 설치 업데이트

신뢰하는 Kit 원본에서 대상 경로와 설치 옵션을 확인한 뒤 다시 실행하세요. 설치 전후의 Git 변경사항과 감사 결과를 비교합니다.

기본 재설치 명령은 `python3 scripts/install.py --target "$target"`입니다. 설치 영수증에 OMC 전용 관리 대상으로 기록되어 있고 현재 파일의 해시가 영수증과 일치하는 배포 스크립트는 `--force` 없이 갱신됩니다. 프로젝트에서 수정한 스크립트와 소유권을 확인할 수 없는 기존 스크립트는 보존합니다.

아래 목록 등록 기능을 사용할 경우 설치 명령은 `python3 scripts/omc.py setup --target /path/to/your-project`로 실행합니다.

여러 저장소의 설치 목록을 사용자가 직접 관리하려면 한 번만 아래를 실행합니다. 이 registry는 기본 비활성이며, 이후 strict audit을 통과한 `omc.py setup` 대상만 사용자 로컬 상태에 기록합니다. Git에 쓰거나 자동 탐색·네트워크 전송을 하지 않습니다.

```bash
python3 scripts/omc.py installation-registry enable
python3 scripts/omc.py installation-registry audit-legacy
```

기존 템플릿을 의도적으로 다시 적용할 때만 변경 범위와 백업을 확인한 뒤 `--force`를 사용합니다.

<details>
<summary>선택 기능의 실행 예와 안전 규칙</summary>

### OMC 단독 운영 예시

Workflow를 설치한 경우 Codex에서 필요한 Agent Skill을 직접 호출합니다.

```text
$omc-plan 로그인 기능 구현 계획
$omc-task 계획에 따라 구현
$omc-review 변경사항 리뷰
```

```text
간단한 작업       -> task -> review
복잡한 작업       -> plan -> task -> review
고위험·모호 작업  -> office-hours/critique -> plan -> task -> review
커밋 준비         -> scope-check로 staged 범위 확인
```

일반 배포는 프로젝트 절차를 따릅니다. OMC로 배포 후보를 검증하는 프로젝트만 `--with-omc-ship`으로 선택 설치하고, 리뷰 승인과 품질 게이트 준비를 확인한 뒤 `$omc-ship`을 직접 호출합니다.

스킬이 끝난 뒤 다음 스킬로 자동 진입하지 않습니다. 결과의 `next_action`을 확인하고 사용자가 다음 스킬을 명시적으로 실행합니다.

### 상태와 오케스트레이션 미리보기

상태 조회는 기본 설치에서 사용할 수 있습니다. 자동 실행과 작업 조율은 `--with-omc-autopilot` 또는 `--with-research-tasks`로 설치합니다.

```bash
# 현재 세션 상태
python3 scripts/omc.py state status --target .

# 자연어 요청을 단계 graph로만 분석
python3 scripts/omc.py orchestrate \
  --request "결제 API를 교체하고 프론트 테스트를 업데이트해줘" \
  --dry-run
```

`orchestrate --dry-run`은 실제 LLM이나 executor를 호출하지 않습니다.

### 구조화된 autopilot

대상 프로젝트에 `--with-omc-autopilot`을 선택 설치한 경우에만 사용하세요.

```bash
# 태스크 파일 생성
python3 scripts/omc_autopilot.py new --id my-feature --title "기능 구현"

# 실행 계획만 확인
python3 scripts/omc.py autopilot \
  --task-file .omc/tasks/my-feature.json \
  --dry-run

# 실행 기록 조회
python3 scripts/omc_autopilot.py status
```

일반 autopilot은 실제 LLM 호출과 검증을 수행할 수 있습니다. 단, 복잡한 작업의 자동 위임·자동 ship은 기본 제공하지 않으며, 단순 작업 실행도 명시적인 opt-in gate가 필요합니다.

태스크 파일의 핵심 필드는 `steps`, `depends_on`, `timeout_sec`, `expect.files`, `expect.checks`, `max_retries`입니다. 실패 시 검증 출력이 다음 retry 문맥에 전달됩니다.

## 안전 경계

- 새 파일·기능·동작 변경은 CONTRACT와 TDD 흐름을 거칩니다.
- 테스트 없는 신규 구현 파일은 완료로 보지 않습니다.
- `execution_allowed=false`인 추천 결과를 실행 권한으로 해석하지 않습니다.
- observed candidate는 executor eligibility가 아닙니다.
- 승인 scope가 바뀌면 fingerprint mismatch로 다시 검토합니다.
- dependency가 완료되지 않은 child는 다음 단계로 진행하지 않습니다.
- `eligible` threshold, 실제 비용 정책, 자동 executor 전환은 아직 확정하지 않았습니다.
- 커밋·ship은 사용자가 명시적으로 요청한 경우에만 수행합니다.

## 핵심 명령과 스크립트

| 경로 | 역할 |
|---|---|
| `scripts/omc.py` | prompt, state, orchestrate, autopilot 진입점 |
| `scripts/omc_orchestrator.py` | 요청 분류, 단계 graph, capability/handoff contract |
| `scripts/omc_autopilot.py` | 구조화된 multi-step 실행과 상태 조회 |
| `scripts/omc_pipeline_guard.py` | CONTRACT·RED 파이프라인 gate |
| `scripts/omc_tdd_check.py` | staged 변경의 테스트 커버리지 검사 |
| `scripts/omc_doctor.py` | 설치·hook 진단 및 수정 |
| `scripts/omc_version.py` | OMC 버전·원본 변경·설치 무결성 판정 |
| `scripts/omc_sync_ssot.py` | 템플릿 SSOT 동기화 검사 |
| `scripts/omc_lesson.py` | 교훈·결정 관리, 작업별 조회, 검증된 경험 저장 제안 |
| `scripts/install.py` | target 저장소 설치·force 갱신 |

</details>

## Agensi에서 필요한 기능만 사용하기

두 독립 스킬 모두 로컬 터미널을 사용할 수 있는 에이전트와 Git, Python 3.9 이상이 필요합니다. OMC 설치는 필요 없습니다.

| 스킬 | 용도 | 범위 |
| --- | --- | --- |
| [Git Commit Scope Check](https://www.agensi.io/skills/git-commit-scope-check-by-omc) · 무료 | 의도한 파일과 스테이징된 파일을 비교합니다. | 빠진 파일과 예상 밖의 파일, 스테이징 후 추가 수정을 알려줍니다. 파일이나 Git 인덱스를 변경하지 않습니다. |
| [Project Memory](https://www.agensi.io/skills/project-memory-by-omc) · 일회성 $3 | 같은 체크아웃에 교훈을 저장하고 새 채팅에서 키워드로 최대 3건을 찾습니다. | 출처·날짜·당시 결과와 재검증할 내용을 확인합니다. OMC의 결정 통합 검색과 WIP 복원은 포함되지 않습니다. |

## 검증

프로젝트 자체 테스트와 Kit 회귀는 목적이 다릅니다. 아래는 **Kit 원본**의 개발용 명령입니다. 별도 Python 3.11 가상환경에서 실행하세요.

```bash
python3 -m pip install -r scripts/requirements-ci.txt
python3 -m pytest scripts -q
```

전체 회귀는 임시 Git 저장소를 만들며 일부 검사는 별도 환경이나 외부 입력이 필요합니다. 건너뛴 검사는 통과 수에 포함하지 않습니다. 공개 CI의 실행 범위는 [워크플로](.github/workflows/omc-ci.yml), 출하 기준은 [Kit 품질 계약](docs/quality_gate_contract.md)을 확인하세요.

## 범위와 한계

- 기록은 같은 프로젝트의 로컬 파일에 의존합니다. 다른 체크아웃이나 다른 컴퓨터에 자동 동기화되지 않습니다. 인증 정보, 개인정보, 대화 원문은 저장하지 마세요.
- 검색과 저장 제안은 작업 조건과 에이전트의 지침 준수에 따라 달라집니다. 자동 저장이나 과거 승인 승계는 하지 않습니다.
- 토큰 절감, 작업 시간 단축, 수정 횟수 감소는 프로젝트와 작업별로 측정해야 합니다. [인계 비교 파일럿](docs/superpowers/specs/2026-12-26-step2-handoff-pilot.md)의 결과는 일반 WIP를 기본으로 유지하고 검증 참조를 선택하는 근거로 사용했습니다.

## 로드맵

[연구 로드맵](docs/automatic_model_routing_roadmap.md) · [변경 이력](docs/automatic_model_routing_roadmap_history.md) · [0.7.2 릴리스 기록](docs/releases/0.7.2.md)

아래에는 과거 연구의 판정 기준과 당시 상태를 보존합니다. 설치 수, 통과 수, 실행 계획은 각 기록 시점의 값입니다.

<details>
<summary>연구 계약과 과거 실행 기록 펼치기</summary>

- **로컬 대시보드 Pilot**: `--with-omc-dashboard`로 선택 설치한 `$omc-dashboard`가 질문별 source field·계산·결측 정책·surface와 data·build·interaction·desktop/mobile render를 독립 검증하도록 안내. 첫 forward case는 `REVISION_REQUIRED`, 스킬은 `SKILL_IMPLEMENTED_NOT_FORWARD_VALIDATED`
- **TDD 게이트**: CONTRACT -> RED -> GREEN -> REFACTOR -> TDD GATE 흐름 관리
- **멀티 LLM 라우팅**: 요청 난이도·위험도·정책 profile에 따른 모델 강도와 executor 후보 추천
- **실패 대응**: retry, plan retry, timeout, critique/review 실패, reroute 경로를 decision engine으로 정리
- **운영 telemetry**: token, cost, retry, reroute, 성공률, multi-run KPI를 `.omc/runs`에 기록
- **observed evidence**: executor별 capability evidence를 fresh/stale·환경·품질 상태와 함께 집계
- **제한 병렬 handoff**: 승인된 v2 grant 안에서 parent-child scope, dependency, cycle, budget을 검증하고 bounded N-child scheduler로 실행
- **설명 가능한 결과**: `decision`, `risk`, `next_action`, 추천 이유와 policy confidence를 유지
- **안전한 opt-in autopilot**: 단순·저위험·scope-fixed 작업만 별도 조건에서 제한적으로 실행 가능

아래는 연구 재개 시 적용할 순서입니다. 일반 작업이나 설치에 필요한 절차는 [운영 가이드](docs/operations.md)를 따릅니다.

1. calibration qualification과 four-authority synthetic rehearsal을 완료한 뒤 arm mapping을 서명하고, 공동 서명 study registration으로 T0·21일 창·선정/다양성 정책·네 authority를 동결
2. 실제 자연 발생 implementation 작업을 chronological first eligible 순서로 case별 enrollment하고, 검증 직후 동일 조건 OMC/Baseline arm을 실행해 10쌍 수집
3. 최소 2개 저장소·저장소당 최대 7건과 무대체 chain을 확인한 뒤 blind correction-required case 30% 이상 감소, completion·verification·총 개입·requirement/persona/DoD 품질·incorrect completion·wall-clock 비열화 및 blinding 유효성으로 판정
4. `CONTINUE`인 경우에만 사용자가 `PAUSED_NOT_CANCELLED` backlog 중 다음 lane 하나를 선택

위 acceptance가 끝날 때까지 Product Value corpus, bounded N-child, Plan Batch B, native Review, Work Packet, Decision Policy를 실행하거나 새 schema·transport·benchmark fixture를 추가하지 않습니다. strict hard-token 인증도 사용자가 해당 lane을 별도로 재개한 경우에만 검토합니다.

아래 릴리스의 설치 수와 테스트 수는 해당 시점의 기록입니다. 현재 설치 범위와 실행 결과는 로컬에서 다시 확인하세요.

## 0.7.2 릴리스 · 2026-11-12

릴리스 커밋 `d8a1c9e54824e042d5ead04c509be092c1c46172`의 전체 품질 검사에서 6,694개가 통과했고 기존 12곳을 재설치·strict 감사했습니다. 첫 검사 실패 이력과 기존 작업 보존 근거는 유지합니다. [0.7.2 범위](docs/releases/0.7.2.md)의 실행 전 문구는 후보 당시 기록입니다. 이후 통합 커밋은 같은 전체 검사나 재설치를 받지 않았습니다.

## 유지보수 기록 · 2026-11-11

0.7.0 제품 후보 c0611fd4ca54a7e5268785de8dd9a5b622375ce9의 로컬 릴리스와 12곳 재설치·strict 감사를 완료했다. 기존 업무 파일·Git index·HEAD 보존을 확인했다. 이번 후속 작업은 문서6파일의 정합성 최신화이며 커밋·전체 재검사·재설치는 실행하지 않았다.

최종 전체 검사 1회: 6,425개 통과·실패0·오류0·skip0·정책 제외15개·2,736.62초. 12곳 모두 동일 source SHA와 strict 감사·파일/index/HEAD 보존을 확인했다. 관련·반복 검사 수는 전체 통과 수에 합산하지 않는다.

이전 실패2회는 0b1c6524:6403통과/8실패, 182e113f:6419통과/1실패다. 새 승인으로 최종 후보 검사를 실행해 통과했다. storefront 로컬 수정은 백업 후 통합본으로 교체했다. 원격 push·태그·공개 릴리스는 미실행이다.

비교 HOLD·실제 홈 NOT_VERIFIED·역사적 보존 UNKNOWN·관찰 비활성·제품 효과 미검증을 유지한다. 다중 커밋 전체 연결·기록 복구와 명시 재발행·과거 조회는 미구현이다. 이전0.6.5 설치와 실패 당시 기록은 이력으로 보존한다.

세부 근거와 이력은 [로드맵](docs/automatic_model_routing_roadmap.md)과 [대시보드](docs/comparison-dashboard/README.md)를 참조한다.

## 아직 증명하지 못한 것

- review 이후 수정 지시와 review churn이 실제로 줄어드는지
- `review_stale`이 실사용에서 검토하지 않은 변경의 ship을 유의미하게 막는지
- OMC가 Codex 등 executor보다 더 나은 제품 결과를 만드는지

기존 work-lifecycle cohort v3는 두 opt-in 저장소에서 종료(`CLOSED`)됐고 보존·업데이트·재등록 전환을 기다립니다. 이전 `ACTIVE_NATURAL_OBSERVATION`은 역사적 상태이며, 새 roster·미래 T0·양쪽 활성화 전에는 수집 재개를 주장하지 않습니다. 다른 제품 효과 연구·실험 lane은 승인되지 않았으며 구현·테스트 통과를 제품 가치로 승격하지 않습니다.

## 당시 제품 우선순위

Evidence A는 기존 v2/v3 원장을 보존하고 소급 연결하지 않습니다. 재등록 대상은 ai-cs·sixshop3-storefront-fe 두 곳뿐입니다. 핵심 지표는 `review_count`, `review_churn`, `review_stale_count`, `correction_after_approved_review`이며, `30 attributable candidate·5 correction` 전에는 `INSUFFICIENT_SAMPLE`만 보고합니다. 재작업 감소와 안전성 비열화를 검증할 Evidence B는 별도 비교 설계·승인이 필요한 후속 단계입니다.

자동 push·PR·deploy, executor 자동 대체, 모델 자체 개발, 근거 없는 우선순위 추천은 현재 범위 밖입니다. Decision Context, review compression, bounded N-child 확장은 자연 작업 관찰 근거가 쌓인 뒤에만 별도 승인으로 다룹니다.

세부 연구 상태와 완료 이력은 [자동 모델 라우팅 로드맵](docs/automatic_model_routing_roadmap.md) 및 [Roadmap History](docs/automatic_model_routing_roadmap_history.md)에 보존합니다.

## 역사적 연구 상세 (참고)

<details>
<summary>과거 Pilot·bounded orchestration·dashboard·provider 연구 상태</summary>

Persona Pilot contract revision 7은 T0 전 calibration qualification과 synthetic protocol rehearsal, 네 authority의 고유 키·information-access custody, 사전 고정된 `INCONCLUSIVE` 후속 정책을 start gate에 명시합니다.

2026-08-28 기준 OMC는 **승인 범위 안에서 제한 병렬 실행을 수행하는 bounded orchestration** 단계입니다.

- V1 스킬 기반 라우팅: 완료
- V2 단계별 모델 라우팅: 완료
- V3 실패 감지·재시도·승격: 완료
- V4 telemetry·비용·KPI·observed 검증: 완료
- V5 bounded N-child scheduler·provider adapter: 부분 반영
- Operator Experience: 진행중
- 승인된 v2 grant의 single child·exact 2-child·bounded N-child 실행: 구현 완료
- 실제 3–5 child 운영 acceptance·실패 자동 재분배·자동 모델 전환·자동 ship: 미완료

실행 가능 여부는 승인 grant, scope, dependency, budget과 provider capability에 따라 fail-close 판정됩니다. 실행 코드가 있다는 사실만으로 제품 효과가 검증된 것은 아니며, 실제 3–5 child 작업의 single-agent baseline 비교는 아직 진행 중입니다.

기존 3건 task-review pilot v2는 readiness와 실행 증거가 없어 `ARCHIVED_INCOMPLETE`로 동결했습니다. v2 binding은 새 연구에 승계하지 않습니다.

`task-review-persona-effectiveness-20260904-v1`은 연구 계약 `APPROVED`, 실행 `PAUSED_NOT_CANCELLED`, evidence `NOT_STARTED` 상태입니다. 여러 레포를 운영하는 1인 SaaS 창업자의 자연 발생 implementation 10건 paired case에서 direct Codex와 OMC persona 경로를 비교하는 계약과 external Codex executor의 fail-closed signed receipt 검증은 보존하지만, 별도 사용자 결정 전에는 calibration·registration·provider 실행을 시작하지 않습니다.

WeeklyKPI bounded local dashboard는 스킬 구현 전 `LOCAL_DISCOVERY_PROTOTYPE`으로 보존하며 forward evidence로 재사용하지 않습니다. JSON/CSV 기반 단일 페이지 로컬 대시보드만 다루는 Codex-only V0 `$omc-dashboard`를 추가했습니다. 첫 실제 forward case `repo-ops-20260908-v4`의 기술 검증은 통과했지만 제품 판정은 `REVISION_REQUIRED`입니다. repository health와 dirty repository inventory는 유용했으나, source에 business priority가 없는데 `오늘 먼저 볼 곳`을 제시해 `UNSUPPORTED_PRIORITY_INFERENCE`로 판정했습니다. 스킬은 question evidence contract를 추가했으며 상태는 `SKILL_IMPLEMENTED_NOT_FORWARD_VALIDATED`, 두 번째 독립 case는 `NOT_STARTED`입니다. `WORKFLOW_REPEATABILITY_OBSERVED`, 수정 지시 감소, OMC의 제품 우위는 `NOT_YET_PROVEN`이고 Claude Artifact와 동등하다고 주장하지 않습니다. dashboard 실행 lane은 닫혀 있으며 명시적 호출 없이 Persona Pilot이나 추가 forward test를 자동 시작하지 않습니다.

`claude-code-omc-incremental-value-20260908-v3`는 `raw_claude_code`와 `claude_code_with_omc`를 비교하기 위한 active Stage F 실행 계약이며 현재 `STAGE_F_EXECUTION_CONTRACT_IMPLEMENTED_NOT_STARTED`·실행 비승인 상태입니다. prospective T0→T1 population, 2개 repository의 고정 10건 quota, 일반 incorrect completion과 분리된 fatal envelope, authorization subject, Stage F terminal 순서를 정적으로 봉인했지만 terminal 코드는 아직 구현하지 않았습니다. 모든 결과는 `NO_SUPERIORITY_CLAIM`이며 `claude-code-omc-incremental-value-20260908-v1`과 `claude-code-omc-incremental-value-20260908-v2`는 실행되지 않은 predecessor로 원문 hash에 결속해 보존합니다.

이번 Persona Pilot의 공식 claim은 blind correction-required case 감소이며, 실제 일상 사용자의 수정 지시 30% 감소는 후속 confirmatory study 전까지 `NOT_YET_PROVEN`입니다.

기존 completion lineage를 활용하는 lightweight Completion Observation V0 projection CLI는 `CAPTURE_FEASIBILITY_ONLY`로 유지합니다. Codex-first live 계층은 sealed terminal·completion·lineage 원문과 raw request/output을 보존하고, 저장소 키와 분리된 승인 executor trust anchor로 execution receipt를 검증합니다. 실제 적격 표본은 새 study ID·외부 custody registration·미래 T0가 명시적으로 승인된 뒤에만 수집할 수 있습니다. `completion-quality-live-20260913-v2`는 동결된 설치 identity와 현재 설치 receipt가 불일치해 `OBSERVATION_INVALID`로 보존되며, 과거 receipt·record·registration은 복구하거나 교체하지 않습니다. 이 과거 completion study의 실행 lane은 `NO_ACTIVE_EXECUTION_LANE`이며, 활성 Raw-free cohort v2 자연 관찰과 별개입니다. 이 study의 제품 효과를 주장하지 않습니다. 완료 후 read-only decision context는 agent 보고·독립 재검증 여부·미실행 항목·commit 결속·자동 추천 불가를 먼저 보여줍니다.

후속 v3 절대 수용성 Pilot은 `scripts/omc_absolute_acceptability_pilot.py`에 구현했습니다. 저장소 밖 0600 Ed25519 custody key로 실제 `codex exec --json` 원문을 성공·실패와 관계없이 봉인하고, evaluator가 등록 저장소의 모든 start capture·work-class lock·repository-signed executor-start를 다시 스캔합니다. executor 분류는 start 후 60초 안에 기록하고 그 이후에만 execution을 허용하며, execution receipt가 선택된 executor-start digest를 다시 결속합니다. 별도 source authority가 repository-persisted case stream과 순서가 고정된 completion·verification·비어 있지 않은 raw follow-up event를 봉인하며 evidence 요약과 exact equality를 확인합니다. 완료 case에는 exit code 0과 최종 `turn.completed`, `start ≤ executor-start ≤ execution ≤ completion ≤ exact 24h observation ≤ 실제 collector closure ≤ evaluation`이 필요합니다. `case-close`는 창 이전 완료 case 봉인을 거부하고, 서명된 실패 execution·verification 원문이 있는 OMC/non-OMC 귀책 미완료 case도 strict null/empty shape로 수집하며 동일 내용 재시도만 허용합니다. 14일 first-start 10건(최소 2개 저장소), 미래 시각·구간 밖 event·synthetic provenance·위조·누락 fail-close, 4-way outcome 판정을 제공합니다. v2는 관찰 0건 상태에서 종료했으며 v3도 아직 `draft_unregistered`, 실제 표본 `0/10`입니다.

v3 `run-codex-sidecar`는 `--registration`이 필수이며, 등록된 실행 키·저장소·작업·요청과 repository-signed executor-start를 실행 전에 검증합니다. 모집단은 세션 디렉터리를 기준으로 대조하며 start capture가 없는 세션은 조용히 제외하지 않고 `OBSERVATION_INCONCLUSIVE`로 차단합니다. 과거 세션도 관찰 구간 밖임을 확인할 유효 start capture가 없으면 같은 제한이 적용됩니다.

v3 collector·evaluator는 artifact를 한 번 읽고 크기·해시를 검증한 동일 바이트만 사용합니다. 손상된 영수증·artifact·JSON 인코딩과 잘못된 분류 타입은 구조화된 실패로 반환합니다. 현재 검증은 로컬 회귀 테스트이며 실제 Codex smoke·자연 작업 표본·제품 효과의 근거는 아닙니다. 다음 준비 항목은 [로드맵의 Real-use Product Observation](docs/automatic_model_routing_roadmap.md)을 따릅니다.

Product Value 결과는 두 판정을 분리합니다.

- **운영 대체 판정**: no-key `subscription_bounded` 경로에서도 성공률·시간·token·개입·안전 위반을 비교해 `OPERATIONALLY_REPLACEABLE` 또는 `NOT_REPLACEABLE`로 종료할 수 있습니다.
- **strict hard-token 인증**: exact input count와 native output cap을 증명하는 `provider_enforced` transport만 `STRICTLY_CERTIFIED`가 될 수 있습니다. 운영 기준을 통과했지만 이 capability가 없으면 `HOLD_TRANSPORT`이며, 운영 대체 판정을 무효화하지 않습니다.

두 판정의 claim scope는 `bounded_n_child_execution`으로 제한됩니다. 과거 6건 corpus는 원문 evidence가 소실되어 유효한 development evidence로 승계하지 않으며, 이 결과만으로 Plan, Review 또는 전체 OMC가 기준 제품을 대체한다고 주장하지 않습니다. 외부 운영 대체 주장은 구현과 판정 기준을 고정한 뒤 별도로 선정한 disjoint holdout에서 재현됐을 때만 허용합니다.

상세 상태와 남은 작업은 [자동 모델 라우팅 로드맵](docs/automatic_model_routing_roadmap.md)을 참고하세요.

## Target Architecture — Approved Study, Execution Paused

OMC의 제품 방향은 여러 레포를 운영하는 SaaS 창업자가 새 제품 기능을 요구사항·검증·리뷰 기준까지 완료하도록 돕는 것이다. **Persona Pilot contract revision 7**은 연구 계약 `APPROVED`, 실행 `PAUSED_NOT_CANCELLED`, evidence `NOT_STARTED` 상태다. OMC가 persona·DoD·검증 계약을 정하고 Codex가 실행한 뒤 선언된 검증과 종료 판정을 제공하는 구조를 검증하는 계약은 유지하되, 현재 사용자 판정 대상인 `LOCAL_DISCOVERY_PROTOTYPE`과 섞지 않는다.

Codex adapter는 아직 구현되지 않았고 이번 범위에서 개발하지 않는다. external Codex executor 수동 receipt 프로토콜로만 실행하며, 실제 실행 전 calibration qualification과 synthetic protocol rehearsal을 완료한 뒤 anonymous arm mapping, study·reconciliation 공동 서명 registration, fresh T0와 21일 창, execution·reconciliation·study·blind-adjudication authority를 고정해야 한다. OMC는 외부 executor의 provider 호출 자체를 통제하지 않으며, state evidence cursor와 직전 enrollment hash를 검증하기 전에 수행된 실행은 유효한 Pilot evidence로 인정하지 않는다.

</details>

## 과거 스킬 효과 연구 (참고)

아래 설명과 명령은 당시 cohort 운영 기록입니다. 현재 설치 안내는 [설치](#설치)를 참고하세요.

스킬 개선 가설을 위한 raw-free cohort는 installation registry와 별개입니다. v1은 `setup` 또는 `setup --force`의 strict audit 뒤 자동 활성화되며, 이후 confirmed `omc-plan`·`omc-task`·`omc-review` 세션은 request 원문 없이 work ID·스킬·profile·source identity와 무작위 enrollment ID만 로컬 hash-chain에 기록합니다. 기존 유효 config는 덮어쓰지 않고, 손상 config는 setup을 차단합니다. report는 사용자가 고른 source만 읽으며, 침묵을 성공으로 세지 않습니다.

v2 prospective Pilot은 v1과 분리돼 있습니다. 사용자가 custody 위치에 write-once roster를 먼저 만들고, 정확히 두 Git-origin 기반·credential-free target identity를 같은 `activation-id`·`activation-at`에 결속해야 합니다. setup은 roster member가 아니면 설치 전에 거부하고, v2 config에는 roster SHA-256과 target identity를 함께 결속합니다. report도 같은 roster와 정확히 그 두 source가 모두 있어야 하며, 누락·제3 target·roster binding 불일치는 `pilot_roster_incomplete` 또는 integrity failure로 fail-close합니다. 기존 v1 config·ledger는 변경하지 않고, v2 config가 있으면 review·followup의 기본 기록 경로와 report를 v2로 고정하며 손상된 v2 config는 v1으로 우회하지 않습니다. 이 결과는 workflow-level hypothesis 전용이며 개별 스킬 효과·자동 tuning·제품 효과를 주장하거나 실행하지 않습니다.

```bash
# v1은 setup이 자동 활성화한다. 수동 활성화는 setup 없이 사용할 때만 필요하다.
python3 scripts/omc.py setup --target /path/to/project --force
python3 scripts/omc.py skill-cohort report --source /path/to/project
# v2는 외부 custody roster에 승인한 정확히 두 Pilot target을 먼저 봉인한다.
python3 scripts/omc.py skill-cohort create-v2-roster \
  --target /path/to/pilot-project-a --target /path/to/pilot-project-b \
  --output /path/to/user-custody/omc-v2-roster.json \
  --activation-id <uuid-v4> \
  --activation-at <ISO-8601-with-timezone>
python3 scripts/omc.py setup --target /path/to/pilot-project --force \
  --skill-cohort-v2-activation-id <uuid-v4> \
  --skill-cohort-v2-activation-at <ISO-8601-with-timezone> \
  --skill-cohort-v2-roster /path/to/user-custody/omc-v2-roster.json
python3 scripts/omc.py skill-cohort report --generation v2 \
  --roster /path/to/user-custody/omc-v2-roster.json \
  --source /path/to/pilot-project-a --source /path/to/pilot-project-b
# 현재 pending work에 사용자 후속 결과를 결속한다.
python3 scripts/omc.py skill-cohort record-followup --target /path/to/project --outcome accepted
```

`$omc-review`는 pending work가 있고 taxonomy가 명확할 때만 raw-free review 분류를 기록합니다. 종료 뒤 `수용 / 수정 필요 / 보류` 중 정확한 응답이 오면 같은 pending work에만 outcome을 기록합니다. taxonomy·응답이 불명확하거나 세션이 바뀌거나 후속 반응이 없으면 기록하지 않으며, report는 이를 성공으로 계산하지 않습니다.

## 내부 연구 명령 (참고)

`execute-sequence`, `execute-n-child`, `n-child-acceptance`는 원본 키트 또는 `--with-research-tasks`로 설치한 프로젝트에서 사용합니다. `--with-omc-autopilot`은 이 세 명령을 제외하고 작업 조율에 필요한 공통 모듈을 설치합니다. `scope-check`는 기본 설치에 포함됩니다.

`product-value-*`는 원본 키트에서 실행합니다. 이들 명령은 OMC 자체를 검증하는 내부 research 명령입니다. 기존 자동화와 호환되도록 직접 호출은 유지하지만 루트 `--help`의 일반 사용 목록에는 노출하지 않습니다.
이 research 실행은 일반 개발 작업의 완료율·사용자 마찰 관찰 표본에 포함하지 않습니다.

</details>
