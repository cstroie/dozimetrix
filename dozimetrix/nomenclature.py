"""The Dozimetrix nomenclatures' old (v1, Romanian) codes and list names -> the current ones.

Version 2.0 gave the exam and indication lists English codes (``CT-CR`` -> ``CT-HEAD``,
``RG-TH`` -> ``XR-CHEST``, ``TRM-TCE`` -> ``TRA-TBI``) and dropped the ``ro-`` of the list names
(``ro-nom-ct`` -> ``nom-ct``). ``seeds/nomenclator_renames.csv`` holds every pair. The migration
renamed the stored codes from it; searches written with the old codes still work through
:func:`alias`.
"""

from __future__ import annotations

import csv
from functools import cache
from pathlib import Path

RENAMES = Path(__file__).resolve().parent / "seeds" / "nomenclator_renames.csv"

# the old code prefixes (``RG-*``: every radiography exam) -> the new ones
PREFIXES = {"RG": "XR", "RF": "FL", "AG": "CTA", "PG": "CTI", "ORL": "ENT", "CRV": "CVS",
            "SEN": "BRS", "GIN": "GYN", "LOC": "MSK", "TRM": "TRA", "ALT": "OTH"}


@cache
def renames() -> list[dict]:
    """Every (old_system, new_system, old_code, new_code) row."""
    with RENAMES.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


@cache
def _codes() -> dict[str, str]:
    return {r["old_code"]: r["new_code"] for r in renames() if r["old_code"] != r["new_code"]}


@cache
def systems() -> dict[str, str]:
    return {r["old_system"]: r["new_system"] for r in renames()}


def alias(code: str) -> str:
    """An exam or indication code as typed (``CT-CR``, ``RG-*``) -> its current form."""
    c = code.upper()
    if c.endswith("*"):
        head, sep, rest = c[:-1].partition("-")
        if sep and not rest and head in PREFIXES:  # a whole chapter: RG-* -> XR-*
            return f"{PREFIXES[head]}-*"
        return c
    return _codes().get(c, c)
