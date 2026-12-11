"""The version is kept in three places by tools/bump_version.py; they must agree, or every
`uv ... --locked` (CI, the Docker build) fails."""

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_pyproject_init_and_lock_carry_the_same_version():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    init = re.search(r'^__version__ = "([^"]*)"', (ROOT / "dozimetrix" / "__init__.py").read_text(),
                     re.M).group(1)
    lock = next(p["version"] for p in tomllib.loads((ROOT / "uv.lock").read_text())["package"]
                if p["name"] == "dozimetrix")
    assert project == init == lock
