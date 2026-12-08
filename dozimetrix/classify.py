"""Exam classification: local text -> standard exam codes, and on to DRL codes.

* **Rules** (seeds/classify_rules.toml) map normalised text to a nomenclator code, per
  family: rx = DX/CR, rf = RF, xa = XA, ct = CT. The first matching rule wins.
* **Straight to national codes** where no local nomenclator exists:
  * mammography (MG): per exposure, the OMS 1255 code by side and view (bilateral /
    unilateral, CC / MLO), plus the OMS 838 DRL code (2D: per breast; tomosynthesis: per
    study, bilateral or unilateral);
  * nuclear medicine: per study, from the description and the radiopharmaceutical
    (agent, radionuclide). ``nm`` = OMS 1255 "MN diagnostic" (NM without a CT dose),
    ``nmh`` = "MN Hibride" (PET, and NM with a CT dose: SPECT/CT). Crosswalk to OMS 838.
* **Human decisions** (code_mapping rows with status "confirmed") always win over rules.
* **Granularity:**
  * radiography is classified per exposure (protocol -> anatomy -> study description), and
    the study gets every distinct exam of its exposures;
  * CT and fluoroscopy are classified per study (description -> procedure -> series
    protocols).
* **Crosswalk** (seeds/crosswalk.csv) adds the DRL codes (national, European). For
  radiography this depends on the projection, so DRL codes sit on the exposure.
* Results are rows in ``classification``. Re-running replaces the automatic rows; studies
  with a confirmed (manual) classification are left alone.
"""

from __future__ import annotations

import datetime as dt
import re
import tomllib
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.orm import Session

from .db.models import (
    Classification,
    ClassificationStatus,
    Code,
    CodeMapping,
    CodeSystem,
    Event,
    Study,
)

SEEDS = Path(__file__).parent / "seeds"
# the core nomenclator: the code list each exam family is classified into; a country pack adds
# the families it codes (pack.toml [nomenclator]), see nomenclator()
NOMENCLATOR = {"rx": "nom-rx", "rf": "nom-rx", "ct": "nom-ct"}


def nomenclator(pack_key: str | None = None) -> dict[str, str]:
    """Family -> code list in this installation: the core's and its country pack's."""
    from . import pack

    p = pack.get(pack_key) if pack_key else pack.current()
    return {**NOMENCLATOR, **dict(p.nomenclator)}
FAMILY = {"DX": "rx", "CR": "rx", "PX": "rx", "RF": "rf", "XA": "xa", "CT": "ct",
          "MG": "mg", "NM": "nm", "PT": "nmh"}
# modalities whose studies a family's human decisions apply to (NM with a CT dose is nmh)
FAMILY_MODALITIES = {"rx": ["DX", "CR", "PX"], "rf": ["RF"], "xa": ["XA"], "ct": ["CT"],
                     "mg": ["MG"], "nm": ["NM"], "nmh": ["PT", "NM"]}
STUDY_FIELDS = ("study_description", "procedure_name", "requested_procedure")
# the DRL exam code systems a nomenclator code leads to (crosswalk): national (Romania) and RP 185
DRL_SYSTEMS = ("ro-drl-ms838-2025", "ec-rp185", "ec-rp180")
HEAD_CT = {"CT-HEAD", "CT-HEADLD", "CT-ORB", "CT-TEMP", "CT-FACE", "CT-PERF", "CT-SIN", "CT-SINLD",
           "CT-SINCOR", "CT-TRHEAD", "CTA-HEAD"}
EVENT_FIELDS = ("protocol", "anatomy")
BATCH = 2000


@lru_cache(maxsize=16384)  # a unit has a few hundred distinct texts; they come back thousands of times
def _normalise(text: str) -> str:
    t = unicodedata.normalize("NFKD", text)
    t = "".join(c for c in t if not unicodedata.combining(c)).casefold()
    t = re.sub(r"[^0-9a-z]+", " ", t).strip()
    return f" {t} " if t else ""


def normalise(text: str | None) -> str:
    """' w035 torace a p 10kg ' – lower case, no accents, alphanumerics separated by spaces."""
    if not text:
        return ""
    return _normalise(text if isinstance(text, str) else str(text))


_VIEW_FIELD = [
    (re.compile(r"postero ?anterior|^ ?pa ?$|\bp a\b"), "PA"),
    (re.compile(r"antero ?posterior|^ ?ap ?$|\ba p\b|frontal"), "AP"),
    (re.compile(r"lateral|\blat\b|profil|\bll\b"), "LL"),
    (re.compile(r"obli"), "OBL"),
    (re.compile(r"tangen"), "TG"),
    (re.compile(r"axial"), "AX"),
]
_VIEW_TEXT = [
    (re.compile(r"\bp ?a\b|\bpa\b"), "PA"),
    (re.compile(r"\ba ?p\b|\bap\b|\bfata\b"), "AP"),
    (re.compile(r"\blat\b|\blateral\b|profil|\bll\b|\bpr\b"), "LL"),  # "pr." = profil
    (re.compile(r"oblic|\bobl\b"), "OBL"),
]
# A chest exposure that says nothing about its projection is taken as frontal: laterals
# are named ("lat", "pr.", "profil"), and bedside chest films (mobile units send no view)
# are AP by practice. Other regions are left without a projection.
FRONTAL_BY_DEFAULT = {"XR-CHEST", "XR-CHESTBED"}


_MG_VIEW = [
    (re.compile(r"\bmlo\b|medio ?lateral obl|mediolateral obl|\boblic"), "MLO"),
    (re.compile(r"\bx?ccl?\b|cranio ?caudal|craniocaudal"), "CC"),
]
_MG_DBT = re.compile(r"tomo|\bdbt\b|\b3d\b|\bvolume\b")
# MG DRL (OMS 838): 2D per breast; tomosynthesis per study (bilateral or unilateral)
MG_2D, MG_DBT_BI, MG_DBT_UNI = "MG-UNILATERAL", "MG-DBT-BILATERAL", "MG-DBT-UNILATERAL"
# OMS 1255 "Radiologie": (bilateral, view) -> code
MG_INSP = {(True, "CC"): "SMB1", (True, "MLO"): "SMB2",
           (False, "CC"): "SMU1", (False, "MLO"): "SMU2"}


def mg_view(view: str | None, protocol: str | None) -> str | None:
    """CC or MLO (the view field first, then the protocol); other views give None."""
    for text in (normalise(view), normalise(protocol)):
        for rx, code in _MG_VIEW:
            if text and rx.search(text):
                return code
    return None


# radionuclide implied by the agent, when the header leaves the radionuclide empty
_IMPLIED_NUCLIDE = [(re.compile(r"\bfdg\b|fluorodeox|\bfluciclov|\bpsma 1007\b"), " f 18 "),
                    (re.compile(r"pertechnet|\bmdp\b|\bhdp\b|\bdtpa\b|\bdmsa\b|\bmaa\b"
                                r"|\bmibi\b|sestamibi|tetrofosmin|\bmag ?3\b|nanocol"),
                     " tc 99m ")]


def nm_text(study: dict, events: list[dict]) -> str:
    """Description, procedure, agents and radionuclides of an NM / PET study, normalised."""
    parts = [normalise(study.get(f)) for f in STUDY_FIELDS]
    for e in events:
        if e.get("event_type") == "radiopharmaceutical":
            parts += [normalise(e.get("protocol")), normalise(e.get("comment"))]
    text = " ".join(p.strip() for p in parts if p)
    for rx, nuclide in _IMPLIED_NUCLIDE:
        if rx.search(f" {text} "):
            text += nuclide
    return f" {text.strip()} " if text.strip() else ""


@lru_cache(maxsize=16384)
def view_code(view: str | None, protocol: str | None) -> str | None:
    """Projection from the DICOM view (preferred) or the protocol name."""
    v = normalise(view)
    if v:
        for rx, code in _VIEW_FIELD:
            if rx.search(v):
                return code
    p = normalise(protocol)
    for rx, code in _VIEW_TEXT:
        if rx.search(p):
            return code
    return None


@dataclass
class Rules:
    families: dict[str, list[tuple[str, re.Pattern]]]
    contrast: dict[str, re.Pattern]

    @classmethod
    def load(cls, path: Path | None = None, pack_key: str | None = None) -> Rules:
        """The rules of ``path``, or the core's then the country pack's (pack.py)."""
        from . import pack

        paths = [path] if path else pack.seed_files("classify_rules.toml", pack_key)
        raw: dict = {}
        for p in paths:
            with p.open("rb") as fh:
                for k, v in tomllib.load(fh).items():
                    if isinstance(v, list):
                        raw.setdefault(k, []).extend(v)
                    else:
                        raw.setdefault(k, {}).update(v)
        fams = {f: [(r["code"], re.compile(r["match"])) for r in raw.get(f, [])]
                for f in ("rx", "rx_last", "rf", "ct", "xa", "xa_last", "nm", "nmh")}
        con = {k: re.compile(v) for k, v in raw.get("contrast", {}).items()}
        return cls(fams, con)

    def match(self, family: str, text: str) -> str | None:
        if not text:
            return None
        for code, rx in self.families.get(family, ()):
            if rx.search(text):
                return code
        return None

    def contrast_mode(self, texts: Iterable[str]) -> str | None:
        joined = " ".join(t for t in texts if t)
        if not joined:
            return None
        if self.contrast["multiphase"].search(joined):
            return "MF"
        c = bool(self.contrast["contrast"].search(joined))
        n = bool(self.contrast["native"].search(joined))
        return "NC" if c and n else "C" if c else "N" if n else None


_DEFAULT: dict[str, Rules] = {}


def default_rules() -> Rules:
    """The rules of the pack in use (resolved by the caller's session, see Classifier)."""
    from . import pack

    key = pack.current().key
    if key not in _DEFAULT:
        _DEFAULT[key] = Rules.load(pack_key=key)
    return _DEFAULT[key]


Row = tuple[int, "int | None", "int | None"]  # code_id, mapping_id, event_id


def _study_pairs(study: dict) -> list[tuple[str, str | None]]:
    return [(f, study.get(f)) for f in STUDY_FIELDS]


def effective_family(study: dict, events: list[dict]) -> str | None:
    """The modality's family; NM with CT dose (SPECT/CT) is the hybrid family."""
    family = FAMILY.get((study.get("modality") or "").upper())
    if family == "nm" and any(e.get("dlp") is not None for e in events):
        return "nmh"
    return family


@dataclass
class Result:
    rows: list[dict] = field(default_factory=list)
    contrast: str | None = None


class Classifier:
    """Load rules, codes, crosswalk and confirmed mappings once; classify many studies."""

    def __init__(self, session: Session, rules: Rules | None = None):
        from . import pack

        self.session = session
        pack.active(session)  # the rules and the crosswalk are the core's and the pack's
        self.rules = rules or default_rules()
        self.nom = nomenclator()
        self.code_id: dict[tuple[str, str], int] = {}
        for sys_key, code, cid in session.execute(
                select(CodeSystem.key, Code.code, Code.id).join(Code.system)):
            self.code_id[(sys_key, code)] = cid
        self.code_key = {v: k for k, v in self.code_id.items()}
        self.crosswalk: dict[int, list[tuple[set[str] | None, int]]] = defaultdict(list)
        for r in pack.read_csv("crosswalk.csv"):
            src = self.code_id.get((r["from_system"], r["from_code"]))
            dst = self.code_id.get((r["to_system"], r["to_code"]))
            if src and dst:
                views = None if r["views"] == "*" else set(r["views"].split("|"))
                self.crosswalk[src].append((views, dst))
        # confirmed human mappings: (family, field, normalised text) -> (code id, mapping id)
        self.overrides: dict[tuple[str, str, str], tuple[int, int]] = {}
        for m in session.scalars(select(CodeMapping).where(
                CodeMapping.status == ClassificationStatus.confirmed)):
            self.overrides[(m.modality or "", m.match_field, m.match_value)] = (m.code_id, m.id)
        self._memo: dict[tuple[str, str, str], tuple[int, int | None] | None] = {}

    # -------------------------------------------------------------- matching

    def match(self, family: str, fld: str, raw: str | None) -> tuple[int, int | None] | None:
        """(code id, mapping id or None) for one text, or None."""
        text = normalise(raw)
        if not text:
            return None
        key = (family, fld, text)
        if key in self._memo:
            return self._memo[key]
        hit = self.overrides.get(key)
        if hit is None:
            code = self.rules.match(family, text)
            cid = self.code_id.get((self.nom.get(family), code)) if code else None
            hit = (cid, None) if cid else None
        self._memo[key] = hit
        return hit

    def first(self, family: str, pairs: Iterable[tuple[str, str | None]]):
        for fld, raw in pairs:
            hit = self.match(family, fld, raw)
            if hit:
                return hit
        return None

    def last_resort(self, family: str, pairs: Iterable[tuple[str, str | None]]):
        """Vague-name rules (``[[<family>_last]]``), tried when nothing else matched any text."""
        for _, raw in pairs:
            text = normalise(raw)
            code = self.rules.match(f"{family}_last", text) if text else None
            cid = self.code_id.get((self.nom.get(family), code)) if code else None
            if cid:
                return cid, None
        return None

    def drl_codes(self, code_id: int, view: str | None) -> list[int]:
        return [dst for views, dst in self.crosswalk.get(code_id, ())
                if views is None or (view is not None and view in views)]

    # -------------------------------------------------------------- one study

    def classify(self, study: dict, events: list[dict]) -> Result:
        """The study's exam codes (and per-event codes where the family has them), each with
        its DRL crosswalk codes. One method per family; each returns plain rows."""
        family = effective_family(study, events)
        handler = {"mg": self._mg, "nm": self._nm, "nmh": self._nm, "rx": self._rx,
                   "ct": self._ct, "rf": self._rf, "xa": self._xa}.get(family)
        if handler is None:
            return Result()
        rows, contrast = handler(family, study, events)
        sid = study["id"]
        return Result(rows=[{"study_id": sid, "event_id": event_id, "code_id": code_id,
                             "status": ClassificationStatus.confirmed if mapping_id
                             else ClassificationStatus.auto, "mapping_id": mapping_id}
                            for code_id, mapping_id, event_id in rows], contrast=contrast)

    # Each family handler returns ([(code_id, mapping_id, event_id)], contrast). A mapping id
    # marks a human decision (status confirmed); event_id None is a study-level row.

    def _with_drl(self, cid: int, mid: int | None, event_id: int | None = None,
                  view: str | None = None, contrast: str | None = None) -> list[Row]:
        """The exam's row, then its DRL crosswalk rows (the contrast variant for CT)."""
        return [(cid, mid, event_id), *[(self.contrast_variant(dst, contrast), None, event_id)
                                        for dst in self.drl_codes(cid, view)]]

    def _vote(self, family: str, events: list[dict], skip_localizers: bool):
        """The (code, mapping) most event protocols match; ties go to the first seen."""
        votes = Counter(h for e in events
                        if not (skip_localizers and e.get("is_localizer"))
                        if (h := self.match(family, "protocol", e.get("protocol"))))
        return votes.most_common(1)[0][0] if votes else None

    def _exam(self, family: str, study: dict, events: list[dict], skip_localizers: bool):
        """One exam per study: a decision or rule on the study's text, else the protocol
        the most events name."""
        return self.first(family, _study_pairs(study)) \
            or self._vote(family, events, skip_localizers)

    def _nm(self, family: str, study: dict, events: list[dict]):
        hit = self.first(family, _study_pairs(study))
        if hit is None:  # NM descriptions are vague: the agent and the events say more
            code = self.rules.match(family, nm_text(study, events))
            cid = self.code_id.get((self.nom.get(family), code)) if code else None
            hit = (cid, None) if cid else None
        return (self._with_drl(*hit) if hit else []), None

    def _rx(self, family: str, study: dict, events: list[dict]):
        """Per exposure: its own code (and view-specific DRL codes); the study gets each
        distinct code once, with the first mapping seen for it."""
        rows: list[Row] = []
        found: dict[int, int | None] = {}
        study_pairs = _study_pairs(study)
        for e in events:
            pairs = [("protocol", e.get("protocol")), ("anatomy", e.get("anatomy")),
                     *study_pairs]
            hit = self.first(family, pairs) or self.last_resort(family, pairs)
            if not hit:
                continue
            cid, mid = hit
            rows += self._with_drl(cid, mid, e["id"], view=self._rx_view(cid, e))
            found.setdefault(cid, mid)
        if not events:  # a study stored without its exposures: the study text alone
            hit = self.first(family, study_pairs)
            if hit:
                found[hit[0]] = hit[1]
        # exposures that all failed to match leave the study without a code (no guess)
        rows += [(cid, mid, None) for cid, mid in found.items()]
        return rows, None

    def _rx_view(self, code_id: int, event: dict) -> str | None:
        view = view_code(event.get("view"), event.get("protocol"))
        if view is None and self.code_key.get(code_id, ("", ""))[1] in FRONTAL_BY_DEFAULT:
            return "AP"
        return view

    def _ct(self, family: str, study: dict, events: list[dict]):
        """Contrast first (it picks the DRL codes' variant), then the exam with its DRL
        codes, then series that name another body region than the exam."""
        contrast = self._ct_contrast(study, events)
        hit = self._exam(family, study, events, skip_localizers=True)
        rows = self._with_drl(*hit, contrast=contrast) if hit else []
        rows += self._ct_series(events, hit[0] if hit else None)
        return rows, contrast

    def _ct_contrast(self, study: dict, events: list[dict]) -> str | None:
        scans = [e for e in events if not e.get("is_localizer")]
        texts = [normalise(study.get(f)) for f in STUDY_FIELDS]
        texts += [normalise(e.get("protocol")) for e in scans]
        # an image header naming a contrast agent (0018,0010) is direct evidence
        if any((e.get("extra_json") or {}).get("contrast") for e in scans):
            texts.append("contrast")
        return self.rules.contrast_mode(texts)

    def _rf(self, family: str, study: dict, events: list[dict]):
        """Fluoroscopy: the exam with its DRL codes, and the interventional procedure's
        national (xa) code straight from the text."""
        hit = self._exam(family, study, events, skip_localizers=True)
        rows = self._with_drl(*hit) if hit else []
        # unlike the exam vote, the xa vote counts localizer events too (as it always has)
        xa = self._exam("xa", study, events, skip_localizers=False)
        if xa:
            rows.append((xa[0], xa[1], None))
        return rows, None

    def _xa(self, family: str, study: dict, events: list[dict]):
        """Angiography (XA): only the interventional procedure's national code, no exam or
        DRL codes (the RF nomenclator and DRLs are for fluoroscopy)."""
        hit = self._exam(family, study, events, skip_localizers=False) \
            or self.last_resort(family, _study_pairs(study)
                                + [("protocol", e.get("protocol")) for e in events])
        return ([(hit[0], hit[1], None)] if hit else []), None

    def _mg(self, family: str, study: dict, events: list[dict]):
        """Per exposure: the OMS 1255 code (side and view) and the OMS 838 DRL code; the
        study gets the distinct OMS 1255 codes. A human decision on the protocol or the
        description (family mg) replaces the OMS 1255 code."""
        exposures = [e for e in events if e.get("agd") is not None or e.get("view")
                     or e.get("laterality")]
        sides = {e.get("laterality") for e in exposures} & {"L", "R"}
        bilateral = len(sides) == 2
        texts = [normalise(study.get(f)) for f in STUDY_FIELDS]
        dbt = any(_MG_DBT.search(t) for t in texts if t) or any(
            _MG_DBT.search(normalise(e.get("protocol")) or " ") for e in exposures)
        drl = MG_DBT_BI if dbt and bilateral else MG_DBT_UNI if dbt else MG_2D
        drl_id = self.code_id.get(("ro-drl-ms838-2025", drl))
        rows: list[Row] = []
        found: dict[int, int | None] = {}
        for e in exposures:
            hit = self.first("mg", [("protocol", e.get("protocol")), *_study_pairs(study)]) \
                if self.overrides else None
            if hit is None:
                code = MG_INSP.get((bilateral, mg_view(e.get("view"), e.get("protocol"))))
                cid = self.code_id.get(("ro-insp-1255-rx", code)) if code else None
                hit = (cid, None) if cid else None
            if hit:
                rows.append((hit[0], hit[1], e["id"]))
                found.setdefault(hit[0], hit[1])
            if drl_id and e.get("agd") is not None:
                rows.append((drl_id, None, e["id"]))
        rows += [(cid, mid, None) for cid, mid in found.items()]
        return rows, None

    def _ct_series(self, events: list[dict], study_code: int | None) -> list[Row]:
        """A series whose own protocol names another region than the study, head vs not
        head (a trunk series in a 'head' trauma study, a head series in a 'TAP' study),
        gets its own nomenclator and DRL codes: the head DRLs (16 cm phantom) and the body
        DRLs must not be mixed. Series that name no region, or the same kind, follow the
        study."""
        rows: list[Row] = []
        study_head = self._is_head(study_code)
        for e in events:
            if e.get("is_localizer"):
                continue
            own = self.match("ct", "protocol", e.get("protocol"))
            if not own or own[0] == study_code:
                continue
            if study_code is not None and self._is_head(own[0]) == study_head:
                continue
            cid, mid = own
            rows.append((cid, mid, e["id"]))
            rows += [(dst, None, e["id"]) for dst in self.drl_codes(cid, None)
                     if self.code_key[dst][0] in DRL_SYSTEMS]
        return rows

    def _is_head(self, code_id: int | None) -> bool:
        return code_id is not None and self.code_key.get(code_id, ("", ""))[1] in HEAD_CT

    def contrast_variant(self, code_id: int, contrast: str | None) -> int:
        """National CT codes have a contrast variant (C -> CSC): use it for contrast exams."""
        if contrast not in ("C", "NC", "MF"):
            return code_id
        key = self.code_key.get(code_id)
        if key is None or key[0] != "ro-insp-1255-ct":
            return code_id
        return self.code_id.get((key[0], key[1] + "SC"), code_id)


# ------------------------------------------------------------------ batch run

_STUDY_COLS = (Study.id, Study.modality, Study.study_description, Study.procedure_name,
               Study.requested_procedure)
_EVENT_COLS = (Event.id, Event.study_id, Event.protocol, Event.anatomy, Event.view,
               Event.is_localizer, Event.event_type, Event.comment, Event.dlp, Event.agd,
               Event.laterality, Event.extra_json)


def run(session: Session, study_ids: Iterable[int] | None = None,
        progress: Callable[[str], None] | None = None,
        classifier: Classifier | None = None) -> Counter:
    """(Re)classify the given studies, or all. Returns counters."""
    clf = classifier or Classifier(session)
    stats: Counter = Counter()
    conn = session.connection()
    if study_ids is None:
        lo = session.scalar(select(func.min(Study.id))) or 0
        hi = session.scalar(select(func.max(Study.id))) or -1
        chunks = ((a, min(a + BATCH - 1, hi)) for a in range(lo, hi + 1, BATCH))
        where = lambda col, ab: col.between(*ab)  # noqa: E731
    else:
        ids = sorted(set(study_ids))
        chunks = (ids[i:i + BATCH] for i in range(0, len(ids), BATCH))
        where = lambda col, chunk: col.in_(chunk)  # noqa: E731
    started = dt.datetime.now()
    for n, chunk in enumerate(chunks):
        studies = [dict(r._mapping) for r in conn.execute(
            select(*_STUDY_COLS).where(where(Study.id, chunk)))]
        if not studies:
            continue
        sids = [s["id"] for s in studies]  # not `ids`: the chunk generator slices that list
        manual = set(conn.scalars(select(Classification.study_id).where(
            Classification.study_id.in_(sids), Classification.mapping_id.is_(None),
            Classification.status == ClassificationStatus.confirmed)))
        events: dict[int, list[dict]] = defaultdict(list)
        for r in conn.execute(select(*_EVENT_COLS).where(Event.study_id.in_(sids))
                              .order_by(Event.id)):
            events[r.study_id].append(dict(r._mapping))
        rows, contrast = [], []
        for s in studies:
            if s["id"] in manual:
                stats["manual_kept"] += 1
                continue
            res = clf.classify(s, events.get(s["id"], []))
            rows.extend(res.rows)
            stats["studies"] += 1
            stats["classified" if any(r["event_id"] is None for r in res.rows)
                  else "unclassified"] += 1
            if res.contrast:
                contrast.append({"sid": s["id"], "cm": res.contrast})
        todo = [i for i in sids if i not in manual]
        conn.execute(delete(Classification).where(Classification.study_id.in_(todo)))
        if rows:
            conn.execute(insert(Classification), rows)
            stats["rows"] += len(rows)
        if contrast:
            from sqlalchemy import bindparam

            conn.execute(update(Study.__table__)
                         .where(Study.__table__.c.id == bindparam("sid"))
                         .values(contrast_mode=bindparam("cm")), contrast)
        if progress and n % 50 == 49:
            progress(f"{stats['studies']} studies, {stats['rows']} rows, "
                     f"{(dt.datetime.now() - started).total_seconds():.0f} s")
    return stats


def set_mapping(session: Session, family: str, fld: str, raw: str, code: Code | None,
                ) -> CodeMapping | None:
    """Record a human decision for one text; ``code=None`` removes it (rules apply again)."""
    text = normalise(raw)
    existing = session.scalar(select(CodeMapping).filter_by(
        modality=family, match_field=fld, match_value=text))
    if code is None:
        if existing is not None:
            session.delete(existing)
        session.flush()
        return None
    m = existing or CodeMapping(modality=family, match_field=fld, match_value=text,
                                code_id=code.id)
    m.code_id, m.status = code.id, ClassificationStatus.confirmed
    session.add(m)
    session.flush()
    return m


def studies_with_text(session: Session, family: str, fld: str, raw: str) -> list[int]:
    """Study ids whose field normalises to the same text as ``raw`` (to reclassify)."""
    text = normalise(raw)
    mods = FAMILY_MODALITIES.get(family, [])
    if fld in EVENT_FIELDS:
        col = getattr(Event, fld)
        values = [v for v in session.scalars(
            select(col).join(Study, Study.id == Event.study_id)
            .where(Study.modality.in_(mods)).distinct()) if normalise(v) == text]
        if not values:
            return []
        return list(session.scalars(select(Event.study_id).where(col.in_(values)).distinct()))
    col = getattr(Study, fld)
    values = [v for v in session.scalars(select(col).where(Study.modality.in_(mods)).distinct())
              if normalise(v) == text]
    if not values:
        return []
    return list(session.scalars(select(Study.id).where(col.in_(values))))
