# OMC 단순화 부록 — 스크립트 124개

2026-12-27 · 79be6775 · [설계로 돌아가기](2026-12-27-omc-simplification.md)

대상은 Git에 있는 scripts/ 직속 Python 중 test_*, conftest.py를 제외한 124개다. scripts/omc_*.py 116개와 기타 8개를 포함한다. 배포 구분은 omc_source_hash.is_deployed_script_name의 첫 일치 조건이다. 연구 설치에는 자동화 파일도 포함된다. 소스는 해당 함수가 배포하지 않는다는 뜻이다.

실재/등록은 외부 13곳의 같은 상대 경로 파일 존재 수와 설치 영수증 항목 수다. 호출 빈도가 아니다. 참조 열은 이 표 안의 **호출자 방향**이며 omc_ 접두사와 .py를 줄였다. AST Import·ImportFrom에는 함수 내부와 조건부도 포함한다. 문자열은 파일명 리터럴로, 도움말·목록·검사도 포함한다. 동적 조합, 셸, 외부 경로, 테스트는 별도 확인이 필요하다. 빈 열은 삭제 허가가 아니다.

|스크립트|배포|실재/등록|판정|import한 모듈|파일명 언급 모듈|
|---|---|---:|---|---|---|
| compose_prompt.py | 기본 | 13/13 | 관리 명령 통합 | — | doctor, setup_gitignore, source_hash |
| omc_domain.py | 기본 | 13/13 | 관리 명령 통합 | — | doctor, omc |
| omc_role_suggest.py | 기본 | 13/13 | 관리 명령 통합 | — | doctor, install |
| omc_ship_preflight.py | 기본 | 13/13 | 관리 명령 통합 | — | — |
| omc_skill_check.py | 기본 | 13/13 | 관리 명령 통합 | — | install |
| omc_sync_ssot.py | 기본 | 13/13 | 관리 명령 통합 | — | install |
| omc_context.py | 기본 | 13/13 | 기억·인계 유지 | — | doctor, lesson, state |
| omc_context_save.py | 기본 | 13/13 | 기억·인계 유지 | state, wip_notice | doctor, state |
| omc_decision_input.py | 기본 | 13/13 | 기억·인계 유지 | autopilot, skill_benchmark, state | — |
| omc_edit_resume.py | 기본 | 13/13 | 기억·인계 유지 | guard, output_contract, pipeline_guard, state | — |
| omc_lesson.py | 기본 | 13/13 | 기억·인계 유지 | context, context_save, pipeline_history, verification | doctor, install |
| omc_pipeline_history.py | 기본 | 13/13 | 기억·인계 유지 | verification | — |
| omc_state.py | 기본 | 13/13 | 기억·인계 유지 | absolute_acceptability_pilot, auto_prompt, autopilot_safe, completion_observation, context_save, edit_resume, guard, hooks, observation_install_continuity, observed_completion, pipeline_guard, run, skill_effectiveness_cohort, skill_effectiveness_cohort_v3, verification | context, doctor, guard, omc, workspace_entry |
| omc_verification.py | 기본 | 13/13 | 기억·인계 유지 | context_save, doctor, pipeline_history, state | — |
| omc_wip_notice.py | 기본 | 13/13 | 기억·인계 유지 | doctor | doctor, hook_contract |
| omc_completion_observation.py | 기본 | 13/13 | 보호·검증 유지 | guard | guard |
| omc_guard.py | 기본 | 13/13 | 보호·검증 유지 | workspace_entry | doctor, omc, validation_command, workspace_entry |
| omc_home_observation.py | 기본 | 13/13 | 보호·검증 유지 | ad_native_supervisor, native_red_evidence, pipeline_guard, validation_command, workflow_preflight, workflow_validation | ad_native_supervisor, workflow_validation |
| omc_native_command.py | 기본 | 13/13 | 보호·검증 유지 | home_observation, native_red_evidence, pipeline_guard, validation_command, workflow_validation | — |
| omc_native_red_evidence.py | 기본 | 13/13 | 보호·검증 유지 | ad_validation_runtime, home_observation, pipeline_guard, validation_command, workflow_validation | workflow_validation |
| omc_observation_install_continuity.py | 기본 | 13/13 | 보호·검증 유지 | completion_observation, skill_effectiveness_cohort_v3 | — |
| omc_output_contract.py | 기본 | 13/13 | 보호·검증 유지 | autopilot, pipeline_guard, task_review_pilot, workflow_validation | autopilot, workflow_validation |
| omc_pipeline_guard.py | 기본 | 13/13 | 보호·검증 유지 | autopilot, autopilot_safe, edit_resume, home_observation, native_red_evidence, output_contract, pipeline_history, state, validation_command, verification, visual_check, workflow_validation | ad_integration_runner, autopilot, doctor, guard, hooks, install, tdd_check, workflow_validation |
| omc_quality_gate.py | 기본 | 13/13 | 보호·검증 유지 | autopilot, install_audit, role_suggest, ship_preflight, tdd_check | tdd_check |
| omc_review_snapshot.py | 기본 | 13/13 | 보호·검증 유지 | peer_review, pipeline_guard, ship_preflight, skill_effectiveness_cohort, skill_effectiveness_cohort_v3, state | — |
| omc_run.py | 기본 | 13/13 | 보호·검증 유지 | — | doctor, omc |
| omc_scope_check.py | 기본 | 13/13 | 보호·검증 유지 | — | omc |
| omc_tdd_check.py | 기본 | 13/13 | 보호·검증 유지 | — | autopilot, doctor, edit_resume, guard, install, omc, validation_command |
| omc_test_suite.py | 기본 | 13/13 | 보호·검증 유지 | quality_gate | — |
| omc_validation_command.py | 기본 | 13/13 | 보호·검증 유지 | pipeline_guard, pipeline_history, workflow_validation | native_command, workflow_validation |
| omc_visual_check.py | 기본 | 13/13 | 보호·검증 유지 | ad_validation_runtime, pipeline_guard, pipeline_history, validation_command, workflow_preflight, workflow_validation | — |
| omc_work_class_lock.py | 기본 | 13/13 | 보호·검증 유지 | guard, state | — |
| omc_workflow_preflight.py | 기본 | 13/13 | 보호·검증 유지 | ad_validation_runtime, home_observation, validation_command, workflow_validation | — |
| omc_workflow_validation.py | 기본 | 13/13 | 보호·검증 유지 | autopilot, validation_command | — |
| omc_autopilot.py | 자동화 | 10/0 | 선택 실행기 통합 | — | observed_collect_batch, omc, orchestrator, source_hash |
| omc_autopilot_safe.py | 자동화 | 10/0 | 선택 실행기 통합 | autopilot | source_hash |
| omc_autopilot_workflow.py | 자동화 | 10/0 | 선택 실행기 통합 | autopilot | source_hash |
| omc_autopilot_workspace.py | 자동화 | 10/0 | 선택 실행기 통합 | autopilot, autopilot_safe | source_hash |
| omc_codex_output_readability.py | 자동화 | 10/0 | 선택 실행기 통합 | autopilot | source_hash |
| omc_executor_shadow.py | 자동화 | 10/0 | 선택 실행기 통합 | n_child_acceptance, n_child_scheduler, orchestrator, product_value_v4_decomposition, sequence | product_value_acceptance, source_hash |
| omc_mission.py | 자동화 | 10/0 | 선택 실행기 통합 | autopilot, autopilot_safe | source_hash |
| omc_orchestrator.py | 자동화 | 10/0 | 선택 실행기 통합 | autopilot | omc, source_hash |
| omc_scope.py | 자동화 | 10/0 | 선택 실행기 통합 | executor_shadow, n_child_acceptance, product_value_v4_decomposition | source_hash |
| omc_n_child_acceptance.py | 연구 | 5/0 | 선택 연구 유지 | — | omc, source_hash |
| omc_n_child_scheduler.py | 연구 | 5/0 | 선택 연구 유지 | n_child_acceptance, product_value_acceptance, product_value_v4_freeze | omc, product_value_acceptance, source_hash |
| omc_observed_collect_batch.py | 연구 | 10/0 | 선택 연구 유지 | — | source_hash |
| omc_sequence.py | 연구 | 4/0 | 선택 연구 유지 | — | omc, source_hash |
| omc_skill_benchmark.py | 연구 | 10/0 | 선택 연구 유지 | — | source_hash |
| auto_prompt.py | 워크플로 | 2/0 | 선택 워크플로 유지 | — | chat, install, omc, source_hash |
| install.py | 기본 | 13/13 | 설치·진단 유지 | — | doctor, hooks, install_audit, omc, setup_gitignore, skill_check, source_hash, version |
| omc.py | 기본 | 13/13 | 설치·진단 유지 | — | autopilot, chat, codex_command_results, context, doctor, guard, install, peer_review, pipeline_guard, plan_runtime_pilot, setup_gitignore, source_hash, state, verification |
| omc_codex_hook_status.py | 기본 | 13/13 | 설치·진단 유지 | doctor, install | — |
| omc_doctor.py | 기본 | 13/13 | 설치·진단 유지 | — | install, omc |
| omc_git_hooks.py | 기본 | 13/13 | 설치·진단 유지 | install, install_audit | — |
| omc_hook_contract.py | 기본 | 13/13 | 설치·진단 유지 | codex_hook_status, doctor, install, install_audit | — |
| omc_hooks.py | 기본 | 13/13 | 설치·진단 유지 | — | doctor, omc |
| omc_install_audit.py | 기본 | 13/13 | 설치·진단 유지 | completion_observation, doctor, observation_install_continuity, omc, skill_effectiveness_cohort_v3 | omc |
| omc_installation_registry.py | 기본 | 13/13 | 설치·진단 유지 | — | omc |
| omc_setup_gitignore.py | 기본 | 13/13 | 설치·진단 유지 | doctor, install, install_audit, skill_check | omc |
| omc_source_hash.py | 기본 | 13/13 | 설치·진단 유지 | install, install_audit, skill_check, version | — |
| omc_utils.py | 기본 | 13/13 | 설치·진단 유지 | autopilot, chat, cost, exec, guard, run, state | doctor |
| omc_version.py | 기본 | 13/13 | 설치·진단 유지 | install, install_audit, installation_registry, state | — |
| omc_workspace_entry.py | 기본 | 13/13 | 설치·진단 유지 | auto_prompt | omc |
| generate_omc_review_synthetic_report.py | 소스 | 0/0 | 소스 한정·확장 보류 | — | — |
| omc_absolute_acceptability_pilot.py | 소스 | 3/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_ad_integration_runner.py | 소스 | 1/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_ad_native_supervisor.py | 소스 | 1/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_ad_validation_runtime.py | 소스 | 1/0 | 소스 한정·확장 보류 | ad_native_supervisor | source_hash |
| omc_changeset_suggest.py | 소스 | 3/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_claude_incremental_value.py | 소스 | 3/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_closure.py | 소스 | 3/0 | 소스 한정·확장 보류 | closure_decision | source_hash |
| omc_closure_decision.py | 소스 | 3/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_codex_command_results.py | 소스 | 0/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_codex_subscription_adapter.py | 소스 | 4/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_decision_policy_feasibility.py | 소스 | 3/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_health.py | 소스 | 5/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_openai_responses_transport.py | 소스 | 4/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_peer_trace.py | 소스 | 2/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_plan_gold_signoff.py | 소스 | 3/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_product_value_acceptance.py | 소스 | 5/0 | 소스 한정·확장 보류 | product_value_corpus_preflight, product_value_environment_probe, product_value_v4_freeze | omc, source_hash |
| omc_product_value_arm_adapter.py | 소스 | 4/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_product_value_corpus_preflight.py | 소스 | 3/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_product_value_corpus_v2.py | 소스 | 3/0 | 소스 한정·확장 보류 | product_value_corpus_preflight | source_hash |
| omc_product_value_environment_probe.py | 소스 | 4/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_product_value_evidence_bundle.py | 소스 | 5/0 | 소스 한정·확장 보류 | product_value_acceptance | omc, source_hash |
| omc_product_value_preregistration.py | 소스 | 5/0 | 소스 한정·확장 보류 | product_value_acceptance, product_value_v4_freeze | omc, source_hash |
| omc_product_value_v4_decomposition.py | 소스 | 3/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_product_value_v4_freeze.py | 소스 | 4/0 | 소스 한정·확장 보류 | product_value_v4_decomposition | omc, source_hash |
| omc_provider_backend_conformance.py | 소스 | 3/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_provider_exec_adapter.py | 소스 | 4/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_provider_transport_probe.py | 소스 | 3/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_review_adapter.py | 소스 | 3/0 | 소스 한정·확장 보류 | review_orchestration | source_hash |
| omc_review_adjudicator_runner.py | 소스 | 3/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_review_baseline_builder.py | 소스 | 3/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_review_blind.py | 소스 | 3/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_review_candidate_builder.py | 소스 | 3/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_review_compare.py | 소스 | 3/0 | 소스 한정·확장 보류 | generate_omc_review_synthetic_report, review_baseline_builder, review_candidate_builder, review_provider_batch | source_hash |
| omc_review_execution_bundle.py | 소스 | 3/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_review_orchestration.py | 소스 | 3/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_review_provider_batch.py | 소스 | 3/0 | 소스 한정·확장 보류 | review_execution_bundle | source_hash |
| omc_review_runner.py | 소스 | 3/0 | 소스 한정·확장 보류 | review_execution_bundle, review_provider_batch | source_hash |
| omc_review_v6_adjudication.py | 소스 | 3/0 | 소스 한정·확장 보류 | review_adjudicator_runner | source_hash |
| omc_review_v6_screening.py | 소스 | 3/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_task_review_pilot.py | 소스 | 3/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_termination_observer.py | 소스 | 1/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_work_packet_feasibility.py | 소스 | 3/0 | 소스 한정·확장 보류 | — | source_hash |
| omc_hub_push.py | 기본 | 13/13 | 신규 노출 제거 후보 | — | install |
| omc_chat.py | 기본 | 13/13 | 실행기 선택 이관 1차 | — | doctor, install |
| omc_cost.py | 기본 | 13/13 | 실행기 선택 이관 1차 | autopilot, exec | doctor |
| omc_exec.py | 기본 | 13/13 | 실행기 선택 이관 1차 | autopilot, executor_shadow, orchestrator | autopilot, chat, doctor, install, peer_review, skill_benchmark |
| omc_peer_review.py | 기본 | 13/13 | 실행기 선택 이관 1차 | — | doctor, omc |
| omc_plan_benchmark.py | 기본 | 13/13 | 연구 의존 분리 후 이관 | plan_gold_signoff, plan_pilot, plan_runtime_pilot | — |
| omc_plan_candidate_universe.py | 기본 | 13/13 | 연구 의존 분리 후 이관 | absolute_acceptability_pilot, guard, state, work_class_lock | — |
| omc_plan_context_selection.py | 기본 | 13/13 | 연구 의존 분리 후 이관 | plan_candidate_universe | — |
| omc_plan_pilot.py | 기본 | 13/13 | 연구 의존 분리 후 이관 | plan_runtime_pilot | — |
| omc_plan_runtime_pilot.py | 기본 | 13/13 | 연구 의존 분리 후 이관 | plan_candidate_universe, plan_context_selection | — |
| omc_preregistration_registry.py | 기본 | 13/13 | 연구 의존 분리 후 이관 | plan_candidate_universe, product_value_evidence_bundle, product_value_preregistration, work_packet_feasibility | — |
| omc_rfc3161_timestamp.py | 기본 | 13/13 | 연구 의존 분리 후 이관 | plan_candidate_universe, preregistration_registry, product_value_preregistration | — |
| omc_observed_completion.py | 기본 | 13/13 | 측정 경로 통합 | — | omc |
| omc_skill_effectiveness_cohort.py | 기본 | 13/13 | 측정 경로 통합 | review_snapshot, skill_effectiveness_cohort_v3, state | omc |
| omc_skill_effectiveness_cohort_v3.py | 기본 | 13/13 | 측정 경로 통합 | review_snapshot, skill_effectiveness_cohort, state | — |
| autopilot.py | 소스 | 3/0 | 호환·관리 진입점 재검토 | — | — |
| export_repo.py | 소스 | 0/0 | 호환·관리 진입점 재검토 | — | — |
| safe_trash.py | 소스 | 0/0 | 호환·관리 진입점 재검토 | — | guard |

## STEP 1.0 추가 경로

이 표는 위의 Python 정적 목록을 보완한다. 문자열과 셸을 통한 간접 호출은 개별 경로로 확인한다.

| 진입점 | 필요한 파일 또는 명령 | 분리 조건 |
|---|---|---|
| templates/run omc | auto_prompt → omc.py prompt 흐름과 omc_exec → omc_cost | workflow 지원과 사전 검사 |
| templates/run omc-chat | omc_chat → omc.py prompt → auto_prompt, omc_exec → omc_cost | workflow 지원과 사전 검사 |
| omc.py peer-review | omc_peer_review → review_snapshot, omc.py prompt → auto_prompt, omc_exec → omc_cost, state note | async 분리 전 검사 |
| tools/offline_headless.py | omc_exec, omc_cost | 소스 전용 |
| tools/handoff_pilot.py | omc_exec의 Codex 명령 구성 | 소스 전용 |
| tools/handoff_comparison.py | omc_cost의 사용량 파서 | 소스 전용 |
| templates/.agent-hooks/omc-session-end.sh | omc.py hook session_end, 선택적 omc_cost record | 기본 배포에서 제외. 미측정과 0 구분 |
| omc_skill_benchmark | 실행기 파일을 경로로 동적 로딩 | 연구 프로필에 실행기 포함 |
| omc_guard, omc_state, omc_work_class_lock | plan_candidate_universe를 통한 작업 분류 검증 | STEP 2 보호 계약 통과 전 유지 |
