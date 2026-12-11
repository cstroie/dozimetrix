# Installing Dozimetrix

A plain installation on one Linux machine: MariaDB, the web UI/API, the DICOM receiver and the
PACS query/retrieve job. `install.sh` does all of it, asking before each step; this page lists
what it checks and does, and the manual equivalent. More detail (OpenRC, reverse proxy, backups,
maintenance) is in [docs/deploy.md](docs/deploy.md); sizing is in
[docs/hardware-requirements.md](docs/hardware-requirements.md).

## Quick start

Run everything **as your own user, not as root and not with `sudo`**: the script calls `sudo`
itself for what needs it, and the checkout stays yours so `git pull` keeps working.

```sh
sudo install -d -o "$USER" -g "$USER" /opt/dozimetrix      # once: the checkout is the install
git clone https://github.com/cstroie/dozimetrix.git /opt/dozimetrix && cd /opt/dozimetrix
./install.sh --check        # requirements only: changes nothing
./install.sh                # install, with a question before every step
```

At the end `install.sh` prints the one-time **setup PIN** (4 digits). Open
`http://127.0.0.1:8104/setup`: the first-run wizard asks for it, creates the first administrator
and configures the site and the PACS node. The PIN is also in the web service log and in
`/var/lib/dozimetrix/setup-token`.

Without root at all, see [Rootless install](#rootless-install---user-mode). With containers, see
[Docker](#docker).

## Decide before the wizard: generic or a country pack

The first-run wizard asks two questions that shape the installation. Decide them before you
open `/setup`.

**1. Country pack: final for this installation.** Dozimetrix has a generic international core,
and each country's regulations come as a pack. Exactly one pack is active, and it cannot be
changed after the wizard (Admin → Settings only shows it). One installation serves one country.

| | `generic` (EU / ICRP) | `ro` (Romania) |
|---|---|---|
| Reference levels | EU RP 185 (children), RP 180 (adults), ICRP 135 grid; your local DRLs | the national OMS 838/2025 DRLs first, then RP 185 / RP 180 |
| Age groups | ICRP 135 / RP 185 | the national groups (1–4, 5–9, 10–14, ≥15 years) |
| National reports and deadlines | none | INSP quarterly return (OMS 1255/2016), art. 12 annual return, OMS 1245 DRL trend, SDNP paediatric survey |
| National exam codes | none: the Dozimetrix nomenclature and RP 185 exams | OMS 838 and OMS 1255 code lists, mapped from the nomenclature |
| Patient ID | not parsed | CNP: sex and birth date are read from it and checked |
| Dose statement for patients | English | Romanian |

- **Your country has a pack:** choose it.
- **Your country has none yet:** choose `generic`. Every collection, chart, alert, analysis and
  local-DRL feature works; only the national forms and national DRLs are missing.
  - Your national DRLs can still be added as a reference set: seed files, step 2 of "Adding a
    country". They can then be selected on the DRL page.
  - Your report formats can be added as [spec files](docs/specs.md) without a pack.
- **You want a proper pack for your country:** it is mostly data, so no Python is needed for the
  DRLs and most reports. That data is a manifest, the DRL table transcribed from the official
  publication, the exam crosswalk, and the reports as specs. See
  [docs/country-packs.md → Adding a country](docs/country-packs.md#adding-a-country), and open an
  issue: a pack contributed upstream is kept working with every release.
- **An existing database from before packs existed** stays on `ro` (it already holds the national
  codes).

**2. Population examined: can be changed later** in Admin → Settings.

| Value | For | Effect |
|---|---|---|
| `paediatric` | a children's hospital | the national (or RP 185) paediatric age groups |
| `mixed` (default) | children and adults | the paediatric groups plus one adult group |
| `adult` | no children | paediatric-only reports and checks hidden, one adult age group |

The population changes defaults and what is shown, never the stored data.

## Requirements

| What | Needed | Checked by the script |
|---|---|---|
| OS | Linux, systemd or OpenRC (or none: `deploy/dozimetrix-ctl`) | yes |
| Python | ≥ 3.12 with `venv` and `pip`, outside `/home` | yes; from the distribution, or through `uv` into `/opt/dozimetrix/.python` |
| MariaDB | ≥ 10.6 server and client (MySQL-compatible) | yes; installed if missing |
| Disk | a few GB free for the spool and the database | yes (warns under 2 GB) |
| Ports | 8104 (web, put HTTPS in front), 11112 (DICOM) | yes (warns if busy) |
| tesseract | optional: scanners that send the dose as a screenshot | yes; offered |
| Privileges | an ordinary user with `sudo` (the script refuses to run as root) | yes |

Package installation covers apt, dnf, apk, pacman and zypper. If your distribution ships an older
Python (Ubuntu 22.04 has 3.10): with [uv](https://docs.astral.sh/uv/) on `PATH` the script puts a
Python 3.12 into `/opt/dozimetrix/.python` itself; otherwise install 3.12 system-wide (a PPA,
your distribution's backports) and run it again. A Python in your home folder (`~/.local/bin`,
pyenv, uv's default) is not used for a system install: the `dozimetrix` account cannot enter
your home and the units run with `ProtectHome=yes`.

## What the installer does

Each step asks first (`--yes` answers all; `--dry-run` prints the commands instead):

1. Installs the missing system packages.
2. Creates the system user `dozimetrix` and the folders `/opt/dozimetrix` (code, virtualenv),
   `/etc/dozimetrix` (configuration, `0750 root:dozimetrix`), `/var/lib/dozimetrix` (secret,
   spool; `0700`) and `/var/log/dozimetrix`.
3. Builds `/opt/dozimetrix/.venv` as the owner of the checkout and installs the application into
   it (editable: the code runs from the checkout). From a checkout elsewhere it is copied into a
   root-owned `/opt/dozimetrix` instead, with `deploy/` next to it.
4. Creates the database `dozimetrix` and its user with a random password (through the MariaDB
   root socket; the password never appears on a command line).
5. Writes `/etc/dozimetrix/dozimetrix.toml` from `deploy/dozimetrix.toml.example`, with that
   password. An existing file is never overwritten.
6. Runs `dozimetrix migrate` and `dozimetrix seed`.
7. Installs and (re)starts the services (web, receive; qr only once `[pacs]` is no longer the
   example) and the maintenance and backup timers (systemd: also `/etc/dozimetrix/backup.conf`
   and `/var/backups/dozimetrix`, local copies until `DEST` is set), or the init scripts
   (OpenRC). The units call `dozimetrix --config /etc/dozimetrix/dozimetrix.toml`: no other
   config file, `.env` or environment variable is read by them.

It can be run again to upgrade: the virtualenv and `deploy/` are refreshed, the configuration,
the database and the secret are left alone.

**Checkout in `/opt/dozimetrix` (recommended).** `git clone <repo> /opt/dozimetrix` and run
`install.sh` from there: the code then runs straight from the checkout and `.venv` only holds the
Python packages (an editable install). To update:

```sh
cd /opt/dozimetrix && git pull && ./install.sh --yes     # as yourself
```

That refreshes the virtualenv, runs `migrate` and `seed` and restarts the services; the
configuration, the secret and the database are kept. By hand it is:

```sh
cd /opt/dozimetrix && git pull
.venv/bin/pip install --require-hashes -r requirements.lock   # when requirements.lock changed
sudo -u dozimetrix .venv/bin/dozimetrix --config /etc/dozimetrix/dozimetrix.toml migrate
sudo -u dozimetrix .venv/bin/dozimetrix --config /etc/dozimetrix/dozimetrix.toml seed
sudo systemctl restart dozimetrix-web dozimetrix-receive      # and dozimetrix-qr / -his if used
```

Any `dozimetrix` command against the installed system runs **as the service account**
(`sudo -u dozimetrix ...`): as yourself it cannot read `/etc/dozimetrix/dozimetrix.toml` or the
secret, and it stops with an error saying so instead of using another config.

Do not leave the checkout on a feature branch or with uncommitted edits: the services run
whatever is in the working tree. Run `git pull` as your own user, not with `sudo`, or git's
files become root-owned. From a checkout elsewhere, `install.sh` does a normal (copying) install
instead, and an update means running it again.

Options: `--no-db` (use an existing or remote database: edit the `url` in the toml),
`--no-services`, `--no-packages`, `--user NAME`, `--db-name NAME` (database and its user),
`--web-port N`, `--dicom-port N`, `--listen ADDR` and `--no-https` (see
[Remote access](#remote-access-over-plain-http)), `--user-mode` (below), `--allow-root`. The
database name and the ports apply to a new config; on a re-run the existing config decides.
Paths are fixed because the unit files use them.

## Rootless install (`--user-mode`)

Everything runs as you, nothing is written outside your home folder (except the database):

```sh
git clone https://github.com/cstroie/dozimetrix.git ~/dozimetrix && cd ~/dozimetrix
./install.sh --user-mode
```

| What | Where |
|---|---|
| code and virtualenv | the checkout (`~/dozimetrix`, `.venv`) |
| configuration | `~/.config/dozimetrix/dozimetrix.toml` (0600) |
| secret, spool, setup PIN | `~/.local/share/dozimetrix/` |
| services | `systemd --user` units in `~/.config/systemd/user` (`systemctl --user status dozimetrix-web`) |

`sudo` is used only to create the MariaDB database through its root socket (`--no-db` to skip
it and put an existing database's `url` in the toml) and for missing system packages. The
installer offers `loginctl enable-linger` so the services keep running after you log out and
start at boot. Ports below 1024 are not available; backups are not scheduled (run
`deploy/backup/dozimetrix-backup` with a `backup.conf` pointing at your config). Update with
`git pull && ./install.sh --user-mode --yes`.

The installer stops short instead of starting broken services: if the database url in the toml
still has the placeholder password, or `migrate`/`seed` fail, it skips the services, says why and
exits with status 1. Fix the cause and run it again. At the end it checks that the web UI
answers and, on a fresh install, prints the one-time **setup PIN**.

## After the installation

- Edit `[pacs]`, `[dicom]` and `[notify]` in `/etc/dozimetrix/dozimetrix.toml`, then restart the
  services. Start `dozimetrix-qr` only once `[pacs]` is right.
- **Back up `/var/lib/dozimetrix/secret`**: pseudonyms and sessions depend on it.
- Publish the web UI through an HTTPS reverse proxy and keep `secure_cookies = true` (for plain HTTP see Remote access).
- Give InnoDB enough memory for the data (`innodb_buffer_pool_size`, about the size of the data).
- Register the AE `DOZIMETRIX` (this host, port 11112) on the modalities and the PACS that send dose objects.
- A HIS/RIS server: `systemctl enable --now dozimetrix-his` (see docs/deploy.md).

## Remote access over plain HTTP

By default the web UI listens on `127.0.0.1` and `secure_cookies = true`. To set it up from
another machine without an HTTPS proxy, both need changing, and the second is easy to miss:

| Setting (`/etc/dozimetrix/dozimetrix.toml`) | Value | Why |
|---|---|---|
| `[web] host` | `"0.0.0.0"` | listen on every interface (or one address) |
| `[security] secure_cookies` | `false` | with `true` the login cookie is marked `Secure`, and browsers drop it on `http://`: the first admin is created, then **nobody can stay signed in** and `/setup` sends you to the login page |

`./install.sh --listen 0.0.0.0 --no-https` writes both into a **new** config; an existing
config is never touched, so edit it and `sudo systemctl restart dozimetrix-web`.

Over plain HTTP the session cookie and the password cross the network unencrypted. That is
acceptable on a trusted LAN for the first setup, not beyond it. Afterwards put an HTTPS reverse
proxy in front (nginx, Apache, Caddy), set `secure_cookies = true` and `host = "127.0.0.1"`
again. Another way that needs no change: `ssh -L 8104:localhost:8104 <server>` and open
`http://localhost:8104` (Chrome and Firefox accept `Secure` cookies on `localhost`; Safari does not).

Also set `[dicom] allowed_aets` to your modalities' AE titles: empty means any host that can
reach port 11112 may send objects.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| The first admin was created, then every page returns to the login page | `secure_cookies = true` over `http://` (see above). |
| `dozimetrix-web` / `-receive` keep restarting: `Access denied for user 'dozimetrix'@'localhost'` | The `url` in the toml has a wrong or placeholder (`CHANGE-ME`) password. Set the real one, or recreate the user, then `migrate`, `seed` and restart. |
| `install.sh` stops at "Application" with `ensurepip ... returned non-zero exit status 1` | The only Python 3.12 was a symlink into your home folder (uv, pyenv). Fixed in the current installer: it uses uv to install one into `/opt/dozimetrix/.python`, or asks for a system Python. A broken `/opt/dozimetrix/.venv` is rebuilt automatically. |
| `dozimetrix: /etc/dozimetrix/dozimetrix.toml exists but this user ... cannot read it` | You ran a `dozimetrix` command as yourself. Run it as the service account: `sudo -u dozimetrix /opt/dozimetrix/.venv/bin/dozimetrix --config /etc/dozimetrix/dozimetrix.toml ...`. Older versions silently used another config (`./dozimetrix.toml`, `~/.config/...`, or SQLite) and another secret instead. |
| `the site secret ... cannot be read or created by the user ...` | Same cause, or `/var/lib/dozimetrix` has the wrong owner: `sudo chown -R dozimetrix: /var/lib/dozimetrix && sudo chmod 0700 /var/lib/dozimetrix && sudo chmod 0600 /var/lib/dozimetrix/secret`. |
| A `dozimetrix.toml` or `.env` in the checkout | Ignored by the services (they get `--config /etc/dozimetrix/dozimetrix.toml`); `install.sh` warns about them. Move what is in them to the toml in `/etc` and remove them. |
| `/setup` asks for a token and you did not see it | It is a 4-digit PIN: `sudo journalctl -u dozimetrix-web -o cat \| grep 'setup token' \| tail -1`, or `sudo cat /var/lib/dozimetrix/setup-token`. A restart of the web service issues a new one; so do 10 wrong tries. |
| `/setup` redirects to `/login` | An account already exists; the PIN is only for an empty install. |
| `git pull` fails with `.git/FETCH_HEAD: Permission denied` | A `sudo git ...` or an install run with `sudo` left root-owned files: `sudo chown -R $USER: /opt/dozimetrix`, then `./install.sh` as yourself (it rebuilds a root-owned `.venv`). |
| The code did not change after `git pull` | Run `./install.sh --yes` (it restarts the services), or restart them by hand. |
| `cp: cannot stat .../deploy/...` | The checkout lost `deploy/`: `git checkout -- deploy`. |

## Manual installation

```sh
sudo useradd --system --home-dir /var/lib/dozimetrix --shell /usr/sbin/nologin dozimetrix
sudo install -d -m 0750 -o root -g dozimetrix /etc/dozimetrix
sudo install -d -m 0700 -o dozimetrix -g dozimetrix /var/lib/dozimetrix /var/lib/dozimetrix/spool
sudo install -d -o "$USER" -g "$USER" /opt/dozimetrix
git clone https://github.com/cstroie/dozimetrix.git /opt/dozimetrix && cd /opt/dozimetrix
python3.12 -m venv .venv && .venv/bin/pip install --require-hashes -r requirements.lock \
  && .venv/bin/pip install --no-deps -e .   # as yourself; python3.12 outside /home
```
```sql
CREATE DATABASE dozimetrix CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'dozimetrix'@'localhost' IDENTIFIED BY '…';
GRANT ALL ON dozimetrix.* TO 'dozimetrix'@'localhost';
```
```sh
sudo install -m 0640 -o root -g dozimetrix deploy/dozimetrix.toml.example /etc/dozimetrix/dozimetrix.toml  # edit
sudo -u dozimetrix /opt/dozimetrix/.venv/bin/dozimetrix --config /etc/dozimetrix/dozimetrix.toml migrate
sudo -u dozimetrix /opt/dozimetrix/.venv/bin/dozimetrix --config /etc/dozimetrix/dozimetrix.toml seed
sudo cp deploy/systemd/*.service deploy/systemd/*.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now dozimetrix-web dozimetrix-receive
```

## Docker

`Dockerfile` and `docker-compose.yml` are in the repository root. They run MariaDB 11, the web UI
and the DICOM receiver, plus optionally the PACS query/retrieve loop and the HIS worker. The
containers run as uid 10001; data lives in the named volumes `dozimetrix-data` and
`dozimetrix-db`.

```sh
git clone https://github.com/cstroie/dozimetrix.git && cd dozimetrix
cp deploy/docker/dozimetrix.toml deploy/docker/dozimetrix.local.toml
chmod 0644 deploy/docker/dozimetrix.local.toml       # the container must read it
printf 'MARIADB_PASSWORD=%s\nMARIADB_ROOT_PASSWORD=%s\n' "$(openssl rand -hex 16)" "$(openssl rand -hex 16)" > .env
# put the MARIADB_PASSWORD from .env into the database url in dozimetrix.local.toml, then:
docker compose up -d db web receive
docker compose logs web | grep 'setup token'          # the 4-digit PIN for /setup
```

Open `http://127.0.0.1:8104/setup`. The web port is published on localhost only: put an HTTPS
reverse proxy in front of it. DICOM listens on port 11112.

- Once `[pacs]` is set in the toml: `docker compose --profile qr up -d qr`.
- For the HIS/RIS lookup: `--profile his up -d his`.
- To update: `git pull && docker compose build && docker compose up -d`. The web container
  migrates and seeds on start.
- `deploy/docker/entrypoint.sh` shows what each role runs.

## Uninstalling

```sh
sudo systemctl disable --now dozimetrix-web dozimetrix-receive dozimetrix-qr dozimetrix-his
sudo systemctl disable --now dozimetrix-maintain.timer dozimetrix-backup.timer dozimetrix-backup-check.timer
sudo rm /etc/systemd/system/dozimetrix-* && sudo systemctl daemon-reload
sudo rm -rf /opt/dozimetrix
```
`/etc/dozimetrix`, `/var/lib/dozimetrix` (including the secret) and the database are left for you
to remove or keep; the installer never deletes them.
