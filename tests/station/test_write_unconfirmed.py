"""A verification read-back that fails AFTER its write went out says so.

`cv write` on the programming track is two sessions: the write, which this
station answers with its own result echo, and an independent read-back that
decides `verified`. When the read-back was not acknowledged, the error that
reached the operator was the read's own - "running the same command again is
safe and is the way to tell them apart", exit 7 - with nothing anywhere saying
a write telegram had already been sent and echoed. On a decoder that
acknowledges about half its reads that is a common ending for every verified
write.

What is pinned here: the error keeps its code, its source and its retryable
answer, and gains `details.write` (`state: "written"`, `verified: null` - the
vocabulary a failed page restore already publishes) and a hint that opens on
the write. `null`, never `false`: nothing measured a mismatch.
"""

from __future__ import annotations

import pytest

from railctl.cli._errors import report_for
from railctl.errors import (
    NO_ACK_SOURCE_KEY,
    NO_ACK_SOURCE_STATION,
    DecoderNoAckError,
    DecoderNotRespondingError,
)
from railctl.exit_codes import RETRYABLE_EXIT_CODE
from railctl.station import ProgMode
from railctl.station.capabilities import Capabilities
from railctl.station.programming import RETRY_BOUND_NOTE, no_ack_hint
from railctl.xbus.codec import encode
from railctl.xbus.commands import (
    cmd_pom_write_byte,
    cmd_station_status,
    cmd_z21_cv_read,
    cmd_z21_cv_write,
)
from railctl.xbus.replies import CvValue, NoAck

STATUS_REQUEST = cmd_station_status()
STATUS_POWER_ON = encode(0x62, 0x22, 0x00)
ACK = encode(0x01, 0x04)

WRITTEN = {"cv": 3, "value": 20, "state": "written", "verified": None}


def _bench(bench_factory):
    return bench_factory(
        capabilities=Capabilities.unknown("bench").with_learned(z21_cv_opcodes=True)
    )


def _exit_like_the_real_one(bench):
    programmer = bench.station.programmer

    def leave(**_):
        programmer._last_session_end = bench.clock.monotonic()
        programmer._session_history_unknown = False

    return leave


def _read_no_ack(cv: int) -> DecoderNoAckError:
    return DecoderNoAckError(
        f"CV{cv}: no acknowledgement from the decoder (61 13)",
        hint=no_ack_hint(answered_in_session=False, operation="read"),
        cv=cv,
        source=NO_ACK_SOURCE_STATION,
    )


# -- service mode, on the wire ---------------------------------------------------


def test_a_read_back_that_was_not_acknowledged_says_the_write_went_out(bench_factory, monkeypatch):
    """The whole exchange: the write telegram, its echo, then the read-back's
    own telegram answered `61 13`."""
    bench = _bench(bench_factory)
    programmer = bench.station.programmer
    monkeypatch.setattr(programmer, "exit_service_mode", _exit_like_the_real_one(bench))
    answers = iter([CvValue(raw_cv=3, value=20, ident=0x14, z21_form=True), NoAck()])
    monkeypatch.setattr(programmer, "await_result", lambda *a, **k: next(answers))
    bench.expect(STATUS_REQUEST, reply=STATUS_POWER_ON)
    bench.expect(cmd_z21_cv_write(3, 20), reply=ACK)
    bench.expect(STATUS_REQUEST, reply=STATUS_POWER_ON)
    bench.expect(cmd_z21_cv_read(3), reply=ACK)

    with pytest.raises(DecoderNoAckError) as caught:
        programmer.service_write(3, 20, verify=True)

    error = caught.value
    assert bench.transport.script_pending == []
    assert error.details["write"] == WRITTEN
    # Still the station's own 61 13, still about CV3.
    assert error.details[NO_ACK_SOURCE_KEY] == NO_ACK_SOURCE_STATION
    assert error.cv == 3
    assert error.hint.startswith("CV3 = 20 was sent and the station echoed the value")
    assert "do not assume it is unchanged" in error.hint
    assert "writes the same value and reads it back" in error.hint
    assert error.hint.endswith(RETRY_BOUND_NOTE)
    # The read's own advice described a read and nothing else.
    assert "is the way to tell them apart" not in error.hint


def test_it_stays_retryable_because_a_rerun_writes_the_same_value(bench_factory, monkeypatch):
    bench = _bench(bench_factory)
    programmer = bench.station.programmer
    monkeypatch.setattr(programmer, "exit_service_mode", lambda **_: None)
    monkeypatch.setattr(
        programmer,
        "await_result",
        lambda *a, **k: CvValue(raw_cv=3, value=20, ident=0x14, z21_form=True),
    )

    def read_back(cv, *, address=None, mode=ProgMode.AUTO, page=None):
        raise _read_no_ack(cv)

    monkeypatch.setattr(programmer, "cv_read", read_back)
    bench.expect(STATUS_REQUEST, reply=STATUS_POWER_ON)
    bench.expect(cmd_z21_cv_write(3, 20), reply=ACK)
    with pytest.raises(DecoderNoAckError) as caught:
        programmer.service_write(3, 20, verify=True)
    report = report_for(caught.value, command="cv write")
    assert report.code == "decoder_no_ack"
    assert report.retryable is True
    assert report.exit_code == RETRYABLE_EXIT_CODE
    assert report.details["write"] == WRITTEN
    assert "was sent" in report.hint


def test_any_other_read_back_failure_records_the_write_and_keeps_its_own_hint(
    bench_factory, monkeypatch
):
    """Total silence on the read-back leaves a sent write behind just the same,
    so the record is there; its hint is its own and is not rewritten."""
    bench = _bench(bench_factory)
    programmer = bench.station.programmer
    monkeypatch.setattr(programmer, "exit_service_mode", lambda **_: None)
    monkeypatch.setattr(
        programmer,
        "await_result",
        lambda *a, **k: CvValue(raw_cv=3, value=20, ident=0x14, z21_form=True),
    )

    def read_back(cv, *, address=None, mode=ProgMode.AUTO, page=None):
        raise DecoderNotRespondingError("nothing came back", hint="its own hint", cv=cv)

    monkeypatch.setattr(programmer, "cv_read", read_back)
    bench.expect(STATUS_REQUEST, reply=STATUS_POWER_ON)
    bench.expect(cmd_z21_cv_write(3, 20), reply=ACK)
    with pytest.raises(DecoderNotRespondingError) as caught:
        programmer.service_write(3, 20, verify=True)
    assert caught.value.details["write"] == WRITTEN
    assert caught.value.hint == "its own hint"


def test_a_write_that_itself_was_not_acknowledged_records_no_such_thing(bench_factory, monkeypatch):
    """The other failure, kept apart: here nothing says the write landed, and
    `details.write` must not appear and say it did."""
    bench = _bench(bench_factory)
    programmer = bench.station.programmer
    programmer._session_history_unknown = False
    monkeypatch.setattr(programmer, "exit_service_mode", lambda **_: None)
    monkeypatch.setattr(programmer, "await_result", lambda *a, **k: NoAck())
    bench.expect(STATUS_REQUEST, reply=STATUS_POWER_ON)
    bench.expect(cmd_z21_cv_write(3, 20), reply=ACK)
    with pytest.raises(DecoderNoAckError) as caught:
        programmer.service_write(3, 20, verify=True)
    assert "write" not in caught.value.details
    assert "whether THIS attempt reached the decoder is not known" in caught.value.hint


# -- the main track ----------------------------------------------------------------


def test_a_pom_read_back_that_was_not_acknowledged_says_sent_and_claims_no_echo(bench, monkeypatch):
    programmer = bench.station.programmer
    bench.station.learn(pom_read=True)
    bench.expect(cmd_pom_write_byte(3, 5, 10, threshold=bench.station.threshold), reply=ACK)

    def read_back(cv, *, address, mode, page=None, page_selected=False):
        raise DecoderNoAckError("no ack over POM", cv=cv, source=NO_ACK_SOURCE_STATION)

    monkeypatch.setattr(programmer, "cv_read", read_back)
    with pytest.raises(DecoderNoAckError) as caught:
        programmer.pom_write(5, 10, address=3, verify=True)
    assert caught.value.details["write"] == {
        "cv": 5,
        "value": 10,
        "state": "written",
        "verified": None,
    }
    assert caught.value.hint.startswith("CV5 = 10 was sent, but the read-back")
    # POM has no result echo; the hint must not invent one.
    assert "echoed" not in caught.value.hint


# -- beside a page restore that fails too ---------------------------------------------


def test_a_failed_page_restore_does_not_call_that_write_failed(bench_factory, monkeypatch):
    """Indexed write: the write went out, the read-back was not acknowledged,
    and then putting CV31/CV32 back failed as well. The restore error replaces
    the first one, and what it says about the write must be what the first one
    knew - sent, unconfirmed - not `failed`."""
    bench = _bench(bench_factory)
    programmer = bench.station.programmer
    monkeypatch.setattr(programmer, "exit_service_mode", lambda **_: None)
    monkeypatch.setattr(
        programmer,
        "await_result",
        lambda *a, **k: CvValue(raw_cv=300, value=5, ident=0x14, z21_form=True),
    )
    found = {31: 0, 32: 0}

    class _Read:
        def __init__(self, value: int) -> None:
            self.value = value

    def cv_read(cv, *, address=None, mode=ProgMode.AUTO, page=None):
        if cv in found:
            return _Read(found[cv])
        raise _read_no_ack(cv)

    def select_page(*_a, **_k):
        raise DecoderNoAckError("CV31 write: no ack", cv=31, source=NO_ACK_SOURCE_STATION)

    monkeypatch.setattr(programmer, "cv_read", cv_read)
    monkeypatch.setattr(programmer, "_select_for_write", lambda *a, **k: None)
    monkeypatch.setattr(programmer, "select_page", select_page)
    bench.expect(STATUS_REQUEST, reply=STATUS_POWER_ON)
    bench.expect(cmd_z21_cv_write(300, 5), reply=ACK)
    with pytest.raises(DecoderNoAckError) as caught:
        programmer._write_restoring_page(300, 5, page=(1, 0), verify=True)
    assert caught.value.details["page_phase"] == "restore"
    assert caught.value.details["write"] == {
        "cv": 300,
        "value": 5,
        "state": "written",
        "verified": None,
        "error": "decoder_no_ack",
    }
