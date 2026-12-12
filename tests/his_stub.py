"""A tiny HippoBridge look-alike for tests: synthetic FHIR answers over real HTTP.

`Stub.patients` maps a national ID to a Patient resource; `Stub.requests` maps a patient id to
a list of ServiceRequest resources (full forms, also served by id). Wrong credentials get 401
on /api/whoami and – like the real gateway – an empty 404 on searches.

`POST /fhir/ServiceRequest/$match` answers with a toy version of the gateway's matcher (the
real rules are HippoBridge's and tested there): a numeric accession naming a request of the
same patient is certain; else a request performed within 2 h of the study (certain within
15 min, else probable); else the one request written in the week before (probable), several
being ambiguous. `Stub.match_answer` (a Bundle) overrides it; `Stub.matches` records the
parameters received; `Stub.no_match = True` plays an older gateway (405).
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

USER, PASSWORD = "dozimetrix", "s3cret"
VITALS = "http://hl7.org/fhir/us/vitals/StructureDefinition/"
NS = "http://stub/fhir/NamingSystem/"


def patient(pid: str, national_id: str, gender="female", birth="2018-01-01", weight=None,
            height=None) -> dict:
    ext = [{"url": "hipocrateUrl", "valueUri": "http://stub/p"}]
    if weight is not None:
        ext.append({"url": VITALS + "body-weight", "valueString": weight})
    if height is not None:
        ext.append({"url": VITALS + "height", "valueString": height})
    return {"resourceType": "Patient", "id": pid, "gender": gender, "birthDate": birth,
            "identifier": [{"use": "official", "system": NS + "patient-cnp",
                            "value": national_id}], "extension": ext}


def request(rid: str, authored: str, *, national_id="", weight=None, height=None,
            region="Chest", ward="PEDIATRICS 1", indication="cough, fever",
            guideline="Chest / child / indicated", gender="F", birth="01.01.2018",
            performed=None) -> dict:
    ext = [{"url": "patientGender", "valueString": gender},
           {"url": "patientBirthDate", "valueString": birth},
           {"url": "patientPregnant", "valueString": "Nu"}]
    if weight is not None:
        ext.append({"url": "patientWeight", "valueString": weight})
    if height is not None:
        ext.append({"url": "patientHeight", "valueString": height})
    notes = [{"text": ward}]
    if indication:
        notes.append({"text": indication, "category": [{"text": "clinical-indication"}]})
    if guideline:
        notes.append({"text": guideline, "category": [{"text": "guideline-decision"}]})
    return {"resourceType": "ServiceRequest", "id": rid, "status": "active", "intent": "order",
            "priority": "routine", "authoredOn": authored, "code": {"text": "RADIOGRAPHY"},
            "bodySite": [{"text": region}], "requester": {"display": "Dr Test"},
            "subject": {"display": "7y", "identifier": {"system": NS + "patient-cnp",
                                                         "value": national_id}},
            "identifier": [{"value": rid}], "note": notes, "extension": ext,
            **({"occurrenceDateTime": performed} if performed else {})}



def _entry(r: dict, grade: str, score: float) -> dict:
    return {"resource": {k: v for k, v in r.items() if k in ("resourceType", "id", "authoredOn",
                                                             "occurrenceDateTime")}
            | {"code": {"coding": [{"code": "radio"}]}},
            "search": {"mode": "match", "score": score, "extension": [
                {"url": "http://hl7.org/fhir/StructureDefinition/match-grade", "valueCode": grade},
                {"url": "http://stub/fhir/StructureDefinition/match-evidence",
                 "valueString": "stub"}]}}


def _outcome(code: str) -> dict:
    return {"resource": {"resourceType": "OperationOutcome", "issue": [{
        "code": "not-found", "details": {"text": code, "coding": [{"code": code}]}}]},
        "search": {"mode": "outcome"}}


def toy_match(stub: Stub, p: dict) -> dict:
    """See the module note."""
    cnp, acc = p.get("cnp", ""), p.get("accession", "")
    when = dt.datetime.fromisoformat(p["datetime"])
    pat = stub.patients.get(cnp)
    if pat is None:
        return {"resourceType": "Bundle", "type": "searchset", "entry": [_outcome("no-patient")]}
    rs = stub.requests.get(pat["id"], [])
    every = [r for v in stub.requests.values() for r in v]
    hit = next((r for r in every if acc and r["id"] == acc), None)
    if hit is not None and (hit["subject"]["identifier"]["value"] or cnp) == cnp:
        entries = [_entry(hit, "certain", 1.0)]
    else:
        def near(r, h):
            t = r.get("occurrenceDateTime")
            return t and abs(dt.datetime.fromisoformat(t) - when) <= dt.timedelta(hours=h)
        done = [r for r in rs if near(r, 2)]
        week = [r for r in rs if not r.get("occurrenceDateTime") and dt.timedelta(hours=-2)
                <= when - dt.datetime.fromisoformat(r["authoredOn"]) <= dt.timedelta(days=7)]
        if len(done) == 1:
            entries = [_entry(done[0], "certain" if near(done[0], 0.25) else "probable", 0.9)]
        elif len(week) == 1 and not done:
            entries = [_entry(week[0], "probable", 0.65)]
        elif done or week:
            entries = [_entry(r, "possible", 0.4) for r in done + week] + [_outcome("ambiguous")]
        else:
            entries = [_outcome("no-request")]
    return {"resourceType": "Bundle", "type": "searchset", "entry": entries}


class Stub:
    def __init__(self):
        self.patients: dict[str, dict] = {}
        self.requests: dict[str, list[dict]] = {}
        self.calls: list[str] = []
        self.background: list[str | None] = []
        self.agents: list[str | None] = []
        self.fail_with: int | None = None
        self.broken_session = False  # login accepted, but whoami 404 and searches empty
        self.logout_heals = False  # POST /api/logout drops the dead session (as the gateway does)
        self.logouts = 0
        self.matches: list[dict] = []  # $match parameters received
        self.match_answer: dict | None = None
        self.no_match = False
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):  # quiet
                pass

            def _send(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/fhir+json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):  # noqa: N802
                if self.path.split("?")[0] == "/api/logout":
                    stub.logouts += 1
                    if stub.logout_heals:
                        stub.broken_session = False
                    return self._send(200, {"status": "success"})
                if self.path.split("?")[0] == "/fhir/ServiceRequest/$match":
                    stub.calls.append("/fhir/ServiceRequest/$match")
                    stub.background.append(dict(urllib.parse.parse_qsl(
                        urllib.parse.urlsplit(self.path).query)).get("background"))
                    stub.agents.append(self.headers.get("User-Agent"))
                    if stub.no_match:
                        return self._send(405, {})
                    if stub.fail_with:
                        return self._send(stub.fail_with, {"error": "busy"})
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    p = {x["name"]: x["valueString"] for x in body.get("parameter") or []}
                    stub.matches.append(p)
                    return self._send(200, stub.match_answer or toy_match(stub, p))
                return self._send(404, {})

            def do_GET(self):  # noqa: N802
                u = urllib.parse.urlsplit(self.path)
                q = dict(urllib.parse.parse_qsl(u.query))
                stub.calls.append(u.path)
                stub.background.append(q.get("background"))
                stub.agents.append(self.headers.get("User-Agent"))
                if stub.fail_with:
                    return self._send(stub.fail_with, {"error": "busy"})
                good = self.headers.get("Authorization") == "Basic " + base64.b64encode(
                    f"{USER}:{PASSWORD}".encode()).decode()
                nf = {"resourceType": "OperationOutcome", "issue": [{"code": "not-found"}]}
                if u.path == "/fhir/Metadata":
                    return self._send(200, {"resourceType": "CapabilityStatement"})
                if u.path == "/api/whoami":
                    if good and stub.broken_session:
                        return self._send(404, {"message": "User identity not found"})
                    return self._send(200 if good else 401, {"user": USER} if good else {})
                if not good or stub.broken_session:
                    return self._send(404, nf)
                if u.path == "/fhir/Patient":
                    p = stub.patients.get(q.get("q", ""))
                    return self._send(200, p) if p else self._send(404, nf)
                if u.path.startswith("/fhir/Patient/"):
                    pid = u.path.rsplit("/", 1)[1]
                    p = next((p for p in stub.patients.values() if p["id"] == pid), None)
                    return self._send(200, p) if p else self._send(404, nf)
                if u.path.startswith("/fhir/ServiceRequest/"):
                    rid = u.path.rsplit("/", 1)[1]
                    r = next((r for rs in stub.requests.values() for r in rs if r["id"] == rid),
                             None)
                    return self._send(200, r) if r else self._send(404, nf)
                return self._send(404, nf)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
