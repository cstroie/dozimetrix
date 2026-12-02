"""Tests for notify.py: alert notifications (email, ntfy)."""

from __future__ import annotations

import email
import email.policy
import http.server
import smtplib
import ssl
import threading
from datetime import datetime

import pytest

from dozimetrix import notify
from dozimetrix.db.models import Alert, AlertRule, Device, Study
from tests.smtp_stub import SmtpStub, self_signed


class TestNotifySettings:
    def test_defaults(self):
        cfg = notify.NotifySettings()
        assert cfg.email_to == []
        assert cfg.email_from is None
        assert cfg.smtp_host is None
        assert cfg.smtp_port == 587
        assert cfg.smtp_starttls is True
        assert cfg.smtp_ssl is False
        assert cfg.smtp_user is None
        assert cfg.smtp_password is None
        assert cfg.ntfy_url is None
        assert cfg.ntfy_token is None
        assert cfg.max_age_hours == 48
        assert cfg.timeout == 15

    def test_from_dict(self):
        raw = {
            "email_to": ["a@b.c"],
            "email_from": "d@e.f",
            "smtp_host": "smtp.example.com",
            "smtp_port": 465,
            "smtp_starttls": False,
            "smtp_ssl": True,
            "smtp_user": "user",
            "smtp_password": "pass",
            "ntfy_url": "https://ntfy.example.org",
            "ntfy_token": "token123",
            "max_age_hours": 24,
            "base_url": "https://dose.org",
        }
        cfg = notify.NotifySettings.from_dict(raw)
        assert cfg.email_to == ["a@b.c"]
        assert cfg.smtp_port == 465
        assert cfg.smtp_ssl is True
        assert cfg.smtp_starttls is False
        assert cfg.ntfy_url == "https://ntfy.example.org"
        assert cfg.max_age_hours == 24
        assert cfg.base_url == "https://dose.org"

    def test_channels_property(self):
        cfg = notify.NotifySettings()
        assert cfg.channels == []

        cfg.smtp_host = "smtp.example.com"
        cfg.email_to = ["a@b.c"]
        assert "email" in cfg.channels

        cfg.ntfy_url = "https://ntfy.sh"
        assert "ntfy" in cfg.channels


class TestCompose:
    def setup_method(self):
        self.rule = AlertRule(id=1, name="High DAP", kind="dap", severity="alert", note="Test note")
        self.study = Study(
            id=10,
            study_uid="1.2.3",
            study_description="CT Abdomen",
            modality="CT",
            study_datetime=datetime(2026, 1, 15, 10, 30),
            device=Device(id=1, display_name="CT-1"),
        )
        self.alert = Alert(
            id=100,
            rule_id=1,
            study_id=10,
            value=300.0,
            severity="alert",
            message="DAP 300 Gy·cm² exceeds 250",
            study_datetime=datetime(2026, 1, 15, 10, 30),
        )

    def test_compose_alert(self):
        msg = notify.compose(self.alert, self.rule, self.study, "CT-1", "https://dose.org")
        assert "[Dozimetrix] ALERT: High DAP" in msg.title
        assert "High DAP" in msg.body
        assert "DAP 300 Gy·cm² exceeds 250" in msg.body
        assert "CT Abdomen" in msg.body
        assert "CT-1" in msg.body
        assert msg.link == "https://dose.org/study.html?id=10"
        assert msg.urgent is True

    def test_compose_warning(self):
        self.alert.severity = "warning"
        self.rule.severity = "warning"
        msg = notify.compose(self.alert, self.rule, self.study, "CT-1", "https://dose.org")
        assert "[Dozimetrix] Warning: High DAP" in msg.title
        assert msg.urgent is False


class TestSendEmail:
    def setup_method(self):
        self.cfg = notify.NotifySettings(
            email_to=["physics@example.org"],
            email_from="dozimetrix@example.org",
            smtp_host="smtp.example.com",
            smtp_port=587,
            smtp_user="user",
            smtp_password="pass",
        )
        self.msg = notify.Message(
            title="[Dozimetrix] Test",
            body="Test body",
            link="https://dose.org/study.html?id=10",
            urgent=False,
        )

    def _send(self, monkeypatch, cert, **kw):
        if cert:  # trust the stub's self-signed certificate, nothing else changes
            ctx = ssl.create_default_context(cafile=str(cert[0]))
            monkeypatch.setattr(notify.ssl, "create_default_context", lambda: ctx)
        cfg = notify.NotifySettings(**{**vars(self.cfg), "unreadable": set(), **kw})
        notify.send_email(cfg, self.msg)

    def test_starttls_then_login_then_send(self, smtp_cert, monkeypatch):
        srv = SmtpStub(cert=smtp_cert, credentials=("user", "pass"))
        try:
            self._send(monkeypatch, smtp_cert, smtp_host="127.0.0.1", smtp_port=srv.port)
        finally:
            srv.stop()
        ((sender, rcpt, raw, user, tls),) = srv.messages
        assert (sender, rcpt, user, tls) == ("<dozimetrix@example.org>",
                                             ["<physics@example.org>"], "user", True)
        mail = email.message_from_bytes(raw, policy=email.policy.default)
        assert mail["Subject"] == "[Dozimetrix] Test" and "Test body" in mail.get_content()

    def test_plain_smtp_without_tls_or_login(self, monkeypatch):
        srv = SmtpStub()
        try:
            self._send(monkeypatch, None, smtp_host="127.0.0.1", smtp_port=srv.port,
                       smtp_starttls=False, smtp_user=None, smtp_password=None)
        finally:
            srv.stop()
        assert [(m[3], m[4]) for m in srv.messages] == [(None, False)]

    def test_implicit_tls(self, smtp_cert, monkeypatch):
        srv = SmtpStub(cert=smtp_cert, implicit_tls=True, credentials=("u", "p"))
        try:
            self._send(monkeypatch, smtp_cert, smtp_host="127.0.0.1", smtp_port=srv.port,
                       smtp_ssl=True, smtp_user="u", smtp_password="p")
        finally:
            srv.stop()
        assert [(m[3], m[4]) for m in srv.messages] == [("u", True)]

    def test_an_untrusted_certificate_is_refused(self, smtp_cert):
        srv = SmtpStub(cert=smtp_cert, credentials=("user", "pass"))
        try:
            with pytest.raises(ssl.SSLCertVerificationError):
                notify.send_email(notify.NotifySettings(**{**vars(self.cfg), "unreadable": set(),
                                  "smtp_host": "127.0.0.1", "smtp_port": srv.port}), self.msg)
        finally:
            srv.stop()
        assert srv.messages == []

    def test_wrong_password_raises_and_sends_nothing(self, smtp_cert, monkeypatch):
        srv = SmtpStub(cert=smtp_cert, credentials=("user", "other"))
        try:
            with pytest.raises(smtplib.SMTPAuthenticationError):
                self._send(monkeypatch, smtp_cert, smtp_host="127.0.0.1", smtp_port=srv.port)
        finally:
            srv.stop()
        assert srv.messages == []


@pytest.fixture(scope="module")
def smtp_cert(tmp_path_factory):
    return self_signed(tmp_path_factory.mktemp("smtp"))


class _Ntfy(http.server.BaseHTTPRequestHandler):
    """A real HTTP endpoint: urlopen's own behaviour on errors and redirects is what a
    mocked urlopen cannot show."""

    def log_message(self, *a):
        pass

    def _answer(self, code, location=None):
        self.server.got.append((self.command, self.path, dict(self.headers),
                                self.rfile.read(int(self.headers.get("Content-Length") or 0))))
        self.send_response(code)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        self._answer({"/fail": 500, "/moved": 301}.get(self.path, 200),
                     "/topic" if self.path == "/moved" else None)

    def do_GET(self):
        self._answer(200)


@pytest.fixture
def ntfy_server():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Ntfy)
    srv.got = []
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv, f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()


class TestSendNtfy:
    msg = notify.Message(title="[Dozimetrix] ALERT: Doză țintă", body="Test body ă",
                         link="https://dose.org/study.html?id=10", urgent=True)

    def test_send_ntfy_success(self, ntfy_server):
        srv, base = ntfy_server
        cfg = notify.NotifySettings(ntfy_url=f"{base}/topic", ntfy_token="secret-token")
        notify.send_ntfy(cfg, self.msg)
        ((method, path, headers, body),) = srv.got
        assert (method, path) == ("POST", "/topic")
        assert body.decode("utf-8") == "Test body ă"
        assert headers["Authorization"] == "Bearer secret-token"
        assert headers["Priority"] == "high"
        assert headers["Tags"] == "rotating_light"
        assert headers["Click"] == "https://dose.org/study.html?id=10"
        # non-ASCII titles go out as UTF-8 bytes in a latin-1 header (ntfy reads them back)
        assert headers["Title"].encode("latin-1").decode("utf-8") == self.msg.title

    def test_send_ntfy_failure_raises(self, ntfy_server):
        # real urlopen raises HTTPError on a 5xx; a mock returning status 500 hid that
        _srv, base = ntfy_server
        with pytest.raises(RuntimeError, match="ntfy answered 500"):
            notify.send_ntfy(notify.NotifySettings(ntfy_url=f"{base}/fail"), self.msg)

    def test_send_ntfy_redirect_is_not_success(self, ntfy_server):
        # urllib would follow the 301 with a body-less GET, get 200, and report it sent
        srv, base = ntfy_server
        with pytest.raises(RuntimeError, match="ntfy answered 301"):
            notify.send_ntfy(notify.NotifySettings(ntfy_url=f"{base}/moved"), self.msg)
        assert [m for m, *_ in srv.got] == ["POST"]

    def test_send_ntfy_no_token(self, ntfy_server):
        srv, base = ntfy_server
        notify.send_ntfy(notify.NotifySettings(ntfy_url=f"{base}/topic"), self.msg)
        assert "Authorization" not in srv.got[0][2]


class TestSendTest:
    # through the real SENDERS table: a test that injects its own senders never checks that
    # "email" and "ntfy" are wired to the functions that send them
    def test_send_test_email(self):
        srv = SmtpStub()
        try:
            notify.send_test(notify.NotifySettings(
                email_to=["a@b.c"], email_from="d@e.f", smtp_host="127.0.0.1",
                smtp_port=srv.port, smtp_starttls=False), "email")
        finally:
            srv.stop()
        ((_, rcpt, raw, _, _),) = srv.messages
        assert rcpt == ["<a@b.c>"] and b"Test notification" in raw

    def test_send_test_ntfy(self, ntfy_server):
        srv, base = ntfy_server
        notify.send_test(notify.NotifySettings(ntfy_url=f"{base}/topic"), "ntfy")
        ((method, path, _headers, body),) = srv.got
        assert (method, path) == ("POST", "/topic") and b"test message" in body

    def test_send_test_unknown_channel_raises(self):
        cfg = notify.NotifySettings()
        with pytest.raises(RuntimeError, match="not configured"):
            notify.send_test(cfg, "email")


class TestLoadSettings:
    def test_load_from_toml_only(self):
        from sqlalchemy import create_engine

        from dozimetrix.db.models import Base
        from dozimetrix.db.session import make_sessionmaker

        engine = create_engine("sqlite:///:memory:")
        maker = make_sessionmaker(engine)
        with maker() as s:
            Base.metadata.create_all(engine)

        # notify dict is the [notify] table, not wrapped in "notify" key
        notify_toml = {
            "email_to": ["a@b.c"],
            "smtp_host": "smtp.example.com",
            "ntfy_url": "https://ntfy.sh/topic",
        }
        with maker() as s:
            cfg = notify.load_settings(s, notify_toml, b"x"*32)
            assert cfg.email_to == ["a@b.c"]
            assert cfg.smtp_host == "smtp.example.com"
            assert cfg.ntfy_url == "https://ntfy.sh/topic"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
