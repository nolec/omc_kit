# Git Commit Scope Check by OMC

## Summary
Compare the files you meant to commit with what Git has staged, catch extra or missing paths, and see which files have further edits waiting outside the commit.

## What it does
- Compare your exact file list with the Git index.
- Separate missing paths from unexpected ones.
- Flag files with both staged and unstaged changes.
- Ask for exact paths when your request is ambiguous.
- Explain when Git cannot provide a reliable verdict.

## Who it's for
- **Developers sharing a working tree with an AI agent** — Catch unrelated edits before they ship. Try “Check that only src/cart.py is staged.”
- **Maintainers splitting a fix into commits** — Spot changes left out of a commit. Try “Check docs/cart guide.md and tell me if I edited it after staging.”
- **Developers renaming files** — Account for both ends of a move. Try “Check the rename from old.py to new.py. Expect exactly those two paths.”

## Description
You asked your coding agent to change one file. A leftover file from another task is already staged. Before you commit, ask Commit Guard to check the list.

### How it works
Give the agent the repository root and the exact paths you intend to commit. It runs a local check and reports MATCH, MISMATCH or UNKNOWN. If the list is unclear, it asks you to clarify. You decide what to do next.

### Frameworks & tools
Tested with Codex CLI on macOS. Uses Git and Python's standard library. No OMC installation, Git hook or paid Agensi tool is needed.

### Why this beats prompting it yourself
A status summary tells you what's there. A separate list of intended paths also catches what's missing. The included script compares the two sets the same way on every run, even when filenames contain spaces or non-English characters.

### Use cases
Check a focused bug fix, review a rename, or catch edits made after staging a file. For a rename, specify both paths. After any staging change, run the check again.

### Known limitations
A path match cannot verify the content or approve a commit. Review the staged diff separately. Git can hide working-tree changes. Use a trusted local checkout and explicit paths. No wildcard expansion, secret scanning, automatic blocking or changes to staging.

## Technical details
The agent runs a temporary Python script outside the repository. It queries the repository root and Git status, with rename detection disabled. JSON results use exit codes 0 (MATCH), 1 (MISMATCH) and 2 (UNKNOWN). A missing tool, an invalid path or an unresolved conflict calls for review. Read access to Git metadata and working-tree status is required. Paths may be visible to your agent, including untracked names. The checker makes no network requests. Your agent and marketplace may have their own network and data policies.

## See it in action
English replay of two independent requests against the same sample checkout. The staged file has additional edits in the working tree.

**Request 1** — “I want to commit only cart.py. Check the scope and leave everything untouched.”

**Result** — MISMATCH. Stop before committing. Missing from staging: `cart.py`. Unexpectedly staged: `한 글.txt`. The staged file also has unstaged edits. Check which changes belong to this task, adjust staging yourself if needed, then run the check again. No files or staging entries were changed.

**Request 2** — “What if I intended to commit only 한 글.txt?”

**Result** — MATCH for paths only. The only staged path is `한 글.txt`. The working copy also contains unstaged edits, so the staged version differs from the file you see in your editor. Pause and compare the staged and unstaged diffs. File contents and commit approval remain unverified. No changes were made.

## Compatibility note
Requires Git, Python 3.9+ and an agent with local terminal access. Tested locally with Codex CLI and Python 3.11 on macOS. Agensi MCP delivery, Claude Code, Cursor and other operating systems remain unverified.

## FAQ
**Will it stop git commit?** No. This is an on-demand check. It does not install hooks.

**Does it change my files?** The checker does not edit files, stage changes or create commits.

**What if the result is UNKNOWN?** Check the reason, correct the path or environment issue, and rerun before proceeding.
