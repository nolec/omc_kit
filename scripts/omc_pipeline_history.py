"""Read an explicit Pipeline Guard report without evaluating a completion gate."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
import hashlib
import inspect
from io import BytesIO
import json
import os
from pathlib import Path
import re
import stat

import omc_pipeline_guard as guard
from omc_verification import (ERRORS, PIPELINE_ID as ID, SnapshotReadError, SnapshotUnavailable,
                              decode_object as _decode, require, sensitive, valid_pipeline_id)
from omc_lesson import _short

HASH = re.compile('[a-f0-9]{64}')
INVALID = ERRORS + (AttributeError, IndexError, ImportError, ArithmeticError)
ORDER = ('unknown', 'failed', 'blocked', 'unrun', 'passed')
# Persisted v1 identifier. Reading an ordinary report must not load the visual oracle.
VISUAL_CHECK_ID = 'browser-visual-controlled'
_VISUAL_DEFINITION = {'visual_policy', 'visual_manifest_sha256'}
_VISUAL_ITEM = {'report_file', 'report_sha256'}
_SESSION_FIELDS = {'visual_result_set', 'validation_commands_policy_sha256'}


def _verifier_kind(session, key):
    definition = session['definitions'][key]
    item = session['report']['checks'][key]
    visual = key == VISUAL_CHECK_ID
    tests = key == 'tests' and 'validation_commands_policy_sha256' in session['basis']
    # Only reserved fields have placement constraints. Other extensions are allowed.
    if ((_VISUAL_ITEM | _SESSION_FIELDS | {'validation_receipt'}) & definition.keys()
            or (_VISUAL_DEFINITION | _SESSION_FIELDS) & item.keys()):
        return 'unsupported'
    if not visual and (_VISUAL_DEFINITION & definition.keys() or _VISUAL_ITEM & item.keys()):
        return 'unsupported'
    if not tests and 'validation_receipt' in item:
        return 'unsupported'
    if visual:
        return 'stored_pixels'
    return 'baseline_regression' if tests else None


def _labels(definition):
    labels = {}
    truncated = []
    controls = []
    for field in ('target', 'method', 'expected', 'target_version'):
        value = definition['pass_condition' if field == 'expected' else field]
        if sensitive(value):
            labels[field] = '[redacted]'
        else:
            labels[field] = _short(value, 120)
            if labels[field] != value:
                truncated.append(field)
            if not value.isprintable():
                controls.append(field)
    return dict(labels, truncated_fields=truncated, control_fields=controls)


def _requires_label_review(view):
    return bool(view['truncated_fields'] or view['control_fields'] or '[redacted]' in view.values())


def _latest(root, sid):
    # _load_approved_basis follows paths and reads unbounded text. Use its schema
    # validator after the same no-follow traversal used by state status instead.
    directory = guard._basis_path(root, sid)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, flags)
    try:
        for part in directory.relative_to(root).parts:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        names = [n for n in os.listdir(fd) if n.endswith('.json')]
    finally:
        os.close(fd)
    if not names:
        raise FileNotFoundError('basis_missing')
    require(all(re.fullmatch(r'[1-9][0-9]{0,17}\.json', n) for n in names))
    return max(int(n[:-5]) for n in names)


def _unknown(reason, status='incomplete'):
    return dict(status=status, reason=reason, result='unknown', next='review_reference',
                review_required=True, evidence_status='unavailable')


class _VerifierUnavailable(Exception):
    pass


@contextmanager
def _loading_verifier():
    # Keep actual validation outside this boundary so programming errors surface.
    try:
        yield
    except (ImportError, SyntaxError, NameError, AttributeError) as error:
        raise _VerifierUnavailable from error


def _check_api(module, functions, constants=()):
    if (any(not callable(getattr(module, name, None)) for name in functions)
            or any(not hasattr(module, name) for name in constants)):
        raise _VerifierUnavailable


def _check_call(function, *args, **kwargs):
    # Bind without executing the verifier. A TypeError in its body is not an API mismatch.
    try:
        inspect.signature(function).bind(*args, **kwargs)
    except (TypeError, ValueError) as error:
        raise _VerifierUnavailable from error


@contextmanager
def _reading_input():
    try:
        yield
    except (FileNotFoundError, SnapshotReadError):
        raise
    except OSError as error:
        raise SnapshotReadError from error


class _ReceiptReads:
    """Replay preflighted evidence. Retain only digests for large tools."""
    def __init__(self, history, policy):
        self.history = history
        self.baseline = Path(policy['tools']['baseline_tests']['path'])
        self.baseline_bytes = None
        self.digests = {}

    def read(self, path):
        if path == self.baseline and path not in self.history.inputs:
            if self.baseline_bytes is None:
                with _reading_input():
                    self.baseline_bytes = path.read_bytes()
            return self.baseline_bytes
        return self.history._input(path)

    def digest(self, path):
        if path not in self.digests:
            if path in self.history.inputs or path == self.baseline:
                raw = self.read(path)
            else:
                with _reading_input():
                    raw = path.read_bytes()
            self.digests[path] = hashlib.sha256(raw).hexdigest()
        return self.digests[path]


class PipelineHistory:
    """One command's immutable input snapshot, keyed by explicit session and check."""

    def __init__(self, root, read):
        self.root = root
        self.read = read
        self.inputs = {}
        self.sessions = {}
        self.items = {}

    def _input(self, path):
        if path not in self.inputs:
            with _reading_input():
                self.inputs[path] = self.read(path, self.root)
        raw = self.inputs[path]
        if raw is None:
            raise FileNotFoundError(path)
        return raw

    def _raw(self, name, pin=None):
        path = Path(name)
        require(path.parts and not path.is_absolute() and '..' not in path.parts
                and '.git' not in path.parts and path.as_posix() == name)
        raw = self._input(self.root / path)
        if pin is not None:
            require(hashlib.sha256(raw).hexdigest() == pin)
        return raw

    def _bound(self, ref):
        require(HASH.fullmatch(ref['sha256']))
        return self._raw(ref['path'], ref['sha256'])

    def _load(self, sid):
        if os.environ.get('OMC_EDIT_RESUME_CONTEXT'):
            return _unknown('unsupported_generation')
        try:
            raw = self._raw(f'.omc/verification/{sid}.json')
        except FileNotFoundError:
            return _unknown('report_missing', 'absent')
        try:
            report = _decode(raw)
        except INVALID:
            return _unknown('invalid_report')
        if 'edit_resume' in report:
            return _unknown('unsupported_generation')
        try:
            revision = _latest(self.root, sid)
        except FileNotFoundError:
            return _unknown('basis_missing')
        basis = guard._validate_basis(_decode(self._raw(
            f'.omc/verification-bases/{sid}/{revision}.json')), sid)
        definitions = {c['id']: c for c in basis['checks']}
        # Bind the full Guard key set before filtering unprintable IDs in find().
        require(report['session_id'] == sid and basis['revision'] == revision
                and report['basis_sha256'] == guard._basis_digest(basis)
                and isinstance(report['checks'], dict) and report['checks'].keys() == definitions.keys())
        return dict(status='found', basis=basis, report=report, definitions=definitions)

    def session(self, sid):
        require(valid_pipeline_id(sid))
        if sid not in self.sessions:
            try:
                self.sessions[sid] = self._load(sid)
            except INVALID:
                self.sessions[sid] = _unknown('invalid_session_or_basis')
        return self.sessions[sid]

    def _preflight_policy(self, policy):
        # The existing receipt verifier re-hashes frozen tools outside the checkout.
        # Reject special files, arbitrary large inputs and unbounded pin inventories.
        tools = policy['tools']
        paths = [Path(ref['path']) for ref in tools.values()]
        paths.extend(Path(name) for name in policy.get('oracle_pins', {}))
        if 'visual' in policy:
            paths.append(Path(policy['visual']['playwright_module']) / 'package.json')
        require(len(paths) <= 64)
        for path in paths:
            require(path.is_absolute())
            with _reading_input():
                info = path.lstat()
            require(stat.S_ISREG(info.st_mode) and info.st_size <= 256 * 1024 * 1024)
        if 'visual_requirement' in policy:
            requirement = _decode(self._bound(policy['visual_requirement']))
            self._builder_inputs(requirement['policy'])

    def _builder_inputs(self, policy):
        inputs = policy['builder_inputs']
        require(isinstance(inputs, dict) and 0 < len(inputs) <= 64)
        for name, pin in inputs.items():
            require(HASH.fullmatch(pin))
            self._raw(name, pin)

    def _tests(self, basis, item):
        with _loading_verifier():
            import omc_validation_command as commands
            _check_api(commands, ('validate_receipt',), ('POLICY',))
            _check_call(commands.validate_receipt, self.root, None, None, 'tests',
                        historical=True, reads=None)
        ref = item.get('validation_receipt')
        if not ref:
            raise FileNotFoundError
        pin = basis['validation_commands_policy_sha256']
        require(HASH.fullmatch(pin))
        policy = _decode(self._raw(commands.POLICY, pin))
        require(policy['session_id'] == basis['session_id'] and policy['arm'] == 'omc-kit'
                and policy['run_id'] == basis['run_id'])
        self._preflight_policy(policy)
        receipt = _decode(self._bound(ref))
        require(receipt['profile'] == 'tests' and receipt['before'] == receipt['after']
                == item['code_snapshot_sha256'])
        folder = Path(ref['path']).parent
        for stream in ('stdout', 'stderr'):
            self._bound(receipt[stream])
        require(set(receipt['artifacts']) == {'jest'})
        jest = receipt['artifacts']['jest']
        require(jest['path'] == str(folder / 'jest.json'))
        counts = _decode(self._bound(jest))
        # Reuse the frozen policy's tool pins, invocation and Jest judgment.
        verified = commands.validate_receipt(self.root, ref, pin, 'tests', historical=True,
                                             reads=_ReceiptReads(self, policy))
        require(verified == receipt and verified['status'] == item['status']
                and verified['status'] in ('passed', 'failed'))
        total = counts['numTotalTests']
        require(type(total) is int and total > 0 and type(counts['numFailedTests']) is int)
        return dict(test_count=total, failed_count=counts['numFailedTests'],
                    judgment_scope='baseline_regression')

    def _visual(self, basis, record, definition, item):
        with _loading_verifier():
            import omc_visual_check as visual
            _check_api(visual, ('sha', 'validate_manifest', 'judge', 'overall'),
                       ('AD_PROFILE', 'CRITERIA', 'VARIANTS'))
            _check_call(visual.judge, None, None, None)
            _check_call(visual.overall, None)
            if visual.CHECK_ID != VISUAL_CHECK_ID:
                raise _VerifierUnavailable
        policy = definition.get('visual_policy')
        snapshot = item['code_snapshot_sha256']
        require(HASH.fullmatch(snapshot))
        if policy is not None or basis.get('task_profile') == visual.AD_PROFILE:
            requirement = _decode(self._raw('.omc/visual-requirement.json'))
            require(requirement['policy'] == policy and requirement['run_id'] == basis['run_id']
                    and basis['task_profile'] == visual.AD_PROFILE)
            self._builder_inputs(policy)
            _check_api(visual, ('validate_requirement',))
            visual.validate_requirement(self.root, requirement, read=self._input)
            pin = visual.sha(json.dumps(policy, sort_keys=True, separators=(',', ':')).encode())
            group = record['visual_result_set']
            require(group['schema_version'] == 'omc-visual-result-set/v1'
                    and group['policy_sha256'] == pin and group['run_id'] == basis['run_id']
                    and group['code_snapshot_sha256'] == snapshot and len(group['reports']) == 2)
            refs = group['reports']
        else:
            require('visual_result_set' not in record)
            refs = [dict(path=item['report_file'], sha256=item['report_sha256'])]
        seen, results = set(), []
        build = None
        for ref in refs:
            report = _decode(self._bound(ref))
            manifest_raw = report['manifest_raw'].encode()
            require(report['schema_version'] == 'omc-visual-report/v1'
                    and report['target'] == str(self.root) and report['criteria'] == visual.CRITERIA
                    and report['code_snapshot_sha256'] == snapshot
                    and report['manifest_sha256'] == visual.sha(manifest_raw))
            manifest = _decode(manifest_raw)
            visual.validate_manifest(manifest)
            require(manifest['dpr'] not in seen and HASH.fullmatch(manifest['bundle_sha256'])
                    and all(HASH.fullmatch(v) for v in manifest['build_inputs'].values()))
            identity = (manifest['bundle_sha256'], manifest['build_inputs'])
            require(build is None or build == identity)
            build = identity
            seen.add(manifest['dpr'])
            if policy is None:
                require(definition['visual_manifest_sha256'] == report['manifest_sha256'])
            else:
                require(manifest['policy_sha256'] == pin and manifest['run_id'] == basis['run_id']
                        and manifest['images_per_variant'] == policy['images_per_variant']
                        and all(manifest['build_inputs'].get(k) == v for k,v in policy['builder_inputs'].items()))
            parent = Path(ref['path']).parent
            hashes = report['evidence_hashes']
            require(set(hashes) == {'screen.png', 'capture.json'})
            def artifact(name):
                return self._bound(dict(path=str(parent/name), sha256=hashes[name]))
            screen = artifact('screen.png')
            # Check PNG dimensions before the shared pixel oracle decodes the image.
            dpr = manifest['dpr']
            require(screen[:8] == b'\x89PNG\r\n\x1a\n' and screen[12:16] == b'IHDR'
                    and int.from_bytes(screen[16:20], 'big') == 1440*dpr
                    and int.from_bytes(screen[20:24], 'big') == 1000*dpr)
            capture = _decode(artifact('capture.json'))
            with _loading_verifier():
                # Image.open lazily imports plugins. preinit alone ignores ImportError.
                from PIL import Image, PngImagePlugin
                _check_api(Image, ('open', 'preinit'))
                Image.preinit()
                decoder = Image.OPEN.get('PNG')
                if (PngImagePlugin is None or not isinstance(decoder, tuple) or len(decoder) != 2
                        or not callable(decoder[0]) or (decoder[1] is not None and not callable(decoder[1]))):
                    raise _VerifierUnavailable
            rows = visual.judge(manifest, capture, BytesIO(screen))
            require(rows == report['variants'] and [r['id'] for r in rows] == visual.VARIANTS
                    and visual.overall(rows) == report['status'])
            results.append(report)
        require(item['status'] in ('passed', 'failed') and visual.overall(results) == item['status'])
        return dict(judgment_scope='stored_pixels')

    def _assess(self, session, key):
        basis, report = session['basis'], session['report']
        definition = session['definitions'][key]
        item = report['checks'][key]
        require(isinstance(item, dict) and item['definition_sha256'] == guard._check_digest(definition))
        status = item['status']
        require(status in ORDER[1:] and isinstance(item['evidence'], str))
        if status == 'passed':
            require(item['evidence'].strip() and HASH.fullmatch(item['code_snapshot_sha256']))
        view = dict(status='found', reported_result=status, result=status, evidence_status='reported',
                    review_required=False, evidence_present=bool(item['evidence'].strip()),
                    next='check_environment' if status == 'passed' else 'rerun_scope',
                    **_labels(definition))
        if _requires_label_review(view):
            view.update(review_required=True, next='review_reference')
        kind = _verifier_kind(session, key)
        try:
            if kind == 'baseline_regression':
                view.update(self._tests(basis, item))
            elif kind == 'stored_pixels':
                view.update(self._visual(basis, report, definition, item))
            elif kind == 'unsupported':
                view.update(_unknown('unsupported_receipt'))
                return view
            else:
                return view
            view['evidence_status'] = 'receipt_verified'
        except _VerifierUnavailable:
            view.update(_unknown('verifier_unavailable'))
        except FileNotFoundError:
            view.update(_unknown('receipt_missing'))
        except (SnapshotReadError, PermissionError):
            view.update(_unknown('receipt_unavailable'))
        except INVALID:
            view.update(_unknown('receipt_mismatch'))
        return view

    def show(self, sid, key, *, for_wip=False):
        require(valid_pipeline_id(key))
        session = self.session(sid)
        if (sid, key) not in self.items:
            if session['status'] != 'found':
                item = session
            elif key not in session['definitions']:
                item = _unknown('check_missing', 'absent')
            else:
                try:
                    item = self._assess(session, key)
                except INVALID:
                    item = _unknown('invalid_check')
            self.items[sid, key] = dict(dict(ref=f'pipeline:{sid}:{key}', source='pipeline_record',
                                             test_count=None, failed_count=None, judgment_scope=None, evidence_file='not_provided',
                                             execution_code_match='unknown', environment_match='unknown'), **item)
        result = self.items[sid, key].copy()
        if 'truncated_fields' in result:
            result['truncated_fields'] = result['truncated_fields'].copy()
            # Only the WIP renderer quotes controls as complete JSON escapes.
            if for_wip:
                result['control_fields'] = result['control_fields'].copy()
            else:
                for field in result.pop('control_fields'):
                    result[field] = ''.join(c if c.isprintable() else ' ' for c in result[field])
        return result

    def validate_view(self, view, sid, key):
        """Check the selected record and verifier contract using the existing session."""
        session = self.sessions[sid]
        status = session['report']['checks'][key]['status']
        scope = _verifier_kind(session, key)
        labels = _labels(session['definitions'][key])
        require(all(view[field] == value for field, value in labels.items()))
        require(view['source'] == 'pipeline_record' and status == view['reported_result'] == view['result'])
        require(scope != 'unsupported' and view['judgment_scope'] == scope)
        require(view['evidence_status'] == ('receipt_verified' if scope else 'reported'))
        if scope == 'baseline_regression':
            total, failed = view['test_count'], view['failed_count']
            require(type(total) is int and total > 0 and type(failed) is int and 0 <= failed <= total)
        else:
            require(view['test_count'] is None and view['failed_count'] is None)
        if _requires_label_review(view):
            require(view['review_required'])

    def snapshot_inputs(self, sid, key):
        view = self.show(sid, key)
        if view['status'] != 'found' or view['result'] == 'unknown':
            raise SnapshotUnavailable.pipeline(view.get('reason'))
        session = self.session(sid)
        report = session['report']
        record = dict(basis_sha256=report['basis_sha256'], check=report['checks'][key])
        if key == VISUAL_CHECK_ID and 'visual_result_set' in report:
            record['visual_result_set'] = report['visual_result_set']
        return record, dict(revision=session['basis']['revision'], ids=sorted(session['definitions']))

    def find(self, sid, all_items=False):
        session = self.session(sid)
        if session['status'] != 'found':
            return dict(session, items=[], counts={}, omitted=0, redacted_count=0, oversized_count=0,
                        review_required_count=0, omitted_review_required=0)
        rows = []
        redacted = oversized = 0
        for key in session['definitions']:
            # Never construct a printable ref or inspect evidence for hidden IDs.
            if not ID.fullmatch(key):
                oversized += 1
                continue
            if sensitive(key):
                redacted += 1
                continue
            item = self.show(sid, key)
            rows.append({name: item[name] for name in (
                'ref', 'result', 'status', 'evidence_status', 'test_count', 'failed_count',
                'judgment_scope', 'review_required')})
        rows.sort(key=lambda row: (ORDER.index(row['result']), not row['review_required']))
        counts = Counter(r['result'] for r in rows)
        hidden = redacted + oversized
        if hidden:
            counts['unknown'] += hidden
        limit = len(rows) if all_items else 10
        return dict(status='incomplete' if counts['unknown'] else 'found', counts=dict(counts),
                    redacted_count=redacted, oversized_count=oversized,
                    review_required_count=hidden + sum(row['review_required'] for row in rows),
                    omitted_review_required=hidden + sum(row['review_required'] for row in rows[limit:]),
                    items=rows[:limit], omitted=hidden + max(0, len(rows)-limit))


def display(result):
    print('Pipeline 검증 기록', result['status'], '· 현재 코드와 환경 일치 여부 미확인')
    if 'items' in result:
        print('판정별 건수', result['counts'], '생략', result['omitted'], '· 실행 수 미표시 항목은 건수 미확인')
        print('검토 필요', result['review_required_count'], '그중 생략', result['omitted_review_required'])
        if result['oversized_count']:
            print('생략 항목 중 길이 초과 ID', result['oversized_count'], '건 · 판정 미확인')
        if result['redacted_count']:
            print('생략 항목 중 민감 ID', result['redacted_count'], '건 · 판정 미확인')
    for row in result.get('items', [result]):
        print(row['ref'], '과거 판정', row['result'], row['evidence_status'])
        if row.get('review_required'):
            print('원본 검토 필요')
        if 'target' in row:
            print('대상', row['target'], '방법', row['method'], '버전', row['target_version'])
            print('통과 조건', row['expected'], '다음 확인', row['next'])
            if row['truncated_fields']:
                print('축약된 항목', ', '.join(row['truncated_fields']), '· 승인 기준 원문 확인 필요')
        if row.get('judgment_scope') == 'stored_pixels':
            print('저장된 픽셀 기준 판정')
        if row.get('test_count') is not None:
            print('기준 대비 회귀 판정 · 전체', row['test_count'], '실패', row['failed_count'])
        elif 'items' not in result:
            print('실행 수 미확인')
    if result.get('reason'):
        print('확인 필요', result['reason'])
