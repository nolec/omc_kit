<!-- OMC:BEGIN -->
<!-- OMC:AGENTS:V1 -->
## Engineering Ethos
모든 판단은 ETHOS.md를 따른다. 완성하라 / 찾아라 / 사람이 결정한다 / 지루한 것을 선택해라.

## OMC — Orchestrated Multi-agent Craft
<!-- OMC_CODEX_READ_ONLY_BOOTSTRAP -->
Codex는 요청을 받기 전 원본에서 state init·session_start를 실행하지 않습니다. 훅 미발화 시에도 수동 초기화 금지. 상태·계획 조회는 읽기 전용이다.
일반 작업은 Superpowers와 프로젝트 규칙을 따른다. 현재 작업 트리에 설치된 OMC 스킬만 다음 단계로 제안합니다. 기본은 `$omc-wip`·`$omc-lesson`·`$omc-qa`. 조회나 QA 목록 작성만으로 구현을 시작하지 않는다.
상태는 `python3 scripts/omc.py state status --target .`, 교훈은 `python3 scripts/omc_lesson.py --target . search "키워드"`. 커밋 전 scope-check, .git과 사용자 변경 보호, 검증 결과와 미검증 범위 보고.

명시한 OMC 작업에만 적용한다(--with-omc-workflow). $omc-plan·$omc-task·$omc-investigate·$omc-review 등 선택한 스킬 계약과 [운영 참조](docs/omc_explicit_workflow.md#명시적으로-선택한-omc-작업)를 첫 변경 전에 읽고 역할·Tier·승인을 확인한다. OMC 오케스트레이션을 명시적으로 요청했다면 오케스트레이션 사용 원칙을 따른다.
새 구현은 신뢰하는 kit에서 `python3 -I -B scripts/omc.py workspace-entry --intent start --source <원본> --request <요청> [--parent <승인된외부부모>]`로 고유 공간을 준비한다. ticket 경로·SHA와 workspace/work/session binding을 보존하고 같은 요청에 재사용한다. 기존 작업은 기존 ticket·workspace/work ID로 연결한다. 모호하면 식별만 확인하고 원본 복구·새 작업 전환 금지.
WORKSPACE_READY는 공간 준비뿐이다. 편집 전 상태와 요청 연결을 확인하고 동작·API 변경 전 CONTRACT, 신규 구현 파일은 승인된 CONTRACT와 실제 RED가 필요하다. 버그 재현 등 Tier별 RED 의무와 예외는 운영 참조를 따른다.

## OMC 스킬 완료 후 자동 진행 금지
결과를 보고하고 다음 스킬로 자동 진입하지 않는다. 승인된 단일 작업과 이미 제시한 로컬 커밋 선택 예외는 운영 참조를 따른다.
<!-- OMC:END -->
