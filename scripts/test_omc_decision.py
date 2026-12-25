import json
from pathlib import Path
import subprocess
import sys

import pytest

CLI = Path(__file__).with_name('omc_lesson.py')


def run(root, *args, ok=True):
    result = subprocess.run([sys.executable, '-B', CLI, '--target', root, 'decision', *args],
                            capture_output=True, text=True)
    assert result.returncode == (0 if ok else 1), result.stderr
    return json.loads(result.stdout) if ok else result.stderr


@pytest.fixture
def project(tmp_path):
    (tmp_path / 'pay.py').write_text('v1')
    (tmp_path / 'other.py').touch()
    return tmp_path


def add(root, key='refresh', path='pay.py', **kw):
    return run(root, 'add', key, '--title', '카드 등록 후 재조회', '--reason', '결제 화면 갱신',
               '--source', 'PR #42', '--path', path, **kw)


def test_scoped_search_and_freshness(project):
    assert run(project, 'search', '--path', 'pay.py') == []
    assert not (project / '.omc').exists()
    add(project)
    assert not (project / '.omc/lessons').exists()
    assert run(project, 'search', '로그인') == []
    assert run(project, 'search', '카드', '--path', 'other.py') == []
    hit, = run(project, 'search', '카드')
    assert hit['source'] == 'PR #42' and hit['status'] == 'current'
    (project / 'pay.py').write_text('v2')
    assert run(project, 'search', '--path', 'pay.py')[0]['status'] == 'stale'
    (project / 'pay.py').unlink()
    assert run(project, 'show', 'refresh')['status'] == 'unverified'


def test_supersede(project):
    add(project)
    add(project, ok=False)
    add(project, 'new')
    for bad in ('refresh', '../new', 'missing'):
        run(project, 'retract', 'refresh', '--reason', '변경', '--replacement', bad, ok=False)
    run(project, 'retract', 'refresh', '--reason', 'SDK 변경', '--replacement', 'new')
    original = run(project, 'show', 'refresh')
    assert original['status'] == 'superseded' and original['replacement'] == 'new'
    assert [r['id'] for r in run(project, 'search', '카드')] == ['new']
    run(project, 'retract', 'new', '--reason', '폐기')
    assert run(project, 'show', 'new')['status'] == 'retracted'
    assert run(project, 'search', '카드') == []
    add(project, ok=False)


def test_invalid_inputs_and_links(project):
    for bad in ('../escape', '', 'a/b'):
        add(project, bad, ok=False)
    for bad in ('../pay.py', '/etc/hosts', 'missing', '.'):
        add(project, path=bad, ok=False)
    (project / 'link').symlink_to(project / 'pay.py')
    add(project, path='link', ok=False)
    if not (project / '.omc').exists():
        (project / '.omc').symlink_to(project)
    else:
        (project / '.omc/decisions').symlink_to(project)
    add(project, ok=False)
    assert not (project / 'refresh.json').exists()


def test_multiple_paths_and_short_search(project):
    run(project, 'add', 'both', '--title', '카드 결제', '--reason', '이유' * 500,
        '--source', 'PR #45', '--path', 'pay.py', '--path', 'other.py')
    (project / 'other.py').write_text('change')
    hit, = run(project, 'search', '--path', 'pay.py')
    assert hit['status'] == 'stale'
    assert 'reason' not in hit
    assert run(project, 'show', 'both')['reason'] == '이유' * 500


def test_bad_record_and_bad_marker(project):
    add(project)
    path = project / '.omc/decisions/refresh.json'
    marker = path.with_name('refresh.json.retracted.json')
    marker.write_text('broken')
    add(project, 'healthy')
    result = subprocess.run([sys.executable, '-B', CLI, '--target', project,
                             'decision', 'search', '카드'], capture_output=True, text=True)
    assert result.returncode == 1
    assert '조회 불완전' in result.stderr and marker.name in result.stderr
    assert [hit['id'] for hit in json.loads(result.stdout)] == ['healthy']
    run(project, 'show', 'refresh', ok=False)
    marker.unlink()
    path.write_text('{}')
    run(project, 'search', '카드', ok=False)


def test_replacement_must_match_current_files(project):
    add(project)
    add(project, 'old')
    (project / 'pay.py').write_text('v2')
    run(project, 'retract', 'refresh', '--reason', '바꿈', '--replacement', 'old', ok=False)
    assert run(project, 'show', 'refresh')['status'] == 'stale'


def test_rank_current_before_limit_and_hash_once(project, monkeypatch):
    import argparse
    import omc_lesson as lesson

    for key in 'abc':
        add(project, key)
    (project / 'pay.py').write_text('v2')
    add(project, 'z')
    calls = []
    original = lesson._fingerprint

    def count(root, name):
        calls.append(name)
        return original(root, name)

    monkeypatch.setattr(lesson, '_fingerprint', count)
    hits = lesson._decision(project, argparse.Namespace(action='search', path='pay.py',
                                                       query='', top=3))
    assert hits[0]['id'] == 'z' and len(hits) == 3
    assert calls == ['pay.py']
    assert run(project, 'search', '카드', '--top', '1')[0]['id'] == 'z'


def test_filename_noise_and_limits(project):
    (project / 'src').mkdir()
    (project / 'src/index.ts').touch()
    add(project)
    add(project, 'index', 'src/index.ts')
    for query in ['unrelated.py', 'src/unknown.ts', 'apps/other/index.ts']:
        assert run(project, 'search', query) == []
    assert run(project, 'search', 'pay.py')[0]['id'] == 'refresh'
    assert run(project, 'search', '--path', 'src/index.ts')[0]['id'] == 'index'
    run(project, 'add', 'long', '--title', '가' * 400, '--source', '나' * 400,
        '--reason', '한도', '--path', 'other.py')
    hit, = run(project, 'search', '한도')
    assert len(hit['title']) <= 100 and len(hit['source']) <= 150
    assert len(run(project, 'show', 'long')['title']) == 400


def test_marker_validation_and_chain(project):
    add(project)
    add(project, 'next')
    run(project, 'retract', 'refresh', '--reason', '변경', '--replacement', 'next')
    marker = project / '.omc/decisions/refresh.json.retracted.json'
    record = json.loads(marker.read_text())
    for field, val in [('replacement', 123), ('replacement', 'refresh'), ('replacement', '../a'),
                       ('reason', ' '), ('retracted_at', 'bad')]:
        marker.write_text(json.dumps({**record, field: val}))
        run(project, 'show', 'refresh', ok=False)
    marker.write_text(json.dumps(record))
    assert run(project, 'show', 'refresh')['replacement_status'] == 'current'
    run(project, 'retract', 'next', '--reason', '만료')
    assert run(project, 'show', 'refresh')['replacement_status'] == 'retracted'
    marker.write_text(json.dumps({**record, 'replacement': 'missing'}))
    assert run(project, 'show', 'refresh')['replacement_status'] == 'unverified'


def test_wip_explicit_reference_only(project):
    import os
    env = dict(os.environ, OMC_PROJECT_ROOT=str(project), OMC_WIP_PATH='')
    def wip(*args):
        return subprocess.run([sys.executable, '-B', CLI.with_name('omc_context_save.py'), *args],
                              env=env, text=True, capture_output=True, check=True).stdout
    add(project)
    add(project, 'unrelated')
    wip('save', '--decision-id', 'refresh', '--decisions', '작업')
    (project / 'pay.py').write_text('change')
    output = wip('restore')
    assert 'refresh' in output and 'stale' in output and 'unrelated' not in output
    wip('save', '--remaining', '일반 작업')
    assert 'refresh' not in wip('restore')
    run(project, 'retract', 'refresh', '--reason', '취소')
    assert 'retracted' in wip('restore', '--previous')


def test_installed_git_policy(project):
    from omc_setup_gitignore import dry_run_git_migration
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=project, text=True)
    git('init', '-q')
    add(project, 'shared')
    tracked = '.omc/decisions/shared.json'
    git('add', '-f', tracked)
    for _ in range(2):
        subprocess.run([sys.executable, '-B', CLI.with_name('install.py'), '--target', project],
                       capture_output=True, check=True)
    add(project, 'local')
    assert git('check-ignore', '.omc/decisions/local.json')
    assert git('ls-files', tracked).strip() == tracked
    receipt = json.loads((project / '.omc/install-receipt.json').read_text())
    assert tracked not in dry_run_git_migration(project, receipt)['untrack']


def test_project_isolation_and_mixed_freshness(project):
    run(project, 'add', 'mixed', '--title', '결제', '--reason', '갱신',
        '--source', 'PR #10', '--path', 'pay.py', '--path', 'other.py')
    isolated = project / 'isolated'
    isolated.mkdir()
    (isolated / 'pay.py').write_text('v1')
    assert run(isolated, 'search', '--path', 'pay.py') == []
    assert not (isolated / '.omc').exists()
    (project / 'pay.py').write_text('v2')
    (project / 'other.py').unlink()
    assert run(project, 'show', 'mixed')['status'] == 'unverified'


def test_unreadable_decision_reference_preserves_wip(project):
    import os
    env = dict(os.environ, OMC_PROJECT_ROOT=str(project), OMC_WIP_PATH='')
    cli = [sys.executable, '-B', CLI.with_name('omc_context_save.py')]
    subprocess.run([*cli, 'save', '--remaining', '작업 유지', '--decision-id', 'absent'],
                   env=env, check=True)
    assert subprocess.run([*cli, 'save', '--decision-id', '../bad'], env=env).returncode == 1
    output = subprocess.check_output([*cli, 'restore'], env=env, text=True)
    assert '작업 유지' in output and 'absent: unverified' in output


@pytest.mark.parametrize('ids', [['refresh', '../bad', None], None, 'refresh'])
def test_restore_with_invalid_ids(project, ids):
    add(project)
    path = project / '.omc/wip/latest.json'
    path.parent.mkdir()
    raw = json.dumps(dict(saved_at='2026', remaining='keep', decision_ids=ids)).encode()
    path.write_bytes(raw)
    import os
    result = subprocess.run([sys.executable, '-B', CLI.with_name('omc_context_save.py'), 'restore'],
                            env=dict(os.environ, OMC_PROJECT_ROOT=str(project), OMC_WIP_PATH=''),
                            text=True, capture_output=True)
    assert result.returncode == 0 and 'keep' in result.stdout
    assert 'unverified' in result.stdout and '../bad' not in result.stdout
    assert ('refresh: current' in result.stdout) == isinstance(ids, list)
    assert path.read_bytes() == raw
