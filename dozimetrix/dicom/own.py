"""How Dozimetrix marks the DICOM objects it writes (dose SR, summary SR), so that it never
reads them back as if a device had sent them.

Once sent to a PACS our objects come back: query/retrieve lists their series, and the PACS
may forward them to our receiver. Ingest ignores them (parse.py) and query/retrieve leaves
their series out (net/qr.py). The marks:

* ``SoftwareVersions`` starts with "Dozimetrix" (the object as a whole);
* their series: number ``SERIES_NUMBER`` and a description starting with "Dozimetrix" (what
  a series-level C-FIND returns, before anything is retrieved).

``Manufacturer`` and the model stay the device's: dose software groups devices by them.
"""

from __future__ import annotations

SOFTWARE = "Dozimetrix"
SERIES_NUMBER = 9900  # devices use 999 (GE) and 501 for their own dose report
SERIES_DESCRIPTION = "Dozimetrix dose report"


def is_own(ds) -> bool:
    """An object Dozimetrix wrote."""
    sw = ds.get("SoftwareVersions")
    values = list(sw) if sw is not None and not isinstance(sw, str) else [sw]
    return any(str(v or "").startswith(SOFTWARE) for v in values)


def is_own_series(number, description) -> bool:
    """A series (as a C-FIND lists it) that holds our objects."""
    try:
        n = int(str(number).strip()) if number not in (None, "") else None
    except ValueError:
        n = None
    return n == SERIES_NUMBER and str(description or "").startswith(SOFTWARE)
