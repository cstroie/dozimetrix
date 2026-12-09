"""The daemons survive what goes wrong: a failed qr run, a config mid-edit, a dead process."""

import argparse
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from dozimetrix import cli

ROOT = Path(__file__).resolve().parent.parent


def test_qr_loop_survives_failed_runs_and_a_broken_config(monkeypatch):
    """A run that raises is logged and marked; an unreadable config keeps the last pace."""
    runs, marks = [], []

    class Stop(BaseException):
        pass

    def cmd_qr(args):
        runs.append(1)
        if len(runs) == 3:
            raise Stop
        raise RuntimeError("PACS down") if len(runs) == 1 else OSError("disk")

    def bad_settings():
        raise ValueError("config half-edited")

    monkeypatch.setattr(cli, "_cmd_qr", cmd_qr)
    monkeypatch.setattr(cli, "_mark_failed", marks.append)
    monkeypatch.setattr(cli, "load_settings", bad_settings)
    monkeypatch.setattr("threading.Event.wait", lambda self, t=None: False)
    with pytest.raises(Stop):
        cli._qr_loop(argparse.Namespace(interval=None))
    assert len(runs) == 3 and len(marks) == 2
    assert "PACS down" in marks[0] and "disk" in marks[1]


def test_mark_failed_never_raises_even_without_a_database(monkeypatch):
    def no_settings():
        raise ValueError("no config")

    monkeypatch.setattr(cli, "load_settings", no_settings)
    cli._mark_failed("failed: x")  # must simply return


def test_mark_failed_shows_on_the_status_page(session):
    from dozimetrix.net import nodes

    nodes.write_status(session, nodes.QR_KEY, {"message": "failed: PACS down",
                                               "error": "failed: PACS down"})
    st = nodes.read_status(session, nodes.QR_KEY, stale_after=60)
    assert st["error"] and st["running"]


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_ctl_ensure_restarts_only_the_dead_daemons(tmp_path):
    """The cron watchdog: a daemon whose process is gone is started again (stale pidfile
    replaced), one that is running is left alone."""
    (tmp_path / "deploy").mkdir()
    shutil.copy(ROOT / "deploy/dozimetrix-ctl", tmp_path / "deploy/dozimetrix-ctl")
    stub = tmp_path / ".venv/bin/dozimetrix"
    stub.parent.mkdir(parents=True)
    # a fake daemon: records its pid in the --pidfile it is given, then sleeps
    stub.write_text('#!/bin/sh\nwhile [ "$1" != "--pidfile" ]; do shift; done\n'
                    'echo $$ > "$2"\nexec sleep 30\n')
    stub.chmod(0o755)
    run = tmp_path / "var/run"
    run.mkdir(parents=True)
    (run / "his.pid").write_text("999999")  # a dead process: stale pidfile
    env = {**os.environ, "RUNDIR": str(run), "LOGDIR": str(tmp_path / "var/log")}
    ctl = [str(tmp_path / "deploy/dozimetrix-ctl"), "ensure", "all"]

    def pids():
        return {p.stem: p.read_text().strip() for p in run.glob("*.pid")}

    try:
        subprocess.run(ctl, env=env, check=True, capture_output=True, timeout=30)
        for _ in range(50):
            time.sleep(0.1)
            if len(pids()) == 4 and pids()["his"] != "999999":
                break
        first = pids()
        assert set(first) == {"web", "receive", "his", "qr"} and first["his"] != "999999"
        out = subprocess.run(ctl, env=env, check=True, capture_output=True, text=True,
                             timeout=30).stdout
        assert "starting" not in out and pids() == first  # all alive: nothing restarted
        os.kill(int(first["qr"]), 9)  # one dies...
        time.sleep(0.3)
        out = subprocess.run(ctl, env=env, check=True, capture_output=True, text=True,
                             timeout=30).stdout
        assert "qr was not running" in out and "web was not running" not in out
    finally:
        for pid in pids().values():
            try:
                os.kill(int(pid), 9)
            except (OSError, ValueError):
                pass
