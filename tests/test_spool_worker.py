"""The import worker's idle work: its loop survives errors; each idle task is throttled and
never stops the importer."""

import contextlib
import logging

import pytest

from dozimetrix import alerts, digests, maintenance
from dozimetrix.net.spool import Spool, SpoolWorker


@pytest.fixture
def worker(tmp_path):
    @contextlib.contextmanager
    def maker():
        yield _Session()
    return SpoolWorker(Spool(tmp_path / "spool"), maker, b"w" * 32, device_alerts=True)


class _Session:
    commits = 0

    def commit(self):
        _Session.commits += 1


def test_the_loop_survives_a_failing_drain_and_idles_when_empty(worker, monkeypatch, caplog):
    calls = []

    def drain():
        calls.append("drain")
        if len(calls) == 1:
            raise RuntimeError("database gone")
        return 0

    idle = ["device_alerts", "digests", "repair_derived", "prune", "dispatch"]
    for name in idle:
        monkeypatch.setattr(worker, name, lambda n=name: calls.append(n))
    monkeypatch.setattr(worker, "drain", drain)
    waits = []

    def wait(timeout):
        waits.append(timeout)
        if len(waits) == 2:
            worker.stop()
        return worker.stop_event.is_set()
    monkeypatch.setattr(worker.stop_event, "wait", wait)
    with caplog.at_level(logging.ERROR):
        worker.run()
    assert calls == ["drain", "drain", *idle]
    assert waits == [5, worker.interval] and "spool worker error" in caplog.text
    assert worker.stats["worker_failed"] == 1  # counted for the DICOM page, not only logged


def test_device_alerts_are_hourly_and_never_raise(worker, monkeypatch):
    runs = []

    def evaluate(session):
        runs.append(1)
        raise ValueError("bad rule")
    monkeypatch.setattr(alerts, "evaluate_devices", evaluate)
    worker.device_alerts()
    worker.device_alerts()  # within the hour: skipped
    assert runs == [1]
    worker.device_alerts(every=0)
    assert runs == [1, 1] and worker.stats["device_alerts_failed"] == 2


def test_device_alerts_off_for_the_file_importer(worker, monkeypatch):
    monkeypatch.setattr(alerts, "evaluate_devices", lambda s: pytest.fail("ran"))
    monkeypatch.setattr(digests, "load", lambda s: pytest.fail("ran"))
    worker.run_device_alerts = worker.run_digests = False
    worker.device_alerts(every=0)
    worker.digests(every=0)


def test_digests_have_their_own_switch(tmp_path):
    spool = Spool(tmp_path / "spool")
    assert not SpoolWorker(spool, None, b"w" * 32).run_digests
    assert SpoolWorker(spool, None, b"w" * 32, device_alerts=True).run_digests
    w = SpoolWorker(spool, None, b"w" * 32, device_alerts=False, digests=True)
    assert w.run_digests and not w.run_device_alerts


def test_digests_run_only_when_configured(worker, monkeypatch):
    from dozimetrix import notify

    sent = []
    worker.notify = notify.NotifySettings()
    monkeypatch.setattr(digests, "run_due", lambda s, cfg: sent.append(cfg) or ["m"])
    monkeypatch.setattr(digests, "load", lambda s: [])
    worker.digests()
    assert sent == []
    monkeypatch.setattr(digests, "load", lambda s: [{"key": "monthly"}])
    worker.digests(every=0)
    assert sent == [worker.notify]
    monkeypatch.setattr(digests, "load", lambda s: 1 / 0)
    worker.digests(every=0)  # logged, not raised
    assert worker.stats["digests_failed"] == 1


def test_repair_publishes_the_status_and_is_throttled(worker, monkeypatch):
    runs = []
    monkeypatch.setattr(maintenance, "repair_failed_derive",
                        lambda s: runs.append(1) or {"retried": 2})
    monkeypatch.setattr(maintenance, "derive_status", lambda s: {"derive_waiting": 3})
    worker.repair_derived()
    worker.repair_derived()
    assert runs == [1] and worker.stats["derive_waiting"] == 3
    monkeypatch.setattr(maintenance, "repair_failed_derive", lambda s: 1 / 0)
    worker.repair_derived(every=0)  # logged, not raised
    assert worker.stats["derive_repair_failed"] == 1


def test_a_failed_notification_run_is_counted(worker, monkeypatch):
    from dozimetrix import notify

    worker.notify = notify.NotifySettings()
    monkeypatch.setattr(notify, "dispatch", lambda *a, **k: 1 / 0)
    worker._send_notifications()  # logged, not raised
    assert worker.stats["notify_failed"] == 1
