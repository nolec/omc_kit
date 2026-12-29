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


def _decision_inventory(folder, issues, diagnostics=None, *, foreign=None):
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
            if (foreign is not None and str(exc) == "unsupported" and candidate == path
                    and path not in markers and _experience_external(path, foreign)):
                continue
            note(str(exc), candidate)
        except OSError:
            note("unreadable", candidate)
        except (ValueError, RuntimeError, OverflowError):
            note("malformed", candidate)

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


def _experience_decisions(root, paths, tokens, issues):
    active = _decision_inventory(_decision_folder(root), issues)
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


def _experience_recall(root, args):
    paths = _experience_scope(root, args.path)
    tokens = set(_experience_terms(_experience_clean(args.query))) if args.query else set(_experience_terms(" ".join(Path(p).stem for p in paths)))
    _experience_require((args.task == "resume") == bool(args.wip))
    issues, sources = Counter(), dict.fromkeys(("lesson", "decision", "wip", "verification"), "skipped")
    lessons, direct, refs, rows, active, counts = [], [], [], {}, {}, {}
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
            rows, active, counts = _experience_decisions(root, paths, tokens, issues)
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
    for meta, key, record in ranked[:3]:
        handle = _record_digest([stamp, meta["kind"], key])
        result["matches"].append(dict(meta, key=handle))
        if args.inspect == handle:
            result["untrusted_detail"] = record
    _experience_require(args.inspect is None or "untrusted_detail" in result)
    return result


def _experience_normalize(text):
    return "".join(re.findall(r"\w+", unicodedata.normalize("NFKC", text).casefold())).replace("_", "")


def _experience_similar(a, b):
    a, b = _experience_normalize(a), _experience_normalize(b)
    return bool(a and b and (a == b or SequenceMatcher(None, a[:2048], b[:2048]).ratio() >= .82))


def _experience_evidence(root, data, paths):
    started = datetime.fromisoformat(data["started"])
    _experience_require(data["unresolved"] is False and started.tzinfo is not None)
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
    results = snap.resolve_many(previous + [row])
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


def _experience_candidate(root, data):
    kind, reason = data["kind"], data["reason"]
    reasons = dict(repeat=("first", "second"), choice=("alternative", "basis"),
                   unexpected=("expected", "observed"), prevention=("risk", "prevented"))
    fields = dict(lesson=("symptom", "cause", "rule", "verify", "tags"),
                  decision=("id", "source", "basis", "alternative", "revisit"))
    common = {"kind", "title", "reason", "started", "ref", "reusable"}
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
    proof = _experience_evidence(root, data, paths)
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


def _experience_proposal_check(root, args, data):
    draft, key, files, proof = _experience_candidate(root, data)
    memo = _experience_selected_wip(root, args.wip) if args.wip else {}
    work_id = getattr(args, "work_id", None)
    if work_id:
        import omc_context_save as w
        _experience_require(w._valid_ids([work_id]))
        if not args.wip and w._wip_path(root).exists():
            saved = _experience_selected_wip(root, "latest")
            if saved.get("proposed_work_id") == work_id:
                memo = saved
    contents = _experience_inventory(root)
    if _experience_duplicate(data, contents) or memo.get("proposed_key") == key:
        _experience_require(args.approve is None)
        return dict(version=1, status="duplicate")
    records = [[(p.name, value) for p, value in group.items()] for group in contents]
    stamp = _record_digest([key, data, draft, files, proof, records, memo, work_id])
    if args.approve is None:
        return dict(version=1, status="candidate", digest=stamp, proposed_key=key, external_count=len(contents[2]))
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
    with _omc_lock(root):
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
    return dict(version=1, status="measured", counts=totals,
                **{k + "_rate": totals[k] / totals[k + "_base"] if totals[k + "_base"] else None
                   for k in pairs})


def _experience_command(root, args):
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
    recall.add_argument("--inspect")
    recall.add_argument("--wip", choices=("latest", "previous"))
    propose = sub.add_parser("propose", help="Read a candidate JSON object from stdin")
    sub.add_parser("experience-metrics", help="Offline totals from an explicit JSON array on stdin")
    propose.add_argument("--work-id")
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
    if args.cmd in ("recall", "propose", "experience-metrics"):
        try:
            root = args.target.resolve(strict=True)
            if not root.is_dir():
                raise ValueError
            result = _experience_command(root, args)
        except Exception:
            # CLI trust boundary: never echo raw evidence, paths or broken optional imports.
            result = dict(version=1, status="blocked" if args.cmd == "propose" else "unavailable",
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
