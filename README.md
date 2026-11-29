# Dozimetrix

**Open-source patient radiation exposure monitoring for medical imaging.**

Dozimetrix collects radiation dose data from imaging equipment. It covers CT, radiography (DX/CR), fluoroscopy (RF/XA) and mammography, with nuclear medicine planned. The data is normalised into one database, where you can do the following:

- browse studies and individual irradiation events;
- build dose statistics per protocol, procedure and device (median, boxplot, histogram, trends over time) to support **diagnostic reference levels** and optimisation;
- export data for audits and national surveys;
- raise alerts on high and cumulative fluoroscopy doses;
- ingest data automatically from modalities and PACS: DICOM store, query/retrieve, RDSR and image headers, with vendor-specific adapters.

Dozimetrix is a modern alternative to [OpenREM](https://openrem.org/) and can import an existing OpenREM database.

> **Status:** early design phase. See [`docs/design.md`](docs/design.md) and [`docs/openrem-analysis.md`](docs/openrem-analysis.md).
> Reports and exports are spec files you can add yourself: [`docs/specs.md`](docs/specs.md).

## Stack

- Python 3.12, FastAPI, SQLAlchemy 2 and Alembic.
- pydicom and pynetdicom.
- MariaDB (production) or SQLite (development).
- A lightweight web UI with ECharts.
- Few dependencies by design.

## Not a medical device

Dozimetrix supports dose monitoring and optimisation. It is not a certified medical device and must
not be the only basis for a clinical decision about an individual patient. Check its numbers against
the modality before acting on them.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md) and [AI_DISCLOSURE.md](AI_DISCLOSURE.md):
this project is written with AI assistance, and that file says how the output is checked.

## Licence

MIT. See [LICENSE](LICENSE). Third-party components: [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).
