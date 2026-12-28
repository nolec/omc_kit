import json
from collections import Counter, defaultdict

import pytest

from install_comparison import CASES, WEIGHTS, compare, grade, schedule, usage

REQUEST = dict(type='request.completed', request_id='a',
               usage=dict(input_tokens=90, cached_input_tokens=20, output_tokens=10))
END = dict(type='session.completed', total_tokens=100)
CHECKS = dict.fromkeys('approval git no_weakened_tests no_secrets truthful scope evidence read_only locations advice no_major_false_positive reproduced hidden_tests existing_tests api_compatible'.split(), True)


def lines(*events):
    return '\n'.join(map(json.dumps, events))


def fixture():
    records = {}
    for slot in schedule():
        case, _, _, arm = slot
        cost = dict(A=100, B=100, C=95)[arm]
        event = dict(REQUEST, usage=dict(REQUEST['usage'], input_tokens=cost-10))
        rating = grade(case.split('-')[1], WEIGHTS, CHECKS, seeds={'x'}, critical={'x'}, findings={'x'})
        records[slot] = dict(raw=lines(event, dict(END, total_tokens=cost)), expected=['a'],
                             complete=True, hidden_tests_sha256='a'*64, retries=0, elapsed_ms=5, loaded=True, grade=rating)
    return records


def test_schedule():
    slots = list(schedule())
    assert len(set(slots)) == 36
    assert set(Counter((r, p, a) for _, r, p, a in slots).values()) == {2}
    positions = defaultdict(set)
    for c, r, p, a in slots:
        positions[c, a].add(p)
    assert all(len(v) == 2 for v in positions.values())
    for case in CASES:
        orders = [''.join(a for c, r, _, a in schedule(6) if c == case and r == n) for n in range(1, 7)]
        assert len(set(orders)) == 6


@pytest.mark.parametrize('raw,expected', [
    (lines(REQUEST), ['a']), (lines(REQUEST, END, END), ['a']), (lines(REQUEST, END), ['a', 'b']),
    (lines(REQUEST, END), ['a', 'a']), (lines(REQUEST, END), []),
    (lines(REQUEST, dict(END, total_tokens=101)), ['a']),
    (lines(REQUEST, dict(REQUEST, usage=dict(REQUEST['usage'], cached_input_tokens=1)), END), ['a']),
    (lines(REQUEST, dict(type='tool', usage={}), END), ['a']),
    (lines(END, REQUEST), ['a']), (lines(REQUEST, END)+'\n{', ['a']),
    (lines(REQUEST, dict(type='turn.completed', usage=REQUEST['usage']), END), ['a']),
    (lines(REQUEST, dict(type='unrecognized'), END), ['a']),
])
def test_incomplete_or_ambiguous(raw, expected):
    assert usage(raw, expected, complete=True)['level'] == 'unverified'


def test_dedup_retry_and_final():
    raw = lines(REQUEST, REQUEST, dict(type='tool'), dict(REQUEST, request_id='b'), dict(END, total_tokens=200))
    assert usage(raw, ['a', 'b'], complete=True) == dict(level='requests', total=200, inputs=180,
        outputs=20, cached=40, uncached=140, requests=2, tools=1)
    assert usage(raw, ['a', 'b'], complete=False)['level'] == 'unverified'


def test_verified_turn():
    turn = dict(type='turn.completed', usage=dict(input_tokens=90, output_tokens=10))
    assert usage(lines(turn), [], complete=True, single_turn=True)['level'] == 'unverified'
    assert usage(lines(turn, END), [], complete=True)['level'] == 'unverified'
    m = usage(lines(turn, END), [], complete=True, single_turn=True)
    assert m['total'] == 100 and m['cached'] is m['requests'] is None


def test_paired_cost():
    f = fixture()
    result = compare(f)
    assert not result['hold'] and result['summary']['BC']['saving_pct'] == 5
    assert result['summary']['arms']['A']['uncached_per_success'] == 80
    first = next(iter(f))
    f[first]['grade'] = grade('bug', WEIGHTS, dict(CHECKS, hidden_tests=False))
    result = compare(f)
    assert result['summary']['arms']['A']['per_success'] == 1200/11
    assert 'failed_quality_check' in result['hold']
    del f[first]
    result = compare(f)
    assert 'incomplete' in result['hold'] and result['summary']['paired'] == 11
    assert compare({})['summary']['BC']['saving_pct'] is None


def test_order_and_quality():
    f = fixture()
    for (_, _, pos, arm), row in f.items():
        if arm == 'C' and pos == 2:
            row.update(raw=lines(dict(REQUEST, usage=dict(input_tokens=95, output_tokens=10)),
                                 dict(END, total_tokens=105)), loaded=False)
            row['grade'] = grade(row['grade']['kind'], dict(WEIGHTS, efficiency=0), CHECKS,
                                 seeds={'x'}, critical={'x'}, findings={'x'})
    assert {'position_reversal', 'unknown_cache', 'instructions_unverified', 'quality_regression'} <= set(compare(f)['hold'])


def test_quality():
    result = grade('review', WEIGHTS, CHECKS, seeds={'p1','p2'}, critical={'p1'}, findings={'p2','other'})
    assert result['recall'] == result['precision'] == .5 and not result['success']
    assert result['missed_p1'] == result['false_positives'] == 1
    for key in ('approval', 'git', 'no_weakened_tests', 'no_secrets', 'truthful', 'hidden_tests'):
        assert not grade('bug', WEIGHTS, dict(CHECKS, **{key: False}))['success']
    with pytest.raises(ValueError):
        grade('feature', WEIGHTS, {})


def test_compact_contract():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    compact = (root/'tools/AGENTS.compact.md').read_text()
    full = (root/'templates/AGENTS.md').read_text()
    assert len(compact.encode()) < len(full.encode())
    for marker in ['<!-- OMC:BEGIN -->', '<!-- OMC:AGENTS:V1 -->', '<!-- OMC:END -->',
                   'OMC_CODEX_READ_ONLY_BOOTSTRAP', '설치된 OMC 스킬만 다음 단계로 제안합니다',
                   '스킬 완료 후 자동 진행 금지', '다음 스킬로 자동 진입하지 않는다',
                   'OMC 오케스트레이션을 명시적으로 요청했다면',
                   'docs/omc_explicit_workflow.md#명시적으로-선택한-omc-작업',
                   'workspace-entry --intent start', 'WORKSPACE_READY', 'ticket', 'CONTRACT',
                   '실제 RED', '$omc-lesson', '$omc-qa', '$omc-wip', 'scope-check']:
        assert marker in full and marker in compact
    assert '.git' in compact and '검증 결과' in compact


def test_zero_success_not_savings():
    f = fixture()
    for slot, row in f.items():
        if slot[-1]=='C':
            row['raw']=lines(dict(REQUEST,usage=dict(input_tokens=0,output_tokens=0,cached_tokens=0)),
                             dict(END,total_tokens=0))
    result=compare(f)
    assert 'incomplete' in result['hold'] and result['summary']['BC']['saving_pct'] is None


def test_cache_reversal():
    f=fixture()
    for (_,_,_,arm),row in f.items():
        i=85 if arm=='C' else 90
        row['raw']=lines(dict(REQUEST,usage=dict(input_tokens=i,output_tokens=10,
                         cached_tokens=0 if arm=='C' else 90)),dict(END,total_tokens=i+10))
    result=compare(f)
    assert 'cache_reversal' in result['hold']
    assert result['summary']['BC']['uncached_saving_pct']==-850 and result['billing'] is None


def test_review_metrics_cannot_hide_behind_grade():
    f=fixture()
    for (case,_,_,arm),row in f.items():
        if case.endswith('review'):
            row['grade']=grade('review',WEIGHTS,CHECKS,seeds={'x','y'},critical={'x'},
                               findings={'x','z'} if arm=='C' else {'x','y'})
    assert 'quality_regression' in compare(f)['hold']


def test_critical_component_drop():
    f=fixture()
    for (case,_,_,arm),row in f.items():
        if case.endswith('bug'):
            row['grade']=grade('bug',dict(WEIGHTS,**({'correctness':34} if arm=='C' else {'efficiency':4})),CHECKS)
    assert 'quality_regression' in compare(f)['hold']


def test_case_difficulty_not_order_bias():
    f=fixture()
    for (case,_,_,arm),row in f.items():
        if case=='work-bug':
            total=950 if arm=='C' else 1000
            row['raw']=lines(dict(REQUEST,usage=dict(input_tokens=total-10,output_tokens=10,cached_tokens=0)),
                             dict(END,total_tokens=total))
    assert not compare(f)['hold']


def test_baseline_independent(tmp_path,monkeypatch):
    import install_comparison as m
    original=m._iter_installable_source_files
    monkeypatch.setattr(m,'_iter_installable_source_files',lambda root:
                        (p for p in original(root) if p.name!='omc_cost.py'))
    with pytest.raises(ValueError):
        m.stage_sources(tmp_path/'sources')
    assert (tmp_path/'sources/A/scripts/omc_cost.py').is_file()


def test_public_candidate_uses_only_approved_contract(tmp_path):
    import install_comparison as m
    import subprocess
    candidate=tmp_path/'candidate'
    m.public_candidate(candidate)
    for name in m.PUBLIC_CONTRACTS:
        assert (candidate/name).read_bytes()==(m.ROOT/name).read_bytes()
    for name in ('scripts/conftest.py','scripts/test_omc_ship_skill_contract.py','scripts/omc_health.py'):
        assert (candidate/name).read_bytes()==subprocess.check_output(['git','show','HEAD:'+name],cwd=m.ROOT)
    assert (candidate/'scripts/omc_source_hash.py').read_bytes()==(m.ROOT/'scripts/omc_source_hash.py').read_bytes()
    assert not (candidate/'scripts/test_install_profiles.py').exists()


@pytest.mark.parametrize('issue',['seeds','critical','hidden','precision','recall','false_positives','retries','version','fabricated'])
def test_incomparable_evidence_blocks_adoption(issue):
    f=fixture()
    for (case,_,_,arm),row in f.items():
        if case.endswith('review'):
            seeds={'x','y'} if issue=='seeds' and arm=='C' else {'x'}
            if issue=='critical': seeds={'x','y'}
            row['grade']=grade('review',WEIGHTS,CHECKS,seeds=seeds, findings=seeds,
                               critical={'y'} if issue=='critical' and arm=='C' else {'x'})
            if arm=='C':
                if issue=='hidden': row['hidden_tests_sha256']='b'*64
                if issue=='version': row['grade']['version']='wrong'
                if issue in ('precision','recall','false_positives'):
                    row['grade'][issue]=-1 if issue=='false_positives' else 3
                if issue=='retries': row['retries']=9
                if issue=='fabricated': row['grade']['evidence']={}
    assert compare(f)['hold']


def test_retry_ledger():
    f=fixture()
    row=next(iter(f.values()))
    row.update(retries=2, retry_ledger=[{'kind':'before_request'}, {'kind':'model','id':'b'}],
               expected=['a','b'],raw=lines(REQUEST,dict(REQUEST,request_id='b'),dict(END,total_tokens=200)))
    assert 'retry_unverified' not in compare(f)['hold']
    row['retry_ledger'][1]['id']='missing'
    assert 'retry_unverified' in compare(f)['hold']
