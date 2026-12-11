"""The image cache: DX/CR images kept one day for their image-quality scoring and an audit.

    imagecache/<study uid>/<sop uid>.dcm   the image (patient data: folders 0700, files 0600)
    imagecache/<study uid>/<sop uid>.png   its preview with the measured regions marked
    imagecache/<study uid>/<sop uid>.hold  served to a reader for grading: the image and its
                                           preview are kept ``hold_s`` from then (14 days)

Files are put there by the import (an image already received for a device with image quality
on, instead of deleting it) or by the scorer (fetched from the PACS). ``prune`` removes what is
older than the time to live, by modification time; a read does not extend it, a hold does.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import time
from pathlib import Path

TTL_S = 24 * 3600
HOLD_S = 14 * 86400


def safe_name(uid: str) -> str:
    """A UID as a file name: digits and dots, with a hash when it had to be cut or cleaned."""
    safe = "".join(c for c in uid if c.isdigit() or c == ".")[:64] or "obj"
    if safe != uid:
        safe += "-" + hashlib.sha256(uid.encode()).hexdigest()[:12]
    return safe


class ImageCache:
    def __init__(self, root: Path | str):
        self.root = Path(root)

    def _dir(self, study_uid: str, create: bool = False) -> Path:
        d = self.root / safe_name(study_uid)
        if create:
            self.root.mkdir(parents=True, exist_ok=True)
            os.chmod(self.root, 0o700)
            d.mkdir(exist_ok=True)
            os.chmod(d, 0o700)
        return d

    def path(self, study_uid: str, sop_uid: str, suffix: str = ".dcm") -> Path:
        return self._dir(study_uid) / (safe_name(sop_uid) + suffix)

    def hold(self, study_uid: str, sop_uid: str) -> None:
        """Keep this image (and its preview) ``hold_s`` from now: it was served to a reader,
        who may grade it days later, or a second reader may grade it too."""
        p = self.path(study_uid, sop_uid, ".hold")
        if p.parent.is_dir():
            fd = os.open(p, os.O_WRONLY | os.O_CREAT, 0o600)
            os.close(fd)
            os.utime(p)

    def has(self, study_uid: str, sop_uid: str) -> bool:
        return self.path(study_uid, sop_uid).is_file()

    def files(self, study_uid: str) -> list[Path]:
        d = self._dir(study_uid)
        return sorted(d.glob("*.dcm")) if d.is_dir() else []

    def put_file(self, src: Path, study_uid: str, sop_uid: str, move: bool = True) -> Path:
        """Take a received file into the cache (moved, or copied when the caller keeps it)."""
        self._dir(study_uid, create=True)
        dst = self.path(study_uid, sop_uid)
        part = dst.with_suffix(".part")
        if move:
            shutil.move(str(src), part)
        else:
            shutil.copyfile(src, part)
        os.chmod(part, 0o600)
        part.replace(dst)
        return dst

    def put_dataset(self, ds, study_uid: str, sop_uid: str) -> Path:
        """Write a dataset fetched into memory (``qr.fetch_images``)."""
        self._dir(study_uid, create=True)
        dst = self.path(study_uid, sop_uid)
        part = dst.with_suffix(".part")
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            ds.save_as(f, enforce_file_format=True)
        part.replace(dst)
        return dst

    def put_bytes(self, data: bytes, study_uid: str, sop_uid: str, suffix: str) -> Path:
        self._dir(study_uid, create=True)
        dst = self.path(study_uid, sop_uid, suffix)
        part = dst.with_name(dst.name + ".part")
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        part.replace(dst)
        return dst

    def prune(self, ttl_s: float = TTL_S, now: float | None = None,
              hold_s: float = HOLD_S) -> int:
        """Remove the files older than ``ttl_s`` (a held image: its hold older than ``hold_s``)
        and the folders left empty; the number removed."""
        if not self.root.is_dir():
            return 0
        now = now or time.time()
        cutoff, hold_cutoff = now - ttl_s, now - hold_s
        removed = 0
        for p in sorted(self.root.rglob("*"), reverse=True):  # files before their folders
            try:
                if p.is_file():
                    if p.suffix == ".hold":
                        old = p.stat().st_mtime < hold_cutoff
                    else:
                        h = p.with_suffix(".hold")
                        held = h.is_file() and h.stat().st_mtime >= hold_cutoff
                        old = not held and p.stat().st_mtime < cutoff
                    if old:
                        p.unlink()
                        removed += 1
                elif p.is_dir() and not any(p.iterdir()):
                    p.rmdir()
            except OSError:
                continue
        return removed
