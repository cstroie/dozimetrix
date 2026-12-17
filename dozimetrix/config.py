"""Configuration: one TOML file, nothing else (stdlib only).

Lookup order: the path given with `dozimetrix --config PATH`, ./dozimetrix.toml,
~/.config/dozimetrix/dozimetrix.toml, /etc/dozimetrix/dozimetrix.toml. The first that exists
is the only one read. It holds the database URL ([database] url, and test_url for the test
suite), the site secret's location, the web, DICOM and PACS settings: no environment
variable changes anything.
"""

from __future__ import annotations

import getpass
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_DB_URL = "sqlite:///dozimetrix.sqlite3"


# the roles that see patient identifiers or change the installation (the test suite clears this)
DEFAULT_MFA_ROLES: tuple[str, ...] = ("admin", "pid")


@dataclass
class Settings:
    database_url: str = DEFAULT_DB_URL
    test_database_url: str | None = None  # [database] test_url: a scratch DB for the test suite
    echo_sql: bool = False
    data_dir: Path = field(default_factory=lambda: Path("var"))
    secret_file: Path = field(default_factory=lambda: _config_dir() / "secret")
    session_hours: float = 12.0
    iq_hold_days: float = 14.0  # [image_quality] hold_days: images served to a reader are kept
    secure_cookies: bool = False  # set true behind HTTPS
    # [security] mfa_required_roles: users with any of these roles must use a second factor
    mfa_required_roles: list[str] = field(default_factory=lambda: list(DEFAULT_MFA_ROLES))
    # [security] trusted_device_days: a browser trusted at the code step skips it this long
    # (the password is still asked); 0 = never
    trusted_device_days: float = 30.0
    # web UI / API
    web_host: str = "127.0.0.1"
    web_port: int = 8104
    web_trusted_proxies: list[str] = field(default_factory=lambda: ["127.0.0.1"])
    web_allowed_hosts: list[str] = field(default_factory=list)  # empty = any Host header
    result_cache_s: float = 120.0  # heavy chart / DRL / statistics answers are reused this long; 0 = off
    max_upload_mb: float = 50.0  # request bodies under /api/ (CSV imports, survey uploads)
    # DICOM networking
    dicom_aet: str = "DOZIMETRIX"
    dicom_port: int = 11112
    dicom_bind: str = "0.0.0.0"
    dicom_allowed_aets: list[str] = field(default_factory=list)  # empty = accept any caller
    spool_dir: Path = field(default_factory=lambda: Path("var/spool"))
    keep_received: bool = False  # keep imported objects under spool/archive/YYYYMMDD
    dicom_max_object_mb: float = 2048.0  # larger objects are refused (Out of resources)
    spool_min_free_mb: float = 1024.0  # refuse objects when the spool disk has less free
    spool_retention_days: int = 0  # failed/ and archive/ older than this many days go; 0 keeps
    # PACS for query/retrieve (C-FIND + C-GET)
    pacs_host: str | None = None
    pacs_port: int = 104
    pacs_aet: str | None = None
    pacs_retrieve: str = "get"  # get | move
    pacs_move_destination: str | None = None  # AE the PACS moves to (default: dicom_aet)
    pacs_modalities: list[str] = field(
        default_factory=lambda: ["CT", "DX", "CR", "RF", "XA", "MG", "NM", "PT", "SR"])
    pacs_max_results: int | None = None  # the PACS C-FIND cap, if any
    # qr --loop daemon: studies of the last qr_days days, one run every qr_interval seconds
    qr_days: int = 2
    qr_interval: int = 720
    # a study still arriving at the PACS is not read until its object count has been still
    # for qr_settle_minutes (a dose report present ends the wait), or qr_settle_max_hours
    # after it was first listed
    qr_settle_minutes: float = 20
    qr_settle_max_hours: float = 3
    # report specs (dozimetrix/specs): the folder a dropped spec file is picked up from, and the
    # folder of trusted Python plugins that register fields / transforms / kinds
    specs_dir: Path = field(default_factory=lambda: _config_dir() / "specs")
    plugins_dir: Path = field(default_factory=lambda: _config_dir() / "plugins")
    source: Path | None = None
    measure_centering: bool = False  # [ingest] measure_centering (centering.py)
    topogram_dw: bool = False  # [ingest] topogram_dw (topogram.py)
    notify: dict = field(default_factory=dict)  # [notify] table, see dozimetrix/notify.py


_explicit: Path | None = None  # set by --config


def set_config_path(path: str | Path | None) -> None:
    """Use this file (it must exist) instead of searching the usual places."""
    global _explicit
    if path and not _usable(Path(path).expanduser()):
        raise FileNotFoundError(f"config file not found: {path}")
    _explicit = Path(path).expanduser() if path else None


def _config_dir() -> Path:
    return Path.home() / ".config" / "dozimetrix"


class ConfigError(RuntimeError):
    """A config file exists but cannot be read: never fall back to another one."""


def _usable(path: Path) -> bool:
    """True when `path` is a readable file, False when there is none. A file that exists but
    cannot be read (typically /etc/dozimetrix/dozimetrix.toml, 0640 root:dozimetrix, read by
    another user) raises: silently using the next candidate would mean another database and
    another secret."""
    try:
        if not path.is_file():
            # is_file() also says False when a parent folder cannot be entered: tell them apart
            parent = path.parent
            if parent.is_dir() and not os.access(parent, os.X_OK):
                raise PermissionError
            return False
        with path.open("rb"):
            return True
    except PermissionError:
        raise ConfigError(
            f"{path} exists but this user ({getpass.getuser()}) cannot read it. Run the command "
            f"as the service account (sudo -u dozimetrix /opt/dozimetrix/.venv/bin/dozimetrix ...) "
            f"or give --config explicitly") from None


def _candidate_files() -> list[Path]:
    if _explicit is not None:
        return [_explicit]
    return [Path("dozimetrix.toml"), _config_dir() / "dozimetrix.toml",
            Path("/etc/dozimetrix/dozimetrix.toml")]


def load_settings() -> Settings:
    s = Settings()
    for path in _candidate_files():
        if _usable(path):
            with path.open("rb") as fh:
                raw = tomllib.load(fh)
            db = raw.get("database", {})
            s.database_url = db.get("url", s.database_url)
            s.test_database_url = db.get("test_url", s.test_database_url)
            s.echo_sql = bool(db.get("echo", s.echo_sql))
            if "data_dir" in raw.get("paths", {}):
                s.data_dir = Path(raw["paths"]["data_dir"])
            web = raw.get("web", {})
            s.web_host = web.get("host", s.web_host)
            s.web_port = int(web.get("port", s.web_port))
            s.web_trusted_proxies = list(web.get("trusted_proxies", s.web_trusted_proxies))
            s.web_allowed_hosts = list(web.get("allowed_hosts", s.web_allowed_hosts))
            s.max_upload_mb = float(web.get("max_upload_mb", s.max_upload_mb))
            s.result_cache_s = float(web.get("result_cache_s", s.result_cache_s))
            dcm = raw.get("dicom", {})
            s.dicom_aet = dcm.get("aet", s.dicom_aet)
            s.dicom_port = int(dcm.get("port", s.dicom_port))
            s.dicom_bind = dcm.get("bind", s.dicom_bind)
            s.dicom_allowed_aets = list(dcm.get("allowed_aets", s.dicom_allowed_aets))
            if "spool_dir" in dcm:
                s.spool_dir = Path(dcm["spool_dir"]).expanduser()
            s.keep_received = bool(dcm.get("keep_received", s.keep_received))
            s.dicom_max_object_mb = float(dcm.get("max_object_mb", s.dicom_max_object_mb))
            s.spool_min_free_mb = float(dcm.get("min_free_mb", s.spool_min_free_mb))
            s.spool_retention_days = int(dcm.get("retention_days", s.spool_retention_days))
            pacs = raw.get("pacs", {})
            s.pacs_host = pacs.get("host", s.pacs_host)
            s.pacs_port = int(pacs.get("port", s.pacs_port))
            s.pacs_aet = pacs.get("aet", s.pacs_aet)
            s.pacs_retrieve = pacs.get("retrieve", s.pacs_retrieve)
            s.pacs_move_destination = pacs.get("move_destination", s.pacs_move_destination)
            s.pacs_modalities = list(pacs.get("modalities", s.pacs_modalities))
            s.pacs_max_results = pacs.get("max_results", s.pacs_max_results)
            qr = raw.get("qr", {})
            s.qr_days = max(1, int(qr.get("days", s.qr_days)))
            s.qr_interval = max(1, int(qr.get("interval", s.qr_interval)))
            s.qr_settle_minutes = max(0.0, float(qr.get("settle_minutes", s.qr_settle_minutes)))
            s.qr_settle_max_hours = max(0.0, float(qr.get("settle_max_hours",
                                                          s.qr_settle_max_hours)))
            sec = raw.get("security", {})
            if "secret_file" in sec:
                s.secret_file = Path(sec["secret_file"]).expanduser()
            s.session_hours = float(sec.get("session_hours", s.session_hours))
            s.secure_cookies = bool(sec.get("secure_cookies", s.secure_cookies))
            s.trusted_device_days = max(0.0, float(sec.get("trusted_device_days",
                                                           s.trusted_device_days)))
            if "mfa_required_roles" in sec:
                v = sec["mfa_required_roles"]
                s.mfa_required_roles = [r.strip() for r in (v.split(",") if isinstance(v, str) else v)
                                        if str(r).strip()]
            sp = raw.get("specs", {})
            if "dir" in sp:
                s.specs_dir = Path(sp["dir"]).expanduser()
            if "plugins_dir" in sp:
                s.plugins_dir = Path(sp["plugins_dir"]).expanduser()
            s.measure_centering = bool(raw.get("ingest", {}).get("measure_centering", False))
            s.topogram_dw = bool(raw.get("ingest", {}).get("topogram_dw", False))
            s.iq_hold_days = max(1.0, float(raw.get("image_quality", {}).get("hold_days",
                                                                             s.iq_hold_days)))
            s.notify = dict(raw.get("notify", {}))
            s.source = path
            break
    return s
