# Dozimetrix documentation

Start with the [project README](../README.md) for what Dozimetrix does, and
[INSTALL.md](../INSTALL.md) to install it.

## Running it

| Document | What it covers |
|---|---|
| [INSTALL.md](../INSTALL.md) | The installer, choosing generic or a country pack, rootless and Docker installs, updating, troubleshooting |
| [compliance.md](compliance.md) | GDPR and Romanian law: legal bases, data map, security measures, data subjects' rights, identifier retention, DPIA and Art. 30 templates, NIS2, and the medical device (MDR) status |
| [deploy.md](deploy.md) | Production: services, reverse proxy, OpenRC, backups, maintenance, HIS/RIS, DICOM nodes, image quality, local DRLs, GDPR subject access |
| [hardware-requirements.md](hardware-requirements.md) | Sizing by number of studies and rooms, measured on a 600k-study database |
| [country-packs.md](country-packs.md) | The generic core, the Romanian pack, the population setting, and how to add a country |
| [specs.md](specs.md) | Report specs: describe an export or a national form in a TOML file |
| [examples/](examples/) | Example specs (cohort, monthly return), CT k-factors, a site plugin |

## How it works

| Document | What it covers |
|---|---|
| [design.md](design.md) | The design record: principles, data model, ingestion, exports, security, and the decisions |
| [nomenclature.md](nomenclature.md) | The Dozimetrix exam and indication nomenclatures and the crosswalk to DRL exams |
| [image-quality.md](image-quality.md) | How DX/CR images are scored, the radiologists' blind grading, and calibration |
| [openrem-analysis.md](openrem-analysis.md) | What OpenREM does, used as the goals for a modern replacement (no code reused) |
| [roadmap-features.md](roadmap-features.md) | Features of commercial dose monitors, and which are built |

## Interface

| Document | What it covers |
|---|---|
| [design-rules.md](design-rules.md) | The interface decisions every new screen follows |
| [frontend-brief.md](frontend-brief.md) | The original frontend design brief |
| [ui-handoff.md](ui-handoff.md) | Findings from running the UI on real data |
| [branding/](branding/README.md) | Name, logo, palettes and chart colours |
| [screenshots/](screenshots/) | The screenshots used in the README (from a live install, de-identified) |

## Quality and AI assistance

| Document | What it covers |
|---|---|
| [../AI_DISCLOSURE.md](../AI_DISCLOSURE.md) | Which AI assistants wrote code, and how their output is checked |
| [ai-criticism.md](ai-criticism.md) | Common criticisms of AI-assisted projects, and the answers here |
| [quality-audit.md](quality-audit.md) | An audit against those criticisms, with what was fixed |
| [../CONTRIBUTING.md](../CONTRIBUTING.md) | How to build, test and submit a change |
| [../SECURITY.md](../SECURITY.md) | How to report a vulnerability |
