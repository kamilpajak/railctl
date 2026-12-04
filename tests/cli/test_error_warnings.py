# tests/cli/test_error_warnings.py
"""A failed command keeps the warnings it gathered before it failed.

Until this file existed the error envelope had no `warnings` key at all, so a
read that was retried and then failed was published exactly like one that was
never retried: `service.session_retried` reached the envelope of a command that
SUCCEEDED and vanished from the envelope of one that did not - the one place an
operator most needs to know what was already tried. docs/probe-results.md, "The
retry that reported itself and never ran", is the same loss one layer down: a
hint that claimed a retry nobody could see.

The fakes are the cv and backup files' own, imported rather than copied, so the
facade surface these tests drive is the one those commands are already pinned
against.
"""

from __future__ import annotations

import io
import json

import pytest
import typer
from typer.testing import CliRunner

from railctl.cli._errors import OutputContext, report_for, run, usage_report
from railctl.cli.deps import StationEventLog
from railctl.cli.main import app
from railctl.cli.render import render_error
from railctl.cli.result import (
    CommandResult,
    ErrorReport,
    ResultWarning,
    carried_warnings,
    carry_warnings,
)
from railctl.errors import DecoderNoAckError, DecoderNotRespondingError, ShortCircuitError
from tests.cli import test_backup as backup_tests
from tests.cli import test_cv as cv_tests
from tests.cli import test_diff as diff_tests
from tests.cli import test_restore as restore_tests

runner = CliRunner()

RETRIED = (
    "service.session_retried",
    {"reason": "first session of this invocation answered 61 13", "gap_s": 3.0},
)


@pytest.fixture(autouse=True)
def _isolated_environment(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for key in ("RAILCTL_TARGET", "RAILCTL_ADDRESS", "RAILCTL_VERBOSE", "RAILCTL_FORMAT"):
        monkeypatch.setenv(key, "")
        monkeypatch.delenv(key)


def _ctx(fmt: str = "json") -> OutputContext:
    return OutputContext(
        fmt=fmt,
        stdout_color=False,
        stderr_color=False,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )


def _stderr_envelope(result) -> dict[str, object]:
    return json.loads(result.stderr.strip().splitlines()[-1])


def _names(envelope: dict[str, object]) -> list[str]:
    return [warning["name"] for warning in envelope["warnings"]]  # type: ignore[union-attr]


# -- the report object ----------------------------------------------------------


def test_the_error_envelope_always_has_a_warnings_array():
    """Present and empty rather than absent, like the result envelope's: a
    consumer reads `warnings` without first asking whether the key exists."""
    report = ErrorReport(code="station", message="x", retryable=False, exit_code=9)
    assert report.envelope()["warnings"] == []


def test_the_error_envelope_publishes_warnings_in_the_result_envelopes_shape():
    report = ErrorReport(
        code="decoder_no_ack",
        message="x",
        retryable=False,
        exit_code=9,
        warnings=[ResultWarning(name="service.session_retried", message="m", details={"gap_s": 3})],
    )
    assert report.envelope()["warnings"] == [
        {"name": "service.session_retried", "message": "m", "details": {"gap_s": 3}}
    ]


def test_report_for_reads_the_warnings_an_exception_carries():
    exc = DecoderNoAckError("no ack", cv=8)
    carry_warnings(exc, [ResultWarning(name="service.session_retried", message="m")])
    report = report_for(exc, command="cv read")
    assert [w.name for w in report.warnings] == ["service.session_retried"]


def test_an_exception_that_carries_nothing_reports_no_warnings():
    assert report_for(DecoderNoAckError("no ack"), command="cv read").warnings == []
    assert carried_warnings(ValueError("x")) == []


def test_a_usage_refusal_keeps_its_warnings_too():
    exc = ValueError("bad value")
    carry_warnings(exc, [ResultWarning(name="cv.stale_result", message="m")])
    assert [w.name for w in usage_report(exc).warnings] == ["cv.stale_result"]


def test_carrying_twice_appends_rather_than_replacing():
    exc = DecoderNoAckError("no ack")
    carry_warnings(exc, [ResultWarning(name="a", message="m")])
    carry_warnings(exc, [ResultWarning(name="b", message="m")])
    assert [w.name for w in carried_warnings(exc)] == ["a", "b"]


def test_the_event_log_hands_its_events_to_a_failing_exception():
    log = StationEventLog()
    log(*RETRIED)
    exc = DecoderNoAckError("no ack")
    log.carry_to(exc)
    (warning,) = carried_warnings(exc)
    assert warning.name == "service.session_retried"
    assert warning.details["gap_s"] == 3.0
    # The retry's own sentence, not the generic "the station reported ...": it
    # is the one event whose whole point is to say what was already tried.
    assert "retried" in warning.message
    assert "3.0 s" in warning.message


# -- run(): both renderings -----------------------------------------------------


def _raising(exc: BaseException):
    def work() -> CommandResult:
        raise exc

    return work


def test_run_publishes_carried_warnings_in_the_json_error_envelope():
    ctx = _ctx("json")
    exc = DecoderNoAckError("no ack", cv=8)
    carry_warnings(exc, [ResultWarning(name="service.session_retried", message="retried once")])
    with pytest.raises(typer.Exit):
        run("cv read", ctx, _raising(exc))
    body = json.loads(ctx.stderr.getvalue())
    assert body["code"] == "decoder_no_ack"
    assert body["warnings"] == [
        {"name": "service.session_retried", "message": "retried once", "details": {}}
    ]


def test_run_prints_carried_warnings_in_the_human_error_text():
    ctx = _ctx("human")
    exc = DecoderNoAckError("no ack", cv=8)
    carry_warnings(exc, [ResultWarning(name="service.session_retried", message="retried once")])
    with pytest.raises(typer.Exit):
        run("cv read", ctx, _raising(exc))
    text = ctx.stderr.getvalue()
    assert "error: no ack" in text
    assert "warning: service.session_retried: retried once" in text


def test_the_human_and_json_renderings_carry_the_same_warning():
    report = ErrorReport(
        code="decoder_no_ack",
        message="no ack",
        retryable=False,
        exit_code=9,
        warnings=[ResultWarning(name="service.session_retried", message="retried once")],
    )
    human, machine = io.StringIO(), io.StringIO()
    render_error(report, stderr=human, fmt="human", color=False)
    render_error(report, stderr=machine, fmt="json", color=False)
    assert "service.session_retried" in human.getvalue()
    assert json.loads(machine.getvalue())["warnings"][0]["name"] == "service.session_retried"


def test_an_interrupt_keeps_the_warnings_gathered_before_it():
    ctx = _ctx("json")
    interrupt = KeyboardInterrupt()
    carry_warnings(interrupt, [ResultWarning(name="page.unverified", message="m")])
    with pytest.raises(SystemExit):
        run("cv read", ctx, _raising(interrupt))
    body = json.loads(ctx.stderr.getvalue())
    assert body["code"] == "aborted"
    assert _names(body) == ["page.unverified"]


def test_an_internal_error_keeps_the_warnings_gathered_before_it():
    """The safety net is the ending where an operator has the least to go on;
    a bug that struck after a retry must not also hide the retry."""
    ctx = _ctx("json")
    bug = RuntimeError("something this tool did not expect")
    carry_warnings(bug, [ResultWarning(name="service.session_retried", message="retried once")])
    with pytest.raises(typer.Exit):
        run("cv read", ctx, _raising(bug))
    body = json.loads(ctx.stderr.getvalue())
    assert body["code"] == "internal"
    assert _names(body) == ["service.session_retried"]


# -- the wired commands -----------------------------------------------------------


def test_cv_read_that_was_retried_and_failed_says_it_was_retried(monkeypatch):
    """The case this file exists for: every CV failed, so the command ends in an
    error envelope - and the retry event the station emitted on the way must
    still be in it."""
    cv_tests._install(
        monkeypatch,
        cv_tests.FakeCvStation(
            read_errors={3: DecoderNoAckError("CV3: no acknowledgement", cv=3)},
            emit_events=[RETRIED],
        ),
    )
    result = runner.invoke(app, ["cv", "read", "3", "--mode", "service", "--format", "json"])
    envelope = _stderr_envelope(result)
    assert envelope["code"] == "decoder_no_ack"
    assert _names(envelope) == ["service.session_retried"]
    assert envelope["warnings"][0]["details"]["gap_s"] == 3.0


def test_cv_read_failure_shows_the_retry_in_human_text(monkeypatch):
    cv_tests._install(
        monkeypatch,
        cv_tests.FakeCvStation(
            read_errors={3: DecoderNoAckError("CV3: no acknowledgement", cv=3)},
            emit_events=[RETRIED],
        ),
    )
    result = runner.invoke(app, ["cv", "read", "3", "--mode", "service"])
    assert "warning: service.session_retried:" in result.stderr


def test_cv_write_failure_keeps_the_station_events(monkeypatch):
    cv_tests._install(
        monkeypatch,
        cv_tests.FakeCvStation(
            write_error=DecoderNoAckError("CV3 write: no acknowledgement", cv=3),
            emit_events=[RETRIED],
        ),
    )
    result = runner.invoke(
        app, ["cv", "write", "3", "20", "--track", "prog", "--format", "json", "--yes"]
    )
    envelope = _stderr_envelope(result)
    assert envelope["code"] == "decoder_no_ack"
    assert _names(envelope) == ["service.session_retried"]


def test_backup_failure_keeps_the_station_events(monkeypatch, tmp_path):
    backup_tests._install(
        monkeypatch,
        backup_tests.FakeBackupStation(
            emit_events=[RETRIED],
            batch_raises=ShortCircuitError("short on the programming track"),
        ),
    )
    result = runner.invoke(
        app, ["backup", "--address", "3", "--out", str(tmp_path / "b.json"), "--format", "json"]
    )
    envelope = _stderr_envelope(result)
    assert envelope["code"] == "short_circuit"
    assert _names(envelope) == ["service.session_retried"]


def test_backup_ndjson_failure_keeps_the_station_events_in_the_stderr_envelope(
    monkeypatch, tmp_path
):
    """The stream already carried the event as a line; the stderr envelope is a
    separate channel and a caller reading only it must not see a retried run as
    an unretried one."""
    backup_tests._install(
        monkeypatch,
        backup_tests.FakeBackupStation(
            emit_events=[RETRIED],
            batch_raises=ShortCircuitError("short on the programming track"),
        ),
    )
    result = runner.invoke(
        app, ["backup", "--address", "3", "--out", str(tmp_path / "b.json"), "--format", "ndjson"]
    )
    envelope = _stderr_envelope(result)
    assert envelope["code"] == "short_circuit"
    assert _names(envelope) == ["service.session_retried"]


def test_backup_ndjson_usage_failure_keeps_events_and_the_collections_notices(
    monkeypatch, tmp_path
):
    """The ndjson path has a `ValueError` ending of its own, separate from
    `run()`'s. CV8 was asked three times first, so there is a notice of the
    collection's to carry as well as the station's event."""
    backup_tests._install(
        monkeypatch,
        backup_tests.FakeBackupStation(
            read_errors={8: DecoderNoAckError("CV8: no acknowledgement", cv=8)},
            emit_events=[RETRIED],
            batch_raises=ValueError("a value this command refuses"),
        ),
    )
    result = runner.invoke(
        app, ["backup", "--address", "3", "--out", str(tmp_path / "b.json"), "--format", "ndjson"]
    )
    envelope = _stderr_envelope(result)
    assert envelope["code"] == "usage"
    assert sorted(_names(envelope)) == ["backup.singleton_retried", "service.session_retried"]


# restore and diff: three hand-offs each - the buffered path, and the ndjson
# path's `RailctlError` and `ValueError` endings. All six were wired and none
# was pinned; replacing every one with a no-op left the suite green.


def _restore(monkeypatch, tmp_path, fake_kwargs: dict[str, object], fmt: str):
    path = restore_tests.backup_file(tmp_path)
    restore_tests.install(
        monkeypatch, restore_tests.FakeRestoreStation(emit_events=[RETRIED], **fake_kwargs)
    )
    return restore_tests.invoke(path, "--yes", fmt=fmt)


@pytest.mark.parametrize("fmt", ["json", "ndjson"])
def test_restore_failure_keeps_the_station_events(monkeypatch, tmp_path, fmt):
    failing = {"write_errors": {4: DecoderNoAckError("CV4 write: no acknowledgement", cv=4)}}
    envelope = _stderr_envelope(_restore(monkeypatch, tmp_path, failing, fmt))
    assert envelope["code"] == "decoder_no_ack"
    assert "service.session_retried" in _names(envelope)


@pytest.mark.parametrize("fmt", ["json", "ndjson"])
def test_restore_usage_failure_keeps_the_station_events(monkeypatch, tmp_path, fmt):
    failing = {"write_errors": {4: ValueError("a value this command refuses")}}
    envelope = _stderr_envelope(_restore(monkeypatch, tmp_path, failing, fmt))
    assert envelope["code"] == "usage"
    assert "service.session_retried" in _names(envelope)


def _diff(monkeypatch, tmp_path, error: Exception, fmt: str):
    diff_tests.install(
        monkeypatch, diff_tests.FakeDiffStation(emit_events=[RETRIED], read_errors={31: error})
    )
    return diff_tests.invoke(str(diff_tests.file_a(tmp_path)), fmt=fmt)


@pytest.mark.parametrize("fmt", ["json", "ndjson"])
def test_diff_failure_keeps_the_station_events(monkeypatch, tmp_path, fmt):
    result = _diff(monkeypatch, tmp_path, DecoderNotRespondingError("no answer", cv=31), fmt)
    envelope = _stderr_envelope(result)
    assert envelope["code"] == "decoder_not_responding"
    assert _names(envelope) == ["service.session_retried"]


@pytest.mark.parametrize("fmt", ["json", "ndjson"])
def test_diff_usage_failure_keeps_the_station_events(monkeypatch, tmp_path, fmt):
    result = _diff(monkeypatch, tmp_path, ValueError("a value this command refuses"), fmt)
    envelope = _stderr_envelope(result)
    assert envelope["code"] == "usage"
    assert _names(envelope) == ["service.session_retried"]
