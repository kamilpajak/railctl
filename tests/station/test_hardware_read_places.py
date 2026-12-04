"""The read-confirmation hardware file's model of the wire, held against the wire.

tests/hardware/test_service_read_confirmation.py labels each failure with its
place in a session, from tests/hardware/read_places.py. That file is arithmetic
about what `cv_read_many` sends; this one runs the real `cv_read_many` over a
scripted transport and requires the two to agree, telegram for telegram.
`FakeTransport` raises on any telegram nobody scripted, so a model that is wrong
about the order fails from inside the read.

The request order is deliberately NOT ascending in every case: the defect this
exists for was a label taken from the order asked for.
"""

from __future__ import annotations

import pytest

from railctl.station.capabilities import Capabilities
from railctl.station.programming import SERVICE_BATCH_SIZE
from railctl.station.types import CvSpec, ProgMode
from railctl.xbus.codec import encode
from railctl.xbus.commands import cmd_station_status, cmd_track_power_on, cmd_z21_cv_read
from railctl.xbus.replies import CvValue
from tests.hardware.read_places import (
    FIRST_OF_BATCH,
    FIRST_OF_INVOCATION,
    LATER,
    first_read_places,
    wire_sessions,
)

STATUS_REQUEST = cmd_station_status()
STATUS_POWER_ON = encode(0x62, 0x22, 0x00)
ACK = encode(0x01, 0x04)

#: One more than fills the lone first session and one whole batch, so the
#: third session - and, confirmed, its spacer - is on the wire too.
SPILLS_INTO_A_THIRD_SESSION = tuple(range(40, 40 + SERVICE_BATCH_SIZE + 2))


def _fresh_bench(bench_factory, monkeypatch, *, confirmed: bool):
    """A programmer that does not know when the last session closed - what
    every new `railctl` process is - with every read answering."""
    bench = bench_factory(
        capabilities=Capabilities.unknown("bench").with_learned(z21_cv_opcodes=True)
    )
    bench.station.set_read_confirmation(confirmed)

    def answers(matcher, **_kwargs):
        return CvValue(raw_cv=matcher.cv, value=matcher.cv % 256, ident=0x14, z21_form=True)

    monkeypatch.setattr(bench.station.programmer, "await_result", answers)
    return bench


def _script(bench, sessions: list[list[int]]) -> None:
    for session in sessions:
        bench.expect(STATUS_REQUEST, reply=STATUS_POWER_ON)
        for cv in session:
            bench.expect(cmd_z21_cv_read(cv), reply=ACK)
        bench.expect(cmd_track_power_on(), reply=ACK)
        bench.expect(STATUS_REQUEST, reply=STATUS_POWER_ON)


@pytest.mark.parametrize(
    ("requested", "confirmed"),
    [
        ((7, 29, 251, 1), False),
        ((251, 29, 7, 1), False),
        ((7, 29, 251, 8, 1), True),
        ((251, 29), True),
        ((8, 251), True),
        (SPILLS_INTO_A_THIRD_SESSION[::-1], False),
        (SPILLS_INTO_A_THIRD_SESSION[::-1], True),
    ],
)
def test_the_modelled_sessions_are_the_telegrams_cv_read_many_sends(
    bench_factory, monkeypatch, requested, confirmed
):
    bench = _fresh_bench(bench_factory, monkeypatch, confirmed=confirmed)
    sessions = wire_sessions(requested, confirmed=confirmed)
    _script(bench, sessions)

    outcomes = bench.station.programmer.cv_read_many(
        [CvSpec(cv=cv) for cv in requested], mode=ProgMode.SERVICE
    )

    assert all(outcome.result is not None for outcome in outcomes)
    assert bench.transport.script_pending == []
    reads = {cmd_z21_cv_read(cv): cv for session in sessions for cv in session}
    assert [reads[sent] for sent in bench.sent if sent in reads] == [
        cv for session in sessions for cv in session
    ]


def test_the_wire_order_is_ascending_whatever_order_was_asked_for():
    """The finding, as numbers: asking for 7,29,251,1 puts CV1 on the wire
    first and alone, and CV7 - not CV29 - at the head of the second session."""
    assert wire_sessions((7, 29, 251, 1)) == [[1], [7, 29, 251]]
    assert wire_sessions((7, 29, 251, 8, 1), confirmed=True) == [
        [1, 8, 1],
        [7, 8, 29, 251, 7, 8, 29, 251],
    ]


def test_a_cv_confirmed_alone_in_its_session_is_read_around_a_spacer():
    assert wire_sessions((29, 251), confirmed=True) == [[29, 8, 29], [251, 8, 251]]
    # CV8 cannot be its own spacer.
    assert wire_sessions((8,), confirmed=True) == [[8, 7, 8]]


@pytest.mark.parametrize("requested", [(1, 7, 29, 251), (7, 29, 251, 1), (251, 29, 7, 1)])
def test_a_place_belongs_to_the_cv_number_not_to_the_order_asked_for(requested):
    assert first_read_places(requested) == {
        1: FIRST_OF_INVOCATION,
        7: FIRST_OF_BATCH,
        29: LATER,
        251: LATER,
    }


def test_every_later_session_has_a_first_read_of_its_own():
    places = first_read_places(SPILLS_INTO_A_THIRD_SESSION)
    ordered = sorted(SPILLS_INTO_A_THIRD_SESSION)
    assert places[ordered[0]] == FIRST_OF_INVOCATION
    assert places[ordered[1]] == FIRST_OF_BATCH
    assert places[ordered[1 + SERVICE_BATCH_SIZE]] == FIRST_OF_BATCH
    assert sum(1 for place in places.values() if place == LATER) == SERVICE_BATCH_SIZE - 1


@pytest.mark.parametrize("cvs", [(), (7, 7), (7, 31), (32,)])
def test_what_the_model_does_not_cover_is_refused_not_guessed(cvs):
    """Nothing, a CV named twice, and the page selectors (`cv read` reads those
    as singletons ahead of the batch): a place invented for any of them would
    be a label nobody checked."""
    with pytest.raises(ValueError):
        wire_sessions(cvs)
    with pytest.raises(ValueError):
        first_read_places(cvs)
