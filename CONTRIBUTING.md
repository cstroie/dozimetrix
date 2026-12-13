# Contributing

Thanks for helping. Dozimetrix handles patient dose data, so correctness and privacy come first.

## Setup

```sh
uv sync --locked --extra dev --extra ocr
uv run ruff check .
uv run pytest -q                       # SQLite; set DOZIMETRIX_TEST_DB_URL to test MariaDB
cd dozimetrix/web/tests && node --test modules.test.mjs query.test.mjs modscope.test.mjs next.test.mjs
```

## Rules for a change

- **Small and focused.** One concern per commit; the message says *why*, not only what.
- **Tests.** New behaviour comes with a test; a bug fix comes with a test that failed before.
- **Style.** `ruff check` must pass (rules in `pyproject.toml`, 120 columns). We do not run
  `ruff format` over the tree, to keep `git blame` useful; match the style of the file you edit.
- **Comments** explain intent or a non-obvious constraint, not what the next line does.
- **No new runtime dependency** without discussion in an issue first. A dependency must be
  well maintained, widely used, more than a year old as a project, and permissively licensed.
  The UI uses no framework or build step; keep it that way.
- **Accessibility.** UI changes keep keyboard access, visible focus and WCAG 2.2 AA contrast, and
  never show a status by colour alone (see `docs/design-rules.md`).
- **No patient data** in issues, tests or fixtures. Use `tests/dicom_factory.py` to make DICOM.

## Country packs

A new country's pack starts with its official texts. Contact the author first (an issue with the
"Country pack" template, or the contact on the maintainer's GitHub profile) and provide the
regulation on patient dose recording and reporting, the national DRL tables and the reporting
forms; see [docs/country-packs.md](docs/country-packs.md#adding-a-country).

## Dependencies

Versions are pinned in `uv.lock`. `exclude-newer` in `pyproject.toml` holds new releases back for
30 days; move it forward once a month (to today minus 30 days), run `uv lock --upgrade`, the tests
and `uv run python tools/licenses.py`, regenerate `requirements.lock` (what `install.sh` and plain
pip installs use, with hashes; CI checks it matches):

    uv export --locked --no-dev --no-emit-project --extra ocr --no-header -q -o requirements.lock

and commit the four files together. Do the same after any other change to `uv.lock`.

A security fix that cannot wait 30 days: exempt that one package in `pyproject.toml`, under
`[tool.uv]`, e.g. `exclude-newer-package = { cryptography = "2026-12-01T00:00:00Z" }`, then
`uv lock --upgrade-package cryptography`; name the advisory in the commit message, and drop the
exemption at the next monthly move. (A command-line `--exclude-newer` is not recorded in
`pyproject.toml`, so CI's `uv sync --locked` would reject the lock.)

## AI-assisted contributions

Welcome, under the same rules. Credit the assistant with a `Co-Authored-By` trailer, and read,
run and understand every line before you submit it. See `AI_DISCLOSURE.md`.

## Reviews

Besides review of each pull request, a security review and a correctness review of the month's
changes are planned once a month (first due January 2027); findings become issues, and the date is logged in `docs/quality-audit.md`.

## Version

The version is the date of the push to main, `YYMMDD` (for example `261211`), in
`pyproject.toml` and `dozimetrix/__init__.py`. `.githooks/pre-push` keeps it: when main is pushed
with an older date, it commits "Version YYMMDD" and stops the push; push again. Enable the hook
once per clone with `git config core.hooksPath .githooks`. By hand: `python tools/bump_version.py`.
