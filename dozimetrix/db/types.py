"""Portable column types with MariaDB-specific variants."""

from __future__ import annotations

from sqlalchemy import JSON, String
from sqlalchemy.dialects import mysql

_ASCII_BIN = dict(charset="ascii", collation="ascii_bin")


def AsciiId(length: int = 64):  # noqa: N802 - type factory
    """Exact-match ASCII identifier (DICOM UIDs, serials, hashes, codes).

    On MariaDB: VARCHAR(n) CHARACTER SET ascii COLLATE ascii_bin (compact, case-sensitive).
    Elsewhere: plain VARCHAR(n).
    """
    return (
        String(length)
        .with_variant(mysql.VARCHAR(length, **_ASCII_BIN), "mysql")
        .with_variant(mysql.VARCHAR(length, **_ASCII_BIN), "mariadb")
    )


def NameKey(length: int = 128):  # noqa: N802 - type factory
    """Exact-match key that may hold a name as written ("workspace.My audit · CT").

    On MariaDB: VARCHAR(n) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin (case- and accent-sensitive).
    Elsewhere: plain VARCHAR(n).
    """
    bin_ = dict(charset="utf8mb4", collation="utf8mb4_bin")
    return (
        String(length)
        .with_variant(mysql.VARCHAR(length, **bin_), "mysql")
        .with_variant(mysql.VARCHAR(length, **bin_), "mariadb")
    )


def Text(length: int = 255):  # noqa: N802
    """Human text; on MariaDB uses the database default (utf8mb4_unicode_ci, case-insensitive)."""
    return String(length)


JSONType = JSON
