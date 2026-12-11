# Country packs and the population examined

Dozimetrix has a generic core: DICOM collection, classification, dose statistics, local DRLs,
alerts, and the European and ICRP references (RP 185, ICRP 135, Directive 2013/59/Euratom). A
**country pack** adds what one country's regulations require. Exactly one pack is active. It is
chosen once, in the first-run wizard, and cannot be changed afterwards: one installation serves
one country. Admin → Settings shows the pack but cannot change it.

| pack      | national DRLs        | national reports                                   | patient ID |
|-----------|----------------------|----------------------------------------------------|------------|
| `generic` | none (RP 185 only)   | none                                               | none       |
| `ro`      | OMS 838/2025         | INSP 1255 quarterly, art. 12, OMS 1245 DRL trend, SDNP paediatric survey | CNP |

Under the generic pack, a new install compares doses with European references only. It hides the
national reports and their deadlines, does not parse patient IDs, and prints the patient dose
statement in English. Before packs existed, every install was Romanian, so an install with no
pack chosen stays on `ro` if its setup wizard was done or it holds the OMS 838 codes (an install
older than the wizard); the nomenclature v2.0 migration writes that choice down.

## Choosing at install

The first-run wizard (`/setup`) offers every pack found under `dozimetrix/packs/`. It also asks for
the population examined, which the admin can change later. A comparison table of the two packs
and the advice "no pack for your country yet? choose `generic`" are in
[INSTALL.md](../INSTALL.md#decide-before-the-wizard-generic-or-a-country-pack). After the wizard,
the pack is fixed: changing country means a new installation. Stored doses can still be moved: `dozimetrix rdsr` writes
them as dose SRs (IHE REM), and `dozimetrix import` reads those into the new installation.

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

A pack's `seeds/` folder holds seed files with the core's names, read after the core's. One of
them is `seeds/workspaces.toml`, the default chart workspaces: one per modality and body region
(CT head, chest, abdomen and pelvis; DX chest, skull, pelvis, spine, extremities; RF, XA, MG, NM,
PET), 3–4 panels each, published to everyone as shared workspaces. A pack adds its own, replaces
one by giving the same name, or leaves one out with `skip = true`. They are added once, after the
first account exists, and follow the population: on an adult-only install, panels by age group
are drawn by device. An admin may change or remove them; `dozimetrix seed` never overwrites a
change and never brings back a removed one (`app_setting` `seeds.workspaces`).

In code, ask `pack.active(session)` (dozimetrix/pack.py) and never test a country key. A page
asks `GET /api/pack` (web/assets/js/core/pack.js).

### Adding a country

A pack is built from the official texts, never from memory or secondary sources. To ask for one,
contact the author: open an issue with the "Country pack" template
(`.github/ISSUE_TEMPLATE/country_pack.md`), or use the contact on the maintainer's GitHub profile,
and provide the regulation on recording and reporting patient doses, the official national DRL
tables (exams, age or weight groups, quantities, units), the reporting forms or file formats with
their deadlines and recipients, and the national patient identifier's specification if it encodes
birth date or sex. Every value in the pack cites its source.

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

### What a generic installation holds

Only the core seeds: the Dozimetrix nomenclatures (`nom-*`, the app's own exam and indication
classification, not a regulation), the RP 185 exams and DRLs, and the ICRP 135 / RP 185 age and weight groups.
The OMS 838/2025 and OMS 1255/2016 code lists, the national DRLs and age groups, the crosswalk
rows to them and the rules that classify XA, NM and PET into the OMS 1255 codes are in
`packs/ro/seeds/`, and only a Romanian installation loads them. Features that group by exam use
the national DRL exams where the pack has them, else the nomenclator (scan length, repeats,
collimation, CT effective-dose regions, operator doses, drift alerts) or the RP 185 exams (local
DRLs, the ICRP 135 grid). Age groups are the national ones, else ICRP 135 extended. Without a
national list, XA, mammography and NM studies are not classified into exam codes.

### Names in the country's language

A pack can name the core lists in its own language without changing their codes:
`packs/<cc>/seeds/names/systems.toml` (the list names) and `packs/<cc>/seeds/names/<list>.csv`
(columns `code, meaning, chapter, attributes`). The Romanian pack keeps the Romanian names of
the nomenclatures this way (docs/nomenclature.md).

### Still to do

- The Romanian report code (`reports/insp1255.py`, `art12.py`, `trend.py`, `aggregate.py`) is in
  the core package. It is reachable only under the `ro` pack.
- Report sheet headers written in Python (`specs/kinds/*`) are in Romanian.

## Population examined

Set in **Admin → Settings** (`app_setting` key `population`):

- `paediatric`: a children's hospital. Age groups are the national DRL groups, or the RP 185 ones.
- `mixed` (the default): children and adults. Age groups are the national groups, or RP 185
  plus one adult group.
- `adult`: no children. Paediatric-only reports are hidden (the ICRP 135 / RP 185 grid and
  summary, and the national paediatric survey). Age grouping has a single adult group above
  18 years. A spec marks itself children-only with `paediatric = true` in its `[spec]` table.

Adult diagnostic DRLs: the European set is `ec-rp180-2014` (RP 180 part 2: the most common
national DRL per exam, from a survey of 36 countries; radiography DAP, fluoroscopy and
interventional DAP, CT DLP and CTDIvol). It is a last resort for patients of 18 years or more:
a national DRL, then RP 185, take precedence (`reference.py` for CT series; `quality.py`, `alerts.py` and the study page's exposure table for the 3 × DRL check, the `drl-2x`/`drl-5x` alerts and radiography DAP). The ESD and mammography values of
the publication are not seeded. Studies classified before this set existed need re-classifying
to reach it.
