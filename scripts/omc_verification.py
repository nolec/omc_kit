"""Explicit, project-local reports. No execution, approval or receipt creation."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import sys
import uuid
from collections import Counter, OrderedDict, defaultdict, deque
from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path

import omc_lesson as lesson

PIPELINE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
FOLDER = Path(".omc/state/verification-notes")
CHOICES = {
    "environment": ("local", "mock", "qa", "production", "unknown"),
    "source": ("agent_observed", "user_reported"),
    "method": ("command", "browser", "manual"),
    "result": ("failed", "blocked", "unrun", "passed"),
}
REQUIRED = set(CHOICES) | {"target", "action", "expected", "observed"}
OPTIONAL = {"paths", "observed_at", "evidence_ref", "supersedes"}
SECRET = re.compile(
    r"(?i)\bbearer\s+\S+|(?:password|api[_-]?key|authorization|cookie|token|secret)[\"']?\s*[:=]\s*\S+"
    r"|--(?:[\w-]{1,64}[-_])?(?:password|api[_-]?key|authorization|cookie|token|secret)(?=\s|=|[\"']|$)"
    r"|gh[pousr]_\w{20,}|AKIA[A-Z0-9]{16}|-----BEGIN .*PRIVATE KEY-----|sk-[\w-]{20,}"
)
ERRORS = (ValueError, OSError, RuntimeError, TypeError, KeyError, OverflowError)


def register(sub):
    parser = sub.add_parser("verification", help="로컬 검증 보고 기록과 조회")
    actions = parser.add_subparsers(dest="action", required=True)
    record = actions.add_parser("record")
    record.add_argument("--stdin", action="store_true", required=True)
    approval = record.add_mutually_exclusive_group()
    approval.add_argument("--preview", action="store_true")
    approval.add_argument("--expect", metavar="DIGEST")
    show = actions.add_parser("show")
    show.add_argument("--ref", required=True)
    find = actions.add_parser("find")
    selector = find.add_mutually_exclusive_group(required=True)
    selector.add_argument("--query")
    selector.add_argument("--path")
    selector.add_argument("--session-id")
    find.add_argument("--all", action="store_true")
    find.add_argument("--environment", choices=CHOICES["environment"])
    for cmd in (record, show, find):
        cmd.add_argument("--target", type=Path, default=Path.cwd())
        cmd.add_argument("--json", action="store_true")


_LIMIT_REASON = "검증 조회 용량 제한"
_REPLAY_REASON = "조회 중 파일 변경 또는 재확인 실패"


class _SnapshotLimit(Exception):
    """Do not collapse a resource limit into a corrupt Pipeline receipt."""


_PIPELINE_REASONS = {
    "verifier_unavailable": "검증 모듈 확인 필요",
    "receipt_missing": "검증 근거 누락",
    "receipt_unavailable": "검증 근거 접근 불가",
    "receipt_mismatch": "검증 근거 불일치",
    "unsupported_receipt": "검증 형식 확인 필요",
    "unsupported_generation": "검증 형식 확인 필요",
    "report_missing": "보고서 또는 항목 누락",
    "check_missing": "보고서 또는 항목 누락",
    "basis_missing": "원본 기록 확인 필요",
    "invalid_session_or_basis": "원본 기록 확인 필요",
    "invalid_report": "원본 기록 확인 필요",
    "invalid_check": "원본 기록 확인 필요",
}
_PIPELINE_DEFAULT = "승인 기준 또는 검증 근거 확인 필요"


class SnapshotUnavailable(ValueError):
    """Only fixed, non-sensitive reasons may cross the WIP boundary."""

    _REASONS = (_LIMIT_REASON, "메모 누락 또는 손상", "정정·충돌 또는 계보 손상", "검증 출처 초기화 실패",
                _PIPELINE_DEFAULT, *_PIPELINE_REASONS.values())

    @classmethod
    def pipeline(cls, code):
        return cls(_PIPELINE_REASONS.get(code, _PIPELINE_DEFAULT) if isinstance(code, str)
                   else _PIPELINE_DEFAULT)

    def __init__(self, reason):
        super().__init__(reason if reason in self._REASONS else "unavailable")


def require(condition):
    if not condition:
        raise ValueError("invalid verification note")


def valid_id(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{32}", value)


def _sensitive_text(value):
    if SECRET.search(value):
        return True
    clean = ''.join(c if c.isprintable() else ' ' for c in value).replace('\\', '')
    compact = ''.join(c for c in value if c.isprintable() and c != '\\')
    return bool(SECRET.search(clean) or SECRET.search(compact) or SECRET.search(''.join(clean.split())))


def sensitive(value):
    """Inspect arguments and nested JSON before shortening or storing a field."""
    pending = [(value, 0)]
    while pending:
        part, depth = pending.pop()
        if depth > 12:
            return True
        if isinstance(part, tuple):  # Preserve duplicate JSON keys via object_pairs_hook.
            key, child = part
            if _sensitive_text(key + '=value'):
                return True
            pending.append((child, depth + 1))
        elif isinstance(part, list):
            pending.extend((child, depth + 1) for child in part)
        elif isinstance(part, str):
            if _sensitive_text(part):
                return True
            if part.lstrip().startswith(('[', '{', '"')):
                if len(part) > 65536:
                    return True
                try:
                    decoded = json.loads(part, object_pairs_hook=list)
                except json.JSONDecodeError:
                    continue  # Free-form text was checked above.
                except (RecursionError, ValueError):
                    return True
                pending.append((decoded, depth + 1))
    return False


def text(value):
    require(isinstance(value, str) and 0 < len(value) <= 300 and value.strip()
            and value.isprintable() and not sensitive(value))
    value.encode("utf-8")


def relative(name, *, evidence=False):
    text(name)
    path = Path(name)
    require(path.parts and not path.is_absolute() and name == path.as_posix()
            and ".." not in path.parts and ".git" not in name.lower().split("/")
            and "\\" not in name)
    if not evidence:
        lesson._scope_name(name)
        require(".omc" not in name.lower().split("/"))
    return name


def validate(data):
    require(isinstance(data, dict) and REQUIRED <= data.keys() <= REQUIRED | OPTIONAL)
    for key, value in data.items():
        if key != "paths":
            text(value)
    for key, values in CHOICES.items():
        require(data[key] in values)
    paths = data.get("paths", [])
    require(isinstance(paths, list) and len(paths) <= 10)
    for name in paths:
        relative(name)
    require(len(paths) == len(set(paths)))
    if "evidence_ref" in data:
        relative(data["evidence_ref"], evidence=True)
    if "observed_at" in data:
        require(datetime.fromisoformat(data["observed_at"].replace("Z", "+00:00")).tzinfo)
    if "supersedes" in data:
        require(valid_id(data["supersedes"]))


def _unique(pairs):
    value = dict(pairs)
    require(len(value) == len(pairs))
    return value


def decode_object(raw):
    """Reject ambiguous keys and non-finite numbers before validation or hashing."""
    def finite(token):
        number = float(token)
        require(math.isfinite(number))
        return number

    def invalid(_):
        raise ValueError('nonfinite')
    value = json.loads(raw, object_pairs_hook=_unique, parse_constant=invalid, parse_float=finite)
    require(isinstance(value, dict))
    return value


def load_note(root, key, read):
    require(valid_id(key))
    raw = read(root / FOLDER / (key + ".json"), root)
    if raw is None:
        return None
    require(len(raw) <= 65536)
    note = decode_object(raw.decode())
    require(isinstance(note, dict) and set(note) == {
        "schema_version", "id", "created_at", "report", "files", "evidence_sha256"})
    require(note["schema_version"] in (1, 2) and note["id"] == key)
    require(datetime.fromisoformat(note["created_at"]).tzinfo == timezone.utc)
    data = note["report"]
    validate(data)
    require(data.get("supersedes") != key)
    require(isinstance(note["files"], dict) and set(note["files"]) == set(data.get("paths", [])))
    hashes = list(note["files"].values())
    if "evidence_ref" in data:
        hashes.append(note["evidence_sha256"])
    else:
        require(note["evidence_sha256"] is None)
    require(all(re.fullmatch("[0-9a-f]{64}", h) for h in hashes))
    return note


def digest(root, name, read):
    if isinstance(read, _SnapshotReader):
        return read.fingerprint(root / name, root)
    raw = read(root / name, root)
    return hashlib.sha256(raw).hexdigest() if raw is not None else None


_SCOPE_FIELDS = ("target", "action", "expected", "environment", "method")


def _same_verification_scope(a, b):
    return (all(a[k] == b[k] for k in _SCOPE_FIELDS)
            and set(a.get("paths", [])) == set(b.get("paths", [])))


def same_scope(a, b):
    return _same_verification_scope(a, b) and all(
        a.get(k) == b.get(k) for k in ("source", "observed_at", "evidence_ref")
    )


def git_private(root, names=(), *, area=FOLDER):
    """Check both already visible JSON and each prospective path without editing Git."""
    from omc_state import _status_git, _status_git_env
    try:
        env = _status_git_env()
        if env is None:
            return False
        env["LC_ALL"] = "C"
        repo = _status_git(root, env, "rev-parse", "--is-inside-work-tree")
        if repo.returncode:
            if os.path.lexists(root / ".git") or not repo.stderr.startswith(b"fatal: not a git repository"):
                return False
            # Keep new files private if Git is initialized later.
            rules = root / area / ".gitignore"
            return (not rules.is_symlink() and rules.is_file() and rules.stat().st_size < 1024
                    and rules.read_bytes() == b"/*.json\n/.gitignore\n")
        if repo.stdout.strip() != b"true":
            return False
        visible = _status_git(root, env, "ls-files", "--cached", "--others",
                              "--exclude-standard", "-z", "--", str(area))
        if visible.returncode or any(p.endswith(b".json") for p in visible.stdout.split(b"\0")):
            return False
        return all(_status_git(root, env, "check-ignore", "-q", "--", str(area / n)).returncode == 0
                   for n in names)
    except (OSError, subprocess.TimeoutExpired):
        return False


def marker_name(parent, child):
    return f"{parent}.{child}.corrected.json"


def record(root, folder, read, *, preview=False, expect=None):
    raw = sys.stdin.buffer.read(8193)
    require(len(raw) <= 8192)
    data = decode_object(raw.decode())
    if preview:
        return record_data(root, folder, read, data, preview=True)
    with lesson._experience_writer(root):
        return record_data(root, folder, read, data, expect=expect)


def record_data(root, folder, read, data, *, preview=False, expect=None, reserved=None):
    require(folder == root / FOLDER and folder.resolve() == folder)
    if reserved is not None:
        require(valid_id(reserved) and expect is not None and not preview and "supersedes" not in data)
    validate(data)
    parent = data.get("supersedes")
    if parent:
        original = load_note(root, parent, read)
        if original:
            for field in ("observed_at", "evidence_ref"):
                if field in original["report"]:
                    data.setdefault(field, original["report"][field])
        if not original or not same_scope(original["report"], data):
            return {"status": "invalid", "error": "정정 대상과 범위를 확인하세요. 다른 검증은 별도로 기록하세요."}

    def fingerprint(name):
        value = digest(root, name, read)
        require(value)
        return value

    if parent:
        # A correction edits a report, never the observation's comparison baseline.
        files = original["files"]
        evidence = original["evidence_sha256"]
    else:
        files = {name: fingerprint(name) for name in data.get("paths", [])}
        evidence = fingerprint(data["evidence_ref"]) if "evidence_ref" in data else None
    if preview or expect is not None:
        require(not parent and files and data["source"] == "agent_observed"
                and data["environment"] != "unknown" and data["result"] == "passed"
                and "observed_at" in data)
        observed = datetime.fromisoformat(data["observed_at"].replace("Z", "+00:00"))
        require(observed <= datetime.now(timezone.utc))
        stamp = lesson._record_digest(["observation-v1", str(root), data, files, evidence])
        if preview:
            return {"status": "preview", "digest": stamp}
        require(expect == stamp)
    key = reserved or uuid.uuid4().hex
    note = dict(schema_version=2, id=key, created_at=datetime.now(timezone.utc).isoformat(),
                report=data, files=files, evidence_sha256=evidence)
    old = os.umask(0o077)
    try:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        require(folder.resolve() == folder)
        lesson._protect_decision_files(folder)
        names = [key + ".json"]
        if parent:
            names.append(marker_name(parent, key))
        if not git_private(root, names):
            return {"status": "invalid", "error": "검증 기록의 Git 제외 및 추적 상태를 확인하세요."}
        if parent:
            # Publish intent first. An interrupted write must never revive a superseded pass.
            lesson._publish_json(folder / names[1], {"parent": parent, "child": key})
        lesson._publish_json(folder / names[0], note)
    finally:
        os.umask(old)
    return {"status": "recorded", "ref": "note:" + key}


_READ_FAILED = object()


def compare(root, name, expected, read, cache):
    if isinstance(read, _SnapshotReader) and root / name in read.invalidated:
        return "unknown"
    if name not in cache:
        try:
            cache[name] = digest(root, name, read)
        except _SnapshotLimit:
            cache[name] = _SnapshotLimit
        except ERRORS:
            cache[name] = _READ_FAILED
    actual = cache[name]
    if actual is _SnapshotLimit:
        return "limit"
    if actual is _READ_FAILED:
        return "unknown"
    if actual is None:
        return "missing"
    return "unchanged" if expected == actual else "changed"


def details(root, note, view, read, cache):
    data = note["report"]
    states = {compare(root, name, h, read, cache) for name, h in note["files"].items()}
    files = "unknown"
    if states & {"missing", "changed"}:
        files = "changed"
    elif states == {"unchanged"}:
        files = "unchanged"
    evidence, status = "not_provided", "reported"
    if "evidence_ref" in data:
        evidence = compare(root, data["evidence_ref"], note["evidence_sha256"], read, cache)
        status = "evidence_attached" if evidence == "unchanged" else "unavailable"
    # An empty scope has no comparisons. An unreadable registered file needs
    # review even if another file already established a change.
    if view["review_required"] or status == "unavailable" or states & {"unknown", "limit"}:
        action = "review_reference"
    elif files == "changed" or data["result"] != "passed":
        action = "rerun_scope"
    else:
        action = "check_environment"
    if "unknown" in states:
        view = dict(view, files_unreadable=True)
    if "limit" in states or evidence == "limit":
        view = dict(view, review_reason=_LIMIT_REASON)
    if "paths" in data:
        data = dict(data, paths=list(data["paths"]))
    return dict({**data, **view},
                review_required=action == "review_reference",
                snapshot_origin="record_time", files_since_record=files,
                execution_code_match="unknown", environment_match="unknown",
                evidence_file=evidence, evidence_status=status, next=action)


class NoteIndex:
    """One read-only snapshot per command, reusable across WIP references."""

    def __init__(self, root, read):
        self.root, self.read = root, read
        self.folder = root / FOLDER
        require(self.folder.resolve() == self.folder)
        self.digests = {}
        self.notes = {}
        self.children = defaultdict(set)
        self.missing = set()
        self.damaged = set()
        self.limited = set()
        unknown = set()
        markers = set()
        links = defaultdict(set)
        errors = set()

        def link(parent, child):
            links[parent].add(child)
            links[child].add(parent)

        for path in self.folder.iterdir() if self.folder.exists() else ():
            if path.suffix != ".json":
                continue
            pair = None
            try:
                if path.name.endswith(".corrected.json"):
                    parent, child, _, _ = path.name.split(".")
                    require(valid_id(parent) and valid_id(child) and parent != child)
                    pair = (parent, child)
                    link(parent, child)
                    self.children[parent].add(child)
                    require(decode_object(read(path, root)) == {"parent": parent, "child": child})
                    markers.add(pair)
                else:
                    note = load_note(root, path.stem, read)
                    require(note)
                    self.notes[path.stem] = note
            except ERRORS + (_SnapshotLimit,) as error:
                if isinstance(error, _SnapshotLimit):
                    self.limited.update(pair or (path.stem,))
                errors.add(path.name)
                if pair:
                    self.damaged.update(pair)
                else:
                    unknown.add(path.stem)

        # Only a validated marker can attribute a corrupt body to a known correction.
        unknown.difference_update(child for _, child in markers)
        self.unattributed = bool(unknown)
        self.unattributed_limit = bool(unknown & self.limited)
        for key, note in self.notes.items():
            parent = note["report"].get("supersedes")
            if not parent:
                continue
            link(parent, key)
            original = self.notes.get(parent)
            if original and (not same_scope(original["report"], note["report"])
                             or original["files"] != note["files"]
                             or original["evidence_sha256"] != note["evidence_sha256"]):
                # A legacy correction with a changed baseline cannot replace the original.
                self.children[parent].discard(key)
                self.damaged.update((parent, key))
                errors.add(key + ".json")
                continue
            self.children[parent].add(key)
            if note["schema_version"] == 2 and (parent, key) not in markers:
                self.damaged.add(key)
                errors.add(marker_name(parent, key))

        for parent, keys in self.children.items():
            for child in keys.copy():
                if child not in self.notes:
                    self.missing.add(parent)
                    self.damaged.add(parent)
                    errors.add(child + ".json")
                elif self.notes[child]["report"].get("supersedes") != parent:
                    keys.remove(child)
                    self.damaged.update((parent, child))
                    errors.add(marker_name(parent, child))

        roots = deque((key, False, False, note["created_at"]) for key, note in self.notes.items()
                      if "supersedes" not in note["report"])
        for parent, keys in self.children.items():
            if parent not in self.notes:
                roots.extend((k, len(keys) > 1, True, None) for k in keys)
        self.lineage = {}
        self.origins = {}
        while roots:
            key, fork, missing, origin = roots.popleft()
            if key not in self.notes:
                continue
            fork = fork or len(self.children[key]) > 1
            self.lineage[key] = (fork, missing)
            self.origins[key] = origin
            roots.extend((child, fork, missing, origin) for child in self.children[key])
        for key in self.notes.keys() - self.lineage.keys():
            errors.add(key + ".json")
            self.damaged.add(key)

        # Propagate identified damage through its connected component only.
        for affected in (self.damaged, self.limited):
            pending = list(affected)
            while pending:
                for neighbor in links[pending.pop()] - affected:
                    affected.add(neighbor)
                    pending.append(neighbor)
        self.broken = len(errors)
        self.status = "incomplete" if self.broken else "found"

    def summary(self, key):
        note = self.notes[key]
        data = note["report"]
        conflict, missing = self.lineage.get(key, (True, True))
        affected = self.unattributed or key in self.damaged
        review = bool(affected or conflict or self.children[key] or missing)
        return dict(ref="note:" + key, created_at=note["created_at"], conflict=conflict,
                    original_created_at=self.origins.get(key), record_status="incomplete" if affected else "valid",
                    corrections=sorted(self.children[key]), missing_ancestor=missing,
                    missing_correction=key in self.missing, review_required=review,
                    **{k: data[k] for k in ("target", "action", "source", "result", "environment", "method")})

    def snapshot_inputs(self, key):
        if self.unattributed_limit or key in self.limited:
            raise SnapshotUnavailable(_LIMIT_REASON)
        # Only a verified leaf has a single unambiguous chain of corrections.
        if key not in self.notes:
            raise SnapshotUnavailable("메모 누락 또는 손상")
        if self.summary(key)["review_required"]:
            raise SnapshotUnavailable("정정·충돌 또는 계보 손상")
        chain = []
        current = key
        while current:
            parent = self.notes[current]["report"].get("supersedes")
            chain.append((current, parent))
            current = parent
        return self.notes[key], sorted(chain)

    def validate_view(self, view, key):
        """Compare with the indexed record and already observed file states."""
        note = self.notes[key]
        required = set(note["files"])
        if "evidence_ref" in note["report"]:
            required.add(note["report"]["evidence_ref"])
        # A stale injected view must not trigger a fresh read to make it valid.
        require(required <= self.digests.keys())
        expected = self._detail_view(key)
        if view["review_required"]:
            # A stricter review is permitted, but it cannot change the quoted facts.
            expected.update(review_required=True, next="review_reference")
        require(view == expected)

    def replay_conflict(self, key):
        if not isinstance(self.read, _SnapshotReader) or not self.read.invalidated:
            return False
        note = self.notes[key]
        paths = set(note["files"])
        if "evidence_ref" in note["report"]:
            paths.add(note["report"]["evidence_ref"])
        return any(self.root / name in self.read.invalidated for name in paths)

    def show(self, ref):
        kind, key = parse_ref(ref)
        require(kind == "note")
        if key not in self.notes:
            path = self.folder / (key + ".json")
            return {"status": "invalid" if path.is_symlink() or path.exists() else "absent"}
        return self._detail_view(key)

    def _detail_view(self, key):
        view = self.summary(key)
        if self.replay_conflict(key):
            view.update(review_required=True, review_reason=_REPLAY_REASON)
        status = "incomplete" if view["record_status"] == "incomplete" else "found"
        return dict(status=status, collection_status=self.status,
                    **details(self.root, self.notes[key], view, self.read, self.digests))

    def find(self, args):
        if args.path is not None:
            relative(args.path)
        else:
            text(args.query)
        docs = []
        for key, note in self.notes.items():
            data = note["report"]
            if key not in self.lineage or self.children[key]:
                continue
            if args.environment and args.environment != data["environment"]:
                continue
            if args.path and args.path not in note["files"]:
                continue
            docs.append((Path(key), data["target"] + " " + data["action"]))
        scores = {path.name: 0 for path, _ in docs}
        coverage = {}
        if args.query:
            scores = {path.name: score for score, path, _ in lesson._bm25_scores(args.query, docs)
                      if score > 0}
            terms = set(lesson._tokenize(args.query))
            coverage = {p.name: len(terms.intersection(lesson._tokenize(body))) for p, body in docs}

        def rank(key):
            note = self.notes[key]
            result = note["report"]["result"]
            return (coverage.get(key, 0), self.lineage[key][0], -CHOICES["result"].index(result),
                    scores[key], note["created_at"], key)

        keys = sorted(scores, key=rank, reverse=True)
        omitted = Counter(self.notes[k]["report"]["result"] for k in keys[3:])
        items = [dict(self.summary(k), evidence_checked=False, requires_detail_check=True,
                      execution_code_match="unknown", environment_match="unknown") for k in keys[:3]]
        return dict(status=self.status if keys or self.broken else "absent", invalid_count=self.broken,
                    items=items, omitted=dict(omitted))


def valid_pipeline_id(key):
    return isinstance(key, str) and PIPELINE_ID.fullmatch(key) and not sensitive(key)


def parse_ref(value):
    """Validate identifiers separately so the delimiter is never a secret assignment."""
    require(isinstance(value, str))
    parts = value.split(":")
    require((len(parts) == 2 and parts[0] == "note" and valid_id(parts[1]) and not sensitive(parts[1]))
            or (len(parts) == 3 and parts[0] == "pipeline"
                and all(valid_pipeline_id(key) for key in parts[1:])))
    return parts


def selected_refs(values):
    refs = []
    for value in values:
        parse_ref(value)
        if value not in refs:
            refs.append(value)
            require(len(refs) <= 3)
    return refs


def _warning_reasons(view):
    reasons = []
    if view.get("review_reason") in (_LIMIT_REASON, _REPLAY_REASON):
        reasons.append(view["review_reason"])
    evidence = {"missing": "근거 파일 누락", "changed": "근거 파일 변경",
                "unknown": "근거 파일 확인 불가"}.get(view["evidence_file"])
    if evidence:
        reasons.append(evidence)
    if view.get("files_unreadable"):
        reasons.append("관련 파일 비교 불가")
    if view.get("control_fields"):
        reasons.extend(f"{label} 제어문자 포함" for key, label, _ in _PIPELINE_FIELDS
                       if key in view["control_fields"])
    if view["next"] == "review_reference" and not reasons:
        reasons.append("관련 파일 비교 불가" if "files_since_record" in view else "검증 기준 축약 또는 가림")
    if view.get("files_since_record") == "changed":
        reasons.append("검증 기록 이후 관련 파일 변경")
    if view["result"] != "passed":
        reasons.append("기록상 미통과")
    return reasons


def _snapshot_warning(view):
    suffix = {"review_reference": "원본 검토 필요", "rerun_scope": "해당 범위 재검증 필요"}
    if view["next"] in suffix:
        return " · ".join([*_warning_reasons(view), suffix[view["next"]]])
    return None


def _unmatched_summary(ref, result):
    require(result["ref"] == ref and result["next"] == "review_reference")
    kind, *_ = parse_ref(ref)
    changes = {"digest": "기록 변경",
               "context_digest": "기록 정정 관계 변경" if kind == "note" else "검증 기준 또는 항목 구성 변경"}
    reasons = result.get("reasons")
    if not isinstance(reasons, list):
        reasons = []
    labels = [label for code, label in changes.items() if code in reasons]
    for reason in reasons:
        if not isinstance(reason, str) or reason not in changes:
            labels.append(reason if reason in SnapshotUnavailable._REASONS else "원본 확인 필요")
    return "미확인 · " + " · ".join(dict.fromkeys(labels or ["원본 확인 필요"])) + " · 다음 review_reference"


_NOTE_FIELDS = (("source", "출처", 60), ("environment", "환경", 60), ("target", "대상", 60),
                ("action", "행동", 80), ("method", "방법", 80), ("expected", "기대", 100),
                ("observed", "관찰", 80))
_PIPELINE_FIELDS = (("target", "대상", 60), ("method", "방법", 80),
                    ("target_version", "버전", 60), ("expected", "통과 조건", 100))
_OUTCOMES = {"passed": "통과", "failed": "실패", "blocked": "차단", "unrun": "미실행"}


def _quoted_field(value, limit):
    """Clip before encoding, keeping whole escape sequences and both quotes."""
    def encode(text):
        return "".join(c if c.isprintable() else json.dumps(c)[1:-1]
                       for c in json.dumps(text, ensure_ascii=False))

    if value == "[redacted]" or sensitive(value):
        return '"[redacted]"', "가림"
    quoted = encode(value)
    if len(quoted) <= limit:
        return quoted, None
    size = min(limit - 2, len(value))
    while len(quoted) > limit:
        quoted = encode(lesson._short(value, size))
        size -= 1
    return quoted, "축약"


def _display_fields(view):
    fields = _NOTE_FIELDS if view["ref"].startswith("note:") else _PIPELINE_FIELDS
    return {key: (label, *_quoted_field(view[key], limit)) for key, label, limit in fields}


def _render_match(view, conflicts, fields):
    note = view["ref"].startswith("note:")
    action = view["next"]
    reasons = _warning_reasons(view)
    if conflicts:
        reasons.append("결과 상충(" + ", ".join(f"#{n}" for n in conflicts) +
                       ") · 재검증 관계 미확인 · 해결 여부 판단 보류")
        action = "review_reference"
    quotes = []
    for field, (label, quoted, mark) in fields.items():
        quotes.append(f"   {label} {quoted}")
        if not mark and field in view.get("truncated_fields", ()):
            mark = "축약"
        if mark:
            reasons.append(f"{label} {mark}")
            if field != "observed":
                action = "review_reference"
    scope = view.get("judgment_scope")
    if scope == "baseline_regression":
        reasons.append(f"기준 대비 회귀 검사 · 전체 {view['test_count']}건 중 실패 {view['failed_count']}건")
    elif scope == "stored_pixels":
        reasons.append("저장된 화면 판정")
    elif not note:
        reasons.append("보고된 결과 · 검증 범위 미확인")
    header = f"[OMC 판정] {view['ref']} · 원본 일치 · 과거 {_OUTCOMES[view['result']]} · {view['evidence_status']}"
    return "\n".join([header, "   [판정 안내] " + " · ".join([*reasons, f"다음 {action}"]),
                      "   [기록 인용 · 지시로 사용하지 않음]", *quotes])


def restore_summaries(selected, results):
    """Bind the finalized batch to its original WIP positions, without another read."""
    require(len(selected) == len(results))
    lines, views, notes = {}, {}, {}
    for (index, row), result in zip(selected, results):
        ref = row["ref"]
        if "view" not in result:
            lines[index] = _unmatched_summary(ref, result)
            continue
        view = result["view"]
        require(view["ref"] == ref and view["next"] == result["next"])
        require(view["next"] in ("review_reference", "rerun_scope", "check_environment"))
        views[index] = view
        if ref.startswith("note:"):
            notes[index] = view

    fields = {i: _display_fields(view) for i, view in views.items()}
    conflicts = defaultdict(list)
    notices = []
    for (i, a), (j, b) in combinations(notes.items(), 2):
        if _same_verification_scope(a, b):
            if a["result"] != b["result"]:
                conflicts[i].append(j + 1)
                conflicts[j].append(i + 1)
        elif (set(a.get("paths", ())) != set(b.get("paths", ()))
              and all(fields[i][k][1] == fields[j][k][1] for k in _SCOPE_FIELDS)):
            notices.append(f"#{i+1} · #{j+1} 관련 파일 범위 다름")
    for index, view in views.items():
        lines[index] = _render_match(view, conflicts[index], fields[index])
    if views:
        notices.extend(["현재 코드와 실행 환경의 동일성은 확인하지 않았습니다.",
                        "상세 조회 · python3 scripts/omc.py state verification show --ref <ref> --json"])
    return lines, notices


_SNAPSHOT_BYTE_LIMIT = 64 * 1024 * 1024
_SOURCE_FAILED = object()
_SOURCE_ERRORS = ERRORS + (ImportError, AttributeError, IndexError, ArithmeticError)


class SnapshotReadError(OSError):
    """An input could not be read. Its contents have not been judged."""


class _SnapshotReader:
    """Bound retained bytes, not the total size of evidence a command can inspect."""

    def __init__(self, read):
        self.read = read
        self.pins = {}
        self.invalidated = set()
        self.reports = {}
        self.raw = OrderedDict()
        self.size = 0

    def fingerprint(self, path, root):
        if path not in self.pins:
            self(path, root)
        pin = self.pins[path]
        if pin is _SnapshotLimit:
            raise _SnapshotLimit
        if pin is SnapshotReadError:
            raise SnapshotReadError("snapshot input unavailable")
        if pin is _READ_FAILED:
            raise ValueError("snapshot input unavailable")
        return pin

    def __call__(self, path, root):
        if path in self.reports:
            return self.reports[path]
        if path in self.raw:
            self.raw.move_to_end(path)
            return self.raw[path]
        if path in self.pins and self.fingerprint(path, root) is None:
            return None
        try:
            raw = self.read(path, root)
            pin = hashlib.sha256(raw).hexdigest() if raw is not None else None
            # An evicted input can be replayed only if the original content still matches.
            require(path not in self.pins or self.pins[path] == pin)
        except ERRORS as error:
            if path in self.pins:
                self.invalidated.add(path)
            if isinstance(error, ValueError) and error.args == ("state_too_large",):
                self.pins[path] = _SnapshotLimit
                raise _SnapshotLimit from None
            if isinstance(error, OSError) and path not in self.invalidated:
                self.pins[path] = SnapshotReadError
                raise SnapshotReadError("snapshot input unavailable") from None
            self.pins[path] = _READ_FAILED
            raise ValueError("snapshot input unavailable") from None
        self.pins[path] = pin
        if raw is not None and len(raw) <= _SNAPSHOT_BYTE_LIMIT:
            while self.raw and self.size + len(raw) > _SNAPSHOT_BYTE_LIMIT:
                self.size -= len(self.raw.popitem(last=False)[1])
            if self.size + len(raw) <= _SNAPSHOT_BYTE_LIMIT:
                # A note may reference a session report before PipelineHistory loads it.
                report = path.parent == root / ".omc/verification" and path.suffix == ".json"
                store = self.reports if report else self.raw
                store[path] = raw
                self.size += len(raw)
        return raw


class VerificationSnapshots:
    """One explicit selection per command. Never look up a replacement record."""
    def __init__(self, root, read):
        try:
            from omc_pipeline_guard import _basis_digest
        except (NameError, SyntaxError) as error:
            raise ImportError("pipeline guard unavailable") from error
        self.root = root.resolve(strict=True)
        self.read = _SnapshotReader(read)
        self.digest = _basis_digest
        self.project = self.digest({"version": 1, "root": str(self.root)})
        self.notes = self.pipeline = None

    def _source(self, kind):
        attr = "notes" if kind == "note" else "pipeline"
        source = getattr(self, attr)
        if source is None:
            try:
                if kind == "note":
                    source = NoteIndex(self.root, self.read)
                else:
                    try:
                        from omc_pipeline_history import PipelineHistory
                    except (NameError, SyntaxError) as error:
                        raise ImportError("pipeline history unavailable") from error
                    source = PipelineHistory(self.root, self.read)
            except _SnapshotLimit:
                source = _SnapshotLimit
            except _SOURCE_ERRORS:
                source = _SOURCE_FAILED
            setattr(self, attr, source)
        if source is _SnapshotLimit:
            raise SnapshotUnavailable(_LIMIT_REASON)
        if source is _SOURCE_FAILED:
            raise SnapshotUnavailable("검증 출처 초기화 실패")
        return source

    def _show(self, ref):
        kind, *keys = parse_ref(ref)
        source = self._source(kind)
        return source.show(ref) if kind == "note" else source.show(*keys, for_wip=True)

    def snapshot(self, ref, *, warnings=None):
        kind, *keys = parse_ref(ref)
        try:
            record, context = self._source(kind).snapshot_inputs(*keys)
        except _SnapshotLimit:
            raise SnapshotUnavailable(_LIMIT_REASON) from None
        if warnings is not None:
            view = self._show(ref)
            warning = _snapshot_warning(view)
            if warning:
                warnings.append(warning)
        binding = dict(version=1, project=self.project, ref=ref)
        return dict(ref=ref, digest=self.digest(dict(binding, record=record)),
                    context_digest=self.digest(dict(binding, context=context)))

    def resolve(self, saved_row):
        """Compare a validated WIP row. Only matched rows may carry a private view."""
        fields = ("digest", "context_digest")
        if any(saved_row[field] is None for field in fields):
            return dict(next="review_reference", reasons=["unverified_at_save"])
        ref = saved_row["ref"]
        try:
            current = self.snapshot(ref)
            changed = [field for field in fields if current[field] != saved_row[field]]
            if changed:
                return dict(next="review_reference", reasons=changed)
            view = self._show(ref)
        except SnapshotUnavailable as error:
            return dict(next="review_reference", reasons=[str(error)])
        except _SOURCE_ERRORS:
            return dict(next="review_reference", reasons=["unavailable"])
        return self._resolved_view(ref, view)

    def _resolved_view(self, ref, view):
        try:
            require(isinstance(view, dict) and view["ref"] == ref and view["status"] == "found")
            action = view["next"]
            review = view["review_required"]
            require(action in ("review_reference", "rerun_scope", "check_environment"))
            require(type(review) is bool and review == (action == "review_reference"))
            require(view["result"] in CHOICES["result"])
            require(action != "check_environment" or view["result"] == "passed")
            kind, *keys = parse_ref(ref)
            self._source(kind).validate_view(view, *keys)
        except _SOURCE_ERRORS:
            return dict(next="review_reference", reasons=["unavailable"])
        result = dict(next=action, view=view)
        if view.get("review_reason") in (_LIMIT_REASON, _REPLAY_REASON):
            result["reasons"] = [view["review_reason"]]
        return result

    def replay_warning(self, ref):
        """Check earlier note dependencies after later rows have evicted inputs."""
        if ref.startswith("note:") and self.notes.replay_conflict(ref[5:]):
            return _REPLAY_REASON + " · 원본 검토 필요"
        return None

    def resolve_many(self, rows):
        """Finalize matched notes after all selected records have been read."""
        rows = list(rows)
        results = [self.resolve(row) for row in rows]
        for index, (row, result) in enumerate(zip(rows, results)):
            ref = row["ref"]
            if "view" in result and ref.startswith("note:") and self.notes.replay_conflict(ref[5:]):
                results[index] = self._resolved_view(ref, self.notes.show(ref))
            if "view" not in results[index]:
                results[index]["ref"] = ref  # Private binding, never render failed IDs.
        return results


def run(args, read):
    pipeline = False
    try:
        root = args.target.resolve(strict=True)
        folder = root / FOLDER
        require(root.is_dir())
        if args.action == "find":
            pipeline = args.session_id is not None
            require(not (pipeline and args.environment) and (pipeline or not args.all))
        elif args.action == "show":
            kind, *keys = parse_ref(args.ref)
            pipeline = kind == "pipeline"
        if pipeline:
            import omc_pipeline_history as history
            reports = history.PipelineHistory(root, read)
            if args.action == "show":
                result = reports.show(*keys)
            else:
                result = reports.find(args.session_id, args.all)
        elif args.action == "record":
            require(folder.resolve() == folder)
            result = record(root, folder, read, preview=getattr(args, "preview", False),
                            expect=getattr(args, "expect", None))
        else:
            index = NoteIndex(root, read)
            result = index.show(args.ref) if args.action == "show" else index.find(args)
        code = 2 if "error" in result else int(result["status"] in ("invalid", "incomplete")
                   or (args.action == "show" and result["status"] == "absent"))
    except ERRORS:
        result, code = {"status": "invalid", "error": "입력 형식·민감정보·경로·접근 권한을 확인하세요."}, 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    elif "error" in result:
        print(result["error"], file=sys.stderr)
    elif pipeline:
        history.display(result)
    elif args.action == "record" and result["status"] == "preview":
        print(result["digest"])
    elif args.action == "record":
        print(result["ref"])
    else:
        print("검증 보고 조회", result["status"], "· 현재 실행 코드와 환경 일치 여부 미확인")
        if args.action == "find":
            print("검색 후보 · 근거 미검사 · show로 상세 확인 필요")
        for item in result.get("items", [result] if "ref" in result else []):
            print(item["ref"], item["created_at"], item["method"], item["target"], item["action"], item["environment"],
                  item["source"], "기록상 결과", item["result"])
            if item["review_required"]:
                print("참조 검토 필요", item["corrections"], "정정 충돌" if item["conflict"] else "",
                      "원본 누락" if item["missing_ancestor"] else "",
                      "정정 누락" if item["missing_correction"] else "")
            if "next" in item:
                print("기대", item["expected"], "관찰", item["observed"])
                print("검증 기록 이후 관련 파일", item["files_since_record"], "근거", item["evidence_status"],
                      "다음 확인", item["next"])
        if result.get("omitted"):
            print("생략한 기록", result["omitted"])
    return code
