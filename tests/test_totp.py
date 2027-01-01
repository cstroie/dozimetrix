"""The second factor: RFC 6238 codes, replay, the sign-in step, setup, the role policy, reset."""

import hashlib
import time

import pytest
from fastapi.testclient import TestClient

from dozimetrix import totp
from dozimetrix.api.app import create_app
from dozimetrix.config import Settings
from dozimetrix.db.migrate import upgrade
from dozimetrix.db.models import AuditLog, User
from dozimetrix.db.session import make_engine, make_sessionmaker
from dozimetrix.security import hash_password

# RFC 6238 appendix B, SHA-1: the ASCII key "12345678901234567890", 8 digits
RFC_KEY = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"


@pytest.mark.parametrize("t, code", [(59, "94287082"), (1111111109, "07081804"),
                                     (1111111111, "14050471"), (1234567890, "89005924"),
                                     (2000000000, "69279037"), (20000000000, "65353130")])
def test_rfc6238_vectors(t, code):
    assert totp.code_at(RFC_KEY, t // 30, digits=8, digest=hashlib.sha1) == code


def test_verify_window_and_replay():
    key = totp.new_secret()
    now = 1_700_000_000
    step = now // 30
    assert totp.verify(key, totp.code_at(key, step), now=now) == step
    assert totp.verify(key, totp.code_at(key, step - 1), now=now) == step - 1  # clock skew
    assert totp.verify(key, totp.code_at(key, step - 2), now=now) is None
    assert totp.verify(key, totp.code_at(key, step), last_step=step, now=now) is None  # replay
    assert totp.verify(key, "12 34", now=now) is None
    assert totp.uri(key, "ana").startswith("otpauth://totp/Dozimetrix:ana?secret=" + key)


def test_recovery_code_shape():
    codes = totp.new_recovery_codes()
    assert len(codes) == 8 and len(set(codes)) == 8
    assert totp.normalise_recovery(codes[0].upper().replace("-", " ")) == codes[0]


@pytest.fixture()
def app_parts(tmp_path):
    url = f"sqlite:///{tmp_path / 't.sqlite3'}"
    upgrade(url)
    engine = make_engine(url)
    maker = make_sessionmaker(engine)
    with maker() as s:
        s.add_all([
            User(username="viewer", password_hash=hash_password("viewer-pass-1"), roles="viewer"),
            User(username="boss", password_hash=hash_password("boss-pass-123"),
                 roles="viewer,admin"),
            User(username="boss2", password_hash=hash_password("boss2-pass-12"),
                 roles="viewer,admin"),
        ])
        s.commit()
    settings = Settings(database_url=url, data_dir=tmp_path, specs_dir=tmp_path / "specs",
                        plugins_dir=tmp_path / "plugins", mfa_required_roles=["admin"])
    return TestClient(create_app(settings, engine=engine, secret=b"k" * 32)), maker


def _enrol(client, user, pw):
    r = client.post("/api/login", json={"username": user, "password": pw})
    assert r.status_code == 200 and r.json()["mfa"] == "enrol"
    assert client.get("/api/studies").status_code == 403  # nothing else until it is set up
    assert client.get("/api/me").json()["mfa"]["enrol_now"] is True
    assert client.get("/login", follow_redirects=False).status_code == 200  # the setup is there
    setup = client.post("/api/me/totp/setup").json()
    key = setup["secret"]
    assert setup["qr"].startswith("data:image/svg+xml;base64,")
    assert client.post("/api/me/totp/confirm", json={"code": "000000"}).status_code == 400
    codes = client.post("/api/me/totp/confirm",
                        json={"code": totp.code_at(key, totp.step_of())}).json()["recovery_codes"]
    assert client.get("/api/me").json()["mfa"] == {"enrolled": True, "required": True,
                                                    "enrol_now": False, "recovery_left": 8}
    return key, codes


def test_policy_setup_and_code_step(app_parts):
    client, maker = app_parts
    key, codes = _enrol(client, "boss", "boss-pass-123")
    client.post("/api/logout")
    client.cookies.clear()

    r = client.post("/api/login", json={"username": "boss", "password": "boss-pass-123"})
    assert r.json()["mfa"] == "code"
    assert client.get("/api/me").status_code == 401  # the password alone is not a session
    assert client.post("/api/login/totp", json={"code": "123456"}).status_code == 401
    # the code used at setup is spent: the next step's code
    code = totp.code_at(key, totp.step_of() + 1)
    assert client.post("/api/login/totp", json={"code": code}).status_code == 200
    assert client.get("/api/me").json()["username"] == "boss"

    # a recovery code works once
    client.post("/api/logout")
    client.cookies.clear()
    client.post("/api/login", json={"username": "boss", "password": "boss-pass-123"})
    r = client.post("/api/login/totp", json={"code": codes[0]})
    assert r.status_code == 200 and r.json()["recovery_left"] == 7
    client.post("/api/logout")
    client.cookies.clear()
    client.post("/api/login", json={"username": "boss", "password": "boss-pass-123"})
    assert client.post("/api/login/totp", json={"code": codes[0]}).status_code == 401

    with maker() as s:
        u = s.query(User).filter_by(username="boss").one()
        assert u.totp_secret and key not in u.totp_secret  # sealed, not in clear
        actions = [a.action for a in s.query(AuditLog).order_by(AuditLog.id)]
    assert "user.totp.enrol" in actions and actions.count("login_failed") >= 2


def test_no_code_step_without_password(app_parts):
    client, _ = app_parts
    assert client.post("/api/login/totp", json={"code": "123456"}).status_code == 401


def test_optional_for_other_roles_and_disable(app_parts):
    client, _ = app_parts
    r = client.post("/api/login", json={"username": "viewer", "password": "viewer-pass-1"})
    assert r.json()["mfa"] is None
    assert client.get("/api/me").json()["mfa"]["required"] is False
    key = client.post("/api/me/totp/setup").json()["secret"]
    step = totp.step_of()
    client.post("/api/me/totp/confirm", json={"code": totp.code_at(key, step)})
    assert client.post("/api/me/totp/disable", json={"code": "000000"}).status_code == 400
    r = client.post("/api/me/totp/disable", json={"code": totp.code_at(key, step + 1)})
    assert r.status_code == 200
    assert client.get("/api/me").json()["mfa"]["enrolled"] is False


def test_admin_reset(app_parts):
    client, maker = app_parts
    _enrol(client, "boss2", "boss2-pass-12")
    assert client.post("/api/users/boss2/totp/reset").status_code == 400  # not one's own
    client.post("/api/logout")
    client.cookies.clear()
    _enrol(client, "boss", "boss-pass-123")
    assert client.post("/api/users/boss2/totp/reset").status_code == 200
    with maker() as s:
        assert s.query(User).filter_by(username="boss2").one().totp_secret is None


def test_expired_pending_step(app_parts, monkeypatch):
    client, _ = app_parts
    key, _codes = _enrol(client, "boss", "boss-pass-123")
    client.post("/api/logout")
    client.cookies.clear()
    client.post("/api/login", json={"username": "boss", "password": "boss-pass-123"})
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 400)
    code = totp.code_at(key, totp.step_of())
    assert client.post("/api/login/totp", json={"code": code}).status_code == 401


def test_trusted_device_skips_the_code_until_signed_out_everywhere(app_parts):
    client, maker = app_parts
    key, _codes = _enrol(client, "boss", "boss-pass-123")
    client.post("/api/logout")
    client.cookies.clear()
    r = client.post("/api/login", json={"username": "boss", "password": "boss-pass-123"})
    assert r.json() == {"mfa": "code", "trust_days": 30.0}
    client.post("/api/login/totp", json={"code": totp.code_at(key, totp.step_of() + 1),
                                         "trust": True})
    assert "dt_trust" in client.cookies
    client.post("/api/logout")  # this browser only: the trust stays
    r = client.post("/api/login", json={"username": "boss", "password": "boss-pass-123"})
    assert r.json()["username"] == "boss"  # no code step
    assert r.json()["mfa"] is None  # and no setup: the second factor is there already
    assert client.post("/api/login", json={"username": "boss", "password": "wrong-pass-12"}
                       ).status_code == 401  # the password is still needed
    with maker() as s:
        detail = s.query(AuditLog).filter_by(action="login").order_by(AuditLog.id.desc()).first().detail
    assert detail == {"factor": "trusted-device"}
    client.post("/api/login", json={"username": "boss", "password": "boss-pass-123"})
    client.post("/api/logout/all")  # ends the trust too
    r = client.post("/api/login", json={"username": "boss", "password": "boss-pass-123"})
    assert r.json()["mfa"] == "code"


def test_cli_reset_for_a_lone_admin(app_parts, capsys):
    from dozimetrix import cli

    client, maker = app_parts
    url = str(client.app.state.settings.database_url)
    _enrol(client, "boss", "boss-pass-123")
    assert client.get("/api/me").status_code == 200
    assert cli.main(["user", "totp-reset", "nobody", "--url", url]) == 2
    assert cli.main(["user", "list", "--url", url]) == 0
    assert "2-step" in capsys.readouterr().out
    assert cli.main(["user", "totp-reset", "boss", "--url", url]) == 0
    assert client.get("/api/me").status_code == 401  # the session ended
    with maker() as s:
        u = s.query(User).filter_by(username="boss").one()
        assert u.totp_secret is None and u.recovery_hashes is None
        row = s.query(AuditLog).filter_by(action="user.totp.reset").one()
        assert row.username.startswith("cli:") and row.target == "user:boss"
    client.cookies.clear()
    r = client.post("/api/login", json={"username": "boss", "password": "boss-pass-123"})
    assert r.json()["mfa"] == "enrol"  # the role still needs one: set up afresh
    assert cli.main(["user", "totp-reset", "boss", "--url", url]) == 0  # nothing to do


def test_new_recovery_codes_need_a_code_from_the_app(app_parts):
    client, maker = app_parts
    key, old = _enrol(client, "boss", "boss-pass-123")
    step = totp.step_of()
    assert client.post("/api/me/totp/recovery", json={"code": old[0]}).status_code == 400
    assert client.post("/api/me/totp/recovery",
                       json={"code": totp.code_at(key, step)}).status_code == 400  # spent at setup
    r = client.post("/api/me/totp/recovery", json={"code": totp.code_at(key, step + 1)})
    assert r.status_code == 200
    new = r.json()["recovery_codes"]
    assert len(new) == 8 and not set(new) & set(old)
    assert client.get("/api/me").json()["mfa"]["recovery_left"] == 8
    assert client.get("/api/me").status_code == 200  # the session stays
    client.post("/api/logout")
    client.cookies.clear()
    client.post("/api/login", json={"username": "boss", "password": "boss-pass-123"})
    assert client.post("/api/login/totp", json={"code": old[1]}).status_code == 401  # old ones gone
    assert client.post("/api/login/totp", json={"code": new[0]}).status_code == 200
    with maker() as s:
        assert s.query(AuditLog).filter_by(action="user.totp.recovery_new").count() == 1
