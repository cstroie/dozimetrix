"""[qr] section of the configuration: days and interval of the qr --loop daemon."""
from dozimetrix import config
from dozimetrix.cli import build_parser


def _load(tmp_path, monkeypatch, text):
    f = tmp_path / "d.toml"
    f.write_text(text)
    monkeypatch.setattr(config, "_explicit", f)
    return config.load_settings()


def test_defaults(tmp_path, monkeypatch):
    s = _load(tmp_path, monkeypatch, "")
    assert (s.qr_days, s.qr_interval) == (2, 720)


def test_from_toml(tmp_path, monkeypatch):
    s = _load(tmp_path, monkeypatch, "[qr]\ndays = 5\ninterval = 300\n")
    assert (s.qr_days, s.qr_interval) == (5, 300)


def test_values_are_clamped(tmp_path, monkeypatch):
    s = _load(tmp_path, monkeypatch, "[qr]\ndays = 0\ninterval = -1\n")
    assert (s.qr_days, s.qr_interval) == (1, 1)


def test_cli_flags_default_to_the_config():
    a = build_parser().parse_args(["qr", "--loop"])
    assert a.days is None and a.interval is None
    a = build_parser().parse_args(["qr", "--days", "3", "--interval", "60"])
    assert (a.days, a.interval) == (3, 60)


def test_qr_date_range_and_its_usage_errors():
    import argparse
    import datetime as dt

    import pytest

    from dozimetrix import cli

    today = dt.date(2026, 12, 3)
    s = argparse.Namespace(qr_days=3)

    def rng(**kw):
        a = argparse.Namespace(**{"date_from": None, "date_to": None, "days": None, **kw})
        return cli._qr_range(a, s, today)

    assert rng() == (dt.date(2026, 12, 1), today)  # [qr] days, today included
    assert rng(days=1) == (today, today)
    assert rng(date_from="2026-11-01") == (dt.date(2026, 11, 1), today)
    assert rng(date_from="2026-11-01", date_to="2026-11-02") == (dt.date(2026, 11, 1),
                                                                 dt.date(2026, 11, 2))
    for bad, msg in [({"date_to": "2026-11-02"}, "--to needs --from"), ({"days": 0}, "at least 1"),
                     ({"date_from": "2026-11-05", "date_to": "2026-11-01"}, "is after")]:
        with pytest.raises(cli._Usage, match=msg):
            rng(**bad)
