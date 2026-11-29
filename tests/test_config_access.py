"""A config or secret that exists but cannot be read must stop the command, never fall back
to another config (another database, another secret) or create a new secret."""

import os

import pytest

from dozimetrix import config
from dozimetrix.security import load_or_create_secret

pytestmark = pytest.mark.skipif(os.geteuid() == 0, reason="root reads everything")


def test_unreadable_config_folder_is_an_error(tmp_path, monkeypatch):
    etc = tmp_path / "etc"
    etc.mkdir()
    (etc / "dozimetrix.toml").write_text('[database]\nurl = "sqlite://"\n')
    etc.chmod(0o750)
    etc.chmod(0o600)  # no x: like /etc/dozimetrix (0750 root:dozimetrix) for another user
    monkeypatch.setattr(config, "_candidate_files", lambda: [etc / "dozimetrix.toml"])
    try:
        with pytest.raises(config.ConfigError, match="cannot read"):
            config.load_settings()
    finally:
        etc.chmod(0o750)


def test_unreadable_config_file_is_an_error(tmp_path, monkeypatch):
    f = tmp_path / "dozimetrix.toml"
    f.write_text('[database]\nurl = "sqlite://"\n')
    f.chmod(0)
    monkeypatch.setattr(config, "_candidate_files", lambda: [f])
    with pytest.raises(config.ConfigError):
        config.load_settings()


def test_missing_config_still_falls_back(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "_candidate_files", lambda: [tmp_path / "none.toml"])
    assert config.load_settings().source is None


def test_hidden_secret_is_not_recreated(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    load_or_create_secret(d / "secret")
    before = (d / "secret").read_bytes()
    d.chmod(0o600)
    try:
        with pytest.raises(PermissionError, match="cannot be read or created"):
            load_or_create_secret(d / "secret")
    finally:
        d.chmod(0o700)
    assert (d / "secret").read_bytes() == before
