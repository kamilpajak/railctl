"""`backup` reads its unacknowledged CVs again before it calls them holes.

Measured on one PIKO decoder on this station (docs/probe-results.md,
"A backup with extra passes read all 80"): two backups of its 80 curated CVs
left 13 and 14 rows unacknowledged,
about one in six, and five CVs were holes in both. Of the two runs made with
extra passes, one filled its 12 holes in four passes, its third filling
nothing, and the other its 15 in exactly two. After the normal collection the command therefore makes a bounded
number of extra passes over the CVs that ended `no_response` for want of an
acknowledgement, and only those. What is pinned here:

- the passes are bounded, stop when no hole is left, and can be turned off;
- nothing but a missing acknowledgement is asked again;
- a CV that never acknowledges (CV100 on the reference ZIMO) stays a hole and
  the run stays incomplete;
- every re-read is visible: on the row, in the file, in the stream (as a line
  type of its own) and in one warning;
- CV29 and CV8 get more leading reads than the selectors, and when one still
  answers only on a pass it is recorded, what was decided without it is not
  quietly decided again, and the file is not complete.
"""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from railctl.backup import (
    CAVEAT_PLANNED_WITHOUT_CV29,
    CAVEAT_PLANNED_WITHOUT_MANUFACTURER,
    CAVEAT_ZERO_IS_NOT_PROOF,
    read_backup,
)
from railctl.backup.plan import plan_restore
from railctl.catalog import catalog_for, curated_cvs, load_catalog, zimo_specific_cvs
from railctl.cli._meta import BACKUP_RETRY_PASSES_OPT, command_meta
from railctl.cli.commands.backup import (
    HOLE_PASSES,
    HOLE_PASSES_MAX,
    HOLES_RETRIED_EVENT,
    LATE_ANSWER_EVENT,
    PLAN_SINGLETON_READS,
    REREAD_LINE,
    SINGLETON_READS,
    SINGLETON_RETRIED_EVENT,
    STOPPED_NOTHING_ANSWERED,
)
from railctl.cli.commands.restore import REASON_IDENTITY_UNVERIFIABLE
from railctl.cli.main import app
from railctl.errors import (
    NO_ACK_SOURCE_STATION,
    AbortedError,
    DecoderNoAckError,
    DecoderNotRespondingError,
    LinkTimeout,
    RestoreFileIncompleteError,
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

    def cv_read_many(self, specs, *, address=None, mode=ProgMode.AUTO, on_progress=None):
        # AUTO by default, as on the real facade: a caller that forgets to
        # name its mode must be seen to have forgotten.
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
    # The WHOLE list: an ordinary CV decided nothing, so no warning may claim
    # that something was decided without it.
    assert [w["name"] for w in _envelope(result)["warnings"]] == [HOLES_RETRIED_EVENT]
    # Asked the way the collection asks: the programming track, no address.
    (pass_call,) = fake.batch_calls[NORMAL_BATCHES:]
    assert pass_call["mode"] is ProgMode.SERVICE
    assert pass_call["address"] is None


def test_the_default_number_of_passes_is_small_and_published():
    assert 1 <= HOLE_PASSES <= HOLE_PASSES_MAX
    assert BACKUP_RETRY_PASSES_OPT.default == HOLE_PASSES
    assert BACKUP_RETRY_PASSES_OPT in command_meta("backup").options
    # The values CHANGELOG and the help state, not only their relation.
    assert (HOLE_PASSES, HOLE_PASSES_MAX) == (4, 5)
    assert f"0 to {HOLE_PASSES_MAX};" in BACKUP_RETRY_PASSES_OPT.help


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


def test_the_help_text_says_how_the_stream_reports_a_re_read():
    """`railctl schema` publishes option help; that is where the rule lives."""
    text = BACKUP_RETRY_PASSES_OPT.help
    assert "ndjson" in text
    assert REREAD_LINE in text
    # The two things a consumer needs: what counts, and what wins.
    assert "one cv line per planned CV" in text
    assert "last line of a CV" in text
    assert HOLES_RETRIED_EVENT in text
    assert LATE_ANSWER_EVENT in text
    assert "leaves the file incomplete" in text
    assert "0 turns" in text
    # The worst case, where the default-path user reads it.
    assert "passes + 1 times as long" in text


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


def _stream(result):
    lines = backup_tests._ndjson_lines(result.stdout)
    cv_lines = [line for line in lines if line["type"] == "cv"]
    rereads = [line for line in lines if line["type"] == REREAD_LINE]
    return lines, cv_lines, rereads


def test_ndjson_reports_a_re_read_as_its_own_line_type(monkeypatch, tmp_path):
    """`cv` lines stay what the design says they are: one per planned CV, the
    collection's own, so "the last `cv` line is the last completed CV" still
    holds and a consumer that appends them gets no duplicate. What an extra
    pass finds is a `cv_reread` line."""
    backup_tests._install(
        monkeypatch, HoleStation(batch_script={A: _misses(A, 1), B: _misses(B, 2)})
    )
    result, out = _run_ndjson(tmp_path)
    assert result.exit_code == 0, result.stderr
    lines, cv_lines, rereads = _stream(result)
    assert REREAD_LINE == "cv_reread"
    assert [line["sequence"] for line in lines] == list(range(len(lines)))
    (start,) = [line for line in lines if line["type"] == "start"]
    # Exactly `total` lines of the original type, each CV once, none marked.
    assert len(cv_lines) == start["total"]
    assert len({line["cv"] for line in cv_lines}) == start["total"]
    assert not [line for line in cv_lines if "pass" in line]
    by_cv = {line["cv"]: line for line in cv_lines}
    assert by_cv[A]["status"] == by_cv[B]["status"] == "no_response"
    # Every re-read is after every `cv` line: the collection ends, then the passes.
    assert min(line["sequence"] for line in rereads) > max(line["sequence"] for line in cv_lines)
    for_a = [line for line in rereads if line["cv"] == A]
    assert [(line["status"], line["pass"], line["attempts"]) for line in for_a] == [("ok", 1, 2)]
    assert for_a[0]["value"] == backup_tests.DEFAULT_VALUE
    assert for_a[0]["name"] == by_cv[A]["name"]
    for_b = [line for line in rereads if line["cv"] == B]
    assert [(line["status"], line["pass"], line["attempts"]) for line in for_b] == [
        ("no_response", 1, 2),
        ("ok", 2, 3),
    ]
    assert {line["cv"] for line in rereads} == {A, B}
    # The file's rows: the `cv` lines, with each CV's last re-read laid over them.
    final = {line["cv"]: line for line in [*cv_lines, *rereads]}
    on_disk = {record.cv: record for record in read_backup(out).cvs}
    assert {cv: (line["status"], line.get("value")) for cv, line in final.items()} == {
        cv: (record.status.value, record.value) for cv, record in on_disk.items()
    }
    # The warning is an event after the lines it summarises and before the summary.
    (event,) = [line for line in lines if line.get("name") == HOLES_RETRIED_EVENT]
    assert event["sequence"] > for_b[-1]["sequence"]
    summary = lines[-1]
    assert summary["type"] == "summary"
    # The summary counts the FINAL rows, so it can differ from a tally of `cv` lines.
    assert summary["no_response"] == 0
    assert summary["ok"] + summary["skipped"] == summary["requested"] == start["total"]
    assert summary["complete"] is True
    assert summary["exit_code"] == 0


def test_ndjson_of_a_cv_that_never_answers_ends_incomplete_as_before(monkeypatch, tmp_path):
    backup_tests._install(monkeypatch, HoleStation(read_errors={A: _no_ack(A)}))
    result, _ = _run_ndjson(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE
    lines, cv_lines, rereads = _stream(result)
    (first,) = [line for line in cv_lines if line["cv"] == A]
    assert first["status"] == "no_response"
    again = [line for line in rereads if line["cv"] == A]
    assert [(line["status"], line["pass"]) for line in again] == [
        ("no_response", number) for number in range(1, HOLE_PASSES + 1)
    ]
    assert again[-1]["attempts"] == 1 + HOLE_PASSES
    assert lines[-1]["no_response"] == 1
    assert lines[-1]["complete"] is False
    assert lines[-1]["exit_code"] == DOMAIN_FAILURE_EXIT_CODE
    envelope = backup_tests._stderr_envelope(result)
    assert envelope["code"] == "backup_incomplete"
    assert HOLES_RETRIED_EVENT in [w["name"] for w in envelope["warnings"]]


def test_a_stream_without_a_pass_has_no_line_of_the_new_type(monkeypatch, tmp_path):
    backup_tests._install(monkeypatch, HoleStation())
    result, _ = _run_ndjson(tmp_path)
    lines, _, rereads = _stream(result)
    assert rereads == []
    assert {line["type"] for line in lines} == {"start", "cv", "summary"}


def test_the_human_row_of_a_filled_cv_says_how_many_reads_it_took(monkeypatch, tmp_path):
    backup_tests._install(monkeypatch, HoleStation(batch_script={A: _misses(A, 1)}))
    out = tmp_path / "backup.json"
    result = runner.invoke(app, ["backup", "--address", "3", "--out", str(out)])
    assert result.exit_code == 0, result.stderr
    (line,) = [line for line in result.stdout.splitlines() if line.startswith(f"CV{A} ")]
    assert line.endswith("[2 attempts]")
    assert f"warning: {HOLES_RETRIED_EVENT}" in result.stdout


def _file_rows(out) -> dict[int, dict[str, object]]:
    return {row["cv"]: row for row in json.loads(out.read_text(encoding="utf-8"))["cvs"]}


def test_the_file_row_says_which_pass_accepted_a_value_and_after_how_many_reads(
    monkeypatch, tmp_path
):
    """Stream-only until now: the file could not tell a value read first time
    from one accepted on its third attempt, and it is the file that outlives
    the run."""
    backup_tests._install(
        monkeypatch, HoleStation(batch_script={A: _misses(A, 1), B: _misses(B, 2)})
    )
    result, out = _run_json(tmp_path)
    assert result.exit_code == 0, result.stderr
    rows = _file_rows(out)
    assert rows[A] == {
        "cv": A,
        "name": rows[A]["name"],
        "status": "ok",
        "value": backup_tests.DEFAULT_VALUE,
        "source": "catalog",
        "attempts": 2,
        "pass": 1,
    }
    assert (rows[B]["attempts"], rows[B]["pass"]) == (3, 2)
    # A value read first time carries neither key: the file of a run without
    # a single repeat is byte for byte what it was.
    assert set(rows[C]) == {"cv", "name", "status", "value", "source"}
    # And the reader hands it on, so `restore` and `diff` can see it.
    records = {record.cv: record for record in read_backup(out).cvs}
    assert (records[A].attempts, records[A].retry_pass) == (2, 1)
    assert (records[C].attempts, records[C].retry_pass) == (None, None)
    # The envelope's result IS the document, so it says the same.
    assert _rows(result)[A]["pass"] == 1


def test_the_file_row_of_a_cv_that_stayed_silent_carries_its_count_and_no_pass(
    monkeypatch, tmp_path
):
    backup_tests._install(monkeypatch, HoleStation(read_errors={A: _no_ack(A)}))
    _, out = _run_json(tmp_path)
    row = _file_rows(out)[A]
    assert row["status"] == "no_response"
    assert row["attempts"] == 1 + HOLE_PASSES
    # `pass` is the pass that ACCEPTED a value. This row has none.
    assert "pass" not in row


def test_the_file_row_of_a_leading_read_that_needed_several_sessions_says_so(monkeypatch, tmp_path):
    """Not a pass, but the same question: CV29 answered on its third session
    in the bench run, and the row should not read like a first-time value."""
    backup_tests._install(monkeypatch, HoleStation(singleton_script={29: _misses(29, 2)}))
    result, out = _run_json(tmp_path)
    assert result.exit_code == 0, result.stderr
    row = _file_rows(out)[29]
    assert row["attempts"] == 3
    assert "pass" not in row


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
    # A met a short, which is not a second silence: it is under `failed` only.
    # B was read again and again not acknowledged.
    assert warning["details"]["unanswered"] == [{"cv": B, "attempts": 2}]
    assert "not_reread" not in warning["details"]
    assert "short_circuit" in warning["message"]
    assert f"1 still did not (CV{B})" in warning["message"]
    assert f"1 met a different failure when read again (CV{A})" in warning["message"]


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
    # Nothing was sent for it, so it did not "still not answer".
    assert warning["details"]["unanswered"] == []
    assert warning["details"]["not_reread"] == [A]
    assert "still did not" not in warning["message"]
    assert f"1 was not read again (CV{A})" in warning["message"]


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
    assert warning["details"]["unanswered"] == []
    assert warning["details"]["not_reread"] == [A]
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
    stderr = result.stderr.splitlines()
    (done,) = [line for line in stderr if " CVs read in " in line]
    assert done.startswith(f"sweep: {total} of {total} CVs read in ")
    # `--yes` skipped the question that mentions the passes, so the run says it.
    (starting,) = [line for line in stderr if line.startswith("sweep: pass ")]
    assert starting.startswith(
        f"sweep: pass 1 of at most {HOLE_PASSES} over 1 unacknowledged CV, about "
    )
    assert starting.endswith(" more")
    assert stderr.index(starting) < stderr.index(done)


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
    # What the one measured sweep did, and no claim about what "most" CVs do.
    assert "1023 of 1024" in asked_envelope["message"]
    assert "most CV numbers" not in asked_envelope["message"]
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


def test_a_main_track_sweep_is_not_told_about_passes_it_will_not_get(monkeypatch, tmp_path):
    backup_tests._install(monkeypatch, HoleStation(capabilities=backup_tests.POM_YES_CAPS))
    asked = runner.invoke(
        app,
        [
            "backup",
            "--address",
            "3",
            "--out",
            str(tmp_path / "sweep.json"),
            "--all",
            "--mode",
            "pom",
            "--non-interactive",
            "--format",
            "json",
        ],
    )
    envelope = backup_tests._stderr_envelope(asked)
    assert envelope["code"] == "confirmation_required"
    assert "--retry-passes" not in envelope["message"]
    assert "read again" not in envelope["message"]


# -- the two leading reads the plan hangs on ----------------------------------------


def test_the_plan_reads_get_a_larger_bound_than_the_selectors():
    """In three backups of the decoder this exists for, CV8 was never
    acknowledged in its leading reads (one session, then three, then three);
    the one time it then answered it was the fourth read, in a shared
    session."""
    assert PLAN_SINGLETON_READS > SINGLETON_READS
    # The exact value is published: CHANGELOG and the design spec both say "up
    # to 6", so a change here is a change to both.
    assert PLAN_SINGLETON_READS == 6


def test_cv8_answering_on_its_fourth_session_is_in_time_for_the_plan(monkeypatch, tmp_path):
    """Three sessions were not enough on the bench, both times three were
    tried. A fourth one-CV session has never been run there; what is pinned is
    that IF it answers, it is still a leading read, so the catalog is chosen
    WITH the value and nothing is late."""
    fake = backup_tests._install(monkeypatch, HoleStation(singleton_script={8: _misses(8, 3)}))
    result, out = _run_json(tmp_path)
    assert result.exit_code == 0, result.stderr
    assert [call["cv"] for call in fake.singleton_calls].count(8) == 4
    assert _pass_batches(fake) == []
    document = read_backup(out)
    assert document.summary["complete"] is True
    assert document.catalog["family"] != "unknown"
    rows = {record.cv: record for record in document.cvs}
    assert rows[250].source == "catalog"
    assert _warnings(result, LATE_ANSWER_EVENT) == []
    assert _warnings(result, "backup.vendor_catalog_withheld") == []
    # Bounded and visible on the row, like every other repeated leading read.
    (retried,) = _warnings(result, SINGLETON_RETRIED_EVENT)
    assert retried["details"] == {"cv": 8, "attempts": 4, "answered": True}


def test_cv29_answering_on_its_fourth_session_still_chooses_the_set(monkeypatch, tmp_path):
    assert SPEED_TABLE_CVS
    fake = backup_tests._install(monkeypatch, HoleStation(singleton_script={29: _misses(29, 3)}))
    result, out = _run_json(tmp_path)
    assert result.exit_code == 0, result.stderr
    assert [call["cv"] for call in fake.singleton_calls].count(29) == 4
    document = read_backup(out)
    # CV29 = 0 on the fake: no speed table, and the plan knew it.
    assert document.speed_table_included is False
    assert not [record for record in document.cvs if record.cv in SPEED_TABLE_CVS]
    assert _warnings(result, "backup.cv29_unknown") == []
    assert _warnings(result, LATE_ANSWER_EVENT) == []


@pytest.mark.parametrize("cv", [29, 8])
def test_a_plan_read_that_never_answers_is_asked_a_bounded_number_of_times(
    monkeypatch, tmp_path, cv
):
    fake = backup_tests._install(monkeypatch, HoleStation(read_errors={cv: _no_ack(cv)}))
    result, _ = _run_json(tmp_path, "--retry-passes", "0")
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE
    assert [call["cv"] for call in fake.singleton_calls].count(cv) == PLAN_SINGLETON_READS
    (retried,) = _warnings(result, SINGLETON_RETRIED_EVENT)
    assert retried["details"] == {"cv": cv, "attempts": PLAN_SINGLETON_READS, "answered": False}


def test_the_selectors_keep_the_smaller_bound(monkeypatch, tmp_path):
    fake = backup_tests._install(monkeypatch, HoleStation(read_errors={32: _no_ack(32)}))
    _run_json(tmp_path, "--retry-passes", "0")
    assert [call["cv"] for call in fake.singleton_calls].count(32) == SINGLETON_READS


# -- a leading CV that answers late -------------------------------------------------
#
# With `PLAN_SINGLETON_READS` behind them these are the cases the larger bound
# did not catch. On the decoder this was written for a late CV8 was the normal
# path at three reads, so what such a run ends as is pinned on every channel.


def _late(cv: int, **kwargs) -> HoleStation:
    """A station whose `cv` stays silent through every leading read and
    answers on the first extra pass."""
    return HoleStation(singleton_script={cv: _misses(cv, PLAN_SINGLETON_READS)}, **kwargs)


def _caveat_codes(document) -> list[str]:
    return [caveat.code for caveat in document.caveats]


def test_cv8_answering_on_a_pass_is_recorded_and_the_names_are_not_redone(monkeypatch, tmp_path):
    """CV8 decides the catalog. It stayed silent through its own retries, so
    the run named its rows for an unknown maker - and a late 145 does not go
    back and rename half a file. The value is recorded and the warning says
    what was decided without it."""
    fake = backup_tests._install(monkeypatch, _late(8))
    result, out = _run_json(tmp_path)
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
        "answers": [
            {
                "cv": 8,
                "value": backup_tests.ZIMO,
                "pass": 1,
                "decided": "catalog",
                "caveat": CAVEAT_PLANNED_WITHOUT_MANUFACTURER,
            }
        ]
    }
    # The remedy is offered, not promised: on the bench CV8 missed its
    # leading reads in three backups of three.
    assert "back the decoder up again" not in late["message"]
    assert "A second backup" in late["message"]
    assert "may end the same way" in late["message"]
    (withheld,) = _warnings(result, "backup.vendor_catalog_withheld")
    assert withheld["details"]["manufacturer_id"] is None
    assert withheld["details"]["late_manufacturer_id"] == backup_tests.ZIMO
    assert "did not answer, so who made" not in withheld["message"]
    assert "later pass" in withheld["message"]
    (retried,) = _warnings(result, HOLES_RETRIED_EVENT)
    assert retried["details"]["filled"] == [
        {"cv": 8, "pass": 1, "attempts": PLAN_SINGLETON_READS + 1}
    ]
    # Past tense: this sentence is published although the row was filled later.
    (singleton,) = _warnings(result, SINGLETON_RETRIED_EVENT)
    assert singleton["message"].endswith("was recorded as no_response")
    assert "is recorded" not in singleton["message"]


def test_a_late_cv8_does_not_let_the_file_pass_as_a_complete_backup(monkeypatch, tmp_path):
    """Every row is `ok` and the file is still not a clean one: it was planned
    and named without the manufacturer. The run ends as any incomplete backup
    does, with a reason of its own, and the FILE says so by itself."""
    backup_tests._install(monkeypatch, _late(8))
    result, out = _run_json(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE, result.stderr
    envelope = _envelope(result)
    assert envelope["ok"] is False
    summary = envelope["result"]["summary"]
    assert (summary["no_response"], summary["error"]) == (0, 0)
    assert summary["ok"] + summary["skipped"] == summary["requested"]
    assert summary["complete"] is False
    (incomplete,) = _warnings(result, "backup.incomplete")
    assert incomplete["details"]["reasons"] == [CAVEAT_PLANNED_WITHOUT_MANUFACTURER]
    assert incomplete["details"]["no_response"] == []
    assert "CV8" in incomplete["message"]
    # No "0 of 80 CVs produced no value": that is not why.
    assert "produced no value" not in incomplete["message"]
    # The file alone, months later, with no run beside it.
    on_disk = json.loads(out.read_text(encoding="utf-8"))
    assert on_disk["summary"]["complete"] is False
    (caveat,) = on_disk["caveats"]
    assert caveat["code"] == CAVEAT_PLANNED_WITHOUT_MANUFACTURER
    assert "CV8" in caveat["message"]
    assert "extra pass" in caveat["message"]
    assert "may end the same way" in caveat["message"]
    document = read_backup(out)
    assert _caveat_codes(document) == [CAVEAT_PLANNED_WITHOUT_MANUFACTURER]
    assert document.incomplete_reasons == (CAVEAT_PLANNED_WITHOUT_MANUFACTURER,)


def test_a_late_cv29_does_not_let_the_file_pass_as_a_complete_backup(monkeypatch, tmp_path):
    assert SPEED_TABLE_CVS
    fake = backup_tests._install(monkeypatch, _late(29))
    result, out = _run_json(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE, result.stderr
    assert _pass_batches(fake) == [[29]]
    document = read_backup(out)
    rows = {record.cv: record for record in document.cvs}
    assert rows[29].value == 0
    assert all(rows[cv].status.value == "ok" for cv in SPEED_TABLE_CVS)
    assert document.speed_table_included is True
    assert document.summary["complete"] is False
    assert _caveat_codes(document) == [CAVEAT_PLANNED_WITHOUT_CV29]
    (late,) = _warnings(result, LATE_ANSWER_EVENT)
    assert late["details"] == {
        "answers": [
            {
                "cv": 29,
                "value": 0,
                "pass": 1,
                "decided": "speed_table",
                "caveat": CAVEAT_PLANNED_WITHOUT_CV29,
            }
        ]
    }
    # One envelope may not call CV29 both unknown and known: this notice is
    # published although the row was filled later, so it speaks of the
    # leading reads and of what was PLANNED, which stays true.
    (unknown,) = _warnings(result, "backup.cv29_unknown")
    assert "did not answer" not in unknown["message"]
    assert "not acknowledged in its leading reads" in unknown["message"]
    assert "planned without knowing" in unknown["message"]
    # On a ZIMO (the fake's default make) restore takes the file once allowed.
    assert "--allow-incomplete" in late["message"]
    assert "like any other row" in late["message"]
    (incomplete,) = _warnings(result, "backup.incomplete")
    assert incomplete["details"]["reasons"] == [CAVEAT_PLANNED_WITHOUT_CV29]


def test_a_late_leading_value_beside_a_real_hole_gives_both_reasons(monkeypatch, tmp_path):
    backup_tests._install(monkeypatch, _late(8, read_errors={A: _no_ack(A)}))
    result, _ = _run_json(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE
    (incomplete,) = _warnings(result, "backup.incomplete")
    assert incomplete["details"]["reasons"] == ["holes", CAVEAT_PLANNED_WITHOUT_MANUFACTURER]
    assert incomplete["details"]["no_response"] == [A]
    assert "produced no value" in incomplete["message"]
    assert "CV8" in incomplete["message"]


def test_an_ordinary_hole_reports_the_one_reason_it_always_had(monkeypatch, tmp_path):
    backup_tests._install(monkeypatch, HoleStation(read_errors={A: _no_ack(A)}))
    result, out = _run_json(tmp_path)
    (incomplete,) = _warnings(result, "backup.incomplete")
    assert incomplete["details"]["reasons"] == ["holes"]
    assert "caveats" not in json.loads(out.read_text(encoding="utf-8"))


def test_ndjson_ends_a_late_cv8_as_incomplete_with_the_reason(monkeypatch, tmp_path):
    backup_tests._install(monkeypatch, _late(8))
    result, _ = _run_ndjson(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE
    lines = backup_tests._ndjson_lines(result.stdout)
    summary = lines[-1]
    assert summary["type"] == "summary"
    assert summary["no_response"] == 0
    assert summary["complete"] is False
    assert summary["exit_code"] == DOMAIN_FAILURE_EXIT_CODE
    # stdout alone: `complete: false` beside zero holes would explain nothing.
    assert summary["reasons"] == [CAVEAT_PLANNED_WITHOUT_MANUFACTURER]
    envelope = backup_tests._stderr_envelope(result)
    assert envelope["code"] == "backup_incomplete"
    assert envelope["details"]["reasons"] == [CAVEAT_PLANNED_WITHOUT_MANUFACTURER]


def test_the_human_summary_of_a_late_cv8_says_why_it_is_not_complete(monkeypatch, tmp_path):
    backup_tests._install(monkeypatch, _late(8))
    out = tmp_path / "backup.json"
    result = runner.invoke(app, ["backup", "--address", "3", "--out", str(out)])
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE
    assert "complete: no" in result.stdout
    (why,) = [line for line in result.stdout.splitlines() if line.startswith("not complete: ")]
    assert "CV8" in why


def test_cv8_still_silent_after_the_passes_reads_as_it_did_before(monkeypatch, tmp_path):
    backup_tests._install(monkeypatch, HoleStation(read_errors={8: _no_ack(8)}))
    result, out = _run_json(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE
    document = read_backup(out)
    assert "manufacturer_id" not in document.decoder
    # A hole is a hole: the row says it, and no caveat is needed to.
    assert document.caveats == ()
    (withheld,) = _warnings(result, "backup.vendor_catalog_withheld")
    assert "late_manufacturer_id" not in withheld["details"]
    assert "CV8 did not answer" in withheld["message"]
    assert _warnings(result, LATE_ANSWER_EVENT) == []
    (retried,) = _warnings(result, HOLES_RETRIED_EVENT)
    assert retried["details"]["unanswered"] == [
        {"cv": 8, "attempts": PLAN_SINGLETON_READS + HOLE_PASSES}
    ]


def test_a_sweeps_late_cv29_decided_nothing_and_stays_complete(monkeypatch, tmp_path):
    """A sweep reads its whole range whatever CV29 says: nothing was planned
    without it, so there is nothing to caveat."""
    backup_tests._install(monkeypatch, _late(29))
    result, out = _run_json(tmp_path, "--all", "--yes")
    assert result.exit_code == 0, result.stderr
    assert _rows(result)[29]["status"] == "ok"
    assert _warnings(result, LATE_ANSWER_EVENT) == []
    document = read_backup(out)
    assert document.summary["complete"] is True
    assert _caveat_codes(document) == [CAVEAT_ZERO_IS_NOT_PROOF]


def test_a_sweeps_late_cv8_named_its_rows_without_it_and_is_not_complete(monkeypatch, tmp_path):
    backup_tests._install(monkeypatch, _late(8))
    result, out = _run_json(tmp_path, "--all", "--yes")
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE
    assert _caveat_codes(read_backup(out)) == [
        CAVEAT_ZERO_IS_NOT_PROOF,
        CAVEAT_PLANNED_WITHOUT_MANUFACTURER,
    ]


# -- review: wiring -------------------------------------------------------------------


def test_ndjson_honours_zero_passes(monkeypatch, tmp_path):
    fake = backup_tests._install(monkeypatch, HoleStation(batch_script={A: _misses(A, 1)}))
    result, _ = _run_ndjson(tmp_path, "--retry-passes", "0")
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE
    assert _pass_batches(fake) == []
    lines = backup_tests._ndjson_lines(result.stdout)
    assert not [line for line in lines if line["type"] == REREAD_LINE]
    assert not [line for line in lines if "pass" in line]
    assert not [line for line in lines if line.get("name") == HOLES_RETRIED_EVENT]
    assert lines[-1]["no_response"] == 1
    assert lines[-1]["complete"] is False


def test_ndjson_refuses_a_number_of_passes_outside_the_bound(monkeypatch, tmp_path):
    backup_tests._boom_open(monkeypatch)
    result, out = _run_ndjson(tmp_path, f"--retry-passes={HOLE_PASSES_MAX + 1}")
    assert result.exit_code == USAGE_EXIT_CODE
    assert result.stdout == ""
    envelope = backup_tests._stderr_envelope(result)
    assert envelope["details"]["reason"] == "retry_passes_out_of_range"
    assert envelope["details"]["maximum"] == HOLE_PASSES_MAX
    assert not out.exists()


def test_the_stdout_stream_refusal_keeps_a_typed_number_of_passes(monkeypatch):
    backup_tests._boom_open(monkeypatch)
    result = runner.invoke(
        app,
        ["backup", "--address", "3", "--out", "-", "--format", "ndjson", "--retry-passes", "1"],
    )
    assert result.exit_code == USAGE_EXIT_CODE
    keep_stream, keep_stdout = backup_tests._stderr_envelope(result)["suggestions"]
    for suggestion in (keep_stream, keep_stdout):
        assert suggestion[suggestion.index("--retry-passes") + 1] == "1"


def test_a_pass_takes_outcomes_that_were_only_returned(monkeypatch, tmp_path):
    """A facade that reports nothing through `on_progress` and hands back the
    finished list: the pass must read its answers off that list."""

    class ReturnsOnly(HoleStation):
        def cv_read_many(self, specs, *, address=None, mode=ProgMode.SERVICE, on_progress=None):
            if len(self.batch_calls) >= NORMAL_BATCHES:
                on_progress = None
            return super().cv_read_many(specs, address=address, mode=mode, on_progress=on_progress)

    backup_tests._install(
        monkeypatch, ReturnsOnly(batch_script={A: _misses(A, 1), B: _misses(B, 2)})
    )
    result, out = _run_json(tmp_path)
    assert result.exit_code == 0, result.stderr
    assert read_backup(out).summary["complete"] is True
    (warning,) = _warnings(result, HOLES_RETRIED_EVENT)
    assert warning["details"]["filled"] == [
        {"cv": cv, "pass": 2 if cv == B else 1, "attempts": 3 if cv == B else 2}
        for cv in sorted([A, B])
    ]


# -- review: what a leading CV may be asked again for ------------------------------------


@pytest.mark.parametrize(
    "error", [DecoderNotRespondingError("nothing"), UnsupportedCommandError("61 82")]
)
def test_cv8_failing_for_anything_but_a_missing_acknowledgement_is_not_asked_again(
    monkeypatch, tmp_path, error
):
    """CV8 is read softly, so ANY failure of it is a row. Only one kind of row
    is a candidate for the passes, and that holds for a leading CV too."""
    fake = backup_tests._install(monkeypatch, HoleStation(read_errors={8: error}))
    result, _ = _run_json(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE
    assert _rows(result)[8]["status"] != "ok"
    assert _pass_batches(fake) == []
    assert _warnings(result, HOLES_RETRIED_EVENT) == []


# -- review: no pass on top of a bench fault -----------------------------------------------


class EndsABatch(HoleStation):
    """Ends the main batch the way the station layer does: the CV that met the
    fault carries it (or nobody does, for a session that would not close) and
    every CV after it comes back not attempted."""

    def __init__(self, *, at: int, fault: Exception | None, **kwargs) -> None:
        super().__init__(**kwargs)
        self.at = at
        self.fault = fault

    def cv_read_many(self, specs, *, address=None, mode=ProgMode.SERVICE, on_progress=None):
        if len(self.batch_calls) != NORMAL_BATCHES - 1:
            return super().cv_read_many(specs, address=address, mode=mode, on_progress=on_progress)
        self.batch_calls.append({"specs": list(specs), "address": address, "mode": mode})
        outcomes = []
        ended = False
        for index, spec in enumerate(specs):
            if spec.cv == self.at:
                ended = True
                error = self.fault
                result = None
            elif ended:
                error = result = None
            else:
                pending = self.batch_script.get(spec.cv)
                error = pending.pop(0) if pending else None
                result = None if error is not None else self._result(spec.cv, mode)
            outcome = CvReadOutcome(spec=spec, result=result, error=error)
            on_progress((index, len(specs), outcome))
            outcomes.append(outcome)
        return outcomes


#: The last CV of the main batch: a fault there leaves no not-attempted tail.
LAST = max(cv for cv in CURATED if cv <= 255 and cv not in LEADING and cv not in IDENTITY)


@pytest.mark.parametrize(
    ("at", "fault", "stopped"),
    [
        (C, ShortCircuitError("short"), "short_circuit"),
        (C, StationBusyError("busy"), "station_busy"),
        # Nothing behind it to come back unsent: the error alone must be enough.
        (LAST, ShortCircuitError("short"), "short_circuit"),
        (LAST, LinkTimeout("dead"), LinkTimeout.code),
        # A session that would not close: no CV carries an error at all.
        (C, None, "not_attempted"),
    ],
)
def test_no_pass_is_made_after_a_collection_that_ended_on_a_bench_fault(
    monkeypatch, tmp_path, at, fault, stopped
):
    """`cv_read_many` stops opening sessions after these, because a fresh one
    only buries the fault. An extra pass IS a fresh session."""
    assert A < C < LAST
    fake = backup_tests._install(
        monkeypatch, EndsABatch(at=at, fault=fault, batch_script={A: _misses(A, 1)})
    )
    result, out = _run_json(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE, result.stderr
    assert _pass_batches(fake) == []
    assert _rows(result)[A]["status"] == "no_response"
    assert read_backup(out).summary["complete"] is False
    (warning,) = _warnings(result, HOLES_RETRIED_EVENT)
    assert warning["details"] == {
        "passes": 0,
        "max_passes": HOLE_PASSES,
        "retried": [],
        "filled": [],
        "unanswered": [],
        "not_reread": [A],
        "stopped": stopped,
    }
    assert "none was read again" in warning["message"]
    assert stopped in warning["message"]


def test_no_pass_is_made_after_cv8_itself_met_a_bench_fault(monkeypatch, tmp_path):
    """CV8 is the one leading read whose short circuit is a row and not an abort."""
    fake = backup_tests._install(
        monkeypatch,
        HoleStation(read_errors={8: ShortCircuitError("short")}, batch_script={A: _misses(A, 1)}),
    )
    result, _ = _run_json(tmp_path)
    assert _pass_batches(fake) == []
    (warning,) = _warnings(result, HOLES_RETRIED_EVENT)
    assert warning["details"]["stopped"] == "short_circuit"
    assert warning["details"]["not_reread"] == [A]


def test_an_ordinary_error_row_does_not_cancel_the_passes(monkeypatch, tmp_path):
    """A refusal of one CV does not end a batch in the station layer, and it
    does not end the passes for the others here."""
    fake = backup_tests._install(
        monkeypatch,
        HoleStation(
            read_errors={B: UnsupportedCommandError("61 82")}, batch_script={A: _misses(A, 1)}
        ),
    )
    result, _ = _run_json(tmp_path)
    assert _pass_batches(fake) == [[A]]
    assert _rows(result)[A]["status"] == "ok"


# -- review: a run in which nothing answered -------------------------------------------------


def test_no_pass_is_made_when_not_one_cv_answered(monkeypatch, tmp_path):
    """An empty programming track looks like this; the decoder the passes
    exist for answered most of its first reads. Re-reading the whole set twice
    more would triple the run to learn nothing."""
    everything = {cv: _no_ack(cv) for cv in {*CATALOG, *LEADING, *IDENTITY}}
    fake = backup_tests._install(monkeypatch, HoleStation(read_errors=everything))
    result, _ = _run_json(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE, result.stderr
    assert _pass_batches(fake) == []
    rows = _rows(result)
    assert not [cv for cv, row in rows.items() if row["status"] == "ok"]
    holes = sorted(
        cv for cv, row in rows.items() if row["status"] == "no_response" and cv not in (31, 32)
    )
    assert len(holes) > 10
    (warning,) = _warnings(result, HOLES_RETRIED_EVENT)
    assert warning["details"] == {
        "passes": 0,
        "max_passes": HOLE_PASSES,
        "retried": [],
        "filled": [],
        "unanswered": [],
        "not_reread": holes,
        "stopped": STOPPED_NOTHING_ANSWERED,
    }
    assert "not one CV of this run answered" in warning["message"]
    assert "unknown, not absent" in warning["message"]


def test_one_answer_is_enough_for_the_passes_to_run(monkeypatch, tmp_path):
    """The cut-off is "nothing at all", not "most": every batch CV is a hole
    and the leading reads answered."""
    batch = [cv for cv in CURATED if cv not in LEADING and cv not in backup_tests.OVER_BOUND]
    fake = backup_tests._install(
        monkeypatch, HoleStation(batch_script={cv: _misses(cv, 1) for cv in batch})
    )
    result, out = _run_json(tmp_path)
    assert result.exit_code == 0, result.stderr
    assert _pass_batches(fake) == [sorted(batch)]
    assert read_backup(out).summary["complete"] is True


# -- review: what restore does with a late CV8 ------------------------------------------------
#
# `restore` is run here for real, on the file the backup just wrote: what the
# backup's warnings say restore does is a claim about another command, and the
# only honest way to pin it is to ask that command.


class GateStation(backup_tests.FakeBackupStation):
    """The backup fake, answering `restore`'s identity reads as well. It has no
    write method at all, so a restore that got as far as a write would fail
    loudly rather than pass."""

    def cv_read(self, cv, *, address=None, mode=ProgMode.SERVICE, page=None, page_selected=False):
        return super().cv_read(cv, address=address, mode=mode, page=page)


def _restore(path, *flags: str):
    return runner.invoke(app, ["restore", str(path), "--format", "json", "--yes", *flags])


_RESTORE_INCOMPLETE_EXIT = exit_code_for(
    RestoreFileIncompleteError.__new__(RestoreFileIncompleteError)
)


def test_restore_refuses_a_file_with_a_late_zimo_cv8_until_it_is_told_to_take_it(
    monkeypatch, tmp_path
):
    """The decision, pinned: the file is incomplete, so `restore` refuses it
    like any other incomplete file - before a port is opened - and names why."""
    backup_tests._install(monkeypatch, _late(8))
    _, out = _run_json(tmp_path)
    backup_tests._boom_open(monkeypatch)
    refused = _restore(out)
    assert refused.exit_code == _RESTORE_INCOMPLETE_EXIT
    report = backup_tests._stderr_envelope(refused)
    assert report["code"] == "restore_file_incomplete"
    assert report["details"]["reasons"] == [CAVEAT_PLANNED_WITHOUT_MANUFACTURER]
    assert (report["details"]["no_response"], report["details"]["error"]) == (0, 0)
    assert "CV8" in report["message"]
    # Not "0 CV(s) did not answer and 0 failed" as the whole story.
    assert "planned" in report["message"]


def test_a_file_with_a_late_zimo_cv8_has_its_unnamed_rows_written_once_it_is_allowed(
    monkeypatch, tmp_path
):
    """With `--allow-incomplete` the gate has what it needs (the decoder block
    follows the rows) and restore then goes by the decoder's live CV8 and the
    CV number, never by a row's `source`: the rows this run recorded unnamed
    are planned for writing WITHOUT --include-sweep. The warnings say exactly
    that instead of promising the opposite."""
    backup_tests._install(monkeypatch, _late(8))
    result, out = _run_json(tmp_path)
    document = read_backup(out)
    # Everything restore's gate compares is in the block.
    assert document.decoder["manufacturer_id"] == backup_tests.ZIMO
    assert {"decoder_type", "serial_bytes"} <= set(document.decoder)
    assert document.catalog["family"] == "unknown"
    unnamed = {
        record.cv
        for record in document.cvs
        if record.cv in zimo_specific_cvs(CATALOG) and record.source == "sweep"
    }
    assert unnamed
    plan = plan_restore(
        document.cvs,
        {},
        catalog_for(CATALOG, backup_tests.ZIMO),
        backup_tests.SERVICE_CAPS,
        with_address=False,
        merge_cv29=False,
        include_sweep=False,
    )
    written = {row.num for row in plan if row.action == "write"}
    assert written & unnamed
    (withheld,) = _warnings(result, "backup.vendor_catalog_withheld")
    (late,) = _warnings(result, LATE_ANSWER_EVENT)
    for warning in (withheld, late):
        assert "--allow-incomplete" in warning["message"]
        assert "live CV8" in warning["message"]
        assert "restore accepts this file" not in warning["message"]
    assert "does not hold them back" in withheld["message"]
    assert "without --include-sweep" in withheld["message"]


def test_restore_refuses_a_file_with_a_late_cv8_of_another_make_whatever_the_flags(
    monkeypatch, tmp_path
):
    """The decoder this change was made for: CV8 = 162 arrives late. Restore
    does not "accept this file", as the backup's warnings used to say - it
    refuses it twice over: as incomplete, and then, once that is waived,
    because it restores onto no decoder that is not a ZIMO."""
    other = 162
    backup_tests._install(monkeypatch, _late(8, read_values={8: other}))
    result, out = _run_json(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE
    document = read_backup(out)
    assert document.decoder["manufacturer_id"] == other
    assert "decoder_type" not in document.decoder
    assert "serial_bytes" not in document.decoder

    (withheld,) = _warnings(result, "backup.vendor_catalog_withheld")
    (late,) = _warnings(result, LATE_ANSWER_EVENT)
    for warning in (withheld, late):
        assert "restore accepts this file" not in warning["message"]
        assert "restore refuses this file" in warning["message"]
        assert "not a ZIMO" in warning["message"]

    backup_tests._boom_open(monkeypatch)
    first = backup_tests._stderr_envelope(_restore(out))
    assert first["code"] == "restore_file_incomplete"
    assert first["details"]["reasons"] == [CAVEAT_PLANNED_WITHOUT_MANUFACTURER]

    gate = backup_tests._install(monkeypatch, GateStation(read_values={8: other}))
    for flags in (("--allow-incomplete",), ("--allow-incomplete", "--include-sweep", "--dry-run")):
        refused = _restore(out, *flags)
        report = backup_tests._stderr_envelope(refused)
        assert report["code"] == "decoder_identity_mismatch", report
        assert report["details"]["reason"] == REASON_IDENTITY_UNVERIFIABLE
        assert report["details"]["manufacturer_id"] == other
    # The gate read CV8 and nothing else was asked of the decoder.
    assert {call["cv"] for call in gate.singleton_calls} == {8}
    assert gate.batch_calls == []


# -- review: what restore does with a late CV29 -----------------------------------------------


def test_restore_refuses_a_file_with_a_late_cv29_and_says_what_it_holds(monkeypatch, tmp_path):
    backup_tests._install(monkeypatch, _late(29))
    _, out = _run_json(tmp_path)
    backup_tests._boom_open(monkeypatch)
    refused = _restore(out)
    assert refused.exit_code == _RESTORE_INCOMPLETE_EXIT
    report = backup_tests._stderr_envelope(refused)
    assert report["code"] == "restore_file_incomplete"
    assert report["details"]["reasons"] == [CAVEAT_PLANNED_WITHOUT_CV29]
    assert "CV29" in report["message"]
    assert "speed-table" in report["message"]


def test_a_late_cv29_file_restores_the_speed_table_rows_it_holds_and_nothing_else_extra(
    monkeypatch, tmp_path
):
    """The decision, pinned so it is not an accident: `restore` plans from the
    ROWS. A file planned without CV29 holds the speed-table CVs, every one of
    them read from this decoder, and once the operator allows the file they
    are written back like any other row - whatever the file's own CV29 says
    about the table being selected. `speed_table_included` records that the
    rows are there; it switches nothing. Compared with a file of the same
    decoder taken on time, the plan differs by exactly those CVs."""
    assert SPEED_TABLE_CVS

    def writes(document) -> set[int]:
        plan = plan_restore(
            document.cvs,
            {},
            catalog_for(CATALOG, backup_tests.ZIMO),
            backup_tests.SERVICE_CAPS,
            with_address=False,
            merge_cv29=False,
            include_sweep=False,
        )
        return {row.num for row in plan if row.action == "write"}

    backup_tests._install(monkeypatch, HoleStation())
    _, on_time_path = _run_json(tmp_path)
    on_time = read_backup(on_time_path)
    assert on_time.speed_table_included is False

    late_dir = tmp_path / "late"
    late_dir.mkdir()
    backup_tests._install(monkeypatch, _late(29))
    _, late_path = _run_json(late_dir)
    late = read_backup(late_path)
    assert late.speed_table_included is True
    # The file's own CV29 says the table is off, and the rows are written anyway.
    assert {record.cv: record for record in late.cvs}[29].value == 0
    assert writes(late) - writes(on_time) == set(SPEED_TABLE_CVS)
    assert writes(on_time) <= writes(late)


def test_a_late_cv29_on_another_make_is_not_promised_a_restore_it_cannot_get(monkeypatch, tmp_path):
    """CV8 = 162 answered in time, CV29 only on a pass - reachable on the PIKO,
    whose CV29 needed three leading sessions in one backup. The warning said
    restore "writes the speed-table rows back like any other row" once
    `--allow-incomplete` is given. Restore is asked, and refuses: it runs on no
    decoder that is not a ZIMO."""
    other = 162
    backup_tests._install(monkeypatch, _late(29, read_values={8: other}))
    result, out = _run_json(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE
    document = read_backup(out)
    assert document.incomplete_reasons == (CAVEAT_PLANNED_WITHOUT_CV29,)
    assert document.decoder["manufacturer_id"] == other
    (late,) = _warnings(result, LATE_ANSWER_EVENT)
    assert "like any other row" not in late["message"]
    assert "restore refuses this file" in late["message"]
    assert "not a ZIMO" in late["message"]

    gate = backup_tests._install(monkeypatch, GateStation(read_values={8: other}))
    refused = _restore(out, "--allow-incomplete", "--dry-run")
    report = backup_tests._stderr_envelope(refused)
    assert report["code"] == "decoder_identity_mismatch", report
    assert report["details"]["reason"] == REASON_IDENTITY_UNVERIFIABLE
    assert gate.batch_calls == []


def test_a_late_cv29_beside_a_cv8_that_never_answered_names_both_endings(monkeypatch, tmp_path):
    """The make is unknown, so which of the two things restore does is too -
    and the warning says both rather than picking the ZIMO one."""
    backup_tests._install(monkeypatch, _late(29, read_errors={8: _no_ack(8)}))
    result, _ = _run_json(tmp_path)
    (late,) = _warnings(result, LATE_ANSWER_EVENT)
    assert "CV8 did not answer" in late["message"]
    assert "on a ZIMO" in late["message"]
    assert "any other make" in late["message"]


def test_restore_says_so_when_it_is_allowed_a_file_planned_without_cv29(monkeypatch, tmp_path):
    """Run for real, as a dry run: the warning that rides with
    `--allow-incomplete` names the reason and the rows it brings."""
    # CV144 = 0: on the fake's decoder type it is ZIMO's programming lock.
    backup_tests._install(monkeypatch, _late(29, read_values={144: 0}))
    _, out = _run_json(tmp_path)
    # The decoder now holds other values there, so the rows are writes.
    backup_tests._install(
        monkeypatch, GateStation(read_values={144: 0, **dict.fromkeys(SPEED_TABLE_CVS, 7)})
    )
    result = _restore(out, "--allow-incomplete", "--dry-run")
    assert result.exit_code == 0, result.stderr
    envelope = json.loads(result.stdout)
    (warning,) = [w for w in envelope["warnings"] if w["name"] == "restore.file_incomplete"]
    assert warning["details"]["reasons"] == [CAVEAT_PLANNED_WITHOUT_CV29]
    assert "CV29" in warning["message"]
    planned = {row["cv"] for row in envelope["result"]["cvs"] if row["action"] == "write"}
    assert set(SPEED_TABLE_CVS) <= planned


# -- what an unanswered read cost ---------------------------------------------------------------


def _timed(error: Exception, seconds: float) -> Exception:
    """An error the station layer timed, as `_read_in_open_session` leaves it."""
    error.elapsed = seconds
    return error


def test_ndjson_says_how_long_an_unanswered_read_took_when_the_station_layer_timed_it(
    monkeypatch, tmp_path
):
    """Only `ok` lines carried `elapsed_ms`, so the cost of a read that was not
    acknowledged could not be taken from a run - and that cost is what decides
    how many passes are worth making."""
    backup_tests._install(
        monkeypatch,
        HoleStation(
            batch_script={
                A: [_timed(_no_ack(A), 1.72), _timed(_no_ack(A), 1.69)],
                B: [_no_ack(B)],
            }
        ),
    )
    result, _ = _run_ndjson(tmp_path, "--retry-passes", "1")
    _, cv_lines, rereads = _stream(result)
    by_cv = {line["cv"]: line for line in cv_lines}
    assert by_cv[A]["status"] == "no_response"
    assert by_cv[A]["elapsed_ms"] == 1720
    (again,) = [line for line in rereads if line["cv"] == A]
    assert (again["status"], again["elapsed_ms"]) == ("no_response", 1690)
    # Nobody timed this one, and no number is made up for it.
    assert by_cv[B]["status"] == "no_response"
    assert "elapsed_ms" not in by_cv[B]
    # An answered read is what it was: the result's own time.
    assert by_cv[C]["elapsed_ms"] == 10


def test_a_leading_read_that_stayed_silent_carries_the_time_of_its_last_ask(monkeypatch, tmp_path):
    backup_tests._install(
        monkeypatch,
        HoleStation(
            read_errors={32: _timed(_no_ack(32), 3.02)},
        ),
    )
    result, _ = _run_ndjson(tmp_path, "--retry-passes", "0")
    _, cv_lines, _ = _stream(result)
    (row,) = [line for line in cv_lines if line["cv"] == 32]
    assert (row["status"], row["attempts"], row["elapsed_ms"]) == (
        "no_response",
        SINGLETON_READS,
        3020,
    )


def test_the_published_exit_meaning_states_the_measured_sweep_and_no_more():
    """`railctl backup --help` and the confirmation question describe the same
    sweep. The only one measured answered on 1023 of 1024 CVs; "most CV
    numbers are not implemented" is what that measurement contradicts."""
    from railctl.cli._meta import _COMMAND_EXIT_MEANINGS

    meaning = _COMMAND_EXIT_MEANINGS["backup"][DOMAIN_FAILURE_EXIT_CODE]
    assert "1023 of 1024" in meaning
    assert "most CV numbers" not in meaning
    assert "NORMALLY" not in meaning


# -- review: the reasons are published, and "incomplete" no longer means "holes" ------------------


def test_the_ndjson_summary_of_an_ordinary_hole_names_its_reason(monkeypatch, tmp_path):
    backup_tests._install(monkeypatch, HoleStation(read_errors={A: _no_ack(A)}))
    result, _ = _run_ndjson(tmp_path)
    summary = backup_tests._ndjson_lines(result.stdout)[-1]
    assert summary["complete"] is False
    assert summary["reasons"] == ["holes"]


def test_the_ndjson_summary_of_a_complete_run_carries_no_reasons_key(monkeypatch, tmp_path):
    """Absent, not empty: the line of a complete run is what it was."""
    backup_tests._install(monkeypatch, HoleStation())
    result, _ = _run_ndjson(tmp_path)
    summary = backup_tests._ndjson_lines(result.stdout)[-1]
    assert summary["complete"] is True
    assert "reasons" not in summary


@pytest.mark.parametrize("code", ["backup_incomplete", "restore_file_incomplete"])
def test_schema_publishes_every_reason_an_incomplete_file_can_give(code):
    """`details.reasons` is what a caller routes on, so `railctl schema` lists
    its values - built from the constants `incomplete_reasons` is built from,
    and checked here against a document that gives every one of them."""
    from railctl.backup import INCOMPLETE_HOLES, INCOMPLETE_INTERRUPTED, PLANNING_CAVEAT_CODES
    from railctl.cli._meta import error_codes

    row = next(row for row in error_codes() if row["code"] == code)
    (field,) = [field for field in row["details"] if field["name"] == "reasons"]
    published = {value["value"] for value in field["values"]}
    assert published == {INCOMPLETE_HOLES, INCOMPLETE_INTERRUPTED, *PLANNING_CAVEAT_CODES}
    assert all(value["summary"] for value in field["values"])


def test_no_published_text_still_equates_incomplete_with_holes():
    """A file with every row `ok` is incomplete when it was planned without
    CV8 or CV29, and restore refuses it. The error summaries, the flag's help
    and restore's exit meaning said "a file with holes"."""
    from railctl.cli._meta import (
        _COMMAND_EXIT_MEANINGS,
        RESTORE_ALLOW_INCOMPLETE_OPT,
        error_codes,
    )

    rows = {row["code"]: row for row in error_codes()}
    for code in ("backup_incomplete", "restore_file_incomplete"):
        summary = rows[code]["summary"]
        assert "planned without" in summary, summary
        assert "details.reasons" in summary, summary
    assert "planned without" in RESTORE_ALLOW_INCOMPLETE_OPT.help
    meaning = _COMMAND_EXIT_MEANINGS["restore"][DOMAIN_FAILURE_EXIT_CODE]
    assert "the file has holes and" not in meaning
    assert "planned without" in meaning
