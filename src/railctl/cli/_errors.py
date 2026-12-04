# src/railctl/cli/_errors.py
"""Exception-to-exit-code-and-JSON, in one place, so every command wraps its work the same way.

`run()` is the only function in this package allowed to catch an exception and decide an exit
code from it - a command module that catches RailctlError itself and picks its own exit code
would fork the mapping errors.py already owns.
"""

from __future__ import annotations

import dataclasses
import json
import os
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, NoReturn, TextIO

import typer

from railctl.cli._click_errors import ClickUsageError
from railctl.cli.config import VERBOSE_ENV
from railctl.cli.render import render, render_error
from railctl.cli.result import (
    INTERNAL_CODE,
    RETRYABLE_CODES,
    USAGE_CODE,
    CommandResult,
    ErrorReport,
    Format,
    ResultWarning,
    carried_warnings,
    error_code,
)
from railctl.errors import (
    CONDITION_EMERGENCY_OFF,
    CONDITION_EMERGENCY_STOP,
    CONDITION_TRACK_DEAD,
    REASON_VALUE_OUT_OF_RANGE,
    AbortedError,
    ConfirmationRequiredError,
    CvOutOfRangeError,
    DecoderNotRespondingError,
    FunctionGroupUnreadableError,
    PomReadUnsupportedError,
    RailctlError,
    TrackPowerError,
    exit_code_for,
)
from railctl.exit_codes import (
    INTERNAL_EXIT_CODE,
    INTERRUPTED_EXIT_CODE,
    RETRYABLE_EXIT_CODE,
    USAGE_EXIT_CODE,
)
from railctl.station.types import INDEXED_CV_RANGE


@dataclass(frozen=True, slots=True)
class OutputContext:
    """Two colour decisions, never one.

    `stdout_color` and `stderr_color` are separate fields, and neither has a default, because
    the single `color` flag they replaced was what let `railctl status 2> errors.log` from a
    terminal write escape codes into the log: stdout was a terminal, so stderr got painted too,
    and `grep '^error:'` over that file then matched nothing. A default value here is what would
    let a construction site silently go back to answering the question once.
    """

    fmt: Format
    stdout_color: bool
    stderr_color: bool
    stdout: TextIO
    stderr: TextIO


#: The runnable recovery for each `TrackPowerError` condition, and nothing for a
#: condition this table does not name.
#:
#: `power on` stopped being the recovery for an emergency stop: as of 2026-08-09
#: it ENERGISES AND HOLDS (docs/probe-results.md, "`power on`'s stop-all was in
#: the wrong order"), so offering it to an operator who is already held puts them
#: back where they started. The release alone is the whole recovery there. A dead
#: track has to be energised first, and that leaves it held, so the release is
#: the second half - both argv arrays are runnable, in this order.
#:
#: The unconditional fallback this replaced answered ANY condition-less
#: `TrackPowerError` with those same two commands, and `railctl power resume` is
#: measured to start every locomotive the station holds a speed for (run 5). A
#: `power off` that failed to settle got told to release the layout. A command
#: that may start a locomotive is only ever offered for a condition that
#: justifies it; where the condition is unknown, the right number of suggestions
#: is none.
TRACK_POWER_RECOVERY: Final[dict[str, tuple[tuple[str, ...], ...]]] = {
    CONDITION_EMERGENCY_STOP: (("railctl", "power", "resume"),),
    CONDITION_EMERGENCY_OFF: (
        ("railctl", "power", "on"),
        ("railctl", "power", "resume"),
    ),
    CONDITION_TRACK_DEAD: (("railctl", "power", "on"),),
}


#: Set on an error by a failed `cv write --page` (`cli/commands/cv.py`): whether its
#: confirmation was answered by `--yes`, so the `cv read --page` suggested below can
#: keep it. Read with `getattr(..., False)`; an error nothing set it on gets none.
PAGE_READ_ASSUME_YES = "railctl_page_read_assume_yes"


def _recorded_page(exc: BaseException) -> str | None:
    """The `CV31:CV32` token a failed `cv write --page` recorded in `details.page_selection`.

    `None` for anything else - no page recorded, or a shape this did not write. Read with
    defaults because `_meta._class_error_row` probes classes built by `__new__`, which have
    no `details` at all.
    """
    selection = (getattr(exc, "details", None) or {}).get("page_selection")
    if not isinstance(selection, dict):
        return None
    page = selection.get("page")
    if not (isinstance(page, list) and len(page) == 2 and all(isinstance(v, int) for v in page)):
        return None
    return f"{page[0]}:{page[1]}"


def default_suggestions(
    exc: BaseException, *, command: str, cv: int | None = None
) -> list[list[str]]:
    """The five suggestions this project has actually needed (docs/probe-results.md R1: a POM
    read the station never answers; a confirmation nothing can ask for on a non-interactive
    stdin; a function group whose current state could not be read; a track this tool
    refuses to drive because the layout is in an emergency state; and a CV outside what the
    resolved mode reaches, where a re-probe is the answer). Everything else defaults to
    no suggestion rather than a guess that reads as authoritative advice it is not.

    `FunctionGroupUnreadableError` is the one whose argv this function cannot build. It is
    keyed by exception type plus at most a `cv`, and the retry command needs the function token
    (`"f2"`) and the state token (`"on"`) the operator actually typed - neither of which is
    anywhere in the exception's type. So the raiser (`cli/commands/throttle.py`) assembles the
    array and this reads it back, rather than the table guessing at a command-specific shape.

    `TrackPowerError` is answered from `TRACK_POWER_RECOVERY` above, keyed by the condition the
    raiser recorded. An unrecognised or missing condition gets an empty list: this table used to
    guess there, and the guess was the command that releases the layout.
    """
    if isinstance(exc, FunctionGroupUnreadableError):
        # `getattr` and `_argv_arrays`, not a bare `exc.retry_argv`: the manifest builder
        # (`_meta._class_error_row`) and the error-tree tests probe every class with
        # `klass.__new__(klass)`, which runs no `__init__` at all, so the attribute may be
        # absent. `report_for` reaches for `cv` with the same default for the same reason.
        return _argv_arrays([getattr(exc, "retry_argv", None)])
    if isinstance(exc, CvOutOfRangeError):
        # The design's rule for a CV the resolved mode cannot reach: `cv_out_of_range` with
        # `railctl doctor`, because the bound is a fact about what this station has
        # proven and a re-probe is the one thing that could move it. A VALUE outside
        # the catalog's min/max shares the class and the exit code but not the
        # remedy - nothing the doctor measures changes 300 not fitting in 0..255 -
        # so that reason gets no suggestion rather than a runnable command that
        # cannot help. `details` is read with a default because `_meta._class_error_row`
        # probes every class with `klass.__new__(klass)`, which runs no `__init__`.
        if (getattr(exc, "details", None) or {}).get("reason") == REASON_VALUE_OUT_OF_RANGE:
            return []
        return [["railctl", "doctor"]]
    if isinstance(exc, (PomReadUnsupportedError, DecoderNotRespondingError)):
        # Both are what "a POM read failed" looks like on this hardware, and the design's own
        # rule - a failed POM read always suggests `railctl doctor` first - is written about
        # the failure, not about one of its two shapes. `DecoderNotRespondingError` is the
        # SILENT one (three attempts, no result at all: docs/probe-results.md R1), and left
        # out of this branch it fell through to the final `return []`: the exact case where
        # the operator most needs to be told to re-probe got no runnable answer at all.
        suggestions = [["railctl", "doctor"]]
        if cv is not None:
            read = ["railctl", "cv", "read", str(cv), "--mode", "service"]
            # A failed `cv write --page` recorded the page it was selecting
            # (`page_selection`), and its hint says the decoder may now sit on
            # another one. A read without `--page` would run and answer from that
            # unknown page; with it, the read selects the write's own bank first.
            # Only for an indexed CV: a page step fails against CV31 or CV32,
            # which no page indexes, and `cv read 31 --page X` is refused as
            # `page_not_applicable` - a suggestion that cannot run.
            page = _recorded_page(exc)
            if page is not None and cv in INDEXED_CV_RANGE:
                read += ["--page", page]
                # That read writes CV31/CV32 and asks first; keep a typed `--yes`.
                if getattr(exc, PAGE_READ_ASSUME_YES, False):
                    read.append("--yes")
            suggestions.append(read)
        return suggestions
    if isinstance(exc, ConfirmationRequiredError):
        # The raiser's own full argv with `--yes` appended, when it supplied
        # one (`deps.confirm`'s `retry_argv`); the bare command-path fallback
        # stays for a raiser that did not, but it is a last resort - an argv
        # with no arguments in it exits 2 rather than running.
        override = _argv_arrays([getattr(exc, "retry_argv", None)])
        return override or [["railctl", *command.split(), "--yes"]]
    if isinstance(exc, TrackPowerError):
        # `details` is read with a default because `_meta._class_error_row`
        # probes every exception class with `klass.__new__(klass)`, which runs
        # no `__init__` and leaves the attribute absent.
        condition = (getattr(exc, "details", None) or {}).get("condition")
        return [list(argv) for argv in TRACK_POWER_RECOVERY.get(condition, ())]
    return []


def report_for(
    exc: BaseException,
    *,
    command: str,
    details: dict[str, object] | None = None,
    suggestions: list[list[str]] | None = None,
) -> ErrorReport:
    """`details` is a three-way merge, in this fixed order - `exc.details` (whatever the station
    layer already recorded, e.g. `{"address": 3, "mode": "pom", "attempts": 3}`), then
    `{"cv": exc.cv}` when the exception carries one, then the caller's own `details=` argument
    last, so an explicit call-site value always wins over what the exception recorded. Merging
    in the other order would let a stale `cv` inside `exc.details` silently shadow the one this
    function itself resolves from `exc.cv`.
    """
    code = error_code(exc)
    cv = getattr(exc, "cv", None)
    merged_details: dict[str, object] = dict(getattr(exc, "details", None) or {})
    if cv is not None:
        merged_details["cv"] = cv
    if details:
        merged_details.update(details)
    # One answer, read once: `retryable` and `exit_code` are the same fact in two
    # fields, and `exit_code_for` may answer per instance (a no-acknowledgement
    # during a page restore is not worth retrying - `errors._retry_would_mislead`).
    # Deriving `retryable` from the code string alone would let the envelope say
    # "retryable: true, exit_code: 9".
    exit_code = exit_code_for(exc)
    return ErrorReport(
        code=code,
        message=str(exc),
        retryable=code in RETRYABLE_CODES and exit_code == RETRYABLE_EXIT_CODE,
        exit_code=exit_code,
        details=merged_details,
        suggestions=(
            suggestions
            if suggestions is not None
            else default_suggestions(exc, command=command, cv=cv)
        ),
        hint=getattr(exc, "hint", None),
        # Whatever the command gathered before it failed (`result.carry_warnings`).
        # Dropping them here is how a read that was retried and then failed came to
        # be published exactly like one that was never retried.
        warnings=carried_warnings(exc),
    )


def usage_report(exc: BaseException) -> ErrorReport:
    """The exit-2 report for a malformed invocation - one definition, two callers.

    `run()` uses it for a `ValueError` raised inside a command's `work()`, and `cli/main.py`
    uses it for one raised out of the Typer callback before any command started. Building it
    in two places is how the process exit code and the `exit_code` inside the JSON envelope
    drift apart: `report_for` would answer 1/`internal` for a plain `ValueError`, because
    neither `error_code` nor `exit_code_for` knows anything about it, and a script would then
    be told this tool has a bug when the operator simply typed a bad flag.

    `suggestions` and `details` are read off the exception rather than hardcoded to `[]`/`{}`,
    so a `UsageProblem` (`cli/deps.py`) reaches the envelope with the runnable argv array and
    the structured reason it was raised with. Any other `ValueError` has neither attribute and
    still publishes an empty list and an empty object.
    """
    details = getattr(exc, "details", None)
    return ErrorReport(
        code=USAGE_CODE,
        message=str(exc),
        retryable=False,
        exit_code=USAGE_EXIT_CODE,
        details=dict(details) if isinstance(details, dict) else {},
        suggestions=_argv_arrays(getattr(exc, "suggestions", None)),
        hint=getattr(exc, "hint", None),
        warnings=carried_warnings(exc),
    )


#: The words this tool uses for one operator interrupt, written once. The three routes that
#: publish it - `run()` below, and `main()`'s `typer.Abort` and parse-time branches - used to
#: retype the string, so nothing in `src/` linked them and rewording one route would have
#: left the same event described two ways. Pinned by
#: `tests/cli/test_usage_envelope.py::test_the_interrupt_wording_is_written_in_exactly_one_place`.
ABORTED_MESSAGE: Final[str] = "interrupted by the operator"


def aborted_report(command: str, *, warnings: list[ResultWarning] | None = None) -> ErrorReport:
    """The report for an operator interrupt - one definition, three callers.

    Same reason `usage_report` above exists: `run()` builds it for a `KeyboardInterrupt`
    inside a command body, and `cli/main.py` builds it twice more - for the `typer.Abort`
    that an `EOFError` becomes, and for the interrupt typer catches while the parser is
    still running. One event, so one `code`, one message and one exit code, taken from one
    place rather than from three copies that each keep matching their own.

    `command` is what `default_suggestions` is keyed on; it is `"railctl"` for both of
    `main()`'s calls, because nothing there has resolved which command was meant.

    `warnings` is what the interrupted run had gathered: the `KeyboardInterrupt` that
    carried them is not the exception this reports, so `run()` hands them over.
    """
    report = report_for(AbortedError(ABORTED_MESSAGE), command=command)
    return dataclasses.replace(report, warnings=list(warnings or []))


def _refused_level(exc: ClickUsageError) -> list[str]:
    """The argv naming the level that refused the invocation: `["railctl", "cv", "read"]`.

    Walks the context chain reading `info_name`, rather than splitting
    `ctx.command_path`. `command_path` is Click's USAGE line, not a command path: it
    splices in the usage pieces of every parent's parameters, so a GROUP declaring a
    positional argument turns the runnable `railctl sub read --help` into `railctl sub
    {layout} read --help` - a suggestion nothing can run, published under a `details`
    key called `command` that names no command.

    Measured on a throwaway app built exactly that way; no group in railctl declares a
    positional today, so nothing answers wrongly right now. This reads the chain instead
    because the day one does, `command_path` would go on returning a plausible string and
    no test would go red - the project's CLI rules turn on `suggestions` being argv a
    caller can execute, and that is not a promise to keep by remembering.

    An empty list means the failure happened before any context existed, which the caller
    answers with the root's own help.
    """
    ctx = getattr(exc, "ctx", None)
    level: list[str] = []
    while ctx is not None:
        if ctx.info_name is not None:
            level.append(ctx.info_name)
        ctx = ctx.parent
    level.reverse()
    return level


def parse_failure_report(exc: ClickUsageError) -> ErrorReport:
    """The exit-2 report for an invocation Click's parser refused, before any command ran.

    Separate from `usage_report` rather than folded into it, because none of the three
    fields that matter is read the same way off a Click exception as off a `ValueError`:

    - the message is `format_message()`, not `str(exc)`. For a `BadParameter` the raw
      string is `'abc' is not a valid int.` and only `format_message()` says WHICH option
      was being parsed - a sentence that names no option is a sentence a caller cannot act
      on. It is also Click's own wording, so nothing here re-phrases a parse failure.
    - `suggestions` is the help for the level that actually failed, read off the context
      chain by `_refused_level`. This is Click's own `Try 'railctl cv read --help'` line as
      the runnable argv array the project's CLI rules require; the root's help does not
      list a subcommand's options, so answering with `railctl --help` for a failure inside
      `cv read` sends the operator to the wrong page.
    - `details` records the Click class, which is the one machine-readable fact
      distinguishing an unknown option from a missing argument now that both publish the
      same `usage` code. The code and the exit code stay exactly `usage_report`'s, because
      a malformed invocation is a malformed invocation however it was detected.

    `exc.ctx` is `None` for a failure raised before any context exists; the root's own help
    is the only honest answer there.
    """
    level = _refused_level(exc)
    details: dict[str, object] = {"parse_error": type(exc).__name__}
    if level:
        details["command"] = " ".join(level)
    argv = level or ["railctl"]
    return ErrorReport(
        code=USAGE_CODE,
        message=exc.format_message(),
        retryable=False,
        exit_code=USAGE_EXIT_CODE,
        details=details,
        suggestions=[[*argv, "--help"]],
        hint=None,
    )


def _argv_arrays(value: object) -> list[list[str]]:
    """`value` as a list of argv arrays, or an empty list if it is not already one.

    This reads an attribute off an arbitrary `ValueError`, so the shape is whatever the
    raiser put there - `UsageProblem` annotates `list[list[str]]` but an annotation stops
    nothing at runtime, and any `ValueError` from any library may carry a `.suggestions` of
    its own. Without the check, `suggestions="railctl doctor"` published
    `[["r"], ["a"], ["i"], ["l"], ...]`: valid JSON, plausible shape, and nonsense in the one
    field whose entire purpose is to be handed to `subprocess.run` without a shell.

    A malformed value yields NO suggestion rather than a mangled one. Offering nothing costs
    a caller one idea; offering `[["r"]]` costs them a command that runs. `UsageProblem`
    itself rejects a bad value at the raise site, so our own code fails where the mistake is
    and never arrives here.
    """
    if not isinstance(value, list):
        return []
    if not all(
        isinstance(argv, list) and all(isinstance(word, str) for word in argv) for argv in value
    ):
        return []
    return [list(argv) for argv in value]


def _verbose() -> bool:
    # The one place this package reads an environment variable directly: RAILCTL_VERBOSE is
    # the global --verbose flag's env fallback (design L2), and `main.global_options` writes
    # the RESOLVED verbosity back into it before any command body runs, rather than every
    # command re-deriving verbosity on its own. That write is what makes `railctl -vv status`
    # print a traceback for an internal error; without it the flag and this switch disagree
    # and the only way to get one is an environment variable no help text mentions.
    return os.environ.get(VERBOSE_ENV, "") not in ("", "0")


def _internal_report(
    exc: BaseException, ctx: OutputContext, *, verbose: bool | None = None
) -> ErrorReport:
    """The safety net: this tool has a bug. Never a domain answer, never the operator's fault.

    `verbose` overrides the `RAILCTL_VERBOSE` lookup for the one caller that knows the answer
    before the variable is written. `main.global_options` can only write it AFTER resolution
    succeeds - it reads the same variable as the environment level for `--verbose`, so writing
    first would make this process's own flag look like an inherited value - which leaves a
    window where a failure DURING resolution has no traceback switch to consult. That window
    holds exactly the failures `main()`'s safety net exists to report, an unreadable
    `config.toml` among them, so `-vv` would go unanswered precisely when it was asked.
    """
    if _verbose() if verbose is None else verbose:
        traceback.print_exc(file=ctx.stderr)
    return ErrorReport(
        code=INTERNAL_CODE,
        message=str(exc),
        retryable=False,
        exit_code=INTERNAL_EXIT_CODE,
        details={},
        suggestions=[],
        hint=None,
        warnings=carried_warnings(exc),
    )


def leave(code: int) -> NoReturn:
    """End the process with `code`, by the route that code needs.

    `typer.Exit` for everything except the interrupt, and the exception is not a
    preference. With `standalone_mode=False`, `typer.core._main` RETURNS the code a
    `typer.Exit` carries instead of raising it - so once `aborted` became 130 in
    0.3.0, a `typer.Exit(130)` from here would reach `main()` as the plain integer
    130, which is `main()`'s sentinel for a Ctrl-C typer caught while PARSING.
    `main()` would then write a second envelope for an interrupt this function has
    already reported, putting two JSON values on the one stream the contract says
    carries exactly one.

    `SystemExit` passes through Click and typer untouched, so the report written
    just above is the only one, and the only 130 that can still reach the sentinel
    is typer's own. Pinned by
    `tests/cli/test_errors.py::test_an_interrupt_inside_a_command_body_leaves_by_system_exit`.

    Public within the cli package because `run()` is not the only caller: the four
    ndjson streaming paths (`monitor`, `backup`, `restore`, `diff`) deliberately
    bypass `run()` - they have already written their own summary line - and each of
    them can end on an interrupt, so each needs this same route out.

    Both of `run()`'s endings come through here, not only the error one: `monitor`
    reports an interrupted run as a RESULT carrying the interrupt code - a monitor
    that ran until the operator stopped it did its job - and that route would reach
    the sentinel exactly the same way.
    """
    if code == INTERRUPTED_EXIT_CODE:
        raise SystemExit(INTERRUPTED_EXIT_CODE)
    raise typer.Exit(code=code)


def run(command: str, ctx: OutputContext, work: Callable[[], CommandResult]) -> NoReturn:
    start = time.monotonic()
    try:
        result = work()
    except KeyboardInterrupt as exc:
        report = aborted_report(command, warnings=carried_warnings(exc))
    except typer.Exit:
        # typer.Exit inherits RuntimeError, so the generic `except Exception` below would
        # otherwise catch it and replace whatever exit code it carries with 1/"internal" -
        # a deliberate outcome recorded as an unexplained bug, which is this project's
        # defining failure mode one layer up. Let it through untouched.
        raise
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        # Both are ValueError subclasses, so without this branch they would land in the
        # `usage` case below and tell a script "you typed the command wrong" when a file on
        # disk was malformed. Neither is a usage error, and neither is a domain answer: a
        # command that reads a file owes the caller a RailctlError describing it (the way
        # Capabilities.load already does). Reaching here means one did not, which is a bug
        # in that command - so it is reported as one, where it will be noticed and fixed.
        report = _internal_report(exc, ctx)
    except ValueError as exc:
        report = usage_report(exc)
    except RailctlError as exc:
        report = report_for(exc, command=command)
    except Exception as exc:  # the safety net: anything else is a bug, never a domain answer
        report = _internal_report(exc, ctx)
    else:
        # Timed here, not inside build_<command> - every command gets this for free, and a
        # command that only measured its own body would miss the argv-parsing and station-open
        # time a script comparing two invocations actually cares about.
        result.elapsed_ms = round((time.monotonic() - start) * 1000)
        render(result, fmt=ctx.fmt, stdout=ctx.stdout, color=ctx.stdout_color)
        leave(result.exit_code)

    render_error(report, stderr=ctx.stderr, fmt=ctx.fmt, color=ctx.stderr_color)
    leave(report.exit_code)
