"""Advisory routing and independent checks. Never selects the full CI suite."""
from functools import lru_cache
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import posixpath
import re
import shlex
import subprocess
import sys
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
GUIDES = {"README.md", "docs/operations.md", "docs/omc_quickstart.md",
          "docs/quickstart_kr.md"}
sys.path.insert(0, str(ROOT / "scripts"))
from omc_test_suite import DOC_TESTS

MARKDOWN = (".md", ".markdown", ".mdx")
# Only these fixed program/command pairs can be run, always with --help.
# Never pass example arguments or user-provided script names to a shell.
HELP = {
    "omc.py": ("prompt", "version", "setup", "scope-check", "autopilot", "orchestrate",
               "installation-registry", "skill-cohort create-v2-roster", "skill-cohort report",
               "skill-cohort record-followup", "state status", "state complete", "state compact",
               "state decision-open", "state decision-consume", "state verification record",
               "state verification find", "state verification show"),
    "omc_lesson.py": ("decision", "decision add", "decision show", "decision retract",
                      "decision search", "add", "list", "search", "capture", "recall",
                      "propose", "experience-metrics", "show", "retract", "doctor", "recent"),
    "omc_pipeline_guard.py": ("allow", "red-done", "status"),
    "omc_context_save.py": ("save", "restore", "status"),
    "omc_autopilot.py": ("new", "status", "overview"),
    "omc_cost.py": ("report",),
    "omc_quality_gate.py": ("status", "run"),
    "omc_chat.py": (), "omc_doctor.py": (), "omc_install_audit.py": (),
    "install.py": (), "omc_tdd_check.py": (),
}
DELEGATES = {"omc_verification.py", "omc_state.py", "omc_scope_check.py",
             "omc_skill_effectiveness_cohort.py", "omc_skill_effectiveness_cohort_v3.py"}
CHECK_INPUTS = {".github/docs_ci.py", ".github/workflows/omc-ci.yml",
                ".github/ci_inventory.json", "scripts/omc_test_suite.py",
                "scripts/omc_lesson.py", "scripts/omc_source_hash.py",
                "scripts/requirements-ci.txt", "scripts/requirements-plan-benchmark.txt"}
CHECK_INPUTS.update("scripts/" + name for name in set(HELP) | DELEGATES)
CHECK_INPUTS.update(selector.split("::", 1)[0] for selector in DOC_TESTS)
UNKNOWN = (True, False)


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, timeout=30)


def route(changes):
    if not changes:
        return UNKNOWN
    affected = any(path in CHECK_INPUTS or status in ("D", "T")
                   or path.lower().endswith(MARKDOWN)
                   for _, _, status, path in changes)
    only = all(path in GUIDES and old == new == "100644" and kind == "M"
               for old, new, kind, path in changes)
    return affected, only


def diff(base, head):
    raw = git("diff", "--raw", "--no-renames", "--no-ext-diff", "-z", base, head)
    fields = raw.decode().split("\0")
    if fields.pop() or len(fields) % 2:
        raise ValueError("invalid diff")
    result = []
    for meta, path in zip(fields[::2], fields[1::2]):
        old, new, _, _, status = meta[1:].split()
        result.append((old, new, status, path))
    return result


def sha(value):
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{40}", value) or not int(value, 16):
        raise ValueError("invalid commit")
    return value


def classify(event, payload, head, changed=None):
    try:
        if sha(head) != git("rev-parse", "HEAD").decode().strip():
            return UNKNOWN
        if event == "push":
            if payload["after"] != head:
                return UNKNOWN
            base = payload["before"]
            if base == "0" * 40:
                # New ref: compare with its default branch where available.
                branch = payload["repository"]["default_branch"]
                if not re.fullmatch(r"[a-zA-Z0-9_./-]+", branch):
                    return UNKNOWN
                base, = git("merge-base", "--all", "refs/remotes/origin/" + branch, head).decode().split()
            base = sha(base)
        elif event == "pull_request":
            pr = payload["pull_request"]
            base, end = sha(pr["base"]["sha"]), sha(pr["head"]["sha"])
        else:
            return UNKNOWN
        # Keep direct checks even when history is unsuitable for optimization.
        changes = diff(base, head)
        if changed is not None:
            changed.update(path for _, _, _, path in changes if path.lower().endswith(MARKDOWN))
        if git("rev-parse", "--is-shallow-repository").strip() != b"false":
            return UNKNOWN
        if event == "push":
            if payload["forced"] is not False or payload["before"] != base:
                return UNKNOWN
            if git("merge-base", "--all", base, head).decode().split() != [base]:
                return UNKNOWN
            start, end = base, head
        else:
            if git("show", "-s", "--format=%P", head).decode().split() != [base, end]:
                return UNKNOWN
            start, = git("merge-base", "--all", base, end).decode().split()
        if not changes or not diff(start, end):
            return UNKNOWN
        history = git("rev-list", "--parents", "--max-count=65", start+".."+end).decode().splitlines()
        if not history or len(history) > 64:
            return UNKNOWN
        revisions = {base, head, start, end}
        for line in history:
            commit, *parents = line.split()
            revisions.add(sha(commit))
            if not parents or len(parents) > 2:
                return UNKNOWN
            for parent in parents:
                revisions.add(sha(parent))
                changes.extend(diff(parent, commit))
        affected, only = route(changes)
        if only:
            for path in {row[3] for row in changes}:
                for rev in revisions:
                    if "\0" in git("show", rev+":"+path).decode():
                        return UNKNOWN
        return affected, only
    except (KeyError, TypeError, ValueError, subprocess.SubprocessError):
        return UNKNOWN


class References(HTMLParser):
    def __init__(self):
        super().__init__()
        self.targets = []
        self.anchors = set()
        self.heading = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "code":
            self.code = True
        if tag in ("a", "img"):
            self.targets.extend(attrs[k] for k in ("href", "src") if k in attrs)
        if attrs.get("id"):
            self.anchors.add(attrs["id"])
        if re.fullmatch("h[1-6]", tag):
            self.heading = ""

    def handle_data(self, data):
        if self.heading is not None:
            self.heading += data
        if not self.code and re.search(r"\[[^\]\n]*\](?:\(|[ \t]*\[[^\]\n]*\])", data):
            self.targets.append(None)

    code = False

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag == "code":
            self.code = False
        if self.heading is not None and re.fullmatch("h[1-6]", tag):
            base = re.sub(r"[^\w -]", "", self.heading.strip().lower()).replace(" ", "-")
            slug = base
            n = 0
            while slug in self.anchors:
                n += 1
                slug = f"{base}-{n}"
            self.anchors.add(slug)
            self.heading = None


def links(docs, tracked, changed=()):
    direct = GUIDES.union(changed)
    import markdown
    pages = {}
    for path, body in docs.items():
        refs = References()
        body = re.sub(r"(?im)^</?details[^>]*>\s*$", "", body)
        # Preserve escaped opening brackets as literals through Markdown rendering.
        body = re.sub(r"(?<!\\)\\\[", "［", body)
        refs.feed(markdown.markdown(body, extensions=["fenced_code", "tables"]))
        refs.close()
        pages[path] = refs
    failures = []
    dirs = {str(parent) for name in tracked for parent in Path(name).parents}
    for path, refs in pages.items():
        for target in refs.targets:
            try:
                if not target:
                    raise ValueError
                url = urlsplit(target)
                if url.scheme in ("https", "http", "mailto") or target.startswith("//"):
                    continue
                dest = unquote(url.path, errors="strict")
                if url.scheme or dest.startswith("/") or "\\" in dest:
                    raise ValueError
                name = posixpath.normpath(posixpath.join(posixpath.dirname(path), dest)) if dest else path
                if path not in direct and name not in GUIDES:
                    continue
                if name not in tracked and name not in dirs:
                    raise ValueError
                if url.fragment and name in pages and unquote(url.fragment, errors="strict") not in pages[name].anchors:
                    raise ValueError
            except ValueError:
                if path in direct or (target and any(Path(g).name in target for g in GUIDES)):
                    failures.append((path, target))
    return failures


@lru_cache
def help_flags(script, command):
    if script not in HELP or (command and " ".join(command) not in HELP[script]):
        raise ValueError("unreviewed help command")
    program = ROOT / "scripts" / script
    if program.resolve() != program or not program.is_file():
        raise ValueError("missing or linked CLI")
    text = subprocess.check_output(
        [sys.executable, "-B", "scripts/" + script, *command, "--help"],
        cwd=ROOT, timeout=10).decode()
    # Descriptions may mention unrelated flags. Read only option declaration lines.
    return set(re.findall(r"(?m)^\s+(?:-\w,\s+)?(--[\w-]+)\b", text)) | {"--help"}


@lru_cache
def lesson_flags(command):
    return help_flags("omc_lesson.py", command)


def argument_errors(script, words):
    if script not in HELP:
        return ["unreviewed CLI: " + script]
    args = list(words)
    if script in ("omc_lesson.py", "omc_quality_gate.py"):
        while args and (args[0] == "--target" or args[0].startswith("--target=")):
            if args[0] == "--target" and len(args) < 2:
                return ["missing --target value"]
            del args[:2 if args[0] == "--target" else 1]
    commands = [tuple(item.split()) for item in HELP[script]]
    command = max((cmd for cmd in commands if tuple(args[:len(cmd)]) == cmd),
                  key=len, default=())
    if (command and len(args) > len(command) and not args[len(command)].startswith("-")
            and any(len(cmd) > len(command) and cmd[:len(command)] == command for cmd in commands)):
        return ["unreviewed nested command: " + script]
    if not command and commands and args and not args[0].startswith("-"):
        if script == "omc.py" and not re.fullmatch(r"[a-z][\w-]*", args[0]):
            command = ("prompt",)
        else:
            return ["unreviewed subcommand: " + script]
    allowed = lesson_flags(command) if script == "omc_lesson.py" else help_flags(script, command)
    used = {w.split("=", 1)[0] for w in args if w.startswith("--") and w != "--"}
    return sorted(used - allowed)


def options(text):
    errors = []
    for script, args in re.findall(r"^[ \t]*python3[ \t]+(?:-B[ \t]+)?scripts/(\w+\.py)\b(.*)$",
                                   text.replace(chr(92) + "\n", " "), re.M):
        try:
            errors.extend(argument_errors(script, shlex.split(args, comments=True)))
        except ValueError:
            errors.append("unparsed example: " + script)
    return errors


def verify(changed=()):
    from omc_source_hash import DEPLOYED_DOCUMENTS
    tracked = set()
    for line in git("ls-files", "-s", "-z").decode().split("\0"):
        if line:
            meta, path = line.split("\t", 1)
            if meta.split()[0] in ("100644", "100755"):
                tracked.add(path)
    if not GUIDES <= tracked:
        raise SystemExit("missing or nonregular guide")
    docs = {}
    for name in sorted(tracked):
        if name.lower().endswith(MARKDOWN):
            path = ROOT / name
            if path.resolve() != path:
                raise SystemExit("unexpected symlink")
            docs[name] = path.read_text(encoding="utf8")
    print("Deployed guides outside optimization:", sorted({"docs/"+x for x in DEPLOYED_DOCUMENTS} - GUIDES))
    extra = set(changed).intersection(docs) - GUIDES
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
            print(f"Direct links: {len(GUIDES)} guides + {len(extra)} changed documents. "
                  f"CLI examples: {len(GUIDES)} guides. Inbound scan: {len(docs)} documents.",
                  file=summary)
    print(f"Direct link checks: {len(GUIDES)} guides + {len(extra)} changed documents",
          ascii(sorted(extra)))
    errors = links(docs, tracked, extra)
    for name in sorted(GUIDES):
        errors.extend((name, e) for e in options(docs[name]))
    if errors:
        raise SystemExit("Document errors: " + ascii(errors[:20]))
    print(f"Checked {len(GUIDES)} guides and inbound references from {len(docs)} documents")


if __name__ == "__main__":
    if sys.argv[1:] == ["classify"]:
        changed = set()
        affected, only = classify(os.environ["GITHUB_EVENT_NAME"],
                                  json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text()),
                                  os.environ["GITHUB_SHA"], changed)
        with (Path(os.environ["RUNNER_TEMP"]) / "omc-docs-scope.json").open("x") as scope:
            json.dump({"head": os.environ["GITHUB_SHA"], "paths": sorted(changed)}, scope)
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            for key, value in (("docs_affected", affected), ("docs_only", only)):
                print(key, value)
                print(key+"="+str(value).lower(), file=output)
    elif sys.argv[1:] == ["check"]:
        paths = []
        if os.environ.get("GITHUB_ACTIONS") == "true":
            scope = json.loads((Path(os.environ["RUNNER_TEMP"]) / "omc-docs-scope.json").read_text())
            if scope["head"] != os.environ["GITHUB_SHA"] or not isinstance(scope["paths"], list):
                raise SystemExit("invalid document scope")
            paths = scope["paths"]
        verify(paths)
    else:
        raise SystemExit("expected classify or check")
