"""`backup` survives a CV31/CV32/CV29/CV8 that was not acknowledged.

Measured on a PIKO decoder on this station: some of its service-mode reads
end in a no-acknowledgement (about one first read in six across a backup; CV8
in every leading read of three backups), and a backup that aborted on the
first of its four leading reads never got as far as the file. The four are read one at
a time, each in its own service session, and what is pinned here is what
happens when one of them stays silent:

- it is read again, a bounded number of times, and the count is on the row;
- a row that never answered is `no_response` - a hole, like any other CV;
- whatever depended on the missing value is recorded as unknown and never
  guessed: the index page, the speed-table choice, the decoder's make;
- every such decision is a warning with a stable name, on every channel.

Only a no-acknowledgement is softened. Total silence (nothing on the track),
a refusal and a short circuit still stop the run, as before.
"""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from railctl.backup import read_backup
from railctl.catalog import curated_cvs, load_catalog
from railctl.cli.commands.backup import HOLE_PASSES, PLAN_SINGLETON_READS, SINGLETON_READS
from railctl.cli.main import app
from railctl.errors import (
    NO_ACK_SOURCE_STATION,
    DecoderNoAckError,
    DecoderNotRespondingError,
    StationBusyError,
    UnsupportedCommandError,
)
from railctl.exit_codes import DOMAIN_FAILURE_EXIT_CODE, RETRYABLE_EXIT_CODE
from railctl.station import ProgMode
from railctl.station.types import INDEXED_CV_RANGE
from tests.cli import test_backup as backup_tests

runner = CliRunner()

CATALOG = load_catalog()
CURATED = curated_cvs(CATALOG, 0)
SPEED_TABLE_CVS = sorted(cv for cv, entry in CATALOG.items() if entry.needs_speed_table)

RETRIED = "backup.singleton_retried"
PAGE_UNKNOWN = "backup.index_page_unknown"
CV29_UNKNOWN = "backup.cv29_unknown"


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


class ScriptedStation(backup_tests.FakeBackupStation):
    """A singleton read fails as many times as its script is long, then answers.

    `read_errors` on the base fake fails forever, which is the other case."""

    def __init__(self, *, singleton_script: dict[int, list[Exception]], **kwargs) -> None:
        super().__init__(**kwargs)
        self.singleton_script = {cv: list(errors) for cv, errors in singleton_script.items()}

    def cv_read(self, cv, *, address=None, mode=ProgMode.SERVICE, page=None):
        pending = self.singleton_script.get(cv)
        if pending:
            self.singleton_calls.append({"cv": cv, "address": address, "mode": mode})
            raise pending.pop(0)
        return super().cv_read(cv, address=address, mode=mode, page=page)


def _run_json(tmp_path, *extra: str):
    out = tmp_path / "backup.json"
    result = runner.invoke(
        app, ["backup", "--address", "3", "--out", str(out), "--format", "json", *extra]
    )
    return result, out


def _envelope(result) -> dict[str, object]:
    return json.loads(result.stdout)


def _warnings(result, name: str) -> list[dict[str, object]]:
    return [w for w in _envelope(result)["warnings"] if w["name"] == name]


def _rows(result) -> dict[int, dict[str, object]]:
    return {row["cv"]: row for row in _envelope(result)["result"]["cvs"]}


def _singleton_cvs(fake) -> list[int]:
    return [call["cv"] for call in fake.singleton_calls]


# -- the retry ----------------------------------------------------------------


def test_a_selector_that_answers_on_the_second_read_costs_nothing_but_a_warning(
    monkeypatch, tmp_path
):
    fake = backup_tests._install(monkeypatch, ScriptedStation(singleton_script={31: [_no_ack(31)]}))
    result, out = _run_json(tmp_path)
    assert result.exit_code == 0, result.stderr
    assert _singleton_cvs(fake) == [31, 31, 32, 29, 8]
    document = read_backup(out)
    assert document.summary["complete"] is True
    assert document.page == (0, 0)
    assert document.page_known is True
    (retried,) = _warnings(result, RETRIED)
    assert retried["details"] == {"cv": 31, "attempts": 2, "answered": True}
    assert _warnings(result, PAGE_UNKNOWN) == []


def test_the_retry_is_bounded(monkeypatch, tmp_path):
    fake = backup_tests._install(
        monkeypatch, backup_tests.FakeBackupStation(read_errors={8: _no_ack(8)})
    )
    result, _ = _run_json(tmp_path)
    # CV8 is one of the two reads the plan hangs on, and has the larger bound.
    assert _singleton_cvs(fake).count(8) == PLAN_SINGLETON_READS
    assert 2 <= SINGLETON_READS <= 4
    assert SINGLETON_READS < PLAN_SINGLETON_READS <= 8
    (retried,) = _warnings(result, RETRIED)
    assert retried["details"] == {"cv": 8, "attempts": PLAN_SINGLETON_READS, "answered": False}


def test_the_count_adds_the_sessions_the_programmer_already_ran(monkeypatch, tmp_path):
    """The first read of an invocation may be two sessions inside the station
    layer (`details.attempts: 2`). The row's count is sessions, not calls."""
    backup_tests._install(
        monkeypatch,
        ScriptedStation(singleton_script={31: [_no_ack(31, attempts=2), _no_ack(31)]}),
    )
    result, _ = _run_json(tmp_path)
    (retried,) = _warnings(result, RETRIED)
    assert retried["details"] == {"cv": 31, "attempts": 4, "answered": True}


def test_a_main_track_backup_does_not_stack_a_second_retry_on_pom(monkeypatch, tmp_path):
    """POM already makes its own attempts, and the gap being waited out here is
    a service-session gap. The no-ack is still a hole rather than an abort."""
    fake = backup_tests._install(
        monkeypatch,
        backup_tests.FakeBackupStation(
            capabilities=backup_tests.POM_YES_CAPS, read_errors={8: _no_ack(8, attempts=3)}
        ),
    )
    result, _ = _run_json(tmp_path, "--mode", "pom")
    assert _singleton_cvs(fake).count(8) == 1
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE, result.stderr
    assert _rows(result)[8]["status"] == "no_response"
    assert _warnings(result, RETRIED) == []


def test_a_pom_rows_attempt_count_is_the_station_layers_own(monkeypatch, tmp_path):
    """`attempts` on a row is "read attempts the station layer reports" - what
    `record_for` has always put on a batch row - not "times backup asked".
    Over POM backup asks once and the three are the POM read's own."""
    backup_tests._install(
        monkeypatch,
        backup_tests.FakeBackupStation(
            capabilities=backup_tests.POM_YES_CAPS, read_errors={8: _no_ack(8, attempts=3)}
        ),
    )
    out = tmp_path / "backup.json"
    result = runner.invoke(
        app, ["backup", "--address", "3", "--out", str(out), "--mode", "pom", "--format", "ndjson"]
    )
    lines = backup_tests._ndjson_lines(result.stdout)
    (row,) = [line for line in lines if line.get("type") == "cv" and line["cv"] == 8]
    assert row["attempts"] == 3
    assert [line for line in lines if line.get("name") == RETRIED] == []


def test_ndjson_shows_the_attempts_on_the_row_and_the_retry_as_an_event(monkeypatch, tmp_path):
    backup_tests._install(
        monkeypatch, ScriptedStation(singleton_script={29: [_no_ack(29), _no_ack(29)]})
    )
    out = tmp_path / "backup.json"
    result = runner.invoke(
        app, ["backup", "--address", "3", "--out", str(out), "--format", "ndjson"]
    )
    assert result.exit_code == 0, result.stderr
    lines = backup_tests._ndjson_lines(result.stdout)
    (row,) = [line for line in lines if line.get("type") == "cv" and line["cv"] == 29]
    assert row["status"] == "ok"
    assert row["attempts"] == 3
    (event,) = [line for line in lines if line.get("name") == RETRIED]
    assert event["details"] == {"cv": 29, "attempts": 3, "answered": True}


def test_the_human_row_says_how_many_attempts_stand_behind_it(monkeypatch, tmp_path):
    backup_tests._install(monkeypatch, ScriptedStation(singleton_script={32: [_no_ack(32)]}))
    out = tmp_path / "backup.json"
    result = runner.invoke(app, ["backup", "--address", "3", "--out", str(out)])
    assert result.exit_code == 0, result.stderr
    (line,) = [line for line in result.stdout.splitlines() if line.startswith("CV32 ")]
    assert line.endswith("[2 attempts]")
    assert f"warning: {RETRIED}" in result.stdout


def test_the_human_row_of_a_cv_that_never_answered_carries_the_count_too(monkeypatch, tmp_path):
    """The central case: the row is a hole, and how hard it was looked for is
    part of what the hole means. Only the ok row used to be pinned."""
    backup_tests._install(monkeypatch, backup_tests.FakeBackupStation(read_errors={8: _no_ack(8)}))
    out = tmp_path / "backup.json"
    result = runner.invoke(app, ["backup", "--address", "3", "--out", str(out)])
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE
    (line,) = [line for line in result.stdout.splitlines() if line.startswith("CV8 ")]
    assert ": no_response (" in line
    # Its own retries, then one more read on each extra pass over the holes.
    assert line.endswith(f"[{PLAN_SINGLETON_READS + HOLE_PASSES} attempts]")


# -- what is still an abort -----------------------------------------------------


@pytest.mark.parametrize("cv", [31, 32, 29])
def test_total_silence_on_a_leading_read_still_stops_the_run(monkeypatch, tmp_path, cv):
    fake = backup_tests._install(
        monkeypatch,
        backup_tests.FakeBackupStation(read_errors={cv: DecoderNotRespondingError("nothing")}),
    )
    result, out = _run_json(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE
    assert backup_tests._stderr_envelope(result)["code"] == "decoder_not_responding"
    assert not out.exists()
    assert _singleton_cvs(fake).count(cv) == 1


def test_a_refusal_is_not_retried(monkeypatch, tmp_path):
    fake = backup_tests._install(
        monkeypatch,
        backup_tests.FakeBackupStation(read_errors={31: UnsupportedCommandError("61 82")}),
    )
    result, _ = _run_json(tmp_path)
    assert backup_tests._stderr_envelope(result)["code"] == "unsupported_command"
    assert _singleton_cvs(fake) == [31]


def test_a_retry_that_ran_before_the_abort_is_in_the_error_envelope(monkeypatch, tmp_path):
    """CV31 needed two reads, then CV32 found nothing at all. The envelope of
    that failure must still say the first read was repeated."""
    backup_tests._install(
        monkeypatch,
        ScriptedStation(
            singleton_script={31: [_no_ack(31)]},
            read_errors={32: DecoderNotRespondingError("nothing")},
        ),
    )
    result, _ = _run_json(tmp_path)
    envelope = backup_tests._stderr_envelope(result)
    assert envelope["code"] == "decoder_not_responding"
    assert [w["name"] for w in envelope["warnings"]] == [RETRIED]
    assert envelope["warnings"][0]["details"]["cv"] == 31


@pytest.mark.parametrize(
    ("ending", "code", "exit_code"),
    [
        (DecoderNotRespondingError("nothing"), "decoder_not_responding", DOMAIN_FAILURE_EXIT_CODE),
        (StationBusyError("busy"), "station_busy", RETRYABLE_EXIT_CODE),
    ],
)
def test_reads_repeated_on_the_cv_that_then_stopped_the_run_are_in_the_envelope(
    monkeypatch, tmp_path, ending, code, exit_code
):
    """CV29: no-ack, no-ack, then something else entirely. The run aborts on
    the third read - and the two sessions before it must not vanish with it."""
    fake = backup_tests._install(
        monkeypatch,
        ScriptedStation(singleton_script={29: [_no_ack(29), _no_ack(29), ending]}),
    )
    result, out = _run_json(tmp_path)
    assert result.exit_code == exit_code
    assert _singleton_cvs(fake).count(29) == 3
    assert not out.exists()
    envelope = backup_tests._stderr_envelope(result)
    assert envelope["code"] == code
    (retried,) = [w for w in envelope["warnings"] if w["name"] == RETRIED]
    assert retried["details"] == {"cv": 29, "attempts": 3, "answered": False}
    assert code in retried["message"]


def test_the_ndjson_stream_shows_those_repeats_as_well(monkeypatch, tmp_path):
    backup_tests._install(
        monkeypatch,
        ScriptedStation(
            singleton_script={29: [_no_ack(29), _no_ack(29), DecoderNotRespondingError("nothing")]}
        ),
    )
    out = tmp_path / "backup.json"
    result = runner.invoke(
        app, ["backup", "--address", "3", "--out", str(out), "--format", "ndjson"]
    )
    lines = backup_tests._ndjson_lines(result.stdout)
    (event,) = [line for line in lines if line.get("name") == RETRIED]
    assert event["details"] == {"cv": 29, "attempts": 3, "answered": False}
    envelope = backup_tests._stderr_envelope(result)
    assert envelope["code"] == "decoder_not_responding"
    assert [w["name"] for w in envelope["warnings"]] == [RETRIED]


def test_a_first_read_that_stops_the_run_claims_no_retry(monkeypatch, tmp_path):
    backup_tests._install(
        monkeypatch,
        backup_tests.FakeBackupStation(read_errors={29: DecoderNotRespondingError("nothing")}),
    )
    result, _ = _run_json(tmp_path)
    assert backup_tests._stderr_envelope(result)["warnings"] == []


# -- the index page -------------------------------------------------------------


@pytest.mark.parametrize("silent", [31, 32])
def test_a_silent_selector_leaves_the_page_unknown_and_the_indexed_cvs_unread(
    monkeypatch, tmp_path, silent
):
    fake = backup_tests._install(
        monkeypatch,
        backup_tests.FakeBackupStation(
            capabilities=backup_tests.EXT_CAPS, read_errors={silent: _no_ack(silent)}
        ),
    )
    result, out = _run_json(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE, result.stderr
    document = read_backup(out)
    assert document.page_known is False
    rows = _rows(result)
    assert rows[silent]["status"] == "no_response"
    assert "value" not in rows[silent]
    other = 63 - silent
    assert rows[other]["status"] == "ok"
    indexed = [cv for cv in CURATED if cv in INDEXED_CV_RANGE]
    assert indexed, "the curated set no longer holds an indexed CV; this test needs one"
    for cv in indexed:
        assert rows[cv]["status"] == "skipped"
        assert "index page" in rows[cv]["detail"]
    asked = backup_tests._asked_cvs(fake)
    assert not [cv for cv in asked if cv in INDEXED_CV_RANGE]
    # Everything below 257 means the same on every page, and is still read.
    assert rows[1]["status"] == "ok"
    (warning,) = _warnings(result, PAGE_UNKNOWN)
    assert warning["details"] == {
        "cv31": None if silent == 31 else 0,
        "cv32": None if silent == 32 else 0,
        "not_read": indexed,
    }
    assert _envelope(result)["result"]["page_known"] is False


@pytest.mark.parametrize(
    ("silent", "answering_value"),
    [(31, 1), (32, 16)],
    ids=["cv31-silent-cv32-reads-1", "cv32-silent-cv31-reads-16"],
)
def test_the_file_of_an_unknown_page_reads_back_whatever_the_other_selector_said(
    monkeypatch, tmp_path, silent, answering_value
):
    """The file this run writes must be one `restore` and `diff` can open.

    The answering selector is non-zero on purpose: the placeholder pair is
    [0, 0], and with the answering selector at 0 a reader that wrongly compared
    the two would agree by accident. CV31 silent beside CV32 = 1 is the neutral
    ZIMO page 0:1 - an ordinary decoder, not a corner."""
    other = 63 - silent
    backup_tests._install(
        monkeypatch,
        backup_tests.FakeBackupStation(
            read_values={other: answering_value}, read_errors={silent: _no_ack(silent)}
        ),
    )
    result, out = _run_json(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE, result.stderr
    document = read_backup(out)
    assert document.page_known is False
    rows = {record.cv: record for record in document.cvs}
    assert rows[other].value == answering_value
    assert rows[silent].value is None
    # And the two commands that consume a backup file get past opening it.
    dry_run = runner.invoke(
        app, ["restore", str(out), "--allow-incomplete", "--dry-run", "--format", "json"]
    )
    assert "backup_file" not in dry_run.stderr, dry_run.stderr
    compared = runner.invoke(app, ["diff", str(out), str(out), "--format", "json"])
    # `diff` still declines - deliberately, and for the true reason: the file
    # names no page to compare on. What it must not say is "malformed".
    refusal = backup_tests._stderr_envelope(compared)
    assert refusal["code"] == "index_page_required"
    assert refusal["details"]["reason"] == "file_page_unknown"


def test_an_unknown_page_is_never_checked_against_the_neutral_pages(monkeypatch, tmp_path):
    """CV31 reads a non-neutral 145 and CV32 is silent. Refusing with "the
    decoder sits on page 145:0" would state a CV32 nobody read."""
    backup_tests._install(
        monkeypatch,
        backup_tests.FakeBackupStation(read_values={31: 145}, read_errors={32: _no_ack(32)}),
    )
    result, out = _run_json(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE
    assert _envelope(result)["ok"] is False
    assert out.exists()
    assert _warnings(result, PAGE_UNKNOWN)[0]["details"]["cv31"] == 145


def test_a_declared_page_does_not_stand_in_for_a_measured_one(monkeypatch, tmp_path):
    backup_tests._install(
        monkeypatch,
        backup_tests.FakeBackupStation(
            capabilities=backup_tests.EXT_CAPS, read_errors={31: _no_ack(31)}
        ),
    )
    result, out = _run_json(tmp_path, "--page", "0:1")
    assert read_backup(out).page_known is False
    assert _warnings(result, "backup.page_mismatch") == []
    (warning,) = _warnings(result, PAGE_UNKNOWN)
    # Dropping the declared page is right; dropping it without a word was not.
    assert warning["details"]["declared"] == [0, 1]
    assert "--page 0:1" in warning["message"]
    assert "neither checked" in warning["message"]


def test_without_a_declared_page_the_warning_mentions_none(monkeypatch, tmp_path):
    backup_tests._install(
        monkeypatch, backup_tests.FakeBackupStation(read_errors={31: _no_ack(31)})
    )
    result, _ = _run_json(tmp_path)
    (warning,) = _warnings(result, PAGE_UNKNOWN)
    assert "declared" not in warning["details"]
    assert "--page" not in warning["message"]


def test_a_cv_out_of_the_modes_reach_keeps_that_reason_on_an_unknown_page(monkeypatch, tmp_path):
    """Direct opcodes only, so nothing above CV255 is reachable - with or
    without a page. Those rows say so, and the page warning must not count
    them as its own: one CV, one reason, on the row and in the warning alike."""
    backup_tests._install(
        monkeypatch, backup_tests.FakeBackupStation(read_errors={31: _no_ack(31)})
    )
    result, _ = _run_json(tmp_path)
    rows = _rows(result)
    indexed = [cv for cv in CURATED if cv in INDEXED_CV_RANGE]
    assert indexed
    for cv in indexed:
        assert rows[cv]["status"] == "skipped"
        assert "index page" not in rows[cv]["detail"]
        assert "MAX_CV_DIRECT" in rows[cv]["detail"]
    (warning,) = _warnings(result, PAGE_UNKNOWN)
    assert warning["details"]["not_read"] == []
    assert f"{len(indexed)} more planned CVs" in warning["message"]
    assert warning["message"].count("0 planned CVs") == 1


def test_ndjson_carries_the_page_warning_as_an_event(monkeypatch, tmp_path):
    backup_tests._install(
        monkeypatch, backup_tests.FakeBackupStation(read_errors={31: _no_ack(31)})
    )
    out = tmp_path / "backup.json"
    result = runner.invoke(
        app, ["backup", "--address", "3", "--out", str(out), "--format", "ndjson"]
    )
    lines = backup_tests._ndjson_lines(result.stdout)
    assert [line["name"] for line in lines if line.get("type") == "event"] == [
        RETRIED,
        PAGE_UNKNOWN,
    ]
    assert lines[-1]["type"] == "summary"
    assert lines[-1]["exit_code"] == DOMAIN_FAILURE_EXIT_CODE
    # The stderr envelope of the incomplete run carries them too, with sentences.
    carried = backup_tests._stderr_envelope(result)["warnings"]
    assert [w["name"] for w in carried] == [RETRIED, PAGE_UNKNOWN]
    assert all("the station reported" not in w["message"] for w in carried)


# -- CV29 ---------------------------------------------------------------------


def test_a_silent_cv29_reads_the_speed_table_too_instead_of_guessing(monkeypatch, tmp_path):
    assert SPEED_TABLE_CVS, "the catalog no longer has speed-table CVs; this test needs them"
    fake = backup_tests._install(
        monkeypatch, backup_tests.FakeBackupStation(read_errors={29: _no_ack(29)})
    )
    result, out = _run_json(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE, result.stderr
    rows = _rows(result)
    assert rows[29]["status"] == "no_response"
    asked = backup_tests._asked_cvs(fake)
    assert set(SPEED_TABLE_CVS) <= set(asked)
    assert all(rows[cv]["status"] == "ok" for cv in SPEED_TABLE_CVS)
    (warning,) = _warnings(result, CV29_UNKNOWN)
    assert warning["details"] == {"speed_table_cvs": SPEED_TABLE_CVS}
    assert read_backup(out).speed_table_included is True


def test_a_sweep_with_a_silent_cv29_gets_no_speed_table_warning(monkeypatch, tmp_path):
    """`--all` reads its whole range whatever CV29 says, so nothing hung on the
    missing value and there is no decision to report."""
    backup_tests._install(
        monkeypatch, backup_tests.FakeBackupStation(read_errors={29: _no_ack(29)})
    )
    result, _ = _run_json(tmp_path, "--all", "--yes")
    assert _rows(result)[29]["status"] == "no_response"
    assert _warnings(result, CV29_UNKNOWN) == []
    assert _warnings(result, RETRIED)


def test_an_answered_cv29_gets_no_such_warning(monkeypatch, tmp_path):
    backup_tests._install(monkeypatch, backup_tests.FakeBackupStation())
    result, _ = _run_json(tmp_path)
    assert result.exit_code == 0
    assert _envelope(result)["warnings"] == []
    assert "page_known" not in _envelope(result)["result"]


# -- CV8 ----------------------------------------------------------------------


def test_a_silent_cv8_is_retried_and_then_leaves_the_make_unknown(monkeypatch, tmp_path):
    backup_tests._install(monkeypatch, backup_tests.FakeBackupStation(read_errors={8: _no_ack(8)}))
    result, out = _run_json(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE
    document = read_backup(out)
    assert "manufacturer_id" not in document.decoder
    assert document.catalog["family"] == "unknown"
    (withheld,) = _warnings(result, "backup.vendor_catalog_withheld")
    assert withheld["details"]["manufacturer_id"] is None


def test_all_four_silent_still_writes_a_file_that_says_so(monkeypatch, tmp_path):
    backup_tests._install(
        monkeypatch,
        backup_tests.FakeBackupStation(read_errors={cv: _no_ack(cv) for cv in (31, 32, 29, 8)}),
    )
    result, out = _run_json(tmp_path)
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE, result.stderr
    document = read_backup(out)
    assert document.summary["complete"] is False
    rows = {record.cv: record for record in document.cvs}
    assert all(rows[cv].value is None for cv in (31, 32, 29, 8))
    names = [w["name"] for w in _envelope(result)["warnings"]]
    assert names.count(RETRIED) == 4
    assert PAGE_UNKNOWN in names
    assert CV29_UNKNOWN in names
