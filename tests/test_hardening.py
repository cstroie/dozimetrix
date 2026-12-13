"""Web hardening: headers, login throttle, session revocation, same-origin writes, size caps."""

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from dozimetrix.api.app import create_app
from dozimetrix.api.hardening import LoginThrottle
from dozimetrix.config import Settings
from dozimetrix.db.migrate import upgrade
from dozimetrix.db.models import User
from dozimetrix.db.session import make_engine, make_sessionmaker
from dozimetrix.security import hash_password


@pytest.fixture()
def client(tmp_path):
    url = f"sqlite:///{tmp_path / 'h.sqlite3'}"
    upgrade(url)
    engine = make_engine(url)
    with make_sessionmaker(engine)() as s:
        s.add_all([
            User(username="viewer", password_hash=hash_password("viewer-pass-1"), roles="viewer"),
            User(username="boss", password_hash=hash_password("boss-pass-123"),
                 roles="viewer,admin"),
        ])
        s.commit()
    settings = Settings(database_url=url, data_dir=tmp_path, specs_dir=tmp_path / "specs",
                        plugins_dir=tmp_path / "plugins", max_upload_mb=0.01)
    return TestClient(create_app(settings, engine=engine, secret=b"k" * 32))


def login(client, user, pw):
    client.cookies.clear()
    r = client.post("/api/login", json={"username": user, "password": pw})
    assert r.status_code == 200, r.text
    return r


def test_security_headers_on_pages_and_api(client):
    login(client, "viewer", "viewer-pass-1")
    for path in ("/", "/api/me", "/login"):
        r = client.get(path)
        assert "script-src 'self'" in r.headers["content-security-policy"]
        assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["referrer-policy"] == "same-origin"
    assert "<script type=\"module\">" not in client.get("/login").text  # no inline scripts


def test_host_header_is_escaped_in_pages(client):
    login(client, "viewer", "viewer-pass-1")
    r = client.get("/", headers={"host": 'evil"><script>x</script>'})
    assert "<script>x</script>" not in r.text


def test_login_is_throttled_per_username():
    t = LoginThrottle(max_failures=3, max_per_ip=100)

    class Req:
        client = type("C", (), {"host": "1.2.3.4"})

    for _ in range(3):
        t.check(Req, "login", "boss")
        t.fail(Req, "login", "boss")
    with pytest.raises(Exception) as e:
        t.check(Req, "login", "boss")
    assert e.value.status_code == 429 and int(e.value.headers["Retry-After"]) > 0
    t.check(Req, "login", "viewer")  # another username is not locked


def test_login_throttle_through_the_api(client):
    for _ in range(5):
        r = client.post("/api/login", json={"username": "boss", "password": "wrong-password"})
        assert r.status_code == 401
    r = client.post("/api/login", json={"username": "boss", "password": "boss-pass-123"})
    assert r.status_code == 429 and "retry-after" in r.headers


def test_password_change_ends_other_sessions(client):
    login(client, "viewer", "viewer-pass-1")
    old = client.cookies.get("dt_session")
    r = client.put("/api/me/password", json={"current": "viewer-pass-1", "new": "viewer-pass-2"})
    assert r.status_code == 200
    assert client.get("/api/me").status_code == 200  # this browser got a fresh cookie
    client.cookies.clear()
    client.cookies.set("dt_session", old)
    assert client.get("/api/me").status_code == 401  # the old token no longer works


def test_role_change_ends_sessions(client):
    login(client, "viewer", "viewer-pass-1")
    viewer_cookie = client.cookies.get("dt_session")
    login(client, "boss", "boss-pass-123")
    r = client.patch("/api/users/viewer", json={"roles": ["viewer", "exporter"]})
    assert r.status_code == 200
    client.cookies.clear()
    client.cookies.set("dt_session", viewer_cookie)
    assert client.get("/api/me").status_code == 401


def test_cross_origin_writes_are_refused(client):
    login(client, "boss", "boss-pass-123")
    body = {"year": 2026, "quarter": 3, "finding": "f", "action": "a"}
    r = client.post("/api/actions", json=body, headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post("/api/actions", json=body, headers={"origin": "http://testserver"})
    assert r.status_code == 200


def test_viewer_cannot_write_actions_or_list_uploads(client):
    login(client, "viewer", "viewer-pass-1")
    body = {"year": 2026, "quarter": 3, "finding": "f", "action": "a"}
    assert client.post("/api/actions", json=body).status_code == 403
    assert client.post("/api/alerts/ack", json={"ids": [1]}).status_code == 403
    assert client.get("/api/survey/uploads").status_code == 403


def test_oversized_body_is_refused(client):
    login(client, "boss", "boss-pass-123")
    r = client.post("/api/import/sizes", content=b"x" * 20000,
                    headers={"content-type": "text/csv"})
    assert r.status_code == 413


def test_live_rejects_too_many_topics(client):
    login(client, "viewer", "viewer-pass-1")
    topics = ",".join(f"study:{i}" for i in range(30))
    assert client.get("/api/live", params={"topics": topics}).status_code == 400


def test_forwarded_host_alone_does_not_make_an_origin_same(client):
    login(client, "boss", "boss-pass-123")
    body = {"year": 2026, "quarter": 3, "finding": "f", "action": "a"}
    r = client.post("/api/actions", json=body,
                    headers={"origin": "https://evil.example", "x-forwarded-host": "evil.example"})
    assert r.status_code == 403


def test_writes_through_a_proxy_that_rewrites_host(tmp_path):
    """A proxy that sends Host: 127.0.0.1:8104 is configured with allowed_hosts."""
    url = f"sqlite:///{tmp_path / 'p.sqlite3'}"
    upgrade(url)
    engine = make_engine(url)
    with make_sessionmaker(engine)() as s:
        s.add(User(username="boss", password_hash=hash_password("boss-pass-123"),
                   roles="viewer,admin"))
        s.commit()
    settings = Settings(database_url=url, data_dir=tmp_path, specs_dir=tmp_path / "specs",
                        plugins_dir=tmp_path / "plugins",
                        web_allowed_hosts=["dose.example", "testserver"])
    client = TestClient(create_app(settings, engine=engine, secret=b"k" * 32))
    login(client, "boss", "boss-pass-123")
    body = {"year": 2026, "quarter": 3, "finding": "f", "action": "a"}
    r = client.post("/api/actions", json=body, headers={"origin": "https://dose.example"})
    assert r.status_code == 200


def test_throttle_is_per_address_and_name():
    t = LoginThrottle(max_failures=3, max_per_ip=100)

    def req(ip):
        return type("R", (), {"client": type("C", (), {"host": ip})})

    for _ in range(3):
        t.fail(req("1.1.1.1"), "login", "boss")
    with pytest.raises(HTTPException):
        t.check(req("1.1.1.1"), "login", "boss")
    t.check(req("2.2.2.2"), "login", "boss")  # a stranger's failures do not lock the real user


def test_open_ended_date_filters_do_not_crash():
    import datetime as dt

    from dozimetrix import query

    now = dt.datetime(2026, 11, 25)
    for q in ("date:2026-01-01..", "date:..2026-01-01", "date:99999999d"):
        assert query.conditions(query.parse(q), now)


def test_logout_ends_this_session_only(client, tmp_path):
    from sqlalchemy import select

    from dozimetrix.db.models import AuditLog

    login(client, "viewer", "viewer-pass-1")
    other = client.cookies.get("dt_session")  # another device
    login(client, "viewer", "viewer-pass-1")
    copied = client.cookies.get("dt_session")
    assert client.post("/api/logout").status_code == 200
    client.cookies.clear()
    client.cookies.set("dt_session", copied)
    assert client.get("/api/me").status_code == 401  # this token is dead, copies too
    client.cookies.clear()
    client.cookies.set("dt_session", other)
    assert client.get("/api/me").status_code == 200  # the other device stays signed in
    with make_sessionmaker(make_engine(f"sqlite:///{tmp_path / 'h.sqlite3'}"))() as s:
        assert "logout" in [a for (a,) in s.execute(select(AuditLog.action))]


def test_sign_out_everywhere_ends_every_session(client, tmp_path):
    from sqlalchemy import select

    from dozimetrix.db.models import AuditLog

    login(client, "viewer", "viewer-pass-1")
    other = client.cookies.get("dt_session")
    login(client, "viewer", "viewer-pass-1")
    assert client.post("/api/logout/all").status_code == 200
    client.cookies.clear()
    client.cookies.set("dt_session", other)
    assert client.get("/api/me").status_code == 401
    with make_sessionmaker(make_engine(f"sqlite:///{tmp_path / 'h.sqlite3'}"))() as s:
        assert "logout_all" in [a for (a,) in s.execute(select(AuditLog.action))]


def test_expired_revocations_are_pruned(tmp_path):
    from dozimetrix.api.hardening import prune_revoked
    from dozimetrix.db.models import RevokedSession

    url = f"sqlite:///{tmp_path / 'r.sqlite3'}"
    upgrade(url)
    maker = make_sessionmaker(make_engine(url))
    with maker() as s:
        s.add(User(id=1, username="u", password_hash="x", roles="viewer"))
        s.flush()
        s.add_all([RevokedSession(user_id=1, nonce="a", exp=100.0),
                   RevokedSession(user_id=1, nonce="b", exp=900.0)])
        s.commit()
        assert prune_revoked(s, now=500.0) == 1


def test_oversized_credentials_never_reach_scrypt(client, monkeypatch):
    import dozimetrix.api.app as app_mod

    calls = []
    monkeypatch.setattr(app_mod, "verify_password", lambda *a: calls.append(a) or False)
    r = client.post("/api/login", json={"username": "boss", "password": "x" * 2000})
    assert r.status_code == 422
    r = client.post("/api/login", json={"username": "u" * 500, "password": "x"})
    assert r.status_code == 422
    assert calls == []


def test_a_password_longer_than_the_limit_cannot_be_set(client):
    login(client, "boss", "boss-pass-123")
    r = client.patch("/api/users/viewer", json={"password": "p" * 1025})
    assert r.status_code in (400, 422)
    r = client.put("/api/me/password", json={"current": "boss-pass-123", "new": "p" * 1025})
    assert r.status_code in (400, 422)


def test_a_full_password_check_queue_answers_busy(client):
    slots = client.app.state.scrypt_slots
    slots.wait_s = 0.01
    held = [slots._sem.acquire(blocking=False) for _ in range(4)]
    try:
        assert all(held)
        r = client.post("/api/login", json={"username": "boss", "password": "boss-pass-123"})
        assert r.status_code == 503 and r.headers["retry-after"] == "2"
    finally:
        for _ in held:
            slots._sem.release()
    login(client, "boss", "boss-pass-123")


def test_reaching_the_limit_writes_one_throttled_row(client, tmp_path):
    from sqlalchemy import select

    from dozimetrix.db.models import AuditLog

    for _ in range(7):  # one user's forgotten password: refused, but no lock row
        client.post("/api/login", json={"username": "boss", "password": "wrong-password"})
    for i in range(20):  # many names from one address: the address is locked
        client.post("/api/login", json={"username": f"guess{i}", "password": "x"})
    with make_sessionmaker(make_engine(f"sqlite:///{tmp_path / 'h.sqlite3'}"))() as s:
        actions = [a for (a,) in s.execute(select(AuditLog.action))]
    assert actions.count("login_failed") == 20 and actions.count("login_throttled") == 1


def test_failed_sign_in_keeps_a_tag_for_an_unknown_name(client, tmp_path):
    from sqlalchemy import select

    from dozimetrix.db.models import AuditLog
    from dozimetrix.security import login_name_tag

    client.post("/api/login", json={"username": "boss", "password": "wrong-password"})
    client.post("/api/login", json={"username": "MySecret-Pass1", "password": "x"})
    with make_sessionmaker(make_engine(f"sqlite:///{tmp_path / 'h.sqlite3'}"))() as s:
        targets = [t for (t,) in s.execute(select(AuditLog.target)
                                           .where(AuditLog.action == "login_failed"))]
    assert targets[0] == "boss"
    assert targets[1] == login_name_tag(b"k" * 32, "mysecret-pass1")
    assert "MySecret" not in str(targets)


def test_the_throttle_survives_a_restart(client, tmp_path):
    from sqlalchemy import select

    from dozimetrix.db.models import LoginFailure

    for _ in range(5):
        client.post("/api/login", json={"username": "boss", "password": "wrong-password"})
    url = f"sqlite:///{tmp_path / 'h.sqlite3'}"
    engine = make_engine(url)
    settings = Settings(database_url=url, data_dir=tmp_path, specs_dir=tmp_path / "specs",
                        plugins_dir=tmp_path / "plugins")
    again = TestClient(create_app(settings, engine=engine, secret=b"k" * 32))
    r = again.post("/api/login", json={"username": "boss", "password": "boss-pass-123"})
    assert r.status_code == 429
    with make_sessionmaker(engine)() as s:
        keys = [k for (k,) in s.execute(select(LoginFailure.key))]
    assert keys and not any("boss" in k or "testclient" in k for k in keys)


def test_old_failures_are_pruned(tmp_path):
    from dozimetrix.api.hardening import DbFailures, prune_failures

    url = f"sqlite:///{tmp_path / 'p.sqlite3'}"
    upgrade(url)
    maker = make_sessionmaker(make_engine(url))
    store = DbFailures(maker, b"k" * 32)
    store.add(["a"], 1000.0)
    store.add(["a"], 5000.0)
    with maker() as s:
        assert prune_failures(s, window_s=900, now=5100.0) == 1
        s.commit()
    assert store.recent(["a"], 0) == {"a": [5000.0]}


def test_web_warnings():
    from dozimetrix.api.hardening import web_warnings

    safe = Settings(web_host="127.0.0.1")
    assert web_warnings(safe) == []
    open_ = Settings(web_host="0.0.0.0", web_trusted_proxies=["10.0.0.0/8"])
    text = " ".join(web_warnings(open_))
    assert "range" in text and "secure_cookies" in text and "allowed_hosts" in text
    closed = Settings(web_host="0.0.0.0", secure_cookies=True, web_allowed_hosts=["d.example"])
    assert len(web_warnings(closed)) == 1  # only the reminder to use a proxy


def test_a_page_sends_to_sign_in_and_back(client):
    r = client.get("/studies.html?q=CT", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?next=%2Fstudies.html%3Fq%3DCT"
    login(client, "viewer", "viewer-pass-1")
    client.post("/api/logout")
    client.cookies.set("dt_session", "stale.token")
    r = client.get("/charts.html", follow_redirects=False)
    assert "expired=1" in r.headers["location"] and "next=%2Fcharts.html" in r.headers["location"]


def test_sign_in_page(client, tmp_path):
    from dozimetrix.db.models import AppSetting

    r = client.get("/login")
    assert r.headers["cache-control"] == "no-store" and "login-site" not in r.text
    with make_sessionmaker(make_engine(f"sqlite:///{tmp_path / 'h.sqlite3'}"))() as s:
        s.add(AppSetting(key="site", value={"name": "Spital <b>&</b>", "code": "X"}))
        s.commit()
    r = client.get("/login")
    assert '<p class="login-site">Spital &lt;b&gt;&amp;&lt;/b&gt;</p>' in r.text
    login(client, "viewer", "viewer-pass-1")
    r = client.get("/login", follow_redirects=False)  # signed in already
    assert r.status_code == 303 and r.headers["location"] == "/"
