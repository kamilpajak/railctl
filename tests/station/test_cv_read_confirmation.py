"""Service-mode read confirmation: a second read of the same CV, in the same
session, separated from the first by a read of another CV.

Every test scripts the WHOLE session - the power-before status, each read
telegram in the order it must go out, and the one exit - so the proof of what
was sent is the script being consumed exactly: `FakeTransport` raises on any
telegram nobody scripted. `await_result` is stubbed with a queue of answers,
because this file is about which reads are made and how their values are
compared, not about polling, which tests/station/test_cv_service_mode.py owns.
"""

from __future__ import annotations

import pytest

from railctl.errors import (
    REASON_BATCH_ENDED,
    REASON_READS_DISAGREED,
    REASON_SECOND_READ_FAILED,
    REASON_SPACER_UNANSWERED,
    CvReadUnconfirmedError,
    DecoderNoAckError,
    ShortCircuitError,
)
from railctl.station.capabilities import Capabilities
from railctl.station.programming import CONFIRM_SPACER_CVS
from railctl.station.types import ProgMode
from railctl.xbus.codec import encode
from railctl.xbus.commands import cmd_station_status, cmd_track_power_on, cmd_z21_cv_read
from railctl.xbus.replies import CvValue, NoAck, ShortCircuit

STATUS_REQUEST = cmd_station_status()
STATUS_POWER_ON = encode(0x62, 0x22, 0x00)
ACK = encode(0x01, 0x04)


def _bench(bench_factory, *, confirmation: bool):
    bench = bench_factory(
        capabilities=Capabilities.unknown("bench").with_learned(z21_cv_opcodes=True)
    )
    # Known history: a first-session 61 13 would otherwise be retried once,
    # and these tests pin what ONE session sends.
    bench.station.programmer._session_history_unknown = False
    bench.station.programmer.read_confirmation = confirmation
    return bench


def _script_session(bench, cvs: list[int]) -> None:
    """One session: the power-before status, one read telegram per entry of
    `cvs` in order, and exactly one exit."""
    bench.expect(STATUS_REQUEST, reply=STATUS_POWER_ON)
    for cv in cvs:
        bench.expect(cmd_z21_cv_read(cv), reply=ACK)
    bench.expect(cmd_track_power_on(), reply=ACK)
    bench.expect(STATUS_REQUEST, reply=STATUS_POWER_ON)


def _answer(bench, monkeypatch, answers: list[object]) -> None:
    """`await_result` returns these in order: an int is a value for whichever
    CV the matcher asks about, anything else is returned as the reply."""
    queue = list(answers)

    def fake_await_result(matcher, **kwargs):
        answer = queue.pop(0)
        if isinstance(answer, int):
            return CvValue(raw_cv=matcher.cv, value=answer, ident=0x14, z21_form=True)
        return answer

    monkeypatch.setattr(bench.station.programmer, "await_result", fake_await_result)


def test_the_spacer_is_cv8_and_cv7_stands_in_when_cv8_is_the_one_confirmed():
    assert CONFIRM_SPACER_CVS == (8, 7)


def test_confirmation_is_off_by_default(bench_factory):
    """No wrong value has been measured on the reference bench, and a
    confirmation doubles the cost of every read: it is asked for, not assumed."""
    bench = bench_factory()
    assert bench.station.programmer.read_confirmation is False


def test_an_unconfirmed_read_sends_one_telegram_and_reports_confirmed_none(
    bench_factory, monkeypatch
):
    bench = _bench(bench_factory, confirmation=False)
    _script_session(bench, [29])
    _answer(bench, monkeypatch, [14])

    result = bench.station.programmer.service_read(29)

    assert result.value == 14
    assert result.confirmed is None
    assert bench.transport.script_pending == []


def test_a_confirmed_single_read_is_read_spacer_read_in_one_session(bench_factory, monkeypatch):
    """CV29, then CV8, then CV29 again - and one exit. Reading CV29 twice in
    a row would let a quietly failed second request be answered with the
    first read's stored result, which carries CV29's number and value and
    would "agree" without the decoder being asked again."""
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [29, 8, 29])
    _answer(bench, monkeypatch, [14, 145, 14])

    result = bench.station.programmer.service_read(29)

    assert result.value == 14
    assert result.confirmed is True
    assert bench.transport.script_pending == []


def test_a_confirmed_read_reports_the_time_of_both_of_its_reads(bench_factory, monkeypatch):
    """`elapsed` on a confirmed result is the two reads of THAT CV. Reporting
    the first read alone would publish half the cost of what was measured;
    the spacer's time belongs to another CV and is not added."""
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [29, 8, 29])
    took = [1.5, 9.0, 2.25]
    values = [14, 145, 14]

    def slow_await_result(matcher, **kwargs):
        bench.clock.sleep(took.pop(0))
        return CvValue(raw_cv=matcher.cv, value=values.pop(0), ident=0x14, z21_form=True)

    monkeypatch.setattr(bench.station.programmer, "await_result", slow_await_result)

    result = bench.station.programmer.service_read(29)

    assert result.confirmed is True
    assert result.elapsed == pytest.approx(1.5 + 2.25, abs=0.2)


def test_confirming_cv8_itself_uses_cv7_as_the_spacer(bench_factory, monkeypatch):
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [8, 7, 8])
    _answer(bench, monkeypatch, [145, 5, 145])

    assert bench.station.programmer.service_read(8).confirmed is True
    assert bench.transport.script_pending == []


def test_confirm_true_overrides_the_switch_for_one_call(bench_factory, monkeypatch):
    bench = _bench(bench_factory, confirmation=False)
    _script_session(bench, [29, 8, 29])
    _answer(bench, monkeypatch, [14, 145, 14])

    assert bench.station.programmer.service_read(29, confirm=True).confirmed is True


def test_cv_read_hands_confirm_to_the_service_read(bench_factory, monkeypatch):
    """`service_write` escalates a disagreeing read-back through
    `cv_read(confirm=True)` and then treats what comes back as two agreeing
    reads. If `cv_read` dropped the keyword, that would be ONE read called
    confirmed - so the three telegrams are pinned here, through `cv_read`."""
    bench = _bench(bench_factory, confirmation=False)
    _script_session(bench, [29, 8, 29])
    _answer(bench, monkeypatch, [14, 145, 14])

    result = bench.station.programmer.cv_read(29, mode=ProgMode.SERVICE, confirm=True)

    assert result.confirmed is True
    assert bench.transport.script_pending == []


def test_two_reads_that_disagree_report_no_value(bench_factory, monkeypatch):
    """The case this exists for: 0 once, 14 the next time. Neither is
    reported, both are kept in the error, and the session still closes."""
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [29, 8, 29])
    _answer(bench, monkeypatch, [0, 145, 14])

    with pytest.raises(CvReadUnconfirmedError) as caught:
        bench.station.programmer.service_read(29)

    assert caught.value.cv == 29
    assert caught.value.details == {"reads": [0, 14], "reason": REASON_READS_DISAGREED}
    assert bench.transport.script_pending == []


def test_a_confirming_read_that_fails_leaves_the_value_unknown(bench_factory, monkeypatch):
    """The first read answered and the second said 61 13. Not a value, and
    not a no-ack either - the decoder DID answer once."""
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [29, 8, 29])
    _answer(bench, monkeypatch, [14, 145, NoAck()])

    with pytest.raises(CvReadUnconfirmedError) as caught:
        bench.station.programmer.service_read(29)

    assert caught.value.details == {
        "reads": [14, None],
        "reason": REASON_SECOND_READ_FAILED,
        "second_error": DecoderNoAckError.code,
    }
    assert isinstance(caught.value.__cause__, DecoderNoAckError)


def test_a_silent_spacer_means_the_second_read_is_never_sent(bench_factory, monkeypatch):
    """Without the spacer's answer the stored result could still be the first
    read's, so a second read proves nothing - and is not made. The script
    holds no second CV29 telegram: sending one fails the test."""
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [29, 8])
    _answer(bench, monkeypatch, [14, NoAck()])

    with pytest.raises(CvReadUnconfirmedError) as caught:
        bench.station.programmer.service_read(29)

    assert caught.value.details == {
        "reads": [14, None],
        "reason": REASON_SPACER_UNANSWERED,
        "spacer_cv": 8,
        "spacer_error": DecoderNoAckError.code,
    }
    assert bench.transport.script_pending == []


def test_a_short_circuit_during_confirmation_is_the_short_circuit(bench_factory, monkeypatch):
    """A batch-ending condition is reported as itself, never folded into
    "unconfirmed": a shorted track is the fact the operator must act on."""
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [29, 8, 29])
    _answer(bench, monkeypatch, [14, 145, ShortCircuit()])

    with pytest.raises(ShortCircuitError):
        bench.station.programmer.service_read(29)


def test_a_short_circuit_on_the_spacer_is_the_short_circuit(bench_factory, monkeypatch):
    """The same rule one read earlier: a short met by the SPACER read is the
    short, not `spacer_unanswered`. "The spacer did not answer" would send the
    operator looking at a decoder while the track is shorted - and no second
    read of CV29 goes out onto it."""
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [29, 8])
    _answer(bench, monkeypatch, [14, ShortCircuit()])

    with pytest.raises(ShortCircuitError):
        bench.station.programmer.service_read(29)
    assert bench.transport.script_pending == []


def test_a_confirmed_group_is_read_twice_in_order_with_no_spacer(bench_factory, monkeypatch):
    """7, 8, 250, then 7, 8, 250 - the read before each confirming read is
    already a different CV, so no spacer is spent. One session."""
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [7, 8, 250, 7, 8, 250])
    _answer(bench, monkeypatch, [5, 145, 6, 5, 145, 6])

    outcomes = bench.station.programmer.service_read_many([7, 8, 250])

    assert [outcome.result.value for outcome in outcomes] == [5, 145, 6]
    assert all(outcome.result.confirmed is True for outcome in outcomes)
    assert bench.transport.script_pending == []


def test_one_disagreement_in_a_group_fails_that_cv_only(bench_factory, monkeypatch):
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [7, 8, 250, 7, 8, 250])
    _answer(bench, monkeypatch, [5, 145, 6, 5, 0, 6])

    outcomes = bench.station.programmer.service_read_many([7, 8, 250])

    assert outcomes[0].result.confirmed is True
    assert outcomes[1].result is None
    assert isinstance(outcomes[1].error, CvReadUnconfirmedError)
    assert outcomes[1].error.details["reads"] == [145, 0]
    assert outcomes[2].result.confirmed is True


def test_a_spacer_is_read_when_the_cv_before_the_confirming_read_failed(bench_factory, monkeypatch):
    """[7, 8] where CV8 fails in the first pass: the last CV to ANSWER is CV7,
    so its confirming read needs a spacer first - CV8 again, which answers
    this time. CV8's own row keeps its first-pass failure."""
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [7, 8, 8, 7])
    _answer(bench, monkeypatch, [5, NoAck(), 145, 5])

    outcomes = bench.station.programmer.service_read_many([7, 8])

    assert outcomes[0].result.confirmed is True
    assert isinstance(outcomes[1].error, DecoderNoAckError)
    assert bench.transport.script_pending == []


def test_a_short_in_the_first_pass_ends_the_batch_and_names_what_it_cost(
    bench_factory, monkeypatch
):
    """CV7 answered once, CV8 met a short, CV250 was never tried. CV7 is not
    a value (it was never confirmed) and not silence either (it answered):
    `batch_ended`. No confirming read goes out onto a shorted track."""
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [7, 8])
    _answer(bench, monkeypatch, [5, ShortCircuit()])

    outcomes = bench.station.programmer.service_read_many([7, 8, 250])

    assert isinstance(outcomes[0].error, CvReadUnconfirmedError)
    assert outcomes[0].error.details == {
        "reads": [5, None],
        "reason": REASON_BATCH_ENDED,
        "batch_error": ShortCircuitError.code,
    }
    assert isinstance(outcomes[1].error, ShortCircuitError)
    assert outcomes[2].result is None and outcomes[2].error is None
    assert bench.transport.script_pending == []


def test_a_short_in_the_second_pass_ends_the_batch_there(bench_factory, monkeypatch):
    """The same rule one pass later. CV7 was confirmed, CV8's confirming read
    met a short, and CV250 - read once, in the first pass - is `batch_ended`:
    measured once, never confirmed. The script holds no second CV250
    telegram, so a confirming read sent onto the shorted track fails here."""
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [7, 8, 250, 7, 8])
    _answer(bench, monkeypatch, [5, 145, 6, 5, ShortCircuit()])

    outcomes = bench.station.programmer.service_read_many([7, 8, 250])

    assert outcomes[0].result.value == 5
    assert outcomes[0].result.confirmed is True
    assert outcomes[1].result is None
    assert isinstance(outcomes[1].error, ShortCircuitError)
    assert outcomes[2].result is None
    assert isinstance(outcomes[2].error, CvReadUnconfirmedError)
    assert outcomes[2].error.details == {
        "reads": [6, None],
        "reason": REASON_BATCH_ENDED,
        "batch_error": ShortCircuitError.code,
    }
    assert bench.transport.script_pending == []


def test_outcomes_reach_on_result_once_each_in_list_order(bench_factory, monkeypatch):
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [7, 8, 7, 8])
    _answer(bench, monkeypatch, [5, 145, 5, 145])
    seen: list[int] = []

    bench.station.programmer.service_read_many(
        [7, 8], on_result=lambda outcome: seen.append(outcome.spec.cv)
    )

    assert seen == [7, 8]


def test_the_station_switch_reaches_the_programmer(bench):
    bench.station.set_read_confirmation(True)
    assert bench.station.programmer.read_confirmation is True
    bench.station.set_read_confirmation(False)
    assert bench.station.programmer.read_confirmation is False
