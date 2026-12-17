"""Fixtures: every DB test runs on SQLite and, when DOZIMETRIX_TEST_DB_URL or [database] test_url
in the config file points to a MariaDB test database, on MariaDB too (the schema is dropped and
recreated per session). The run's header names the backends, so a skipped MariaDB shows."""

from __future__ import annotations

import os

import pytest
from sqlalchemy import text

from dozimetrix.config import load_settings
from dozimetrix.db.migrate import upgrade
from dozimetrix.db.models import Base
from dozimetrix.db.session import make_engine, make_sessionmaker

BACKENDS = ["sqlite"]
# the environment first: CI's MariaDB job has no config file (the app itself reads none)
TEST_URL = os.environ.get("DOZIMETRIX_TEST_DB_URL") or load_settings().test_database_url
if TEST_URL:
    BACKENDS.append("mariadb")


def pytest_report_header(config):
    if TEST_URL:
        return "database backends: sqlite, mariadb"
    return "database backends: sqlite ONLY (set DOZIMETRIX_TEST_DB_URL for MariaDB)"


def _reset_mariadb(engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("SET FOREIGN_KEY_CHECKS=0"))
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(text(f"DROP TABLE IF EXISTS `{table.name}`"))
        conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
        conn.execute(text("SET FOREIGN_KEY_CHECKS=1"))


@pytest.fixture(scope="session", params=BACKENDS)
def engine(request, tmp_path_factory):
    if request.param == "sqlite":
        url = f"sqlite:///{tmp_path_factory.mktemp('db') / 'test.sqlite3'}"
        eng = make_engine(url)
    else:
        url = TEST_URL
        eng = make_engine(url)
        _reset_mariadb(eng)
    upgrade(url)
    eng.info_url = url
    yield eng
    eng.dispose()


@pytest.fixture
def session(engine):
    """A session wrapped in a transaction that is rolled back after the test."""
    conn = engine.connect()
    trans = conn.begin()
    sess = make_sessionmaker(engine)(bind=conn, join_transaction_mode="create_savepoint")
    yield sess
    sess.close()
    trans.rollback()
    conn.close()


@pytest.fixture(autouse=True, scope="session")
def _no_mfa_policy():
    """The suite signs in with passwords only; tests of the second factor set
    ``Settings(mfa_required_roles=...)`` themselves. Session scope: it must hold before the
    module-scoped clients are built."""
    from dozimetrix import config

    saved, config.DEFAULT_MFA_ROLES = config.DEFAULT_MFA_ROLES, ()
    yield
    config.DEFAULT_MFA_ROLES = saved


@pytest.fixture(autouse=True)
def _no_explicit_config():
    """`dozimetrix --config` sets a process-wide path: never let one test's leak into the next."""
    yield
    from dozimetrix import config

    config.set_config_path(None)
    from dozimetrix import refcache

    refcache.clear()  # the cached tables belong to this test's database


# also for fixtures wider than a test (a module's database), set up before _romanian_pack runs
from dozimetrix import pack as _pack  # noqa: E402

_pack.fallback = "ro"


@pytest.fixture(autouse=True)
def _romanian_pack(monkeypatch):
    """The suite was written for the Romanian pack: a database with no pack chosen resolves to
    it (tests/test_pack.py covers the generic pack and the resolution itself)."""
    from dozimetrix import nationalid, pack, refcache

    monkeypatch.setattr(pack, "fallback", "ro")
    monkeypatch.setattr(pack, "_current", None)
    nationalid.enable(pack.get("ro").id_schemes)
    refcache.clear()
