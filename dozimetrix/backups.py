"""The backup marker: when deploy/backup/dozimetrix-backup last finished well."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

MAX_HOURS = 26  # nightly, with slack for a slow run


def status(data_dir: str | Path, now: float | None = None) -> dict:
    """{state: ok | stale | never, last_ok (UTC ISO), age_h, max_hours, flags}.

    flags come from ``backup-last-flags``, written by the backup script: ``unencrypted`` and/or
    ``local-only``. An older script writes no flags file: the list is then empty."""
    marker = Path(data_dir) / "backup-last-ok"
    try:
        ts = int(marker.read_text().strip())
    except (OSError, ValueError):
        return {"state": "never", "last_ok": None, "age_h": None, "max_hours": MAX_HOURS,
                "flags": []}
    now = dt.datetime.now().timestamp() if now is None else now
    age_h = max(0.0, (now - ts) / 3600)
    return {"state": "ok" if age_h <= MAX_HOURS else "stale",
            "last_ok": dt.datetime.fromtimestamp(ts, dt.UTC).isoformat(),
            "age_h": round(age_h, 1), "max_hours": MAX_HOURS, "flags": flags(data_dir)}


KNOWN_FLAGS = ("unencrypted", "local-only")


def flags(data_dir: str | Path) -> list[str]:
    try:
        words = (Path(data_dir) / "backup-last-flags").read_text().split()
    except OSError:
        return []
    return [w for w in KNOWN_FLAGS if w in words]
