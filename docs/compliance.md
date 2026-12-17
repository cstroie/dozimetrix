# Compliance: data protection, security and regulatory status

This page is for the hospital's data protection officer (DPO), the radiation protection expert
and whoever decides to install Dozimetrix. It says what the program does for each obligation and
what remains for the hospital to do. It is a technical description, **not legal advice**. Check
the articles it cites against the official texts.

The hospital is the **controller** of the data. Dozimetrix is software the hospital runs on its
own servers. No patient data leaves the installation unless someone exports or sends it.

## 1. Why the data is processed: legal bases

| Processing | Legal basis (to confirm with the DPO) |
|---|---|
| Recording patient doses, comparing them with DRLs, investigating unusual exposures | Directive 2013/59/Euratom (art. 56, 58) and its national transposition; GDPR art. 6(1)(c) legal obligation and art. 9(2)(h) health care / 9(2)(i) public health |
| National returns (Romania: INSP quarterly, OMS 1255/2016; the annual art. 12 DRL return; OMS 838/2025 DRLs) | GDPR art. 6(1)(c); art. 9(2)(i) |
| Processing the national identification number (CNP) | Romanian Law 190/2018, art. 4: allowed under a legal obligation, with safeguards (pseudonymisation, access control, audit, a DPO) |
| The anonymised paediatric survey | Anonymised before it leaves the site (month only, pseudonymous codes): see section 4 |

## 2. Data map

| Data | Comes from | Kept in | Who sees it |
|---|---|---|---|
| Patient ID (CNP), name, birth date, sex | DICOM headers and dose reports; the HIS | `patient` table | Only the **pid** role, one patient at a time, and each view is audit-logged. Everyone else sees the keyed pseudonym `P-XXXXX-XXXXX` |
| Accession number, study texts, physicians, operators | DICOM | `study` table | Signed-in users; exports according to role |
| Doses, technique, age, weight, height, pregnancy, indications | DICOM, RDSR, OCR, HIS, CSV imports | `study`, `event` | Signed-in users |
| Images (DX/CR, for quality scoring) | DICOM | spool, kept for a configurable number of days | **reader** role, each opening audited |
| Users, the audit log, sign-in failures | Dozimetrix | `app_user`, `audit_log` | admin |
| Backups | `deploy/backup` | the backup folder and `DEST` | the host's administrators |

**Recipients:** INSP and the national survey centre receive the returns and the anonymised survey.
The HIS is only queried, nothing is sent to it. E-mail and ntfy notifications carry **no patient
identifiers** (`notify.py`).

## 3. Security measures (GDPR art. 32)

| Measure | Where |
|---|---|
| Pseudonymisation: keyed HMAC pseudonyms, identifiers shown only to the pid role | `security.py`, `api/data.py` |
| Access control by role: viewer, pid, exporter, reader, importer, admin | `users.py` |
| Two-step sign-in (TOTP), **required for admin and pid** by default, with an optional "trust this device" | `totp.py`, `api/routes/mfa.py`, [deploy.md](deploy.md) |
| Password hashing (scrypt), throttled sign-in, brute-force alerts, sessions revocable everywhere | `security.py`, `api/hardening.py`, `loginwatch.py` |
| Secrets in the database (HIS, SMTP and TOTP keys) encrypted with a key held outside the database | `secretbox.py` |
| Audit log of every identifier reveal, export and admin change | `audit_log`; Admin → Audit |
| Backups: daily, checked weekly; **encryption with age and an off-host copy recommended**, and the services board warns when either is missing | `deploy/backup/`, [deploy.md](deploy.md) |
| Transport: HTTPS through a reverse proxy, Secure and SameSite=strict cookies | [deploy.md](deploy.md) |

**Left to the hospital:** encrypting the server's disk (Dozimetrix does not encrypt the database
files), patching the operating system, network segmentation, keeping the backup key away from
the server, and reviewing the audit log.

## 4. Data subjects' rights

| Right | How |
|---|---|
| Access (art. 15) | `dozimetrix patient export`: everything stored about one patient, audit-logged ([deploy.md](deploy.md#subject-access-requests-gdpr-art-15)) |
| Rectification (art. 16) | Weight and height: the audited import (Admin → Data quality, `dozimetrix sizes`). Dose values come from the modality, so a wrong one is checked and corrected at the modality, then imported again |
| Restriction (art. 18) | **Dispute** on the study page (admin): the patient's studies leave the DRL statistics until the dispute is closed. They stay in the statutory activity counts and the alerts. Audited |
| Erasure (art. 17) | Not offered. Dose records of medical exposures are kept under a legal retention duty (art. 17(3)(b), (c)). See section 5 for removing identifiers |
| Objection (art. 21) | Does not apply to processing required by law (art. 6(1)(c)) |

## 5. Storage limitation (art. 5(1)(e))

Admin → Settings → "Remove patient identifiers after (years without a new study)". It is off by
default and can be set from 5 to 100 years. When set, the nightly maintenance removes the patient
ID, name, birth date, accession numbers and HIS identifiers of patients with no study in that
time. Doses, age, sex and the pseudonym stay, so statistics and past reports do not change. One
audit row records the counts.

The records that remain are **pseudonymous, not anonymous**: with the site secret, a returning
patient is linked to them again. **The hospital sets the period** from the retention required for
medical exposure records under national law. Dozimetrix does not presume it.

## 6. Templates for the DPO

### 6.1 Record of processing activities (art. 30)

| Field | Fill in |
|---|---|
| Controller, contact, DPO | *the hospital* |
| Purpose | Recording and optimising patient radiation doses; diagnostic reference levels; statutory reporting |
| Categories of data subjects | Patients examined with ionising radiation (incl. children) |
| Categories of data | Identification (ID/CNP, name, birth date, sex); health (doses, exam, indication, weight, height, pregnancy) |
| Recipients | INSP; national survey centre (anonymised); none other by default |
| Transfers outside the EU | None (self-hosted) |
| Retention | *the hospital's period*; identifier removal set in Admin → Settings |
| Security measures | Section 3 |

### 6.2 Data protection impact assessment (art. 35): skeleton

Large-scale processing of health data and of a national identification number usually needs a
DPIA (see the national authority's list).

1. **Description:** the system and data flows (section 2), purposes and legal bases (section 1).
2. **Necessity and proportionality:** why each data item is needed. Identifiers are needed to
   link a patient's studies (cumulative dose, repeats) and for the HIS lookup. The pseudonym is
   shown everywhere else.
3. **Risks:**
   - unauthorised access to identifiers;
   - a stolen backup;
   - a compromised admin account;
   - wrong data leading to a wrong DRL or a missed alert;
   - re-identification from exported files.
4. **Measures:** section 3. List the hospital's own measures too (disk encryption, network,
   backup key custody, audit review, training).
5. **Residual risk and sign-off:** DPO opinion, decision, review date.

## 7. Other EU rules

- **Medical Device Regulation (EU) 2017/745.** See section 8.
- **NIS2 (Directive (EU) 2022/2555; in Romania, OUG 155/2024).** The hospital may be a covered
  entity. Dozimetrix helps with access control, two-step sign-in, logging, health checks and
  backups, but the hospital's own risk management and incident reporting obligations remain.
- **Cyber Resilience Act (EU) 2024/2847.** Free and open-source software that is not monetised
  is outside its scope. Revisit this if Dozimetrix is ever sold or offered with paid support.
- **AI Act (EU) 2024/1689.** The image-quality score is rule-based, not machine learning. Revisit
  this if the planned calibration from radiologists' grades turns it into a trained model.

## 8. Intended purpose and medical device status (draft)

> **Draft intended purpose.** Dozimetrix collects radiation dose information from imaging
> equipment and presents it, in aggregate, for dose management, optimisation and regulatory
> reporting by medical physicists and radiologists: comparison with diagnostic reference levels,
> trends, equipment and protocol review, and the national returns. Per-patient values, alerts,
> skin dose maps and image-quality suggestions are **advisory**. They prompt a review by a
> qualified person, who checks them against the modality. They are not used to diagnose, to
> decide on a patient's treatment, or to decide whether to perform an examination.

**Why this matters.** Under MDR Rule 11, software that gives information used for diagnostic or
therapeutic decisions is a medical device, class IIa or higher. Several commercial dose monitors
are CE-marked. The following outputs come closest to that line if they are relied on clinically:

- the estimated skin dose map and the peak skin dose;
- the fluoroscopy "substantial radiation dose level" alerts that start a patient follow-up;
- the cumulative-dose alerts for one patient;
- the image-quality suggestions.

A disclaimer alone does not decide the status. The intended purpose, the labelling and how the
outputs are actually used do.

**Options:**

- **Use in the hospital that develops it.** The health-institution exemption (MDR art. 5(5)) may
  apply. Its conditions include an appropriate quality management system, documentation, a
  public declaration, and a justification that no equivalent device on the market meets the
  need.
- **Use by other hospitals.** The art. 5(5) exemption does not cover them. Whether giving away
  open-source software counts as "placing on the market" needs a regulatory opinion. Get that
  opinion **before** promoting Dozimetrix to other sites.

**Open item:** obtain that regulatory opinion and record the decision here.
