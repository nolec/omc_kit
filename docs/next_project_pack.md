# 새 프로젝트에 OMC 설치

Git 복제본 또는 GitHub ZIP을 푼 원본 폴더에서 대상 프로젝트에 설치합니다. [원본 다운로드와 가상환경 준비](https://github.com/nolec/omc_kit#설치)를 먼저 진행하세요. 아래의 `$OMC_SOURCE`에는 원본 체크아웃의 실제 절대 경로를 지정하세요.

```bash
OMC_SOURCE=/path/to/omc_kit
source "$OMC_SOURCE/.venv/bin/activate"
python3 "$OMC_SOURCE/scripts/install.py" --target /path/to/new-project
cd /path/to/new-project
python3 scripts/omc_doctor.py --target .
```

OMC는 Codex 스킬과 공통 CLI를 설치하고, 설치에 사용한 원본 경로를 `.omc/install-source.json`에 기록합니다. 설치기가 기존 `AGENTS.md`에 OMC 관리 블록을 추가하거나 갱신합니다. 세션·도구·Git 자동 훅은 비활성 상태입니다.

일반 작업은 Superpowers와 프로젝트 규칙을 따릅니다. 커밋 범위 확인, 작업 재개, 교훈 검색은 [Quickstart](omc_quickstart.md)에서 시작합니다. OMC 작업 흐름을 직접 선택했다면 [상세 운영 문서](omc_explicit_workflow.md)를 참고하세요.

프로젝트의 규칙과 `.omc/lessons/`의 교훈, `.omc/tasks/`의 작업 정의는 해당 프로젝트에서 관리합니다. 다른 프로젝트에 설치할 때 재사용할 공통 파일과 설치 구조는 [킷 지도](kit_map.md)에서 확인할 수 있습니다.

## 선택 설치

신규 설치의 기본 스킬은 `omc-wip`, `omc-lesson`, `omc-qa` 세 개입니다. 상태 조회와 커밋 범위 확인 등 공통 CLI는 기본 설치에 포함됩니다.

- `--with-omc-workflow`는 OMC 단독 작업 스킬 8개와 프롬프트 생성기 `scripts/auto_prompt.py`를 설치합니다. 단독 작업 묶음을 포함하는 옵션도 생성기를 설치합니다. `--with-research-tasks`만 지정하면 생성기는 설치되지 않습니다. `omc-office-hours`, `omc-ceo-review`, `omc-plan`, `omc-critique`, `omc-task`, `omc-investigate`, `omc-review`, `omc-retro`가 포함됩니다.
- `--with-omc-autopilot`은 자동 실행·작업 조율 모듈 9개와 `omc-autopilot` 스킬, OMC 단독 작업 스킬 묶음을 설치합니다.
- `--with-omc-benchmark`는 제품·기능 벤치마크 스킬을 설치합니다.
- `--with-omc-dashboard`는 JSON·CSV 기반 로컬 대시보드 스킬을 설치합니다.
- `--with-omc-ship`은 OMC로 배포 후보를 검증하는 스킬과 OMC 단독 작업 스킬 묶음을 설치합니다.
- `--with-pr-create`는 `pr-create`, 선행 스킬인 `omc-ship`, OMC 단독 작업 스킬 묶음을 함께 설치합니다.

`install.py`와 `omc.py setup`에서 위 옵션을 사용할 수 있습니다. 일반 재설치와 `--force`에서 기존 스킬 파일을 보존합니다.

일반 재설치는 이 설치 안내와 Quickstart의 현재 해시가 설치 영수증에 기록된 OMC 전용 관리 사본의 해시와 일치할 때 문서를 갱신합니다. 소유권이 확인되지 않거나 프로젝트에서 편집한 사본은 보존합니다. 상세 운영 문서와 QA 스킬 안내도 설치 영수증에 따라 갱신합니다.

- `--with-research-tasks`는 관찰 배치 등 연구용 태스크 정의 8개와 연구 도구, 자동 실행·작업 조율 모듈 9개, 순차·병렬 실행 및 검증 모듈 3개를 설치합니다. 이 옵션만으로는 단독 작업 스킬이 추가되지 않습니다. 배치 실행 전에 사용할 프로필의 모든 태스크 파일을 준비합니다. `--dry-run`은 태스크 순서만 출력합니다.
- `--with-shared-lessons`는 공용 교훈 6개를 설치합니다. 설치된 공용 교훈은 프로젝트 교훈과 함께 검색됩니다.

두 옵션은 설치 명령과 `omc.py setup`에서 독립적으로 지정할 수 있습니다. 일반 설치와 `--force`는 기존 태스크·교훈을 보존합니다. 기존 연구 태스크를 명시적으로 마이그레이션할 때는 설치기의 `--force --migrate-shared-tasks`를 사용합니다.
