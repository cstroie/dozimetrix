"""User input that reaches command lines, logs and LIKE patterns."""

import pytest

from dozimetrix import users
from dozimetrix.db.models import AuditLog
from dozimetrix.legacy.openrem.dump import Source


@pytest.mark.parametrize("name", ["ann", "a.b", "x_y", "ann@example.org", "dr-ion", "A1"])
def test_ordinary_user_names_are_kept(session, name):
    assert users.valid_username(session, f" {name} ") == name


@pytest.mark.parametrize("name", ["", "a b", "-x", "--url=sqlite://", "a\nb", "a\x00b",
                                  "a\tb", "ă", "a/b", "x" * 65])
def test_names_that_could_forge_logs_or_flags_are_refused(session, name):
    with pytest.raises(users.UserError):
        users.valid_username(session, name)


def test_audit_action_filter_takes_wildcards_literally(session):
    session.add_all([AuditLog(username="a", action="user_x", target="t"),
                     AuditLog(username="a", action="userAx", target="t")])
    session.flush()
    got = users.audit(session, action="user_")
    assert {r["action"] for r in got["rows"]} == {"user_x"}


def test_ssh_host_cannot_be_an_option():
    cmd = Source(db="openrem", ssh="-oProxyCommand=touch /tmp/x").command()
    assert cmd[:4] == ["ssh", "-o", "BatchMode=yes", "--"]
