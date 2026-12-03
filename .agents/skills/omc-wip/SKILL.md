---
name: omc-wip
description: "명시적으로 OMC 작업 메모를 저장·인계·복원할 때 사용합니다. 새 Codex 채팅에서 작업을 이어가기 위한 맥락과 Superpowers 원장·Git 이력을 확인합니다."
---

# OMC WIP

`$omc-wip 저장`, `$omc-wip 인계 저장`, `$omc-wip 복원`을 지원합니다. 작업 중인 Git worktree의 루트를 확인하고 그곳의 OMC 설치본을 사용합니다. Git 인덱스, stash, 원장과 프로젝트 파일은 이 스킬에서 조회만 합니다. 프로젝트 루트와 메모 경로를 지정하는 환경 변수가 있다면 아래처럼 해당 명령에서만 비웁니다.

## 저장

1. 확인한 완료 작업·결정, 다음에 할 일, 검증에서 실패한 내용만 현재 채팅과 Git에서 정리합니다. Superpowers 계획을 실행하고 있다면 확인한 계획 경로를 완료·결정 항목에 포함합니다. 다음 작업이 정해지지 않았다면 `미정`으로 기록합니다.
2. 명시적인 저장 요청에 따라, Git 변경이 0건인 경우에도 아래 기존 CLI를 실행합니다. 실패한 검증이 있다면 `--failed`로 추가합니다.

   ```bash
   env -u OMC_PROJECT_ROOT -u OMC_WIP_PATH python3 -B scripts/omc_context_save.py save \
     --decisions "확인한 완료 작업과 결정" --remaining "다음에 할 일"
   ```

3. `[WIP] 저장 완료`와 출력 경로를 확인한 뒤 저장된 경로와 다음 행동을 알려줍니다. 최신 메모가 있으면 CLI가 그것을 직전 메모로 보존합니다. 저장이 실패하면 실패 원문을 보고합니다.

## 인계 저장

`$omc-wip 인계 저장`은 새 채팅에서도 결정 배경을 알아야 할 때 사용합니다. 현재 채팅, Git, 사용자가 지정한 출처를 바탕으로 정리합니다. 접근하지 못한 이전 채팅이나 PR은 사용자 제공 링크와 함께 미확인으로 표시합니다.

- `--decisions`에 **인계 요약**으로 저장합니다. 확인 범위를 첫 줄에 적고, 작업 목표, 주요 결정과 이유, 완료한 PR·커밋, 미해결 문제, 출처를 정리합니다. 확인한 Superpowers 계획 경로가 있으면 함께 적습니다.
- `--remaining`에는 다음 한 행동을 적습니다. 확인한 실패가 있으면 `--failed`에 남깁니다.
- 일반 저장과 같은 명령을 실행합니다. 성공 시 메모 경로, 확인 범위, 다음 행동을 알려줍니다.

## 복원

1. 같은 worktree에서 메모를 확인합니다. 최신 메모가 없거나 손상됐으며 CLI가 이전 메모를 안내하면 `restore --previous`를 사용하고 어느 메모를 확인했는지 표시합니다.

   ```bash
   env -u OMC_PROJECT_ROOT -u OMC_WIP_PATH python3 -B scripts/omc_context_save.py restore
   ```

2. 인계 요약이 있으면 저장 당시 확인 범위와 출처, 미확인 항목을 먼저 보여줍니다. 저장 당시 판단과 이번에 확인한 사실을 구분합니다. 링크는 필요할 때 출처를 찾는 데 사용합니다.
3. 현재 Git과 대조합니다. 사용자 요청 또는 저장 당시 메모에서 기대하는 Superpowers 계획을 확인하고, 그 계획에 해당하는 `.superpowers/sdd/` 아래의 `progress.md`를 찾습니다. 계획과 원장이 확인되면 두 경로를 실제 값으로 바꿔 아래 명령을 실행합니다.

   ```bash
   python3 -B scripts/omc.py state status --target . --resume \
     --superpowers-ledger "확인한 progress.md 경로" --expected-plan "이어갈 계획 경로"
   ```

   계획이나 원장이 명확하지 않으면 `state status --target . --resume`으로 WIP와 Git을 확인하고, 원장 대조를 마치려면 어떤 경로가 필요한지 알립니다.
4. `MATCH`와 `INCLUDED`를 확인하고, 계획과 원장의 완료 기록 및 현재 작업 트리에서 첫 미완료 작업을 읽어 제시합니다. `MISMATCH`, `NOT_INCLUDED`, `UNKNOWN`이면 멈추고 불일치나 확인이 필요한 항목을 보고합니다. WIP의 다음 작업은 저장 당시 메모로 표시합니다. 복원만 요청했으면 재개 지점을 보고하고, 이어서 진행하라고 요청했으면 확인한 지점에서 기존 실행 흐름을 따릅니다.
