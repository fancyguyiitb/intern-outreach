import pytest

from enricher.verify.classify_reply import classify
from enricher.verify.disposable import is_disposable
from enricher.verify.engine import state_for
from enricher.verify.syntax import check_syntax

# every row of PLAN §8
TABLE = [
    (250, "2.1.5 OK", "valid"),
    (251, "User not local; will forward", "valid"),
    (550, "5.1.1 The email account that you tried to reach does not exist", "invalid"),
    (550, "No such user here", "invalid"),
    (551, "User not local, mailbox unavailable", "invalid"),
    (553, "5.1.3 Bad recipient address syntax", "invalid"),
    (550, "5.1.10 RESOLVER.ADR.RecipientNotFound; Recipient not found", "invalid"),
    (550, "5.7.1 Service unavailable, Client host [1.2.3.4] blocked using Spamhaus", "blocked"),
    (554, "5.7.1 <x>: Relay access denied", "blocked"),
    (550, "5.7.606 Access denied, banned sending IP", "blocked"),
    (550, "Your IP has a poor reputation. Policy rejection", "blocked"),
    (554, "Client host rejected: cannot find your reverse hostname", "blocked"),
    (450, "4.2.0 Greylisted, please try again in 300 seconds", "unknown"),
    (451, "4.7.1 Try again later", "unknown"),
    (421, "4.3.2 Service not available, closing transmission channel", "unknown"),
    (None, "connect failed: timed out", "unknown"),
    (None, "connect failed: [Errno 111] Connection refused", "unknown"),
    (252, "Cannot VRFY user, but will accept message", "unknown"),
    (550, "Something we have never seen", "unknown"),
    (552, "5.2.2 Mailbox full", "unknown"),
]


@pytest.mark.parametrize("code,msg,expected", TABLE)
def test_classify_reply_table(code, msg, expected):
    assert classify(code, msg) == expected


def test_state_rules():
    assert state_for("valid", origin="pattern_guess", mx_ok=True) == "ready"
    assert state_for("invalid", origin="pattern_guess", mx_ok=True) == "invalid"
    for r in ("catch_all", "unknown", "blocked"):
        assert state_for(r, origin="pattern_guess", mx_ok=True) == "parked", r
    # a published address with MX is usable unless the server said it does not exist
    for r in ("unknown", "catch_all", "blocked"):
        assert state_for(r, origin="published", mx_ok=True) == "ready", r
    assert state_for("invalid", origin="published", mx_ok=True) == "invalid"
    assert state_for("unknown", origin="published", mx_ok=False) == "parked"


def test_syntax_and_disposable():
    assert check_syntax("Priya.S@Acme.IN") == (True, "priya.s@acme.in", "")
    assert check_syntax("bad@@acme.in")[0] is False
    assert check_syntax("nodot@localhost")[0] is False
    assert is_disposable("x@mailinator.com") and is_disposable("sub.mailinator.com")
    assert not is_disposable("x@razorpay.com")
