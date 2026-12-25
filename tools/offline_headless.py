"""Child process only. Exercise the installed headless cost path with synthetic stdout."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch


def deny(event, args):
    if event.startswith(('socket.', 'subprocess.', 'os.exec', 'os.spawn', 'os.system')):
        raise RuntimeError('external operation blocked')


def main():
    root = Path.cwd()
    if not root.parent.name.startswith('omc-usage-') or not (root / 'scripts').is_symlink():
        raise RuntimeError('isolated replay directory required')
    sys.addaudithook(deny)
    sys.path.insert(0, str(root / 'scripts'))
    import omc_exec as runner
    import omc_cost as cost
    if any(Path(m.__file__).resolve().parent != (root / 'scripts').resolve() for m in (runner, cost)):
        raise RuntimeError('module origin')
    results = {}
    log = cost._cost_log(root)
    if log.exists():
        raise RuntimeError('requires empty sandbox')
    for name, raw in json.load(sys.stdin).items():
        captured = []
        previous = log.read_bytes() if log.exists() else b''

        def fake(cmd, **kwargs):
            if cmd[:2] != ['offline-stub', 'exec'] or '--json' not in cmd:
                raise RuntimeError('unexpected command')
            if name == 'timeout':
                raise subprocess.TimeoutExpired(cmd, 1, output=raw.encode())
            return subprocess.CompletedProcess(cmd, 1 if name == 'failure' else 0, raw, '')

        def record(*args, **kwargs):
            captured.append(kwargs['llm_json'])
            if name == 'write_error':
                raise OSError('synthetic')
            return original(*args, **kwargs)

        original = cost.record
        with patch.object(runner, '_codex_headless_preflight', return_value=(True, '')), \
                patch.object(runner, '_prepare_codex_headless_runtime', return_value=(None, {})), \
                patch.object(runner, '_resolve_codex_binary', return_value='offline-stub'), \
                patch.object(runner, '_codex_supports_reasoning_effort', return_value=False), \
                patch.object(cost, '_git_diff_stat', return_value=dict(insertions=0, deletions=0, files_changed=0)), \
                patch.object(cost, 'record', side_effect=record), \
                patch.object(subprocess, 'run', side_effect=fake) as invoked, \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = runner._run_codex_headless(root, 'offline', timeout_sec=1,
                                              allow_fallback=False, receipt_id=name)
        if invoked.call_count != 1 or len(captured) != 1:
            raise RuntimeError('execution count')
        content = log.read_bytes() if log.exists() else b''
        if not content.startswith(previous):
            raise RuntimeError('log replaced')
        entry = json.loads(content[len(previous):]) if content != previous else {}
        if entry and entry['session_id'] != name:
            raise RuntimeError('receipt mismatch')
        results[name] = dict(code=code, raw=captured[0], logged=bool(entry), tokens=entry.get('tokens'))
    print(json.dumps(results))


if __name__ == '__main__':
    main()
