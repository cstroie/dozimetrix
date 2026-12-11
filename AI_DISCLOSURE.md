# AI assistance

Dozimetrix is written with AI coding assistants. This file says which ones, and how their output is
checked. The table below is generated from the `Co-Authored-By` trailers in the git history by
`tools/ai_provenance.py --write`; it is not edited by hand.

<!-- provenance:begin -->
As of commit 402cefc (2026-12-11): 495 commits, 488 with an AI co-author trailer.

| Model / tool (as credited) | Commits | First | Last |
|---|---|---|---|
| Claude Opus 5.5 | 298 | 2026-11-21 | 2026-12-11 |
| Claude Sonnet 5.5 | 185 | 2026-11-22 | 2026-12-10 |
| Claude Haiku 5.5 | 3 | 2026-11-27 | 2026-11-27 |
| dependabot[bot] | 1 | 2026-12-02 | 2026-12-02 |
| Claude Code | 1 | 2026-11-27 | 2026-11-27 |
<!-- provenance:end -->

All assistants ran through **Claude Code** (Anthropic's CLI) on Linux. API model identifiers:
`claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5`. The "Claude Code" row is a commit
credited to the tool without a model name.

## Who is responsible

Every commit is authored, reviewed and pushed by the maintainer, who answers for it like any other
code. An AI trailer records assistance; it does not move responsibility.

## How AI-written changes are checked

- The same gates as any change: `ruff check`, the Python test suite on SQLite and MariaDB, and the
  browser-module tests (see `CONTRIBUTING.md`). CI must be green before merge.
- Dependencies are locked (`uv.lock`) and held back 30 days after release (`exclude-newer` in
  `pyproject.toml`). This reduces, but does not remove, the risk of a hallucinated, typosquatted or
  freshly hijacked package; a new runtime dependency also needs review (`CONTRIBUTING.md`).
- Adversarial reviews (planned, first run due January 2027): a security review and a correctness
  review of each month's changes; findings go to GitHub issues and the dates are logged in
  `docs/quality-audit.md`.

See `docs/ai-criticism.md` for the usual objections to AI-assisted projects and how this one answers them.
