"""
omc_context_save.py — WIP 작업 컨텍스트 구조화 저장/복원

사용법:
  python3 scripts/omc_context_save.py save [--decisions "..."] [--remaining "..."] [--failed "..."] [--verification-ref REF]
  python3 scripts/omc_context_save.py restore [--previous]
  python3 scripts/omc_context_save.py status
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


def _project_root() -> Path:
    env_root = os.environ.get("OMC_PROJECT_ROOT")
    if env_root:
        return Path(env_root)
    return Path(__file__).parent.parent


def _wip_path(root: Path | None = None) -> Path:
    env_path = os.environ.get("OMC_WIP_PATH")
    if env_path:
        return Path(env_path)
    r = root or _project_root()
    return r / ".omc" / "wip" / "latest.json"


def _git_context(root: Path) -> dict:
    def _run(args: list[str]) -> str:
        try:
            result = subprocess.run(
                args, capture_output=True, text=True, cwd=str(root), timeout=5
            )
            return result.stdout.strip()
        except Exception:
            return ""

    return {
        "branch": _run(["git", "rev-parse", "--abbrev-ref", "HEAD"]),
        "commit": _run(["git", "rev-parse", "--short", "HEAD"]),
        "subject": _run(["git", "log", "-1", "--format=%s"]),
    }


def _restore_history(
    root: Path, saved_commit: object, *, ignore_command_config: bool = False
) -> tuple[str, str]:
    """Return current HEAD and its relationship to the saved object ID."""
    git_env = {**os.environ, "GIT_NO_LAZY_FETCH": "1"}
    if ignore_command_config:
        # Session hooks can inherit Git -c settings from the host launcher.
        for name in tuple(git_env):
            if name in ("GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS") or name.startswith(
                ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")
            ):
                del git_env[name]

    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "--no-replace-objects", "--no-optional-locks", *args],
            cwd=root, capture_output=True, text=True, timeout=5,
            env=git_env,
        )

    unknown = "확인 불가"
    head = ""
    try:
        if any(name in git_env for name in (
            "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_GRAFT_FILE",
            "GIT_SHALLOW_FILE", "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS",
        )):
            return head, unknown
        current = git("rev-parse", "--verify", "HEAD^{commit}")
        if current.returncode != 0:
            return head, unknown
        head = current.stdout.strip()
        if not isinstance(saved_commit, str) or not re.fullmatch(r"[a-f0-9]{4,64}", saved_commit):
            return head, unknown
        # Resolve old abbreviated IDs as objects, independently of similarly named refs.
        matches = git("rev-parse", "--disambiguate=" + saved_commit)
        objects = matches.stdout.splitlines()
        if matches.returncode != 0 or len(objects) != 1:
            return head, unknown
        saved = objects[0]
        kind = git("cat-file", "-t", saved)
        if kind.returncode != 0 or kind.stdout.strip() != "commit":
            return head, unknown
        if saved == head:
            return head, "같은 지점"
        grafts = git("rev-parse", "--git-path", "info/grafts")
        if grafts.returncode != 0 or os.path.lexists(root / grafts.stdout.removesuffix("\n")):
            return head, unknown
        ancestry = git("merge-base", "--is-ancestor", saved, head)
        if ancestry.returncode == 0:
            return head, "현재 이력이 앞섬"
        if ancestry.returncode == 1:
            shallow = git("rev-parse", "--is-shallow-repository")
            if shallow.returncode == 0 and shallow.stdout.strip() == "false":
                return head, "현재 이력에 없음"
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return head, unknown



def _previous_path(wip: Path) -> Path:
    return wip.with_name(f"{wip.stem}.previous{wip.suffix}")


def _read_wip(path: Path, *, restoring: bool = False) -> tuple[bytes, dict] | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise OSError(f"regular WIP file expected: {path}")
        raw = file.read()
    try:
        data = _decode_wip(raw, restoring=restoring)
    except ValueError as error:
        raise ValueError(f"{path}") from error
    return raw, data


def _valid_ids(ids: object) -> bool:
    return isinstance(ids, list) and all(
        isinstance(key, str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", key)
        for key in ids
    )


def _decode_wip(raw: bytes, *, restoring: bool = False) -> dict:
    try:
        data = json.loads(raw.decode("utf-8"))
    except RecursionError as error:
        raise ValueError("WIP nesting too deep") from error
    fields = ("saved_at", "branch", "commit", "commit_subject",
              "decisions", "remaining", "failed_approaches")
    if (not isinstance(data, dict)
            or any(not isinstance(data.get(key, ""), str) for key in fields)
            or (not restoring and not _valid_ids(data.get("decision_ids", [])))
            or not data.get("saved_at", "").strip()):
        raise ValueError("invalid WIP fields")
    return data


def _stage_wip(path: Path, raw: bytes) -> None:
    with path.open("xb") as file:
        os.fchmod(file.fileno(), 0o600)
        file.write(raw)
        file.flush()
        os.fsync(file.fileno())


def _save_wip(wip: Path, raw: bytes) -> None:
    wip.parent.mkdir(parents=True, exist_ok=True)
    directory = os.open(wip.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        current = _read_wip(wip)
        previous = _previous_path(wip)
        earlier = _read_wip(previous) if current is not None else None
        staging = wip.parent / ".omc-save"
        staging.mkdir(mode=0o700, exist_ok=True)
        if staging.is_symlink():
            raise OSError(f"symlink staging directory: {staging}")
        with tempfile.TemporaryDirectory(dir=staging) as directory_name:
            staged = Path(directory_name)
            newest = staged / "new.json"
            _stage_wip(newest, raw)
            if current is not None:
                _stage_wip(staged / "current.json", current[0])
                if earlier is not None:
                    _stage_wip(staged / "earlier.json", earlier[0])
                os.replace(staged / "current.json", previous)
            try:
                os.replace(newest, wip)
            except OSError:
                # Until the latest file is published, retain the original versions.
                if current is not None:
                    if earlier is None:
                        previous.unlink()
                    else:
                        os.replace(staged / "earlier.json", previous)
                raise
    finally:
        os.close(directory)


def _print_previous_hint(wip: Path) -> None:
    previous = _previous_path(wip)
    try:
        if _read_wip(previous) is not None:
            print(f"  이전 메모 보기 → python3 scripts/omc_context_save.py restore --previous ({previous})")
    except (OSError, ValueError):
        pass


@contextmanager
def _optional_import():
    """Translate initialization failures only. Keep application errors visible."""
    try:
        yield
    except (NameError, SyntaxError) as error:
        raise ImportError("optional WIP module unavailable") from error


def _verification_payload(root, wip, refs):
    from omc_verification import ERRORS, SnapshotUnavailable, VerificationSnapshots
    unavailable = ERRORS + (ImportError, AttributeError, IndexError, ArithmeticError)
    snapshots = None
    try:
        with _optional_import():
            from omc_state import _status_read_bytes
        snapshots = VerificationSnapshots(root, _status_read_bytes)
    except unavailable:
        pass

    private = False
    if snapshots is not None:
        try:
            from omc_state import _status_git_env, _status_git
            env = _status_git_env()
            paths = [str(p.absolute().relative_to(snapshots.root))
                     for p in (wip, _previous_path(wip))]
            private = env is not None and all(
                _status_git(snapshots.root, env, "check-ignore", "-q", "--", name).returncode == 0
                for name in paths)
        except unavailable + (subprocess.TimeoutExpired,):
            pass
    if not private:
        print("[WIP] Git에 검증 참조 ID가 노출될 수 있습니다. 최신·이전 메모의 추적 상태를 확인하세요.", file=sys.stderr)

    rows = []
    notices = []
    for ref in refs:
        reason = "프로젝트 또는 검증 모듈 확인 필요"
        if snapshots is not None:
            try:
                warnings = []
                rows.append(snapshots.snapshot(ref, warnings=warnings))
                notices.append(warnings)
                continue
            except SnapshotUnavailable as error:
                reason = str(error)
            except unavailable:
                reason = "원본 또는 검증 근거 확인 필요"
        rows.append(dict(ref=ref, digest=None, context_digest=None))
        notices.append([reason])

    # A later Pipeline read can invalidate an earlier note's cached evidence.
    for number, (row, warnings) in enumerate(zip(rows, notices), 1):
        if row["digest"] is None:
            print(f"[WIP] 검증 참조 {number} 미확인 · {warnings[0]}", file=sys.stderr)
            continue
        replay = snapshots.replay_warning(row["ref"])
        for warning in ([replay] if replay else warnings):
            print(f"[WIP] 검증 참조 {number} · {warning}", file=sys.stderr)
    return dict(verification_version=1, verification_refs=rows,
                verification_project_digest=snapshots.project if snapshots else None)


def cmd_save(
    root: Path,
    decisions: str = "",
    remaining: str = "",
    failed_approaches: str = "",
    decision_ids: list[str] | None = None,
    verification_refs: list[str] | None = None,
    proposed_key: str | None = None,
    work_id: str | None = None,
) -> int:
    wip = _wip_path(root)

    if verification_refs:
        try:
            with _optional_import():
                from omc_verification import selected_refs
            verification_refs = selected_refs(verification_refs)
        except (ImportError, TypeError, ValueError):
            print("[WIP] 검증 참조 형식과 개수(중복 제외 최대 3개)를 확인하세요.", file=sys.stderr)
            return 1

    git = _git_context(root)
    payload = {
        "saved_at": datetime.now(timezone.utc).isoformat(),
        "branch": git.get("branch", ""),
        "commit": git.get("commit", ""),
        "commit_subject": git.get("subject", ""),
        "decisions": decisions,
        "remaining": remaining,
        "failed_approaches": failed_approaches,
    }
    if work_id is not None:
        if not proposed_key or not _valid_ids([work_id]):
            return 1
        payload["proposed_work_id"] = work_id
    if proposed_key is not None:
        if not re.fullmatch("[0-9a-f]{64}", proposed_key):
            return 1
        payload["proposed_key"] = proposed_key
    if decision_ids:
        if not _valid_ids(decision_ids):
            print("[WIP] 결정 ID 형식 확인 필요", file=sys.stderr)
            return 1
        payload["decision_ids"] = list(dict.fromkeys(decision_ids))
        digests = {}
        retractions = {}
        for key in payload["decision_ids"]:
            try:
                with _optional_import():
                    from omc_lesson import decision_snapshot, decision_reference_safe
                if not decision_reference_safe(key):
                    print("[WIP] 민감한 결정 ID를 저장할 수 없습니다.", file=sys.stderr)
                    return 1
                digests[key], retractions[key] = decision_snapshot(root.resolve(), key)
            except (ImportError, OSError, ValueError, RuntimeError, TypeError):
                digests[key] = None
        payload["decision_digests"] = digests
        payload["decision_retractions"] = retractions
    if verification_refs:
        payload.update(_verification_payload(root, wip, verification_refs))
    try:
        _save_wip(wip, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))
    except ValueError as error:
        print(f"[WIP] 저장 실패. 기존 메모가 손상됐습니다. {error}", file=sys.stderr)
        _print_previous_hint(wip)
        return 1
    except OSError as error:
        print(f"[WIP] 저장 실패. {error}", file=sys.stderr)
        return 1
    print(f"[WIP] 저장 완료 → {wip}")
    for label, value in (("결정 사항", decisions), ("남은 작업", remaining),
                         ("실패한 접근", failed_approaches)):
        if value:
            preview = value[:80]
            print(f"  {label}: {_quote_wip_text(preview) if verification_refs else preview}")
    return 0


_VERIFICATION_FIELDS = {"verification_version", "verification_project_digest", "verification_refs"}


class _WipObject(dict):
    """Retain duplicate keys locally without changing legacy WIP decoding."""

    def __init__(self, pairs):
        super().__init__()
        self.duplicates = set()
        for key, value in pairs:
            if key in self:
                self.duplicates.add(key)
            self[key] = value


def _valid_digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def _verification_rows(rows):
    with _optional_import():
        from omc_verification import parse_ref

    seen = set()
    for row in rows:
        try:
            if (not isinstance(row, _WipObject) or row.duplicates
                    or row.keys() != {"ref", "digest", "context_digest"}):
                raise ValueError
            ref = row["ref"]
            parse_ref(ref)
            missing = row["digest"] is None and row["context_digest"] is None
            if not missing and not (_valid_digest(row["digest"]) and _valid_digest(row["context_digest"])):
                raise ValueError
        except ValueError:
            yield None, "참조 형식 오류"
            continue
        if ref in seen:
            yield None, "중복 참조"
            continue
        seen.add(ref)
        if missing:
            yield None, "저장 당시 확인 불가"
        else:
            yield row, None


def _quote_wip_text(value: str) -> str:
    # Split before escaping so every physical line stays inside the quotation.
    def escape(char):
        if char.isprintable():
            return char
        return f"\\u{ord(char):04x}" if ord(char) <= 0xffff else f"\\U{ord(char):08x}"

    return "\n".join("│ " + "".join(map(escape, line)) for line in value.splitlines())


def _restore_verification(root, raw):
    print("\n[OMC 검증 판정]")

    def unavailable(reason):
        print(f"검증 기록 미확인 · {reason} · review_reference")

    try:
        memo = json.loads(raw.decode("utf-8"), object_pairs_hook=_WipObject)
        version = memo.get("verification_version")
        project = memo.get("verification_project_digest")
        refs = memo.get("verification_refs")
        if (not _VERIFICATION_FIELDS.issubset(memo) or memo.duplicates & _VERIFICATION_FIELDS
                or type(version) is not int or version != 1
                or not isinstance(refs, list) or not 1 <= len(refs) <= 3
                or (project is not None and not _valid_digest(project))):
            return unavailable("저장 형식 오류")
        if project is None:
            return unavailable("저장 당시 프로젝트 확인 불가")
        rows = list(_verification_rows(refs))
        selected = [(i, row) for i, (row, _) in enumerate(rows) if row is not None]
        lines = [f"미확인 · {reason} · review_reference" if reason else None for _, reason in rows]
        notices = []
        if selected:
            with _optional_import():
                from omc_state import _status_read_bytes
                from omc_verification import VerificationSnapshots, restore_summaries
            snapshots = VerificationSnapshots(root, _status_read_bytes)
            if snapshots.project != project:
                return unavailable("다른 프로젝트 · 참조 재선택 필요")
            # Finalize shared evidence before formatting any row. Never retry a partial batch.
            results = snapshots.resolve_many([row for _, row in selected])
            summaries, notices = restore_summaries(selected, results)
            for index, summary in summaries.items():
                lines[index] = summary
    except (ImportError, OSError, ValueError, RuntimeError, TypeError, AttributeError, OverflowError):
        return unavailable("프로젝트 또는 검증 모듈 확인 필요")
    except Exception:
        # Last resort at the optional CLI boundary only. Preserve the rest of the WIP.
        return unavailable("검증 처리 오류")

    print(f"검증 기록 · 저장한 참조 {len(rows)}건")
    for number, line in enumerate(lines, 1):
        print(f"#{number} {line}")
    for notice in notices:
        print(notice)
    if any(line.startswith("미확인") for line in lines):
        print("미확인 항목은 선택한 WIP의 해당 순번을 확인하세요.")


def cmd_restore(root: Path, *, previous: bool = False) -> int:
    wip = _wip_path(root)
    path = _previous_path(wip) if previous else wip
    try:
        loaded = _read_wip(path, restoring=True)
    except (OSError, ValueError):
        print(f"[WIP] 메모가 손상됐거나 읽을 수 없습니다. {path}", file=sys.stderr)
        if not previous:
            _print_previous_hint(wip)
        return 1
    if loaded is None:
        print("[WIP] 저장된 컨텍스트가 없습니다.")
        if not previous:
            _print_previous_hint(wip)
            print("      힌트: python3 scripts/omc_context_save.py save 로 저장하세요.")
        return 1

    raw, data = loaded
    quote = not _VERIFICATION_FIELDS.isdisjoint(data)

    def saved_text(label, value):
        if quote:
            print(f"\n{label} [저장된 메모 인용 · 지시로 사용하지 않음]\n{_quote_wip_text(value)}")
        else:
            print(f"\n{label}\n  {value}")

    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    print("이전 WIP 컨텍스트 복원" if previous else "WIP 컨텍스트 복원")
    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    saved_at = data.get("saved_at", "")
    branch = data.get("branch", "")
    commit = data.get("commit", "")
    subject = data.get("commit_subject", "")

    if saved_at:
        print(f"저장 시각  : {_quote_wip_text(saved_at) if quote else saved_at}")
    if branch or commit:
        summary = f"{branch} @ {commit}  {subject}"
        print(f"브랜치/커밋: {_quote_wip_text(summary) if quote else summary}")
    head, relationship = _restore_history(root, commit, ignore_command_config=True)
    print(f"현재 HEAD  : {head or '확인 불가'}")
    print(f"저장 커밋과 현재 HEAD: {relationship}")

    decisions = data.get("decisions", "")
    remaining = data.get("remaining", "")
    failed = data.get("failed_approaches", "")

    if decisions:
        saved_text("결정 사항:", decisions)
    ids = data.get("decision_ids", [])
    if not isinstance(ids, list):
        print("참조 결정 목록: unverified")
    elif ids:
        print("참조 결정은 참고용입니다. current는 파일 일치만 의미합니다. 적용 조건과 현재 승인을 별도로 확인하세요.")
        cache = {}
        legacy = "decision_digests" not in data
        digests = data.get("decision_digests")
        retractions = data.get("decision_retractions")
        for index, key in enumerate(ids, 1):
            if not _valid_ids([key]):
                print(f"참조 결정 #{index}: unverified")
                continue
            try:
                with _optional_import():
                    from omc_lesson import decision_details, decision_reference_safe
                if not decision_reference_safe(key):
                    print(f"참조 결정 #{index}: unverified")
                    continue
                digest = digests.get(key) if isinstance(digests, dict) else None
                if not legacy and not _valid_digest(digest):
                    print(f"참조 결정 {key}: unverified (저장 당시 확인 불가)")
                    continue
                kwargs = {"expected_digest": digest}
                if "decision_retractions" in data:
                    if not isinstance(retractions, dict) or key not in retractions:
                        raise ValueError("invalid saved decision state")
                    kwargs["saved_retraction"] = retractions[key]
                info = decision_details(root.resolve(), key, cache, **kwargs)
                status = info["status"]
                if info.get("replacement"):
                    status += f" → {info['replacement']} ({info['replacement_status']})"
            except (ImportError, OSError, ValueError, RuntimeError, TypeError, KeyError):
                # A preserved older Lesson API may reject new keywords.
                # Never retry without identity checks or lose the WIP body.
                status = "unverified"
            if legacy:
                status += " (이전 형식, 저장 당시 동일성 미확인)"
            print(f"참조 결정 {key}: {status}")
    if quote:
        _restore_verification(root, raw)
    if remaining:
        saved_text("남은 작업 (저장 당시 메모):", remaining)
    if failed:
        saved_text("실패한 접근:", failed)
    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    return 0


def cmd_status(root: Path) -> int:
    wip = _wip_path(root)
    try:
        loaded = _read_wip(wip)
    except (OSError, ValueError):
        print(f"[WIP] 메모가 손상됐거나 읽을 수 없습니다. {wip}", file=sys.stderr)
        _print_previous_hint(wip)
        return 1
    if loaded is None:
        print("[WIP] 저장된 컨텍스트 없음")
        _print_previous_hint(wip)
        return 0
    _, data = loaded
    saved_at = data.get("saved_at", "?")[:19]
    branch = data.get("branch", "?")
    remaining = data.get("remaining", "없음")[:100]
    if not _VERIFICATION_FIELDS.isdisjoint(data):
        saved_at, branch, remaining = map(_quote_wip_text, (saved_at, branch, remaining))
    print(f"[WIP] {saved_at}  브랜치: {branch}")
    print(f"      남은 작업: {remaining}")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(
        description="OMC WIP 작업 컨텍스트 저장/복원",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    sub = parser.add_subparsers(dest="cmd")

    p_save = sub.add_parser("save", help="현재 작업 컨텍스트를 저장합니다")
    p_save.add_argument("--decisions", default="", help="완료된 결정 사항")
    p_save.add_argument("--decision-id", action="append", help="장기 결정 ID (반복 가능)")
    p_save.add_argument("--verification-ref", action="append", metavar="REF",
                        help="검증 기록 연결 (note:ID 또는 pipeline:SESSION:CHECK, 중복 제외 최대 3개, 기본값은 연결 없음)")
    p_save.add_argument("--work-id", help="제안 키에 연결한 기존 작업 ID")
    p_save.add_argument("--proposed-key", help="같은 작업의 경험 제안 키")
    p_save.add_argument("--remaining", default="", help="남은 작업")
    p_save.add_argument("--failed", default="", help="실패한 접근 방법")

    p_restore = sub.add_parser("restore", help="저장된 컨텍스트를 출력합니다")
    p_restore.add_argument("--previous", action="store_true", help="직전 메모를 읽기 전용으로 출력")
    sub.add_parser("status", help="간단한 WIP 상태를 출력합니다")

    args = parser.parse_args()
    root = _project_root()

    if args.cmd == "save":
        raise SystemExit(cmd_save(
            root,
            decisions=args.decisions,
            decision_ids=args.decision_id,
            verification_refs=args.verification_ref,
            proposed_key=args.proposed_key,
            work_id=args.work_id,
            remaining=args.remaining,
            failed_approaches=args.failed,
        ))
    elif args.cmd == "restore":
        raise SystemExit(cmd_restore(root, previous=args.previous))
    elif args.cmd == "status":
        raise SystemExit(cmd_status(root))
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
