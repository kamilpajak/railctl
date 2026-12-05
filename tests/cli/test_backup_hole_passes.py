"""`backup` reads its unacknowledged CVs again before it calls them holes.

Measured on a PIKO decoder on this station (docs/probe-results.md, "A second
decoder reads half the time, in the vendor's own tool too"): about half of its
service-mode reads are not acknowledged, at random - two backups a day apart
had 13 and 14 holes out of 80, a different set each time. After the normal
collection the command therefore makes a bounded number of extra passes over
the CVs that ended `no_response` for want of an acknowledgement, and only
those. What is pinned here:

- the passes are bounded, stop when no hole is left, and can be turned off;
- nothing but a missing acknowledgement is asked again;
- a CV that never acknowledges (CV100 on the reference ZIMO) stays a hole and
  the run stays incomplete;
- every re-read is visible: on the row, in the stream, and in one warning;
- a leading CV that answers late is recorded, and what was decided without it
  is not quietly decided again.
"""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from railctl.backup import read_backup
from railctl.catalog import curated_cvs, load_catalog
from railctl.cli._meta import BACKUP_RETRY_PASSES_OPT, command_meta
from railctl.cli.commands.backup import (
    HOLE_PASSES,
    HOLE_PASSES_MAX,
    HOLES_RETRIED_EVENT,
    LATE_ANSWER_EVENT,
    SINGLETON_READS,
)
from railctl.cli.main import app
from railctl.errors import (
    NO_ACK_SOURCE_STATION,
    AbortedError,
    DecoderNoAckError,
    DecoderNotRespondingError,
    ShortCircuitError,
    StationBusyError,
    UnsupportedCommandError,
    exit_code_for,
)
from railctl.exit_codes import DOMAIN_FAILURE_EXIT_CODE, USAGE_EXIT_CODE
from railctl.station import CvReadOutcome, ProgMode
from railctl.station.types import INDEXED_CV_RANGE
from tests.cli import test_backup as backup_tests

runner = CliRunner()

CATALOG = load_catalog()
CURATED = curated_cvs(CATALOG, 0)
LEADING = (31, 32, 29, 8)
IDENTITY = (7, 8, 250, 251, 252, 253)
#: Three ordinary curated CVs: read in the second batch, in reach of every mode.
PLAIN = [cv for cv in CURATED if cv <= 255 and cv not in LEADING and cv not in IDENTITY]
A, B, C = PLAIN[0], PLAIN[1], PLAIN[2]
SPEED_TABLE_CVS = sorted(cv for cv, entry in CATALOG.items() if entry.needs_speed_table)

#: The batches of an undisturbed run: the identity CVs, then the rest.
NORMAL_BATCHES = 2


@pytest.fixture(autouse=True)
def _isolated_environment(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for key in ("RAILCTL_TARGET", "RAILCTL_ADDRESS", "RAILCTL_VERBOSE", "RAILCTL_FORMAT"):
        monkeypatch.setenv(key, "")
        monkeypatch.delenv(key)


def _no_ack(cv: int, **details: object) -> DecoderNoAckError:
    return DecoderNoAckError(
        f"CV{cv}: no acknowledgement", cv=cv, details=details, source=NO_ACK_SOURCE_STATION
    )


def _misses(cv: int, count: int) -> list[Exception]:
    return [_no_ack(cv) for _ in range(count)]


class HoleStation(backup_tests.FakeBackupStation):
    """Each read fails as many times as its script is long, then answers.

    `batch_script` is consumed by `cv_read_many`, `singleton_script` by
    `cv_read`; `read_errors` on the base fake fails forever, which is the
    CV100 case."""

    def __init__(
        self,
        *,
        batch_script: dict[int, list[Exception]] | None = None,
        singleton_script: dict[int, list[Exception]] | None = None,
        **kwargs,
    ) -> None:
        super().__init__(**kwargs)
        self.batch_script = {cv: list(errors) for cv, errors in (batch_script or {}).items()}
        self.singleton_script = {
            cv: list(errors) for cv, errors in (singleton_script or {}).items()
        }

    def cv_read(self, cv, *, address=None, mode=ProgMode.SERVICE, page=None):
        pending = self.singleton_script.get(cv)
        if pending:
            self.singleton_calls.append({"cv": cv, "address": address, "mode": mode})
            raise pending.pop(0)
        return super().cv_read(cv, address=address, mode=mode, page=page)

    def cv_read_many(self, specs, *, address=None, mode=ProgMode.SERVICE, on_progress=None):
        self.batch_calls.append({"specs": list(specs), "address": address, "mode": mode})
        outcomes = []
        for index, spec in enumerate(specs):
            if self.interrupt_after is not None and self.reads_done >= self.interrupt_after:
                raise KeyboardInterrupt
            pending = self.batch_script.get(spec.cv)
            error = pending.pop(0) if pending else self.read_errors.get(spec.cv)
            if error is not None:
                outcome = CvReadOutcome(spec=spec, result=None, error=error)
            else:
                outcome = CvReadOutcome(spec=spec, result=self._result(spec.cv, mode), error=None)
            self.reads_done += 1
            if on_progress is not None:
                on_progress((index, len(specs), outcome))
            outcomes.append(outcome)
        return outcomes


def _run_json(tmp_path, *extra: str):
    out = tmp_path / "backup.json"
    result = runner.invoke(
        app, ["backup", "--address", "3", "--out", str(out), "--format", "json", *extra]
    )
    return result, out


def _run_ndjson(tmp_path, *extra: str):
    out = tmp_path / "backup.json"
    result = runner.invoke(
        app, ["backup", "--address", "3", "--out", str(out), "--format", "ndjson", *extra]
    )
    return result, out


def _envelope(result) -> dict[str, object]:
    return json.loads(result.stdout)


def _warnings(result, name: str) -> list[dict[str, object]]:
    return [w for w in _envelope(result)["warnings"] if w["name"] == name]


def _rows(result) -> dict[int, dict[str, object]]:
    return {row["cv"]: row for row in _envelope(result)["result"]["cvs"]}


def _pass_batches(fake) -> list[list[int]]:
    """What each extra pass asked `cv_read_many` for, in order."""
    return [[spec.cv for spec in call["specs"]] for call in fake.batch_calls[NORMAL_BATCHES:]]


def _batch_asks(fake, cv: int) -> int:
    return sum(1 for call in fake.batch_calls for spec in call["specs"] if spec.cv == cv)


# -- the pass -----------------------------------------------------------------


def test_a_cv_that_answers_on_the_first_extra_pass_is_filled_in(monkeypatch, tmp_path):
    fake = backup_tests._install(monkeypatch, HoleStation(batch_script={A: _misses(A, 1)}))
    result, out = _run_json(tmp_path)
    assert result.exit_code == 0, result.stderr
    assert _pass_batches(fake) == [[A]]
    document = read_backup(out)
    assert document.summary["complete"] is True
    rows = {record.cv: record for record in document.cvs}
    assert rows[A].value == backup_tests.DEFAULT_VALUE
    assert _envelope(result)["ok"] is True
    (warning,) = _warnings(result, HOLES_RETRIED_EVENT)
    assert warning["details"] == {
        "passes": 1,
        "max_passes": HOLE_PASSES,
        "retried": [A],
        "filled": [{"cv": A, "pass": 1, "attempts": 2}],
        "unanswered": [],
    }
    assert f"CV{A}" in warning["message"]
    assert _warnings(result, "backup.incomplete") == []


def test_the_default_number_of_passes_is_small_and_published():
    """Two, so that an ordinary CV is asked as often as a leading one."""
    assert 1 <= HOLE_PASSES <= HOLE_PASSES_MAX
    assert 1 + HOLE_PASSES == SINGLETON_READS
    assert BACKUP_RETRY_PASSES_OPT.default == HOLE_PASSES
    assert BACKUP_RETRY_PASSES_OPT in command_meta("backup").options


def test_each_pass_asks_only_for_what_is_still_a_hole(monkeypatch, tmp_path):
    fake = backup_tests._install(
        monkeypatch,
        HoleStation(batch_script={A: _misses(A, 1), B: _misses(B, 2), C: _misses(C, 1)}),
    )
    result, out = _run_json(tmp_path)
    assert result.exit_code == 0, result.stderr
    assert _pass_batches(fake) == [sorted([A, B, C]), [B]]
    assert read_backup(out).summary["complete"] is True
    (warning,) = _warnings(result, HOLES_RETRIED_EVENT)
    assert warning["details"]["passes"] == 2
    assert warning["details"]["retried"] == sorted([A, B, C])
    assert warning["details"]["filled"] == [
        {"cv": cv, "pass": 2 if cv == B else 1, "attempts": 3 if cv == B else 2}
        for cv in sorted([A, B, C])
    ]


def test_a_run_without_holes_makes_no_pass_and_says_nothing(monkeypatch, tmp_path):
    fake = backup_tests._install(monkeypatch, HoleStation())
    result, _ = _run_json(tmp_path)
    assert result.exit_code == 0, result.stderr
    assert _pass_batches(fake) == []
    assert _envelope(result)["warnings"] == []


# -- a CV that never acknowledges ----------------------------------------------


def test_a_cv_that_never_acknowledges_stays_a_hole_after_a_bounded_number_of_asks(
    monkeypatch, tmp_path
):
    """CV100 on the reference ZIMO: `61 13` every time, in any session."""
    fake = backup_tests._install(monkeypatch, HoleStation(read_errors={A: _no_ack(A)}))
    result, out = _run_json(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE, result.stderr
    assert _batch_asks(fake, A) == 1 + HOLE_PASSES
    assert _pass_batches(fake) == [[A]] * HOLE_PASSES
    document = read_backup(out)
    assert document.summary["complete"] is False
    assert document.summary["no_response"] == 1
    row = _rows(result)[A]
    assert row["status"] == "no_response"
    assert "value" not in row
    (warning,) = _warnings(result, HOLES_RETRIED_EVENT)
    assert warning["details"] == {
        "passes": HOLE_PASSES,
        "max_passes": HOLE_PASSES,
        "retried": [A],
        "filled": [],
        "unanswered": [{"cv": A, "attempts": 1 + HOLE_PASSES}],
    }
    assert "unknown, not absent" in warning["message"]
    (incomplete,) = _warnings(result, "backup.incomplete")
    assert incomplete["details"]["no_response"] == [A]


def test_the_count_adds_the_sessions_the_station_layer_ran_inside_a_read(monkeypatch, tmp_path):
    fake = backup_tests._install(
        monkeypatch,
        HoleStation(batch_script={A: [_no_ack(A), _no_ack(A, attempts=2)]}),
    )
    result, _ = _run_json(tmp_path)
    assert _batch_asks(fake, A) == 3
    (warning,) = _warnings(result, HOLES_RETRIED_EVENT)
    assert warning["details"]["filled"] == [{"cv": A, "pass": 2, "attempts": 4}]


# -- what is not asked again ----------------------------------------------------


def test_total_silence_is_not_a_missing_acknowledgement_and_is_not_asked_again(
    monkeypatch, tmp_path
):
    fake = backup_tests._install(
        monkeypatch, HoleStation(read_errors={A: DecoderNotRespondingError("nothing")})
    )
    result, _ = _run_json(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE
    assert _rows(result)[A]["status"] == "no_response"
    assert _pass_batches(fake) == []
    assert _warnings(result, HOLES_RETRIED_EVENT) == []


def test_a_refused_read_is_an_error_row_and_is_not_asked_again(monkeypatch, tmp_path):
    fake = backup_tests._install(
        monkeypatch, HoleStation(read_errors={A: UnsupportedCommandError("61 82")})
    )
    result, _ = _run_json(tmp_path)
    assert _rows(result)[A]["status"] == "error"
    assert _pass_batches(fake) == []


def test_a_skipped_cv_is_not_read_by_a_pass(monkeypatch, tmp_path):
    """Out of the mode's reach: a recorded decision, and it stays one."""
    assert backup_tests.OVER_BOUND
    fake = backup_tests._install(monkeypatch, HoleStation(batch_script={A: _misses(A, 1)}))
    result, _ = _run_json(tmp_path)
    assert _pass_batches(fake) == [[A]]
    rows = _rows(result)
    assert all(rows[cv]["status"] == "skipped" for cv in backup_tests.OVER_BOUND)


def test_the_cvs_of_an_unknown_page_stay_unread_and_the_selector_is_not_asked_again(
    monkeypatch, tmp_path
):
    """CV31 silent: the page is unknown and the indexed CVs are skipped. A late
    CV31 could only flip the file to "complete" with those CVs still unread, and
    it cannot ride in a group - so the selectors keep their own retries only."""
    fake = backup_tests._install(
        monkeypatch,
        HoleStation(
            capabilities=backup_tests.EXT_CAPS,
            read_errors={31: _no_ack(31)},
            batch_script={A: _misses(A, 1)},
        ),
    )
    result, out = _run_json(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE, result.stderr
    assert [call["cv"] for call in fake.singleton_calls].count(31) == SINGLETON_READS
    assert _pass_batches(fake) == [[A]]
    assert not [cv for cv in backup_tests._asked_cvs(fake) if cv in INDEXED_CV_RANGE]
    assert read_backup(out).page_known is False
    assert _rows(result)[31]["status"] == "no_response"
    (warning,) = _warnings(result, HOLES_RETRIED_EVENT)
    assert warning["details"]["retried"] == [A]


# -- the option -----------------------------------------------------------------


def test_zero_passes_turns_it_off(monkeypatch, tmp_path):
    fake = backup_tests._install(monkeypatch, HoleStation(batch_script={A: _misses(A, 1)}))
    result, _ = _run_json(tmp_path, "--retry-passes", "0")
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE
    assert _pass_batches(fake) == []
    assert _rows(result)[A]["status"] == "no_response"
    assert _warnings(result, HOLES_RETRIED_EVENT) == []


def test_the_option_raises_the_bound(monkeypatch, tmp_path):
    asks = HOLE_PASSES_MAX
    fake = backup_tests._install(monkeypatch, HoleStation(batch_script={A: _misses(A, asks)}))
    result, _ = _run_json(tmp_path, "--retry-passes", str(HOLE_PASSES_MAX))
    assert result.exit_code == 0, result.stderr
    assert _batch_asks(fake, A) == asks + 1
    (warning,) = _warnings(result, HOLES_RETRIED_EVENT)
    assert warning["details"]["max_passes"] == HOLE_PASSES_MAX
    assert warning["details"]["passes"] == HOLE_PASSES_MAX


@pytest.mark.parametrize("value", [-1, HOLE_PASSES_MAX + 1])
def test_a_number_of_passes_outside_the_bound_is_refused_before_the_port_opens(
    monkeypatch, tmp_path, value
):
    backup_tests._boom_open(monkeypatch)
    result, out = _run_json(tmp_path, f"--retry-passes={value}")
    assert result.exit_code == USAGE_EXIT_CODE
    envelope = backup_tests._stderr_envelope(result)
    assert envelope["code"] == "usage"
    assert envelope["details"]["reason"] == "retry_passes_out_of_range"
    assert not out.exists()
    (suggestion,) = envelope["suggestions"]
    assert "--retry-passes" not in suggestion


def test_a_typed_number_of_passes_survives_into_a_suggested_retry(monkeypatch, tmp_path):
    """The overwrite refusal republishes the invocation; dropping the flag
    would hand back a command that does something else."""
    backup_tests._boom_open(monkeypatch)
    out = tmp_path / "backup.json"
    out.write_text("{}", encoding="utf-8")
    result, _ = _run_json(tmp_path, "--retry-passes", "1")
    assert result.exit_code == USAGE_EXIT_CODE
    (suggestion,) = backup_tests._stderr_envelope(result)["suggestions"]
    position = suggestion.index("--retry-passes")
    assert suggestion[position + 1] == "1"


def test_the_help_text_says_how_a_stream_row_is_superseded():
    """`railctl schema` publishes option help; that is where the rule lives."""
    text = BACKUP_RETRY_PASSES_OPT.help
    assert "ndjson" in text
    assert "last cv line" in text
    assert HOLES_RETRIED_EVENT in text
    assert "0 turns" in text


# -- the main track -------------------------------------------------------------


def test_a_main_track_backup_makes_no_extra_pass(monkeypatch, tmp_path):
    """POM makes its own attempts inside every read, and the failure these
    passes answer was measured on the programming track."""
    fake = backup_tests._install(
        monkeypatch,
        HoleStation(
            capabilities=backup_tests.POM_YES_CAPS, read_errors={A: _no_ack(A, attempts=3)}
        ),
    )
    result, _ = _run_json(tmp_path, "--mode", "pom")
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE, result.stderr
    assert _pass_batches(fake) == []
    assert _rows(result)[A]["status"] == "no_response"
    assert _warnings(result, HOLES_RETRIED_EVENT) == []


# -- the stream -------------------------------------------------------------------


def test_ndjson_supersedes_a_row_with_a_later_cv_line_for_the_same_cv(monkeypatch, tmp_path):
    backup_tests._install(
        monkeypatch, HoleStation(batch_script={A: _misses(A, 1), B: _misses(B, 2)})
    )
    result, out = _run_ndjson(tmp_path)
    assert result.exit_code == 0, result.stderr
    lines = backup_tests._ndjson_lines(result.stdout)
    assert [line["sequence"] for line in lines] == list(range(len(lines)))
    (start,) = [line for line in lines if line["type"] == "start"]
    cv_lines = [line for line in lines if line["type"] == "cv"]
    # The first pass of the stream is what it always was: one line per planned CV.
    first = [line for line in cv_lines if "pass" not in line]
    assert len(first) == start["total"]
    assert len({line["cv"] for line in first}) == start["total"]
    for_a = [line for line in cv_lines if line["cv"] == A]
    assert [line["status"] for line in for_a] == ["no_response", "ok"]
    assert "pass" not in for_a[0]
    assert for_a[1]["pass"] == 1
    assert for_a[1]["attempts"] == 2
    assert for_a[1]["value"] == backup_tests.DEFAULT_VALUE
    for_b = [line for line in cv_lines if line["cv"] == B]
    assert [(line["status"], line.get("pass"), line.get("attempts")) for line in for_b] == [
        ("no_response", None, None),
        ("no_response", 1, 2),
        ("ok", 2, 3),
    ]
    # Read in order, last line per CV wins - and that is what the file holds.
    last = {line["cv"]: line for line in cv_lines}
    on_disk = {record.cv: record for record in read_backup(out).cvs}
    assert {cv: line["status"] for cv, line in last.items()} == {
        cv: record.status.value for cv, record in on_disk.items()
    }
    # The warning is an event after the rows it summarises and before the summary.
    (event,) = [line for line in lines if line.get("name") == HOLES_RETRIED_EVENT]
    assert event["sequence"] > for_b[-1]["sequence"]
    summary = lines[-1]
    assert summary["type"] == "summary"
    assert summary["no_response"] == 0
    assert summary["ok"] + summary["skipped"] == summary["requested"] == start["total"]
    assert summary["complete"] is True
    assert summary["exit_code"] == 0


def test_ndjson_of_a_cv_that_never_answers_ends_incomplete_as_before(monkeypatch, tmp_path):
    backup_tests._install(monkeypatch, HoleStation(read_errors={A: _no_ack(A)}))
    result, _ = _run_ndjson(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE
    lines = backup_tests._ndjson_lines(result.stdout)
    for_a = [line for line in lines if line["type"] == "cv" and line["cv"] == A]
    assert [line["status"] for line in for_a] == ["no_response"] * (1 + HOLE_PASSES)
    assert for_a[-1]["attempts"] == 1 + HOLE_PASSES
    assert lines[-1]["no_response"] == 1
    assert lines[-1]["complete"] is False
    assert lines[-1]["exit_code"] == DOMAIN_FAILURE_EXIT_CODE
    envelope = backup_tests._stderr_envelope(result)
    assert envelope["code"] == "backup_incomplete"
    assert HOLES_RETRIED_EVENT in [w["name"] for w in envelope["warnings"]]


def test_the_human_row_of_a_filled_cv_says_how_many_reads_it_took(monkeypatch, tmp_path):
    backup_tests._install(monkeypatch, HoleStation(batch_script={A: _misses(A, 1)}))
    out = tmp_path / "backup.json"
    result = runner.invoke(app, ["backup", "--address", "3", "--out", str(out)])
    assert result.exit_code == 0, result.stderr
    (line,) = [line for line in result.stdout.splitlines() if line.startswith(f"CV{A} ")]
    assert line.endswith("[2 attempts]")
    assert f"warning: {HOLES_RETRIED_EVENT}" in result.stdout


def test_the_file_format_gains_nothing(monkeypatch, tmp_path):
    """`attempts` and `pass` are stream-side; a row in the file is what it was."""
    backup_tests._install(monkeypatch, HoleStation(batch_script={A: _misses(A, 1)}))
    _, out = _run_json(tmp_path)
    (row,) = [row for row in json.loads(out.read_text(encoding="utf-8"))["cvs"] if row["cv"] == A]
    assert set(row) == {"cv", "name", "status", "source", "value"}


# -- a pass that meets something else ---------------------------------------------


def test_a_pass_that_meets_another_failure_stops_and_keeps_the_row_as_it_was(monkeypatch, tmp_path):
    fake = backup_tests._install(
        monkeypatch,
        HoleStation(batch_script={A: [_no_ack(A), ShortCircuitError("short")], B: _misses(B, 2)}),
    )
    result, _ = _run_json(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE
    # One pass, not two: a short circuit is about the bench, not about one CV.
    assert _pass_batches(fake) == [sorted([A, B])]
    rows = _rows(result)
    assert rows[A]["status"] == "no_response"
    assert rows[B]["status"] == "no_response"
    (warning,) = _warnings(result, HOLES_RETRIED_EVENT)
    assert warning["details"]["stopped"] == "short_circuit"
    assert warning["details"]["failed"] == [{"cv": A, "code": "short_circuit"}]
    assert warning["details"]["filled"] == []
    assert warning["details"]["unanswered"] == [
        {"cv": cv, "attempts": 1 if cv == A else 2} for cv in sorted([A, B])
    ]
    assert "short_circuit" in warning["message"]


def test_a_cv_no_pass_reached_keeps_its_row(monkeypatch, tmp_path):
    """The batch ended ahead of it: neither a result nor an error. That is not
    a second silence, and the count on the row must not say it was."""

    class EndsEarly(HoleStation):
        def cv_read_many(self, specs, *, address=None, mode=ProgMode.SERVICE, on_progress=None):
            if len(self.batch_calls) < NORMAL_BATCHES:
                return super().cv_read_many(
                    specs, address=address, mode=mode, on_progress=on_progress
                )
            self.batch_calls.append({"specs": list(specs), "address": address, "mode": mode})
            outcomes = [CvReadOutcome(spec=spec, result=None, error=None) for spec in specs]
            for index, outcome in enumerate(outcomes):
                on_progress((index, len(outcomes), outcome))
            return outcomes

    fake = backup_tests._install(monkeypatch, EndsEarly(batch_script={A: _misses(A, 1)}))
    result, _ = _run_json(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE
    assert _pass_batches(fake) == [[A]]
    row = _rows(result)[A]
    assert row["status"] == "no_response"
    assert "not attempted" not in row["detail"]
    (warning,) = _warnings(result, HOLES_RETRIED_EVENT)
    assert warning["details"]["stopped"] == "not_attempted"
    assert warning["details"]["unanswered"] == [{"cv": A, "attempts": 1}]


def test_a_pass_that_raises_does_not_cost_the_file(monkeypatch, tmp_path):
    """The collection is done by then. A busy station on an EXTRA read ends the
    passes; it must not turn a delivered backup into an error with no file."""

    class RaisesOnAPass(HoleStation):
        def cv_read_many(self, specs, *, address=None, mode=ProgMode.SERVICE, on_progress=None):
            if len(self.batch_calls) >= NORMAL_BATCHES:
                self.batch_calls.append({"specs": list(specs), "address": address, "mode": mode})
                raise StationBusyError("busy")
            return super().cv_read_many(specs, address=address, mode=mode, on_progress=on_progress)

    fake = backup_tests._install(monkeypatch, RaisesOnAPass(batch_script={A: _misses(A, 1)}))
    result, out = _run_json(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE, result.stderr
    assert _pass_batches(fake) == [[A]]
    document = read_backup(out)
    assert document.interrupted is False
    assert document.summary["no_response"] == 1
    assert _envelope(result)["result"]["path"] == str(out)
    (warning,) = _warnings(result, HOLES_RETRIED_EVENT)
    assert warning["details"]["stopped"] == "station_busy"
    assert warning["details"]["unanswered"] == [{"cv": A, "attempts": 1}]
    assert "failed" not in warning["details"]


def test_an_interrupt_during_a_pass_still_leaves_the_partial_file(monkeypatch, tmp_path):
    batch_reads = len(
        [cv for cv in CURATED if cv not in LEADING and cv not in backup_tests.OVER_BOUND]
    )
    backup_tests._install(
        monkeypatch,
        HoleStation(batch_script={A: _misses(A, 2)}, interrupt_after=batch_reads),
    )
    result, out = _run_json(tmp_path)
    assert result.exit_code == exit_code_for(AbortedError.__new__(AbortedError))
    document = read_backup(out)
    assert document.interrupted is True
    rows = {record.cv: record for record in document.cvs}
    assert rows[A].status.value == "no_response"
    assert document.summary["requested"] == len(CURATED)
    envelope = backup_tests._stderr_envelope(result)
    (warning,) = [w for w in envelope["warnings"] if w["name"] == HOLES_RETRIED_EVENT]
    assert warning["details"]["stopped"] == "aborted"


# -- a sweep ----------------------------------------------------------------------


def test_a_sweep_gets_the_passes_and_its_counter_does_not_run_past_the_total(monkeypatch, tmp_path):
    fake = backup_tests._install(monkeypatch, HoleStation(batch_script={A: _misses(A, 1)}))
    out = tmp_path / "sweep.json"
    result = runner.invoke(app, ["backup", "--address", "3", "--out", str(out), "--all", "--yes"])
    assert result.exit_code == 0, result.stderr
    assert _pass_batches(fake) == [[A]]
    total = read_backup(out).summary["requested"]
    (done,) = [line for line in result.stderr.splitlines() if " CVs read in " in line]
    assert done.startswith(f"sweep: {total} of {total} CVs read in ")


def test_the_sweep_question_says_the_passes_can_lengthen_it(monkeypatch, tmp_path):
    backup_tests._install(monkeypatch, HoleStation())
    out = tmp_path / "sweep.json"
    asked = runner.invoke(
        app,
        [
            "backup",
            "--address",
            "3",
            "--out",
            str(out),
            "--all",
            "--non-interactive",
            "--format",
            "json",
        ],
    )
    asked_envelope = backup_tests._stderr_envelope(asked)
    assert asked_envelope["code"] == "confirmation_required"
    assert "--retry-passes" in asked_envelope["message"]
    off = runner.invoke(
        app,
        [
            "backup",
            "--address",
            "3",
            "--out",
            str(out),
            "--all",
            "--non-interactive",
            "--retry-passes",
            "0",
            "--format",
            "json",
        ],
    )
    off_envelope = backup_tests._stderr_envelope(off)
    assert off_envelope["code"] == "confirmation_required"
    assert "read again" not in off_envelope["message"]


# -- a leading CV that answers late -------------------------------------------------


def test_cv8_answering_on_a_pass_is_recorded_and_the_names_are_not_redone(monkeypatch, tmp_path):
    """CV8 decides the catalog. It stayed silent through its own retries, so
    the run named its rows for an unknown maker - and a late 145 does not go
    back and rename half a file. The value is recorded and the warning says
    what was decided without it."""
    fake = backup_tests._install(
        monkeypatch, HoleStation(singleton_script={8: _misses(8, SINGLETON_READS)})
    )
    result, out = _run_json(tmp_path)
    assert result.exit_code == 0, result.stderr
    assert _pass_batches(fake) == [[8]]
    document = read_backup(out)
    rows = {record.cv: record for record in document.cvs}
    assert rows[8].value == backup_tests.ZIMO
    # Decided without it, and left as decided.
    assert document.catalog["family"] == "unknown"
    assert rows[250].source == "sweep"
    assert rows[250].name == "cv0250"
    # Measured, and so stated: the decoder block is built from the rows.
    assert document.decoder["manufacturer_id"] == backup_tests.ZIMO
    (late,) = _warnings(result, LATE_ANSWER_EVENT)
    assert late["details"] == {
        "answers": [{"cv": 8, "value": backup_tests.ZIMO, "pass": 1, "decided": "catalog"}]
    }
    assert "back the decoder up again" in late["message"]
    (withheld,) = _warnings(result, "backup.vendor_catalog_withheld")
    assert withheld["details"]["manufacturer_id"] is None
    assert withheld["details"]["late_manufacturer_id"] == backup_tests.ZIMO
    assert "did not answer, so who made" not in withheld["message"]
    assert "later pass" in withheld["message"]
    (retried,) = _warnings(result, HOLES_RETRIED_EVENT)
    assert retried["details"]["filled"] == [{"cv": 8, "pass": 1, "attempts": SINGLETON_READS + 1}]


def test_cv8_still_silent_after_the_passes_reads_as_it_did_before(monkeypatch, tmp_path):
    backup_tests._install(monkeypatch, HoleStation(read_errors={8: _no_ack(8)}))
    result, out = _run_json(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE
    assert "manufacturer_id" not in read_backup(out).decoder
    (withheld,) = _warnings(result, "backup.vendor_catalog_withheld")
    assert "late_manufacturer_id" not in withheld["details"]
    assert "CV8 did not answer" in withheld["message"]
    assert _warnings(result, LATE_ANSWER_EVENT) == []
    (retried,) = _warnings(result, HOLES_RETRIED_EVENT)
    assert retried["details"]["unanswered"] == [
        {"cv": 8, "attempts": SINGLETON_READS + HOLE_PASSES}
    ]


def test_cv29_answering_on_a_pass_leaves_the_speed_table_rows_in_the_file(monkeypatch, tmp_path):
    assert SPEED_TABLE_CVS
    fake = backup_tests._install(
        monkeypatch, HoleStation(singleton_script={29: _misses(29, SINGLETON_READS)})
    )
    result, out = _run_json(tmp_path)
    assert result.exit_code == 0, result.stderr
    assert _pass_batches(fake) == [[29]]
    document = read_backup(out)
    rows = {record.cv: record for record in document.cvs}
    assert rows[29].value == 0
    assert all(rows[cv].status.value == "ok" for cv in SPEED_TABLE_CVS)
    assert document.speed_table_included is True
    (late,) = _warnings(result, LATE_ANSWER_EVENT)
    assert late["details"] == {
        "answers": [{"cv": 29, "value": 0, "pass": 1, "decided": "speed_table"}]
    }
    assert _warnings(result, "backup.cv29_unknown")


def test_a_sweeps_late_cv29_decided_nothing_and_gets_no_such_warning(monkeypatch, tmp_path):
    backup_tests._install(
        monkeypatch, HoleStation(singleton_script={29: _misses(29, SINGLETON_READS)})
    )
    result, _ = _run_json(tmp_path, "--all", "--yes")
    assert _rows(result)[29]["status"] == "ok"
    assert _warnings(result, LATE_ANSWER_EVENT) == []
