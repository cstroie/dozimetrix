"""Country packs: what a country's regulations add on top of the generic (EU / ICRP) core.

A pack is a folder ``dozimetrix/packs/<key>/`` with a ``pack.toml`` manifest and, optionally,
``specs/*.toml`` (its report specs) and ``regulations.toml`` (its normative documents). The
manifest names, by *role*, the pieces of the shared seed data the country uses:

* ``drl_system`` / ``drl_set`` / ``drl_label``: the exam code system and DRL set that play the
  "national DRL" role (empty: there is none, only the European references apply);
* ``age_scheme``: the age bands of that DRL set;
* ``id_schemes``: the national ID parsers (``nationalid.py``) that may read a patient ID;
* ``language``: the default language of the reports.

Exactly one pack is active. It is chosen once, at install, in the first-run wizard (``app_setting``
key ``pack``), and never changed afterwards. An install that predates packs (no choice stored, and
the wizard done or the Romanian DRL codes loaded) is Romanian, the only country it could have been.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from sqlalchemy.orm import Session

from . import refcache, settings_keys

PACKS = Path(__file__).resolve().parent / "packs"
KEY = settings_keys.PACK
GENERIC = "generic"
# the pack of a database whose wizard was done before packs existed
LEGACY = "ro"


@dataclass(frozen=True)
class Pack:
    key: str
    name: str
    name_en: str
    country: str
    language: str
    drl_system: str | None
    drl_set: str | None
    drl_label: str | None
    age_scheme: str | None
    id_schemes: tuple[str, ...]
    # exam family -> the code list it is classified into, beyond the core nomenclator's
    nomenclator: tuple[tuple[str, str], ...] = ()

    @property
    def folder(self) -> Path:
        return PACKS / self.key

    @property
    def specs_dir(self) -> Path:
        return self.folder / "specs"

    @property
    def has_national_drl(self) -> bool:
        return bool(self.drl_system)

    def public(self) -> dict:
        return {"key": self.key, "name": self.name, "name_en": self.name_en,
                "country": self.country, "language": self.language,
                "drl_system": self.drl_system, "drl_set": self.drl_set,
                "drl_label": self.drl_label, "age_scheme": self.age_scheme,
                "id_schemes": list(self.id_schemes), "nomenclator": dict(self.nomenclator)}


@cache
def available() -> dict[str, Pack]:
    out = {}
    for f in sorted(PACKS.glob("*/pack.toml")):
        with f.open("rb") as fh:
            m = tomllib.load(fh)
        out[m["key"]] = Pack(
            key=m["key"], name=m.get("name") or m["key"], name_en=m.get("name_en") or m["key"],
            country=m.get("country", ""), language=m.get("language", "en"),
            drl_system=m.get("drl_system") or None, drl_set=m.get("drl_set") or None,
            drl_label=m.get("drl_label") or None, age_scheme=m.get("age_scheme") or None,
            id_schemes=tuple(m.get("id_schemes", ())),
            nomenclator=tuple((m.get("nomenclator") or {}).items()))
    return out


def get(key: str) -> Pack:
    packs = available()
    if key not in packs:
        raise KeyError(f"unknown pack {key!r} (known: {', '.join(packs)})")
    return packs[key]


def _stored(session: Session) -> str | None:
    from .db.models import AppSetting

    row = session.get(AppSetting, KEY)
    return row.value if row and isinstance(row.value, str) else None


# what an install with no choice stored resolves to (tests set this to the legacy pack)
fallback: str | None = None


def _legacy(session: Session) -> bool:
    """A database set up before packs existed: its wizard was done, or (an install older than the
    wizard) it already holds the national DRL codes, which only a Romanian install loads."""
    from sqlalchemy import select

    from .db.models import AppSetting, CodeSystem

    done = session.get(AppSetting, settings_keys.SETUP_DONE)
    if done is not None and done.value:
        return True
    system = get(LEGACY).drl_system
    return bool(system) and session.scalar(
        select(CodeSystem.id).where(CodeSystem.key == system)) is not None


def _resolve(session: Session) -> str:
    key = _stored(session)
    if key in available():
        return key
    if fallback:
        return fallback
    return LEGACY if _legacy(session) else GENERIC


def active(session: Session) -> Pack:
    """The pack in use (cached between requests like the other reference tables)."""
    pk = refcache.cached(session, "pack", _resolve)
    _remember(pk)
    return get(pk)


def set_active(session: Session, key: str) -> Pack:
    """Choose the pack: once, at install (the first-run wizard).
    It decides which national seed data is loaded, so it is never changed afterwards."""
    from .db.models import AppSetting

    p = get(key)
    stored = _stored(session)
    if stored is None and _legacy(session):  # an install from before packs is Romanian, fixed
        stored = LEGACY
    if stored is not None and stored != key:
        raise PackError(f"the country pack is chosen at install and is {get(stored).name_en}; "
                        "it cannot be changed")
    row = session.get(AppSetting, KEY) or AppSetting(key=KEY)
    row.value = key
    session.merge(row)
    session.flush()
    refcache.clear()
    _remember(key)
    return p


# --------------------------------------------------------------- without a session at hand

_current: str | None = None


def _remember(key: str) -> None:
    global _current
    _current = key
    from . import nationalid

    nationalid.enable(get(key).id_schemes)


def current() -> Pack:
    """The pack last resolved in this process (``active``), for code that has no session:
    the generic pack until one has been."""
    return get(_current or fallback or GENERIC)


def national_system(session: Session) -> str | None:
    return active(session).drl_system


def national_scheme(session: Session) -> str | None:
    return active(session).age_scheme


def spec_dirs() -> list[tuple[str, Path]]:
    """(pack key, folder) of every pack's report specs."""
    return [(k, p.specs_dir) for k, p in available().items() if p.specs_dir.is_dir()]


def spec_visible(spec_pack: str | None, session: Session | None = None) -> bool:
    """A spec belongs to the core (no pack) or to the active pack."""
    if not spec_pack:
        return True
    return spec_pack == (active(session).key if session is not None else current().key)


def default_set(session: Session) -> str:
    """The DRL set compared with by default: the national one, else the European (RP 185)."""
    return active(session).drl_set or "ec-rp185-2018"


def require(session: Session, key: str) -> None:
    """Raise PackError unless `key` is the active pack (a country's own report or page)."""
    p = active(session)
    if p.key != key:
        raise PackError(f"this belongs to the {get(key).name_en} pack; the active pack is "
                        f"{p.name_en} (Admin → Settings)")


class PackError(LookupError):
    pass


def prime(maker) -> None:
    """Resolve the active pack once for this process (CLI commands, the receiver), so code with
    no session at hand (spec discovery, national ID parsing) sees it. Best effort: before the
    schema exists there is nothing to read."""
    try:
        with maker() as session:
            active(session)
    except Exception:  # noqa: BLE001 – no database yet (setup, migrate): stay generic
        pass


# ------------------------------------------------------------------------------ seed data

CORE_SEEDS = Path(__file__).resolve().parent / "seeds"


def seed_roots(key: str | None = None) -> list[Path]:
    """The folders of seed data an install uses: the core's, then its pack's (``seeds/``)."""
    p = get(key) if key else current()
    extra = p.folder / "seeds"
    return [CORE_SEEDS] + ([extra] if extra.is_dir() else [])


def seed_files(name: str, key: str | None = None) -> list[Path]:
    """Every existing ``name`` (e.g. ``crosswalk.csv``, ``codes/x.csv``) in the seed roots."""
    return [r / name for r in seed_roots(key) if (r / name).is_file()]


def seed_file(name: str, key: str | None = None) -> Path:
    """The one file ``name`` (a code list, a DRL table): the pack's, else the core's."""
    found = seed_files(name, key)
    if not found:
        raise FileNotFoundError(f"seed file {name} is in no seed folder")
    return found[-1]


def read_csv(name: str, key: str | None = None) -> list[dict]:
    """The rows of ``name`` from every seed root, core first."""
    import csv

    rows: list[dict] = []
    for f in seed_files(name, key):
        with f.open(encoding="utf-8", newline="") as fh:
            rows += list(csv.DictReader(fh))
    return rows


def read_toml_lists(name: str, table: str, key: str | None = None) -> list[dict]:
    """The ``[[table]]`` entries of ``name`` from every seed root, core first."""
    out: list[dict] = []
    for f in seed_files(name, key):
        with f.open("rb") as fh:
            out += tomllib.load(fh).get(table, [])
    return out


# the age groups the core stratifies by when the pack has no national ones (ICRP 135 / RP 185,
# extended with one adult group)
CORE_AGE_SCHEME = "ext-head-age"


def strata_scheme(session: Session) -> str:
    """The age groups doses are stratified by: the national DRL groups, else the core's."""
    return active(session).age_scheme or CORE_AGE_SCHEME


# the core nomenclator: exam codes every installation classifies into (CT per study and series,
# radiography per exposure)
CORE_EXAM_SYSTEMS = ("nom-ct", "nom-rx")


def exam_systems(session: Session) -> list[str]:
    """The code systems doses are grouped by exam in: the national DRL exams, else the core
    nomenclator."""
    p = active(session)
    return [p.drl_system] if p.drl_system else list(CORE_EXAM_SYSTEMS)


def resolve(session: Session, value):
    """A spec value naming a role (``@exams``, ``@strata``) -> this installation's choice."""
    if value == "@exams":
        return exam_systems(session)
    if value == "@strata":
        return strata_scheme(session)
    if value == "@drl_exams":  # the exams DRLs are set on: national, else RP 185
        return active(session).drl_system or "ec-rp185"
    if value == "@drl_set":  # the DRL set compared with by default
        return default_set(session)
    return value


def exam_system(session: Session, modality: str) -> str:
    """The exam codes one modality's doses are grouped by: the national DRL exams, else the core
    nomenclator (CT: ``nom-ct``; radiography and fluoroscopy: ``nom-rx``)."""
    p = active(session)
    if p.drl_system:
        return p.drl_system
    return "nom-ct" if modality.upper() in ("CT", "PT") else "nom-rx"
