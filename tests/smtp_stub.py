"""A tiny real SMTP server for tests: EHLO, STARTTLS, implicit TLS, AUTH PLAIN/LOGIN, DATA.

``SmtpStub.messages`` holds (mail_from, rcpt_to, raw bytes, authenticated user) per message,
so a test sees what smtplib actually put on the wire, not what a MagicMock accepted.
"""

from __future__ import annotations

import base64
import socketserver
import ssl
import subprocess
import threading
from pathlib import Path


def self_signed(directory: Path) -> tuple[Path, Path]:
    cert, key = directory / "cert.pem", directory / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    return cert, key


class _Handler(socketserver.StreamRequestHandler):
    def setup(self):
        srv = self.server
        if srv.implicit_tls:
            self.request = srv.tls.wrap_socket(self.request, server_side=True)
        super().setup()

    def say(self, line: str) -> None:
        self.wfile.write(line.encode() + b"\r\n")
        self.wfile.flush()

    def line(self) -> str:
        return self.rfile.readline().decode().rstrip("\r\n")

    def handle(self):
        srv, tls_on = self.server, self.server.implicit_tls
        user, mail_from, rcpt = None, None, []
        self.say("220 stub ESMTP")
        while True:
            cmd = self.line()
            if not cmd:
                return
            verb = cmd.split(" ", 1)[0].upper()
            if verb in ("EHLO", "HELO"):
                ext = ["AUTH PLAIN LOGIN"] if (tls_on or not srv.auth_needs_tls) else []
                if srv.tls and not tls_on:
                    ext.append("STARTTLS")
                for e in ["stub", *ext][:-1]:
                    self.say(f"250-{e}")
                self.say(f"250 {(['stub', *ext])[-1]}")
            elif verb == "STARTTLS":
                self.say("220 go ahead")
                self.request = srv.tls.wrap_socket(self.request, server_side=True)
                self.rfile = self.request.makefile("rb")
                self.wfile = self.request.makefile("wb")
                tls_on = True
            elif verb == "AUTH":
                parts = cmd.split()
                if parts[1].upper() == "PLAIN":
                    blob = parts[2] if len(parts) > 2 else (self.say("334 ") or self.line())
                    _, u, p = base64.b64decode(blob).decode().split("\0")
                else:  # LOGIN
                    self.say("334 VXNlcm5hbWU6")
                    u = base64.b64decode(self.line()).decode()
                    self.say("334 UGFzc3dvcmQ6")
                    p = base64.b64decode(self.line()).decode()
                if (u, p) == srv.credentials:
                    user = u
                    self.say("235 ok")
                else:
                    self.say("535 bad credentials")
            elif verb == "MAIL":
                if srv.credentials and not user:
                    self.say("530 authentication required")
                    continue
                mail_from, rcpt = cmd.split(":", 1)[1].strip(), []
                self.say("250 ok")
            elif verb == "RCPT":
                rcpt.append(cmd.split(":", 1)[1].strip())
                self.say("250 ok")
            elif verb == "DATA":
                self.say("354 end with .")
                data = []
                while (raw := self.rfile.readline()) not in (b".\r\n", b""):
                    data.append(raw[1:] if raw.startswith(b"..") else raw)
                srv.messages.append((mail_from, rcpt, b"".join(data), user, tls_on))
                self.say("250 queued")
            elif verb == "QUIT":
                self.say("221 bye")
                return
            else:
                self.say("250 ok")  # RSET, NOOP


class SmtpStub(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, *, cert=None, implicit_tls=False, credentials=None, auth_needs_tls=True):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.tls = None
        if cert:
            self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self.tls.load_cert_chain(*cert)
        self.implicit_tls, self.credentials = implicit_tls, credentials
        self.auth_needs_tls = auth_needs_tls
        self.messages: list = []
        self.port = self.server_address[1]
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def stop(self):
        self.shutdown()
        self.server_close()


__all__ = ["SmtpStub", "self_signed"]
