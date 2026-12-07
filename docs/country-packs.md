# Country packs and the population examined

Dozimetrix has a generic core: DICOM collection, classification, dose statistics, local DRLs,
alerts, and the European and ICRP references (RP 185, ICRP 135, Directive 2013/59/Euratom). A
**country pack** adds what one country's regulations require. Exactly one pack is active. It is
chosen in the first-run wizard and can be changed in **Admin → Settings → Country and patients**.

| pack      | national DRLs        | national reports                                   | patient ID |
|-----------|----------------------|----------------------------------------------------|------------|
| `generic` | none (RP 185 only)   | none                                               | none       |
| `ro`      | OMS 838/2025         | INSP 1255 quarterly, art. 12, OMS 1245 DRL trend, SDNP paediatric survey | CNP |

Under the generic pack, a new install compares doses with European references only. It hides the
national reports and their deadlines, does not parse patient IDs, and prints the patient dose
statement in English. Before packs existed, every install was Romanian, so an install whose setup
wizard was already done and that has no pack chosen stays on `ro`.

Switching packs deletes nothing. The seed data of every pack stays loaded, and so do the studies
classified under it. The only change is what is compared, shown and reported.

## What a pack is

A folder under `dozimetrix/packs/<key>/`:

```
packs/ro/
  pack.toml          the manifest (below)
  specs/*.toml       the country's report specs (docs/specs.md); listed only under this pack
  regulations.toml   its normative documents, shown on the Regulatory framework page
```

`pack.toml` names the parts of the shared seed data the country uses, by role:

```toml
key = "ro"
name = "România"
name_en = "Romania"
country = "RO"
language = "ro"                   # the language of documents for patients
drl_system = "ro-drl-ms838-2025"  # exam code system of the national DRLs ("" = none)
drl_set = "ro-ms838-2025"         # the national DRL set (seeds/reference_sets.toml)
drl_label = "OMS 838/2025"        # how the UI cites it
age_scheme = "ro-drl-age"         # its age groups (seeds/group_schemes.toml)
id_schemes = ["ro_cnp"]           # national ID parsers (nationalid.KNOWN), tried in order
```

In code, ask `pack.active(session)` (dozimetrix/pack.py) and never test a country key. A page
asks `GET /api/pack` (web/assets/js/core/pack.js).

### Adding a country

1. Copy `packs/generic` to `packs/<cc>` and fill in the manifest.
2. Add its DRLs as a reference set: a code system in `seeds/systems.toml` with its codes in
   `seeds/codes/`, the set in `seeds/reference_sets.toml` with its values in `seeds/drl/`,
   and, if they are new, the age groups in `seeds/group_schemes.toml`. Map the nomenclator
   exams to its codes in `seeds/crosswalk.csv`. Transcribe the values from the official
   publication and cite it in `source`.
3. Write its report formats as specs in `packs/<cc>/specs/`. A format that a spec cannot express
   needs a report module, like `reports/insp1255.py`, and its endpoint must call
   `pack.require(session, "<cc>")`.
4. If the country has a national ID that encodes birth date and sex, add a parser to
   `nationalid.KNOWN` and list it in `id_schemes`.

### Not yet country-neutral

- The OMS 838/2025 exam list and its age groups are still the shared exam grid. Local DRLs,
  drift alerts and the CT effective-dose regions are built on them, under every pack. Under
  another pack they are only internal groups, never compared with Romanian values.
- The classification rules (`seeds/classify_rules.toml`, `protocols.py`, `rxprotocols.py`)
  also match Romanian protocol words. In any other language these patterns simply never match.
- Report sheet headers written in Python (`specs/kinds/*`) are in Romanian.

## Population examined

Set in **Admin → Settings** (`app_setting` key `population`):

- `paediatric`: a children's hospital. Age groups are the national DRL groups, or the RP 185 ones.
- `mixed` (the default): children and adults. Age groups are the national groups, or RP 185
  plus one adult group.
- `adult`: no children. Paediatric-only reports are hidden (the ICRP 135 / RP 185 grid and
  summary, and the national paediatric survey). Age grouping has a single adult group above
  18 years. A spec marks itself children-only with `paediatric = true` in its `[spec]` table.

There are no adult diagnostic DRLs yet. The European adult values (RP 180) still have to be
transcribed from the publication into a reference set.
