# Common criticisms of AI-assisted projects, and the answers here

A working list. Each row names a criticism people often raise, and what in this repository answers
it, or what is still open. Update it when a reviewer raises something new.

| Criticism | Answer in this repository | Status |
|---|---|---|
| Nobody understands or reviews the code | One accountable maintainer per commit; PR checklist; monthly adversarial reviews (`AI_DISCLOSURE.md`) | reviews planned, first due 2027-01 |
| Undisclosed AI use | Every assisted commit carries a `Co-Authored-By` trailer; `AI_DISCLOSURE.md` table is generated from them | in place |
| Hallucinated or typosquatted dependencies | Eight direct runtime dependencies, all long-established; `uv.lock` with hashes; 30-day quarantine on new releases (reduces, does not remove, the risk); licence inventory checked in CI | in place |
| Licence laundering | `THIRD_PARTY_LICENSES.md` generated from installed metadata, transitive included; vendored ECharts ships its LICENSE/NOTICE | in place |
| Tests written to pass, not to check | Domain tests check against published references (e.g. SSDE in `tests/test_ssde.py`); query parity tests run the same corpus in Python and JS | partial: add mutation testing on dose maths |
| Lint/CI red, nobody notices | Was true: every CI run on main failed (ruff/pytest not installed, 144 lint errors, a JS test that never exited). Fixed on branch `quality-audit` | fixed |
| Huge, uniform commits and churn | Small commits; no mass reformat (`CONTRIBUTING.md`) | in place |
| God files | `api/app.py` is 3,300 lines, `cli.py` 1,800, `web/.../charts.js` 55 KB | open: split by router/subcommand |
| Over-commenting / comments restating code | Rule in `CONTRIBUTING.md`; leftover comment fragments are cleaned when found | ongoing |
| Inaccessible, flashy UI | No framework, no build; gzip; `:focus-visible`, ARIA roles in components; colour-blind checks pending | partial, see `docs/quality-audit.md` |
| Medical software built by a chatbot | "Not a medical device" statement in README; numbers are traceable to the source DICOM/RDSR | in place |
| Security as an afterthought | `SECURITY.md`, login throttling and hardening tests, CI permissions read-only, actions pinned by SHA | in place |
