"""The regulatory framework page: the normative documents, read from the bundled seeds.

``seeds/regulations.toml`` holds the text (scope, summary, obligations). Everything else is read
from the files that already carry the document, so it is written once: the code lists from
``seeds/codes``, the age and weight bands from ``group_schemes.toml``, the DRL sets from
``reference_sets.toml``, the report layouts (table models) from the specs, and which nomenclator
codes lead to each national code from ``crosswalk.csv``.
"""

from __future__ import annotations

import csv
import tomllib
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

SEEDS = Path(__file__).resolve().parent / "seeds"


def _toml(name: str) -> dict:
    with (SEEDS / name).open("rb") as fh:
        return tomllib.load(fh)


def _csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _band_label(b: dict) -> str:
    return b.get("label") or b["key"]


def _table_model(spec) -> dict:
    """The layout of a report: its sheets and columns, as the spec writes them."""
    body = spec.body
    out = {"id": spec.id, "title": spec.title, "kind": spec.kind, "legal": spec.legal,
           "authority": spec.authority, "formats": spec.formats, "deadline": spec.deadline,
           "rules": [{"name": n, "value": v, **spec.rules_meta.get(n, {})}
                     for n, v in spec.rules.items()]}
    if spec.kind == "table":
        schemes = {s["key"]: s for s in _toml("group_schemes.toml")["scheme"]}

        def bands(key):
            return [_band_label(b) for b in schemes.get(key, {}).get("bands", [])]
        out["note"] = (body.get("table") or {}).get("note")
        out["sheets"] = [{
            "title": s.get("title"), "system": s.get("system"),
            "count_bands": bands(s.get("count_scheme")), "mean_bands": bands(s.get("mean_scheme")),
            "by_type": bool(s.get("has_type")),
            "quantities": [{"label": q.get("label"), "unit": q.get("unit")} for q in s.get("quantity", [])],
        } for s in body.get("sheet", [])]
    elif spec.kind == "records":
        out["families"] = [{
            "title": f.get("title"), "file": f.get("file"), "system": f.get("system"),
            "columns": [c.get("header") for c in f.get("column", [])],
            "sheets": [{"name": s.get("name"), "codes": s.get("codes", [])} for s in f.get("sheet", [])],
        } for f in body.get("family", [])]
    else:
        cols = body.get("column") or body.get("columns") or []
        out["columns"] = [c.get("header") or c.get("label") for c in cols if isinstance(c, dict)]
    return out


@lru_cache(maxsize=1)
def documents() -> list[dict]:
    from .specs import loader

    systems = {s["key"]: s for s in _toml("systems.toml")["system"]}
    schemes = {s["key"]: s for s in _toml("group_schemes.toml")["scheme"]}
    sets = {s["key"]: s for s in _toml("reference_sets.toml")["set"]}
    specs = loader.discover(None).specs
    out = []
    for d in _toml("regulations.toml")["document"]:
        doc = {k: v for k, v in d.items() if k not in ("systems", "schemes", "reference_sets", "specs", "obligation")}
        doc["obligations"] = d.get("obligation", [])
        doc["systems"] = [{"key": k, "name": systems[k]["name"], "source": systems[k].get("source"),
                           "codes": len(_csv(SEEDS / "codes" / f"{k}.csv"))}
                          for k in d.get("systems", []) if k in systems]
        doc["schemes"] = [{"key": k, "name": schemes[k]["name"], "parameter": schemes[k].get("parameter"),
                           "source": schemes[k].get("source"),
                           "bands": [_band_label(b) for b in schemes[k].get("bands", [])]}
                          for k in d.get("schemes", []) if k in schemes]
        doc["reference_sets"] = [{"key": k, "name": sets[k]["name"], "notes": sets[k].get("notes"),
                                  "values": len(_csv(SEEDS / "drl" / f"{k}.csv"))}
                                 for k in d.get("reference_sets", []) if k in sets]
        doc["tables"] = [_table_model(specs[k]) for k in d.get("specs", []) if k in specs]
        out.append(doc)
    return out


@lru_cache(maxsize=32)
def codes(system: str) -> list[dict] | None:
    """One code list, each code with the nomenclator codes (and projections) that lead to it."""
    if system not in {s["key"] for s in _toml("systems.toml")["system"]}:
        return None
    sources: dict[str, list[str]] = defaultdict(list)
    for r in _csv(SEEDS / "crosswalk.csv"):
        if r["to_system"] == system:
            views = "" if r["views"] in ("", "*") else f" ({r['views'].replace('|', '/')})"
            sources[r["to_code"]].append(r["from_code"] + views)
    return [{"code": r["code"], "meaning": r["meaning"], "chapter": r["chapter"] or None,
             "modality": r["modality"] or None, "from": sources.get(r["code"], [])}
            for r in _csv(SEEDS / "codes" / f"{system}.csv")]
