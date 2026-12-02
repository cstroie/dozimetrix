"""DICOM receiver: C-ECHO and C-STORE SCP writing every object to the spool.

The network thread does no database work: it writes the received bytes (preamble + file
meta + dataset, exactly as encoded) to spool/incoming and answers Success. The spool
worker imports them. All storage SOP classes and transfer syntaxes are accepted, because
modalities often send compressed images and only the headers are needed.
"""

from __future__ import annotations

import ipaddress
import logging
import shutil

from pynetdicom import AE, ALL_TRANSFER_SYNTAXES, AllStoragePresentationContexts, evt
from pynetdicom.sop_class import Verification

from .spool import Spool

log = logging.getLogger("dozimetrix.scp")


def _loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def build_ae(aet: str, allowed_aets: list[str] | None = None) -> AE:
    ae = AE(ae_title=aet)
    for cx in AllStoragePresentationContexts:
        ae.add_supported_context(cx.abstract_syntax, ALL_TRANSFER_SYNTAXES)
    ae.add_supported_context(Verification)
    if allowed_aets:
        ae.require_calling_aet = list(allowed_aets)
    # 0 ("unlimited") is legal DICOM but makes some senders (dcmtk) abort on large
    # objects; 128 KiB is the common maximum and keeps throughput high.
    ae.maximum_pdu_size = 131072
    return ae


def _peer(event) -> str:
    try:
        return str(event.assoc.requestor.address)
    except Exception:  # noqa: BLE001 – statistics only
        return "?"


class Receiver:
    def __init__(self, spool: Spool, aet: str, port: int, bind: str = "0.0.0.0",
                 allowed_aets: list[str] | None = None, max_object_mb: float = 2048.0,
                 min_free_mb: float = 1024.0):
        self.spool, self.aet, self.port, self.bind = spool, aet, port, bind
        self.max_bytes = int(max_object_mb * 1024 * 1024)
        self.min_free = int(min_free_mb * 1024 * 1024)
        self.ae = build_ae(aet, allowed_aets)
        self.server = None
        self.received = 0
        self.by_aet: dict[str, dict] = {}  # calling AE -> {"n": count, "last": iso time}

    def set_allowed(self, aets: list[str]) -> None:
        """Change the accepted calling AE titles while running (empty: accept any)."""
        self.ae.require_calling_aet = list(aets)

    def _on_store(self, event) -> int:
        uid = str(event.request.AffectedSOPInstanceUID)
        try:
            caller = event.assoc.requestor.ae_title
            caller = (caller.decode() if isinstance(caller, bytes) else str(caller)).strip()
        except Exception:  # noqa: BLE001 – statistics only
            caller = "?"
        try:
            if self.min_free and shutil.disk_usage(self.spool.incoming).free < self.min_free:
                log.error("spool disk almost full: refusing objects from %s", caller)
                return 0xA700  # Out of resources
            data = event.encoded_dataset()
            if self.max_bytes and len(data) > self.max_bytes:
                log.warning("object from %s refused: %d MB is over the limit", caller,
                            len(data) // 2**20)
                return 0xA700
            self.spool.write(uid, lambda p: p.write_bytes(data))
        except Exception as e:
            log.error("cannot spool an object from %s: %s", caller, type(e).__name__)
            return 0xA700  # Out of resources
        self.received += 1
        import datetime as dt

        if caller not in self.by_aet and len(self.by_aet) >= 200:  # callers pick their own title
            caller = "(others)"
        if caller not in self.by_aet:  # the first object from a sender: worth a log line
            log.info("first object from calling AE %r (%s)", caller, _peer(event))
        s = self.by_aet.setdefault(caller, {"n": 0, "last": None})
        s["n"] += 1
        s["last"] = dt.datetime.now().isoformat(timespec="seconds")
        s["ip"] = _peer(event)
        return 0x0000

    def _on_echo(self, event) -> int:
        return 0x0000

    def start(self) -> None:
        if not self.ae.require_calling_aet and not _loopback(self.bind):
            log.warning("DICOM receiver on %s accepts any calling AE title: list the senders "
                        "on the DICOM page or in [dicom] allowed_aets", self.bind)
        handlers = [(evt.EVT_C_STORE, self._on_store), (evt.EVT_C_ECHO, self._on_echo)]
        self.server = self.ae.start_server((self.bind, self.port), block=False,
                                           evt_handlers=handlers)
        log.info("DICOM receiver %s listening on %s:%s", self.aet, self.bind, self.port)

    def stop(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server = None
