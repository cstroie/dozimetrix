<p align="center">
  <img src="dozimetrix/web/assets/img/favicon.svg" width="88" alt="Dozimetrix logo: a D holding a rising dose curve">
</p>

<h1 align="center">Dozimetrix</h1>

<p align="center">
  <b>Open-source patient radiation dose monitoring for CT, radiography, fluoroscopy and mammography.</b><br>
  Collect every dose from your modalities and PACS, compare it with diagnostic reference levels,
  catch the outliers, and file the regulatory reports, paediatrics first.
</p>

<p align="center">
  <a href="https://github.com/cstroie/dozimetrix/actions/workflows/ci.yml"><img src="https://github.com/cstroie/dozimetrix/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-MIT-blue.svg" alt="MIT licence"></a>
  <img src="https://img.shields.io/badge/python-3.12%2B-blue.svg" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/database-MariaDB%20%7C%20SQLite-4a6.svg" alt="MariaDB or SQLite">
  <img src="https://img.shields.io/badge/DICOM-RDSR%20%C2%B7%20C--STORE%20%C2%B7%20Q%2FR-8a6.svg" alt="DICOM RDSR, C-STORE, query/retrieve">
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#features">Features</a> ·
  <a href="#one-install-one-country">Country packs</a> ·
  <a href="#screenshots">Screenshots</a> ·
  <a href="INSTALL.md">Install guide</a> ·
  <a href="docs/README.md">Documentation</a>
</p>

![The overview: studies per modality this week, the alert queue, doses against the national DRLs, each room this week against its usual, feed health and the services](docs/screenshots/overview.png)

## Why Dozimetrix

The 2013/59/Euratom directive, and the national laws built on it, ask every imaging department to
record patient doses, compare them with **diagnostic reference levels (DRLs)**, investigate
unusual exposures and report to the authority. Commercial dose monitors do this for a licence fee
per room. [OpenREM](https://openrem.org/) does it for free, but it shows its age.

Dozimetrix is a free, modern alternative:

- **It reads what your equipment already sends.** That includes RDSR dose reports, image headers,
  query/retrieve from the PACS, OCR of dose screenshots, and weights and indications from the HIS.
- **It is built for children.** Age and weight bands follow ICRP 135 and RP 185, patient weights
  come from the chart (or are estimated and marked as such), and alerts cover repeated CT in a child.
- **It turns doses into decisions.** It flags DRL exceedances, dose creep per room, exposure-index
  drift and repeats, and scores the image quality next to the dose.
- **It does the paperwork.** National reports are spec files: the quarterly return is one click,
  and a new country's form is a TOML file, not a code change.
- **It stays small.** It uses Python, FastAPI and SQLAlchemy, with plain HTML and JavaScript on the
  front end: no npm and no build step. A strict dependency budget keeps it maintainable by one
  hospital physicist.
- **It is real.** It is developed against a live hospital feed of **more than 800,000 studies from
  a dozen rooms** (CT, DX/CR, RF, angiography). It can import an existing OpenREM database.

## Features

| Area | What you get |
|---|---|
| **Collection** | DICOM C-STORE receiver, scheduled query/retrieve (C-FIND/C-GET) with back-fill, RDSR (CT, projection X-ray, radiopharmaceutical), DX/CR image headers, OCR of scanners that only send a dose screenshot, and vendor adapters. A per-room feed-health board flags stale feeds. |
| **Patient size** | Weight and height from the HIS/RIS request, the chart or the DICOM header, with the source shown. WHO weight-for-age checks catch implausible values. SSDE is computed from the scanner's water-equivalent diameter. |
| **Studies** | A fast, filterable list per modality with a query language (`dlp:>700 age:<5 exam:CT-HEAD`), saved queries, and CSV/XLSX export. The study page shows each series or exposure against its DRL, effective dose, running Ka,r for fluoroscopy, and an estimated **skin dose map**. |
| **DRLs** | National DRLs (from the country pack), EU RP 185 / RP 180 and ICRP 135 grids, and **local DRLs** computed from your own data per exam, age or weight band and room. The ICRP 135 summary and the DRL dataset are ready to submit. |
| **Charts** | Workspaces of boxplots, histograms, trends, dose vs size, workload heat maps and median-vs-DRL bars, for CT, DX/CR, RF/XA, MG, NM and PET. Ready-made workspaces per body region (CT head, chest, abdomen; DX chest, skull, pelvis, spine, extremities; fluoroscopy, angiography, MG, NM, PET) chart doses by age or weight group, per room, against the DRLs and month by month. Workspaces are shared or personal, and every chart exports to PNG or CSV. |
| **Alerts** | Rule-based alerts with the threshold editable per site: fluoroscopy substantial radiation dose levels (Ka,r, DAP, time, peak skin dose), cumulative doses over 90 days or 12 months, 2× / 5× DRL, CT head CTDIvol in children, repeats within 48 h, and room dose drift. Notifications go out by e-mail or ntfy. |
| **Analysis** | CT Dose Check (NEMA XR-25), exposure index / deviation index per room and protocol (IEC 62494-1), collimation, scan length, repeats, effective dose, patient centering, and data quality. |
| **Image quality** | Each DX/CR image is scored for exposure, noise, contrast, sharpness, processing and framing against the same room's images of the same exam, with concrete suggestions ("collimate tighter", "the mAs can be reduced"). Radiologists grade images blind in their own queue; those grades will calibrate the score (calibration is not built yet, and the score is not a diagnosis). |
| **Registers** | Follow-ups of high-dose patients, incidents, a QA register whose DAP-meter correction factors apply everywhere, regulatory reports with deadlines, and the regulatory framework, explained article by article. |
| **Reports** | National reports and audits are **spec files** ([docs/specs.md](docs/specs.md)): the INSP quarterly return, the annual art. 12 DRL return, the DRL trend, the anonymised paediatric survey, operator doses and cohort extracts. Each one previews, downloads as XLSX, and lands on the overview when it is due. |
| **Privacy and audit** | Roles: viewer, identified data, exporter, reader, admin. Patients are shown by a keyed pseudonym unless the role allows the ID. Every identifier reveal and export is audit-logged. GDPR subject-access export is included. |
| **Everywhere** | Dark and light themes with colour-blind-safe chart series, English and Romanian, a command palette (`Ctrl K`), and a phone layout with bottom navigation. |

## One install, one country

Dozimetrix has a **generic international core**: collection, statistics, local DRLs, alerts, and the
European and ICRP references (Directive 2013/59/Euratom, RP 185, RP 180, ICRP 135). What a
country's regulations add comes in a **country pack**, chosen once in the first-run wizard.

| Pack | National DRLs | National reports | Patient ID parsing | Patient documents |
|---|---|---|---|---|
| `generic` | none: RP 185 and ICRP 135 are the reference | none | none | English |
| `ro` (Romania) | OMS 838/2025 | INSP quarterly (OMS 1255/2016), art. 12 annual return, OMS 1245 DRL trend, SDNP paediatric survey | CNP (sex and birth date) | Romanian |

- **Pick `generic`** if your country has no pack yet. Everything except the national forms works,
  and doses are compared with the European references.
- **Pick your country's pack** to get its DRLs, its reporting calendar and its forms.
- **The choice is final** for that installation: one install serves one country's rules.
- **Your country is not listed?** Contact the author: open an issue with the
  [Country pack template](https://github.com/cstroie/dozimetrix/issues/new?template=country_pack.md)
  (or use the contact on the maintainer's GitHub profile) and provide your country's regulation on
  recording and reporting patient doses, the official national DRL tables, and the reporting
  forms with their deadlines. A pack is a folder of data built from those texts: a manifest, the
  DRL table, and the report formats as spec files
  ([Adding a country](docs/country-packs.md#adding-a-country)).

## Screenshots

All the screenshots come from a live installation. Accession numbers, pseudonyms, staff names and
clinical text have been replaced, and dates are shifted.

<table>
<tr>
<td width="50%"><b>Studies</b>: every study with its dose, flags and a preview<br><img src="docs/screenshots/studies.png" alt="Studies list"></td>
<td width="50%"><b>CT study</b>: each series against its DRL<br><img src="docs/screenshots/study-ct.png" alt="CT study page"></td>
</tr>
<tr>
<td><b>Charts</b>: CTDIvol as % of DRL per protocol, DLP boxplots<br><img src="docs/screenshots/charts-ct.png" alt="CT charts"></td>
<td><b>Fluoroscopy charts</b>: DAP and screening time per procedure, by age group<br><img src="docs/screenshots/charts-rf.png" alt="RF charts"></td>
</tr>
<tr>
<td><b>Fluoroscopy study</b>: running Ka,r, events and skin dose map<br><img src="docs/screenshots/study-rf.png" alt="RF study page"></td>
<td><b>Image quality</b>: scores and suggestions for every exposure<br><img src="docs/screenshots/image-quality.png" alt="Image quality panel"></td>
</tr>
<tr>
<td><b>Reference levels</b>: facility medians against the national DRLs<br><img src="docs/screenshots/drl.png" alt="DRL comparison"></td>
<td><b>Alerts</b>: the open queue with values and limits<br><img src="docs/screenshots/alerts.png" alt="Alerts"></td>
</tr>
<tr>
<td><b>Exposure index</b>: detector dose per room, targets and drift<br><img src="docs/screenshots/exposure-index.png" alt="Exposure index analysis"></td>
<td><b>Data quality</b>: completeness per room and suspicious values<br><img src="docs/screenshots/data-quality.png" alt="Data quality"></td>
</tr>
<tr>
<td><b>Regulatory reports</b>: the quarterly national return, previewed<br><img src="docs/screenshots/reports.png" alt="Regulatory report"></td>
<td><b>Regulatory framework</b>: each obligation and where it is met<br><img src="docs/screenshots/regulations.png" alt="Regulatory framework"></td>
</tr>
</table>

**On the phone:**

![Overview, CT study and alerts on a phone](docs/screenshots/phones.png)

## Quick start

On one Linux machine with `sudo`, run these steps as your own user (not root):

```sh
sudo install -d -o "$USER" -g "$USER" /opt/dozimetrix
git clone https://github.com/cstroie/dozimetrix.git /opt/dozimetrix && cd /opt/dozimetrix
./install.sh --check   # requirements only, changes nothing
./install.sh           # installs MariaDB, the app and the services, asking before each step
```

Then open `http://127.0.0.1:8104/setup`. The wizard asks for the 4-digit PIN that the installer
printed, creates the first administrator, and lets you **choose the country pack** and configure
the PACS.

There are other ways to install: rootless (`--user-mode`), Docker Compose, or by hand. All of them
are covered in **[INSTALL.md](INSTALL.md)**, with sizing in
[docs/hardware-requirements.md](docs/hardware-requirements.md).

## Documentation

| | |
|---|---|
| [INSTALL.md](INSTALL.md) | Installation, the country choice, updating, Docker, troubleshooting |
| [docs/deploy.md](docs/deploy.md) | Production deployment: reverse proxy, OpenRC, backups, maintenance |
| [docs/country-packs.md](docs/country-packs.md) | Generic core vs country packs, and how to add a country |
| [docs/specs.md](docs/specs.md) | Report specs: write an export or national form as a TOML file |
| [docs/image-quality.md](docs/image-quality.md) | How DX/CR image quality is scored and graded |
| [docs/README.md](docs/README.md) | Every other document: design, nomenclatures, OpenREM analysis, UI rules |

## Status

Dozimetrix runs every day on a hospital's live data, and new features land weekly. It is
**not a certified medical device**. It supports dose monitoring and optimisation, but must not be
the only basis for a clinical decision about a patient. Check its numbers against the modality
before acting on them. [docs/compliance.md](docs/compliance.md) has the draft intended purpose,
the GDPR material for your DPO (data map, DPIA and Art. 30 templates) and the security measures.

## Contributing

Bug reports, country packs, vendor adapters and translations are welcome. See
[CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md) and the
[code of conduct](CODE_OF_CONDUCT.md). Dozimetrix is written with AI assistance. Every change is
reviewed, tested on SQLite and MariaDB, and pushed by the maintainer;
[AI_DISCLOSURE.md](AI_DISCLOSURE.md) says how.

## Licence

MIT: see [LICENSE](LICENSE). Third-party components are listed in
[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md). No OpenREM (GPLv3) code is reused.
