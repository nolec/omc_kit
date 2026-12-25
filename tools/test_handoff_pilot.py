"""Offline checks for the archived experiment. Never start a live CLI."""
import json
import subprocess

import pytest

import handoff_pilot as pilot


def test_balanced_orders():
    assert len(set(pilot.SLOTS)) == len(pilot.SLOTS) == 24
    for case in ('S2', 'S3', 'P1', 'P3'):
        arms = [arm for key, _, arm in pilot.SLOTS if key == case]
        assert sorted(arms[:3]) == list('ABC')
        assert arms[:3] == arms[3:][::-1]


def test_trial_uses_read_only_and_keeps_only_one_turn(tmp_path, monkeypatch):
    ref = 'note:' + 'a' * 32
    monkeypatch.setattr(pilot, 'fixture', lambda *_: ({'A': 'memo'}, {ref+'.json': {}, 'find.json': {}}))
    monkeypatch.setattr(pilot.omc_exec, '_resolve_codex_binary', lambda: 'stub')

    def simulate(cmd, **kwargs):
        assert cmd[0] == 'stub' and cmd[cmd.index('-s')+1] == 'read-only'
        assert '--no-subagents' in cmd and '--no-read-memories' in cmd
        assert cmd[cmd.index('--web-search')+1] == 'disabled'
        pilot.Path(cmd[cmd.index('-o')+1]).write_text(ref)
        event = dict(type='turn.completed', usage=dict(input_tokens=30, output_tokens=8, cached_input_tokens=10))
        return subprocess.CompletedProcess(cmd, 0, json.dumps(event), '')

    monkeypatch.setattr(subprocess, 'run', simulate)
    pilot.trial(0, tmp_path)
    raw = (tmp_path / '01.json').read_text()
    assert ref not in raw
    assert json.loads(raw)['tokens'] == [30, 8, 10]
    with pytest.raises(ValueError, match='already run'):
        pilot.trial(0, tmp_path)
