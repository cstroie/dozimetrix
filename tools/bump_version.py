"""Set the version to today's date, YYMMDD (local time): pyproject.toml, dozimetrix/__init__.py
and the project's own entry in uv.lock (else every `uv ... --locked` fails: CI, the Docker build).

    python tools/bump_version.py           # today
    python tools/bump_version.py 261211    # a given one
    python tools/bump_version.py --check   # exit 1 when the version is not today's

Run by .githooks/pre-push before main is pushed (git config core.hooksPath .githooks).
"""

from __future__ import annotations

import datetime as dt
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = {ROOT / "pyproject.toml": r'^(version = ")[^"]*(")',
         ROOT / "dozimetrix" / "__init__.py": r'^(__version__ = ")[^"]*(")',
         ROOT / "uv.lock": r'^(\[\[package\]\]\nname = "dozimetrix"\nversion = ")[^"]*(")'}


def current() -> str:
    m = re.search(r'^__version__ = "([^"]*)"', (ROOT / "dozimetrix" / "__init__.py").read_text(),
                  re.M)
    return m.group(1) if m else ""


def main(argv: list[str]) -> int:
    today = dt.date.today().strftime("%y%m%d")
    if argv[:1] == ["--check"]:
        return 0 if current() == today else 1
    version = argv[0] if argv else today
    if not re.fullmatch(r"\d{6}", version):
        print(f"not a YYMMDD version: {version}", file=sys.stderr)
        return 2
    for path, pattern in FILES.items():
        text = path.read_text()
        new, n = re.subn(pattern, rf"\g<1>{version}\g<2>", text, count=1, flags=re.M)
        if n != 1:
            print(f"no version line in {path}", file=sys.stderr)
            return 2
        path.write_text(new)
    print(version)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
