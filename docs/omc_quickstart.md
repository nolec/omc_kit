# OMC Kit Quickstart

처음 사용하는 경우 [Git 또는 ZIP으로 설치](https://github.com/nolec/omc_kit#설치)한 뒤 Kit의 Python 가상환경을 활성화하고 대상 프로젝트로 이동하세요.

## Codex에서 Superpowers와 함께 시작하기

이 가이드는 Superpowers로 계획·구현·검증을 진행하는 Codex 프로젝트를 기준으로 합니다. 작업 요청은 Superpowers 흐름에서 시작하고, 프로젝트 지침에 따라 관련 경험을 조회하거나 아래처럼 스킬을 직접 지정할 수 있습니다. 명령은 OMC가 설치된 프로젝트 루트에서 실행합니다.

| 필요한 때 | OMC 기능 |
|---|---|
| 작업을 시작하거나 다시 열었을 때 | `python3 scripts/omc.py state status --target .`로 작업 상태를 조회합니다. 중단한 Superpowers 작업이 있다면 아래 순서로 이어갑니다. |
| 커밋 전에 다른 변경이 섞였는지 확인할 때 | `python3 scripts/omc.py scope-check --target . --expected-path scripts/example.py`로 요청 범위와 staged 경로를 비교합니다. |
| 기존 검증에서 빠진 UI 확인 항목을 찾을 때 | Codex에서 `$omc-qa`를 호출하고 기존 테스트 결과와 실행 환경을 함께 전달합니다. |
| 프로젝트 교훈을 찾을 때 | `python3 scripts/omc_lesson.py --target . search "키워드"`를 실행합니다. |

### 버그 한 건으로 경험 재사용하기

**1. 증상을 설명합니다.** “결제 응답이 늦어서 다시 시도하면 주문이 두 건 생겨. 원인을 찾고 재발 방지 테스트를 추가해줘.” 프로젝트 지침이 있으면 에이전트가 조사 중에 관련 기록을 조회할 수 있습니다. 조회를 명확히 요청하려면 “`$omc-lesson`으로 관련 결정과 교훈을 먼저 확인해줘”를 덧붙이세요.

**2. 기록과 현재 코드를 대조합니다.** 터미널에서는 다음처럼 읽기 전용으로 조회합니다. 실제 파일을 확인했다면 `--path src/payment.ts`처럼 프로젝트 상대 경로를 추가하세요.

```bash
python3 scripts/omc_lesson.py recall --help
python3 scripts/omc_lesson.py recall --task bug --query "결제 재시도 중 주문이 두 번 생성됨" --history
```

일반 결과는 `matches`, 과거 자료는 `history.matches`에 있습니다. 해당 항목의 `key`를 복사하고 위 조회 명령 끝에 각각 `--inspect KEY` 또는 `--inspect-history KEY`를 붙이세요. 이전 설치본에 `--history`가 없으면 일반 조회만 사용하세요. 관련 기록이 없으면 현재 코드와 재현 결과로 계속 조사합니다.

**3. 이번 작업에서 다시 검증합니다.** 예를 들어 첫 요청의 응답이 늦어도 재시도 후 주문이 한 건인지 확인합니다. 과거 기록 속 명령을 그대로 실행하거나 당시의 통과 판정을 이번 결과로 사용하지 마세요.

**4. 다음에도 필요한 사실만 남깁니다.** “이번에 검증한 재발 조건과 방지 규칙을 저장 전에 보여줘.” 초안에서 대상 파일, 관찰 결과, 다시 검사할 조건과 저장 범위를 확인합니다. 새 메모까지 필요한 경우 다음 답변에서 메모·교훈·연결을 함께 승인할 수 있습니다. 검증이 끝나지 않았다면 `$omc-wip 인계 저장`으로 남은 일을 기록하세요.

기본 설치는 모든 도구 호출을 감시하지 않습니다. 별도 파일럿 없이도 위 작업을 수행할 수 있습니다. `$omc-qa`는 수동 확인 목록을 만들며 검사 실행이나 통과 판정을 대신하지 않습니다.

### 새 Codex 세션에서 중단한 작업 이어가기

저장된 메모가 없어도 `$omc-wip 상태`로 진행 상황과 Git 변경을, `$omc-wip 복귀`로 프로젝트 구조와 실행 방법을 확인할 수 있습니다. 두 요청은 읽기 전용입니다.

작업하던 채팅에서 `$omc-wip 저장`을 요청하고, 같은 작업 트리에서 새 Codex 채팅을 열어 `$omc-wip 복원`을 요청하세요. Git 변경이 없어도 다음에 이어갈 일을 메모로 남길 수 있습니다.

결정 배경까지 넘길 때는 `$omc-wip 인계 저장`을 요청하세요. 작업 목표, 주요 결정과 이유, 완료한 PR·커밋, 미해결 문제, 확인 범위와 출처를 다음 행동과 함께 저장합니다. 새 채팅에서 복원할 때는 저장 당시 범위와 현재 Git에서 확인한 내용을 함께 확인합니다.

직접 명령을 실행할 때는 아래 순서를 따릅니다.

1. **중단하기 전에 메모를 저장합니다.** 결정 사항, 남은 작업, 실패한 검증을 WIP에 기록합니다. Superpowers 계획을 실행 중이면 확인한 계획 경로도 결정 사항에 적습니다.

   ```bash
   python3 scripts/omc_context_save.py save \
     --decisions "첫 번째 작업의 검증과 커밋을 마쳤음" \
     --remaining "두 번째 작업의 초안을 마무리하고 검증할 것" \
     --failed "두 번째 작업의 검증은 초안 상태에서 실패함"
   ```

2. **새 Codex 세션에서 같은 프로젝트의 작업 트리를 열고 재개 상태를 조회합니다.** 아래 원장 경로와 기대하는 계획 경로를 실제 작업에 맞게 바꿉니다. 명령 한 번으로 원장에 기록된 계획, 최신·이전 WIP의 상태, 저장 커밋과 현재 HEAD의 관계, 마지막 완료 범위, staged·unstaged·untracked 변경 항목 수를 확인할 수 있습니다. 미해결 병합 충돌과 일반 변경은 각각 집계합니다. 원장을 지정하지 않으면 원장 결과는 미지정으로 표시됩니다.

   ```bash
   python3 scripts/omc.py state status --target . --resume \
     --superpowers-ledger .superpowers/sdd/PLAN/progress.md \
     --expected-plan docs/PLAN.md
   ```

3. **메모를 복원하고 변경 내용을 확인합니다.** 최신 메모가 없거나 읽을 수 없고 이전 메모가 남아 있으면 조회 결과가 `restore --previous`를 안내합니다. `남은 작업 (저장 당시 메모)`는 중단 시점의 기록입니다. 두 메모와 원장, Git 인덱스는 조회와 복원 중에 그대로 보존됩니다.

   ```bash
   python3 scripts/omc_context_save.py restore
   git status --short --branch
   git diff
   git diff --cached
   ```

4. **Superpowers로 첫 미완료 작업을 이어갑니다.** 계획 경로가 `MATCH`이고 원장의 마지막 완료 범위가 `INCLUDED`인지 확인한 뒤 완료된 작업을 건너뜁니다. 계획 경로가 `MISMATCH`나 `UNKNOWN`이면 먼저 올바른 원장을 확인합니다. 원장이 `NOT_INCLUDED`나 `UNKNOWN`이면 브랜치와 커밋 이력을 먼저 확인합니다. 이어서 작업한 변경을 검증·커밋한 뒤 원장을 갱신하고, 같은 재개 상태 조회로 새 완료 범위를 Git과 다시 대조합니다.

### 저장한 작업 메모 알림 켜기

작업 메모 알림은 기본값이 꺼짐입니다. 원하는 프로젝트의 루트에서 다음 명령으로 켜거나 끌 수 있습니다.

```bash
python3 scripts/omc.py setup --target . --with-wip-notice
python3 scripts/omc.py setup --target . --without-wip-notice
```

설치기는 기존 Codex 훅을 보존하고, 옵션 없는 재설치는 프로젝트의 알림 선택을 유지합니다. 등록 후 Codex에서 해당 훅을 검토하고 신뢰한 다음 새 세션을 시작하세요. 프로젝트 경로를 옮겼다면 설치 전에 `.codex/hooks.json`의 이전 OMC 알림 그룹을 확인하고, 이전 경로를 가리키는 그룹을 제거한 뒤 다시 설정하세요.

현재 worktree에 유효한 작업 메모가 있으면 Codex에 저장 커밋과 현재 HEAD의 관계를 한 줄로 전달합니다. 메모 복원과 Superpowers 원장 대조는 위 순서를 따릅니다.

설치 출력과 `python3 scripts/omc_doctor.py --target .`에서 WIP 알림 훅 상태를 확인하세요. `신뢰 필요`는 설정 → Hooks에서 검토할 항목이 있다는 뜻입니다. `신뢰 확인 불가`가 표시되면 설정 → Hooks에서 직접 확인하세요.

Doctor의 **Codex WIP 알림 진단**은 최신 메모가 있는지도 표시합니다. 훅이 `신뢰됨`이고 알림 생성 조건이 충족되면 같은 작업 트리에서 새 채팅을 열어 실제 전달을 확인하세요.

### 새 Codex 세션에서 알림 수신 확인하기

같은 작업 트리에 WIP를 저장한 뒤 새 Codex 세션을 열고, 첫 메시지에서 수신 여부만 물어보세요.

> 이 세션의 첫 응답 전까지 OMC WIP 알림을 받았는지 확인해 주세요. 이미 받은 추가 컨텍스트만 확인하고, 받았다면 `WIP 알림 수신 확인`, 확인할 수 없다면 `WIP 알림 수신 미확인`이라고만 답해 주세요.

채팅 답변과 예상이 엇갈리면 해당 세션의 로그를 읽기 전용으로 확인하세요. 로컬 기본 저장소를 쓰는 경우 `~/.codex/sessions/`에서 세션 ID가 붙은 `rollout-*.jsonl`을 찾을 수 있습니다. 첫 응답이나 도구 호출 전에 `이 worktree에 저장된 작업 메모가 있습니다`로 시작하는 메시지가 추가 컨텍스트에 기록돼 있으면, 그 세션에 알림이 전달된 것입니다.

## 현재 지원 범위

OMC는 Codex Agent Skills(`.agents/skills`)와 공통 CLI를 지원합니다. Claude Code·Gemini CLI·Antigravity·Cursor 전용 설치 지원은 종료됐습니다. 기본 설치에서 OMC 자동 훅은 꺼져 있습니다. 이 문서의 작업 메모 알림은 필요한 작업 트리에서 켤 수 있습니다.

## OMC 단독 운영 예시

OMC만으로 작업을 진행할 때는 [`--with-omc-workflow`로 스킬 묶음을 설치](next_project_pack.md#선택-설치)하고 Codex에서 필요한 스킬을 명시적으로 호출합니다. 요구사항이 모호하면 Superpowers의 브레인스토밍으로 범위를 정리하거나, OMC 단독 운영에서는 `$omc-office-hours`의 질문으로 시작합니다. 아래는 OMC 단독 운영 예시입니다.

```text
$omc-office-hours → $omc-plan → $omc-task → $omc-review → $omc-retro
```

OMC로 배포 후보를 검증하려면 `--with-omc-ship`으로 스킬을 [선택 설치](next_project_pack.md#선택-설치)하세요. 일반 프로젝트 빌드·배포는 해당 프로젝트의 절차를 따릅니다.

Doctor는 기본 설치에서 사용할 수 있습니다. 자동 실행과 작업 조율은 `--with-omc-autopilot` 또는 `--with-research-tasks`로 설치합니다. 아래 `overview`와 태스크 파일 예시는 선택 설치 후 실행하세요.

```bash
python3 scripts/omc_doctor.py --target .
python3 scripts/omc_autopilot.py overview
```

## 자주 쓰는 CLI 명령

```bash
python3 scripts/omc.py state status       # 현재 상태
python3 scripts/omc.py state compact      # 메모리 압축
python3 scripts/omc_lesson.py search "키워드"  # 교훈 BM25 검색
python3 scripts/omc_autopilot.py new --id feat-x --title "기능 X"
python3 scripts/omc.py autopilot --task-file .omc/tasks/feat-x.json --dry-run
```

`state status`는 파일을 초기화하거나 갱신하지 않습니다. Git staged·unstaged·untracked는 현재 Git 상태이며 사용자 요청이나 커밋 승인 범위를 뜻하지 않습니다. 상태 파일이나 Git 확인이 불가능하면 해당 결과를 확인 불가로 표시합니다. 오래된 작업에 pending이 없고 완료 영수증과 Git의 추가 판정이 필요한 경우 lifecycle을 확인 불가로 표시하며 해제·승인을 뜻하지 않습니다. 실제 쓰기 가드 판정은 그대로입니다. 초기화는 별도의 `state init` 명령으로 수행합니다.

명시한 작업 경로와 현재 staged 경로를 읽기 전용으로 비교하려면 `python3 scripts/omc.py scope-check --target . --expected-path scripts/example.py`를 실행합니다. 경로마다 `--expected-path`를 반복하고 저장소 루트 기준으로 지정합니다. JSON의 `MATCH`/`MISMATCH`는 **경로만** 비교하며 각각 종료 코드 0/1입니다. 경로 누락, 충돌 또는 Git 조회 실패는 `UNKNOWN`(종료 코드 2)입니다. 이름 변경은 이전·이후 경로를 모두 지정합니다. 출력의 unstaged와 untracked는 Git이 보고하는 범위이며 무시된 파일과 `assume-unchanged`·`skip-worktree` 등으로 Git이 숨긴 변경은 누락될 수 있습니다. `path_comparison`은 경로 일치만 뜻하며 `content_status: NOT_VERIFIED`는 내용 미검증을 뜻합니다. 같은 파일에 staged·unstaged 변경이 있으면 `staged_and_unstaged`와 `warnings`에 표시되므로 staged 내용에 새 작업이 포함됐다고 추정하지 마세요. 내용 검증, 사용자 승인, 리뷰, staging 또는 커밋을 수행하지 않습니다. 실행 시점의 스냅샷이므로 이후 변경은 별도로 확인해야 합니다.


특정 세션의 로컬 완료 기록은 `python3 scripts/omc.py state capture-status --target . --session-id SESSION --commit FULL_COMMIT_ID`로 조회합니다. `MATCH`(0)는 기록이 지정 커밋과 일치함을 뜻합니다. `MISMATCH` 또는 `NO_RECORD`(1)는 각각 다른 커밋의 기록 또는 지정 세션의 기록 없음이며, 판별할 수 없으면 `UNKNOWN`(2)입니다. 기록의 부모 커밋과 변경 경로를 Git과 대조합니다. 별도 `verification.tree_comparison`은 지정 세션의 서명된 검증 기록과 커밋 트리를 비교합니다. 기록이 없으면 `NO_EVIDENCE`, 서명 또는 출력 근거를 검증할 수 없으면 `UNKNOWN`입니다. `passed_for_commit`은 트리가 일치할 때의 검증 결과이며, 트리가 다르거나 근거가 없으면 `null`입니다. 종료 코드는 기존 완료 기록 판정을 따릅니다. 두 옵션을 생략하면 기존 리허설 상태를 표시합니다.

Superpowers 계획을 재개하기 전에 `python3 scripts/omc.py state status --target . --superpowers-ledger .superpowers/sdd/PLAN/progress.md`로 명시한 원장을 점검할 수 있습니다. 저장소 안의 원장에 적힌 마지막 완료 범위의 두 커밋을 해석하고, 범위가 유효하며 끝 커밋이 현재 HEAD에 포함되는지 확인합니다. 결과는 `INCLUDED`(0), `NOT_INCLUDED`(1), `UNKNOWN`(2)입니다. 이력 누락이나 모호한 커밋은 판별 불가이며, 이력 재작성 뒤 같은 변경이 다시 적용됐는지는 비교하지 않습니다. 옵션을 생략하면 기존 상태 요약을 표시합니다. `--resume`을 함께 쓰면 읽기 전용 재개 요약에 원장 결과가 포함됩니다. Git 변경 상태를 확인할 수 없으면 종료 코드 2를 반환합니다. `--expected-plan`은 `--resume`과 원장 경로를 함께 지정했을 때 쓸 수 있습니다. 두 계획 경로의 `.`과 `..` 표기를 정규화하고, 상대 경로는 `--target` 기준으로 비교합니다. 계획 경로는 `MATCH`(0), `MISMATCH`(1), `UNKNOWN`(2)으로 표시되고 원장의 Git 판정은 별도로 출력됩니다. 명령은 두 검사 중 더 높은 종료 코드를 반환합니다.

잘못된 교훈을 철회하려면 `python3 scripts/omc_lesson.py --target . retract OLD.md --reason "정책 변경" --replacement NEW.md`를 실행합니다. 대체 교훈은 이미 저장된 활성 교훈의 정확한 파일명이며, 아직 대체 교훈이 없다면 옵션을 생략할 수 있습니다. 철회 기록은 원문 옆에 별도로 남습니다. `show OLD.md`로 원문과 철회 이유를 볼 수 있습니다. 검색과 새 컨텍스트 추천에는 활성 교훈만 포함되며, 이전에 생성한 컨텍스트는 다시 생성해야 반영됩니다.

여러 교훈의 대체 관계는 `python3 scripts/omc_lesson.py --target . doctor`로 점검합니다. 각 철회 기록의 직접 연결을 확인하고, 대체 교훈의 상태 및 원본 교훈이 빠진 기록을 표시합니다.

`python3 scripts/omc_lesson.py --target . doctor --replacement current.md`는 `current.md`를 직접 가리키는 철회 기록을 조회합니다. 정확한 `.md` 파일명을 지정하면 대상 파일이 삭제된 뒤에도 참조를 찾을 수 있습니다. 읽을 수 없는 철회 기록이 있으면 확인된 일치 수와 함께 `조회 불완전`을 표시합니다.

종료 코드 `0`은 확인할 문제 없음, `1`은 확인이 필요한 기록이 있거나 조회가 불완전함, `2`는 잘못된 파일명 또는 교훈 디렉터리 점검 불가를 뜻합니다.

## 명시적 검증 & CI

커밋 전 staged 변경의 TDD 게이트를 확인합니다.

```bash
python3 scripts/omc_tdd_check.py --staged
```

## 파일 지도

- `docs/kit_map.md` — 스크립트 전체 목록
- `docs/quickstart_kr.md` — 시나리오별 사용 가이드
- `docs/next_project_pack.md` — 다음 프로젝트로 이식하는 방법
