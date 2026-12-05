# tests/cli/test_no_ack_retryable.py
"""`decoder_no_ack` is retryable, with one instance that is not.

docs/probe-results.md, "The session gap crosses invocations", recorded on
2026-08-12 that the `retryable: false` on this code was wrong: the failure it
was looking at healed with a 3 s wait. A second decoder has since been measured
acknowledging only about half its service-mode reads on this station. Exit code
7 means "the same invocation may succeed later" (`railctl/exit_codes.py`), and
for this failure that is the measured behaviour, so it is published that way.

The exception is a no-acknowledgement while CV31/CV32 were being put back
after an indexed read or write. Rerunning that would succeed - at restoring the
page the failed run left selected, not the one the decoder started on.
"""

from __future__ import annotations

import json
from typing import get_args

import pytest
from typer.testing import CliRunner

from railctl.cli._errors import report_for
from railctl.cli._meta import error_codes
from railctl.cli.main import app
from railctl.cli.result import RETRYABLE_CODES
from railctl.errors import (
    NO_ACK_SOURCE_STATION,
    PAGE_PHASE_KEY,
    PAGE_PHASE_RESTORE,
    DecoderNoAckError,
    DecoderNotRespondingError,
    LinkTimeout,
    StationBusyError,
    exit_code_for,
)
from railctl.exit_codes import DOMAIN_FAILURE_EXIT_CODE, EXIT_MEANINGS, RETRYABLE_EXIT_CODE
from railctl.station.programming import PagePhase, _tag_page_phase
from tests.cli import test_cv as cv_tests

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated_environment(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for key in ("RAILCTL_TARGET", "RAILCTL_ADDRESS", "RAILCTL_VERBOSE", "RAILCTL_FORMAT"):
        monkeypatch.setenv(key, "")
        monkeypatch.delenv(key)


def _stderr_envelope(result) -> dict[str, object]:
    return json.loads(result.stderr.strip().splitlines()[-1])


# -- the class-level answer -------------------------------------------------------


def test_a_missing_acknowledgement_exits_with_the_retryable_status():
    assert exit_code_for(DecoderNoAckError("x")) == RETRYABLE_EXIT_CODE


def test_the_envelope_says_retryable_and_the_exit_code_agrees():
    report = report_for(DecoderNoAckError("x", cv=8), command="cv read")
    assert report.retryable is True
    assert report.exit_code == RETRYABLE_EXIT_CODE


def test_the_code_string_is_in_the_retryable_set():
    assert "decoder_no_ack" in RETRYABLE_CODES


def test_total_silence_is_still_not_retryable():
    """Only the no-acknowledgement moved. `decoder_not_responding` - nothing came
    back at all, usually nothing on the programming track - is unchanged."""
    report = report_for(DecoderNotRespondingError("x"), command="cv read")
    assert report.retryable is False
    assert report.exit_code == DOMAIN_FAILURE_EXIT_CODE


def test_railctl_schema_publishes_the_row_as_retryable():
    row = next(row for row in error_codes() if row["code"] == "decoder_no_ack")
    assert row["retryable"] is True
    assert row["exit_code"] == RETRYABLE_EXIT_CODE


def test_the_exit_code_sentence_no_longer_counts_three_conditions():
    assert "three" not in EXIT_MEANINGS[RETRYABLE_EXIT_CODE]


# -- the one instance that is not ---------------------------------------------------


def test_a_no_ack_while_restoring_the_index_page_is_not_retryable():
    error = DecoderNoAckError("x", cv=31, details={PAGE_PHASE_KEY: PAGE_PHASE_RESTORE})
    report = report_for(error, command="cv write")
    assert report.code == "decoder_no_ack"
    assert report.retryable is False
    assert report.exit_code == DOMAIN_FAILURE_EXIT_CODE
    assert exit_code_for(error) == DOMAIN_FAILURE_EXIT_CODE


def test_the_veto_reads_the_tag_the_programmer_actually_writes():
    """The key and the value are spelled in `errors.py` and again, as a `Literal`,
    in the programmer. Going through the programmer's own tagging function is what
    stops the two spellings drifting apart with every other test still green."""
    error = DecoderNoAckError("x", cv=31)
    _tag_page_phase(error, "restore")
    assert error.details == {PAGE_PHASE_KEY: PAGE_PHASE_RESTORE}
    assert exit_code_for(error) == DOMAIN_FAILURE_EXIT_CODE


@pytest.mark.parametrize("phase", ["pre_read", "select"])
def test_the_other_page_phases_stay_retryable(phase):
    """`pre_read` wrote nothing. A failed `select` is followed by the restore, and
    if THAT fails the error is tagged `restore` instead."""
    error = DecoderNoAckError("x", cv=31)
    _tag_page_phase(error, phase)
    assert exit_code_for(error) == RETRYABLE_EXIT_CODE
    assert report_for(error, command="cv write").retryable is True


@pytest.mark.parametrize("klass", [LinkTimeout, StationBusyError])
def test_the_veto_is_for_a_missing_acknowledgement_and_no_other_class(klass):
    """`link_timeout` and `station_busy` in the restore phase carry the same
    hazard and are still exit 7. That is a recorded finding, left alone on
    purpose because changing it moves two published exit codes; this holds it
    in place so that widening the veto is a decision and not a deleted line."""
    error = klass("x", details={PAGE_PHASE_KEY: PAGE_PHASE_RESTORE})
    assert exit_code_for(error) == RETRYABLE_EXIT_CODE
    assert report_for(error, command="cv write").retryable is True


def test_the_retryable_exit_code_says_where_trying_again_stops():
    """CV100 on the reference decoder never acknowledges, so "7 means try
    again" needs its bound said wherever 7 is explained."""
    sentence = EXIT_MEANINGS[RETRYABLE_EXIT_CODE]
    assert "may succeed later" in sentence
    assert "not without end" in sentence


# -- the manifest says what the envelope does -----------------------------------------


def _detail_fields() -> dict[str, dict[str, object]]:
    row = next(row for row in error_codes() if row["code"] == "decoder_no_ack")
    return {field["name"]: field for field in row["details"]}


def test_railctl_schema_names_the_instance_that_is_not_retryable():
    """The row's `exit_code` and `retryable` come from the bare class and say
    7 / true. The one instance that answers 9 / false has to be in the manifest
    too, or a caller reading only `railctl schema` is told the wrong thing."""
    phase = _detail_fields()[PAGE_PHASE_KEY]
    values = {value["value"]: value["summary"] for value in phase["values"]}
    assert set(values) == {"pre_read", "select", PAGE_PHASE_RESTORE}
    restore = values[PAGE_PHASE_RESTORE].lower()
    assert f"exit {DOMAIN_FAILURE_EXIT_CODE}" in restore
    assert "retryable false" in restore
    for other in ("pre_read", "select"):
        assert f"exit {RETRYABLE_EXIT_CODE}" in values[other].lower()


def test_the_manifests_page_phases_are_the_ones_the_programmer_tags():
    """Three spellings to keep together: the programmer's `PagePhase` literal,
    the veto in `errors.py`, and this list."""
    phase = _detail_fields()[PAGE_PHASE_KEY]
    assert {value["value"] for value in phase["values"]} == set(get_args(PagePhase))


def test_railctl_schema_lists_the_other_details_this_error_carries():
    fields = _detail_fields()
    assert {"attempts", "ready_streak", "write"} <= set(fields)
    assert "not without end" in fields["attempts"]["summary"]
    assert "verified null" in fields["write"]["summary"]
    assert all(field["summary"] for field in fields.values())


def test_retryable_and_exit_code_never_disagree_inside_one_envelope():
    for details in ({}, {PAGE_PHASE_KEY: PAGE_PHASE_RESTORE}, {PAGE_PHASE_KEY: "select"}):
        report = report_for(DecoderNoAckError("x", details=details), command="cv write")
        assert report.retryable is (report.exit_code == RETRYABLE_EXIT_CODE)


# -- the wired commands -------------------------------------------------------------


def test_cv_read_that_was_not_acknowledged_exits_7_and_says_retryable(monkeypatch):
    cv_tests._install(
        monkeypatch,
        cv_tests.FakeCvStation(
            read_errors={3: DecoderNoAckError("CV3: no ack", cv=3, source=NO_ACK_SOURCE_STATION)}
        ),
    )
    result = runner.invoke(app, ["cv", "read", "3", "--mode", "service", "--format", "json"])
    assert result.exit_code == RETRYABLE_EXIT_CODE, result.stderr
    envelope = _stderr_envelope(result)
    assert envelope["code"] == "decoder_no_ack"
    assert envelope["retryable"] is True
    assert envelope["exit_code"] == RETRYABLE_EXIT_CODE


def test_cv_write_that_was_not_acknowledged_is_retryable_too(monkeypatch):
    """The write itself: the rerun writes the same value and reads it back."""
    cv_tests._install(
        monkeypatch,
        cv_tests.FakeCvStation(
            write_error=DecoderNoAckError("CV3 write: no ack", cv=3, source=NO_ACK_SOURCE_STATION)
        ),
    )
    result = runner.invoke(
        app, ["cv", "write", "3", "20", "--track", "prog", "--format", "json", "--yes"]
    )
    assert result.exit_code == RETRYABLE_EXIT_CODE, result.stderr
    assert _stderr_envelope(result)["retryable"] is True


def test_cv_write_whose_page_restore_was_not_acknowledged_exits_9(monkeypatch):
    cv_tests._install(
        monkeypatch,
        cv_tests.FakeCvStation(
            write_error=DecoderNoAckError(
                "CV31 write: no ack",
                cv=31,
                details={
                    PAGE_PHASE_KEY: PAGE_PHASE_RESTORE,
                    "write": {"cv": 300, "value": 5, "state": "written", "verified": True},
                },
                source=NO_ACK_SOURCE_STATION,
            )
        ),
    )
    result = runner.invoke(
        app,
        [
            "cv",
            "write",
            "300",
            "5",
            "--track",
            "prog",
            "--page",
            "1:0",
            "--format",
            "json",
            "--yes",
        ],
    )
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE, result.stderr
    envelope = _stderr_envelope(result)
    assert envelope["code"] == "decoder_no_ack"
    assert envelope["retryable"] is False
    assert envelope["exit_code"] == DOMAIN_FAILURE_EXIT_CODE
