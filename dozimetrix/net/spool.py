"""Spool: received objects wait on disk until the worker imports them.

    spool/incoming/   written by the receiver (atomic: *.part then rename); a worker claims a
                      file by renaming it to *.work, so several processes (the receiver
                      service and a query/retrieve run) can share one spool safely
    spool/archive/    imported objects, kept only when keep_received is on (by date)
    spool/failed/     objects that could not be imported, with a .reason file
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import os
import shutil
import threading
import time
from pathlib import Path

from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from ..ingest.files import read
from ..ingest.parse import parse
from ..ingest.store import Store

log = logging.getLogger("dozimetrix.spool")


class Spool:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.incoming = self.root / "incoming"
        self.archive = self.root / "archive"
        self.failed = self.root / "failed"
        for d in (self.incoming, self.archive, self.failed):
            d.mkdir(parents=True, exist_ok=True)
            os.chmod(d, 0o700)  # received objects carry patient identifiers

    def write(self, sop_instance_uid: str, write_fn) -> Path:
        """write_fn(path) writes the object; the rename makes it visible atomically."""
        safe = "".join(c for c in sop_instance_uid if c.isdigit() or c == ".")[:64] or "obj"
        if safe != sop_instance_uid:  # cut or cleaned: keep different UIDs apart
            safe += "-" + hashlib.sha256(sop_instance_uid.encode()).hexdigest()[:12]
        final = self.incoming / f"{safe}.dcm"
        part = final.with_suffix(".part")
        write_fn(part)
        os.chmod(part, 0o600)
        part.replace(final)
        return final

    def pending(self) -> list[Path]:
        files = []
        for p in self.incoming.glob("*.dcm"):
            try:
                files.append((p.stat().st_mtime, p))
            except FileNotFoundError:  # claimed by another worker meanwhile
                continue
        return [p for _, p in sorted(files)]

    def claim(self, path: Path) -> Path | None:
        """Atomically take a pending file; None if another worker was faster."""
        work = path.with_suffix(".work")
        try:
            path.rename(work)
        except FileNotFoundError:
            return None
        return work

    def recover(self, older_than: float = 3600) -> int:
        """Return files left claimed by a crashed worker to the queue."""
        n = 0
        now = time.time()
        for w in self.incoming.glob("*.work"):
            try:
                if now - w.stat().st_mtime > older_than:
                    w.rename(w.with_suffix(".dcm"))
                    n += 1
            except FileNotFoundError:
                continue
        return n


class SpoolWorker(threading.Thread):
    """Imports spooled objects; one savepoint per object, commit per batch."""

    def __init__(self, spool: Spool, maker: sessionmaker[Session], secret: bytes,
                 keep: bool = False, interval: float = 1.0, batch: int = 100,
                 notify=None, device_alerts: bool = False, retention_days: int = 0,
                 digests: bool | None = None, image_cache: Path | None = None,
                 iq_kick: bool = False, iq_hold_days: float = 14.0):
        super().__init__(name="dozimetrix-spool", daemon=True)
        self.spool, self.maker, self.secret = spool, maker, secret
        self.keep, self.interval, self.batch = keep, interval, batch
        # alert notifications when idle: [notify] of the toml as a dict (the settings are read
        # again for every run, so the web UI's changes apply at once), or a NotifySettings
        self.notify = notify
        self._last_dispatch = float("-inf")  # the first run is due at once, whatever the uptime
        self._sender: threading.Thread | None = None  # the notification run in flight
        self.run_device_alerts = device_alerts  # the live receiver: hourly device rules
        self._last_devices = float("-inf")
        self.run_digests = device_alerts if digests is None else digests  # monthly mail
        self._last_digests = float("-inf")
        self._last_repair = float("-inf")
        self.stop_event = threading.Event()
        self.stats: dict[str, int] = {}
        self.retention_days = retention_days  # failed/ and archive/: 0 keeps everything
        self._last_prune = float("-inf")
        # images of devices with image quality on go here instead of being deleted (and the
        # live receiver prunes it and starts the scorer: iq_kick)
        self.image_cache = image_cache
        self.run_iq = iq_kick
        self.iq_hold_s = iq_hold_days * 86400  # images served to a reader for grading
        self._last_iq = float("-inf")
        self._last_cache_prune = float("-inf")

    def run(self) -> None:
        while not self.stop_event.is_set():
            try:
                if not self.drain():
                    self.device_alerts()
                    self.digests()
                    self.repair_derived()
                    self.prune()
                    self.image_quality()
                    self.dispatch()
                    self.stop_event.wait(self.interval)
            except Exception:  # keep the worker alive; the object stays in incoming/
                self._failed("worker", "spool worker error")
                self.stop_event.wait(5)

    def stop(self) -> None:
        self.stop_event.set()

    def _failed(self, task: str, message: str) -> None:
        """A background task failed: logged with its traceback, and counted in ``stats``
        (``<task>_failed``), which the DICOM page shows, so it is not only in a log file."""
        log.exception(message)
        key = f"{task}_failed"
        self.stats[key] = self.stats.get(key, 0) + 1

    def digests(self, every: float = 3600.0) -> None:
        """Scheduled report digests (digests.py): the month's mail, at most every ``every`` s."""
        import time

        if not self.run_digests or time.monotonic() - self._last_digests < every:
            return
        self._last_digests = time.monotonic()
        from .. import digests, notify

        try:
            with self.maker() as session:
                if digests.load(session):
                    cfg = self.notify if isinstance(self.notify, notify.NotifySettings) \
                        else notify.load_settings(session, self.notify, self.secret)
                    sent = digests.run_due(session, cfg)
                    session.commit()
                    if sent:
                        log.info("digests: %s", sent)
        except Exception:  # noqa: BLE001 – never stops the import
            self._failed("digests", "digests failed")

    def device_alerts(self, every: float = 3600.0) -> None:
        """Device rules (silent device, dose drift), at most every ``every`` seconds."""
        import time

        if not self.run_device_alerts or time.monotonic() - self._last_devices < every:
            return
        self._last_devices = time.monotonic()
        from ..alerts import evaluate_devices

        try:
            with self.maker() as session:
                stats = evaluate_devices(session)
                session.commit()
            if stats.get("new"):
                log.info("device alerts: %s", dict(stats))
        except Exception:  # noqa: BLE001 – alerts must never stop the importer
            self._failed("device_alerts", "device alert evaluation failed")

    def repair_derived(self, every: float = 300.0) -> None:
        """Retry the studies whose exam codes / alerts failed at import (at most every
        ``every`` seconds) and publish how many still wait or were given up on."""
        import time

        if time.monotonic() - self._last_repair < every:
            return
        self._last_repair = time.monotonic()
        from ..maintenance import derive_status, repair_failed_derive

        try:
            with self.maker() as session:
                done = repair_failed_derive(session)
                session.commit()
                self.stats.update(derive_status(session))
            if done["retried"]:
                log.info("derive retries: %s", done)
        except Exception:  # noqa: BLE001 – a repair must never stop the importer
            self._failed("derive_repair", "derive repair failed")

    def dispatch(self, every: float = 30.0) -> None:
        """Send pending alert notifications, at most every ``every`` seconds. Sending (SMTP,
        HTTP) can take as long as its timeout: it runs in its own thread, never in the one
        that imports, and not twice at once."""
        import time

        if self.notify is None or time.monotonic() - self._last_dispatch < every:
            return
        if self._sender is not None and self._sender.is_alive():
            return  # the previous run is still waiting on a slow server
        self._last_dispatch = time.monotonic()
        self._sender = threading.Thread(target=self._send_notifications,
                                        name="dozimetrix-notify", daemon=True)
        self._sender.start()

    def _send_notifications(self) -> None:
        from ..notify import NotifySettings, dispatch, load_settings

        try:
            with self.maker() as session:
                cfg = self.notify if isinstance(self.notify, NotifySettings) \
                    else load_settings(session, self.notify, self.secret)
                sent = dispatch(session, cfg)
                session.commit()
                from ..loginwatch import check as login_check

                if login_check(session, cfg):  # many failed sign-ins: tell the admins
                    sent["loginwatch"] = 1
                session.commit()
            if sent:
                log.info("notifications: %s", dict(sent))
        except Exception:  # noqa: BLE001 – notifications must never stop the importer
            self._failed("notify", "notification dispatch failed")

    def prune(self) -> int:
        """Hourly: remove failed and archived objects (patient data) past the retention."""
        if time.monotonic() - self._last_prune < 3600:
            return 0
        self._last_prune = time.monotonic()  # checked hourly, also when nothing is removed
        from .. import siteconf

        days = siteconf.spool_retention(self.maker, self.retention_days)  # Admin → Settings
        if days <= 0:
            return 0
        cutoff = time.time() - days * 86400
        removed = 0
        for root in (self.spool.failed, self.spool.archive):
            for p in sorted(root.rglob("*"), reverse=True):  # files before their folders
                try:
                    if p.is_file() and p.stat().st_mtime < cutoff:
                        p.unlink()
                        removed += 1
                    elif p.is_dir() and p != root and not any(p.iterdir()):
                        p.rmdir()
                except OSError:
                    continue
        if removed:
            log.info("removed %d spool files older than %d days", removed, days)
        return removed

    def image_quality(self, every: float = 60.0) -> None:
        """Hourly: drop cached images past their day. Every minute: start the scorer when
        studies wait for it (its own process and lock: imagequality/runner.py)."""
        if not self.run_iq:
            return
        now = time.monotonic()
        try:
            if self.image_cache is not None and now - self._last_cache_prune >= 3600:
                self._last_cache_prune = now
                from ..imagequality.cache import ImageCache

                n = ImageCache(self.image_cache).prune(hold_s=self.iq_hold_s)
                if n:
                    log.info("image cache: removed %d file(s) past their day (or hold)", n)
            if now - self._last_iq >= every:
                self._last_iq = now
                from ..imagequality import runner

                if runner.kick(self.maker):
                    log.info("image quality: scorer started")
        except Exception:  # noqa: BLE001 – never stops the import
            self._failed("image_quality", "image quality housekeeping failed")

    def drain(self) -> int:
        """Import what is pending now; return the number of files handled."""
        self.spool.recover()
        files = self.spool.pending()[: self.batch]
        if not files:
            return 0
        # files leave the queue only once their rows are committed: a rollback puts the whole
        # batch back, so nothing is deleted or counted that the database does not hold
        done: list[tuple[Path, str, str, tuple[str, str] | None]] = []

        def put_back() -> None:
            for work, *_ in done:
                work.rename(work.with_suffix(".dcm"))
            self.stats["retried"] = self.stats.get("retried", 0) + len(done)

        with self.maker() as session:
            store = Store(session, self.secret, source="scp")
            for path in files:
                work = self.spool.claim(path)
                if work is None:
                    continue
                status, message, keep = self._one(session, store, work)
                if status == "retry":  # put it back, with the batch, and try again later
                    done.append((work, status, message, keep))
                    log.warning("database error, will retry %s: %s", path.name,
                                message.split(":", 1)[0])
                    session.rollback()
                    put_back()
                    return 0
                done.append((work, status, message, keep))
            try:
                session.commit()
            except SQLAlchemyError as e:
                log.warning("commit failed, batch will be retried: %s", e)
                session.rollback()
                put_back()
                return 0
        for work, status, message, keep in done:
            self.stats[status] = self.stats.get(status, 0) + 1
            self._dispose(work, status, message, keep)
        return len(done)

    def _one(self, session: Session, store: Store,
             path: Path) -> tuple[str, str, tuple[str, str] | None]:
        try:
            ds = read(path)
            if "SOPInstanceUID" not in ds or "SOPClassUID" not in ds:
                return "failed", "not a DICOM object (no SOP Instance/Class UID)", None
            with session.begin_nested():
                r = store.store(parse(ds))
            return r.status, r.message, r.keep_image
        except OperationalError as e:  # database unavailable/locked: not the object's fault
            return "retry", f"{type(e).__name__}: {e}", None
        except IntegrityError as e:  # a concurrent import created the same row: try again
            return "retry", f"{type(e).__name__}: {e}", None
        except Exception as e:
            return "failed", f"{type(e).__name__}: {e}", None

    def _dispose(self, path: Path, status: str, message: str,
                 keep: tuple[str, str] | None = None) -> None:
        name = path.with_suffix(".dcm").name
        if keep is not None and status != "failed" and self.image_cache is not None:
            from ..imagequality.cache import ImageCache

            try:  # the image is scored later (imagequality/runner.py) and kept a day
                ImageCache(self.image_cache).put_file(path, *keep, move=not self.keep)
                if not self.keep:
                    return
            except OSError:
                log.warning("could not keep %s for image quality", name)
        if status == "failed":
            target = self.spool.failed / name
            shutil.move(path, target)
            target.with_suffix(".reason").write_text(message + "\n")
            # the message may quote header values: it stays in the .reason file (0700 folder)
            log.warning("failed %s: %s", path.name, message.split(":", 1)[0][:80])
        elif self.keep:
            day = self.spool.archive / dt.date.today().strftime("%Y%m%d")
            day.mkdir(exist_ok=True)
            shutil.move(path, day / name)
        else:
            path.unlink(missing_ok=True)


