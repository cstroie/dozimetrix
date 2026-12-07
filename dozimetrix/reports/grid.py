"""Dose statistics on the second grid (ICRP 135 / RP 185 groups, extended), next to the
national one.

Now a spec: ``seeds/specs/dozimetrix-icrp135-grid.toml`` run by the ``compare`` kind
(``specs/kinds/compare.py``): the parts compared (CT DLP and CTDIvol, radiography DAP, fluoroscopy
DAP), the RP 185 band alias, the minimum of 10 values and the 1.5x limit are its settings. This
module is its entry point for the API and the tests, and gives local DRLs and the national
aggregation the EDRLs it compares against (``edrl``).
"""

from __future__ import annotations

import datetime as dt
from functools import lru_cache
from typing import IO

from ..specs import loader, writers
from ..specs.context import Context
from ..specs.kinds import compare as _compare

SPEC_ID = "dozimetrix-icrp135-grid"


@lru_cache(maxsize=1)
def _spec():
    return loader.parse(loader.BUNDLED / f"{SPEC_ID}.toml", bundled=True)


_CFG = _spec().body["compare"]


def edrl(session) -> dict[tuple[str, str, str], float]:
    """(national exam code, band key, quantity) -> RP 185 value in the local unit, as this grid
    compares against (``drl.edrl_by_national`` with the spec's reference set and band alias)."""
    from .. import pack
    from ..drl import edrl_by_national

    return edrl_by_national(session, _CFG["reference_set"],
                            pack.resolve(session, _CFG["national_system"]),
                            _CFG["reference_system"], _CFG.get("band_alias"))


def build(session, conds: list, start: dt.datetime, end: dt.datetime, min_n: int = 10,
          estimated: bool = False) -> dict:
    """``estimated=False``: body exams with a weight estimated from the growth charts go to
    "Weight unknown" instead of a weight group (measured / reported weights only)."""
    ctx = Context(session, _spec(), {"min_n": min_n, "estimated": estimated}, conds, start, end,
                  dt.datetime.now())
    return _compare.grid_report(ctx)


def write_xlsx(report: dict, target: IO, info: dict[str, object]) -> None:
    ctx = Context(None, _spec(), {}, [], None, None, dt.datetime.now())
    writers.to_xlsx(_compare.grid_result(ctx, report, info), target, ctx)
