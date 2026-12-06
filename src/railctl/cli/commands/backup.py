# src/railctl/cli/commands/backup.py
"""`railctl backup` - the CV backup (design C6, milestones M9 and M11).

The run order is the design's with one move: capabilities (already loaded by
`open_station`), the CV31/CV32 index selectors as singleton reads, CV29, then
CV8 as a singleton, then the remaining identity CVs (CV7, and CV250-253 when
they are planned), then the rest of the planned list ascending through
`Station.cv_read_many`. Nothing read in an earlier step is re-read. CV8 moved
ahead of the plan because the plan depends on it: the catalog is ZIMO's, and
on a decoder of another make (CV8 not 145) only its NMRA-standard entries are
read and named - see `_Collection._adopt_manufacturer` for the three cases.

After that collection come the extra passes (`_Collection._retry_holes`): on
the programming track, the CVs that ended `no_response` because no
acknowledgement came are read again, and only those, at most
`--retry-passes` times (`HOLE_PASSES`). A pass can turn a hole into a value
and nothing else; a CV that never acknowledges is a hole afterwards exactly
as before.

`--all` (M11) changes exactly one thing about that: the planned list is every
CV inside `_sweep.sweep_bound` instead of the 80 the catalog names, so a
decoder's undocumented settings land in the file too. Everything else holds -
the same order, the same page gate, the same three-valued rows - and the file
says which set it is (`"set": "all"`, `sweep_range`, `source: sweep` on the
rows no catalog entry names). A sweep ends `backup_incomplete` whenever a CV
stays unacknowledged, and nothing here special-cases the sweep to hide it:
the one measured sweep (docs/probe-results.md, "CV1..CV1024 swept") answered
on 1023 of 1024 CVs and ended incomplete on the one.

Three properties are load-bearing here rather than emergent:

* **a backup never writes the decoder.** The one CV pair a read path could
  write - the CV31/CV32 page selectors - is exactly what this command refuses
  to touch: a pair outside `NEUTRAL_PAGES` aborts (`index_page_required`) unless `--page`
  acknowledges it, and the file records the pair as READ, never as declared.
  The reference decoder rests at 0:1 and cannot be moved off it, which is why
  neutral is a set and not the single pair 0:0 this once assumed;
* **`--mode auto` never gambles on POM.** It resolves to the programming
  track unless `pom_read` is MEASURED working - on this station a silent POM
  attempt costs 6.7 s per CV (docs/probe-results.md R1), and 80 of those is
  not a backup, it is a nine-minute timeout;
* **the file is the product, the exit code is its label.** A hole
  (`no_response`/`error`) still delivers the document - the file (or the
  stdout document with `--out -`) plus the buffered envelope carrying it -
  and ends `backup_incomplete`, the holes named in a `backup.incomplete` warning (buffered)
  or the `backup_incomplete` stderr envelope (ndjson, where the document
  already streamed); Ctrl-C writes the partial file with
  `"interrupted": true` and exits 130 as `aborted`; a `skipped` row is a
  recorded decision and never changes the exit code.

NDJSON is this command's streaming mode and bypasses `run()` the same way
`monitor` does: `start`, `cv` and `event` lines as the run progresses, and a
`summary` line as the LAST line even on error and on Ctrl-C - once the
station is open, no ending may leave the stream without one.

A `cv` line is one per planned CV, always: exactly `start.total` of them, each
CV once, in the order the collection read them - so the last `cv` line is
still the last CV the collection completed, as the design says. An extra pass
never adds one. Every re-read is a line of its own type, `cv_reread`
(`REREAD_LINE`), with the fields of a `cv` line plus `pass` (which pass, from
1) and `attempts`; all of them come after the last `cv` line. The row the file
holds for a CV is its `cv` line unless a `cv_reread` followed, and then its
last `cv_reread`. `summary` counts those final rows, so a consumer that tallies
`cv` lines alone and ignores the new type can count more `no_response` than the
summary does.

The other stream shape that surprises: `start` carries the planned total, which
is not known until CV29 has been read, so a failure BEFORE that point (the
index-page refusal, a silent CV29) produces a stream whose only line is the
summary. A consumer must therefore key on `type`, never on line position.
"""

from __future__ import annotations

import dataclasses
import json
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final, NamedTuple, NoReturn, TextIO

import typer

from railctl import __version__
from railctl.backup import (
    BACKUP_SCHEMA,
    CAVEAT_PLANNED_WITHOUT_CV29,
    CAVEAT_PLANNED_WITHOUT_MANUFACTURER,
    NOT_ATTEMPTED_DETAIL,
    STDOUT_TARGET,
    SWEEP_CAVEATS,
    BackupDocument,
    Caveat,
    CvRecord,
    ReadStatus,
    backup_path,
    record_for,
    write_backup,
    write_backup_to,
)
from railctl.backup.types import PLANNING_GAP_SUMMARIES
from railctl.catalog import (
    CATALOG_SCHEMA,
    MANUFACTURER_CV,
    ZIMO_MANUFACTURER_ID,
    catalog_for,
    curated_cvs,
    family_for,
    is_zimo,
    load_catalog,
    profile_id,
    zimo_specific_cvs,
)
from railctl.cli._errors import OutputContext, leave, report_for, run, usage_report
from railctl.cli._meta import (
    BACKUP_ALL_OPT,
    BACKUP_FORCE_OPT,
    BACKUP_HOLES_RETRIED_EVENT,
    BACKUP_LATE_ANSWER_EVENT,
    BACKUP_MODE_OPT,
    BACKUP_NOTE_OPT,
    BACKUP_OUT_OPT,
    BACKUP_PAGE_OPT,
    BACKUP_REREAD_LINE,
    BACKUP_RETRY_PASSES_DEFAULT,
    BACKUP_RETRY_PASSES_MAX,
    BACKUP_RETRY_PASSES_OPT,
    command_meta,
    global_option,
    help_epilog,
    typer_option,
)
from railctl.cli.commands._sweep import (
    CORROBORATED_HIGH_CV,
    HIGHEST_EXERCISED_CV,
    SWEEP_CONFIRM_SECONDS,
    SWEEP_ESTIMATE_AFTER,
    SWEEP_PROGRESS_EVERY,
    SWEEP_SECONDS_PER_CV,
    SWEEP_SET_NAME,
    estimate_seconds,
    format_duration,
    sweep_bound,
    sweep_name,
)
from railctl.cli.commands.cv import PROG_TRACK_NOTICE, _with_guidance, parse_page
from railctl.cli.commands.throttle import preflight
from railctl.cli.config import capabilities_path
from railctl.cli.deps import (
    StationEventLog,
    UsageProblem,
    _jsonable,
    check_choice,
    close_after,
    close_quietly,
    confirm,
    link_info,
    merged_output,
    open_station,
    require_address,
    station_info,
)
from railctl.cli.render import NdjsonStream
from railctl.cli.result import CommandResult, ErrorReport, ResultWarning, carry_warnings
from railctl.errors import (
    AbortedError,
    BackupIncompleteError,
    DecoderNoAckError,
    IndexPageRequiredError,
    PomReadUnsupportedError,
    RailctlError,
    exit_code_for,
)
from railctl.exit_codes import USAGE_EXIT_CODE
from railctl.station import (
    PAGE_SELECTOR_CVS,
    CvPage,
    CvReadOutcome,
    CvResult,
    CvSpec,
    ProgMode,
)
from railctl.station.programming import BATCH_ENDING_ERRORS
from railctl.station.types import INDEXED_CV_RANGE
from railctl.xbus.cv import MAX_CV_DIRECT, MAX_CV_EXT, MAX_CV_Z21

if TYPE_CHECKING:
    from collections.abc import Mapping

    from railctl.catalog import CatalogEntry
    from railctl.cli.deps import Settings
    from railctl.station import Capabilities, Station

_BACKUP_META = command_meta("backup")

#: The set a backup takes without `--all`. The sweep's own word is
#: `SWEEP_SET_NAME`, and it reaches both the document's `set` key and the
#: default filename, so a sweep can never overwrite a curated backup.
SET_NAME: Final[str] = "curated"

#: The two sweep names the buffered envelope and the ndjson stream share, so
#: a consumer routes on one string whichever format it asked for.
_SWEEP_UNEXERCISED_EVENT: Final[str] = "sweep.unexercised_range"
_SWEEP_ESTIMATE_EVENT: Final[str] = "sweep.estimate"

#: What a sweep's human summary says about its own exit code. Nothing is
#: special-cased to make a sweep exit 0: silence and "this CV is not
#: implemented" are indistinguishable on this hardware, the design has no
#: status for the difference, and inventing one in the exit code would make
#: every other command's 9 mean less.
#:
#: This said "a sweep normally ends incomplete: most CV numbers are not
#: implemented in any decoder". The only sweep measured on this bench
#: (docs/probe-results.md, "CV1..CV1024 swept") got an answer from 1023 of
#: 1024 CVs, so "most" was never measured and that sweep contradicts it. What
#: the note keeps is what the hardware cannot do, and what that sweep did.
_SWEEP_EXIT_NOTE: Final[str] = (
    "a sweep is incomplete whenever a CV stays unacknowledged: a CV the decoder does not "
    "implement may simply not answer, and this hardware cannot tell that from silence, so the "
    "row is no_response - unknown, not absent. The one sweep measured on this bench got an "
    "answer from 1023 of 1024 CVs and ended incomplete on the one - "
    "the file is the product either way"
)

#: What passing `HIGHEST_EXERCISED_CV` does and does not mean. The claim is
#: about this bench's EVIDENCE, not about the decoder, so it moves whenever a
#: measurement lands - twice inside one day so far, and both moves shortened
#: it.
#:
#: 2026-08-19, the first full sweep: it got an answer for every CV from 512 to
#: 1024 through the Z21 opcode, so "never answered" stopped being true and
#: this text stopped saying it.
#:
#: Later the same day, the CV523 check (`CORROBORATED_HIGH_CV`): a value
#: written through one opcode family was read back through another, so "no
#: value read there has been checked against a known quantity" stopped being
#: true as well - and unlike the first move, this text did not follow. What
#: replaced that clause is thin rather than absent, one CV out of five
#: hundred, and that is what the text now says.
#:
#: Both claims stay in the past tense and named to this bench, and the opcode
#: is named with them. A sweep that reaches this warning may be about to use
#: the EXTENDED opcodes rather than the Z21 one - `sweep_bound` returns
#: `MAX_CV_EXT` when `service_ext_cv` is proven and `z21_cv_opcodes` is not -
#: and their reply bands `63 16` / `63 17` have never been seen on this bench
#: at all (see the `HIGHEST_EXERCISED_CV` comment in `_sweep.py`). A bare
#: "CV512 and up answer" would extend one opcode's measurement to an opcode
#: nothing has measured, in the warning whose whole subject is how far the
#: evidence goes.
#:
#: The same rewrite dropped "a zero cannot be told from a CV the decoder does
#: not implement". It is true, but docs/probe-results.md is explicit that it
#: applies at every CV number and is not a property of the high range, so
#: saying it here attributed a universal caveat to this range alone. That is
#: the whole reason it left, and it does not depend on the caveat being said
#: anywhere else.
#:
#: Where it IS said, exactly. On the human path, `_SWEEP_EXIT_NOTE`, on the
#: summary of a sweep that wrote a file - `build_backup` appends it to
#: `CommandResult.lines`, which only the `human` renderer prints, and returns
#: before it for `--out -`. On the machine path, the document's own `caveats`
#: key (`backup/types.py`, `SWEEP_CAVEATS`), written into every swept file and
#: therefore into `--format=json`'s `result`, which is the document plus the
#: path. Issue #53 added that second channel because the envelope has no
#: `lines` and the question is asked of the FILE long after the run. The
#: ndjson summary still carries counts, `complete` (with `reasons` when false), the path and the exit code
#: only, so a streaming consumer reads the caveat off the file that line names.
#:
#: None of that belongs in this string: putting it back here would state a
#: property of CV1 inside a warning about CV512, which is the misattribution
#: above.
#:
#: `tests/cli/test_backup.py` pins these claims against the document's
#: section, and says in its own docstring which kind of drift that catches.
_UNEXERCISED_REASON: Final[str] = (
    f"CV{HIGHEST_EXERCISED_CV + 1} and up answered on this bench on 2026-08-19, through the Z21 "
    f"opcode: the first full sweep got an answer for every CV from {HIGHEST_EXERCISED_CV + 1} to "
    f"{MAX_CV_Z21}, and the extended opcodes have never been seen to reply above "
    f"CV{HIGHEST_EXERCISED_CV} - and one value up there is corroborated: "
    f"CV{CORROBORATED_HIGH_CV}, agreed on by two encodings with different field layouts and "
    f"matching a third implementation's bytes; that is one CV out of five hundred, so the range "
    f"is thinly measured rather than unmeasured, and a value read up there is not backed by "
    f"anything the way CV{CORROBORATED_HIGH_CV} is; that does not mean those CVs do not work"
)

#: How many holes the incomplete report names before it stops counting them
#: out. Twelve fits a terminal line; the full lists live in the report's
#: `details` and in the file, so this trims the prose and never the data.
INCOMPLETE_LIST_MAX: Final[int] = 12

#: XpressNet's short/long address boundary: 1..99 ride in one byte.
SHORT_ADDRESS_MAX: Final[int] = 99

#: The pair a backup reports when it has nothing measured to report.
DEFAULT_PAGE: Final[CvPage] = (0, 0)

#: The CV31/CV32 pairs that mean "no special CV page is selected", so the
#: curated CVs above 256 are the NORMAL ones the catalog names.
#:
#: Both come from the ZIMO MS/MN manual: (0, 0) is "CV page 0 (main page)",
#: and (0, 1) is what the manual calls "Resetting the CV bank" (p. 69). The
#: reference MS450P22 rests at (0, 1) and REFUSES to leave it - measured
#: 2026-08-13, `cv write 32 0` was accepted by the station and read back as 1,
#: which the write verification caught. Treating only (0, 0) as neutral
#: therefore aborted every backup of a decoder in its normal state.
#:
#: That (0, 1) really is neutral is measured, not inferred from the manual's
#: wording, which contradicts itself elsewhere: on that bank CV287, CV395,
#: CV396 and CV397 read 55, 80, 15 and 14. The last two carry a documented
#: range of 0-29 and landed on F15/F14, a coherent volume-down/volume-up
#: pair - see docs/probe-results.md, "The ZIMO index bank rests at 0:1".
#: Anything else (a real page such as 145/2, which holds the audio filters)
#: still stops a backup, because there the same CV numbers mean something
#: the catalog does not name.
NEUTRAL_PAGES: Final[frozenset[CvPage]] = frozenset({(0, 0), (0, 1)})

#: How many times a leading read is asked before a missing acknowledgement is
#: taken for the answer: the two index selectors at this bound, CV29 and CV8
#: at `PLAN_SINGLETON_READS`. Each ask is its own service session, and the
#: programmer waits out the measured gap between two sessions by itself, so a
#: repeat here IS the wait - nothing in this file sleeps.
#:
#: Three is a bound, not a rate. What was measured, on the one decoder this
#: exists for (PIKO 52388; docs/probe-results.md, "A backup with extra passes
#: read all 80"): CV32 answered
#: on its third session in one backup and CV29 on its third in another, and
#: CV8 was not acknowledged in its leading reads in any of three backups -
#: one session in the first, which had no repeat, and three in each of the
#: other two - which is why CV8 no longer stops here. Three unanswered
#: sessions of one CV took 18.2 s in the 2026-12-05 run, so two selectors that
#: stay silent cost about 36 s rather than hanging the backup.
#:
#: This comment used to derive the number from "acknowledges about half its
#: reads, so three misses in a row are roughly one run in eight". Neither
#: figure was measured for a leading read. What the two logged backups show
#: for these one-CV sessions is 10 unanswered of 16 asked, where reads made in
#: shared sessions left about one row in six unacknowledged - so a rate from
#: one kind of read says nothing about the other, and no rate stands behind
#: this number at all.
SINGLETON_READS: Final[int] = 3

#: The same bound for the two leading reads the PLAN hangs on: CV29 (which
#: curated set) and CV8 (which catalog, which names). Larger than
#: `SINGLETON_READS` because a late answer to either cannot be applied - the
#: set is planned and the rows are named by then, and a value that arrives on
#: an extra pass ends the run incomplete (`planning_caveats`) - and because
#: each is one CV, so the bound costs one more session per silent ask and
#: nothing when the read answers.
#:
#: What was measured, on one decoder on one bench (docs/probe-results.md, "A
#: backup with extra passes read all 80"): in three backups of the PIKO 52388,
#: CV8 was never acknowledged in its leading reads - one session in the first
#: backup, three in each of the other two. The one time it was then seen to
#: answer, it was its fourth read, and that read was NOT a fourth session of
#: its own: it was a re-read inside a session shared with other CVs. CV29
#: answered on its third session once. Three unanswered CV8 sessions took
#: 18.2 s in that run, so a CV8 that stays silent to this bound costs about
#: 36 s where it cost about 18.
#:
#: Six is a choice, not a measurement. Nothing measured says how many one-CV
#: sessions CV8 needs, or that any number of them is enough: three were not,
#: both times three were tried, and a fourth, fifth or sixth has never been
#: run on the bench. In the two logged backups the leading one-CV sessions
#: went unanswered 10 times in 16. If CV8 keeps missing them, a backup of that
#: decoder spends the 36 s, still ends incomplete on a late CV8
#: (`planned_without_manufacturer`), and a second backup may end the same way
#: - which the warning says. Six is also as many reads as an ordinary CV gets
#: at the most `--retry-passes` accepts.
PLAN_SINGLETON_READS: Final[int] = 6

#: How many extra passes a backup makes over the CVs that ended `no_response`
#: for want of an acknowledgement, re-reading only those (`--retry-passes`).
#:
#: Four, for the curated set and for `--all` alike. What stands behind the
#: number is one decoder on one bench (PIKO 52388; docs/probe-results.md,
#: "A backup with extra passes read all 80" and "A fourth backup, with the
#: default two passes"), and nothing here predicts what a pass will fill:
#:
#: - Without passes, two backups of the 80 curated CVs left 13 and 14 rows
#:   unacknowledged, about one in six. ("About half" is the vendor tool's
#:   figure for eight single reads of CV7 and CV8, not a rate for a backup.)
#:   CV3, CV5, CV7, CV8 and CV57 were holes in both, where chance would share
#:   2.3; that is one pair of runs and shows nothing about those CVs.
#: - h2 (2026-12-05, `--retry-passes 5`) started from 12 holes. Pass 1 asked
#:   12 and filled 9; pass 2 asked 3 and filled 1; pass 3 asked 2 and filled
#:   none; pass 4 asked 2 and filled both. 80 of 80, and pass 5 did not run.
#: - h3 (2026-12-06, the then default of two) started from 15 holes. Pass 1
#:   filled 8, pass 2 the last 7. 35 of 35.
#:
#: Four is the smallest number that would have completed both runs. Three
#: would have changed neither: h2's third pass filled nothing. That is two
#: runs, not a rate, and four is not claimed to be enough for the next one; a
#: run that ends with holes says so and names the option. Passes past the
#: second cost time only when holes are left after it (in h2 about 25 s). No
#: sweep of that decoder exists; the only measured `--all` sweep, of the
#: reference ZIMO, had 1 unacknowledged CV in 1024, so for a sweep the number
#: is the curated one, not a measured one.
#:
#: What it costs follows the holes. A pass reads each remaining hole once,
#: `SERVICE_BATCH_SIZE` to a session. In that run the four passes - 19
#: re-reads in five sessions - took about 54 s of 280 s; a re-read inside a
#: session cost about 1.7 s whether it was acknowledged or not, and the first
#: row of each session arrived about 6 s after the row before it. The bound is
#: therefore the set itself: a run in which most CVs are not acknowledged
#: re-reads most of them on every pass and takes up to `passes + 1` times as
#: long - which the option's help and the sweep's question both say. Two cases
#: that would hit that bound for nothing are cut off before the first pass: a
#: run in which not one CV answered (an empty or unseated programming track
#: looks like that), and a collection that itself ended on a bench fault (see
#: `_Collection._retry_holes`).
#: A CV that never acknowledges (CV100 on the reference ZIMO, "CV100 does not
#: acknowledge, reproducibly") is read once more per pass and is a hole
#: afterwards exactly as before: the passes cannot tell it from a read that
#: would have answered next time, so they stop at the bound instead of
#: pretending to.
HOLE_PASSES: Final[int] = BACKUP_RETRY_PASSES_DEFAULT

#: The most `--retry-passes` accepts. A bound, not a rate: the one run with
#: passes needed four of them, so the ceiling sits one above the most that has
#: been seen to help. Every pass re-reads everything still silent, and a CV
#: that never acknowledges looks the same on its sixth read as on its first -
#: past this the answer is a second backup, not a longer one.
HOLE_PASSES_MAX: Final[int] = BACKUP_RETRY_PASSES_MAX

#: The ndjson line type of one re-read made by an extra pass. Additive: `cv`
#: lines are exactly as many, and mean exactly what they meant, as before the
#: passes existed. Named in `_meta` because the option's help documents it.
REREAD_LINE: Final[str] = BACKUP_REREAD_LINE

#: What a late CV29 or CV8 is told about the remedy, in the warning and in the
#: file's caveat. It used to be "back the decoder up again for a file planned
#: with the value", which is a prediction: on the one decoder this exists for,
#: CV8 was not acknowledged in its leading reads in any of three backups, and
#: the larger bound has not been run on the bench.
_SECOND_BACKUP_NOTE: Final[str] = (
    "A second backup plans with the value only if it answers in that run's leading reads, "
    "which nothing measured promises: that run may end the same way"
)

#: The warnings (and ndjson `event` names) a softened leading read produces.
#: Stable: a caller routes on these.
SINGLETON_RETRIED_EVENT: Final[str] = "backup.singleton_retried"
PAGE_UNKNOWN_EVENT: Final[str] = "backup.index_page_unknown"
CV29_UNKNOWN_EVENT: Final[str] = "backup.cv29_unknown"

#: The one warning that summarises the extra passes: how many ran, which CVs
#: they filled, which stayed holes. Stable, like the three above.
HOLES_RETRIED_EVENT: Final[str] = BACKUP_HOLES_RETRIED_EVENT

#: Said when CV29 or CV8 answered only on an extra pass. The value is recorded;
#: what the run had already decided without it is NOT decided again, and this
#: is the warning that says so.
LATE_ANSWER_EVENT: Final[str] = BACKUP_LATE_ANSWER_EVENT

#: `details.stopped` of `HOLES_RETRIED_EVENT` when a pass came back with CVs
#: nothing was sent for and no error of its own to blame - a session that
#: would not close, which the station layer reports as an event, not on a CV.
_STOPPED_NOT_ATTEMPTED: Final[str] = "not_attempted"

#: `details.stopped` when no pass was made because not one CV of the run had
#: answered. Zero answers is not the decoder the passes exist for - that one
#: answered five first reads in six - and re-reading everything would only
#: multiply the run's length.
STOPPED_NOTHING_ANSWERED: Final[str] = "nothing_answered"

#: The two leading CVs an extra pass may fill, and the name of the decision
#: each one had driven (`details.answers[].decided` of `LATE_ANSWER_EVENT`).
#: CV31 and CV32 are deliberately not here - see `_Collection._retry_holes`.
_LATE_DECISIONS: Final[dict[int, str]] = {29: "speed_table", MANUFACTURER_CV: "catalog"}

#: The row detail of an indexed CV a run did not read because it could not say
#: which register that number names.
PAGE_UNKNOWN_DETAIL: Final[str] = (
    "not read: CV31/CV32 did not both answer, so the index page is unknown and this CV "
    "number names a different register on each page"
)

#: The design's step 4, in read order: CV7/CV8 (version, manufacturer) and
#: CV250-253 (decoder type and the three serial bytes) fill the `decoder`
#: block. A failure here is a hole in that block, never an abort. CV8 is read
#: as a singleton ahead of the rest (it decides the plan), and CV250-253 are
#: in a run's plan only when the decoder is a ZIMO or of unknown make.
IDENTITY_CVS: Final[tuple[int, ...]] = (7, 8, 250, 251, 252, 253)

#: `decoder` block field -> the CV it is read from. `serial_bytes` is built
#: separately: it exists only when all three of CV251-253 answered.
DECODER_FIELD_CVS: Final[tuple[tuple[str, int], ...]] = (
    ("manufacturer_id", 8),
    ("decoder_version", 7),
    ("decoder_type", 250),
)
SERIAL_CVS: Final[tuple[int, ...]] = (251, 252, 253)

#: The `decoder` fields that are ZIMO's meaning of their CV and are written
#: only for a ZIMO (see `_decoder_block`). `manufacturer_id` and
#: `decoder_version` are NMRA's CV8 and CV7 and hold on any decoder.
ZIMO_DECODER_FIELDS: Final[frozenset[str]] = frozenset({"decoder_type"})

#: What an interrupted ndjson run exits with - read off the class, exactly as
#: `commands/monitor.py` does, so this file and `errors.py` cannot disagree.
_ABORTED_EXIT_CODE: Final[int] = exit_code_for(AbortedError.__new__(AbortedError))

#: What a delivered-but-incomplete buffered run exits with - read off
#: `BackupIncompleteError` the same way, because the buffered path marks its
#: outcome with this code instead of raising the class (see `_work`).
_INCOMPLETE_EXIT_CODE: Final[int] = exit_code_for(
    BackupIncompleteError.__new__(BackupIncompleteError)
)

#: The buffered envelope's warning name for a delivered-but-incomplete run.
_INCOMPLETE_WARNING: Final[str] = "backup.incomplete"

# Built once, at import time - the same B008 note as every command module.
_TARGET = global_option("--target")
_ADDRESS = global_option("--address")
_FORMAT = global_option("--format")
_JSON = global_option("--json")
_VERBOSE = global_option("--verbose")
_COLOR = global_option("--color")
_YES = global_option("--yes")
_NON_INTERACTIVE = global_option("--non-interactive")

_OUT_OPT = typer_option(BACKUP_OUT_OPT)
_ALL_OPT = typer_option(BACKUP_ALL_OPT)
_NOTE_OPT = typer_option(BACKUP_NOTE_OPT)
_FORCE_OPT = typer_option(BACKUP_FORCE_OPT)
_MODE_OPT = typer_option(BACKUP_MODE_OPT)
_PAGE_OPT = typer_option(BACKUP_PAGE_OPT)
_RETRY_PASSES_OPT = typer_option(BACKUP_RETRY_PASSES_OPT)


def utc_timestamp() -> str:
    """The `created_utc` the CLI stamps into the file. A module-level seam on
    purpose: the writer is a pure function of the document, so a test that
    pins this proves two consecutive backups byte-identical."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def monotonic_seconds() -> float:
    """The clock a sweep's progress and revised estimate are measured on.

    A module-level seam for the same reason `utc_timestamp` is one: the
    rendered duration is part of the contract a test pins, and a test cannot
    pin a real elapsed time. Monotonic rather than wall clock - a duration
    that goes backwards because NTP stepped the clock would report a
    negative rate.
    """
    return time.monotonic()


class _SweepReporter:
    """A sweep's stderr progress and its one revised estimate.

    Never stdout, in any format: the JSON document and the ndjson stream own
    that stream, and a progress line in either is a parse error at the other
    end. `progress_lines` is false for ndjson, where the stream already
    carries one line per CV and repeating it on stderr is noise; the revised
    estimate is reported in every format, because it is the only correction
    to a number the operator agreed to.
    """

    def __init__(
        self,
        total: int,
        *,
        stderr: TextIO,
        on_event: Callable[[str, dict[str, object]], None] | None = None,
        progress_lines: bool = True,
    ) -> None:
        self._total = total
        self._stderr = stderr
        self._on_event = on_event
        self._progress_lines = progress_lines
        self._started = monotonic_seconds()
        self._done = 0

    def observed(self) -> None:
        """One more CV reported. Called for every row the collection records,
        the CV31/CV32/CV29 singletons included - they cost the same seconds
        as any other read, and an estimate that pretended otherwise would be
        wrong by exactly what it left out."""
        self._done += 1
        if self._done == SWEEP_ESTIMATE_AFTER and self._done < self._total:
            self._revise()
        if self._progress_lines and self._done % SWEEP_PROGRESS_EVERY == 0:
            if self._done < self._total:
                self._say(
                    f"sweep: {self._done} of {self._total} CVs, "
                    f"about {format_duration(self._remaining())} left"
                )

    def finished(self) -> None:
        """The closing line of a sweep that ran to the end. An interrupted run
        gets no line here: the abort's own message says where the partial
        file went, and a "done" line above it would contradict it."""
        if self._progress_lines:
            elapsed = monotonic_seconds() - self._started
            self._say(
                f"sweep: {self._done} of {self._total} CVs read in {format_duration(elapsed)}"
            )

    def pass_starting(self, number: int, most: int, count: int) -> None:
        """An extra pass over the unacknowledged CVs is about to read `count`
        of them. Said in every format, like the revised estimate and for the
        same reason: every "about X left" line above counted one read per CV,
        the passes come on top of that, and a run started with `--yes` never
        saw the question that mentions them. The rate is the one this run has
        observed; the re-reads are not counted into the progress total."""
        more = estimate_seconds(count, self._rate()) if self._done else estimate_seconds(count)
        self._say(
            f"sweep: pass {number} of at most {most} over {count} unacknowledged "
            f"{'CV' if count == 1 else 'CVs'}, about {format_duration(more)} more"
        )

    def _revise(self) -> None:
        """The up-front estimate replaced by the observed rate, once.

        It never re-prompts. The operator already agreed to the sweep, and a
        question arriving mid-run on a stream nobody is watching is a hang,
        not a safeguard.
        """
        rate = self._rate()
        remaining = estimate_seconds(self._total - self._done, rate)
        self._say(
            f"sweep: revised estimate after {self._done} CVs - {rate:.2f} s per CV, "
            f"{format_duration(estimate_seconds(self._total, rate))} for all "
            f"{self._total} CVs, about {format_duration(remaining)} left"
        )
        if self._on_event is not None:
            self._on_event(
                _SWEEP_ESTIMATE_EVENT,
                {
                    "observed": self._done,
                    "total": self._total,
                    "seconds_per_cv": round(rate, 2),
                    "remaining_seconds": round(remaining),
                },
            )

    def _rate(self) -> float:
        return (monotonic_seconds() - self._started) / self._done

    def _remaining(self) -> float:
        return estimate_seconds(self._total - self._done, self._rate())

    def _say(self, line: str) -> None:
        print(line, file=self._stderr)


def resolve_backup_mode(mode_word: str, capabilities: Capabilities) -> ProgMode:
    """Backup's own AUTO rule - deliberately stricter than `station.resolve_mode`.

    `auto` resolves to POM only when `pom_read` is a MEASURED yes; `None`
    (unprobed) falls to the programming track, where `cv read`'s AUTO would
    try POM and record the outcome. One exploratory read is a fair probe; 80
    silent POM attempts at 6.7 s each is not a backup. An explicit
    `--mode pom` is refused only on a measured no (`pom_read_unsupported`), naming both
    remedies - the re-probe, and the programming track.
    """
    if mode_word == ProgMode.POM.value:
        if capabilities.pom_read is False:
            raise PomReadUnsupportedError(
                "POM reading is recorded as unavailable on this command station, and a "
                "backup will not send a whole set of reads down a channel measured not "
                "to answer",
                hint=(
                    "rerun `railctl doctor` to re-probe POM reading, or put the locomotive "
                    "on the programming track and back up with --mode service"
                ),
            )
        return ProgMode.POM
    if mode_word == ProgMode.SERVICE.value:
        return ProgMode.SERVICE
    return ProgMode.POM if capabilities.pom_read is True else ProgMode.SERVICE


def reachable_bound(mode: ProgMode, capabilities: Capabilities) -> int:
    """The highest CV the resolved mode can reach WITHOUT writing the decoder.

    Curated CVs above 255 live behind the ZIMO CV31/CV32 index page, and
    selecting a page writes the selectors - the one thing a backup never
    does. What gets past that is an encoding whose READ needs no selection,
    and there are two: the extended opcodes, and the Z21 16-bit opcode, which
    carries CV1..1024 in one field and is the FIRST thing
    `service_read_telegram` picks when it is proven. Either one, measured
    yes, lifts the bound.

    Checking only `service_ext_cv` was a defect until 2026-08-19: a station
    proving the Z21 opcode and nothing else recorded every curated CV above
    255 as skipped, with the detail "extended opcodes not probed" - true
    about the extended opcodes and false about the CV, which `cv read` would
    have read on that same station. It stayed invisible on this bench, where
    the doctor proves both. Found by the M11 review, because `sweep_bound`
    and this function then disagreed about the same CV.

    POM keeps the 255 bound: its native range is not the problem, the page
    selection is.
    """
    if mode is ProgMode.SERVICE and (
        capabilities.z21_cv_opcodes is True or capabilities.service_ext_cv is True
    ):
        return MAX_CV_EXT
    return MAX_CV_DIRECT


def _bound_detail(cv: int, mode: ProgMode, capabilities: Capabilities) -> str:
    """The recorded reason a curated CV past the bound was never attempted -
    three honest variants, because "extended opcodes unavailable" is an
    absent-capability claim only a measured `false` may make (the repo's
    founding rule): an unprobed pair gets "not probed", and a POM run's
    bound is about the page write a backup refuses, not the opcodes.
    Service mode with `service_ext_cv is True` never arrives here - the
    bound is `MAX_CV_EXT` and nothing is skipped."""
    base = f"cv {cv} > MAX_CV_DIRECT {MAX_CV_DIRECT}; "
    if mode is ProgMode.POM:
        return base + "indexed CVs need a CV31/CV32 page write, which a backup never performs"
    if capabilities.service_ext_cv is False:
        return base + "extended opcodes unavailable"
    return base + "extended opcodes not probed (run railctl doctor)"


class _Plan:
    """Everything decided BEFORE the station opens - a refusal here costs no port."""

    __slots__ = (
        "address",
        "argv",
        "declared_page",
        "hole_passes",
        "mode_word",
        "note",
        "path",
        "set_name",
    )

    def __init__(
        self,
        *,
        mode_word: str,
        declared_page: CvPage | None,
        address: int,
        path: Path | None,
        note: str | None,
        set_name: str,
        argv: list[str],
        hole_passes: int = HOLE_PASSES,
    ) -> None:
        #: `--retry-passes`, already checked against its bound.
        self.hole_passes = hole_passes
        self.mode_word = mode_word
        self.declared_page = declared_page
        self.address = address
        self.path = path
        self.note = note
        #: `"curated"` or `SWEEP_SET_NAME` - one word, decided once, reaching
        #: both the filename and the document's `set` key.
        self.set_name = set_name
        #: The invocation as typed, for any suggestion this run has to make
        #: after the plan exists - the sweep's confirmation among them.
        self.argv = argv

    @property
    def sweep(self) -> bool:
        return self.set_name == SWEEP_SET_NAME


def _typed_argv(
    address: int | None,
    *,
    out: str | None,
    note: str | None,
    sweep: bool,
    force: bool,
    mode_word: str,
    page_token: str | None,
    typed_globals: list[str],
    retry_passes: int = HOLE_PASSES,
) -> list[str]:
    """The invocation as typed, rebuilt as an argv array a suggestion can
    extend: `--address` and backup's own options first (in the order
    `_meta` declares them), then the global flags the operator actually
    typed, in registration order. `None` for an address not yet resolved (a
    refusal ahead of `require_address`) simply omits the flag rather than
    inventing a value.

    `force` is carried like every other flag because this argv is what the
    sweep's confirmation republishes: an operator who typed `--force` did so
    because the target file already exists, and a retry that drops the flag
    is refused by the overwrite check instead of running."""
    argv = ["railctl", "backup"]
    if address is not None:
        argv += ["--address", str(address)]
    if out is not None:
        argv += ["--out", out]
    if note is not None:
        argv += ["--note", note]
    if force:
        argv.append(BACKUP_FORCE_OPT.name)
    if sweep:
        argv.append(BACKUP_ALL_OPT.name)
    if mode_word != "auto":
        argv += ["--mode", mode_word]
    if page_token is not None:
        argv += ["--page", page_token]
    # Carried like `--mode`: only when it is not the default, which is the
    # one case where leaving it out changes what the suggested command does.
    if retry_passes != HOLE_PASSES:
        argv += [BACKUP_RETRY_PASSES_OPT.name, str(retry_passes)]
    return argv + typed_globals


def plan_backup(
    settings: Settings,
    *,
    mode_word: str,
    page_token: str | None,
    out: str | None,
    note: str | None,
    sweep: bool,
    force: bool,
    typed_globals: list[str],
    retry_passes: int = HOLE_PASSES,
) -> _Plan:
    """Validate the invocation and resolve the target path, station untouched.

    The overwrite refusal lives here on purpose: `backup_path` only resolves
    the path, and refusing AFTER the station opened would cost the operator
    an 80-read run - or a sweep's half hour - to learn the file already existed.
    The set name is decided here for the same reason: it is what names the
    file, so `--all` writes `loco-0003-all.json` and can never land on top of
    a curated backup.
    """
    prefix = ["railctl", "backup"]
    check_choice("mode", mode_word, BACKUP_MODE_OPT.enum or ())
    declared_page = parse_page(page_token, argv_hint=prefix)
    address = require_address(settings, argv_hint=prefix)
    set_name = SWEEP_SET_NAME if sweep else SET_NAME
    if not 0 <= retry_passes <= HOLE_PASSES_MAX:
        # The suggestion is the same invocation at the default: `_typed_argv`
        # leaves the flag out when it is not given a value to carry.
        raise UsageProblem(
            f"{BACKUP_RETRY_PASSES_OPT.name} must be between 0 and {HOLE_PASSES_MAX}, got "
            f"{retry_passes}; 0 turns the extra passes off, and the bound is what keeps a "
            f"CV that never acknowledges from being asked without end",
            suggestions=[
                _typed_argv(
                    address,
                    out=out,
                    note=note,
                    sweep=sweep,
                    force=force,
                    mode_word=mode_word,
                    page_token=page_token,
                    typed_globals=typed_globals,
                )
            ],
            details={
                "reason": "retry_passes_out_of_range",
                "retry_passes": retry_passes,
                "minimum": 0,
                "maximum": HOLE_PASSES_MAX,
            },
        )
    argv = _typed_argv(
        address,
        out=out,
        note=note,
        sweep=sweep,
        force=force,
        mode_word=mode_word,
        page_token=page_token,
        typed_globals=typed_globals,
        retry_passes=retry_passes,
    )
    path = backup_path(address, set_name, out)
    # `not force` guards this branch, so `argv` cannot already carry the flag
    # and appending it here produces one `--force`, never two.
    if path is not None and not force and path.exists():
        raise UsageProblem(
            f"{path} already exists; a backup never overwrites silently - pass --force "
            f"to replace it",
            suggestions=[[*argv, "--force"]],
            details={"reason": "backup_file_exists", "path": str(path)},
        )
    return _Plan(
        mode_word=mode_word,
        declared_page=declared_page,
        address=address,
        path=path,
        note=note,
        set_name=set_name,
        argv=argv,
        hole_passes=retry_passes,
    )


class _Context:
    """The document fields that come from the session, not from CV reads."""

    __slots__ = ("address", "capabilities", "created_utc", "link", "note", "tool")

    def __init__(self, station: Station, *, note: str | None, address: int) -> None:
        info = station_info(station)
        caps = station.capabilities
        self.created_utc = utc_timestamp()
        # `__version__`, not `metadata.version('railctl')`. The two agree only while the
        # installed distribution matches the source tree, and they stop agreeing the moment
        # the version is bumped in a checkout nobody has reinstalled - measured on the
        # 0.2.0 bump, where `railctl version` said 0.2.0 while this line stamped every file
        # `railctl 0.1.0`. A backup carries its `tool` string forward for years, so it must
        # name the code that wrote it rather than whatever wheel happens to be installed.
        self.tool = f"railctl {__version__}"
        self.note = note
        self.address = address
        self.link: dict[str, object] = {
            "identity": station.identity,
            "protocol": info.protocol,
            "protocol_version": info.protocol_version,
            "command_station_id": info.command_station_id,
        }
        # The six published keys, values straight off `Capabilities` - three
        # valued, never coerced: an unprobed capability lands in the file as
        # `null`, exactly as the doctor left it.
        self.capabilities: dict[str, object] = {
            "pom_read": caps.pom_read,
            "pom_result_channel": caps.pom_result_channel,
            "pom_echo_zero_based": caps.pom_echo_zero_based,
            "service_direct_cv": caps.service_direct_cv,
            "service_ext_cv": caps.service_ext_cv,
            "z21_cv_opcodes": caps.z21_cv_opcodes,
        }


class _Fill(NamedTuple):
    """One hole an extra pass filled: the CV, the pass (from 1) and the read
    attempts then standing behind the row. Sorts by CV."""

    cv: int
    number: int
    attempts: int


@dataclasses.dataclass(frozen=True, slots=True)
class _LeadingRead:
    """One of the four leading reads, however it ended.

    `sessions` is how many read attempts are known to stand behind it: one per
    ask, plus whatever the station layer says it already repeated inside an
    ask (`details.attempts`). In service mode each of those is a session of
    its own. Over POM this command asks once and the station layer makes its
    own attempts inside that one ask, so the count there is the station's
    (`details.attempts` of the POM read) and no `backup.singleton_retried` is
    emitted - nothing was asked twice by THIS command. The row's `attempts`
    therefore means "read attempts the station layer reports", in both modes.
    A lower bound for a read that ANSWERED - a result carries no count - which
    is why the station's own `service.session_retried` event is published
    beside it.
    """

    cv: int
    result: CvResult | None
    error: RailctlError | None
    sessions: int

    @property
    def value(self) -> int | None:
        return None if self.result is None else self.result.value


def _sessions_behind(error: RailctlError) -> int:
    attempts = error.details.get("attempts")
    return attempts if isinstance(attempts, int) and not isinstance(attempts, bool) else 1


def _elapsed_of(result: CvResult | None, error: RailctlError | None) -> float | None:
    """How long one read took, in seconds, or `None` when nobody timed it.

    A value's time is the result's own. A read that ended without one is
    timed by the station layer on the same clock from the same start and
    handed over on the error (`RailctlError.elapsed`) - a service-mode read
    whose telegram went out. Everything else is `None` and stays `None`: a
    POM failure, a refusal ahead of the telegram, a skipped row. This command
    does not time a read itself: from where it stands, the gap before a
    session and the read inside it are one interval, and a number that
    sometimes included the gap would not mean what `elapsed_ms` means on an
    answered row.
    """
    if result is not None:
        return result.elapsed
    return None if error is None else error.elapsed


#: One thing a collection decided because a leading read stayed silent: the
#: warning's name, its sentence and its details.
_Notice = tuple[str, str, dict[str, object]]


class _Collection:
    """Design C6 steps 2-5, with every row recorded AS IT ARRIVES.

    Incremental on purpose: `cv_read_many`'s return value dies with a
    KeyboardInterrupt, so the rows a Ctrl-C partial file needs are collected
    through `on_progress` while the batch is still running, never from the
    list a completed batch would have returned.
    """

    def __init__(
        self,
        station: Station,
        catalog: Mapping[int, CatalogEntry],
        *,
        mode: ProgMode,
        address: int,
        declared_page: CvPage | None,
        sweep_to: int | None = None,
        on_start: Callable[[int, ProgMode], None] | None = None,
        on_cv: Callable[[CvRecord, float | None], None] | None = None,
        on_notice: Callable[[str, dict[str, object]], None] | None = None,
        hole_passes: int = HOLE_PASSES,
        on_pass: Callable[[int, int, int], None] | None = None,
    ) -> None:
        self._station = station
        #: The bound on the extra passes; 0 makes none.
        self._hole_passes = hole_passes
        #: Told when an extra pass is about to start: its number, the bound,
        #: and how many CVs it will read. The sweep's stderr line.
        self._on_pass = on_pass
        #: The code of whatever ended a read group of the collection early - a
        #: short circuit, a busy station, a dead link - or the not-attempted
        #: marker when CVs came back unsent with no error to name. `None`
        #: while every group ran to its end. The extra passes are not made on
        #: top of it: see `_retry_holes`.
        self._bench_fault: str | None = None
        #: The CVs whose row is `no_response` BECAUSE no acknowledgement came -
        #: the only rows an extra pass may ask about again. A row that is
        #: `no_response` for total silence is not in here, nor is anything
        #: refused, failed or skipped. Kept as its own set because the row
        #: holds the station's text, not the class of what it raised.
        self._unacknowledged: set[int] = set()
        #: One caveat per leading value that answered only on an extra pass,
        #: after the set was planned without it. They go into the document,
        #: and a document that carries one is not complete - see
        #: `_note_late_answers`.
        self.planning_caveats: list[Caveat] = []
        #: Told about each notice as it is decided - the ndjson `event` line.
        self._on_notice = on_notice
        #: Every notice so far, in order, for the envelope a buffered run
        #: builds afterwards and for the error envelope of a run that failed.
        self.notices: list[_Notice] = []
        self._full_catalog = catalog
        #: What CV8 read, or `None` until it has - and for good if it did not
        #: answer. Unknown is neither ZIMO nor not-ZIMO, see `_adopt_manufacturer`.
        self.manufacturer_id: int | None = None
        #: The entries that decide what is READ (the curated plan) and what a
        #: row is CALLED. They differ only for an unknown manufacturer, which
        #: still reads ZIMO's CVs and names none of them. Both start at the
        #: NMRA view, so nothing named before CV8 is read can carry a ZIMO name.
        self._catalog = catalog_for(catalog, None)
        self._name_catalog = self._catalog
        self.mode = mode
        #: The sweep's bound, or `None` for a curated run. Decided before this
        #: object exists, because it needs measured capabilities and an
        #: operator's agreement, and both of those happen before the reads.
        self._sweep_to = sweep_to
        self.sweep_range: tuple[int, int] | None = None if sweep_to is None else (1, sweep_to)
        # Service mode acts on whatever stands on the programming track; the
        # address names the FILE there, never the read target.
        self._read_address = address if mode is ProgMode.POM else None
        self._declared_page = declared_page
        self._on_start = on_start
        self._on_cv = on_cv
        self.records: dict[int, CvRecord] = {}
        self.planned: tuple[int, ...] | None = None
        self.page: CvPage | None = None
        self.encoding: str | None = None
        #: The declared pair when it disagrees with what the decoder reads -
        #: the file records the measurement, and the disagreement is a warning.
        self.page_mismatch: CvPage | None = None
        self.speed_table_included = False

    def collect(self) -> None:
        selector_31 = self._leading_read(31)
        selector_32 = self._leading_read(32)
        # Both or neither: one selector alone names no page, and pairing a
        # measured CV31 with an assumed CV32 would be exactly the guess this
        # run exists not to make.
        if selector_31.value is not None and selector_32.value is not None:
            self._adopt_page((selector_31.value, selector_32.value))
        # The two reads the plan hangs on get the larger bound: once the set is
        # planned and the rows are named, a late answer can only be recorded.
        config_29 = self._leading_read(29, asks=PLAN_SINGLETON_READS)
        # CV8 before the plan, because the plan depends on it: ZIMO's catalog
        # is ZIMO's meaning of those CV numbers and nobody else's. Any failure
        # of it is a hole in the decoder block, never an abort - exactly as it
        # was when CV8 rode in the identity batch.
        manufacturer = self._leading_read(MANUFACTURER_CV, soft=True, asks=PLAN_SINGLETON_READS)
        self._adopt_manufacturer(manufacturer)
        planned = self._planned_cvs(config_29.value)
        self.planned = tuple(planned)
        # A sweep asks only for CVs inside its own bound, so nothing is ever
        # out of range there and `_bound_detail` has nothing to explain; the
        # curated list is the one that can name a CV the resolved mode cannot
        # reach.
        out_of_reach: list[int] = []
        if self._sweep_to is None:
            bound = reachable_bound(self.mode, self._station.capabilities)
            out_of_reach = [cv for cv in planned if cv > bound]
        # Decided ONCE, here, and used twice below - for the warning and for
        # the rows - so the two cannot give different reasons for one CV. A CV
        # this mode could not have reached anyway keeps that reason: it would
        # still be true on a known page.
        page_skipped: list[int] = []
        if self.page is None:
            page_skipped = [
                cv for cv in planned if cv in INDEXED_CV_RANGE and cv not in out_of_reach
            ]
            self._note_unknown_page(
                selector_31, selector_32, page_skipped, also_out_of_reach=out_of_reach
            )
        if config_29.value is None and self._sweep_to is None:
            self._note_unknown_cv29(planned)
        # For a sweep this is a fact about the RANGE, not about CV29 bit 4:
        # the speed-table CVs are inside every bound a sweep can take, so the
        # file carries them whether or not the decoder has the table selected.
        self.speed_table_included = any(
            entry.needs_speed_table
            for entry in (self._catalog.get(cv) for cv in planned)
            if entry is not None
        )
        if self._on_start is not None:
            self._on_start(len(planned), self.mode)
        for read in (selector_31, selector_32, config_29, manufacturer):
            self._record_leading(read)
        for cv in out_of_reach:
            self._record(
                CvRecord(
                    cv=cv,
                    name=self.name_for(cv),
                    status=ReadStatus.SKIPPED,
                    detail=_bound_detail(cv, self.mode, self._station.capabilities),
                ),
                None,
            )
        for cv in page_skipped:
            name, source = self.name_source(cv)
            self._record(
                CvRecord(
                    cv=cv,
                    name=name,
                    status=ReadStatus.SKIPPED,
                    source=source,
                    detail=PAGE_UNKNOWN_DETAIL,
                ),
                None,
            )
        remaining = [cv for cv in planned if cv not in self.records]
        self._batch([cv for cv in IDENTITY_CVS if cv in remaining])
        self._batch([cv for cv in remaining if cv not in IDENTITY_CVS])
        self._retry_holes()

    def _retry_holes(self) -> None:
        """The extra passes: read again what was not acknowledged, and only that.

        Bounded by `--retry-passes`, and over as soon as no hole is left. Each
        pass hands its CVs to `cv_read_many`, the same call the collection
        makes, so they share service sessions `SERVICE_BATCH_SIZE` at a time
        and the session gap is waited out by the programmer - never one
        session per CV.

        Programming track only. POM makes its own attempts inside every read
        (`Timing.pom_read_attempts`), each silent one costing seconds, and the
        failure this answers - a read that is not acknowledged and then is,
        when asked again - was measured in service mode; stacking passes on POM would
        multiply a timeout nobody measured a remedy for. The same rule the
        leading reads follow.

        What a pass may do to a row is one thing: turn `no_response` into
        `ok`. A re-read that is again not acknowledged leaves the row a hole
        with one more attempt on it. Anything else it meets - a short circuit,
        a busy station, a refusal - is about the bench and not about one CV:
        the row stays as the collection left it, no further pass is made, and
        the summary names the failure (`details.failed`, `details.stopped`).
        The file was already collected by then, and a failed EXTRA read must
        not be what costs the operator the file.

        CV31 and CV32 are left out. `cv_read_many` refuses them in a payload,
        so each would be a session of its own; and their late answer could
        change nothing but the label: the page was recorded unknown and the
        indexed CVs skipped, and filling the selector's row would turn that
        file "complete" with those CVs still unread. They keep their own
        `SINGLETON_READS` and stay holes, so the run stays incomplete.

        CV29 and CV8 do get their chance, after the larger bound of leading
        reads they already had (`PLAN_SINGLETON_READS`). When one answers
        late the value is RECORDED, nothing is re-planned, and the file is
        marked incomplete for it - see `_note_late_answers`.

        Two runs get no pass at all, and the summary says which
        (`passes: 0`, `details.stopped`, the holes under `not_reread`):

        - A collection that itself ended a read group on a bench fault. The
          station layer stops opening sessions after a short circuit, a busy
          station, a dead link or a session that would not close, because a
          fresh one "only buries the fault under copies of its own
          consequences" (`Programming.cv_read_many`). A pass is a fresh
          session, so the same rule holds here. What this cannot see is a
          close failure after the LAST group with every CV read: that is a
          station event and marks no CV. A pass then opens one session, meets
          the busy station, and ends as `stopped`.
        - A run in which not one CV answered. That is not a decoder that
          acknowledges most of its reads and misses some; it is an empty
          track or an unseated decoder, and the passes would multiply the
          whole run for nothing.
        """
        if self.mode is not ProgMode.SERVICE or self._hole_passes <= 0:
            return
        pending = sorted(cv for cv in self._unacknowledged if cv not in PAGE_SELECTOR_CVS)
        if not pending:
            return
        refusal = self._bench_fault
        if refusal is None and not any(
            record.status is ReadStatus.OK for record in self.records.values()
        ):
            refusal = STOPPED_NOTHING_ANSWERED
        if refusal is not None:
            self._note_holes_retried(
                0, holes=pending, filled=[], failed=[], silent=set(), stopped=refusal
            )
            return
        holes = list(pending)
        filled: list[_Fill] = []
        failed: list[tuple[int, str]] = []
        #: The CVs a pass really did read again and got no acknowledgement for.
        silent: set[int] = set()
        stopped: str | None = None
        passes = 0
        try:
            while pending and passes < self._hole_passes and stopped is None:
                passes += 1
                if self._on_pass is not None:
                    self._on_pass(passes, self._hole_passes, len(pending))
                pending, stopped = self._hole_pass(passes, pending, filled, failed, silent)
        except KeyboardInterrupt:
            stopped = AbortedError.code
            raise
        finally:
            # In a `finally` so an interrupted pass is still accounted for: the
            # rows it filled are in the partial file, and the envelope of the
            # abort carries this beside them.
            self._note_late_answers(filled)
            self._note_holes_retried(
                passes, holes=holes, filled=filled, failed=failed, silent=silent, stopped=stopped
            )

    def _hole_pass(
        self,
        number: int,
        cvs: list[int],
        filled: list[_Fill],
        failed: list[tuple[int, str]],
        silent: set[int],
    ) -> tuple[list[int], str | None]:
        """One pass over `cvs`. Returns the CVs still owed a read and, when the
        pass met something other than a missing acknowledgement, its code.
        `silent` gains every CV this pass read and got no acknowledgement for."""
        still: list[int] = []
        stopped: str | None = None
        unreached = False

        def take(outcome: CvReadOutcome) -> None:
            nonlocal stopped, unreached
            cv = outcome.spec.cv
            if outcome.result is not None:
                attempts = self._supersede(cv, number, result=outcome.result)
                filled.append(_Fill(cv=cv, number=number, attempts=attempts))
            elif outcome.error is None:
                # Never sent: the batch ended ahead of it. Not a second
                # silence, so the row and its count are left alone.
                unreached = True
            elif isinstance(outcome.error, DecoderNoAckError):
                self._supersede(cv, number, error=outcome.error)
                still.append(cv)
                silent.add(cv)
            else:
                code = type(outcome.error).code
                failed.append((cv, code))
                stopped = stopped or code

        seen: set[int] = set()

        def progress(update: tuple[int, int, CvReadOutcome]) -> None:
            seen.add(update[2].spec.cv)
            take(update[2])

        specs = [CvSpec(cv=cv, name=self.records[cv].name) for cv in cvs]
        try:
            outcomes = self._station.cv_read_many(
                specs, address=self._read_address, mode=self.mode, on_progress=progress
            )
        except RailctlError as exc:
            return still, type(exc).code
        for outcome in outcomes:
            if outcome.spec.cv not in seen:
                take(outcome)
        if unreached and stopped is None:
            stopped = _STOPPED_NOT_ATTEMPTED
        return still, stopped

    def _supersede(
        self,
        cv: int,
        number: int,
        *,
        result: CvResult | None = None,
        error: RailctlError | None = None,
    ) -> int:
        """Replace one hole's row with what pass `number` found for it, and
        return the attempts now standing behind it.

        Name and source are the row's own: they were decided when it was first
        recorded and a pass decides nothing. `attempts` is every read known to
        stand behind the row, the first one and the station layer's own
        repeats included - the same count the leading rows carry.
        """
        old = self.records[cv]
        before = old.attempts if isinstance(old.attempts, int) else 1
        if result is not None:
            attempts = before + 1
            self._unacknowledged.discard(cv)
            record = dataclasses.replace(
                old,
                status=ReadStatus.OK,
                value=result.value,
                detail=None,
                attempts=attempts,
                retry_pass=number,
            )
        else:
            attempts = before + (1 if error is None else _sessions_behind(error))
            record = dataclasses.replace(old, attempts=attempts, retry_pass=number)
        self._record(record, result, error)
        return attempts

    def _row_value(self, cv: int) -> int | None:
        """The value the row of `cv` holds now, a late fill included; `None`
        for a row without one and for a CV this run has no row for."""
        record = self.records.get(cv)
        return None if record is None else record.value

    def _note_late_answers(self, filled: list[_Fill]) -> None:
        """Say what a late CV29 or CV8 did NOT change, and mark the file for it.

        The choice was between applying a late answer and recording it, and it
        is recorded. Applying it means re-planning a backup that has already
        run: a late CV8 would rename rows already written to the stream and,
        for another make, un-read CVs that were read; a late CV29 would drop
        speed-table rows already in the file. Half of that cannot be done at
        all and the rest would leave a file no single rule describes. So the
        row gets its value, every decision stays as it was taken, and this
        warning names each one. The remedy it offers is a second backup, and
        whether that one gets the value in its leading reads is NOT measured:
        on the decoder this exists for, CV8 missed them in three backups of
        three (at one and at three sessions). The warning says so rather than
        promising a file planned WITH the value.

        Recorded is not the same as clean. Each late answer adds a planning
        caveat to the document (`planning_caveats`), and a document carrying
        one is not complete: the run ends `backup_incomplete` with the
        caveat's code under `details.reasons`, and the file says so by itself.
        Without that, a file planned without its manufacturer left the command
        as `complete: true`, exit 0 - and on the decoder this exists for, CV8
        was late in the one run that got it at all, so that was the normal
        ending. It is the same rule that keeps a late CV31/CV32 from
        completing a file, reached through the caveat because here every row
        IS `ok`.

        One thing does follow the row, because it is a statement of what was
        read and not a plan: the `decoder` block is built from the rows when
        the document is assembled, so a late CV8 is in it. That makes
        `catalog.family: "unknown"` beside a `decoder.manufacturer_id` a
        DEFINED combination - "CV8 answered after the rows were named". What
        `restore` then does with the file is said by
        `late_manufacturer_restore_note`, one case per make, and pinned by
        running `restore` on such a file.
        """
        answers: list[dict[str, object]] = []
        parts: list[str] = []
        for fill in filled:
            cv = fill.cv
            decided = _LATE_DECISIONS.get(cv)
            if decided is None:
                continue
            value = self.records[cv].value
            if value is None:  # a fill is an `ok` row; this narrows the type
                continue
            if cv == MANUFACTURER_CV:
                code = CAVEAT_PLANNED_WITHOUT_MANUFACTURER
                parts.append(
                    f"CV{cv} = {value} answered on pass {fill.number}, after the rows had "
                    f"been named for a decoder of unknown make: the names and sources stay "
                    f'as they are and catalog.family stays "unknown", while the decoder '
                    f"block, which is built from the rows, does carry the value. The file "
                    f"is marked incomplete for it (caveat {code}): "
                    f"{late_manufacturer_restore_note(value)}"
                )
                message = (
                    f"CV{cv} (manufacturer) was not acknowledged in its leading reads and "
                    f"answered only on extra pass {fill.number} (it reads {value}), after "
                    f"this file's set had been planned and its rows named for a decoder of "
                    f"unknown make: the ZIMO-specific CVs are in the file unnamed (source "
                    f'sweep), catalog.family is "unknown", and the decoder block carries '
                    f"the late value. Every row may be ok and this is still not the file a "
                    f"backup planned with CV{cv} would have written, so it is not "
                    f"complete. {_SECOND_BACKUP_NOTE}"
                )
            elif self._sweep_to is None:
                code = CAVEAT_PLANNED_WITHOUT_CV29
                parts.append(
                    f"CV{cv} = {value} answered on pass {fill.number}, after the "
                    f"speed-table CVs had been read without it: they stay in the file and "
                    f"speed_table_included stays true, and CV{cv} now says whether the "
                    f"decoder has the table selected. The file is marked incomplete for it "
                    f"(caveat {code}): {late_cv29_restore_note(self._row_value(MANUFACTURER_CV))}"
                )
                message = (
                    f"CV{cv} was not acknowledged in its leading reads and answered only "
                    f"on extra pass {fill.number} (it reads {value}), after this file's "
                    f"set had been planned without it: the speed-table CVs were read "
                    f"whether or not CV{cv} selects the table, and speed_table_included "
                    f"says they are in the file, not that the decoder uses them. This is "
                    f"not the file a backup planned with CV{cv} would have written, so it "
                    f"is not complete. {_SECOND_BACKUP_NOTE}"
                )
            else:
                # A sweep reads its whole range whatever CV29 says: nothing
                # hung on it, so there is no decision to report and nothing
                # was planned without it.
                continue
            self.planning_caveats.append(Caveat(code=code, message=message))
            answers.append(
                {
                    "cv": cv,
                    "value": value,
                    "pass": fill.number,
                    "decided": decided,
                    "caveat": code,
                }
            )
        if not answers:
            return
        self._notice(
            LATE_ANSWER_EVENT,
            "; ".join(parts) + f". Nothing already decided was decided again. "
            f"{_SECOND_BACKUP_NOTE}",
            {"answers": answers},
        )

    def _note_holes_retried(
        self,
        passes: int,
        *,
        holes: list[int],
        filled: list[_Fill],
        failed: list[tuple[int, str]],
        silent: set[int],
        stopped: str | None,
    ) -> None:
        """The one summary of the passes. `holes` is every CV that was owed a
        re-read, and each of them lands in exactly one list:

        - `filled`: a pass got a value;
        - `unanswered`: a pass READ it again and again got no acknowledgement;
        - `failed`: its re-read met something else (a short, a busy station);
        - `not_reread`: no pass asked for it - the pass ended ahead of it, or
          no pass was made at all.

        The last two are not second silences, and a warning that counted them
        as "still did not answer" would state a measurement nobody took.
        """
        # In CV order, like every other list here: one pass fills in that
        # order already, but two passes interleave.
        filled = sorted(filled)
        got = [fill.cv for fill in filled]
        broke = {cv for cv, _ in failed}
        rest = [cv for cv in holes if cv not in got and cv not in broke]
        unanswered = [cv for cv in rest if cv in silent]
        not_reread = [cv for cv in rest if cv not in silent]
        details: dict[str, object] = {
            "passes": passes,
            "max_passes": self._hole_passes,
            # Handed to a pass. With no pass made, nothing was.
            "retried": list(holes) if passes else [],
            "filled": [
                {"cv": fill.cv, "pass": fill.number, "attempts": fill.attempts} for fill in filled
            ],
            "unanswered": [
                {"cv": cv, "attempts": self.records[cv].attempts or 1} for cv in unanswered
            ],
        }
        if not_reread:
            details["not_reread"] = not_reread
        if failed:
            details["failed"] = [{"cv": cv, "code": code} for cv, code in failed]
        if stopped is not None:
            details["stopped"] = stopped

        def listed(cvs: list[int]) -> str:
            text = ", ".join(f"CV{cv}" for cv in cvs[:INCOMPLETE_LIST_MAX])
            if len(cvs) > INCOMPLETE_LIST_MAX:
                text += f" and {len(cvs) - INCOMPLETE_LIST_MAX} more"
            return text

        count = f"{len(holes)} {'CV was' if len(holes) == 1 else 'CVs were'} not acknowledged"
        if passes == 0:
            if stopped == STOPPED_NOTHING_ANSWERED:
                why = (
                    "not one CV of this run answered, which is not a decoder that "
                    "acknowledges some of its reads - more likely nothing is seated on the "
                    f"programming track - and {self._hole_passes} more "
                    f"{'pass' if self._hole_passes == 1 else 'passes'} over all of them would "
                    "only lengthen the run"
                )
            else:
                why = (
                    f"the collection itself ended a group of reads early ({stopped}), and "
                    f"another service session on top of that fault would only repeat it"
                )
            self._notice(
                HOLES_RETRIED_EVENT,
                f"{count} and none was read again ({listed(not_reread)}): {why}. They stay "
                f"no_response - unknown, not absent",
                details,
            )
            return
        message = (
            f"{count} and read again, sharing service sessions as the first reads did, in "
            f"{passes} extra {'pass' if passes == 1 else 'passes'} of at most "
            f"{self._hole_passes}: "
        )
        message += f"{len(got)} answered ({listed(got)})" if got else "none answered"
        if unanswered:
            message += (
                f", and {len(unanswered)} still did not ({listed(unanswered)}) and stay "
                f"no_response - a CV that never acknowledges a read looks exactly like this, "
                f"so they are unknown, not absent"
            )
        if broke:
            message += (
                f". {len(broke)} met a different failure when read again "
                f"({listed(sorted(broke))}) and keep the row the collection gave them"
            )
        if not_reread:
            message += (
                f". {len(not_reread)} {'was' if len(not_reread) == 1 else 'were'} not read "
                f"again ({listed(not_reread)}): the passes ended before reaching them, so "
                f"their rows are the collection's own"
            )
        if stopped is not None:
            message += (
                f". The passes ended early ({stopped}); the rows are as the last completed "
                f"read left them"
            )
        self._notice(HOLES_RETRIED_EVENT, message, details)

    def _adopt_page(self, page: CvPage) -> None:
        if page not in NEUTRAL_PAGES and self._declared_page is None:
            neutral = ", ".join(f"{high}:{low}" for high, low in sorted(NEUTRAL_PAGES))
            raise IndexPageRequiredError(
                f"the decoder sits on CV page CV31={page[0]} CV32={page[1]}, not on a "
                f"neutral bank ({neutral}); the curated CVs above 256 would not mean "
                f"what the catalog names them there, and a backup never writes the "
                f"selectors, so rerun with --page {page[0]}:{page[1]} to acknowledge it",
                details={
                    "page": list(page),
                    "neutral_pages": [list(p) for p in sorted(NEUTRAL_PAGES)],
                },
            )
        if self._declared_page is not None and self._declared_page != page:
            self.page_mismatch = self._declared_page
        self.page = page

    def _notice(self, name: str, message: str, details: dict[str, object]) -> None:
        self.notices.append((name, message, details))
        if self._on_notice is not None:
            self._on_notice(name, dict(details))

    def _note_unknown_page(
        self,
        selector_31: _LeadingRead,
        selector_32: _LeadingRead,
        not_read: list[int],
        *,
        also_out_of_reach: list[int],
    ) -> None:
        """`not_read` is exactly the rows recorded with `PAGE_UNKNOWN_DETAIL`.

        It used to be every planned CV in 257..512, including the ones the
        resolved mode cannot reach at all - whose rows say THAT, not this. The
        warning then counted fourteen CVs as left unread for the page while
        all fourteen rows gave the mode's bound as the reason.
        """
        silent = " and ".join(
            f"CV{read.cv}" for read in (selector_31, selector_32) if read.value is None
        )
        window = f"{INDEXED_CV_RANGE.start}..{INDEXED_CV_RANGE[-1]}"
        unreachable = sum(1 for cv in also_out_of_reach if cv in INDEXED_CV_RANGE)
        beyond = (
            f" ({unreachable} more planned CVs in that window are out of this mode's reach "
            f"whatever the page, and their rows say so)"
            if unreachable
            else ""
        )
        details: dict[str, object] = {
            "cv31": selector_31.value,
            "cv32": selector_32.value,
            "not_read": not_read,
        }
        declared = ""
        if self._declared_page is not None:
            # Refusing to take `--page` for a measurement is the point; saying
            # nothing about having dropped it was the gap.
            high, low = self._declared_page
            details["declared"] = [high, low]
            declared = (
                f". --page {high}:{low} was given, and was neither checked against the "
                f"decoder nor used: a declared page is not a measured one"
            )
        self._notice(
            PAGE_UNKNOWN_EVENT,
            f"{silent} did not answer, so which CV31/CV32 index page the decoder is on is "
            f"unknown - not the default page and not another one. {len(not_read)} planned "
            f"CVs in {window} were not read for that reason, because the same number names "
            f"a different register on each page{beyond}; the file says "
            f'"page_known": false and its page pair is a placeholder{declared}. Back the '
            f"decoder up again once both selectors answer",
            details,
        )

    def _note_unknown_cv29(self, planned: list[int]) -> None:
        speed_table = [
            cv
            for cv in planned
            if (entry := self._catalog.get(cv)) is not None and entry.needs_speed_table
        ]
        self._notice(
            CV29_UNKNOWN_EVENT,
            f"CV29 was not acknowledged in its leading reads, so the set was planned "
            f"without knowing whether the decoder uses its own speed table. The "
            f"{len(speed_table)} speed-table CVs were read as well rather "
            f"than left out on a guess; speed_table_included says they are in the file, "
            f"not that the decoder has the table selected",
            {"speed_table_cvs": speed_table},
        )

    def _planned_cvs(self, cv29: int | None) -> list[int]:
        """Every CV this run answers for, ascending.

        `cv29` is `None` when CV29 never answered. The curated set is then
        every entry of the catalog in force, speed table included: which of
        the two sets applies is exactly what was not measured, and reading
        the larger one loses nothing, where assuming "no speed table" would
        silently drop CVs the decoder may be running on.

        The whole swept range for `--all`, the curated set CV29 selects
        otherwise. CV31 and CV32 stay IN the swept range - they are read as
        singletons above, and the `remaining` filter is what keeps them out
        of a batch payload, which `cv_read_many` refuses. Holding the full
        range here is what makes `summary.requested`, the stream's `total`
        and the rows an interrupt fills in all mean the same set.
        """
        if self._sweep_to is not None:
            return list(range(1, self._sweep_to + 1))
        if cv29 is None:
            return sorted(self._catalog)
        return curated_cvs(self._catalog, cv29)

    def _adopt_manufacturer(self, outcome: _LeadingRead) -> None:
        """Decide, from CV8, which catalog entries this run reads and names.

        ZIMO (145): all of them, as before. Another maker: the NMRA entries
        only - ZIMO's CV250-253, CV56, CV265 and the rest mean other things
        there and are neither read by a curated run nor named by a sweep.
        Unknown (CV8 silent or failed): NEITHER answer. The curated run still
        reads ZIMO's CVs, because the decoder may well be one and a backup
        that dropped them would lose data on a guess, but it names none of
        them: those rows are `cv0251`-style and marked `sweep`, the shape a
        value nothing documents already has.

        What keeps such a file from being written back is NOT that label:
        `restore` never reads a row's `source`. It is the `decoder` block,
        which carries no `manufacturer_id` when CV8 never answered, so
        restore's identity gate refuses the whole file. When CV8 answers on a
        later pass (`late_manufacturer_id`) the block does carry it, and what
        holds the file back then is that it is marked incomplete - see
        `_note_late_answers` and `late_manufacturer_restore_note`.
        """
        self.manufacturer_id = outcome.value
        zimo = is_zimo(self.manufacturer_id)
        self._name_catalog = catalog_for(self._full_catalog, self.manufacturer_id)
        self._catalog = self._full_catalog if zimo is None else self._name_catalog

    def withheld(self) -> tuple[int, ...]:
        """The ZIMO-specific CVs of this run's set that carry no ZIMO name:
        read unnamed for an unknown maker, not read by a curated run of
        another one. Empty for a ZIMO, and before CV8 was asked."""
        if is_zimo(self.manufacturer_id) or self.planned is None:
            return ()
        zimo_only = zimo_specific_cvs(self._full_catalog)
        if self._sweep_to is not None:
            return tuple(cv for cv in self.planned if cv in zimo_only)
        return tuple(sorted(zimo_only))

    @property
    def late_manufacturer_id(self) -> int | None:
        """CV8's value when it answered only on an extra pass, else `None`.

        `manufacturer_id` is what the run DECIDED with and stays `None` then;
        this is what the row holds. Two fields because they are two facts: the
        names in the file follow the first, the decoder block the second.
        """
        if self.manufacturer_id is not None:
            return None
        record = self.records.get(MANUFACTURER_CV)
        return None if record is None else record.value

    def name_source(self, cv: int) -> tuple[str, str]:
        """The `name` and `source` one CV's row carries.

        The catalog's slug where the entries that apply to THIS decoder name
        it - so a sweep's file diffs against a curated backup by name - and
        `cv0617`, marked `sweep` so `restore` can refuse to write back a
        value nothing documents, everywhere else. On a curated run of a ZIMO
        or of another maker every planned CV is named; the unnamed ones are
        ZIMO's CVs read for a decoder whose maker is unknown.
        """
        return sweep_name(cv, self._name_catalog)

    def name_for(self, cv: int) -> str:
        return self.name_source(cv)[0]

    def _leading_read(
        self, cv: int, *, soft: bool = False, asks: int = SINGLETON_READS
    ) -> _LeadingRead:
        """One of CV31, CV32, CV29 and CV8, asked up to `asks` times:
        `SINGLETON_READS` for the selectors, `PLAN_SINGLETON_READS` for the
        two the plan hangs on.

        Only a missing acknowledgement is asked again, and only in service
        mode: that is the failure measured to come and go on this station
        (`errors.EXIT_CODES`), each ask is a session of its own, and the
        programmer waits out the session gap before it opens the next. POM
        makes its own attempts and has no such gap, so there it is asked once.

        A read that never answers is returned as a hole, not raised - the
        caller records it `no_response` and treats what hung on it as unknown.
        Every OTHER failure keeps its old meaning: total silence, a refusal
        and a short circuit say something about the bench rather than about
        one CV, and stop the run with the same placement guidance `cv read`
        attaches. `soft` is CV8's rule, where any failure is a hole.
        """
        asks = asks if self.mode is ProgMode.SERVICE else 1
        sessions = 0
        read: _LeadingRead | None = None
        asked = 0
        while read is None:
            asked += 1
            try:
                result = self._station.cv_read(cv, address=self._read_address, mode=self.mode)
            except DecoderNoAckError as exc:
                sessions += _sessions_behind(exc)
                if asked >= asks:
                    read = _LeadingRead(cv=cv, result=None, error=exc, sessions=sessions)
            except RailctlError as exc:
                if not soft:
                    if asked > 1:
                        # BEFORE the raise. The run ends here, and the error
                        # envelope is built from the notices gathered so far:
                        # said after the loop, as it first was, this one was
                        # never said at all, and a read that had been asked
                        # three times aborted looking like one asked once.
                        self._note_retried(
                            cv,
                            sessions + 1,
                            answered=False,
                            ending=(
                                f"the last read failed for a different reason "
                                f"({type(exc).code}) and stopped the run"
                            ),
                        )
                    raise _with_guidance(exc, mode=self.mode) from None
                read = _LeadingRead(cv=cv, result=None, error=exc, sessions=sessions + 1)
            else:
                read = _LeadingRead(cv=cv, result=result, error=None, sessions=sessions + 1)
        if asked > 1:
            if read.result is not None:
                ending = "it answered on the last one"
            elif isinstance(read.error, DecoderNoAckError):
                # Past tense on purpose: an extra pass may still fill this row,
                # and the sentence is published either way.
                ending = "it never answered in them, and was recorded as no_response"
            else:
                ending = "the last read failed for a different reason, and the row records it"
            self._note_retried(cv, read.sessions, answered=read.result is not None, ending=ending)
        return read

    def _note_retried(self, cv: int, sessions: int, *, answered: bool, ending: str) -> None:
        self._notice(
            SINGLETON_RETRIED_EVENT,
            f"CV{cv} was not acknowledged and was read again, each time in a new "
            f"service session after the session gap - {sessions} sessions in all; {ending}",
            {"cv": cv, "attempts": sessions, "answered": answered},
        )

    def _record_leading(self, read: _LeadingRead) -> None:
        # Named here, after CV8 was adopted, so the row carries the name the
        # catalog in force gives it - the same call every batch row goes through.
        name, source = self.name_source(read.cv)
        outcome = CvReadOutcome(
            spec=CvSpec(cv=read.cv, name=name), result=read.result, error=read.error
        )
        record = record_for(outcome, source=source)
        if read.sessions > 1:
            record = dataclasses.replace(record, attempts=read.sessions)
        if isinstance(read.error, DecoderNoAckError):
            self._unacknowledged.add(read.cv)
        self._note_bench_fault(outcome)
        self._record(record, read.result, read.error)

    def _note_bench_fault(self, outcome: CvReadOutcome) -> None:
        """Remember that the collection met something no later session can
        survive. Either mark is enough: the error the station layer ends a
        batch on, or a CV it handed back unsent - which is how the CVs behind
        that error, and the ones behind a session that would not close, come
        back. The first code is kept; it is the cause, the rest its wake."""
        if self._bench_fault is not None or outcome.result is not None:
            return
        if outcome.error is None:
            self._bench_fault = _STOPPED_NOT_ATTEMPTED
        elif isinstance(outcome.error, BATCH_ENDING_ERRORS):
            self._bench_fault = type(outcome.error).code

    def _record(
        self, record: CvRecord, result: CvResult | None, error: RailctlError | None = None
    ) -> None:
        if result is not None and self.encoding is None:
            # `cv_encoding` is the encoding of the FIRST ok read (design C4).
            self.encoding = result.encoding.name
        self.records[record.cv] = record
        if self._on_cv is not None:
            self._on_cv(record, _elapsed_of(result, error))

    def _batch(self, cvs: list[int]) -> None:
        named = {cv: self.name_source(cv) for cv in cvs}
        specs = [CvSpec(cv=cv, name=named[cv][0]) for cv in cvs]

        def record(outcome: CvReadOutcome) -> None:
            if isinstance(outcome.error, DecoderNoAckError):
                self._unacknowledged.add(outcome.spec.cv)
            self._note_bench_fault(outcome)
            self._record(
                record_for(outcome, source=named[outcome.spec.cv][1]),
                outcome.result,
                outcome.error,
            )

        def progress(update: tuple[int, int, CvReadOutcome]) -> None:
            record(update[2])

        outcomes = self._station.cv_read_many(
            specs, address=self._read_address, mode=self.mode, on_progress=progress
        )
        # The real station reports every spec through `on_progress`, so this
        # loop records nothing new there; it is the fallback for a facade that
        # only returns the finished list.
        for outcome in outcomes:
            if outcome.spec.cv not in self.records:
                record(outcome)


def _decoder_block(records: Mapping[int, CvRecord]) -> dict[str, object]:
    """The `decoder` block, holes omitted: a field whose CV did not answer is
    absent, and `serial_bytes` exists only when all three bytes are `ok`.

    `decoder_type` and `serial_bytes` are ZIMO's meanings of CV250-253 and are
    written only for a decoder whose CV8 read 145. Another maker's CV250-253
    are that maker's own settings, not a type and a serial, and a file that
    called them a type and a serial would hand `restore` an identity gate over
    configuration bytes; an unknown maker's are not known to be either. Both
    stay absent then - the reader already accepts that, it is a v1 file."""
    block: dict[str, object] = {}
    zimo = False
    for field, cv in DECODER_FIELD_CVS:
        record = records.get(cv)
        if record is None or record.value is None:
            continue
        if field == "manufacturer_id":
            zimo = is_zimo(record.value) is True
        if field in ZIMO_DECODER_FIELDS and not zimo:
            continue
        block[field] = record.value
    serial = [records.get(cv) for cv in SERIAL_CVS]
    if zimo and all(record is not None and record.value is not None for record in serial):
        block["serial_bytes"] = [record.value for record in serial]  # type: ignore[union-attr]
    return block


def _document(
    collection: _Collection, context: _Context, *, set_name: str, interrupted: bool = False
) -> BackupDocument:
    records = dict(collection.records)
    if interrupted:
        # The rows the interrupt cut off: `skipped` with the not-attempted
        # detail, so the partial file still answers for every planned CV and
        # `summary.requested` keeps meaning "the whole set that was planned" -
        # the curated list, or the swept range.
        for cv in collection.planned or ():
            if cv not in records:
                name, source = collection.name_source(cv)
                records[cv] = CvRecord(
                    cv=cv,
                    name=name,
                    status=ReadStatus.SKIPPED,
                    source=source,
                    detail=NOT_ATTEMPTED_DETAIL,
                )
    kind = "short" if context.address <= SHORT_ADDRESS_MAX else "long"
    return BackupDocument(
        created_utc=context.created_utc,
        tool=context.tool,
        note=context.note,
        loco={"address": context.address, "kind": kind},
        # The profile that named this file's rows, as CV8 decided it for the
        # run: ZIMO's family, "nmra" for another make, "unknown" when CV8 never
        # answered. A record only - no reader acts on it.
        catalog={"family": family_for(collection.manufacturer_id), "schema": CATALOG_SCHEMA},
        set_name=set_name,
        mode=collection.mode.value,
        cv_encoding=collection.encoding,
        page=collection.page or DEFAULT_PAGE,
        speed_table_included=collection.speed_table_included,
        sweep_range=collection.sweep_range,
        link=context.link,
        capabilities=context.capabilities,
        decoder=_decoder_block(records),
        cvs=tuple(records.values()),
        interrupted=interrupted,
        # Off the SET, not off the rows. A sweep's zeroes are the reason the
        # caveat exists, but a sweep that happened to read no zero at all is
        # still a document whose zeroes would have been unprovable - and a
        # key that came and went with the values would leave a consumer
        # unable to tell a sweep without zeroes from a file written before
        # the key existed.
        #
        # The planning caveats are the other kind: one per leading value that
        # answered only on an extra pass, and they make the document
        # incomplete (`BackupDocument.summary`).
        caveats=(
            *(SWEEP_CAVEATS if set_name == SWEEP_SET_NAME else ()),
            *collection.planning_caveats,
        ),
        # `page` above falls back to the placeholder pair; this is what says so.
        page_known=collection.page is not None,
    )


class _BackupRun:
    """One run's mutable state, shared by the buffered and the ndjson paths so
    a `finally` can still say what was collected and where it was written."""

    def __init__(
        self,
        plan: _Plan,
        catalog: Mapping[int, CatalogEntry],
        *,
        settings: Settings,
        on_start: Callable[[int, ProgMode], None] | None = None,
        on_cv: Callable[[CvRecord, float | None], None] | None = None,
        on_event: Callable[[str, dict[str, object]], None] | None = None,
        on_notice: Callable[[str, dict[str, object]], None] | None = None,
    ) -> None:
        #: How the collection's notices are published as they are decided.
        self._on_notice = on_notice
        self.plan = plan
        self._catalog = catalog
        self._settings = settings
        self._on_start = on_start
        self._on_cv = on_cv
        #: How this run publishes a named event AS IT HAPPENS - the ndjson
        #: stream's `event` line. The buffered formats have no such channel,
        #: so what they must carry is stashed for the envelope instead.
        self._on_event = on_event
        self._reporter: _SweepReporter | None = None
        self.collection: _Collection | None = None
        self.document: BackupDocument | None = None
        self.text: str | None = None
        self.written: Path | None = None
        #: The `sweep.unexercised_range` warning's message and details, for a
        #: buffered envelope to publish after the run.
        self.unexercised: tuple[str, dict[str, object]] | None = None

    def execute(self, station: Station, output: OutputContext) -> None:
        plan = self.plan
        resolved = resolve_backup_mode(plan.mode_word, station.capabilities)
        if resolved is ProgMode.POM:
            # The same pre-flight every POM cv command runs (design L6): a
            # speed already sitting in the refresh buffer is exactly what a
            # POM telegram must not join.
            preflight(station, speed=None, action="a main-track (POM) CV backup")
        else:
            print(PROG_TRACK_NOTICE, file=output.stderr)
        sweep_to = self._plan_sweep(station, output, resolved) if plan.sweep else None
        context = _Context(station, note=plan.note, address=plan.address)
        collection = _Collection(
            station,
            self._catalog,
            mode=resolved,
            address=plan.address,
            declared_page=plan.declared_page,
            sweep_to=sweep_to,
            on_start=self._on_start,
            on_cv=self._cv_callback(),
            on_notice=self._on_notice,
            hole_passes=plan.hole_passes,
            on_pass=None if self._reporter is None else self._reporter.pass_starting,
        )
        self.collection = collection
        try:
            collection.collect()
        except KeyboardInterrupt:
            self._abort(context)
        if self._reporter is not None:
            self._reporter.finished()
        self.document = _document(collection, context, set_name=plan.set_name)
        self.text = write_backup(self.document)
        if plan.path is not None:
            write_backup_to(self.document, plan.path)
            self.written = plan.path

    def _plan_sweep(self, station: Station, output: OutputContext, mode: ProgMode) -> int:
        """The bound, the warning and the question - in that order, and all
        three before the first read.

        None of it can happen earlier than this. The bound comes from
        MEASURED capabilities, and those are only known once the port is
        open, so a sweep planned at the desk would be a guess about how many
        CVs to read. The warning goes out ahead of the question on purpose:
        an operator agreeing to half an hour of reads should already know
        which part of the range rests on a single corroborated value.
        """
        bound = sweep_bound(mode, station.capabilities)
        if bound > HIGHEST_EXERCISED_CV:
            self._warn_unexercised(bound, output)
        self._confirm_sweep(bound, output, mode)
        self._reporter = _SweepReporter(
            bound,
            stderr=output.stderr,
            on_event=self._on_event,
            # The ndjson stream already carries one line per CV on stdout.
            progress_lines=output.fmt != "ndjson",
        )
        return bound

    def _warn_unexercised(self, bound: int, output: OutputContext) -> None:
        """Said ONCE, on every channel this run has, before the reads start."""
        details: dict[str, object] = {
            "from": HIGHEST_EXERCISED_CV + 1,
            "to": bound,
            "reason": _UNEXERCISED_REASON,
        }
        message = (
            f"the sweep reaches CV{bound}, past CV{HIGHEST_EXERCISED_CV}: {_UNEXERCISED_REASON}"
        )
        self.unexercised = (message, details)
        print(f"sweep: {message}", file=output.stderr)
        if self._on_event is not None:
            self._on_event(_SWEEP_UNEXERCISED_EVENT, dict(details))

    def _confirm_sweep(self, bound: int, output: OutputContext, mode: ProgMode) -> None:
        """Ask before a long sweep (design L6). `confirm` returns at once with
        `--yes`, and raises rather than blocking when stdin is not a
        terminal, so this never hangs a scripted run."""
        seconds = estimate_seconds(bound)
        if seconds <= SWEEP_CONFIRM_SECONDS:
            return
        confirm(
            f"sweep {bound} CVs (CV1..CV{bound}) off the decoder - about "
            f"{format_duration(seconds)} at the measured {SWEEP_SECONDS_PER_CV} s per CV "
            f"(docs/probe-results.md, 2026-08-19). Nothing is written to the decoder. A CV "
            f"that does not answer is recorded as no_response and leaves the file "
            f"incomplete; the one sweep measured on this bench got an answer from 1023 of "
            f"1024 CVs and ended incomplete on the one. "
            f"{self._passes_note(mode)}Proceed",
            settings=self._settings,
            stdin=sys.stdin,
            stderr=output.stderr,
            retry_argv=self.plan.argv,
        )

    def _passes_note(self, mode: ProgMode) -> str:
        """What the extra passes can do to the estimate just quoted.

        The estimate is for one read of every CV. A CV that is not
        acknowledged is read again on each pass, so a decoder that leaves most
        of the range unanswered takes up to that many times longer - and the
        operator is agreeing to a duration, so the question says it. Empty
        when no pass will run: the main track, or `--retry-passes 0`.
        """
        passes = self.plan.hole_passes
        if mode is not ProgMode.SERVICE or passes <= 0:
            return ""
        return (
            f"A CV that is not acknowledged is read again, up to {passes} more "
            f"{'time' if passes == 1 else 'times'}, so the more CVs stay silent the longer "
            f"this takes - at most {passes + 1} times the estimate; "
            f"{BACKUP_RETRY_PASSES_OPT.name} 0 turns that off. "
        )

    def _cv_callback(self) -> Callable[[CvRecord, float | None], None] | None:
        """The collection's one per-row callback, with the sweep's counter
        folded in behind the format's own: the ndjson `cv` line is written
        first, so a revised estimate that follows the tenth CV appears after
        it rather than in the middle of it."""
        reporter = self._reporter
        inner = self._on_cv
        if reporter is None:
            return inner

        def report(record: CvRecord, elapsed: float | None) -> None:
            if inner is not None:
                inner(record, elapsed)
            # A re-read is a second report of a CV already counted: counting
            # it again would run the progress past its own total.
            if record.retry_pass is None:
                reporter.observed()

        return report

    def _abort(self, context: _Context) -> NoReturn:
        """Ctrl-C: write what was measured, then exit 130 as `aborted`.

        The partial file needs the page and the curated list to be honest
        about what it covers; an interrupt before CV29 answered has nothing
        worth keeping, and a stdout target has nowhere durable to keep it.
        """
        collection = self.collection
        if collection is None or collection.planned is None:
            raise AbortedError(
                "interrupted before the curated CV list was established; no backup file was written"
            ) from None
        if self.plan.path is None:
            raise AbortedError(
                "interrupted; the target was stdout (--out -), so no partial file was written"
            ) from None
        partial = _document(collection, context, set_name=self.plan.set_name, interrupted=True)
        # Assigned BEFORE writing, so the ndjson `finally` reads its counts
        # and `complete` off the SAME document the file was written from -
        # two channels describing one run must not disagree about it.
        self.document = partial
        write_backup_to(partial, self.plan.path)
        self.written = self.plan.path
        raise AbortedError(
            f"interrupted; the partial backup was written to {self.plan.path} with "
            f'"interrupted": true',
            details={"path": str(self.plan.path)},
        ) from None


def _row_line(record: CvRecord) -> str:
    label = f"CV{record.cv} {record.name}"
    # How many reads stand behind the row, when it took more than one - a
    # value that needed three asks and one that needed one are not the same
    # evidence about the decoder on the track.
    tried = (
        f" [{record.attempts} attempts]"
        if record.attempts is not None and record.attempts > 1
        else ""
    )
    if record.status is ReadStatus.OK:
        return f"{label} = {record.value}{tried}"
    # Every non-ok row this command produces carries a detail: the station's
    # own text, the bound reason, or the not-attempted marker.
    return f"{label}: {record.status.value} ({record.detail}){tried}"


def build_backup(document: BackupDocument, *, path: Path | None, text: str) -> CommandResult:
    """One result, three renderings: the envelope `result` is the file
    document itself plus the one fact the file cannot carry - where it went.
    The reader tolerates unknown top-level keys, so `result` piped to a file
    still validates."""
    result = CommandResult(schema=_BACKUP_META.schema, command="backup")
    result.result = {**json.loads(text), "path": None if path is None else str(path)}
    if path is None:
        # `--out -`: the document text IS the human result.
        result.lines = text.splitlines()
        return result
    summary = document.summary
    for record in sorted(document.cvs, key=lambda r: r.cv):
        result.say(_row_line(record))
    completeness = "yes" if summary["complete"] else "no"
    result.say(f"{summary['ok']} of {summary['requested']} CVs read; complete: {completeness}")
    # A file with every row `ok` and `complete: no` owes the reader the reason.
    for code in document.planning_gaps:
        result.say(f"not complete: {PLANNING_GAP_SUMMARIES[code]}")
    if document.set_name == SWEEP_SET_NAME:
        result.say(_SWEEP_EXIT_NOTE)
    result.say(f"written to {path}")
    return result


def incomplete_report(
    document: BackupDocument, path: Path | None
) -> tuple[str, dict[str, object]] | None:
    """The one composition of "this file has holes" - message and details -
    with two consumers: `_work` marks its outcome with them (the document is
    delivered; `backup_incomplete` is its label), and `require_complete` raises them as
    `BackupIncompleteError` for the ndjson path. `None` for a complete
    document."""
    summary = document.summary
    if summary["complete"]:
        return None
    non_ok = sorted(
        (r for r in document.cvs if r.status in (ReadStatus.NO_RESPONSE, ReadStatus.ERROR)),
        key=lambda r: r.cv,
    )
    # Capped, because `--all` changed the possible size of this list: a
    # curated run has a handful of holes and naming them all is the report,
    # while a 1024 CV sweep CAN have hundreds (the one measured sweep had one;
    # no sweep of a decoder that misses reads exists), and inlining those would
    # be a multi-kilobyte line on stderr and inside the JSON
    # envelope. Nothing is lost by capping: `details` below still carries every
    # number, machine-readable, and so does the file.
    listed = ", ".join(f"CV{r.cv} ({r.status.value})" for r in non_ok[:INCOMPLETE_LIST_MAX])
    if len(non_ok) > INCOMPLETE_LIST_MAX:
        listed += f", and {len(non_ok) - INCOMPLETE_LIST_MAX} more"
    # One clause per reason. A file can be incomplete with no hole in it at
    # all - planned without CV8 or CV29 - and "0 of 80 CVs produced no value"
    # would then be the whole message and explain nothing.
    clauses: list[str] = []
    if non_ok:
        clauses.append(f"{len(non_ok)} of {summary['requested']} CVs produced no value - {listed}")
    clauses.extend(PLANNING_GAP_SUMMARIES[code] for code in document.planning_gaps)
    message = "backup incomplete: " + "; ".join(clauses)
    details: dict[str, object] = {
        # WHY, as stable tokens: "holes", and the code of each planning caveat
        # (`planned_without_manufacturer`, `planned_without_cv29`). The same
        # tuple `restore` publishes when it refuses the file.
        "reasons": list(document.incomplete_reasons),
        "path": None if path is None else str(path),
        "no_response": [r.cv for r in non_ok if r.status is ReadStatus.NO_RESPONSE],
        "error": [r.cv for r in non_ok if r.status is ReadStatus.ERROR],
        "skipped": sorted(r.cv for r in document.cvs if r.status is ReadStatus.SKIPPED),
    }
    return message, details


def require_complete(document: BackupDocument, path: Path | None) -> None:
    """Exit 9 when the file has holes - the NDJSON path's consumer of
    `incomplete_report`, raised AFTER the file is written and the rows
    streamed: there the document already reached its consumer, and the
    stderr envelope is the design's exit-9 report. The buffered path never
    raises this - it delivers the document and marks the outcome instead
    (see `_work`)."""
    report = incomplete_report(document, path)
    if report is None:
        return
    message, details = report
    raise BackupIncompleteError(message, details=details)


def _notice_warnings(run: _BackupRun | None) -> list[ResultWarning]:
    """The collection's notices as envelope warnings, in the order decided."""
    collection = None if run is None else run.collection
    if collection is None:
        return []
    return [
        ResultWarning(name=name, message=message, details=dict(details))
        for name, message, details in collection.notices
    ]


def _mismatch_details(collection: _Collection) -> dict[str, object]:
    declared = collection.page_mismatch or DEFAULT_PAGE
    read = collection.page or DEFAULT_PAGE
    return {"declared": list(declared), "read": list(read)}


#: Said when the run's decoder is not known to be a ZIMO, so some of the
#: catalog was not applied - one name on both channels, like the page mismatch.
_VENDOR_WITHHELD_EVENT: Final[str] = "backup.vendor_catalog_withheld"


def late_manufacturer_restore_note(manufacturer_id: int) -> str:
    """What `restore` does with a file whose CV8 answered only on an extra pass.

    Two cases, each said as `restore` behaves and not as one might expect it
    to - `tests/cli/test_backup_hole_passes.py` runs `restore` on both files:

    - ZIMO: the file is incomplete, so `restore` refuses it
      (`restore_file_incomplete`) unless `--allow-incomplete` is given. With
      it, the identity gate has the decoder block it needs and the plan goes
      by the decoder's LIVE CV8 and the CV number, never by the `source` label
      a row carries: the rows this run recorded unnamed are written back as
      ZIMO's CVs without `--include-sweep`. Every value was read from this
      decoder; the label simply does not hold them back.
    - any other make: `restore` refuses the file whatever the flags. Past the
      incomplete check it refuses every decoder that is not a ZIMO
      (`decoder_identity_mismatch`, reason `identity_unverifiable`), because
      CV8 tells a make apart and not a decoder.
    """
    if is_zimo(manufacturer_id):
        return (
            "restore refuses this file as incomplete unless --allow-incomplete is given; "
            "with it, restore goes by the decoder's live CV8, not by a row's source label, "
            "so on this ZIMO the rows recorded unnamed are written back as ZIMO's CVs "
            "without --include-sweep"
        )
    return (
        f"restore refuses this file - as incomplete, and with --allow-incomplete as well, "
        f"because CV8 = {manufacturer_id} is not a ZIMO ({ZIMO_MANUFACTURER_ID}) and "
        f"restore runs on no decoder it can tell apart by make alone"
    )


def late_cv29_restore_note(manufacturer_id: int | None) -> str:
    """What `restore` does with a file whose CV29 answered only on an extra pass.

    It depends on the make, exactly as `late_manufacturer_restore_note` does,
    and this text said the ZIMO case for every decoder: "restore refuses it
    unless --allow-incomplete is given, and then writes the speed-table rows
    back like any other row". On a decoder that is not a ZIMO restore refuses
    past that flag too (`decoder_identity_mismatch`, `identity_unverifiable`)
    - and the decoder this exists for is a PIKO whose CV29 needed three
    leading sessions in one backup. `manufacturer_id` is the file's CV8 row,
    on time or late; `None` when CV8 has no value, and then both endings are
    named, because which applies is not known.
    `tests/cli/test_backup_hole_passes.py` runs `restore` on such files.
    """
    allowed = (
        "restore refuses this file as incomplete unless --allow-incomplete is given, and "
        "then writes the speed-table rows back like any other row"
    )
    if manufacturer_id is None:
        return (
            f"CV8 did not answer, so the make is unknown and what restore does follows the "
            f"decoder's live CV8 - on a ZIMO, {allowed}; on any other make restore refuses "
            f"the file whatever the flags"
        )
    if is_zimo(manufacturer_id):
        return allowed
    return (
        f"restore refuses this file - as incomplete, and with --allow-incomplete as well, "
        f"because CV8 = {manufacturer_id} is not a ZIMO ({ZIMO_MANUFACTURER_ID}) and "
        f"restore runs on no decoder it can tell apart by make alone"
    )


def zimo_withheld_report(collection: _Collection) -> tuple[str, dict[str, object]] | None:
    """The warning for a run whose decoder is not known to be a ZIMO, or `None`.

    Its shapes say which case it was, because they are different facts with
    different remedies: a decoder of another make was MEASURED, and its backup
    is complete with the NMRA CVs; an unknown one was not, and a rerun that
    gets CV8 to answer is the fix; and one whose CV8 answered only on an extra
    pass was named as unknown and is marked incomplete for it. What `restore`
    does with that last file is `late_manufacturer_restore_note`'s to say -
    this text used to say "restore accepts this file" for every late CV8,
    which was false for any make but ZIMO and is false for ZIMO too now that
    the file is incomplete.
    """
    withheld = collection.withheld()
    if not withheld:
        return None
    manufacturer = collection.manufacturer_id
    listed = ", ".join(f"CV{cv}" for cv in withheld[:INCOMPLETE_LIST_MAX])
    if len(withheld) > INCOMPLETE_LIST_MAX:
        listed += f" and {len(withheld) - INCOMPLETE_LIST_MAX} more"
    details: dict[str, object] = {
        "manufacturer_id": manufacturer,
        # Which profile was applied, three-valued: "nmra" for a make that was
        # measured, null when CV8 never said - never "zimo-ms-mx" here, a ZIMO
        # has nothing withheld.
        "profile": profile_id(manufacturer),
        "cvs": list(withheld),
    }
    late = collection.late_manufacturer_id
    if manufacturer is None and late is not None:
        # CV8 DID answer, on an extra pass, after the rows were named. Saying
        # "CV8 did not answer" here would contradict the row beside it.
        details["late_manufacturer_id"] = late
        if is_zimo(late):
            label = "That label does not hold them back: "
        else:
            # Read at all only because the make was unknown when the set was
            # planned: a curated backup that has CV8 in time leaves them out.
            label = (
                "A backup that reads CV8 in time does not read them at all on this make. "
                "The label is not what holds them back: "
            )
        return (
            f"CV8 answered only on a later pass over the unacknowledged CVs (it reads "
            f"{late}), after this run had named its rows for a decoder of unknown make. "
            f"ZIMO's catalog names were not applied and are not applied now: {listed} are "
            f"recorded unnamed (source sweep). {label}"
            f"{late_manufacturer_restore_note(late)}. Back it up again for a file planned "
            f"and named for this decoder",
            details,
        )
    if manufacturer is None:
        return (
            f"CV8 did not answer, so who made this decoder is unknown - not ZIMO and not "
            f"another make. ZIMO's catalog names were not applied: {listed} are recorded "
            f"unnamed (source sweep), and the decoder block carries no decoder_type or "
            f"serial_bytes; back it up again once CV8 answers",
            details,
        )
    if collection.sweep_range is not None:
        what = f"{listed} are recorded unnamed (source sweep)"
    else:
        what = f"{listed} were not read; `--all` reads every CV, unnamed"
    return (
        f"CV8 reads {manufacturer}, not ZIMO's {ZIMO_MANUFACTURER_ID}: only the catalog's "
        f"NMRA-standard CVs are named, because ZIMO's meanings of the rest do not hold on "
        f"this decoder - {what}",
        details,
    )


_PAGE_MISMATCH_EVENT: Final[str] = "backup.page_mismatch"
_PAGE_MISMATCH_MESSAGE: Final[str] = (
    "--page declared a CV31:CV32 pair the decoder does not read back; the file records "
    "what was read, not what was declared"
)


def _work(
    settings: Settings,
    output: OutputContext,
    *,
    mode: str,
    page: str | None,
    out: str | None,
    note: str | None,
    sweep: bool,
    force: bool,
    typed_globals: list[str],
    retry_passes: int,
) -> CommandResult:
    plan = plan_backup(
        settings,
        mode_word=mode,
        page_token=page,
        out=out,
        note=note,
        sweep=sweep,
        force=force,
        typed_globals=typed_globals,
        retry_passes=retry_passes,
    )
    catalog = load_catalog()
    events = StationEventLog()
    station = open_station(settings, capabilities_path=capabilities_path(), on_event=events)
    backup_run: _BackupRun | None = None
    try:
        backup_run = _BackupRun(plan, catalog, settings=settings)
        backup_run.execute(station, output)
        outcome = build_backup(backup_run.document, path=plan.path, text=backup_run.text)
        collection = backup_run.collection
        for notice in _notice_warnings(backup_run):
            outcome.warnings.append(notice)
        if collection is not None and collection.page_mismatch is not None:
            outcome.warn(
                _PAGE_MISMATCH_EVENT, _PAGE_MISMATCH_MESSAGE, **_mismatch_details(collection)
            )
        if backup_run.unexercised is not None:
            message, details = backup_run.unexercised
            outcome.warn(_SWEEP_UNEXERCISED_EVENT, message, **details)
        withheld = None if collection is None else zimo_withheld_report(collection)
        if withheld is not None:
            outcome.warn(_VENDOR_WITHHELD_EVENT, withheld[0], **withheld[1])
        events.attach_to(outcome)
        outcome.link = link_info(station, settings)
        outcome.station = station_info(station)
        # An incomplete document is still the product: deliver it and mark
        # the outcome, never discard it for an error envelope. Exit 9 is the
        # label on the file, and the holes ride as a warning beside it.
        incomplete = incomplete_report(backup_run.document, plan.path)
        if incomplete is not None:
            message, details = incomplete
            outcome.ok = False
            outcome.exit_code = _INCOMPLETE_EXIT_CODE
            outcome.warn(_INCOMPLETE_WARNING, message, **details)
    except BaseException as exc:
        events.carry_to(exc)
        # After the station's own events and in addition to them: what the
        # collection had decided before the failure (a leading read it had to
        # repeat, a page it could not establish) is part of how the run got
        # there, and no result is left to say it.
        carry_warnings(exc, _notice_warnings(backup_run))
        close_quietly(station)
        raise
    return close_after(station, outcome)


def _write_error(report: ErrorReport, output: OutputContext) -> None:
    """One JSON object on stderr - the shape `render_error` gives every other
    command, written here because the ndjson path deliberately never calls
    `run()` (same reasoning as `commands/monitor.py`)."""
    output.stderr.write(json.dumps(report.envelope(), separators=(",", ":")) + "\n")


#: The summary line's five count keys, in the file's own order.
_COUNT_KEYS: Final[tuple[str, ...]] = ("requested", "ok", "no_response", "error", "skipped")


def _summary_counts(run: _BackupRun | None) -> dict[str, object]:
    """The stream summary's counts, read off the run's document when one was
    built - the SAME rows the file was written from, so the counts sum to
    their own `requested` - and off the incremental collection only when no
    document exists (an abort or refusal before one could be assembled)."""
    if run is not None and run.document is not None:
        summary = run.document.summary
        return {key: summary[key] for key in _COUNT_KEYS}
    collection = run.collection if run is not None else None
    if collection is None:
        return dict.fromkeys(_COUNT_KEYS, 0)
    counts = dict.fromkeys(ReadStatus, 0)
    for record in collection.records.values():
        counts[record.status] += 1
    requested = (
        len(collection.planned) if collection.planned is not None else len(collection.records)
    )
    return {
        "requested": requested,
        "ok": counts[ReadStatus.OK],
        "no_response": counts[ReadStatus.NO_RESPONSE],
        "error": counts[ReadStatus.ERROR],
        "skipped": counts[ReadStatus.SKIPPED],
    }


def _json_format_globals(typed_globals: list[str]) -> list[str]:
    """`typed_globals` with any typed `--format <value>` replaced by a
    trailing `--format json` - the suggestion must not carry the stream
    format and its replacement side by side, and the explicit flag also
    outranks a RAILCTL_FORMAT that picked ndjson without being typed."""
    swapped: list[str] = []
    skip_value = False
    for word in typed_globals:
        if skip_value:
            skip_value = False
            continue
        if word == "--format":
            skip_value = True
            continue
        swapped.append(word)
    return [*swapped, "--format", "json"]


def _refuse_stdout_stream(
    settings: Settings,
    *,
    note: str | None,
    sweep: bool,
    force: bool,
    mode_word: str,
    page_token: str | None,
    typed_globals: list[str],
    retry_passes: int,
) -> NoReturn:
    """`--format ndjson` + `--out -`: the stream owns stdout, so the document
    would be produced NOWHERE. Refused at the top of the ndjson path, before
    `plan_backup` and before any port opens - like every usage refusal it
    costs no stream at all - with both remedies as runnable argvs: keep the
    stream and write the file, or keep stdout and buffer as json."""
    address = settings.address
    keep_stream = _typed_argv(
        address,
        out=None,
        note=note,
        sweep=sweep,
        force=force,
        mode_word=mode_word,
        page_token=page_token,
        typed_globals=typed_globals,
        retry_passes=retry_passes,
    )
    keep_stdout = _typed_argv(
        address,
        out=STDOUT_TARGET,
        note=note,
        sweep=sweep,
        force=force,
        mode_word=mode_word,
        page_token=page_token,
        typed_globals=_json_format_globals(typed_globals),
        retry_passes=retry_passes,
    )
    raise UsageProblem(
        "--format ndjson streams events to stdout and --out - writes the document there "
        "too; the stream and the document cannot share stdout, so the document would be "
        "delivered nowhere - write the file to a path, or buffer with --format json",
        suggestions=[keep_stream, keep_stdout],
        details={"reason": "ndjson_stdout_conflict"},
    )


def _run_ndjson(
    settings: Settings,
    output: OutputContext,
    *,
    mode: str,
    page: str | None,
    out: str | None,
    note: str | None,
    sweep: bool,
    force: bool,
    typed_globals: list[str],
    retry_passes: int,
) -> NoReturn:
    """The streaming path, bypassing `run()` exactly as `monitor` does: once
    the station is open, EVERY ending - success, a hole, an error, Ctrl-C -
    finishes the stream with one `summary` line carrying the same exit code
    the process leaves with. A refusal before the station opens produces no
    stream at all, only the error envelope on stderr."""
    stream = NdjsonStream(output.stdout)
    # The stream carries each event as its own line; this keeps them as well, for
    # the stderr error envelope - a second channel, and a caller reading only it
    # must not see a retried run as an unretried one.
    seen = StationEventLog()

    def on_event(name: str, payload: dict[str, object]) -> None:
        seen(name, payload)
        stream.event("event", name=name, details=_jsonable(dict(payload)))

    def on_notice(name: str, payload: dict[str, object]) -> None:
        # The collection's notices: the same `event` line, but kept out of
        # `seen` - the collection holds them with their own sentences, and
        # `seen` would publish them under the generic "the station reported".
        stream.event("event", name=name, details=_jsonable(dict(payload)))

    def on_start(total: int, resolved: ProgMode) -> None:
        # `backup_run` is assigned below, before any collection can call this.
        stream.event(
            "start",
            schema=BACKUP_SCHEMA,
            address=backup_run.plan.address,
            mode=resolved.value,
            total=total,
        )

    def on_cv(record: CvRecord, elapsed: float | None) -> None:
        fields: dict[str, object] = {
            "cv": record.cv,
            "name": record.name,
            "status": record.status.value,
        }
        if record.value is not None:
            fields["value"] = record.value
        if record.detail is not None:
            fields["detail"] = record.detail
        if record.attempts is not None:
            fields["attempts"] = record.attempts
        if elapsed is not None:
            # On an answered row and, since 2026-12-05, on one that was not
            # acknowledged when the station layer timed it - see `_elapsed_of`.
            fields["elapsed_ms"] = round(elapsed * 1000)
        if record.retry_pass is None:
            stream.event("cv", **fields)
            return
        # This CV already has its `cv` line, and an extra pass read it again.
        # Its own type rather than a second `cv` line: a consumer written to
        # the design - one `cv` line per CV, restart from the last one -
        # would otherwise append a duplicate row or restart from a CV in the
        # middle of the set.
        stream.event(REREAD_LINE, **{**fields, "pass": record.retry_pass})

    station = None
    backup_run: _BackupRun | None = None
    exit_code = 0
    try:
        if out == STDOUT_TARGET:
            _refuse_stdout_stream(
                settings,
                note=note,
                sweep=sweep,
                force=force,
                mode_word=mode,
                page_token=page,
                typed_globals=typed_globals,
                retry_passes=retry_passes,
            )
        plan = plan_backup(
            settings,
            mode_word=mode,
            page_token=page,
            out=out,
            note=note,
            sweep=sweep,
            force=force,
            typed_globals=typed_globals,
            retry_passes=retry_passes,
        )
        catalog = load_catalog()
        backup_run = _BackupRun(
            plan,
            catalog,
            settings=settings,
            on_start=on_start,
            on_cv=on_cv,
            # The sweep's own events ride the same `event` line the station's
            # do - one shape for a consumer to route on.
            on_event=on_event,
            on_notice=on_notice,
        )
        station = open_station(settings, capabilities_path=capabilities_path(), on_event=on_event)
        backup_run.execute(station, output)
        collection = backup_run.collection
        if collection is not None and collection.page_mismatch is not None:
            stream.event("event", name=_PAGE_MISMATCH_EVENT, details=_mismatch_details(collection))
        withheld = None if collection is None else zimo_withheld_report(collection)
        if withheld is not None:
            stream.event("event", name=_VENDOR_WITHHELD_EVENT, details=withheld[1])
        require_complete(backup_run.document, plan.path)
    except KeyboardInterrupt:
        # An interrupt the collection never saw - during open or the POM
        # pre-flight. Nothing was measured, so there is no envelope to write;
        # the summary (owed once the station opened) and the exit code are
        # the whole report, the same ending `monitor` gives one.
        exit_code = _ABORTED_EXIT_CODE
    except ValueError as exc:
        exit_code = USAGE_EXIT_CODE
        seen.carry_to(exc)
        carry_warnings(exc, _notice_warnings(backup_run))
        _write_error(usage_report(exc), output)
    except RailctlError as exc:
        exit_code = exit_code_for(exc)
        seen.carry_to(exc)
        carry_warnings(exc, _notice_warnings(backup_run))
        _write_error(report_for(exc, command="backup"), output)
    finally:
        if station is not None:
            # `backup_run` is always built before the station opens, so once a
            # summary is owed there is a run to read it off.
            written = backup_run.written if backup_run is not None else None
            document = backup_run.document if backup_run is not None else None
            complete = bool(document.summary["complete"]) if document is not None else False
            counts = _summary_counts(backup_run)
            # WHY, for a consumer that reads stdout alone: a file planned
            # without CV8 or CV29 is `complete: false` beside zero holes.
            # Present only when a document says it is incomplete - absent on
            # a complete run, and absent when the run died before there was
            # a document, where the reasons are not known rather than none.
            reasons: dict[str, object] = {}
            if document is not None and document.incomplete_reasons:
                reasons["reasons"] = list(document.incomplete_reasons)
            stream.summary(
                **counts,
                complete=complete,
                **reasons,
                path=None if written is None else str(written),
                exit_code=exit_code,
            )
            close_quietly(station)
    leave(exit_code)


def register(app: typer.Typer) -> None:
    """Attach `backup` between the `cv` group and `schema`, where
    `_meta.COMMANDS` puts it. Declares the eight global options a second time
    like every registered command (Click parses a group's options only before
    the subcommand name)."""

    @app.command("backup", help=_BACKUP_META.help, epilog=help_epilog(_BACKUP_META))
    def backup_command(
        ctx: typer.Context,
        out: str | None = _OUT_OPT,
        note: str | None = _NOTE_OPT,
        force: bool = _FORCE_OPT,
        sweep: bool = _ALL_OPT,
        mode: str = _MODE_OPT,
        page: str | None = _PAGE_OPT,
        retry_passes: int = _RETRY_PASSES_OPT,
        target: str | None = _TARGET,
        address: int | None = _ADDRESS,
        format_: str | None = _FORMAT,
        json_flag: bool = _JSON,
        verbose: int = _VERBOSE,
        color: str | None = _COLOR,
        yes: bool = _YES,
        non_interactive: bool = _NON_INTERACTIVE,
    ) -> None:
        cli_ctx = ctx.obj
        settings, output = merged_output(
            cli_ctx.settings,
            cli_ctx.output,
            target=target,
            address=address,
            fmt=format_,
            json_flag=json_flag,
            verbose=verbose,
            color=color,
            yes=yes,
            non_interactive=non_interactive,
        )
        # The global flags actually typed AFTER the verb, rebuilt in
        # registration order. Each parameter is its "nothing typed" sentinel
        # (None/False/0) when absent - exactly the values `merged_output`
        # receives above - so a refusal's suggested argv keeps the full
        # invocation and invents nothing the operator did not type.
        typed_globals: list[str] = []
        if target is not None:
            typed_globals += ["--target", target]
        if format_ is not None:
            typed_globals += ["--format", format_]
        if json_flag:
            typed_globals.append("--json")
        typed_globals += ["--verbose"] * verbose
        if color is not None:
            typed_globals += ["--color", color]
        if yes:
            typed_globals.append("--yes")
        if non_interactive:
            typed_globals.append("--non-interactive")
        if output.fmt == "ndjson":
            _run_ndjson(
                settings,
                output,
                mode=mode,
                page=page,
                out=out,
                note=note,
                sweep=sweep,
                force=force,
                typed_globals=typed_globals,
                retry_passes=retry_passes,
            )
        run(
            "backup",
            output,
            lambda: _work(
                settings,
                output,
                mode=mode,
                page=page,
                out=out,
                note=note,
                sweep=sweep,
                force=force,
                typed_globals=typed_globals,
                retry_passes=retry_passes,
            ),
        )
