"""The read-confirmation hardware file's reading of `cv read`, held against `cv read`.

tests/hardware/read_outcomes.py turns one run's stdout and stderr into the
tokens the hardware stages count. Every case here is an envelope the real
command produced over a fake station - the helper is not handed a dict typed in
this file - so a renamed warning, a moved key or a changed exit path fails here
and not at the bench, where the same defect would be a miscount nobody sees.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from railctl.cli.main import app
from railctl.errors import (
    REASON_READS_DISAGREED,
    CvReadUnconfirmedError,
    DecoderNoAckError,
    ShortCircuitError,
)
from railctl.station.types import CvReadOutcome
from tests.cli.test_cv import FakeCvStation, _install
from tests.hardware.read_outcomes import (
    NOT_ON_THE_WIRE,
    RETRIED,
    first_cv_of_whole_failure,
    measure,
    single_token,
    token_for,
    value_of,
    whole_failure,
)

runner = CliRunner()

#: What `CvProgrammer._retry_once_for_unknown_gap` emits before it reads again.
RETRY_EVENT = ("service.session_retried", {"reason": "first session answered 61 13", "gap_s": 3.0})


def _read(*spec: str):
    return runner.invoke(app, ["cv", "read", *spec, "--mode", "service", "--format", "json"])


def test_a_first_read_that_failed_61_13_and_then_answered_is_not_a_clean_value(monkeypatch):
    """The 2026-12-03 symptom. The row is `ok` with the value; only the
    warning says a `61 13` came first - and the token keeps both."""
    _install(monkeypatch, FakeCvStation(read_values={8: 162}, emit_events=[RETRY_EVENT]))

    reading = measure(_read("8"))

    assert reading["rows"][0]["status"] == "ok"
    assert reading["retried"] is True
    outcome = single_token(reading)
    assert outcome == "61 13 then 162"
    # Not a bare number, so it counts among the reads that did not simply
    # answer - and still carries the byte the station reported.
    assert not outcome.isdigit()
    assert value_of(outcome) == 162


def test_a_read_that_simply_answered_is_a_bare_number(monkeypatch):
    _install(monkeypatch, FakeCvStation(read_values={8: 162}))

    reading = measure(_read("8"))

    assert reading["retried"] is False
    assert single_token(reading) == "162"
    assert value_of("162") == 162


def test_a_retried_first_read_that_then_failed_carries_no_value(monkeypatch):
    """A retry does not have to answer: the second read of CV7 failed in a run
    where CV8 answered. The token says both, and there is no byte in it."""
    _install(
        monkeypatch,
        FakeCvStation(
            read_values={8: 162},
            read_errors={7: DecoderNoAckError("no ack", cv=7)},
            emit_events=[RETRY_EVENT],
        ),
    )

    reading = measure(_read("7,8"))

    first = token_for(reading["rows"][0], retried=reading["retried"])
    assert first == f"{RETRIED}decoder_no_ack"
    assert value_of(first) is None
    assert token_for(reading["rows"][1]) == "162"


class _ShortAfterTheFirst(FakeCvStation):
    """CV1 answers, CV7 meets a short, and nothing after it is attempted -
    the shape the real batch gives a batch-ending error."""

    def cv_read_many(self, specs, **kwargs):
        answered = super().cv_read_many(specs, **kwargs)
        return [
            answered[0],
            CvReadOutcome(spec=answered[1].spec, result=None, error=ShortCircuitError("short")),
            *(CvReadOutcome(spec=o.spec, result=None, error=None) for o in answered[2:]),
        ]


def test_a_row_that_was_never_on_the_wire_is_recognisable(monkeypatch):
    _install(monkeypatch, _ShortAfterTheFirst(read_values={1: 3}))

    rows = measure(_read("1,7,29,251"))["rows"]

    assert [row["status"] == NOT_ON_THE_WIRE for row in rows] == [False, False, True, True]
    assert token_for(rows[1]) == "short_circuit"


def test_a_run_where_no_cv_answered_is_one_record_not_one_per_cv(monkeypatch):
    """CV1 said `61 13`, CV7 met a short: `cv read` prints no rows and exits
    with CV1's error alone. That code is CV1's outcome and nobody else's."""
    cvs = (1, 7, 29, 251)
    _install(
        monkeypatch,
        FakeCvStation(
            read_errors={
                1: DecoderNoAckError("no ack", cv=1),
                7: ShortCircuitError("short", cv=7),
                29: DecoderNoAckError("no ack", cv=29),
                251: DecoderNoAckError("no ack", cv=251),
            }
        ),
    )

    reading = measure(_read(",".join(map(str, cvs))))

    assert reading["rows"] is None
    # An error envelope carries no warnings: whether a retry ran is unknown.
    assert reading["retried"] is None
    assert reading["whole"]["code"] == "decoder_no_ack"
    assert first_cv_of_whole_failure(cvs, reading["whole"]) == 1
    record = whole_failure(4, cvs, reading["whole"])
    assert record["invocation"] == 4
    assert record["cvs"] == [1, 7, 29, 251]
    assert record["code"] == "decoder_no_ack"


def test_a_whole_failure_naming_another_cv_credits_nobody():
    whole = {"code": "decoder_no_ack", "details": {"cv": 7}}
    assert first_cv_of_whole_failure((1, 7), whole) is None
    assert first_cv_of_whole_failure((1, 7), {"code": "decoder_no_ack", "details": {}}) is None


def test_a_whole_command_unconfirmed_keeps_its_reason_and_bytes(monkeypatch):
    """`cv read 251 --confirm-reads` with two reads that disagreed: no row and
    no stdout. The bytes and the reason are in the error envelope's details."""
    unconfirmed = CvReadUnconfirmedError(
        "CV251 read 0 and then 251",
        cv=251,
        details={"reads": [0, 251], "reason": REASON_READS_DISAGREED},
    )
    _install(monkeypatch, FakeCvStation(read_errors={251: unconfirmed}))

    result = runner.invoke(
        app, ["cv", "read", "251", "--confirm-reads", "--mode", "service", "--format", "json"]
    )
    reading = measure(result)

    assert single_token(reading) == "cv_read_unconfirmed"
    assert reading["whole"]["details"]["reads"] == [0, 251]
    assert reading["whole"]["details"]["reason"] == "reads_disagreed"
    assert reading["whole"]["details"]["cv"] == 251


def test_a_run_that_never_reached_the_decoder_fails_the_stage(monkeypatch):
    """A short on the first CV with nothing answered is a whole-command
    `short_circuit`: not an outcome of any CV, and never a row to count."""
    _install(monkeypatch, FakeCvStation(read_errors={8: ShortCircuitError("short", cv=8)}))

    with pytest.raises(pytest.fail.Exception, match="short_circuit"):
        measure(_read("8"))


def test_no_output_at_all_fails_the_stage():
    silent = SimpleNamespace(stdout="", stderr="", exit_code=1)
    with pytest.raises(pytest.fail.Exception, match="nothing was measured"):
        measure(silent)
