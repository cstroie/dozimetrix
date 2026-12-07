# The Dozimetrix nomenclatures

Dozimetrix classifies every study into its own lists first. They are the application's
classification, not a regulation. The crosswalk (`seeds/crosswalk.csv`) maps them to the DRL
exams (RP 185) and, in a country pack, to the national codes.

| list                | what                                      | file                                  |
|---------------------|-------------------------------------------|---------------------------------------|
| `nom-ct`            | CT exams, CT angiography (`CTA-`), CT-guided procedures (`CTI-`) | `seeds/codes/nom-ct.csv` |
| `nom-ct-contrast`   | CT protocol: N, C, NC, MF                 | `seeds/codes/nom-ct-contrast.csv`     |
| `nom-rx`            | radiography (`XR-`) and fluoroscopy (`FL-`) exams | `seeds/codes/nom-rx.csv`      |
| `nom-rx-projection` | radiographic projections                  | `seeds/codes/nom-rx-projection.csv`   |
| `nom-indications`   | clinical indications, by chapter (`NEU-`, `ENT-`, `CVS-`, `RSP-`, `BRS-`, `GIT-`, `URO-`, `GYN-`, `MSK-`, `ONC-`, `TRA-`, `PED-`, `OTH-`) | `seeds/codes/nom-indications.csv` |

Multi-region CT exams are named by the first and last region they cover, two letters each
(HD head, NK neck, CH chest, AB abdomen, PV pelvis): `CT-ABPV` abdomen + pelvis, `CT-CHPV`
chest to pelvis, `CT-HDPV` head to pelvis.

Codes and names are English. A country pack can give the names in its language without
changing the codes (`packs/<cc>/seeds/names/`, see docs/country-packs.md); the Romanian pack
does.

The projection and contrast codes (LL, DD, MF, ...) stayed as they were in v2.0: they are also
the view and contrast tags stored on exposures, studies and DRL rows.

## Version 2.0 (December 2026)

Version 1 had Romanian codes and list names starting with `ro-` (`ro-nom-ct`, `CT-CR`,
`RG-TH`, `TRM-TCE`). Version 2.0 renamed them; `seeds/nomenclator_renames.csv` lists every
pair. The database migration `d2e8f4a6b1c3` renames the stored lists and codes in place, so
human mappings, classifications, indications and reference values keep pointing at them.
Searches written with the old codes (`exam:CT-CR`, `ind:TRM-*`) still work.

Upgrading an existing installation, in this order:

```sh
dozimetrix migrate     # renames lists and codes (back up first, as for any migration)
dozimetrix seed        # writes the names: English, or the country pack's
```

Running `seed` before `migrate` is refused by the migration (both old and new lists would
exist); restore the backup, then migrate and seed. The first nightly maintenance afterwards
reclassifies every study once, because the rule files changed; the result is the same.
