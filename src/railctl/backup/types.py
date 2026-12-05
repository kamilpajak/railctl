# src/railctl/backup/types.py
"""The `railctl/backup/v1` vocabulary: `ReadStatus`, `CvRecord`, `BackupDocument`.

This module mirrors the file format and depends on the standard library alone,
so the reader in `file.py` - which M10's restore consumes - never needs a
station attached. The one place the station's outcome vocabulary becomes a
file status is `mapping.py`, the only module in this package that names
station types.

The three-valued rule, as it applies to a file: a hole is never a number.
`value` exists exactly when `status` is `"ok"` - never `null`, never 0 for
silence - and `CvRecord` enforces that at construction, so an inconsistent
row cannot even be built, let alone written. `summary` is computed from the
rows rather than stored, so the counts and `complete` cannot disagree with
what the file actually says per CV.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Final

BACKUP_SCHEMA: Final[str] = "railctl/backup/v1"

#: `source` for a CV the curated catalog names.
SOURCE_CATALOG: Final[str] = "catalog"

#: `source` for a CV no catalog entry that applies to the decoder names - an
#: `--all` sweep produces these rows, and so does a curated backup whose CV8
#: did not answer (ZIMO's CVs, read but unnamed); `restore` refuses to write
#: them without `--include-sweep`.
SOURCE_SWEEP: Final[str] = "sweep"


class ReadStatus(enum.StrEnum):
    """One CV row's outcome in the file.

    There is deliberately no "does not exist" member: neither programming
    path has a "no such CV" reply, and a missing acknowledgement may equally
    be an unimplemented CV or a decoder that failed to draw enough current
    for the ACK pulse. Recording that guess in a file that later drives
    writes is how a decoder gets corrupted.
    """

    OK = "ok"
    NO_RESPONSE = "no_response"
    ERROR = "error"
    SKIPPED = "skipped"


@dataclass(frozen=True, slots=True)
class CvRecord:
    """One row of the file's `cvs` array.

    `detail` carries the station's own text for a non-`ok` row (or the
    writer-side reason for a deliberate skip); it is never invented for an
    `ok` row by the mapping, though nothing forbids one.

    `attempts` and `retry_pass` are the row's provenance, and both reach the
    file as OPTIONAL keys - absent from a row that was read once, which is
    every row of every file written before they existed.

    `attempts` is how many reads are known to stand behind the row: the
    station layer's own repeats when its error recorded them, the sessions of
    a leading read that was asked again, and one more for each extra pass
    that re-read the CV. Written (`"attempts"`) when it is more than 1. For a
    row that ANSWERED it is a lower bound - a result carries no count of the
    station layer's own repeats.

    `retry_pass` is which of a backup's extra passes over its unacknowledged
    CVs last produced this row, counted from 1, and `None` for a row of the
    normal collection. The ndjson stream emits it as `pass` on every re-read
    line; the file writes `"pass"` only on a row that holds a VALUE, where it
    means "the pass that accepted this value".

    **A value with a `pass` is a single read.** It was not acknowledged when
    the CV was first read, it was acknowledged once, later, and that one
    answer was taken; nothing read it a second time to confirm it. On the one
    bench run that has such values (docs/probe-results.md, "A backup with
    extra passes read all 80") every one that an earlier backup also held
    agreed with it; that is one run, and it does not bound how often a late
    value is wrong. The same holds for a leading read whose `attempts` is
    above 1 and that has no `pass`.
    """

    cv: int
    name: str
    status: ReadStatus
    source: str = SOURCE_CATALOG
    value: int | None = None
    detail: str | None = None
    attempts: int | None = None
    retry_pass: int | None = None

    def __post_init__(self) -> None:
        if self.status is ReadStatus.OK and self.value is None:
            raise ValueError(f'CV {self.cv}: status "ok" requires a value')
        if self.status is not ReadStatus.OK and self.value is not None:
            raise ValueError(
                f"CV {self.cv}: status {self.status.value!r} must carry no value - "
                f"a hole is never a number"
            )


@dataclass(frozen=True, slots=True)
class Caveat:
    """One statement the document makes about what its own rows can prove.

    The split is the error envelope's: `code` is the machine-stable token a
    script branches on and may never be renamed or repurposed within a major
    version, `message` is prose and is free to be reworded. A caveat is not a
    warning about the run - it is a property of the file, and it is written
    into the file so the reader who asks the question months later gets the
    answer without the run that produced it.
    """

    code: str
    message: str


#: The caveat about what a row can prove. A CV row that answered `0` is
#: recorded exactly like a CV that genuinely holds zero, because on this
#: hardware the two are indistinguishable - docs/probe-results.md, "What is
#: still open", is explicit that no read can settle it and that it applies at
#: every CV number rather than in any particular range.
CAVEAT_ZERO_IS_NOT_PROOF: Final[str] = "zero_is_not_proof"

#: What a swept document carries, whatever its rows turned out to hold. Keyed
#: off the set rather than off the values: a key whose presence depended on
#: whether the decoder happened to answer zero somewhere would make the shape
#: of the file depend on the decoder's mood, and a consumer could not tell a
#: sweep with no zeroes from a sweep written by an older tool.
SWEEP_CAVEATS: Final[tuple[Caveat, ...]] = (
    Caveat(
        code=CAVEAT_ZERO_IS_NOT_PROOF,
        message=(
            "any row that answered 0 may be an implemented CV holding zero or a CV the decoder "
            "does not implement answering zero; this hardware cannot tell the two apart at "
            "any CV number, and no read can settle it"
        ),
    ),
)


#: The two caveats that say a file's SET was planned without a value the plan
#: hangs on. A backup reads CV29 (which curated set) and CV8 (which catalog,
#: which names) before it plans; when one of them is not acknowledged then and
#: answers only on a later pass over the unacknowledged CVs, the value is in
#: its row - and the set that was read, and the names the rows carry, were
#: decided without it. Every row of such a file can be `ok` and it is still
#: not the file a backup planned WITH the value would have written.
#:
#: Unlike `CAVEAT_ZERO_IS_NOT_PROOF`, these two make the document incomplete:
#: `BackupDocument.summary["complete"]` is false while either is present. That
#: is the one channel every consumer already reads - the backup's exit, the
#: stream's summary line, `restore`'s refusal of an incomplete file - and it
#: is in the file, so the reader who has only the file can tell.
#:
#: What an OLDER reader does with such a file follows from that and is meant:
#: it recomputes `complete` from the rows alone, finds `true` against a stored
#: `false`, and rejects the file as inconsistent. A tool that cannot know why
#: a file is not clean refuses it rather than treating it as clean.
CAVEAT_PLANNED_WITHOUT_MANUFACTURER: Final[str] = "planned_without_manufacturer"
CAVEAT_PLANNED_WITHOUT_CV29: Final[str] = "planned_without_cv29"
PLANNING_CAVEAT_CODES: Final[frozenset[str]] = frozenset(
    {CAVEAT_PLANNED_WITHOUT_MANUFACTURER, CAVEAT_PLANNED_WITHOUT_CV29}
)

#: One clause per planning caveat, for a report that has to say WHY a file with
#: no hole in it is not complete - the backup's own incomplete report and
#: `restore`'s refusal both read them here, so the two cannot word one fact
#: two ways. Prose, free to be reworded; the codes above are the contract.
PLANNING_GAP_SUMMARIES: Final[dict[str, str]] = {
    CAVEAT_PLANNED_WITHOUT_MANUFACTURER: (
        "its set was planned and its rows were named without CV8 (manufacturer), which "
        "answered only on an extra pass"
    ),
    CAVEAT_PLANNED_WITHOUT_CV29: (
        "its set was planned without CV29, which answered only on an extra pass, so it "
        "holds the speed-table CVs whether or not the decoder uses the table"
    ),
}

#: The other two members of `BackupDocument.incomplete_reasons`.
INCOMPLETE_HOLES: Final[str] = "holes"
INCOMPLETE_INTERRUPTED: Final[str] = "interrupted"

#: `summary`'s fixed key order. The reader compares a file's stored summary
#: against the recomputed one key by key, tolerating extra keys, because
#: within a major version optional fields may be added but these six may not
#: drift from the rows.
SUMMARY_KEYS: Final[tuple[str, ...]] = (
    "requested",
    "ok",
    "no_response",
    "error",
    "skipped",
    "complete",
)


@dataclass(frozen=True, slots=True)
class BackupDocument:
    """The `railctl/backup/v1` document, one field per top-level key in the
    file's fixed order.

    `schema` is not a field: it can only ever hold `BACKUP_SCHEMA`, and a
    field would let a caller construct a document that lies about it.
    `set_name` serializes under the key `"set"`, which shadows a builtin
    here. `page_known`, `interrupted` and `caveats` are the keys outside the
    fixed order: `interrupted` is absent from a file a run wrote to the end and
    `true` in the partial file a Ctrl-C leaves behind, and `caveats` is
    absent unless the document has something to say about what its rows can
    prove - or about what its set was planned without, which makes the
    document incomplete (`PLANNING_CAVEAT_CODES`).

    `page_known` is absent (and `True` here) when CV31 and CV32 were both
    read, and `false` in the file when at least one of them never answered.
    `page` is then a PLACEHOLDER and not a measurement: the key keeps its
    type because `railctl/backup/v1` may gain optional keys but may not
    change the type of an existing one. Anything that would act on the pair -
    a restore's page check, a diff - reads `page_known` first. Such a file
    holds no value for any CV in 257..512: the backup does not read a
    register it cannot name.
    """

    created_utc: str
    tool: str
    note: str | None
    loco: dict[str, object]
    catalog: dict[str, object]
    set_name: str
    mode: str
    cv_encoding: str | None
    page: tuple[int, int]
    speed_table_included: bool
    sweep_range: tuple[int, int] | None
    link: dict[str, object]
    capabilities: dict[str, object]
    decoder: dict[str, object]
    cvs: tuple[CvRecord, ...]
    interrupted: bool = False
    caveats: tuple[Caveat, ...] = ()
    page_known: bool = True

    @property
    def planning_gaps(self) -> tuple[str, ...]:
        """The `PLANNING_CAVEAT_CODES` this document carries, in file order:
        the leading values its set was planned without."""
        return tuple(caveat.code for caveat in self.caveats if caveat.code in PLANNING_CAVEAT_CODES)

    @property
    def incomplete_reasons(self) -> tuple[str, ...]:
        """Why `summary["complete"]` is false, as stable tokens in a fixed
        order; empty exactly when it is true. `"holes"` (a `no_response` or
        `error` row), `"interrupted"`, then each planning caveat's own code.
        One composition for every consumer - the backup's incomplete report
        and `restore`'s refusal both publish this tuple as `details.reasons`.
        """
        reasons: list[str] = []
        if any(r.status in (ReadStatus.NO_RESPONSE, ReadStatus.ERROR) for r in self.cvs):
            reasons.append(INCOMPLETE_HOLES)
        if self.interrupted:
            reasons.append(INCOMPLETE_INTERRUPTED)
        reasons.extend(self.planning_gaps)
        return tuple(reasons)

    @property
    def summary(self) -> dict[str, object]:
        """Counts derived from the rows. `complete` is `no_response == 0 and
        error == 0 and not interrupted` and no planning caveat - a `skipped`
        row is a recorded decision, not a hole, so skips never make a file
        incomplete; an interrupted run is not complete by definition, whatever
        its rows say, and neither is one whose set was planned without CV8 or
        CV29 (`PLANNING_CAVEAT_CODES`).
        Both the writer (which stores this) and the reader (which recomputes
        and compares it) go through this one property, so the stored
        `complete` of an interrupted file is false on both sides."""
        counts = dict.fromkeys(ReadStatus, 0)
        for record in self.cvs:
            counts[record.status] += 1
        return {
            "requested": len(self.cvs),
            "ok": counts[ReadStatus.OK],
            "no_response": counts[ReadStatus.NO_RESPONSE],
            "error": counts[ReadStatus.ERROR],
            "skipped": counts[ReadStatus.SKIPPED],
            "complete": not self.incomplete_reasons,
        }
