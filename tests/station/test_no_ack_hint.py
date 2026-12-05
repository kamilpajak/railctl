"""The no-acknowledgement hint claims only what the run established.

Two earlier versions of this text each named a cause nobody had measured, and
docs/probe-results.md caught both: "sound decoders can also fail on a 750 mA
programming output" on a failure that was this tool's own timing, and "the
session-gap retry already ran" on a `61 13` no retry had been run for (the
sentence was unconditional, so it outlived the fix to the retry itself).

What is pinned here: the hint lists candidates as candidates, the retry is
claimed only by the code that performed it, and the number of sessions behind
an error is in `details.attempts`.
"""

from __future__ import annotations

import pytest

from railctl.errors import DecoderNoAckError
from railctl.station.capabilities import Capabilities
from railctl.station.programming import RETRY_BOUND_NOTE, SESSION_RETRY_NOTE, no_ack_hint
from railctl.xbus.codec import encode
from railctl.xbus.commands import (
    cmd_station_status,
    cmd_track_power_on,
    cmd_z21_cv_read,
    cmd_z21_cv_write,
)
from railctl.xbus.replies import CvValue, NoAck

STATUS_REQUEST = cmd_station_status()
STATUS_POWER_ON = encode(0x62, 0x22, 0x00)
ACK = encode(0x01, 0x04)


def _bench(bench_factory):
    return bench_factory(
        capabilities=Capabilities.unknown("bench").with_learned(z21_cv_opcodes=True)
    )


def _script_read_session(bench, cv: int) -> None:
    bench.expect(STATUS_REQUEST, reply=STATUS_POWER_ON)
    bench.expect(cmd_z21_cv_read(cv), reply=ACK)
    bench.expect(cmd_track_power_on(), reply=ACK)
    bench.expect(STATUS_REQUEST, reply=STATUS_POWER_ON)


# -- the text ---------------------------------------------------------------------


@pytest.mark.parametrize("answered", [True, False])
@pytest.mark.parametrize("operation", ["read", "write"])
def test_no_variant_blames_the_programming_current_or_claims_a_retry(answered, operation):
    hint = no_ack_hint(answered_in_session=answered, operation=operation).lower()
    assert "750 ma" not in hint
    assert "retry already ran" not in hint
    assert "already ran" not in hint
    assert "use pom" not in hint
    assert "not established" in hint
    assert "again is safe" in hint


def test_with_nothing_answered_the_candidates_are_listed_not_ranked():
    hint = no_ack_hint(answered_in_session=False, operation="read")
    assert "session opened too soon" in hint
    assert "acknowledges only some of the time" in hint
    assert "wheels not making contact" in hint


def test_an_answer_in_the_same_session_rules_out_contact_and_nothing_more():
    hint = no_ack_hint(answered_in_session=True, operation="read")
    assert "another CV answered inside this same service session" in hint
    assert "wheels not making contact" not in hint
    # It used to conclude the CV "never acknowledges"; a decoder that answers
    # half the time produces exactly this picture too.
    assert "acknowledge only some of the time" in hint


def test_the_write_hint_does_not_let_the_caller_assume_the_cv_is_unchanged():
    hint = no_ack_hint(answered_in_session=False, operation="write")
    assert "writes the same value" in hint
    assert "do not assume the CV is unchanged" in hint
    assert "do not assume" not in no_ack_hint(answered_in_session=False, operation="read")


@pytest.mark.parametrize("answered", [True, False])
@pytest.mark.parametrize("operation", ["read", "write"])
@pytest.mark.parametrize("gap_waited", [True, False])
def test_every_variant_puts_a_bound_on_trying_again(answered, operation, gap_waited):
    """`decoder_no_ack` exits 7, "try again" - and CV100 on the reference
    decoder never acknowledges, in any session (docs/probe-results.md). One
    failed attempt cannot tell that CV from a flaky read, so the advice itself
    has to say where it stops."""
    hint = no_ack_hint(answered_in_session=answered, operation=operation, gap_waited=gap_waited)
    assert hint.endswith(RETRY_BOUND_NOTE)
    assert "not without end" in RETRY_BOUND_NOTE
    assert "unknown, not absent" in RETRY_BOUND_NOTE


def test_a_read_lists_the_cv_that_never_acknowledges_as_a_candidate():
    hint = no_ack_hint(answered_in_session=False, operation="read")
    assert "never acknowledges a read" in hint
    assert "never acknowledges a read" not in no_ack_hint(
        answered_in_session=False, operation="write"
    )


@pytest.mark.parametrize("operation", ["read", "write"])
def test_once_the_gap_was_waited_out_it_is_no_longer_a_candidate(operation):
    waited = no_ack_hint(answered_in_session=False, operation=operation, gap_waited=True)
    assert "session opened too soon" not in waited
    # The other candidates are untouched by a wait.
    assert "acknowledges only some of the time" in waited
    assert "wheels not making contact" in waited


# -- the retry is claimed by the code that ran it -------------------------------------


def test_a_single_session_failure_claims_no_retry(bench_factory, monkeypatch):
    """Known history, so no retry runs - and the hint must not say one did."""
    bench = _bench(bench_factory)
    programmer = bench.station.programmer
    programmer._session_history_unknown = False
    _script_read_session(bench, 8)
    monkeypatch.setattr(programmer, "await_result", lambda matcher, **kw: NoAck())
    with pytest.raises(DecoderNoAckError) as caught:
        programmer.service_read(8)
    assert SESSION_RETRY_NOTE not in caught.value.hint
    assert "attempts" not in caught.value.details
    assert "service.session_retried" not in bench.event_names()
    # The READ path asks for the READ hint. Wired to the write variant it told
    # the operator of a failed read "do not assume the CV is unchanged", and
    # only the pure function was ever tested for which text is which.
    assert "do not assume" not in caught.value.hint
    assert "is the way to tell them apart" in caught.value.hint
    # No gap was waited out here, so it is still a candidate.
    assert "session opened too soon" in caught.value.hint


def test_a_read_that_failed_twice_says_it_was_retried_and_counts_two_sessions(
    bench_factory, monkeypatch
):
    """A fresh instance: the first-session retry runs, fails again, and only
    then may the error say so - in the hint, in `details.attempts`, and as the
    `service.session_retried` event the envelope carries."""
    bench = _bench(bench_factory)
    programmer = bench.station.programmer
    assert programmer._session_history_unknown is True
    _script_read_session(bench, 8)
    _script_read_session(bench, 8)
    monkeypatch.setattr(programmer, "await_result", lambda matcher, **kw: NoAck())
    with pytest.raises(DecoderNoAckError) as caught:
        programmer.service_read(8)
    assert caught.value.hint.endswith(SESSION_RETRY_NOTE)
    assert caught.value.details["attempts"] == 2
    assert bench.event_names().count("service.session_retried") == 1
    # The second attempt ran after the whole gap, and the hint says so in its
    # last sentence - so it must not also list that gap as a possible cause.
    assert "session opened too soon" not in caught.value.hint
    assert "is the way to tell them apart" in caught.value.hint
    assert "do not assume" not in caught.value.hint
    # The second failure is the outcome, not a side effect of handling the first.
    assert caught.value.__context__ is None
    assert bench.transport.script_pending == []


def test_a_retry_that_succeeds_leaves_no_trace_on_the_result_but_the_event(
    bench_factory, monkeypatch
):
    bench = _bench(bench_factory)
    programmer = bench.station.programmer
    _script_read_session(bench, 8)
    _script_read_session(bench, 8)
    answers = iter([NoAck(), CvValue(raw_cv=8, value=145, ident=0x14, z21_form=True)])
    monkeypatch.setattr(programmer, "await_result", lambda matcher, **kw: next(answers))
    assert programmer.service_read(8).value == 145
    assert bench.event_names().count("service.session_retried") == 1


def test_a_write_that_failed_twice_carries_the_same_note(bench_factory, monkeypatch):
    bench = _bench(bench_factory)
    programmer = bench.station.programmer

    def exit_like_the_real_one(**_):
        programmer._last_session_end = bench.clock.monotonic()
        programmer._session_history_unknown = False

    monkeypatch.setattr(programmer, "exit_service_mode", exit_like_the_real_one)
    monkeypatch.setattr(programmer, "await_result", lambda *a, **k: NoAck())
    for _ in range(2):
        bench.expect(STATUS_REQUEST, reply=STATUS_POWER_ON)
        bench.expect(cmd_z21_cv_write(3, 20), reply=ACK)
    with pytest.raises(DecoderNoAckError) as caught:
        programmer.service_write(3, 20, verify=True)
    assert caught.value.details["attempts"] == 2
    assert caught.value.hint.endswith(SESSION_RETRY_NOTE)
    assert "do not assume the CV is unchanged" in caught.value.hint
    assert "session opened too soon" not in caught.value.hint
