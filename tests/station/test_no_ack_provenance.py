"""Where a `decoder_no_ack` came from: the station's own `61 13`, or railctl's inference.

Two different events used to share one class, one code and one message - "no
acknowledgement from the decoder (61 13)" - including when no `61 13` was ever
on the wire. `await_result` ends a read that keeps getting `61 11` ("ready, no
result stored") by deciding, on its own, that the decoder did not acknowledge;
that is a conclusion railctl draws from a count, not a telegram the station
sent, and a caller could not tell the two apart.

`details.no_ack_source` now says which: `"station"` for a real `61 13`,
`"inferred"` for the synthesised one. Neither is a negative answer about a
capability - only a `61 82` may produce `false` - so every test that touches a
capability here asserts it stays `None`.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from railctl.backup.mapping import status_for
from railctl.backup.types import ReadStatus
from railctl.cli._errors import report_for
from railctl.cli._meta import error_codes
from railctl.errors import (
    NO_ACK_SOURCE_INFERRED,
    NO_ACK_SOURCE_KEY,
    NO_ACK_SOURCE_STATION,
    NO_ACK_SOURCES,
    DecoderNoAckError,
)
from railctl.station import doctor as doctor_module
from railctl.station.capabilities import Capabilities
from railctl.station.programming import CvMatcher, InferredNoAck
from railctl.station.timing import TIMING
from railctl.station.types import CvReadOutcome, CvSpec
from railctl.xbus.codec import encode
from railctl.xbus.commands import (
    cmd_pom_read_byte,
    cmd_service_result_request,
    cmd_station_status,
    cmd_track_power_on,
    cmd_z21_cv_read,
    cmd_z21_cv_write,
)
from railctl.xbus.cv import CvEncoding
from railctl.xbus.replies import NoAck, StationStatus

STATUS_REQUEST = cmd_station_status()
STATUS_POWER_ON = encode(0x62, 0x22, 0x00)
POLL = cmd_service_result_request()
ACK = encode(0x01, 0x04)
NO_ACK_BYTES = encode(0x61, 0x13)
READY_BYTES = encode(0x61, 0x11)


def _z21_bench(bench_factory):
    bench = bench_factory(
        capabilities=Capabilities.unknown("bench").with_learned(z21_cv_opcodes=True)
    )
    # Known history: these pin what one session reports, not the first-session retry.
    bench.station.programmer._session_history_unknown = False
    return bench


def _script_service_read(bench, cv: int, polls: list[bytes]) -> None:
    bench.expect(STATUS_REQUEST, reply=STATUS_POWER_ON)
    bench.expect(cmd_z21_cv_read(cv), reply=ACK)
    for reply in polls:
        bench.expect(POLL, reply=reply)
    bench.expect(cmd_track_power_on(), reply=ACK)
    bench.expect(STATUS_REQUEST, reply=STATUS_POWER_ON)


# -- the wait loop --------------------------------------------------------------


def test_a_ready_streak_ends_the_wait_as_an_inference_not_as_a_61_13(bench):
    """The loop's own verdict gets its own type. Returning `NoAck()` here - the
    parsed form of a `61 13` telegram - is what made the two indistinguishable
    to every caller above it."""
    matcher = CvMatcher(CvEncoding.POM_ZERO_BASED, 8, zero_based=False)
    for _ in range(TIMING.service_ready_limit):
        bench.expect(POLL, reply=READY_BYTES)
    outcome = bench.station.programmer.await_result(
        matcher,
        timeout=5.0,
        first_delay=0.0,
        interval=0.0,
        exchange_timeout=5.0,
        allow_poll=True,
        ready_means_done=False,
        context="service",
    )
    assert outcome == InferredNoAck(ready_streak=TIMING.service_ready_limit)
    assert not isinstance(outcome, NoAck)


def test_a_real_61_13_still_ends_the_wait_as_the_parsed_telegram(bench):
    matcher = CvMatcher(CvEncoding.POM_ZERO_BASED, 8, zero_based=False)
    bench.expect(POLL, reply=NO_ACK_BYTES)
    outcome = bench.station.programmer.await_result(
        matcher,
        timeout=5.0,
        first_delay=0.0,
        interval=0.0,
        exchange_timeout=5.0,
        allow_poll=True,
        ready_means_done=False,
        context="service",
    )
    assert isinstance(outcome, NoAck)


# -- service-mode read, on the wire -----------------------------------------------


def test_a_service_read_answered_61_13_is_sourced_to_the_station(bench_factory):
    bench = _z21_bench(bench_factory)
    _script_service_read(bench, 8, [NO_ACK_BYTES])
    with pytest.raises(DecoderNoAckError) as caught:
        bench.station.programmer.service_read(8)
    assert caught.value.details[NO_ACK_SOURCE_KEY] == NO_ACK_SOURCE_STATION
    assert "61 13" in str(caught.value)
    assert bench.transport.script_pending == []


def test_a_service_read_that_only_ever_saw_ready_is_sourced_to_railctl(bench_factory):
    """No `61 13` was on the wire in this exchange - only `61 11`, eight times.
    The error must not say the station reported one."""
    bench = _z21_bench(bench_factory)
    _script_service_read(bench, 8, [READY_BYTES] * TIMING.service_ready_limit)
    with pytest.raises(DecoderNoAckError) as caught:
        bench.station.programmer.service_read(8)
    error = caught.value
    assert error.details[NO_ACK_SOURCE_KEY] == NO_ACK_SOURCE_INFERRED
    assert error.details["ready_streak"] == TIMING.service_ready_limit
    assert "61 11" in str(error)
    assert "(61 13)" not in str(error)
    assert "never sent 61 13" in str(error)
    assert bench.transport.script_pending == []


def test_both_sources_keep_the_one_published_code(bench_factory):
    """Backward compatible on purpose: the code string, and with it every script
    keyed on `decoder_no_ack`, is unchanged. The source is one more detail."""
    for polls, source in (
        ([NO_ACK_BYTES], NO_ACK_SOURCE_STATION),
        ([READY_BYTES] * TIMING.service_ready_limit, NO_ACK_SOURCE_INFERRED),
    ):
        bench = _z21_bench(bench_factory)
        _script_service_read(bench, 8, polls)
        with pytest.raises(DecoderNoAckError) as caught:
            bench.station.programmer.service_read(8)
        report = report_for(caught.value, command="cv read")
        assert report.code == "decoder_no_ack"
        assert report.details[NO_ACK_SOURCE_KEY] == source


def test_a_batch_row_carries_its_own_source(bench_factory, monkeypatch):
    bench = _z21_bench(bench_factory)
    answers = {7: NoAck(), 8: InferredNoAck(ready_streak=8)}
    programmer = bench.station.programmer
    monkeypatch.setattr(programmer, "exit_service_mode", lambda **_: None)
    monkeypatch.setattr(bench.station, "exchange", lambda *a, **k: None)
    monkeypatch.setattr(bench.station, "status", lambda: StationStatus.from_raw(0))
    monkeypatch.setattr(programmer, "await_result", lambda matcher, **kw: answers[matcher.cv])
    outcomes = programmer.service_read_many([7, 8])
    assert [o.error.details[NO_ACK_SOURCE_KEY] for o in outcomes] == [
        NO_ACK_SOURCE_STATION,
        NO_ACK_SOURCE_INFERRED,
    ]


# -- service-mode write ---------------------------------------------------------


def test_a_service_write_answered_61_13_is_sourced_to_the_station(bench_factory, monkeypatch):
    bench = _z21_bench(bench_factory)
    programmer = bench.station.programmer
    bench.expect(STATUS_REQUEST, reply=STATUS_POWER_ON)
    bench.expect(cmd_z21_cv_write(3, 20), reply=ACK)
    bench.expect(POLL, reply=NO_ACK_BYTES)
    monkeypatch.setattr(programmer, "exit_service_mode", lambda **_: None)
    with pytest.raises(DecoderNoAckError) as caught:
        programmer.service_write(3, 20, verify=True)
    assert caught.value.details[NO_ACK_SOURCE_KEY] == NO_ACK_SOURCE_STATION


# -- POM --------------------------------------------------------------------------


def _script_pom(bench, cv: int, polls_per_attempt: list[list[bytes]]) -> None:
    bench.expect(STATUS_REQUEST, reply=STATUS_POWER_ON)
    telegram = cmd_pom_read_byte(3, cv, threshold=bench.station.threshold)
    for polls in polls_per_attempt:
        bench.expect(telegram, reply=ACK)
        for reply in polls:
            bench.expect(POLL, reply=reply)


def test_a_pom_read_that_saw_a_61_13_is_sourced_to_the_station(bench):
    _script_pom(bench, 8, [[NO_ACK_BYTES], [b""], [b""]])
    with pytest.raises(DecoderNoAckError) as caught:
        bench.station.programmer.pom_read(8, address=3)
    assert caught.value.details[NO_ACK_SOURCE_KEY] == NO_ACK_SOURCE_STATION
    # The details the POM path already published are all still there.
    assert caught.value.details["attempts"] == TIMING.pom_read_attempts
    assert bench.station.capabilities.pom_read is None


def test_a_pom_read_whose_only_no_ack_was_inferred_says_so(bench, monkeypatch):
    programmer = bench.station.programmer
    bench.expect(STATUS_REQUEST, reply=STATUS_POWER_ON)
    telegram = cmd_pom_read_byte(3, 8, threshold=bench.station.threshold)
    for _ in range(TIMING.pom_read_attempts):
        bench.expect(telegram, reply=ACK)
    monkeypatch.setattr(programmer, "await_result", lambda matcher, **kw: InferredNoAck(8))
    with pytest.raises(DecoderNoAckError) as caught:
        programmer.pom_read(8, address=3)
    assert caught.value.details[NO_ACK_SOURCE_KEY] == NO_ACK_SOURCE_INFERRED
    assert "61 13" not in str(caught.value).replace("never sent 61 13", "")
    assert bench.station.capabilities.pom_read is None


def test_one_real_61_13_among_the_attempts_outranks_an_inferred_one(bench, monkeypatch):
    """`station` is the stronger statement - a telegram was received - so once
    any attempt saw one, the error may say so whatever the others inferred."""
    programmer = bench.station.programmer
    bench.expect(STATUS_REQUEST, reply=STATUS_POWER_ON)
    telegram = cmd_pom_read_byte(3, 8, threshold=bench.station.threshold)
    for _ in range(TIMING.pom_read_attempts):
        bench.expect(telegram, reply=ACK)
    answers = iter([InferredNoAck(8), NoAck(), InferredNoAck(8)])
    monkeypatch.setattr(programmer, "await_result", lambda matcher, **kw: next(answers))
    with pytest.raises(DecoderNoAckError) as caught:
        programmer.pom_read(8, address=3)
    assert caught.value.details[NO_ACK_SOURCE_KEY] == NO_ACK_SOURCE_STATION


# -- the class and the contract -----------------------------------------------------


def test_the_source_is_a_closed_pair_and_a_third_value_is_refused():
    assert NO_ACK_SOURCES == (NO_ACK_SOURCE_STATION, NO_ACK_SOURCE_INFERRED)
    assert (NO_ACK_SOURCE_STATION, NO_ACK_SOURCE_INFERRED) == ("station", "inferred")
    with pytest.raises(ValueError, match="no_ack_source"):
        DecoderNoAckError("x", source="timeout")


def test_an_error_built_without_a_source_claims_none():
    """Absent, never defaulted: a default would be this module guessing which of
    the two happened on behalf of a caller that did not say."""
    assert NO_ACK_SOURCE_KEY not in DecoderNoAckError("x").details


def test_the_source_survives_beside_the_details_the_raiser_passed():
    error = DecoderNoAckError("x", details={"attempts": 3}, source=NO_ACK_SOURCE_STATION)
    assert error.details == {"attempts": 3, NO_ACK_SOURCE_KEY: NO_ACK_SOURCE_STATION}


def test_every_raise_site_in_the_package_states_its_source():
    """Greps rather than exercises, like the layering guard, so it also covers a
    raise no test reaches. A `DecoderNoAckError(` with no `source=` before its
    closing parenthesis is a no-ack whose provenance nobody recorded."""
    root = Path(__file__).resolve().parents[2] / "src" / "railctl"
    offenders = []
    calls = 0
    for path in sorted(root.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"raise DecoderNoAckError\(", text):
            calls += 1
            depth, index = 1, match.end()
            while depth:
                depth += {"(": 1, ")": -1}.get(text[index], 0)
                index += 1
            if "source=" not in text[match.end() : index]:
                offenders.append(f"{path.name}:{text.count(chr(10), 0, match.start()) + 1}")
    assert calls >= 5, "the scan found fewer raise sites than exist - it is not looking"
    assert offenders == []


def test_railctl_schema_lists_the_field_and_both_values():
    row = next(row for row in error_codes() if row["code"] == "decoder_no_ack")
    field = next(f for f in row["details"] if f["name"] == NO_ACK_SOURCE_KEY)
    assert [value["value"] for value in field["values"]] == list(NO_ACK_SOURCES)
    assert all(value["summary"] for value in field["values"])
    # The published summary no longer says every no-ack is a station 61 13.
    assert "inferred" in row["summary"]


def test_rows_with_no_declared_detail_fields_publish_no_details_key():
    """Absent rather than empty: an empty list would claim an error carries no
    details at all, and most carry some that nothing has documented yet."""
    row = next(row for row in error_codes() if row["code"] == "link_timeout")
    assert "details" not in row


# -- neither source is ever a negative answer -----------------------------------------


@pytest.mark.parametrize("source", NO_ACK_SOURCES)
def test_a_backup_row_is_no_response_whichever_source_it_was(source):
    outcome = CvReadOutcome(
        spec=CvSpec(cv=8), result=None, error=DecoderNoAckError("x", cv=8, source=source)
    )
    assert status_for(outcome)[0] is ReadStatus.NO_RESPONSE


def test_the_doctor_passes_an_inferred_no_ack_through_as_unknown(bench_factory, monkeypatch):
    """D5's capability stays `None` - only a `61 82` may write it `False` - and
    the check's text does not say the decoder "answered 61 13" when it did not."""
    bench = bench_factory()
    monkeypatch.setattr(
        doctor_module, "_service_probe", lambda *a, **k: InferredNoAck(ready_streak=8)
    )
    check = doctor_module._check_d5(bench.station)
    assert check.status == "unknown"
    assert "answered 61 13" not in check.detail
    assert "61 11" in check.detail
    assert bench.station.capabilities.service_direct_cv is None
    check = doctor_module._check_d6(bench.station)
    assert check.status == "unknown"
    assert "answered 61 13" not in check.detail
    # Positively, not only "does not claim a 61 13": the fall-through text "no
    # result within the service-mode budget" satisfies the line above too, and
    # deleting D6's whole inferred branch used to leave this test green.
    assert "61 11" in check.detail
    assert "inferred" in check.detail
    assert bench.station.capabilities.z21_cv_opcodes is None


@pytest.mark.parametrize(
    ("source", "says", "does_not_say"),
    [
        (NO_ACK_SOURCE_STATION, "decoder answered 61 13", "inferred"),
        (NO_ACK_SOURCE_INFERRED, "inferred", "answered 61 13"),
        # No source recorded: neither claim may be made on its behalf.
        (None, "was not recorded", "inferred"),
    ],
)
def test_d4_words_each_provenance_as_what_it_is(
    bench_factory, monkeypatch, source, says, does_not_say
):
    bench = bench_factory()

    def no_ack(cv, *, address=None, page=None):
        raise DecoderNoAckError("no acknowledgement", cv=cv, source=source)

    monkeypatch.setattr(bench.station.programmer, "pom_read", no_ack)
    check, _ = doctor_module._check_d4(bench.station, address=3)
    assert check.status == "unknown"
    assert says in check.detail
    assert does_not_say not in check.detail
    if source is None:
        assert "answered 61 13" not in check.detail
    # Unknown, whichever it was: only a 61 82 may write this False.
    assert bench.station.capabilities.pom_read is None


def test_the_doctors_probe_returns_the_inference_instead_of_dropping_it(bench_factory, monkeypatch):
    bench = bench_factory()
    monkeypatch.setattr(doctor_module, "_exchange", lambda *a, **k: None)
    monkeypatch.setattr(
        bench.station.programmer, "await_result", lambda matcher, **kw: InferredNoAck(8)
    )
    outcome = doctor_module._service_probe(
        bench.station, cmd_z21_cv_read(1), 1, CvEncoding.Z21_16BIT
    )
    assert outcome == InferredNoAck(8)
