# Notes for coding agents

Dozimetrix monitors patient radiation dose. Correctness and privacy come first. Read
[CONTRIBUTING.md](CONTRIBUTING.md) for the rules every change follows. This file adds what an agent
needs on top of them.

## Before you change something

- UI work: read [docs/design-rules.md](docs/design-rules.md) first (dense small text, the main
  button rightmost, status never by colour alone).
- DRLs, reports, exam codes or anything national: read [docs/country-packs.md](docs/country-packs.md).
- The design record is [docs/design.md](docs/design.md); the doc index is [docs/README.md](docs/README.md).

## Build and test

```sh
uv sync --locked --extra dev --extra ocr
uv run ruff check .
uv run pytest -o addopts=""            # pyproject's "-q" hides the summary line
cd dozimetrix/web/tests && node --test modules.test.mjs query.test.mjs modscope.test.mjs next.test.mjs
cd tests/js && node --test query_parity.test.mjs
```

The frontend has no npm and no build step: plain ES modules, web components and one vendored
ECharts file. Do not add a bundler, a framework or a runtime dependency (CONTRIBUTING.md says how
one is discussed).

## Invariants

- **No patient data** in code, tests, fixtures, commits, issues or screenshots. Make DICOM with
  `tests/dicom_factory.py`.
- **Never test a country key** (`if pack == "ro"`). Ask `pack.active(session)` in Python and
  `GET /api/pack` (`core/pack.js`) in the browser. National data lives in `dozimetrix/packs/<cc>/`.
- **Seeds are idempotent.** `dozimetrix seed` may run any number of times. Seed data an admin can
  edit (alert rules, shared chart workspaces) is added once and never overwritten.
- **Every `app_setting` key** is declared in `dozimetrix/settings_keys.py`, with the module that owns it.
- **Every UI string** goes into `dozimetrix/web/assets/js/core/i18n.js` in English and Romanian.
- **Database changes** go through an Alembic migration in `dozimetrix/db/migrations/`.
- Writes by admins go through the audited paths (`admin_write`, `_audit`); do not bypass them.

## Git

- `.githooks/pre-push` keeps the version at the date of the push to main (YYMMDD). On the first
  push of a day it commits "Version YYMMDD" and stops the push: push again.
- One concern per commit; the message says why.
- Work in a git worktree for anything that spans several files. Never use a bare `git stash`:
  the stash is shared by every worktree.

## New country packs

Do not write a country pack from memory or from secondary sources. DRL values, age groups,
reporting forms and deadlines must be transcribed from the official publications, and every value
cites its source.

When someone asks for a pack for a country that has none, tell them to **contact the author**
(open an issue with the "Country pack" template, or use the contact on the maintainer's GitHub
profile) and to provide:

- the regulation on recording and reporting patient doses (title, number, official journal);
- the national DRL tables (the official publication, with exam codes, age or weight groups,
  quantities and units);
- the reporting forms or file formats, with their deadlines and recipients;
- the national patient identifier, if it encodes birth date or sex;
- the language of the documents given to patients.

[docs/country-packs.md](docs/country-packs.md#adding-a-country) says how a pack is then built.
