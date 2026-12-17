# Deploying Dozimetrix (plain install)

A single machine runs everything: MariaDB, the web UI/API, the DICOM receiver and a 12-minute
query/retrieve job. This guide uses systemd or OpenRC; for containers see [Docker](#docker) below.

## 1. System
- Python ≥ 3.12 with the `sqlite3` module (only needed for tests), MariaDB ≥ 10.6.
- A service account: `useradd --system --home /var/lib/dozimetrix --shell /usr/sbin/nologin dozimetrix`
- Directories: `/opt/dozimetrix` (code + virtualenv), `/etc/dozimetrix` (config, 0750
  root:dozimetrix), `/var/lib/dozimetrix` (secret, spool; 0700 dozimetrix).

## 2. Database
```sql
CREATE DATABASE dozimetrix CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'dozimetrix'@'localhost' IDENTIFIED BY '…';
GRANT ALL ON dozimetrix.* TO 'dozimetrix'@'localhost';
```
Give InnoDB enough memory to hold the working set — at least the size of the data
(`innodb_buffer_pool_size`, e.g. 2G for about 600 000 studies). On spinning disks this
is the difference between 25 ms and 10 s per page of results.

## 3. Install

**First-run wizard.** On an empty database every page leads to `/setup`. The web service prints a one-time setup token (a 4-digit PIN; a new one is issued after 10 wrong tries) to its log and writes it to `<data_dir>/setup-token` (0600); entering it proves access to the server. The wizard checks the installation, can create the schema and load the seed data, creates the first administrator (all roles, signed in at once), and then asks for the site name, a PACS node (with C-ECHO) and the growth tables. An admin can open `/setup` again later. The manual steps below do the same from the command line.

`install.sh` does all of this (see [INSTALL.md](../INSTALL.md)); by hand, as your own user, from a
git checkout in `/opt/dozimetrix` (Dozimetrix is not published on PyPI):

```sh
git clone https://github.com/cstroie/dozimetrix.git /opt/dozimetrix && cd /opt/dozimetrix
python3.12 -m venv .venv && .venv/bin/pip install --require-hashes -r requirements.lock \
  && .venv/bin/pip install --no-deps -e .   # the locked versions; a Python outside /home
sudo install -m 0640 -o root -g dozimetrix deploy/dozimetrix.toml.example /etc/dozimetrix/dozimetrix.toml   # edit it
D="sudo -u dozimetrix /opt/dozimetrix/.venv/bin/dozimetrix --config /etc/dozimetrix/dozimetrix.toml"
$D migrate && $D seed
$D user set admin --roles viewer,exporter,pid,importer,admin
```
Commands against the installed system run as the service account: as another user the config
in `/etc/dozimetrix` cannot be read, and `dozimetrix` stops with an error saying so.
The site secret (`secret_file`) is created on first use. Back it up: pseudonyms and
sessions depend on it.

## 4. Services
Four daemons: `web` (`dozimetrix serve`), `receive` (DICOM SCP), `his` (HIS/RIS lookup,
only with a HIS server) and `qr` (`dozimetrix qr --loop`: PACS query/retrieve, every
`[qr] interval` seconds, default 720, every 12 minutes, over the last `[qr] days`, default 2; SIGTERM lets the current run finish). Every
command takes the global options `--pidfile`, `--log-file` and `--log-level`.

### systemd
```sh
cp deploy/systemd/*.service deploy/systemd/*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now dozimetrix-web dozimetrix-receive dozimetrix-qr
systemctl enable --now dozimetrix-his   # only with a HIS server (see below)
systemctl enable --now dozimetrix-maintain.timer dozimetrix-backup.timer dozimetrix-backup-check.timer
```
Logs go to the journal: `journalctl -u dozimetrix-qr -f`. Change the user or paths with
`systemctl edit dozimetrix-<name>`. The daemon units use `Restart=always` and no start limit: a
daemon that exits for any reason (a lock timeout, a database that is down for a minute) comes
back by itself. The HIS worker, the receiver and `qr --loop` also catch database errors inside
their loops, log them and carry on.

Without root (a staging host running from a checkout): `deploy/systemd/user/install.sh --start`
installs the same four daemons as `systemd --user` units (needs `loginctl enable-linger`).
Without systemd: cron `deploy/dozimetrix-ctl ensure all` every 5 minutes (see `deploy/cron/dozimetrix`).

### OpenRC
One init script, one symlink per daemon; output goes to `/var/log/dozimetrix/<daemon>.log`
(supervise-daemon restarts a daemon that dies):
```sh
install -m755 deploy/openrc/dozimetrix.initd /etc/init.d/dozimetrix
for d in web receive his qr; do ln -sf dozimetrix /etc/init.d/dozimetrix.$d; done
install -m644 deploy/openrc/dozimetrix.confd /etc/conf.d/dozimetrix   # user, paths, config file
rc-update add dozimetrix.web default; rc-service dozimetrix.web start   # same for receive, qr, his
```
`/etc/conf.d/dozimetrix` is shared; `/etc/conf.d/dozimetrix.<daemon>` overrides one daemon.
The periodic jobs (backup 02:30, maintain 03:30, backup check Sunday 06:00) run from cron
instead of timers: install cronie or dcron, then
`install -m644 deploy/cron/dozimetrix /etc/cron.d/dozimetrix` (edit paths and user to
match the conf.d file).

### Log rotation
For the log files (OpenRC, cron, `--log-file`): `install -m644 deploy/logrotate/dozimetrix
/etc/logrotate.d/dozimetrix` (weekly, 8 kept, copytruncate: no restart needed).

### Command line (no init system, development)
```sh
deploy/dozimetrix-ctl start web                # foreground, output on the terminal
LOGDIR=var/log deploy/dozimetrix-ctl start qr  # foreground, output in var/log/qr.log
deploy/dozimetrix-ctl start all                # all four in the background, var/log/*.log
deploy/dozimetrix-ctl status                   # all; exits 3 if one is not running
deploy/dozimetrix-ctl stop all
deploy/dozimetrix-ctl restart web --port 8105  # extra arguments for the sub-command
```
Pidfiles are kept in `var/run/` (`RUNDIR`). Other settings: `LOG_LEVEL`, `DOZIMETRIX_CONFIG`, `STOP_TIMEOUT` (qr:
`QR_STOP_TIMEOUT`, 300 s).

- `dozimetrix-web` listens on `[web] host:port` (default 127.0.0.1:8104); publish it through an HTTPS reverse proxy
  (nginx, Apache) and set `secure_cookies = true`.
- `dozimetrix-receive` listens for DICOM on `[dicom] port` (11112). Register
  `AE DOZIMETRIX / host / 11112` on the modalities and the PACS that should send dose
  objects; restrict callers with `allowed_aets`.
- `dozimetrix-qr` queries the PACS every `[qr] interval` (12 minutes) for the last `[qr] days` (two), one day and one
  modality at a time (many PACS cap the number of studies a query returns; set
  `max_results` and capped days are split into time windows).
- Three ways to get data in:
  - **C-GET** (`retrieve = "get"`, default) – nothing to configure on the PACS;
  - **C-MOVE** (`retrieve = "move"`) – register `DOZIMETRIX` (host, port 11112) on the PACS;
    objects arrive at the receiver; `dozimetrix qr` starts a temporary receiver if the
    service is not running;
  - **push** – configure modalities or the PACS to send dose objects to the receiver.

### Reverse proxy

The web service trusts a proxy only for what it is told to trust:

- **X-Forwarded-For / -Proto** are read only from the addresses in `[web] trusted_proxies`
  (default `127.0.0.1`). List the proxy's own address there, nothing wider: the sign-in
  throttle counts per client address, and a trusted range would let a client name any
  address it likes. The service takes the right-most address in X-Forwarded-For that is not
  a trusted proxy, so what a client put there itself is skipped.
- **Host**: pass the browser's Host through. Writes (POST, PUT, PATCH, DELETE) are refused
  unless the page's Origin is this Host or one of `[web] allowed_hosts`. X-Forwarded-Host is
  not read (since 2026-12-13): a proxy that rewrites Host (to `127.0.0.1:8104`, say) needs
  `allowed_hosts = ["dose.example.org", "127.0.0.1"]`, the public name and what the proxy
  sends. A non-empty `allowed_hosts` also refuses every other Host header.
- Set `secure_cookies = true` behind HTTPS.
- Two-step sign-in (TOTP, any authenticator app; setup shows a QR code of the key, drawn on
  the server without a library, and the key as text). `[security] mfa_required_roles` (default
  `["admin", "pid"]`: the roles that change the installation or see patient identifiers) must
  use it: after the password, a user with such a role and no second factor yet is taken to the
  setup and can use nothing else until it is done. Everyone else can turn it on from the account
  menu. Setup shows eight single-use recovery codes once; the account menu gives eight new ones in
  their place for a current code from the app (a recovery code is not enough). A lost phone: an admin resets the
  user's second factor (Admin → Users, "Reset 2-step…"); their sessions end. An admin cannot
  reset their own, so the only admin (or every admin) without a phone or a recovery code runs
  `dozimetrix user totp-reset <username>` on the server; it is audit-logged as `cli:<login>`. The shared secret is
  sealed with the site secret, like the HIS password. Every setup, removal, reset and recovery
  code used is audit-logged; wrong codes count towards the same sign-in throttle.
  At the code step, "Trust this device" lets that browser skip the code for
  `[security] trusted_device_days` (default 30; 0 removes the box); the password is still asked.
  "Sign out everywhere", a new password, changed roles or a reset of the second factor end every
  trusted browser of that user. Offer it only where workstations are personal: on a shared
  reporting station the code step is the point.

nginx:

```nginx
location / {
    proxy_pass http://127.0.0.1:8104;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_buffering off;              # /api/live is a server-sent event stream
    proxy_read_timeout 1h;
}
```

Apache (`mod_proxy_http`): **ProxyPreserveHost On** is needed, since Apache's default sends the
backend's address as Host (only X-Forwarded-Host keeps the public name, and it is not read):

```apache
ProxyPreserveHost On
ProxyPass        / http://127.0.0.1:8104/ flushpackets=on
ProxyPassReverse / http://127.0.0.1:8104/
RequestHeader set X-Forwarded-Proto "https"
```

Caddy (`reverse_proxy 127.0.0.1:8104`) passes Host through by default.

lighttpd (`mod_proxy` passes Host through and sets X-Forwarded-For and -Proto by itself):

```
$HTTP["host"] == "dose.example.org" {
    proxy.server = ("" => (("host" => "10.0.0.16", "port" => 8104)))
    server.stream-response-body = 2   # /api/live unbuffered
}
```

`dozimetrix info` warns about a trust list wider than single addresses, about listening on
every interface without `secure_cookies`, and about an empty `allowed_hosts` there.

**Brute-force watch.** When the last 15 minutes hold 30 failed sign-ins, or the throttle
refused an address or a name, the alert channels (Admin → Alerts → Notifications) get one
message, with counts only, then none for an hour (`loginwatch.py`; the receiver checks every
30 s, and so does `dozimetrix alerts notify`). The audit page's "failed sign-ins and locks"
filter lists them.

### Monitoring

`GET /api/health` needs no sign-in and answers each service's state only (`ok`, `warn`,
`idle`, `alert`): the web server, DICOM receiver, PACS sync, HIS worker and the backup
marker. It returns **503** when one is down or the last backup is older than 26 hours, so
an uptime monitor, or a cron line, can watch it:

    */10 * * * * curl -fsS -o /dev/null http://127.0.0.1:8104/api/health || curl -s -d "Dozimetrix: a service needs a look" https://ntfy.example/dozimetrix

The same states, with details, are on the overview page and in the header badge.

## 5. Importing history
- OpenREM: `dozimetrix openrem-dump --ssh root@openrem-host` then `dozimetrix openrem-import`
  (see the reconciliation report it prints).
- Back-fill from the PACS: `dozimetrix qr --from 2026-08-01 --to 2026-11-21` (resumable;
  finished days are remembered).
- New devices start as *external*; mark your own rooms local on Admin → Devices.

## Settings (Admin → Settings)
- Editable, kept in the database and applied without a restart (audit-logged as `settings.update`): the site name and code (the first-run wizard's), the **web address** people open Dozimetrix at (notification links use it; it overrides `[notify] base_url`), and how many days the DICOM spool keeps failed and archived objects (overrides `[dicom] retention_days`; 0 keeps everything; the receiver applies it on its hourly prune). An empty value goes back to the toml.
- Shown read-only, set in `dozimetrix.toml` and needing a restart: version, config file, database, DICOM AE title, ports and folders, web listen address, trusted proxies, allowed hosts, session length, upload limit.

## Alerts and notifications
- Default alert rules are seeded by `dozimetrix seed`; edit them in the UI (Admin → Alerts) or through `PATCH /api/alert-rules/{id}`. A seed run never overwrites an edited rule.
- Admins add rules in the same page ("Add rule": threshold, cumulative, count, × national DRL, pregnant patient) and delete the ones they added; a default rule can only be switched off. Both are audit-logged (`alert_rule.create`, `alert_rule.delete`; deleting removes the rule's alerts). Device rules (silent, drift, sustained above DRL) come only from `seeds/alert_rules.toml`. A new rule applies to studies evaluated from now on; for earlier ones run `dozimetrix alerts evaluate --since`.
- New studies are evaluated as they are imported. To evaluate history, run `dozimetrix alerts evaluate --since 2026-01-01`.
- Notifications are sent by the receiver service when it is idle, at most every 30 s. They can also be sent with `dozimetrix alerts notify`. Only alerts on studies from the last 48 h are sent.
- Notification channels (e-mail, ntfy) are set in Admin → Alerts → Notifications: settings, a "Send test" button, and what was sent or failed. They are kept in the database, the SMTP password and the ntfy token sealed with the site secret (write-only in the UI; changing the secret file means typing them again), and they override the `[notify]` table of the toml field by field (see `dozimetrix.toml.example`). The receiver reads them again on every run: no restart. `dozimetrix alerts test-notify` tests the same settings from the shell.
- With no channel configured, alerts on rules with Notify on stay pending for 48 h, so a channel set up later still sends them; older ones are marked "not sent (historical)".

## Periodic maintenance and stored bands

`dozimetrix maintain` is the nightly housekeeping (`deploy/systemd/dozimetrix-maintain.timer`, 03:30; enable it with `systemctl enable --now dozimetrix-maintain.timer`). Each task runs in its own transaction, so one failure does not stop the others, and the result is kept in `app_setting` `maintenance.status` (`dozimetrix maintain` exits 1 if a task failed):

1. **reclassify** exam codes of the studies of the last 90 days (`--days N`). When the classification rules, the crosswalk, the vocabularies or the group schemes changed since the last run (their fingerprint is remembered, `maintenance.rules_hash`), it reclassifies **every** study by itself; `--full` forces that;
2. **bands**: refill `exposure_band` for the same studies (below);
3. **indications** of those studies (the HIS may have added requests);
4. **retry** the studies whose derive step failed at import;
5. **device counters** (studies, first and last);
6. **review counts**: the coverage figures and the unclassified texts that Admin → Protocol mappings shows. Counting them takes about 10 s at 600k studies, so the page reads them from `app_setting` (`review.summary`, `review.todo.<family>`; recounted when older than 12 h, shown with the time they were counted); saving a decision removes its text from the stored list at once.

`dozimetrix recompute` also refills the bands. New and enriched studies are handled at once: the ingest `derive` step (after the exam codes, and again when the HIS adds a weight) stores the bands, so the nightly run only catches what changed in the rules.

**Stored bands (`exposure_band`).** For every radiography exposure (DX, CR) the database keeps its exam code and projection, the band written in the protocol name (weight in kg or age in months), and the patient's own bands in both group standards: **European** (RP 185 / ICRP 135, extended: `ext-head-age` and `ext-body-weight`) and **national** (OMS 838/2025: `ro-drl-age`). A weight estimated from the growth charts counts as unknown. The charts read these rows (an exposure not stored yet is computed on the spot). After editing `group_schemes.toml` or the rules, run `dozimetrix seed` and then `dozimetrix maintain` (the full pass starts by itself).

**Admin → Maintenance.** Admins start `maintain` (last N days, or every study), `classify` (same scope) and `recompute` from the web and watch them: the page shows the running job, its last lines and, below, the tasks of the last periodic run. The server does not run a job itself: it starts the command as its own detached process (`<data_dir>/jobs.log` keeps its output), so a restart of the web service does not kill it. All three commands take one lock, `<data_dir>/maintain.lock`, so only one job runs at a time, wherever it was started (web, cron, systemd timer, a shell); a second one exits with status 75 (the page answers 409). Do **not** wrap them in `flock` on the same file: the command would then wait for its own parent. The state of the last job (running, done, failed, who started it, its result) is in `app_setting` `maintenance.job`; a job that says it runs but holds no lock shows as interrupted (the process died). Starting a job is audit-logged (`maintenance.start`). Without systemd, a cron line is enough: `30 3 * * * cd /path/to/dozimetrix && .venv/bin/dozimetrix maintain >> var/maintain.log 2>&1`.

## Reused answers (result cache)

The heavy aggregate endpoints (chart rows `/api/stats/{group}/rows`, `/api/stats`, `/api/charts/size-bands`, `/api/drl/compare`, `/api/drl/local/propose`, `/api/quality`) take 0.4 – 3.5 s at 600k studies, and every open chart page asks them. The server keeps each answer for `[web] result_cache_s` seconds (default 120; `0` switches it off) and computes it once however many people ask at the same time. None of them depends on who asks. An action done through the web UI (anything in the audit log) empties the cache at once; new studies, a weight from the HIS and the nightly reclassify are not watched, so a chart can be up to that many seconds behind. It holds at most 48 answers / 400 000 rows in memory, and does not survive a restart.

## Growth tables (setup step)
- Run `dozimetrix growth install` once; it downloads the weight-for-age tables into `<data_dir>/growth`:
  - the WHO Child Growth Standards for 0–5 years;
  - the WHO 2007 Growth Reference for 5–10 years;
  - the CDC 2000 growth charts (2–20 years), used only beyond 10 years, where WHO has no weight-for-age reference. Rerun `install` on older setups to add it.
- They are WHO and CDC data under their publishers' terms (see `SOURCE.txt` there), so they are not shipped with Dozimetrix. `dozimetrix growth status` shows whether they are installed.
- With the tables, data quality flags weights outside P1–P99 for age and sex. Studies of children (< 18 y) below P5 or above P95 are left out of DRL statistics (`study.drl_exclusion`), as the national paediatric survey plan asks. Missing or implausible weights (outside P1–P99) are replaced by the median weight for age and sex (`weight_source = estimated_reference`; an implausible reported value is kept in `weight_reported_kg` and still reported by data quality). Estimates are marked on the study page, in exports and in the second-grid report; patients over 20 years, or without age or sex, keep no weight. Run `dozimetrix growth check` after importing weights, e.g. from the RIS (a reported weight replaces an estimate); new studies are estimated and checked as they arrive.

## Weight / height from a CSV file

`dozimetrix sizes FILE.csv` reads weights and heights from any export (RIS, ward records, a spreadsheet) and prints what it would change; `--apply` writes them (audited), then recomputes estimates, DRL exclusions and alerts for the changed studies. Admins can do the same on Admin → Data quality ("Import weight / height").

- Key per row: `study_uid`, or `accession` (also matches the hashed accessions of legacy imports), or `patient_id` + `date` (every study of the patient that day; add `modality` to narrow it).
- Values: `weight_kg`, `height_m` or `height_cm`. `,` or `;` separated; decimal commas are accepted.
- Provenance: `source` (`measured`, `chart_same_day`, `chart_72h`, `imported`) or `measured_at` (a date: same day as the exam → chart_same_day, within 72 h → chart_72h). Neither → `imported`.
- A value replaces the stored one only when its source ranks higher (measured > same day > 72 h > imported/DICOM > HIS chart > estimate), and only when plausible for age and sex.
- A child's weight without a source (`imported`) outside P1–P99 for age and sex is counted as written in the dry run, but after `--apply` the growth check keeps it only as `weight_reported_kg` and uses the median estimate, as for a DICOM weight.

## Dose SR export (IHE REM)

`dozimetrix rdsr --study ID --out DIR` (or `--query 'modality:CT date:30d'`) writes one X-Ray Radiation Dose SR per study: TID 10011 for CT, TID 10001 for radiography, fluoroscopy and mammography, built from the stored values. Files are pseudonymised unless `--identified`: pseudonymous patient ID; no name, birth date, accession or physicians; derived study, series, SOP and event UIDs. They still carry the exact study date and time, age, sex, the study description and the free-text protocol names and comments, so treat them as personal data (the survey export, which cuts dates to the month, is the anonymised product). Estimated weights are not written. Users with the exporter role can download a study's file from the study page ("Dose SR"; `GET /api/studies/{id}/rdsr`). `dozimetrix import` reads these files back (moving to a new installation); the receiver and query/retrieve never do.

### Sending a study's SRs to the PACS

An admin can send a study known only from image headers (no dose report from the device) to the PACS, from the study page ("Send dose SR to PACS"; `POST /api/studies/{id}/pacs-sr`, audited as `pacs.send_sr`). Two objects go into one new series of the study (number 9900, "Dozimetrix dose report"):

- the dose SR, identified (TID 10001 / 10011, as above);
- a **dose and quality summary**, a Basic Text SR that PACS viewers show as text, in the pack's language: dose totals against their DRL and alert levels, weight and height with their source, the HIS order (only a sure match: the accession, or a score of 0.8 or more), the automatic image quality (marked as unvalidated), the alerts and the data checks. It is the study page's content (`api/data.py` `study_page`).

Before sending, the PACS (the first enabled query/retrieve node) is asked for the study: the patient and study attributes are copied from its answer, not from Dozimetrix (ours may have been corrected, or given the HIS order as accession). The send is refused when the device sent its own dose report, when the PACS holds an SR series of the study that is not ours, or when series 9900 is taken. Each version of an SR gets a SOP Instance UID derived from its content, and an unchanged SR is not sent again (`pacs_sr_send`). Our objects carry `SoftwareVersions` "Dozimetrix …": ingest ignores them, and query/retrieve leaves their series out, so they are never read back as a device's report.

## DICOM nodes
- Remote AEs are managed in Admin → Integration:
  - **query/retrieve** nodes are the PACS that `dozimetrix qr` pulls from;
  - **sends** nodes are modalities or PACS allowed to send to the receiver.
  The receiver re-reads the allowed list every minute. Changes are audit-logged, and each node has a C-ECHO test.
- `[pacs]` in `dozimetrix.toml` is imported once as a node named "PACS". After that, the database is used. `dozimetrix qr --node NAME` picks a node. `--host/--aec` still overrides for one run.
- The receiver and `qr` write a heartbeat that the page shows (running/stopped, objects per sending AE, sync progress). It also shows a 120-day coverage strip of fully retrieved days.
- Stop the receiver with SIGTERM (systemd does), not Ctrl-C.

## Image quality (DX/CR)

- Needs numpy: `pip install 'dozimetrix[imagequality]'` (the `ocr` extra has it too). The Docker image includes it, with tesseract for the dose pages.
- Turned on per device on the Devices page. For a device whose doses come from image headers
  the images the sync receives are kept; for one with a dose report they are fetched from the
  PACS (load). See `docs/image-quality.md`.
- Disk: `data_dir/imagecache`, each image kept 24 h (Discovery: 4-6 MB per image, about
  300 a day, so 1.5-2 GB rolling). The live receiver prunes it hourly and starts the scorer.
  An image a reader opened for grading is held 14 days (`[image_quality] hold_days = 14`): plan
  the disk for the images graded in two weeks on top of the day's.
- Grading: give the radiologists the `reader` role (Admin → Users); they grade on Image grading
  (account menu). The reader role sees the full images (each opening audited).
- Scorer: `dozimetrix iq --pending` (started by the receiver; a lock keeps one at a time);
  `dozimetrix iq --device ID --day YYYY-MM-DD` backfills a day; `dozimetrix iq --relevel`
  re-scores from the stored measurements. Its output goes to `data_dir/jobs.log`.

## HIS / RIS (patient, weight, height, request, indication)
- Add the server in Admin → Integration → HIS / RIS servers, then press **Test** (or run
  `dozimetrix his check`). Supported: a HippoBridge FHIR gateway. Use a HIS account with read
  access. The password is stored encrypted with a key derived from the site secret, and is
  never shown again; if the site secret changes, enter the password again.
- With an enabled server, every new study whose exam is at most 7 days old is queued.
  Older exams arriving now (a PACS or legacy backfill) are history: they get the CNP
  (sex, birth date, exact age) and growth-chart weight estimates, not HIS lookups. Use
  `dozimetrix his backfill` for them, if ever. The `dozimetrix-his` service
  (`dozimetrix his run`) works through the queue one study at a time, pausing between calls
  (`min_interval_s`):
  1. it finds the patient by the patient ID (a national ID such as the CNP, or a HIS code);
  2. sex and birth date follow CNP > HIS > DICOM, and the exact age is recomputed;
  3. it asks the gateway which request the study belongs to (`POST
     /fhir/ServiceRequest/$match`; HippoBridge weighs the order and performed times, the
     accession, the patient's other studies that day in the PACS and requests already
     linked to another study, and keeps the link). Only an answer graded certain or
     probable is used; ambiguous ones stay "patient only" with the candidates in the
     lookup's detail. The request supplies weight, height, pregnancy, ward, requester,
     indication and guideline decision, and its id becomes the study's accession number when
     the study had none. The gateway must have `$match` (HippoBridge from 2026-12-12): an
     older one stops the worker with "update HippoBridge";
  4. weight and height are written when plausible for the age and sex, by rank: measured >
     request on the exam day (`chart_same_day`) > request ≤ 72 h (`chart_72h`) > DICOM
     header > HIS patient record, which is undated (`his_chart_undated`) > estimate.
- New studies whose request isn't found are tried again after 15 min, 2 h and 24 h.
- Per device, Admin → Devices → HIS limits lookups to the patient (e.g. a room ordered
  through another HIS) or turns them off.
- A HIS record or national ID whose birth date is 12 or more years from a real header birth
  date is treated as another person's (for example, a baby registered under a parent's ID)
  and not used.
- Try it without writing: `dozimetrix his run --dry-run --limit 20`.
- History: `dozimetrix his backfill --since 2026-01-01 [--until …] [--device ID]` shows how
  many studies would be queued and roughly how long it takes; `--apply` queues them. The
  worker runs history only within the server's backfill hours (e.g. 22-06), children first,
  after the day's new studies.
- The study page shows the matched request (ward, requester, indication, guideline
  decision) and where the weight came from; admins can queue a study for another lookup.
  Data quality flags HIS lookups that found no patient (`his_unmatched`) and disagreements
  between CNP, HIS and DICOM (`demographic_conflict`). The survey export carries the
  request's indication as free text (`indication_text`): review it before sending.
- Use a HIS account of its own for Dozimetrix, not one another service already uses (for
  example the modality worklist's): the HIS may keep a single session per account.
- National IDs alone (offline, no HIS): `dozimetrix cnp backfill` shows what would change;
  add `--apply` to write it.

## Docker

An alternative to the plain install: one image for every role, plus MariaDB.

```sh
cp deploy/docker/dozimetrix.toml deploy/docker/dozimetrix.local.toml   # edit: password, [pacs]
chmod 0644 deploy/docker/dozimetrix.local.toml   # the container runs as uid 10001 and must read it
printf 'MARIADB_PASSWORD=...\nMARIADB_ROOT_PASSWORD=...\n' > .env         # same password as the toml
chmod 0600 .env
docker compose up -d db web receive
docker compose logs web | grep 'setup token'   # then open /setup (first-run wizard)
#   or: docker compose exec web cat /var/lib/dozimetrix/setup-token
docker compose --profile qr up -d qr     # query/retrieve every [qr] interval (needs [pacs])
docker compose --profile his up -d his   # HIS worker (needs a HIS server)
```
- `web` migrates and seeds on start, then serves on 127.0.0.1:8104 (put an HTTPS reverse proxy in front). `receive`, `qr` and `his` wait until `web` is healthy (schema ready). `receive` listens on 11112.
- Every role runs `dozimetrix --config /etc/dozimetrix/dozimetrix.toml`: the mounted toml is the only configuration. `.env` only gives MariaDB its passwords; the database password must also be in the toml's `url`.
- Before starting, the entrypoint stops with a message (see `docker compose logs web`) when the toml is missing or not readable by uid 10001, when its `url` still has `CHANGE-ME`, or when `/var/lib/dozimetrix` is not writable (a bind mount instead of the named volume: `chown 10001` the host folder).
- Upgrade: `git pull && docker compose build && docker compose up -d` (the `web` container migrates on start).
- The volume `dozimetrix-data` holds the site secret, the spool and the growth tables (`docker compose run --rm web growth install`). Back it up together with `dozimetrix-db`.
- The image build has not been tested here (no Docker on the development host); the same install steps were checked in a clean virtual environment, the entrypoint's checks with `dash`.
- Backups: no timer inside Docker. Install `backup.conf` with `MODE=docker` and call `deploy/backup/dozimetrix-backup` from the host's root cron or a systemd timer (see Backup and restore).

## Backup and restore

`deploy/backup/` holds one script for both installs (set `MODE=systemd` or `MODE=docker` in `backup.conf`).
**The archives contain patient identifiers in clear: treat them as PHI** (root-only, mode 0600).

- `dozimetrix-backup` dumps MariaDB (`--single-transaction`) and archives the site secret, the configuration
  (`/etc/dozimetrix`, or `.env` and the local toml for Docker) and the spool's `failed/` and `archive/`.
  It keeps the newest `KEEP_DAILY` days plus one per week and per month, and mirrors the folder to
  `DEST` (another LAN host) with `rsync` over SSH. A failure exits non-zero and, if `NTFY_URL` is set, notifies.
- Install (systemd): `cp deploy/backup/backup.conf.example /etc/dozimetrix/backup.conf` (mode 0600), edit it,
  copy `deploy/systemd/dozimetrix-backup*` to `/etc/systemd/system/`, then
  `systemctl enable --now dozimetrix-backup.timer dozimetrix-backup-check.timer`.
  Docker: call the script from the host's cron or a timer the same way.
- The destination: a user on the other host that owns the folder, with a key used for nothing else
  (`restrict,command="rrsync /srv/backups/dozimetrix"` in its `authorized_keys`). Add the host key to
  `known_hosts` first; the script checks it. The mirror deletes what retention removes, so also snapshot that folder if
  you need protection from a compromised production host.
- Every run warns on stderr, and the services board and Integration page show a warning (not an
  alert: `/api/health` stays 200), when the backup is unencrypted or has no `DEST`; the script
  records this in `<data_dir>/backup-last-flags`.
- Encryption is off by default. `ENCRYPT=age` with `AGE_RECIPIENT` encrypts both archives (`.age`); keep the private key
  off the production host, or the backups cannot be restored. The site secret is inside the archive: without encryption it
  is as exposed as the database.
- `dozimetrix-restore --check` verifies the newest backup (checksums, integrity, the study table present), and runs
  weekly from `dozimetrix-backup-check.timer`. It does not load the dump into a database: do a full restore on a spare
  machine at least once a year.
- `dozimetrix-restore 20261125-0230` replaces the database and the site files (it asks you to retype the stamp).
- `dozimetrix migrate` warns when a schema change is pending and the last backup (`<data_dir>/backup-last-ok`) is older than
  26 h; `--require-backup` turns it into a refusal, `--no-backup-check` silences it. Upgrade by hand with
  `dozimetrix-backup && dozimetrix migrate --require-backup`. The Docker entrypoint only warns, so a container never
  stops starting because of it.

## Subject access requests (GDPR Art. 15)

    dozimetrix patient export 1850101123456 -o patient.json --by dpo

writes everything stored about one patient (found by the patient ID as received, or the
pseudonym `P-XXXXX-XXXXX`): the patient row, and per study its dose values, events, alerts,
follow-ups, indications and HIS lookup. The file holds identifiers: it is created with mode
0600, and the export is in the audit log (`identify`). Not included: DICOM objects left in the
spool, and backups. There is no erasure command: dose records are under the legal retention
duty for medical exposures; deleting one is a decision for the controller.

## Local DRLs

Admin → Local DRLs proposes local diagnostic reference levels from the hospital's own data (ICRP 135). For each national DRL examination and patient group, the median of each room (device) with at least *n* values is computed; the local DRL is the P75 of those room medians, or the median when only one room qualifies. CT is per series; radiography, fluoroscopy and mammography per study; DRL exclusions are left out. Groups are the national age groups or the ICRP 135 / RP 185 groups (head by age, body by weight). Head CT series reported on the 32 cm phantom are left out (about half the 16 cm value; each row says how many). Weights estimated from the growth charts do not place a patient in a weight group unless asked for; the same default applies to the DRL comparison, the second-grid report and the central statistics. Each value is shown against the national DRL or the RP 185 EDRL.

Chosen values (editable) are adopted as a reference set `local-…`, which can be chosen like any other set on the comparison page, in the DRL summary export and in the semestrial trend (alert rules keep their own thresholds). The yearly review compares an adopted set with a new period: the new value, the change, and the rooms whose median is above the local DRL (XLSX for the file). Adopting and deleting are audited; the bundled sets cannot be deleted.

## Clinical indications

Each study gets a clinical indication code (`nom-indications`) when its request text is known: from the HIS request (the referral-guideline item, else the free text), the DICOM "reason for the requested procedure" (also Reason for Study / Admitting Diagnoses), or a CSV import (`indication`, `indication_code` columns of `dozimetrix sizes`). Clear matches are coded automatically, a child gets the paediatric variant of an item, and weak matches are only suggested. Admin → Indications lists the texts still to code, most frequent first; one decision codes every study with that text, now and later. Single studies can be changed on the study page.

Use the code anywhere a query is accepted: `ind:PED-TBI,TRA-TBI`, or `ind:TRA-*` for a chapter. For example, local DRLs for head trauma CT: Admin → Local DRLs with the selection `origin:local ind:PED-TBI,NEU-TBI,TRA-TBI`. Charts can group by "Clinical indication", and the survey export fills its `indication` column. Only automatic matches, mapped texts and codes set by hand count; unconfirmed suggestions do not.

## Central collection (national survey)

The same installation can act as the survey's central platform. Each site exports one month from Reports → "Studiul național" (anonymised: pseudonymous institution, device and patient codes; month only) and sends the file. At the centre, Reports → "Central collection" (or `dozimetrix survey-import FILE...`) loads the files (CSV or JSON). Each file is checked: one institution and one month, the survey columns, numbers and plausible ranges. Rows that fail are listed and left out. A new file for the same institution and month replaces the older one. The central team can name the institution codes; the names stay at the centre.

National statistics, per exam × group × quantity (RP 185 groups: head by age, body by weight; or the national age groups):
- each institution's median, counted with at least 10 values (fluoroscopy 20);
- the proposed national DRL (the P75 of those medians, at least 2 institutions);
- the national median and the Q3/Q1 spread (flags at 1.5, 2.5, 3);
- the comparison with the RP 185 EDRL and the OMS 838/2025 DRL.

DRL exclusions are left out, and estimated weights too unless asked for. Download as XLSX. Uploading needs the importer or admin role.

## Data only the medical physicist can supply

The nightly checks and the reports work without these, but three Order 1255/2016 items stay empty
until they are entered:

- **Tube output curve (ESAK, art. 5 and annex 2).** For a room without a DAP meter the ESAK is
  calculated from the tube's output: measure the air kerma per mAs at 50 cm for 40 to 140 kVp,
  then `dozimetrix esak-curve set --device ID --file curve.csv` (two columns: `kvp,mgy_per_mas`),
  `esak-curve show` to check, and `dozimetrix recompute` to calculate. The device id is the
  physical device's (not an alias). The result is `event.esak_calc`; a device's own entrance dose
  is never replaced.
- **Effective dose coefficients (nuclear medicine, art. 3).** See the dose statement and
  Art. 12 workbooks: the `Doza efectiva estimata` column is filled only for radiopharmaceuticals
  with a coefficient entered (mSv/MBq); none ship with the program.
- **Breast glandularity (mammography, art. 3).** Not carried by DICOM; entered per study.

## Report specs and plugins

Every report and export is a spec file (`docs/specs.md`). The ones that ship are in
`dozimetrix/seeds/specs/`; a site adds its own by dropping a `.toml` file in the specs folder, with no
restart:

```toml
[specs]
dir = "/etc/dozimetrix/specs"            # default: <config dir>/specs
plugins_dir = "/etc/dozimetrix/plugins"  # default: <config dir>/plugins
```

`dozimetrix specs list` shows what is registered and any file that failed to load. **Plugins** (`.py`
files that register fields, transforms or kinds) run with the server's rights: make `plugins_dir`
writable by the administrator only. The name and SHA-256 of every plugin loaded are in the audit log.
The reporting deadlines on the overview come from the specs' `[deadline]` blocks.
