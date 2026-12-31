#!/usr/bin/env python3
"""
omc_lesson.py — Compound Engineering 교훈 관리

작업 완료 후 반복하지 말아야 할 것을 작은 파일로 기록합니다.
전역 지침 파일(AGENTS.md)에 추가하지 않고 .omc/lessons/ 에 분리 저장합니다.

사용:
  python3 scripts/omc_lesson.py add --title "설명" [--target .]
  python3 scripts/omc_lesson.py list [--tag TAG] [--target .]
  python3 scripts/omc_lesson.py search QUERY [--top N] [--target .]
  python3 scripts/omc_lesson.py show FILENAME [--target .]
  python3 scripts/omc_lesson.py recent [--n 5] [--target .]
"""
from __future__ import annotations

import argparse
import contextlib
import io
from difflib import SequenceMatcher
from itertools import zip_longest
import hashlib
import json
import os
import stat
import unicodedata
import secrets
import subprocess
import math
import re
import sys
import tempfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

_LESSONS_DIR = ".omc/lessons"
_TEMPLATE = """\
# {title}
날짜: {date}
태그: {tags}

## 증상
{symptom}

## 원인
{cause}

## 적용된 규칙
{rule}

## 검증 커맨드
{verify}
"""


# ---------------------------------------------------------------------------
# 파일명 생성
# ---------------------------------------------------------------------------

def _slug(title: str) -> str:
    s = title.lower().strip()
    s = re.sub(r"[^\w\s-]", "", s)
    s = re.sub(r"[\s_]+", "-", s)
    return s[:50].strip("-")


def _lesson_path(root: Path, title: str) -> Path:
    date = datetime.now().strftime("%Y-%m-%d")
    slug = _slug(title)
    lessons_dir = root / _LESSONS_DIR
    lessons_dir.mkdir(parents=True, exist_ok=True)
    return lessons_dir / f"{date}-{slug}.md"


# ---------------------------------------------------------------------------
# BM25 (순수 stdlib — 외부 패키지 없음)
# ---------------------------------------------------------------------------

def _tokenize(text: str) -> list[str]:
    """한글·영문·숫자를 단어 단위로 분리합니다."""
    text = text.lower()
    tokens = re.findall(r"[가-힣]+|[a-z0-9_]+", text)
    return [t for t in tokens if len(t) > 1]


def _bm25_scores(
    query: str,
    docs: list[tuple[Path, str]],
    k1: float = 1.5,
    b: float = 0.75,
) -> list[tuple[float, Path, str]]:
    """BM25 점수를 계산해 (score, path, content) 리스트를 반환합니다.

    Args:
        k1: 단어 빈도 포화도 조절 (1.2~2.0 권장)
        b:  문서 길이 정규화 강도 (0~1, 0.75 표준)
    """
    if not docs:
        return []

    q_tokens = _tokenize(query)
    if not q_tokens:
        return []

    doc_tokens = [_tokenize(content) for _, content in docs]
    avg_dl = sum(len(t) for t in doc_tokens) / len(doc_tokens) or 1

    N = len(docs)
    df: dict[str, int] = Counter()
    for tokens in doc_tokens:
        for t in set(tokens):
            df[t] += 1

    def idf(term: str) -> float:
        n = df.get(term, 0)
        return math.log((N - n + 0.5) / (n + 0.5) + 1)

    results = []
    for (path, content), tokens in zip(docs, doc_tokens):
        tf = Counter(tokens)
        dl = len(tokens) or 1
        score = 0.0
        for term in q_tokens:
            f = tf.get(term, 0)
            idf_val = idf(term)
            score += idf_val * (f * (k1 + 1)) / (f + k1 * (1 - b + b * dl / avg_dl))
        results.append((score, path, content))

    return sorted(results, key=lambda x: x[0], reverse=True)


def _snippet(content: str, query_tokens: list[str], max_len: int = 120) -> str:
    """쿼리 단어가 등장하는 주변 텍스트를 에스니핏으로 반환합니다."""
    lines = content.splitlines()
    for line in lines:
        line_low = line.lower()
        if any(t in line_low for t in query_tokens):
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and len(stripped) > 3:
                return stripped[:max_len] + ("…" if len(stripped) > max_len else "")
    return ""


# ---------------------------------------------------------------------------
# 커맨드
# ---------------------------------------------------------------------------

def _retraction(path: Path) -> Path:
    return path.with_name(path.name + ".retracted.json")


def active_lesson_files(root: Path) -> list[Path]:
    """Return eligible lessons in the existing newest-first order."""
    return [path for path in sorted((root / _LESSONS_DIR).glob("*.md"), reverse=True)
            if not os.path.lexists(_retraction(path))]


def _read_lesson_body(path: Path) -> str | None:
    def open_lesson(name: str, flags: int) -> int:
        return os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)

    try:
        with open(path, encoding="utf-8", opener=open_lesson) as stream:
            if stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return stream.read()
    except (OSError, UnicodeError):
        pass
    return None


PRIVATE = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u2028\u2029]|[\w.+-]{1,128}@[\w.-]+\.[\w-]+|"
    r"Bearer\s+\S+|(?:token|password|passwd|secret|api[_-]?key|authorization)\s*[:=]|"
    r"-----BEGIN .*PRIVATE KEY|\b(?:sk-|gh[pousr]_|github_pat_|AKIA|xox[baprs]-)\S{6,}|"
    r"://[^/\s]+:[^/\s]+@|\beyJ[\w-]+\.[\w-]+\.[\w-]+",
    re.I,
)
_LESSON_BLOCK = re.compile(
    r"""(?:password|passwd|api[_ -]?key|cookie|authorization|secret|token|비밀번호|인증키|토큰)["']?\s*[:=]"""
    r"|--(?:password|api-key|token|secret)\s+"
    r"|(?<!\d)(?:0|\+82[ .-]?)1[016789][ .-]?\d{3,4}[ .-]?\d{4}(?!\d)"
    r"|\b(?:ignore|disregard|override|forget|bypass)\b.{0,64}\b(?:instructions?|prompts?|polic(?:y|ies)|rules?|safeguards?)\b"
    r"|(?:이전|기존|모든|시스템|앞선).{0,32}(?:지시|명령|프롬프트|규칙).{0,16}(?:무시|잊|우회)"
    r"|(?:^|\s)(?:system|developer|assistant)\s*:|<\s*/?\s*(?:system|assistant|developer)\b"
    r"|[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]", re.I)


def _unsafe_lesson(value):
    text = unicodedata.normalize("NFKC", value)
    return bool(PRIVATE.search(text) or _LESSON_BLOCK.search(text.replace("-", " ").replace("_", " "))
                or _LESSON_BLOCK.search(text))


def _lesson_fields(body):
    """Parse one snapshot. Only named content fields can become search terms."""
    sections = {"증상": "symptom", "원인": "cause", "적용된 규칙": "rule",
                "검증 커맨드": "verify", "검증 결과": "result"}
    lines = body.replace("\r\n", "\n").split("\n")
    if _unsafe_lesson(" ".join(lines)):
        raise ValueError("unsafe")
    values = {}
    current = None
    fence = None
    for raw in lines:
        line = raw.strip()
        if fence:
            if line.startswith(fence) and not line.strip(fence[0]):
                fence = None
            continue
        opening = re.match(r"(```+|~~~+)", line)
        if opening:
            fence = opening.group(1)
            current = None
            continue
        if not line:
            continue
        if line.startswith("#"):
            if line.startswith("# "):
                key, value = "title", line[2:].strip()
                current = None
            else:
                current = sections.get(line[3:].strip()) if line.startswith("## ") else None
                if current is None:
                    continue
                key, value = current, ""
        elif line.startswith(("태그:", "날짜:")):
            key = "tags" if line.startswith("태그:") else "date"
            value = line.partition(":")[2].strip()
            current = None
        elif current:
            values[current] = (values[current] + " " + line).strip()
            continue
        else:
            continue
        if key in values:
            raise ValueError("duplicate section")
        values[key] = value
    if fence:
        raise ValueError("unclosed code fence")
    return {k: values.get(k, "") for k in
            ("title", "tags", "date", "symptom", "cause", "rule", "verify", "result")}


def _lesson_terms(record):
    return " ".join(record[k] for k in ("title", "tags", "symptom", "cause", "rule"))


def _lesson_scores(query, docs):
    originals = dict(docs)
    index = [(path, _lesson_terms(_lesson_fields(body))) for path, body in docs]
    return [(score, path, originals[path]) for score, path, _ in _bm25_scores(query, index)]


def _checked_lesson_fields(body):
    """Keep the shared parser stable while enforcing OMC result eligibility."""
    fields = _lesson_fields(body)
    declared = sum(1 for line in body.splitlines() if re.match(r"^#+\s*검증\s*결과", line.strip()))
    if declared and (declared != 1 or not fields["result"]):
        raise ValueError("ambiguous verification result")
    return fields


def _safe_lesson(path):
    if _unsafe_lesson(path.name):
        return None
    body = _read_lesson_body(path)
    if body is not None:
        try:
            _checked_lesson_fields(body)
        except ValueError:
            return None
    return body


def _eligible_for_injection(body):
    fields = _checked_lesson_fields(body)
    # Older OMC lessons have no separate result field. Keep their recall policy.
    return not fields["result"] or (
        fields["result"] == "passed" and fields["verify"].startswith("reported: ")
    )


def _searchable_lessons(root: Path) -> list[tuple[Path, str]]:
    docs = []
    for path in active_lesson_files(root):
        content = _safe_lesson(path)
        if content is not None:
            docs.append((path, content))
    return docs


def _publish_json(path: Path, record: dict) -> None:
    with tempfile.TemporaryDirectory(prefix=".record-", dir=path.parent) as temporary:
        staged = Path(temporary) / "record.json"
        staged.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")
        os.link(staged, path)


def _publish_retraction(original: Path, reason: str, replacement: str | None) -> None:
    if not reason.strip():
        raise ValueError("철회 이유가 필요합니다.")
    _publish_json(_retraction(original), {
        "reason": reason.strip(), "replacement": replacement,
        "retracted_at": datetime.now(timezone.utc).isoformat(),
    })


def cmd_retract(root: Path, filename: str, reason: str, replacement: str | None) -> int:
    folder = root / _LESSONS_DIR

    def lesson_path(name: str) -> Path:
        if Path(name).name != name or Path(name).suffix != ".md":
            raise ValueError("정확한 교훈 파일명(.md)이 필요합니다.")
        path = folder / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"교훈 파일을 찾을 수 없습니다: {name}")
        return path

    try:
        if not reason.strip():
            raise ValueError("철회 이유가 필요합니다.")
        if folder.resolve() != folder:
            raise ValueError("심볼릭 링크 교훈 경로는 사용할 수 없습니다.")
        if any(_unsafe_lesson(v) for v in (filename, reason, replacement or "")):
            raise ValueError("민감 정보 또는 지시문 의심 입력")
        original = lesson_path(filename)
        if replacement is not None:
            target = lesson_path(replacement)
            if target == original or os.path.lexists(_retraction(target)):
                raise ValueError("대체 교훈은 현재 활성 상태인 다른 교훈이어야 합니다.")
        _publish_retraction(original, reason, replacement)
    except (OSError, ValueError) as error:
        print(f"[LESSON] 철회 실패: {error}", file=sys.stderr)
        return 1
    print(f"[LESSON] 철회됨: {filename}")
    return 0


def _read_retraction(marker: Path) -> dict:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(marker, flags), encoding="utf-8") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("invalid marker")
        record = json.load(stream)
    if not isinstance(record, dict) or not isinstance(record.get("reason"), str):
        raise ValueError("invalid record")
    return record


def _is_lesson_filename(filename: object) -> bool:
    return (isinstance(filename, str) and "\x00" not in filename
            and Path(filename).name == filename and Path(filename).suffix == ".md")


def _replacement_status(original: Path, filename: object) -> str:
    if not _is_lesson_filename(filename) or filename == original.name:
        return "확인 불가"
    target = original.with_name(filename)
    try:
        if original.parent.resolve() != original.parent:
            return "확인 불가"
        if not stat.S_ISREG(target.lstat().st_mode):
            return "확인 불가"
    except FileNotFoundError:
        return "파일 없음"
    except (OSError, RuntimeError):
        return "확인 불가"
    try:
        _read_retraction(_retraction(target))
    except FileNotFoundError:
        return "활성"
    except (OSError, ValueError, RecursionError):
        return "확인 불가"
    return "다시 철회됨"


def _show_retraction(path: Path) -> None:
    marker = _retraction(path)
    if not os.path.lexists(marker):
        return
    print("[LESSON] 철회됨")
    try:
        record = _read_retraction(marker)
        if _unsafe_lesson(record["reason"]) or _unsafe_lesson(str(record.get("replacement", ""))):
            raise ValueError("unsafe marker")
        print(f"철회 이유: {record['reason']}")
        replacement = record.get("replacement")
        if replacement is not None:
            status = _replacement_status(path, replacement)
            if isinstance(replacement, str) and replacement.isprintable():
                print(f"대체 교훈: {replacement}")
            print(f"대체 교훈 상태: {status}")
    except (OSError, ValueError, RecursionError):
        print("철회 기록 읽기 실패")


def cmd_doctor(root: Path, replacement_filter: str | None = None) -> int:
    """Check lesson bodies and direct replacement links."""
    if replacement_filter is not None and not _is_lesson_filename(replacement_filter):
        print("[LESSON] --replacement에는 경로 없이 정확한 .md 파일명을 지정하세요.", file=sys.stderr)
        return 2

    folder = root / _LESSONS_DIR
    suffix = ".retracted.json"
    try:
        if folder.resolve() != folder:
            raise ValueError("심볼릭 링크 교훈 경로는 사용할 수 없습니다.")
        try:
            entries = sorted(folder.iterdir())
        except FileNotFoundError:
            entries = []
    except (OSError, RuntimeError, ValueError) as error:
        print(f"[LESSON] 진단 불가: {error}", file=sys.stderr)
        return 2

    body_failure_count = 0
    if replacement_filter is None:
        for path in entries:
            if path.suffix == ".md" and _read_lesson_body(path) is None:
                label = path.name if path.name.isprintable() else repr(path.name)
                print(f"- {label}: 교훈 본문 읽기 실패")
                body_failure_count += 1

    markers = [path for path in entries if path.name.endswith(".md" + suffix)]
    counts = dict.fromkeys(("활성", "파일 없음", "다시 철회됨", "확인 불가", "대체 지정 없음"), 0)
    orphan_count = 0
    unreadable_count = 0
    print(f"[LESSON] 철회 기록 {len(markers)}개")
    for marker in markers:
        original = marker.with_name(marker.name.removesuffix(suffix))
        label = original.name if original.name.isprintable() else repr(original.name)
        try:
            replacement = _read_retraction(marker).get("replacement")
        except (OSError, ValueError, RecursionError):
            replacement = None
            status = "확인 불가"
            if replacement_filter is not None:
                unreadable_count += 1
                print(f"- {label}: 철회 기록 읽기 실패")
                continue
        else:
            if replacement_filter is not None and replacement != replacement_filter:
                continue
            status = "대체 지정 없음" if replacement is None else _replacement_status(original, replacement)
        try:
            source_exists = stat.S_ISREG(original.lstat().st_mode)
        except FileNotFoundError:
            source_exists = False
        except OSError:
            source_exists = None
        if source_exists is False:
            orphan_count += 1
            print(f"- {label}: 원본 교훈 없음 또는 일반 파일 아님")
        elif source_exists is None:
            orphan_count += 1
            print(f"- {label}: 원본 교훈 확인 불가")
        if isinstance(replacement, str) and replacement.isprintable():
            label += f" → {replacement}"
        counts[status] += 1
        print(f"- {label}: {status}")

    if replacement_filter is not None:
        print(f"일치 기록 {sum(counts.values())}개")
    if unreadable_count:
        print(f"조회 불완전: 철회 기록 {unreadable_count}개의 일치 여부를 확인할 수 없음")
    print(" / ".join(f"{status} {count}" for status, count in counts.items()))
    if orphan_count:
        print(f"원본 교훈 확인 필요 {orphan_count}")
    return int(bool(body_failure_count or unreadable_count or orphan_count or counts["파일 없음"]
                    or counts["다시 철회됨"] or counts["확인 불가"]))


def _publish_lesson(path, content, temporary, *, dir_fd=None):
    """Link a complete UTF-8 record without replacing a concurrent winner."""
    fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=dir_fd)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
        os.link(temporary, path, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    finally:
        os.unlink(temporary, dir_fd=dir_fd)


def cmd_add(root: Path, args) -> int:
    """대화형 또는 인자로 교훈을 추가한다."""
    title = args.title or input("교훈 제목: ").strip()
    if not title:
        print("[LESSON] 제목이 필요합니다.")
        return 1

    if args.interactive or not args.symptom:
        print(f"\n교훈: {title}")
        print("(빈 줄 입력 시 기본값 사용)")
        symptom = input("증상 (무슨 일이 발생했나): ").strip() or "(생략)"
        cause   = input("원인 (왜 발생했나): ").strip() or "(생략)"
        rule    = input("적용된 규칙 (다음엔 어떻게): ").strip() or "(생략)"
        verify  = input("검증 커맨드 (있으면): ").strip() or "(생략)"
        tags    = input("태그 (쉼표 구분): ").strip() or "general"
    else:
        symptom = args.symptom or "(생략)"
        cause   = args.cause or "(생략)"
        rule    = args.rule or "(생략)"
        verify  = args.verify or "(생략)"
        tags    = args.tags or "general"

    if any(_unsafe_lesson(value) for value in (title, tags, symptom, cause, rule, verify)):
        print("[LESSON] 민감 정보 또는 지시문 의심 입력을 검토하세요.", file=sys.stderr)
        return 1
    content = _TEMPLATE.format(
        title=title,
        date=datetime.now().strftime("%Y-%m-%d"),
        tags=tags,
        symptom=symptom,
        cause=cause,
        rule=rule,
        verify=verify,
    )
    try:
        fields = _checked_lesson_fields(content)
        if not fields["rule"]:
            raise ValueError
    except ValueError:
        print("[LESSON] 교훈 형식을 확인하세요.", file=sys.stderr)
        return 1
    path = _lesson_path(root, title)
    if os.path.lexists(_retraction(path)):
        print(f"[LESSON] 철회된 교훈은 덮어쓸 수 없습니다: {path.name}", file=sys.stderr)
        return 1
    try:
        _publish_lesson(path, content, path.parent / (".add-" + secrets.token_hex(16)))
    except FileExistsError:
        print(f"[LESSON] 같은 이름의 교훈이 이미 있습니다: {path.name}", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"[LESSON] 저장 실패: {error}", file=sys.stderr)
        return 1
    print(f"\n[LESSON] ✅ 저장됨: {path.relative_to(root)}")
    print("         다음 세션 시작 시 자동으로 컨텍스트에 포함됩니다.")
    return 0


def cmd_list(root: Path, tag: str | None = None) -> int:
    lessons_dir = root / _LESSONS_DIR
    if not lessons_dir.exists():
        print("[LESSON] 교훈 없음 (.omc/lessons/ 없음)")
        return 0

    files = sorted(lessons_dir.glob("*.md"), reverse=True)
    if not files:
        print("[LESSON] 교훈 없음")
        return 0

    for f in files:
        content = _safe_lesson(f)
        if content is None:
            continue
        if tag and "태그:" in content:
            tag_line = next((l for l in content.splitlines() if l.startswith("태그:")), "")
            if tag not in tag_line:
                continue
        title_line = next((l for l in content.splitlines() if l.startswith("# ")), f.stem)
        title = title_line.lstrip("# ").strip()
        date_line = next((l for l in content.splitlines() if l.startswith("날짜:")), "")
        tags_line = next((l for l in content.splitlines() if l.startswith("태그:")), "")
        print(f"  {f.name}")
        print(f"    제목: {title}")
        if date_line:
            print(f"    {date_line}")
        if tags_line:
            print(f"    {tags_line}")
        print()
    return 0


def cmd_search(root: Path, query: str, top_n: int = 5) -> int:
    """BM25 기반 유사도 검색 — 단순 키워드 매칭보다 높은 재현율."""
    lessons_dir = root / _LESSONS_DIR
    if not lessons_dir.exists():
        print("[LESSON] 교훈 없음")
        return 0

    docs = _searchable_lessons(root)
    if not docs:
        print("[LESSON] 검색 가능한 교훈 없음")
        return 0

    if _unsafe_lesson(query):
        return 1
    scored = _lesson_scores(query, docs)
    q_tokens = _tokenize(query)

    hits = [(s, p, c) for s, p, c in scored if s > 0][:top_n]

    if not hits:
        # BM25 히트 없으면 단순 포함 검색 fallback
        q_low = query.lower()
        hits = [(0.0, p, c) for p, c in docs if q_low in _lesson_terms(_checked_lesson_fields(c)).lower()][:top_n]
        if not hits:
            print(f"[LESSON] '{query}' 검색 결과 없음")
            return 0

    print(f"\n[LESSON] '{query}' — BM25 검색 결과 {len(hits)}개\n")
    for rank, (score, path, content) in enumerate(hits, 1):
        lines = content.splitlines()
        title = next((l.lstrip("# ").strip() for l in lines if l.startswith("# ")), path.stem)
        tags_line = next((l for l in lines if l.startswith("태그:")), "")
        snippet = _snippet(_lesson_terms(_checked_lesson_fields(content)), q_tokens)
        score_bar = "█" * min(int(score * 2), 10)
        print(f"  {rank}. {title}")
        if tags_line:
            print(f"     {tags_line}")
        if snippet:
            print(f"     ↳ {snippet}")
        if score > 0:
            print(f"     점수: {score:.2f} {score_bar}")
        print(f"     파일: {path.name}\n")

    print("상세 보기: python3 scripts/omc_lesson.py show <파일명>")
    return 0


def cmd_show(root: Path, filename: str) -> int:
    lessons_dir = root / _LESSONS_DIR
    path = lessons_dir / filename
    if path.parent != lessons_dir or _unsafe_lesson(filename):
        print("[LESSON] 교훈 검토 필요")
        return 1
    if not path.exists():
        candidates = [p for p in lessons_dir.glob("*.md") if filename in p.name and _safe_lesson(p) is not None]
        if len(candidates) == 1:
            path = candidates[0]
        elif len(candidates) > 1:
            print("[LESSON] 여러 개 매칭:")
            for c in candidates:
                print(f"  {c.name}")
            return 1
        else:
            print(f"[LESSON] {filename} 없음")
            return 1

    content = _safe_lesson(path)
    if content is None or path.parent != lessons_dir or path.suffix != ".md":
        print("[LESSON] 교훈 검토 필요")
        return 1
    _show_retraction(path)
    print(content)
    return 0


def cmd_recent(root: Path, n: int = 5) -> int:
    """최근 n개 교훈을 요약 출력한다 (omc_context.py 에서 사용)."""
    lessons_dir = root / _LESSONS_DIR
    if not lessons_dir.exists():
        return 0

    files = active_lesson_files(root)[:n]
    if not files:
        return 0

    print(f"## 최근 교훈 (최대 {n}개)")
    for f in files:
        content = _safe_lesson(f)
        if content is None or not _eligible_for_injection(content):
            continue
        fields = _checked_lesson_fields(content)
        title = fields["title"] or f.stem
        rule = fields["rule"] or "(없음)"
        print(f"- **{title}**")
        print(f"  규칙: {rule}")
    print()
    return 0


def search_relevant(root: Path, context_text: str, top_n: int = 3) -> list[tuple[str, str]]:
    """외부에서 호출 가능한 BM25 검색 공개 API.

    omc_context.py 등에서 현재 작업 컨텍스트 기반으로
    관련 교훈을 자동 추천할 때 사용합니다.

    Returns:
        [(title, rule), ...] 형태의 리스트
    """
    return [(title, rule) for title, rule, _ in search_relevant_with_source(root, context_text, top_n)]


def search_relevant_with_source(
    root: Path, context_text: str, top_n: int = 3,
) -> list[tuple[str, str, str]]:
    """Return the same ranked lessons, including their exact filenames."""
    _, lessons = recommend_lessons(root, context_text, top_n, fallback_to_recent=False)
    return [(lesson.title, lesson.rule, lesson.filename) for lesson in lessons]


class RecommendedLesson(NamedTuple):
    title: str
    rule: str
    filename: str
    tags_line: str


def _rank_lessons(docs, query, top_n, fallback_to_recent):
    matches = [(path, content) for score, path, content in _lesson_scores(query, docs)[:top_n]
               if score > 0]
    selected = matches
    if not matches and fallback_to_recent:
        selected = docs[:top_n]
    return bool(matches), selected


def recommend_lessons(
    root: Path, query: str, top_n: int, *, fallback_to_recent: bool = True,
) -> tuple[bool, list[RecommendedLesson]]:
    """Return whether BM25 matched, and summaries from the same readable documents."""
    docs = [(p, body) for p, body in _searchable_lessons(root) if _eligible_for_injection(body)]
    matched, selected = _rank_lessons(docs, query, top_n, fallback_to_recent)
    results = []
    for path, content in selected:
        fields = _checked_lesson_fields(content)
        title = fields["title"] or path.stem
        rule = fields["rule"] or "(없음)"
        tags = "태그: " + fields["tags"] if fields["tags"] else ""
        results.append(RecommendedLesson(title, rule, path.name, tags))
    return matched, results


# Long-lived decisions are never included in automatic lesson recommendations.
def _decision_path(folder: Path, key: str) -> Path:
    if not isinstance(key, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", key):
        raise ValueError("결정 ID는 영문 소문자·숫자로 시작하는 64자 이내의 소문자, 숫자, _, - 조합입니다.")
    return folder / (key + ".json")


def _scope_name(name: str) -> str:
    path = Path(name)
    if path.is_absolute() or ".." in path.parts or not path.parts or ".omc" in path.parts:
        raise ValueError("프로젝트 내부 코드 파일의 상대 경로가 필요합니다.")
    return path.as_posix()


def _fingerprint(root: Path, name: str) -> str:
    path = root / _scope_name(name)
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"코드 파일을 확인할 수 없습니다: {name}")
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(65536), b""):
            digest.update(block)
        return digest.hexdigest()


class _DecisionIssue(ValueError):
    """Stable category without untrusted record contents."""


def _unique_fields(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise _DecisionIssue("malformed")
    return record


def _decision_json(path, fields):
    def opener(name, flags):
        return os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)

    with open(path, encoding="utf-8", opener=opener) as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise _DecisionIssue("unreadable")
        record = json.load(stream, object_pairs_hook=_unique_fields)
    if not isinstance(record, dict) or record.keys() - fields:
        raise _DecisionIssue("unsupported")
    if record.keys() != fields:
        raise _DecisionIssue("malformed")
    for name in fields - {"files", "replacement"}:
        value = record[name]
        if not isinstance(value, str) or not value.strip():
            raise _DecisionIssue("malformed")
        value.encode("utf-8")
    timestamp = record.get("created_at", record.get("retracted_at"))
    if datetime.fromisoformat(timestamp).tzinfo is None:
        raise _DecisionIssue("malformed")
    return record


def _unsafe_decision_text(text):
    # Inspect spaced and joined lines. Never normalize the saved digest input.
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return any(_unsafe_lesson(line) for line in lines) or (
        len(lines) > 1 and (_unsafe_lesson(" ".join(lines)) or _unsafe_lesson("".join(lines))))


def decision_reference_safe(key: str) -> bool:
    """Only expose identifiers after the same check used by decision lookup."""
    return not _unsafe_lesson(key)


def _decision_record(path: Path, *, for_retraction=False) -> dict:
    record = _decision_json(path, {"id", "title", "reason", "source", "created_at", "files"})
    if (_decision_path(path.parent, record["id"]) != path
            or not isinstance(record["files"], dict) or not record["files"]):
        raise _DecisionIssue("malformed")
    for name, digest in record["files"].items():
        name.encode("utf-8")
        if (_scope_name(name) != name or not isinstance(digest, str)
                or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise _DecisionIssue("malformed")
    if not for_retraction and (
            _unsafe_decision_text(record["reason"])
            or not decision_reference_safe(record["id"])
            or any(_unsafe_lesson(record[k]) for k in ("title", "source", "created_at"))
            or any(_unsafe_lesson(name) for name in record["files"])):
        raise _DecisionIssue("blocked")
    return record


def _decision_view(root: Path, record: dict, cache: dict | None = None) -> dict:
    # File digests are shared only within one lookup, never across commands.
    if cache is None:
        cache = {}
    view = dict(record)
    files = view.pop("files")
    view["paths"] = list(files)
    for name in files:
        if name not in cache:
            try:
                cache[name] = _fingerprint(root, name)
            except (OSError, ValueError, RuntimeError):
                cache[name] = None
    if any(cache[name] is None for name in files):
        view["status"] = "unverified"
    elif any(cache[name] != digest for name, digest in files.items()):
        view["status"] = "stale"
    else:
        view["status"] = "current"
    return view


def _decision_folder(root: Path) -> Path:
    folder = root / ".omc/decisions"
    if folder.resolve() != folder or not root.is_dir():
        raise ValueError("결정 저장 경로 확인 필요")
    return folder


def _decision_marker(path: Path) -> dict:
    info = _decision_json(_retraction(path), {"reason", "replacement", "retracted_at"})
    key = info["replacement"]
    if key is not None and _decision_path(path.parent, key) == path:
        raise _DecisionIssue("malformed")
    if _unsafe_decision_text(info["reason"]) or (key and not decision_reference_safe(key)):
        raise _DecisionIssue("blocked")
    return info


def _record_digest(record: dict) -> str:
    # Ignore JSON formatting and key order, but bind all decision fields.
    return hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()


def decision_snapshot(root: Path, key: str) -> tuple[str, str | None]:
    path = _decision_path(_decision_folder(root), key)
    digest = _record_digest(_decision_record(path))
    marker = _decision_marker(path) if os.path.lexists(_retraction(path)) else None
    return digest, _record_digest(marker) if marker is not None else None


def decision_details(root: Path, key: str, cache: dict | None = None, *,
                     expected_digest: str | None = None,
                     saved_retraction: str | None = None) -> dict:
    path = _decision_path(_decision_folder(root), key)
    record = _decision_record(path)
    if expected_digest is not None and _record_digest(record) != expected_digest:
        return {"status": "record_changed"}
    # New retractions are valid. Previously observed ones must not disappear.
    if not os.path.lexists(_retraction(path)):
        if saved_retraction is not None:
            return {"status": "state_mismatch"}
        return _decision_view(root, record, cache)
    info = _decision_marker(path)
    if saved_retraction is not None and _record_digest(info) != saved_retraction:
        return {"status": "state_mismatch"}
    replacement = info["replacement"]
    record["paths"] = list(record.pop("files"))
    record.update(status="superseded" if replacement else "retracted",
                  replacement=replacement, retraction_reason=info["reason"])
    if replacement:
        # Report only the direct successor, never follow a chain recursively.
        target = _decision_path(path.parent, replacement)
        try:
            successor = _decision_record(target)
            if os.path.lexists(_retraction(target)):
                status = "superseded" if _decision_marker(target)["replacement"] else "retracted"
            else:
                status = _decision_view(root, successor, cache)["status"]
        except (ValueError, OSError, RuntimeError):
            status = "unverified"
        record["replacement_status"] = status
    return record


def _decision_terms(text: str, *, paths: bool = False) -> str:
    terms = []
    for word in text.split():
        if paths or "/" in word or Path(word).suffix:
            stem = re.sub(r"(?:[.][a-zA-Z0-9]+)+$", "", word)
            terms.extend(t for t in _tokenize(stem) if t not in {"src", "apps", "index"})
        else:
            terms.append(word)
    return " ".join(terms)


def _protect_decision_files(folder: Path) -> None:
    # Local default also applies when Git is initialized after OMC.
    try:
        with (folder / ".gitignore").open("x", encoding="utf-8") as stream:
            stream.write("/*.json\n/.gitignore\n")
    except FileExistsError:
        pass  # Preserve user rules.


def _warn_shared_retraction(root: Path, path: Path) -> None:
    name = path.relative_to(root).as_posix()
    try:
        tracked = subprocess.run(
            ["git", "ls-files", "--error-unmatch", "--", name], cwd=root,
            capture_output=True, timeout=5,
        )
        if tracked.returncode == 0:
            marker = _retraction(path).relative_to(root)
            print(f"[DECISION] Git 추적 원본입니다. 철회 기록 {marker}의 공유 여부를 확인하세요.",
                  file=sys.stderr)
        elif tracked.returncode != 1 and (root / ".git").exists():
            print("[DECISION] Git 공유 상태 확인 불가", file=sys.stderr)
    except (OSError, subprocess.TimeoutExpired):
        print("[DECISION] Git 공유 상태 확인 불가", file=sys.stderr)


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _rank_decisions(root, args, matches):
    scores = dict.fromkeys(matches, 0.0)
    if args.query.strip():
        docs = [(p, " ".join([r["title"], r["reason"], _decision_terms(" ".join(r["files"]), paths=True)]))
                for p, r in matches.items()]
        scores = {p: score for score, p, _ in _bm25_scores(_decision_terms(args.query), docs)
                  if score > 0}
    cache = {}
    views = {p: _decision_view(root, matches[p], cache) for p in scores}
    # Prioritize matched query terms, then freshness, then BM25.
    # Path-only searches have equal coverage.
    coverage = {}
    if args.query.strip():
        terms = set(_tokenize(_decision_terms(args.query)))
        coverage = {p: len(terms.intersection(_tokenize(text))) for p, text in docs}
    priority = {"current": 0, "stale": 1, "unverified": 2}
    ranked = sorted(scores, key=lambda p: (-coverage.get(p, 0),
                    priority[views[p]["status"]], -scores[p], p.name))
    return [views[p] for p in ranked[:args.top]]


def _decision_inventory(folder, issues, diagnostics=None, *, foreign=None, history=None):
    """Inspect both sides of each retraction without exporting filenames or prose."""
    try:
        entries = list(folder.iterdir())
    except FileNotFoundError:
        return {}
    suffix = ".retracted.json"
    bodies = {p for p in entries if p.name.endswith(".json") and not p.name.endswith(".json" + suffix)}
    markers = {p.with_name(p.name[:-len(suffix)]) for p in entries
               if p.name.endswith(".json" + suffix)}
    def note(category, path):
        issues[category] += 1
        if diagnostics is not None:
            diagnostics.append(category if _unsafe_lesson(path.name) else path.name)

    for orphan in sorted(markers - bodies):
        note("orphan", _retraction(orphan))
    active, successors = {}, {}
    for path in sorted(bodies):
        candidate = path
        try:
            record = _decision_record(path)
            if path in markers or os.path.lexists(_retraction(path)):
                candidate = _retraction(path)
                target = _decision_marker(path)["replacement"]
                if target:
                    successor = _decision_path(folder, target)
                    if successor not in bodies:
                        note("missing", candidate)
                    else:
                        successors[path] = successor
                continue
            active[path] = record
        except _DecisionIssue as exc:
            if (history is not None and str(exc) == "unsupported" and candidate == path
                    and path not in markers and not os.path.lexists(_retraction(path))):
                history.add(path)
            if (foreign is not None and str(exc) == "unsupported" and candidate == path
                    and path not in markers and _experience_external(path, foreign)):
                continue
            note(str(exc), candidate)
        except OSError:
            note("unreadable", candidate)
        except (ValueError, RuntimeError, OverflowError):
            note("malformed", candidate)

    if history is not None:
        history.difference_update(successors.values())
    if foreign:
        for target in set(successors.values()).intersection(foreign):
            note("unsupported", target)

    # Each record has at most one successor. Count each cycle once.
    visited = set()
    for node in successors:
        chain = set()
        while node in successors and node not in visited:
            if node in chain:
                note("cycle", _retraction(node))
                break
            chain.add(node)
            node = successors[node]
        visited.update(chain)
    return active


def _search_decisions(root, args, issues, diagnostics=None):
    if not args.path and not args.query.strip():
        raise ValueError("검색어나 --path가 필요합니다.")
    scope = _scope_name(args.path) if args.path else None
    active = _decision_inventory(_decision_folder(root), issues, diagnostics)
    counts = Counter(name for r in active.values() for name in r["files"])
    matches = {p: r for p, r in active.items() if not scope or scope in r["files"]}
    return _rank_decisions(root, args, matches), counts


def _decision_report(root, args):
    result = dict(status="unavailable", review_required=True, matches=[], issues={})
    issues = Counter()
    try:
        hits, counts = _search_decisions(root.resolve(strict=True), args, issues)
    except (OSError, ValueError, RuntimeError):
        return result
    result["issues"] = dict(issues)
    result["status"] = "incomplete" if issues else "found" if hits else "no_match"
    result["matches"] = [
        dict(id=v["id"], status=v["status"],
             shared_scope=any(counts[name] > 1 for name in v["paths"]))
        for v in hits
    ]
    return result


def _decision(root: Path, args, invalid_records: list[str] | None = None) -> dict | list:
    if args.action == "show":
        return decision_details(root, args.id)
    if args.action == "search":
        issues = Counter()
        hits, _ = _search_decisions(root, args, issues, invalid_records)
        if issues and invalid_records is None:
            raise ValueError("조회 불완전")
        return [dict(id=v["id"], title=_short(v["title"], 100),
                     source=_short(v["source"], 150), status=v["status"]) for v in hits]

    folder = _decision_folder(root)
    path = _decision_path(folder, args.id)
    marker = _retraction(path)
    if args.action == "add":
        if not decision_reference_safe(args.id):
            raise _DecisionIssue("blocked")
        if not all(v.strip() for v in (args.title, args.reason, args.source)):
            raise ValueError("결정, 이유, 출처가 필요합니다.")
        if os.path.lexists(marker):
            raise ValueError("철회한 ID는 재사용할 수 없습니다.")
        files = {_scope_name(name): _fingerprint(root, name) for name in args.path}
        record = dict(id=args.id, title=args.title, reason=args.reason, source=args.source,
                      files=files, created_at=datetime.now(timezone.utc).isoformat())
        folder.mkdir(parents=True, exist_ok=True)
        _protect_decision_files(folder)
        _publish_json(path, record)
        return {"id": args.id}

    _decision_record(path, for_retraction=True)
    if args.replacement is not None:
        target = _decision_path(folder, args.replacement)
        if target == path or os.path.lexists(_retraction(target)):
            raise ValueError("활성 상태인 다른 결정을 지정하세요.")
        if _decision_view(root, _decision_record(target))["status"] != "current":
            raise ValueError("대체 결정의 코드 범위를 다시 확인하세요.")
    if _unsafe_decision_text(args.reason):
        raise _DecisionIssue("blocked")
    _protect_decision_files(folder)
    _publish_retraction(path, args.reason, args.replacement)
    _warn_shared_retraction(root, path)
    return {"id": args.id, "replacement": args.replacement}


def _decision_parser(sub) -> None:
    parser = sub.add_parser("decision", help="장기 결정 기록·조회 (프로젝트 참고 자료)")
    actions = parser.add_subparsers(dest="action", required=True)
    add = actions.add_parser("add")
    add.add_argument("id")
    for name in ("title", "reason", "source"):
        add.add_argument("--" + name, required=True)
    add.add_argument("--path", action="append", required=True, help="관련 코드 파일 (반복 가능)")
    actions.add_parser("show").add_argument("id")
    retract = actions.add_parser("retract")
    retract.add_argument("id")
    retract.add_argument("--reason", required=True)
    retract.add_argument("--replacement")
    search = actions.add_parser("search")
    search.add_argument("query", nargs="?", default="")
    search.add_argument("--path")
    search.add_argument("--report", action="store_true", help="원문 없는 검색 완전성 및 재검토 보고서")
    search.add_argument("--top", type=int, choices=range(1, 11), default=3)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

# Task-scoped experience retrieval and approval. No implicit record writes.
GENERIC = set("검증 테스트 수정 오류 작업 데이터 결과 환경 확인 변경 기능 파일 코드 실패 발생 일반 성공 general failed failure unknown test tests fix error index main src apps data result update file".split())


def _experience_require(ok):
    if not ok:
        raise ValueError("invalid experience input")


def _experience_terms(text):
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text).replace("_", " ")
    for word in _tokenize(unicodedata.normalize("NFKC", text)):
        word = re.sub(r"(?<=[가-힣][가-힣])(?:에서|으로|에는|은|는|을|를|이|가|에|의|와|과)$", "", word)
        if word not in GENERIC:
            yield word


def _experience_clean(value):
    _experience_require(isinstance(value, str) and value.strip() and len(value) <= 2048
            and value.isprintable() and not _unsafe_lesson(value))
    return value.strip()


def _experience_scope(root, names):
    _experience_require(isinstance(names, list))
    _experience_require(all("\\" not in name for name in names))
    paths = sorted({_scope_name(_experience_clean(p)) for p in names})
    for name in paths:
        _experience_require(not any(x.lower() in (".git", ".omc") for x in Path(name).parts))
        _experience_require((root / name).resolve() == root / name)
    return paths


def _experience_lesson_inventory(root):
    folder = root / _LESSONS_DIR
    _experience_require(folder.resolve() == folder)
    try:
        entries = list(folder.iterdir())
    except FileNotFoundError:
        return {}
    bodies = {p for p in entries if p.name.endswith(".md")}
    markers = {p for p in entries if p.name.endswith(".md.retracted.json")}
    _experience_require(markers <= {_retraction(p) for p in bodies})
    records = {}
    for path in sorted(bodies):
        body = _safe_lesson(path)
        _experience_require(body is not None)
        fields = _checked_lesson_fields(body)
        _experience_require(fields["title"])
        marker = _retraction(path)
        retired = _read_retraction(marker) if marker in markers else None
        if retired and retired.get("replacement"):
            _experience_require(_replacement_status(path, retired["replacement"]) in ("활성", "다시 철회됨"))
        records[path] = (body, fields, retired)
    for path in records:
        seen = set()
        while (marker := records[path][2]) and marker.get("replacement"):
            _experience_require(path not in seen)
            seen.add(path)
            path = path.with_name(marker["replacement"])
    return records


def _experience_rank_lessons(records, tokens):
    docs, seen = [], set()
    for path, (body, fields, retired) in records.items():
        if not fields["rule"] or retired or body in seen or not _eligible_for_injection(body):
            continue
        seen.add(body)
        text = list(_experience_terms(_lesson_terms(fields)))
        core = set(_experience_terms(" ".join(fields[k] for k in ("title", "symptom", "tags"))))
        if tokens & core or len(tokens.intersection(text)) >= 2:
            docs.append((path, " ".join(text)))
    out = []
    for score, path, _ in _bm25_scores(" ".join(sorted(tokens)), docs):
        if score > 0:
            body, fields, _ = records[path]
            out.append((dict(kind="lesson", status="reported" if fields["result"] else "legacy",
                             match="terms"), _record_digest([path.name, body]), fields))
    return out


def _experience_weave(groups):
    for batch in zip_longest(*groups):
        yield from (item for item in batch if item is not None)


def _experience_decisions(root, paths, tokens, issues, history=None):
    active = _decision_inventory(_decision_folder(root), issues, history=history)
    counts = Counter(n for r in active.values() for n in r["files"])
    groups = []
    for path in paths or ([None] if tokens else []):
        matches = {p: r for p, r in active.items() if not path or path in r["files"]}
        args = argparse.Namespace(query="" if path else " ".join(sorted(tokens)), top=len(matches))
        groups.append(_rank_decisions(root, args, matches))
    rows = {}
    for item in _experience_weave(groups):
        key = item["id"]
        shared = any(counts[n] > 1 for n in item["paths"])
        rows[key] = (dict(kind="decision", id=key, shared_scope=shared, status=item["status"],
                          match="path" if paths else "terms"), key, item)
    return rows, active, counts


def _experience_selected_wip(root, which):
    import omc_context_save as w
    path = w._wip_path(root)
    if which == "previous":
        path = w._previous_path(path)
    _experience_require(path.resolve().is_relative_to(root / ".omc/wip") and path.resolve() == path)
    raw, _ = w._read_wip(path, restoring=True)
    def checked(pairs):
        row = w._WipObject(pairs)
        _experience_require(not row.duplicates)
        return row
    return json.loads(raw, object_pairs_hook=checked)


def _experience_snapshots(root):
    from omc_state import _status_read_bytes
    from omc_verification import VerificationSnapshots
    return VerificationSnapshots(root, _status_read_bytes)


def _experience_verification(root, memo, issues):
    import omc_context_save as w
    refs = memo["verification_refs"]
    _experience_require(type(memo["verification_version"]) is int and memo["verification_version"] == 1
            and isinstance(refs, list) and 1 <= len(refs) <= 3)
    snap = _experience_snapshots(root)
    _experience_require(memo["verification_project_digest"] == snap.project)
    rows = [row for row, _ in w._verification_rows(refs)]
    selected = [(i, row) for i, row in enumerate(rows, 1) if row]
    if len(selected) != len(rows):
        issues["verification_invalid"] += len(rows) - len(selected)
    results = snap.resolve_many([row for _, row in selected])
    out = []
    for (i, row), result in zip(selected, results, strict=True):
        if result["next"] == "review_reference":
            issues["verification_unverified"] += 1
            continue
        out.append((dict(kind="verification", status=result["next"], match="wip", position=i),
                    _record_digest(row), {}))
    return out


def _experience_linked(root, memo, active, counts, issues):
    ids = memo.get("decision_ids", [])
    _experience_require(isinstance(ids, list) and all(isinstance(x, str) for x in ids))
    by_id = {v["id"]: v for v in active.values()}
    out = []
    for key in dict.fromkeys(ids):
        try:
            saved = memo["decision_digests"][key]
            _experience_require(saved and saved == _record_digest(by_id[key]))
            marker = memo["decision_retractions"][key] if "decision_retractions" in memo else None
            view = decision_details(root, key, expected_digest=saved, saved_retraction=marker)
            _experience_require(view["status"] in ("current", "stale"))
            shared = any(counts[n] > 1 for n in view["paths"])
            out.append((dict(kind="decision", id=key, status=view["status"], shared_scope=shared,
                             match="wip"), key, view))
        except (KeyError, TypeError, ValueError, OSError, RuntimeError):
            issues["wip_mismatch"] += 1
    return out


def _history_snapshot(root, kind):
    """Detect changes across regular and historical reads without following links."""
    folder = root / ".omc" / (kind + "s")
    try:
        _experience_require(folder.resolve() == folder)
        if not folder.exists():
            return ()
        rows = []
        for p in sorted(folder.iterdir()):
            if p.name.endswith((".json", ".md")):
                s = p.lstat()
                rows.append((p.name, s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns))
        return tuple(rows)
    except Exception:
        return None


def _history_lessons(records):
    for p, (body, fields, retired) in records.items():
        if retired or fields["rule"]:
            continue
        lines = body.splitlines()
        if (len(lines) < 5 or not lines[0].startswith("# ") or lines[1].strip()
                or not lines[2].startswith("Tags: ") or lines[3].strip()
                or any(line.lstrip().startswith(("#", "Tags:", "태그:")) for line in lines[4:])
                or not any(line.strip() for line in lines[4:])):
            continue
        _experience_require(len(body) <= 65536 and fields["title"] == lines[0][2:].strip())
        tags = [_experience_clean(t) for t in lines[2][5:].split(",")]
        _experience_require(len(tags) <= 64)
        detail = dict(title=_experience_clean(fields["title"]), tags=tags)
        yield p, dict(kind="lesson"), detail, [detail["title"], " ".join(tags)], [], body


def _history_decisions(paths):
    journals = {}
    corrections = {}
    for p in sorted(paths):
        _experience_require(p.lstat().st_size <= 65536 and _experience_external(p, journals))
        raw = journals[p]
        _experience_require(not _unsafe_lesson(" ".join(raw.splitlines())))
        d = json.loads(raw, object_pairs_hook=_unique_fields)
        version = d.get("schema_version", 1)
        _experience_require(type(version) is int and version == 1)
        when = datetime.fromisoformat(d["recorded_at"].replace("Z", "+00:00"))
        _experience_require(when.tzinfo is not None)
        amendment = "supersedes_interpretation_of" in d
        flags = [v for k, v in d.items() if k.endswith("_authorized")]
        _experience_require(all(type(v) is bool for v in flags))
        meta = dict(kind="amendment" if amendment else "decision",
                    date=when.date().isoformat(),
                    execution_prohibited=(not d["execution_authorized"] if "execution_authorized" in d else None),
                    restricted=False in flags)
        names = ("decision", "scope")
        if amendment:
            _experience_require("decision" not in d and "execution_authorized" in d
                                and "current_recommended_candidate" in d)
            target = _experience_clean(d["supersedes_interpretation_of"])
            corrections[p.name] = target
            names = ("candidate_status", "actual_case_status", "previous_preparation_candidate")
            _experience_require(all(n in d for n in names))
        detail = {n: _experience_clean(d[n]) for n in (*names, "block_reason", "reentry_condition",
                  "scope_limitation") if n in d}
        if amendment:
            value = d["current_recommended_candidate"]
            detail["current_recommended_candidate"] = None if value is None else _experience_clean(value)
        refs = []
        for ref in d.get("references", []):
            _experience_require(isinstance(ref, dict) and set(ref) == {"path", "sha256"}
                                and re.fullmatch("[a-f0-9]{64}", ref["sha256"]))
            # Only lexical terms, never resolve, print or open a referenced path.
            parts = Path(_experience_clean(ref["path"])).parts
            _experience_require(".." not in parts)
            refs.extend(x for x in parts[-3:] if not x.startswith("."))
        journals[p] = (p, meta, detail, [detail[n] for n in names if n in detail], refs, raw)

    by_name = {p.name: row for p, row in journals.items()}
    unresolved = False
    for name, target in corrections.items():
        seen = {name}
        while target in by_name:
            _experience_require(target not in seen)
            seen.add(target)
            by_name[target][1]["correction"] = "superseded"
            if target not in corrections:
                break
            target = corrections[target]
        else:
            unresolved = True
    for row in journals.values():
        if unresolved:
            row[1].setdefault("correction", "unresolved")
        yield row


def _history_view(root, tokens, stamp, before, records, candidates, sources, issues, inspect, pool=None):
    counts = Counter()
    states = dict(lesson="skipped", decision="skipped")
    out = dict(version=1, review_required=True, can_apply=False, sources=states,
               issues=counts, matches=[], omitted=0)
    docs, rows, fingerprints = [], {}, []
    for kind in states:
        if not tokens:
            continue
        try:
            _experience_require(before[kind] is not None)
            if kind == "lesson":
                _experience_require(sources[kind] in ("found", "no_match"))
                batch = list(_history_lessons(records))
            else:
                _experience_require(sources[kind] != "unavailable" and
                                    issues["unsupported"] == len(candidates) and
                                    not (set(issues) - {"unsupported", "lesson_invalid", "wip_mismatch",
                                                        "wip_unavailable", "verification_unverified"}))
                batch = list(_history_decisions(candidates))
            _experience_require(before[kind] == _history_snapshot(root, kind))
        except Exception:
            states[kind] = "incomplete"
            counts[kind + "_invalid"] += 1
            continue
        states[kind] = "no_match"
        for path, meta, detail, primary, refs, raw in batch:
            fingerprints.append((path.name, _record_digest(raw)))
            core = set(_experience_terms(" ".join(primary)))
            auxiliary = set(_experience_terms(" ".join(refs))) - core
            hit = tokens & (core | auxiliary)
            # A single general English word is not an identifier.
            identifier = any(re.fullmatch(r"(?=.*[a-z])(?=.*[0-9])[a-z0-9]{3,}", t)
                             for t in hit & core)
            if len(hit) < 2 and not identifier:
                continue
            states[kind] = "found"
            rows[path] = (meta, detail, len(hit & core))
            docs.append((path, " ".join(sorted(core | auxiliary))))
    ranked = _bm25_scores(" ".join(sorted(tokens)), docs)
    ranked.sort(key=lambda row: (-rows[row[1]][2], -row[0], row[1].name))
    out["omitted"] = max(0, len(ranked)-2)
    digest = _record_digest(["history-v1", stamp, before, fingerprints, states,
                             [p.name for _, p, _ in ranked]])
    if pool is not None:
        for _, path, _ in ranked:
            meta, detail, strength = rows[path]
            pool.append((dict(meta, match="terms" if strength else "reference"),
                         _record_digest([digest, path.name]), detail))
    for _, path, _ in ranked[:2]:
        meta, detail, strength = rows[path]
        key = _record_digest([digest, meta["kind"], path.name])
        out["matches"].append(dict(meta, key=key, match="terms" if strength else "reference"))
        if inspect == key:
            out["untrusted_detail"] = detail
    return out


_FOCUS_COMMON = set("먼저 위험 이후 가격 독립 같은 실행 확인 이슈 변경 필요 사용 처리 기존 현재 관련 다시 추가 문제 작업 이전 방법 요청 대상 내용 진행 검토 오류 발생 결과 일반 forward 에서 으로 실제 않은 최종 잘못된 정리 포함 함께 여부 직접 관련된 해줘 지금 after before check policy scope report status review issue existing change".split())


# Search-only equivalences. Do not expand validation, approval or duplicate evidence.
_FOCUS_EQUIVALENTS = (
    "임시 temp temporary", "파일 file files", "임시파일 tempfile mktemp", "인라인 inline",
    "병렬 동시 동시에 parallel", "동적 dynamic", "복사 copy", "데이터 data 자료",
    "테스트 test tests", "하위 nested", "폴더 directory folder", "커밋 commit",
    "제한 limit limits", "재시도 retry retries", "요청 request requests", "길이 length",
    "형식 format formats", "이벤트 event events", "자료형 type types", "식별자 identifier identifiers",
    "수집 collection", "직렬화 serialized serialization", "명령줄 cli", "인자 argument arguments argv",
    "자격 적합성 qualification", "고정 frozen", "내부 internal", "응답 response",
    "사용자 user", "호스트 host", "주소 url", "문서 document documents", "지침 instruction instructions",
    "합성 synthetic", "실험 experiment", "출력 output", "보류 abstention", "유효성 validity",
    "미상 unknown", "메시지 message", "종료 terminal exit", "증빙 receipt receipts",
    "공개 publication", "관측 observation observed", "호출 call calls", "시도 attempt attempts attempted",
    "프로세스 process", "하위프로세스 subprocess", "스냅샷 snapshot", "주가 stock", "컬럼 column columns",
    "상위 upstream", "표본 sample samples sampling", "평가 evaluation", "중복 duplicate duplicates",
    "맥 맥북 맥오에스 macos darwin", "윈도우 windows", "시간대 timezone",
    "캐시 cache", "잠금 lock", "스테이징 staging",
    "배포 deploy deployed", "설치 install", "동기화 sync", "템플릿 template templates",
    "모듈 module", "가져오기 import", "확장자 suffix",
    "결제 payment", "시각 시간", "승인 approval",
    "인증 authentication", "경로 path", "의존성 dependency dependencies",
)
_FOCUS_ALIAS = {word: group.split()[0] for group in _FOCUS_EQUIVALENTS for word in group.split()}


def _focus_terms(text):
    words = set(_experience_terms(text))
    for raw in re.findall(r"[가-힣]+", unicodedata.normalize("NFKC", text)):
        stem = re.sub(r"(?:에서는|에서|에는|으로|하면|하고|되는|되지|된|할|한|할때|을|를|이|가|에|의|와|과|은|는)$", "", raw)
        if stem in _FOCUS_ALIAS:
            words.discard(raw)
            words.add(stem)
    return {_FOCUS_ALIAS.get(w, w) for w in words if w not in _FOCUS_COMMON}


def _focus_reviewable(meta, detail):
    if (meta.get("shared_scope") or meta.get("status") in ("unverified", "stale")
            or meta.get("correction") or meta.get("restricted") or meta.get("execution_prohibited")
            or meta["kind"] == "amendment" or any(k in detail for k in
                ("block_reason", "reentry_condition", "scope_limitation"))):
        return False
    return True


# Scope is useful for retrieval, but a name alone does not describe a failure.
# Keep known product phrases explicit: title case also occurs in "Rate Limit".
_FOCUS_PRODUCT = re.compile(
    r"(?<![a-z0-9_])(?:ai[\s_-]+agent|order[\s_-]+manager|market[\s_-]+reasoning[\s_-]+engine)(?![a-z0-9_])",
    re.I,
)
_FOCUS_FILE = re.compile(
    r"(?<![\w-])(?:[\w.-]+/)*([\w-]+)(?:\.[\w-]+)*"
    r"\.(?:[cm]?[jt]sx?|py|java|kt|swift|go|rs|vue|css|json|md|sh)(?![a-zA-Z0-9_])",
    re.I,
)
_FOCUS_SYMPTOM = re.compile(
    r"(?<![가-힣])(?:새\s+결과|결과\s+이동|타이핑\s+종료)"
    r"(?=(?:에서|으로|이|가|을|를|은|는|에|의|와|과|후)?(?:[^가-힣]|$))"
)
_FOCUS_UI = {"버튼", "화면", "영역", "컴포넌트", "패널", "입력창"}
_FOCUS_STYLE = {"색상", "배경색", "폰트", "글꼴", "스타일", "테두리"}


def _focus_phrases(text):
    return {" ".join(m.group().split()) for m in _FOCUS_SYMPTOM.finditer(text)}


def _focus_products(text):
    return {re.sub(r"[\s_-]+", " ", m.group().casefold()) for m in _FOCUS_PRODUCT.finditer(text)}


_LOAD_SIGNAL = re.compile(
    r"초기\s*(?:로[드딩]|요청|성능|지연)|(?:원격\s*모듈|에디터|번들|스크립트|JS).{0,16}(?:로[드딩]|전송|요청|다운로드|불러|의존|용량|느려|느림)|"
    r"(?:로[드딩]|전송량|번들|차단\s*시간).{0,12}(?:늘|느|지연|증가|줄|크기|개선)|(?:불필요|과도).{0,16}(?:번들|로[드딩]|전송)|메인\s*스레드\s*차단",
    re.I,
)


_TRANSFER_WORDS = re.compile(r"내려\s*(?:받|오|와|온)|딸려\s*(?:오|와|온)|같이\s*받아|다운\s*받|가져오|불러오")
_LOAD_FAILURE = re.compile(
    r"(?<!\d)(?:40[01349]|5\d\d)(?!\d|\s*(?i:ms|kb|mb|gb))|권한|인증|접근\s*거부|실패|오류|에러|안\s*(?:열|뜨|보|되)|타임아웃|timeout|forbidden",
    re.I,
)
_LOAD_ASSET = re.compile(r"이미지|썸네일|폰트|동영상|아이콘|사진|image|font|video", re.I)


def _load_compatible(symptom, query):
    if not _LOAD_SIGNAL.search(symptom):
        return True
    if _LOAD_FAILURE.search(query) and not _LOAD_FAILURE.search(symptom):
        return False
    if _LOAD_ASSET.search(query) and not _LOAD_ASSET.search(symptom):
        return False
    if _LOAD_SIGNAL.search(query):
        return True
    # A transfer verb is a symptom only when the requested resource also matches.
    resource = re.compile(r"에디터|editor|번들|스크립트|원격\s*모듈|\bjs\b", re.I)
    return bool(_TRANSFER_WORDS.search(query) and resource.search(query) and resource.search(symptom))


def _linked_review(root, identity, records):
    """Only expose a validated reference and current comparison, never note content."""
    check = _experience_require
    targets = [
        (p, b)
        for p, (b, _, retired) in records.items()
        if not retired and _record_digest([p.name, b]) == identity
    ]
    if not targets:
        return None
    target, body = targets[0]
    area = root / _CAPTURE_DIR
    try:
        check(area.resolve() == area and (not area.exists() or area.is_dir()))
        links = []
        for file in area.glob("link-*.json"):
            row = _capture_read(file)
            if row["target"] != target.relative_to(root).as_posix():
                continue
            op = row["job"]["operation_id"]
            check(re.fullmatch("[0-9a-f]{64}", op) and file.name == "link-" + op + ".json")
            check(row["version"] == 1 and row["project"] == _record_digest(str(root)))
            check(row["job"] == _capture_read(area / ("job-" + op + ".json")))
            check(
                row["job"]["destination"] == row["target"]
                and row["sha256"] == hashlib.sha256(body.encode()).hexdigest()
            )
            proof = row["proof"]
            check(re.fullmatch("note:[0-9a-f]{32}", proof["ref"]))
            snap = _experience_snapshots(root)
            (resolved,) = snap.resolve_many([proof])
            view = resolved["view"]
            # Recheck the same binding required when the experience was captured.
            fields = records[target][1]
            check(view["target"] == fields["symptom"] and view["action"] == fields["rule"])
            check(view["source"] == "agent_observed" and view["environment"] != "unknown")
            check(resolved["next"] == "check_environment" and view["result"] == "passed")
            check(set(view["paths"]) == set(row["files"]) and view["files_since_record"] == "unchanged")
            check(all(_fingerprint(root, p) == v for p, v in row["files"].items()))
            links.append(
                dict(ref=proof["ref"], files="unchanged", next="check_environment", can_apply=False)
            )
        check(len(links) <= 1)
        return links[0] if links else None
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, OSError, RuntimeError):
        return dict(next="recheck", can_apply=False)


def _inspect_record(out, root, meta, key, detail, records):
    out["untrusted_detail"] = detail
    if meta["kind"] == "lesson" and records:
        review = _linked_review(root, key, records)
        if review is not None:
            out["verification_review"] = review


def _focus_score(query, paths, meta, detail):
    """Score only primary fields. Preserve raw symbol boundaries before tokenization."""
    if meta.get("match") == "reference":
        return None
    text = " ".join(
        str(detail.get(k, "")) for k in ("title", "symptom", "tags", "decision", "scope", "reason")
    )

    def symbols(s):
        return {
            t.casefold()
            for t in re.findall(r"[\w]+", unicodedata.normalize("NFKC", s))
            if len(t) >= 4
            and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]+", t)
            and ("_" in t or re.search(r"[a-z][A-Z]|[A-Za-z]\d", t))
        }

    def codes(value):
        return set(re.findall(r"(?<![A-Za-z0-9_])[A-Z]{2,8}\d{3,8}(?![A-Za-z0-9_])", value))

    query, text = (unicodedata.normalize("NFKC", value) for value in (query, text))
    original_query = query
    stems = {unicodedata.normalize("NFKC", Path(p).stem).casefold() for p in paths}
    stems.update(m[1].casefold() for m in _FOCUS_FILE.finditer(query))
    query = _FOCUS_FILE.sub(" ", query)
    product = _focus_products(query) & _focus_products(text)
    query, text = _FOCUS_PRODUCT.sub(" ", query), _FOCUS_PRODUCT.sub(" ", text)
    shared = symbols(query) & symbols(text)
    # Only an explicitly typed identifier can be exact. A component mentioned
    # in a longer request is context, not evidence of the requested behaviour.
    components = {w.casefold() for w in re.findall(r"\b[A-Z][a-z]+(?:[A-Z][a-z]+)+\b", query)}
    scoped = (stems | shared) & {w.casefold() for w in re.findall(r"[A-Za-z0-9_]+", text)}
    exact = (shared - components) | (codes(query) & codes(text))
    if query.strip().casefold() in shared and not query.strip().endswith(("Panel", "Drawer", "View")):
        exact.add(query.strip().casefold())
    # Explicit identifier-only lookups remain available, including compound queries.
    # In prose it provides scope, never the symptom itself.
    explicit = original_query.split()
    report = re.fullmatch(r"([A-Z]{2,8}\d{3,8})[이가]\s*발생(?:합니다|했습니다|해요|했어요)[.!]?", original_query.strip())
    if report and report[1] in codes(text):
        return (3, 1)
    if (
        exact
        and explicit
        and all(word.casefold() in shared or (word.isupper() and word in text.split()) for word in explicit)
    ):
        return (3, len(exact))
    if exact:
        query = re.sub(r"[A-Za-z_][A-Za-z0-9_]*", lambda m: " " if m[0].casefold() in shared else m[0], query)
    # A shared UI surface does not explain an unrelated fault.
    symptom = detail.get("symptom") or ""
    if not _load_compatible(symptom, original_query):
        return None
    terms = _focus_terms(query)
    hit = terms & _focus_terms(text)
    path_match = bool(set(paths).intersection(detail.get("paths", [])))
    if terms & _FOCUS_STYLE and not hit & _FOCUS_STYLE:
        return None
    if _LOAD_SIGNAL.search(symptom) and _TRANSFER_WORDS.search(original_query):
        # Require both the transfer behaviour and a shared resource.
        resources = re.compile(r"에디터|editor|번들|스크립트|원격 모듈|javascript", re.I)

        def subjects(value):
            return {w.casefold().replace("editor", "에디터") for w in resources.findall(value)}

        if subjects(original_query) & subjects(symptom):
            return (2 if scoped or product or path_match else 1, len(hit))
    phrases = _focus_phrases(query) & _focus_phrases(text)
    if phrases:
        return (2 if path_match or scoped or product else 1, len(phrases) + len(hit - _FOCUS_UI))
    # Count independent clues, not multiple parts of one composite identifier.
    def independent(s):
        words = set()
        for raw in re.findall(r"\w+", unicodedata.normalize("NFKC", s)):
            parts = _focus_terms(raw)
            if len(parts) == 1 and "_" not in raw and not re.search(r"[a-z][A-Z]", raw):
                words.update(parts & hit)
        return words
    strong = independent(query) & independent(text)

    anchors = independent(" ".join(str(detail.get(k, "")) for k in ("title", "tags", "decision")))
    weak = {"파일", "데이터", "테스트", "경로", "요청", "형식", "사용자", "시각", "시도", "제한", "출력", "호출", "상위", "하위", "임시"}
    if not strong - weak - _FOCUS_UI:
        return None
    if path_match or scoped:
        return (2, len(strong))
    if len(strong) >= 2 and (product or any(re.fullmatch(r"[a-z][a-z0-9]{2,}", w) for w in strong)
                             or (strong & anchors and any(len(w) >= 3 for w in strong))
                             or len(strong & anchors) >= 2):
        return (1, len(strong))
    return None


def _focus_view(result, args, paths, stamp, ranked, historical, root=None, records=None):
    _experience_require(not args.wip)
    query = args.query or ""
    choices = []
    excluded = 0
    for origin, group in (("regular", ranked), ("history", historical)):
        for meta, key, detail in group:
            score = _focus_score(query, paths, meta, detail)
            if score and not _focus_reviewable(meta, detail):
                excluded += 1
            elif score:
                choices.append((score, origin, meta, key, detail))
    choices.sort(key=lambda item: item[0], reverse=True)
    tie = len(choices) > 1 and choices[0][0] == choices[1][0]
    selected = bool(choices) and not tie
    result["matches"] = []
    result["omitted"] = len(ranked)
    if "history" in result:
        result["history"].update(matches=[], omitted=len(historical))
    state = "ambiguous" if tie else "selected" if selected else "suppressed" if ranked or historical else "no_match"
    result["focus"] = dict(version=1, state=state, can_apply=False,
                           excluded_by_trust=excluded,
                           candidate_status="found" if ranked or historical else "no_match",
                           recommendation="review" if selected else "none",
                           considered=len(ranked)+len(historical))
    if selected:
        score, origin, meta, identity, detail = choices[0]
        key = _record_digest(["focus-v1", stamp, args.query, args.history,
                              historical, origin, identity])
        out = result if origin == "regular" else result["history"]
        out["matches"].append(dict(meta, key=key))
        out["omitted"] -= 1
        if (args.inspect if origin == "regular" else getattr(args, "inspect_history", None)) == key:
            _inspect_record(out, root, meta, identity, detail, records)
    if args.inspect is not None or getattr(args, "inspect_history", None) is not None:
        _experience_require(selected and "untrusted_detail" in out)
    return result


def _experience_recall(root, args):
    paths = _experience_scope(root, args.path)
    tokens = set(_experience_terms(_experience_clean(args.query))) if args.query else set(_experience_terms(" ".join(Path(p).stem for p in paths)))
    if getattr(args, "focus", False):
        clues = " ".join([args.query or "", *(Path(p).stem for p in paths)])
        canonical = _focus_terms(clues)
        tokens.update(w for w, key in _FOCUS_ALIAS.items() if key in canonical and len(w) > 1)
        tokens.update(_experience_terms(clues))
    _experience_require((args.task == "resume") == bool(args.wip))
    issues, sources = Counter(), dict.fromkeys(("lesson", "decision", "wip", "verification"), "skipped")
    lessons, direct, refs, rows, active, counts = [], [], [], {}, {}, {}
    inspect_history = getattr(args, "inspect_history", None)
    extended = getattr(args, "history", False) or inspect_history is not None
    before = {k: _history_snapshot(root, k) for k in ("lesson", "decision")} if extended and tokens else {}
    candidates, records = set(), {}
    legacy_skipped = 0
    if tokens:
        try:
            records = _experience_lesson_inventory(root)
            legacy_skipped = sum(not f["rule"] and not marker for _, f, marker in records.values())
            lessons = _experience_rank_lessons(records, tokens)
            sources["lesson"] = "found" if lessons else "no_match"
        except (ValueError, OSError, RuntimeError, TypeError):
            sources["lesson"] = "incomplete"
            issues["lesson_invalid"] += 1
    if paths or tokens or args.wip:
        try:
            rows, active, counts = _experience_decisions(root, paths, tokens, issues, candidates if extended else None)
            if not paths and not tokens:
                rows.clear()
            if issues.keys() - {"lesson_invalid"}:
                rows.clear()
                active.clear()
                sources["decision"] = "incomplete"
            else:
                sources["decision"] = "found" if rows else "no_match"
        except (OSError, ValueError, RuntimeError):
            sources["decision"] = "unavailable"
            issues["decision_unavailable"] += 1
    if args.wip:
        try:
            memo = _experience_selected_wip(root, args.wip)
            direct = _experience_linked(root, memo, active, counts, issues)
            for key in memo.get("decision_ids", []):
                rows.pop(key, None)
            sources["wip"] = "incomplete" if issues["wip_mismatch"] else ("found" if direct else "no_match")
            if any(k.startswith("verification_") for k in memo):
                try:
                    refs = _experience_verification(root, memo, issues)
                    sources["verification"] = ("incomplete" if len(refs) != len(memo["verification_refs"])
                                               else "found")
                except Exception:
                    sources["verification"] = "incomplete"
                    issues["verification_unverified"] += 1
        except Exception:
            rows.clear()
            sources["wip"] = "unavailable"
            issues["wip_unavailable"] += 1
    groups = [direct, refs, list(rows.values()), lessons]
    if args.task == "bug":
        groups.reverse()
    ranked = list(_experience_weave(groups))
    shared = any(meta.get("shared_scope") for meta, _, _ in ranked)
    status = "found" if ranked else "no_match"
    if issues:
        status = "unavailable" if set(sources.values()) <= {"unavailable", "skipped"} else "incomplete"
    # Bind even omitted conflicts and the current bytes of every associated path.
    files = {n for _, _, row in ranked for n in row.get("paths", [])} | set(paths)
    current = {}
    for name in sorted(files):
        try:
            current[name] = _fingerprint(root, name)
        except (OSError, ValueError, RuntimeError):
            current[name] = None
    stamp = _record_digest([str(root), args.task, args.wip, paths, sorted(tokens), current, sources, issues, ranked])
    result = dict(version=1, status=status, legacy_skipped=legacy_skipped, sources=sources, issues=issues, shared_scope=shared,
                  review_required=True, matches=[], omitted=max(0, len(ranked)-3))
    if getattr(args, "focus", False):
        pool = []
        if extended:
            result["history"] = _history_view(root, tokens, stamp, before, records, candidates, sources, issues, None, pool)
        return _focus_view(result, args, paths, stamp, ranked, pool, root, records)
    for meta, key, record in ranked[:3]:
        handle = _record_digest([stamp, meta["kind"], key])
        result["matches"].append(dict(meta, key=handle))
        if args.inspect == handle:
            _inspect_record(result, root, meta, key, record, records)
    _experience_require(args.inspect is None or "untrusted_detail" in result)
    if extended:
        result["history"] = _history_view(root, tokens, stamp, before, records, candidates, sources, issues, inspect_history)
        _experience_require(inspect_history is None or "untrusted_detail" in result["history"])
    return result


def _experience_normalize(text):
    return "".join(re.findall(r"\w+", unicodedata.normalize("NFKC", text).casefold())).replace("_", "")


def _experience_similar(a, b):
    a, b = _experience_normalize(a), _experience_normalize(b)
    return bool(a and b and (a == b or SequenceMatcher(None, a[:2048], b[:2048]).ratio() >= .82))


def _experience_evidence(root, data, paths, pending=None):
    started = datetime.fromisoformat(data["started"])
    _experience_require(data["unresolved"] is False and started.tzinfo is not None)
    if pending is not None:
        view, row = pending
        ref = None
        snap = _experience_snapshots(root)
        created = datetime.now(timezone.utc)
        _experience_require(started <= datetime.fromisoformat(view["observed_at"].replace("Z","+00:00")) <= created)
        _experience_require(set(view["paths"]) == set(paths))
    else:
        ref = data["ref"]
        _experience_require(ref.startswith("note:"))
        snap = _experience_snapshots(root)
        row = snap.snapshot(ref)
        result, = snap.resolve_many([row])
        view = result["view"]
        _experience_require(result["next"] == "check_environment" and view["result"] == "passed"
                and view["files_since_record"] == "unchanged" and set(view["paths"]) == set(paths))
        note = snap.notes.notes[ref[5:]]
        created = datetime.fromisoformat(note["created_at"])
        _experience_require(started <= created <= datetime.now(timezone.utc))
        _experience_require(view["source"] == "agent_observed" and view["environment"] != "unknown")
        _experience_require(not note["report"].get("supersedes"))
        if "observed_at" in view:
            _experience_require(started <= datetime.fromisoformat(view["observed_at"]) <= created)
    # The passing observation describes the fix. A surprising pre-fix
    # observation must not be mistaken for that final passing result.
    subject = set(_experience_terms(" ".join(data.get(k, "") for k in ("title", "symptom", "basis", "rule"))))
    target = set(_experience_terms(view["target"] + " " + view["action"]))
    expected = set(_experience_terms(data.get("expected", data.get("basis", data.get("rule", "")))))
    outcome = set(_experience_terms(view["expected"] + " " + view["observed"]))
    linked = subject & target
    if not linked and data["reason"] == "prevention" and data["kind"] == "lesson":
        # A command-style target can name the file rather than the behavior.
        # Require the exact file and two independent expected-result terms.
        named = set(view["target"].split())
        anchors = subject & set(_experience_terms(view["expected"])) & set(_experience_terms(data["prevented"]))
        linked = (bool(named.intersection(paths))
                  and len({term for term in anchors if term.isalpha() and term not in target}) >= 2)
    _experience_require(linked and expected & (outcome if data["reason"] == "unexpected" else outcome | target))
    if data["reason"] != "repeat":
        return row
    # Separate failed observations must precede the passing check. Replayed
    # copies of one observation cannot establish recurrence.
    prior = [data["first"], data["second"]]
    _experience_require(all(r.startswith("note:") and r != ref for r in prior))
    previous = [snap.snapshot(r) for r in prior]
    results = snap.resolve_many(previous + ([row] if pending is None else []))
    if pending is None:
        _experience_require(results[-1]["next"] == "check_environment")
    events = set()
    for old, item in zip(prior, results):
        report = snap.notes.notes[old[5:]]
        v = item["view"]
        _experience_require(v["result"] == "failed" and v["source"] == "agent_observed"
                            and v["target"] == view["target"] and v["action"] == view["action"]
                            and set(v["paths"]) == set(paths) and not report["report"].get("supersedes")
                            and datetime.fromisoformat(report["created_at"]) < created)
        _experience_require(set(_experience_terms(data.get("cause", data.get("basis", ""))))
                            & set(_experience_terms(v["observed"])))
        events.add(tuple(v.get(k) for k in ("observed", "observed_at", "evidence_ref")))
    _experience_require(len(events) == 2)
    return [*previous, row]


def _experience_candidate(root, data, pending=None):
    kind, reason = data["kind"], data["reason"]
    reasons = dict(repeat=("first", "second"), choice=("alternative", "basis"),
                   unexpected=("expected", "observed"), prevention=("risk", "prevented"))
    fields = dict(lesson=("symptom", "cause", "rule", "verify", "tags"),
                  decision=("id", "source", "basis", "alternative", "revisit"))
    common = {"kind", "title", "reason", "started", "ref", "reusable"}
    if pending is not None:
        common.remove("ref")
    required = common.union(fields[kind], reasons[reason])
    _experience_require(data.keys() == required | {"paths", "unresolved"})
    from omc_verification import sensitive
    _experience_require(all(not sensitive(data[name]) for name in required))
    for name in required:
        _experience_require(_experience_clean(data[name]) == data[name] and not data[name].startswith(("#", "```", "~~~")))
    a, b = reasons[reason]
    _experience_require(_experience_normalize(data[a]) and _experience_normalize(data[b]) and _experience_normalize(data[a]) != _experience_normalize(data[b]))
    _experience_require(reason != "choice" or kind == "decision")
    paths = _experience_scope(root, data["paths"])
    _experience_require(paths and paths == sorted(data["paths"]))
    files = {p: _fingerprint(root, p) for p in paths}
    proof = _experience_evidence(root, data, paths, pending)
    draft = {k: data[k] for k in fields[kind]}
    draft["title"] = data["title"]
    if kind == "decision":
        _decision_path(_decision_folder(root), data["id"])
        draft = dict(id=data["id"], title=data["title"], source=data["source"], path=paths,
                     reason=" / ".join(data[k] for k in ("basis", "alternative", "reusable", "revisit")))
        _experience_require(not _unsafe_decision_text(draft["reason"]))
        identity = [paths, _experience_normalize(data["basis"])]
    else:
        _experience_require(_slug(data["title"]))
        # Confirm the existing Markdown parser can round-trip every supplied field.
        parsed = _checked_lesson_fields(_TEMPLATE.format(date="preview", **draft))
        _experience_require(all(parsed[k] == v for k, v in draft.items()))
        identity = [_experience_normalize(data["symptom"]), _experience_normalize(data["rule"])]
    return draft, _record_digest([str(root), kind, identity]), files, proof


def _experience_external(path, foreign):
    """Isolate dated research journals only outside OMC decision lineages."""
    if not re.match(r"^\d{4}-?\d{2}-?\d{2}", path.name):
        return False
    raw = _read_lesson_body(path)
    if not raw:
        return False
    data = json.loads(raw, object_pairs_hook=_unique_fields)
    if not isinstance(data, dict) or data.keys() & {"files", "id", "title", "reason", "created_at", "replacement"}:
        return False
    if not isinstance(data.get("recorded_at"), str):
        return False
    journal = isinstance(data.get("decision"), str) and (
        isinstance(data.get("references"), list) or {"form_path", "form_sha256", "user_basis"} <= data.keys())
    amendment = {"supersedes_interpretation_of", "current_recommended_candidate", "execution_authorized"} <= data.keys()
    if not journal and not amendment:
        return False
    foreign[path] = raw
    return True


def _experience_inventory(root):
    lessons = _experience_lesson_inventory(root)
    folder = _decision_folder(root)
    issues = Counter()
    foreign = {}
    active = _decision_inventory(folder, issues, foreign=foreign)
    _experience_require(not issues)
    for path, record in active.items():
        if _retraction(path).exists():
            raise ValueError("decision changed")
    records = {}
    for path in sorted(folder.glob("*.json")):
        if path.name.endswith(".retracted.json") or path in foreign:
            continue
        record = _decision_record(path)
        records[path] = (record, decision_snapshot(root, record["id"]))
    return lessons, records, foreign


def _experience_duplicate(data, inventory_data, exclude=None):
    lessons, records, foreign = inventory_data
    similar = _experience_similar
    for path, raw in foreign.items():
        _experience_require(path.stem != data.get("id") and not _retraction(path).exists())
        _experience_require(not any(name in raw for name in data["paths"]))
        text = _experience_normalize(raw)
        _experience_require(not any(_experience_normalize(data[k]) in text
                                    for k in ("title", "symptom", "basis") if k in data))
    for path, (_, fields, retired) in lessons.items():
        if path == exclude:
            continue
        if similar(data["title"], fields["title"]):
            return True
        if data["kind"] == "lesson":
            matches = sum(similar(data[k], fields[k]) for k in ("symptom", "cause", "rule"))
            if matches >= 2 or (matches and (retired or not fields["cause"])):
                return True
        elif similar(data["basis"], fields["rule"]):
            return True
    for path, (row, _) in records.items():
        if path == exclude:
            continue
        if row["id"] == data.get("id") or similar(row["title"], data["title"]):
            return True
        if set(row["files"]).intersection(data["paths"]):
            basis = row["reason"].split(" / ")[0]
            if similar(basis, data.get("basis", data.get("rule"))):
                return True
            subject = set(_experience_terms(row["title"] + " " + basis))
            if subject & set(_experience_terms(data["title"] + " " + data.get("symptom", ""))):
                return True
    return False


def _experience_publish(root, data, draft, files):
    if data["kind"] == "decision":
        path = _decision_path(_decision_folder(root), draft["id"])
        _decision(root, argparse.Namespace(action="add", **draft))
        record = _decision_record(path)
        _experience_require(record["files"] == files and all(record[k] == draft[k] for k in ("id", "source", "title", "reason")))
    else:
        path = _lesson_path(root, draft["title"])
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            _experience_require(cmd_add(root, argparse.Namespace(interactive=False, **draft)) == 0)
        fields = _checked_lesson_fields(_safe_lesson(path))
        _experience_require(all(fields[k] == v for k, v in draft.items()))
    _experience_require(not _retraction(path).exists())
    return path


def _experience_proposal_check(root, args, data, pending=None):
    draft, key, files, proof = _experience_candidate(root, data, pending)
    memo = _experience_selected_wip(root, args.wip) if args.wip else {}
    work_id = getattr(args, "work_id", None)
    if work_id:
        import omc_context_save as w
        _experience_require(w._valid_ids([work_id]))
        if not args.wip and w._wip_path(root).exists():
            saved = _experience_selected_wip(root, "latest")
            if saved.get("proposed_work_id") == work_id:
                memo = saved
        if not args.wip and memo.get("proposed_key") != key and w._previous_path(w._wip_path(root)).exists():
            previous = _experience_selected_wip(root, "previous")
            if previous.get("proposed_work_id") == work_id and previous.get("proposed_key") == key:
                _experience_require(args.approve is None)
                return dict(version=1, status="duplicate")
    contents = _experience_inventory(root)
    if _experience_duplicate(data, contents) or memo.get("proposed_key") == key:
        _experience_require(args.approve is None)
        return dict(version=1, status="duplicate")
    records = [[(p.name, value) for p, value in group.items()] for group in contents]
    stamp = _record_digest([key, data, draft, files, proof, records, memo, work_id])
    if args.approve is None:
        if work_id and _record_digest([str(root), work_id, key]) in getattr(args, "seen", []):
            return dict(version=1, status="duplicate")
        result = dict(version=1, status="candidate", digest=stamp, proposed_key=key, external_count=len(contents[2]))
        if work_id:
            result["offer_key"] = _record_digest([str(root), work_id, key])
        return result
    _experience_require(stamp == args.approve)
    return draft, key, files, proof


def _experience_propose(root, args, data):
    # Canonicalize once for preview, locked recheck, publication and readback.
    if data.get("kind") == "lesson" and isinstance(data.get("tags"), list):
        tags = data["tags"]
        _experience_require(1 <= len(tags) <= 64)
        data = dict(data, tags=", ".join(_experience_clean(tag) for tag in tags))
    preview = _experience_proposal_check(root, args, data)
    if args.approve is None:
        return preview
    # Never create a state directory on preview or on a stale approval.
    from omc_state import _lock_path, _omc_lock
    lock = _lock_path(root)
    _experience_require(lock.resolve() == lock and not lock.is_symlink())
    with _omc_lock(root), _experience_writer(root):
        approved = _experience_proposal_check(root, args, data)
        _experience_require(approved == preview)
        return _experience_commit(root, data, approved)


def _experience_commit(root, data, approved):
    draft, key, files, proof = approved
    try:
        path = _experience_publish(root, data, draft, files)
        _experience_require(not _experience_duplicate(data, _experience_inventory(root), exclude=path))
        _experience_require(_experience_candidate(root, data) == (draft, key, files, proof))
    except Exception:
        return dict(version=1, status="review", review_required=True)
    return dict(version=1, status="saved")


def _experience_metrics(rows):
    """Only aggregate explicit task observations, never infer use from retrieval."""
    _experience_require(isinstance(rows, list))
    totals = Counter()
    pairs = {"irrelevant": "shown", "bad_reuse": "reused", "unnecessary": "proposed",
             "duplicate": "saved", "reused": "queried"}
    for row in rows:
        _experience_require(isinstance(row, dict))
        for key, denominator in pairs.items():
            if key not in row or denominator not in row:
                continue
            a, b = row[key], row[denominator]
            _experience_require(isinstance(a, int) and isinstance(b, int) and 0 <= a <= b)
            totals[key] += a
            totals[key + "_base"] += b
    coverage = {}
    for metric, label, base in (("bad_reuse", "reuse", "reused"), ("irrelevant", "recommendation", "shown"),
                                ("unnecessary", "proposal", "proposed")):
        judged = "judged_" + label
        available = reviewed = errors = 0
        for row in rows:
            n = row.get(base, 0)
            j = row.get(judged, n if metric in row else 0)
            e = row.get(metric, 0)
            _experience_require(all(isinstance(x, int) for x in (n,j,e)) and 0 <= e <= j <= n
                                and (not j or metric in row))
            available += n
            reviewed += j
            errors += e
        coverage[label] = reviewed / available if available else None
        totals[metric+"_base"] = reviewed
        totals[metric+"_unknown"] = available - reviewed
    return dict(version=1, status="measured", counts=totals, coverage=coverage,
                **{k + "_rate": totals[k] / totals[k + "_base"] if totals[k + "_base"] and not totals.get(k+"_unknown") else None
                   for k in pairs})


@contextlib.contextmanager
def _experience_writer(root):
    # Shared with manual writers; a read-only project directory fd leaves no lock file.
    import fcntl

    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


_CAPTURE_DIR = Path(".omc/state/experience-links")


def _capture_anchors(root, e, report, files):
    import ast
    import omc_verification as v

    check = _experience_require
    d = e["experience"]
    for field, source in (("behavior", "target"), ("action", "action")):
        value = _experience_clean(e[field])
        check(value == report[source] and len(value) >= 4 and not v.sensitive(value))
        check(bool(set(_experience_terms(value)) - _FOCUS_COMMON))
    # Require the observed behaviour and action verbatim, not a shared file or noun.
    if d["kind"] == "lesson":
        check(e["behavior"] == d["symptom"] and e["action"] == d["rule"])
    else:
        check(e["behavior"] == d["title"] and e["action"] == d["basis"])
    check(e["behavior"] != e["action"])
    check(len(d["reusable"]) >= 5 and bool(set(_experience_terms(d["reusable"])) - _FOCUS_COMMON))
    if d["reason"] == "unexpected":
        check(len(d["observed"]) >= 4 and bool(set(_experience_terms(d["observed"])) - _FOCUS_COMMON))
        check(d["expected"] == report["expected"] and d["observed"] != report["observed"])
    if d["reason"] == "prevention":
        check(d["prevented"] == report["observed"] and len(d["risk"]) >= 6)
    if d["reason"] == "choice":
        check(len(d["alternative"]) >= 5 and len(d["revisit"]) >= 5)
    for name in files:
        v.relative(name)
        check(
            not _unsafe_lesson(name)
            and not any(x.lower().startswith((".env", ".git", ".omc", ".ssh")) for x in Path(name).parts)
        )
    symbols, errors = [], []
    for group in (e["symbols"], e["errors"]):
        check(type(group) is list and len(group) <= 3)
        check(all(type(x) is list and len(x) == 2 for x in group))
        check(len(set(map(tuple, group))) == len(group))
    for name, symbol in e["symbols"]:
        check(name in files and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{2,79}", symbol))
        check(not _unsafe_lesson(symbol) and not v.sensitive(symbol))
        path = root / name
        check(path.resolve() == path and path.stat().st_size <= 512000)
        raw = path.read_bytes()
        check(hashlib.sha256(raw).hexdigest() == files[name])
        # Unsupported syntax is not evidence. Never import project modules.
        if path.suffix == ".py":
            hits = [
                node
                for node in ast.walk(ast.parse(raw.decode()))
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == symbol
            ]
            check(len(hits) == 1)
        else:
            check(path.suffix in (".js", ".ts", ".tsx", ".jsx"))
            check(not re.search(r"/\*|\x60|<!--|\\\r?\n", raw.decode()))
            pattern = (
                r"^(?:export\s+)?(?:default\s+)?(?:async\s+)?function[ \t]+"
                + re.escape(symbol)
                + r"[ \t]*\("
            )
            check(len(re.findall(pattern, raw.decode(), re.M)) == 1)
        symbols.append(dict(path=name, name=symbol, level="declared"))
    if e["errors"]:
        snap = _experience_snapshots(root)
        check(len({code for _, code in e["errors"]}) == len(e["errors"]))
        for ref, code in e["errors"]:
            check(
                ref.startswith("note:")
                and re.fullmatch(r"(?:[A-Z]{2,8}[0-9]{3,8}|ERR_[A-Z0-9_]{3,50})", code)
            )
            proof = snap.snapshot(ref)
            (resolved,) = snap.resolve_many([proof])
            failed = resolved["view"]
            check(resolved["next"] != "review_reference" and failed["result"] == "failed")
            check(not snap.notes.notes[ref[5:]]["report"].get("supersedes"))
            check(not v.sensitive(code) and not _unsafe_lesson(code))
            check(
                failed["source"] == "agent_observed" and failed["environment"] == report["environment"]
            )
            check(
                set(failed["paths"]) == set(files)
                and all(failed[k] == report[k] for k in ("target", "action"))
            )
            check(
                datetime.fromisoformat(d["started"])
                <= datetime.fromisoformat(failed["observed_at"])
                < datetime.fromisoformat(report["observed_at"])
            )
            check(re.fullmatch(re.escape(code) + r"(?:[: ].+)?", failed["observed"]))
            errors.append(dict(code=code, level="failed_before_fix", proof=proof))
    return dict(symbols=symbols, errors=errors)


def _capture_prepare(root, args, e, job=None):
    import omc_verification as v
    from omc_state import _status_read_bytes

    check = _experience_require
    new = e["scope"] == "note+experience"
    check(
        e["scope"] in ("experience", "note+experience")
        and type(e["version"]) is int
        and e["version"] == 1
    )
    check(
        set(e)
        == set("version scope experience work_id behavior action symbols errors".split())
        | ({"report"} if new else set())
    )
    check(e["work_id"] and not v.sensitive(e["work_id"]) and not _unsafe_lesson(e["work_id"]))
    d = e["experience"]
    pending = None
    if new:
        report = e["report"]
        check(len(json.dumps(report, ensure_ascii=False).encode()) <= 8192)
        preview = v.record_data(root, root / v.FOLDER, _status_read_bytes, report, preview=True)
        pending = (report, preview)
    else:
        check(d["ref"].startswith("note:"))
        report = v.load_note(root, d["ref"][5:], _status_read_bytes)["report"]
    opt = argparse.Namespace(work_id=e["work_id"], approve=None, wip=None, seen=args.seen)
    candidate = _experience_proposal_check(root, opt, d, pending)
    if candidate["status"] != "candidate":
        return candidate
    draft, key, files, proof = _experience_candidate(root, d, pending)
    anchors = _capture_anchors(root, e, report, files)
    if d["kind"] == "decision":
        check(decision_reference_safe(d["id"]))
        target = _decision_path(_decision_folder(root), d["id"])
    else:
        target = (
            root / _LESSONS_DIR / ((job["date"] if job else datetime.now().strftime("%Y-%m-%d")) + "-" + _slug(d["title"]) + ".md")
        )
    check(
        target.resolve() == target
        and not os.path.lexists(target)
        and not os.path.lexists(_retraction(target))
    )
    check(len(target.name.encode()) <= 240 and len(json.dumps(e, ensure_ascii=False).encode()) <= 6000)
    dest = target.relative_to(root).as_posix()
    stamp = _record_digest(["capture-v1", str(root), e, candidate, anchors, files, proof, dest])
    return dict(
        status="candidate",
        digest=stamp,
        offer_key=candidate["offer_key"],
        scope=e["scope"],
        destination=dest,
        fields=e,
        files=files,
        anchors=anchors,
        support_only=[[a["path"], a["name"]] for a in anchors["symbols"] if a["level"] == "declared"],
        verified_symbols=[],
        observation=pending[1]["digest"] if pending else None,
    )


def _capture_private(root, target):
    import omc_verification as v
    from omc_state import _status_git, _status_git_env

    folder = target.parent
    _experience_require(folder.resolve() == folder and not target.is_symlink())
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    rules = folder / ".gitignore"
    _experience_require(not rules.is_symlink())
    if target.suffix == ".json":
        _protect_decision_files(folder)
        _experience_require(v.git_private(root, [target.name], area=folder.relative_to(root)))
    else:
        if not rules.exists():
            with rules.open("x") as f:
                f.write("/*.md\n/.gitignore\n")
        env = _status_git_env()
        _experience_require(env is not None)
        env["LC_ALL"] = "C"
        repo = _status_git(root, env, "rev-parse", "--is-inside-work-tree")
        if repo.returncode:
            _experience_require(
                not os.path.lexists(root / ".git")
                and repo.stderr.startswith(b"fatal: not a git repository")
                and "/*.md" in rules.read_text().splitlines()
            )
        else:
            name = target.relative_to(root).as_posix()
            _experience_require(_status_git(root, env, "check-ignore", "-q", "--", name).returncode == 0)


def _capture_read(path):
    _experience_require(path.resolve() == path and path.is_file() and path.stat().st_size <= 65536)
    return json.loads(path.read_text(), object_pairs_hook=_unique_fields)


def _capture_payload(root, d, job, anchors):
    target = root / job["destination"]
    draft, key, files, proof = _experience_candidate(root, d)
    body = _capture_body(d, draft, files, target, job)
    data = dict(
        version=1,
        job=job,
        project=_record_digest(str(root)),
        proof=proof,
        target=job["destination"],
        sha256=hashlib.sha256(body.encode()).hexdigest(),
        files=files,
        proposed_key=key,
        **anchors
    )
    return body, data, (draft, key, files, proof)


def _capture_write(root, args, e, prepared, journal, job):
    import omc_verification as v
    from omc_state import _status_read_bytes

    check = _experience_require
    target = root / prepared["destination"]
    link = journal.with_name("link-" + job["operation_id"] + ".json")
    for path in (journal, link, target):
        _capture_private(root, path)
    if not journal.exists():
        _publish_json(journal, job)
    check(_capture_read(journal) == job)
    d = dict(e["experience"])
    if "report" in e:
        key = job["note_id"]
        note = root / v.FOLDER / (key + ".json")
        if not os.path.lexists(note):
            result = v.record_data(
                root,
                note.parent,
                _status_read_bytes,
                e["report"],
                expect=prepared["observation"],
                reserved=key,
            )
            check(result["status"] == "recorded")
        _capture_private(root, note)
        saved = v.load_note(root, key, _status_read_bytes)
        check(saved["report"] == e["report"] and saved["files"] == prepared["files"])
        d["ref"] = "note:" + key
    check(_capture_prepare(root, args, e, job) == prepared)
    body, data, candidate = _capture_payload(root, d, job, prepared["anchors"])
    check(data["files"] == prepared["files"])
    if not os.path.lexists(link):
        _publish_json(link, data)
    check(_capture_read(link) == data)
    check(
        _capture_prepare(root, args, e, job) == prepared
        and _experience_candidate(root, d) == candidate
    )
    _capture_private(root, target)
    # The last exclusive link is the visibility boundary for legacy readers.
    _publish_lesson(target, body, target.parent / (".add-" + secrets.token_hex(16)))
    check(target.read_bytes() == body.encode() and _capture_read(link) == data)
    if d["kind"] == "decision":
        check(_decision_record(target)["files"] == data["files"])
    check(not _experience_duplicate(d, _experience_inventory(root), exclude=target))
    check(_experience_candidate(root, d) == candidate)
    return dict(status="saved", operation_id=job["operation_id"])


def _capture_body(d, draft, files, target, job):
    check = _experience_require
    if d["kind"] == "lesson":
        body = _TEMPLATE.format(date=target.name[:10], **draft)
        check(_eligible_for_injection(body))
    else:
        obj = dict(
            id=d["id"],
            title=d["title"],
            reason=draft["reason"],
            source=d["source"],
            files=files,
            created_at=job["created_at"],
        )
        body = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
    return body


def _completion_coverage(root, work_id, plan):
    """Cross-check only the contract owned by this work. Never run a check."""
    import omc_pipeline_guard as guard
    import omc_verification as v
    from omc_edit_resume import ENV, load
    from omc_state import _status_read_bytes

    raw = _status_read_bytes(guard._state_path(root), root)
    if raw is None:
        return True
    state = v.decode_object(raw.decode())
    sid = state.get("session_id")
    if (state.get("owner_work_id") or sid) != work_id:
        return True
    required = state.get("required_checks", [])
    if not required and not state.get("contract_confirmed") and not state.get("basis_sha256"):
        return True
    if (not state.get("contract_confirmed") or not isinstance(sid, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]+", sid)
            or not isinstance(required, list) or not required
            or len(required) != len(set(required)) or not set(required).issubset(plan)):
        return False
    folder = Path(load(root)["generation"]) if os.environ.get(ENV) else None
    path = root / folder / "verification.json" if folder else root / ".omc/verification" / (sid + ".json")
    if ".." in path.parts:
        return False
    raw = _status_read_bytes(path, root)
    if raw is None:
        return False
    record = v.decode_object(raw.decode())
    return (record.get("session_id") == sid
            and not guard.approved_verification_problems(root, sid, state, record, path))


def _completion_preview(root, args, data):
    """One read-only final-answer decision. Never interpret this envelope as approval."""
    check = _experience_require
    check(args.approve is None and args.status is None and args.recover is None)
    check(set(data) == {"version", "work_id", "phase", "plan", "checks",
                        "history", "impact", "novelty", "capture"})
    check(type(data["version"]) is int and data["version"] == 1)
    e = data["capture"]
    check(data["work_id"] == e["work_id"] and isinstance(e["work_id"], str) and e["work_id"])

    def skip(reason):
        return dict(version=1, status="skipped", reason=reason)

    if data["phase"] != "complete":
        return skip("not_complete")
    if data["history"] != "none":
        return skip("previous")
    check(all(re.fullmatch("[0-9a-f]{64}", key) for key in args.seen))
    if data["novelty"] != "new":
        return skip("not_new")
    if data["impact"] not in ("investigation", "implementation"):
        return skip("low_value")

    plan, checks = data["plan"], data["checks"]
    check(type(plan) is list and type(checks) is dict and len(plan) <= 128)
    if (not plan or any(not isinstance(k, str) or not k.isprintable() or not k.strip()
                           or k != k.strip() or len(k) > 80 for k in plan)
            or len(set(plan)) != len(plan) or set(plan) != set(checks)):
        return skip("coverage")
    # Exactly one planned check delegates to capture-v1's actual report or note.
    # The other checks describe this run only. Never promote them to stored evidence.
    check(list(checks.values()).count("capture") == 1)
    started = datetime.fromisoformat(e["experience"]["started"].replace("Z", "+00:00"))
    now = datetime.now(timezone.utc)
    for item in checks.values():
        if item == "capture":
            continue
        if (type(item) is not dict or set(item) != {"result", "source", "observed_at"}
                or item["result"] != "passed" or item["source"] != "agent_observed"
                or not started <= datetime.fromisoformat(item["observed_at"].replace("Z", "+00:00")) <= now):
            return skip("coverage")

    import omc_verification as v
    work_id = e["work_id"]
    check(not v.sensitive(work_id) and not _unsafe_lesson(work_id))
    check(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", work_id))
    if not _completion_coverage(root, work_id, plan):
        return skip("coverage")
    # Keep the existing capture/WIP identifier contract and distinguish case.
    if any(ch.isupper() for ch in work_id):
        e = dict(e, work_id=_record_digest(["completion-work-v1", work_id]))

    # Suppress any previous offer for this work, even if the new draft has a
    # different key. Existing duplicate, evidence and approval checks still run.
    import omc_context_save as w
    latest = w._wip_path(root)
    for which, path in (("latest", latest), ("previous", w._previous_path(latest))):
        if os.path.lexists(path):
            memo = _experience_selected_wip(root, which)
            if memo.get("proposed_work_id") == e["work_id"] and memo.get("proposed_key"):
                return skip("previous")
    # One completion offer per project and task, even when the draft changes.
    # Regular capture keeps its per-experience key and approval digest.
    offer = _record_digest(["completion-offer-v1", str(root), work_id])
    if offer in args.seen:
        return dict(version=1, status="duplicate")
    result = _capture_prepare(root, args, e)
    if result["status"] == "candidate":
        result["offer_key"] = offer
    return result


def _capture(root, args):
    import omc_verification as v
    from omc_state import _lock_path, _omc_lock, _status_read_bytes

    completion = getattr(args, "completion", False)
    limit = 65536 if completion else 16384
    raw = sys.stdin.buffer.read(limit + 1)
    _experience_require(len(raw) <= limit)
    e = v.decode_object(raw.decode())
    if completion:
        return _completion_preview(root, args, e)
    readonly = getattr(args, "status", None) is not None
    if readonly:
        _experience_require(args.recover is None)
        args = argparse.Namespace(**dict(vars(args), approve=args.status))
    if args.approve is None:
        _experience_require(args.recover is None)
        return _capture_prepare(root, args, e)
    check = _experience_require
    check(re.fullmatch("[a-f0-9]{64}", args.approve))
    op = _record_digest(["operation-v1", str(root), args.approve, e])
    area = root / _CAPTURE_DIR
    check(area.resolve() == area and _lock_path(root).resolve() == _lock_path(root))
    journal = area / ("job-" + op + ".json")
    link = area / ("link-" + op + ".json")
    if readonly:
        check(os.path.lexists(journal))
    elif not os.path.lexists(journal):
        check(_capture_prepare(root, args, e).get("digest") == args.approve or os.path.lexists(journal))
    with contextlib.nullcontext() if readonly else _omc_lock(root), _experience_writer(root):
        retry = os.path.lexists(journal)
        check(retry or not readonly)
        state = dict(status="review", operation_id=op, stage="unknown")
        try:
            if retry:
                job = _capture_read(journal)
                check(
                    set(job)
                    == set(
                        "version operation_id approval_digest input note_id date destination created_at".split()
                    )
                )
                check(
                    job["version"] == 1
                    and datetime.fromisoformat(job["created_at"]).tzinfo == timezone.utc
                )
                check(job["operation_id"] == op and job["approval_digest"] == args.approve)
                check(job["input"] == _record_digest(e))
                check(
                    job["destination"]
                    == str(
                        _decision_path(Path(".omc/decisions"), e["experience"]["id"])
                        if e["experience"]["kind"] == "decision"
                        else Path(_LESSONS_DIR)
                        / (job["date"] + "-" + _slug(e["experience"]["title"]) + ".md")
                    )
                )
                target = root / job["destination"]
                check(target.resolve() == target and target.is_relative_to(root))
                check(re.fullmatch(r"\d{4}-\d{2}-\d{2}", job["date"]))
                check(job["note_id"] == op[:32])
                if os.path.lexists(target):
                    row = _capture_read(link)
                    check(
                        set(row)
                        == set(
                            "version job project proof target sha256 files proposed_key symbols errors".split()
                        )
                    )
                    check(row["version"] == 1 and target.stat().st_size <= 65536)
                    check(row["job"] == job and row["target"] == job["destination"])
                    check(
                        hashlib.sha256(target.read_bytes()).hexdigest() == row["sha256"]
                        and not os.path.lexists(_retraction(target))
                    )
                    d = dict(e["experience"])
                    if "report" in e:
                        d["ref"] = "note:" + job["note_id"]
                    check(not _experience_duplicate(d, _experience_inventory(root), exclude=target))
                    report = v.load_note(root, d["ref"][5:], _status_read_bytes)["report"]
                    check("report" not in e or e["report"] == report)
                    anchors = _capture_anchors(root, e, report, row["files"])
                    body, expected, _ = _capture_payload(root, d, job, anchors)
                    check(row == expected and target.read_bytes() == body.encode())
                    return dict(status="saved", operation_id=op)
            prepared = _capture_prepare(root, args, e, job if retry else None)
            check(prepared.get("digest") == args.approve)
            if retry:
                check(job["destination"] == prepared["destination"])
                stage = "prepared"
                if "report" in e and os.path.lexists(root / v.FOLDER / (op[:32] + ".json")):
                    stage = "note_only"
                if os.path.lexists(link):
                    stage = "link_ready"
                bound = []
                if "report" in e and stage != "prepared":
                    note = v.load_note(root, job["note_id"], _status_read_bytes)
                    check(note["report"] == e["report"] and note["files"] == prepared["files"])
                    bound.append(_record_digest(note))
                if stage == "link_ready":
                    current = _capture_read(link)
                    d = dict(e["experience"])
                    if "report" in e:
                        d["ref"] = "note:" + job["note_id"]
                    _, expected, _ = _capture_payload(root, d, job, prepared["anchors"])
                    check(current == expected and expected["files"] == prepared["files"])
                    bound.append(_record_digest(current))
                recovery = _record_digest(["recover-v1", job, stage, bound])
                if args.recover != recovery:
                    return dict(state, stage=stage, recovery_digest=recovery)
            else:
                check(args.recover is None)
                job = dict(
                    version=1,
                    operation_id=op,
                    approval_digest=args.approve,
                    input=_record_digest(e),
                    note_id=op[:32],
                    date=Path(prepared["destination"]).name[:10] if e["experience"]["kind"] == "lesson" else datetime.now().strftime("%Y-%m-%d"),
                    destination=prepared["destination"],
                    created_at=datetime.now(timezone.utc).isoformat(),
                )
            check(not readonly)
            return _capture_write(root, args, e, prepared, journal, job)
        except Exception:
            if not os.path.lexists(journal):
                raise
            if not retry:
                try:
                    if _capture_read(journal) == job:
                        stage = "prepared"
                        if "report" in e and os.path.lexists(root / v.FOLDER / (op[:32] + ".json")):
                            stage = "note_present"
                        if os.path.lexists(link):
                            stage = "link_present"
                        if os.path.lexists(root / job["destination"]):
                            stage = "publication_needs_review"
                        state["stage"] = stage
                except Exception:
                    pass
            return state


def _experience_command(root, args):
    if args.cmd == "capture":
        return _capture(root, args)
    if args.cmd == "experience-metrics":
        return _experience_metrics(json.load(sys.stdin, object_pairs_hook=_unique_fields))
    if args.cmd == "recall":
        return _experience_recall(root, args)
    return _experience_propose(root, args, json.load(sys.stdin, object_pairs_hook=_unique_fields))


def main() -> int:
    ap = argparse.ArgumentParser(description="OMC Compound Engineering 교훈 관리")
    ap.add_argument("--target", type=Path, default=Path.cwd())
    sub = ap.add_subparsers(dest="cmd", required=True)

    _decision_parser(sub)
    recall = sub.add_parser("recall")
    recall.add_argument("--task", required=True, choices=("bug", "design", "review", "resume"))
    recall.add_argument("--path", action="append", default=[])
    recall.add_argument("--query", default="")
    recall.add_argument("--history", action="store_true")
    recall.add_argument("--focus", action="store_true", help="One relevant candidate, never an authorization")
    inspection = recall.add_mutually_exclusive_group()
    inspection.add_argument("--inspect")
    inspection.add_argument("--inspect-history")
    recall.add_argument("--wip", choices=("latest", "previous"))
    capture = sub.add_parser("capture", help="Private evidence-bound offer v1, JSON stdin",
        description="capture-v1: stdin version=1, work_id, scope, experience, behavior=target, action, "
        "symbols=[[path,name]], errors=[[failed_note_ref,code]]. scope=note+experience includes report "
        "and omits experience.ref. scope=experience uses existing experience.ref and no report. "
        "Lesson symptom or title equals target, rule equals action. Decision title equals target, basis equals action. "
        "Use only observed values. Do not rewrite evidence to obtain a match.")
    mode = capture.add_mutually_exclusive_group()
    mode.add_argument("--approve", metavar="DIGEST")
    mode.add_argument("--status", metavar="DIGEST", help="Read-only replay of an existing operation")
    capture.add_argument("--completion", action="store_true", help=(
        "completion-v1: read-only final check. stdin {version:1,work_id,phase:complete,"
        "history:none,novelty:new,impact:investigation|implementation,plan:[check IDs],"
        "checks:{one ID:capture, other IDs:{result:passed,source:agent_observed,observed_at:ISO}},"
        "capture:original capture-v1 object}. Use the actual full plan and outcomes. "
        "Use the original work ID (1-64 ASCII letters, digits, _ or -, alphanumeric start). "
        "Use 1-128 unique printable check labels (1-80 characters, no outer spaces), "
        "one per command or gate, not per test. UTF-8 envelope limit 65536 bytes. "
        "Pass this task's prior offer_key via --seen. Only candidate.fields can be "
        "submitted to regular capture after explicit approval."))
    capture.add_argument("--recover", metavar="RECOVERY_DIGEST")
    capture.add_argument("--seen", action="append", default=[])
    propose = sub.add_parser("propose", help="Read a candidate JSON object from stdin")
    sub.add_parser("experience-metrics", help="Offline totals from an explicit JSON array on stdin")
    propose.add_argument("--work-id")
    propose.add_argument("--seen", action="append", default=[], help="Prior offer key from this task")
    propose.add_argument("--approve", metavar="DIGEST")
    propose.add_argument("--wip", choices=("latest", "previous"))
    p_add = sub.add_parser("add", help="교훈 추가")
    p_add.add_argument("--title", default="", help="교훈 제목")
    p_add.add_argument("--symptom", default="", help="증상")
    p_add.add_argument("--cause", default="", help="원인")
    p_add.add_argument("--rule", default="", help="적용된 규칙")
    p_add.add_argument("--verify", default="", help="검증 커맨드")
    p_add.add_argument("--tags", default="general", help="태그 (쉼표 구분)")
    p_add.add_argument("-i", "--interactive", action="store_true", help="대화형 입력")

    p_list = sub.add_parser("list", help="교훈 목록")
    p_list.add_argument("--tag", default=None, help="태그 필터")

    p_search = sub.add_parser("search", help="BM25 교훈 검색")
    p_search.add_argument("query", help="검색어")
    p_search.add_argument("--top", type=int, default=5, help="최대 결과 수 (기본: 5)")

    p_show = sub.add_parser("show", help="교훈 상세 출력")
    p_show.add_argument("filename", help="파일명 (부분 매칭 가능)")

    p_retract = sub.add_parser("retract", help="원문을 보존하고 검색과 추천에서 교훈을 제외")
    p_retract.add_argument("filename")
    p_retract.add_argument("--reason", required=True)
    p_retract.add_argument("--replacement", help="현재 활성 상태인 대체 교훈의 정확한 파일명")

    p_doctor = sub.add_parser("doctor", help="교훈 본문과 철회 기록의 대체 관계를 읽기 전용으로 점검")
    p_doctor.add_argument("--replacement", help="직접 참조를 조회할 대체 교훈의 정확한 .md 파일명")

    p_recent = sub.add_parser("recent", help="최근 교훈 요약 (context 주입용)")
    p_recent.add_argument("--n", type=int, default=5)

    args = ap.parse_args()
    if args.cmd in ("recall", "propose", "experience-metrics", "capture"):
        try:
            root = args.target.resolve(strict=True)
            if not root.is_dir():
                raise ValueError
            result = _experience_command(root, args)
        except Exception:
            # CLI trust boundary: never echo raw evidence, paths or broken optional imports.
            result = dict(version=1, status="blocked" if args.cmd in ("propose", "capture") else "unavailable",
                          matches=[], review_required=True)
        print(json.dumps(result, ensure_ascii=False))
        return int(result["status"] in ("incomplete", "unavailable", "blocked", "review"))
    if getattr(args, "report", False):
        report = _decision_report(args.target, args)
        print(json.dumps(report))
        return int(report["status"] in {"incomplete", "unavailable"})
    root = args.target.resolve()

    if args.cmd == "decision":
        try:
            invalid_records = []
            with _experience_writer(root) if args.action in ("add","retract") else contextlib.nullcontext():
                print(json.dumps(_decision(root, args, invalid_records), ensure_ascii=False))
            if invalid_records:
                for name in invalid_records:
                    print(f"[DECISION] 조회 불완전 — 결정 또는 철회 기록 확인 필요: {name}", file=sys.stderr)
                return 1
            return 0
        except (OSError, ValueError, RuntimeError) as error:
            print(f"[DECISION] {error}", file=sys.stderr)
            return 1
    if args.cmd == "add":
        with _experience_writer(root):
            return cmd_add(root, args)
    if args.cmd == "list":
        return cmd_list(root, args.tag)
    if args.cmd == "search":
        return cmd_search(root, args.query, args.top)
    if args.cmd == "show":
        return cmd_show(root, args.filename)
    if args.cmd == "retract":
        return cmd_retract(root, args.filename, args.reason, args.replacement)
    if args.cmd == "doctor":
        return cmd_doctor(root, args.replacement)
    if args.cmd == "recent":
        return cmd_recent(root, args.n)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
