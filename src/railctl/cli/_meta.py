# src/railctl/cli/_meta.py
"""The single source of every CLI parameter: `main.py`'s global options and
every command's own options and arguments are built from the rows below by
`typer_option`/`typer_argument`/`global_option`, and `railctl schema`'s
manifest is generated from the exact same rows. A flag name, default or help
string edited in only one of the two places is the drift
`tests/cli/test_schema.py` exists to catch.

Nothing in this module restates a fact that is already written down somewhere
else. The allowed `--format`/`--color` values are the tuples `deps.py`
validates against; an exit code's meaning is the exception class's own
docstring; a published error code, its exit code and its retryability are read
off `errors.py` and `result.py`. The one thing this module owns outright is the
meaning of exit codes 0/1/2 and of the two reserved codes, because those name
no class anywhere.

`COMMANDS` holds one row per command this commit registers, not the whole
design's nine-leaf tree - see this task's note in the plan for why a row with
no matching Typer command would be the wrong kind of "documented".

`--for SECONDS` on `drive` and `function` is deliberately absent from this
milestone's tree. It belongs with the operation-resource work planned for a
later plan, not with this table.
"""

from __future__ import annotations

import difflib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any, Final, Literal

import typer

from railctl import errors
from railctl.backup.types import (
    CAVEAT_PLANNED_WITHOUT_CV29,
    CAVEAT_PLANNED_WITHOUT_MANUFACTURER,
    INCOMPLETE_HOLES,
    INCOMPLETE_INTERRUPTED,
)
from railctl.cli.config import DEFAULT_TARGET
from railctl.cli.deps import (
    ALLOWED_COLORS,
    ALLOWED_FORMATS,
    DEFAULT_FORMAT,
    DEFAULT_VERBOSE,
    UsageProblem,
)
from railctl.cli.result import (
    ERROR_SCHEMA,
    INTERNAL_CODE,
    RESERVED_CODES,
    RETRYABLE_CODES,
    USAGE_CODE,
    error_code,
)
from railctl.exit_codes import (
    DOMAIN_FAILURE_EXIT_CODE,
    EXIT_MEANINGS,
    INTERNAL_EXIT_CODE,
    PARTIAL_EXIT_CODE,
    RETRYABLE_EXIT_CODE,
    SUCCESS_EXIT_CODE,
    USAGE_EXIT_CODE,
)
from railctl.xbus.speed import MAX_SPEED_STEP

SCHEMA_SCHEMA: Final[str] = "railctl/schema/v1"

OptionType = Literal["string", "integer", "boolean", "enum"]


def _one_of(values: tuple[str, ...]) -> str:
    """ "a, b, or c" - the help-text form of an `enum` tuple, never a fourth copy of it.

    `--format`'s allowed values were spelled out as a literal in its help string, again in
    `help_epilog`'s OUTPUT section, and a third time in `ALLOWED_FORMATS` - the tuple the
    CLI actually validates against. A fourth format added to that tuple has to reach every
    place a caller reads the list, without an edit anywhere else.
    """
    return f"{', '.join(values[:-1])}, or {values[-1]}"


@dataclass(frozen=True, slots=True)
class Option:
    name: str
    help: str
    type: OptionType = "string"
    short: str | None = None
    #: The default this CLI documents, and the value the manifest publishes: what a caller
    #: gets when the flag, the environment and the config file are all silent. Never
    #: Typer's parse-time sentinel - publishing `null` for `--format` said this CLI has no
    #: default format, when it plainly has one, and `default` is a fact about the CLI while
    #: the sentinel is an implementation detail of how the default is applied.
    default: object = None
    #: True when `build_settings` applies `default` itself, at the bottom of `pick()`, so
    #: Typer must be handed `None` instead. `pick` has to tell "nothing was typed" from
    #: "typed the built-in default": handed the real default, Click would mark the flag
    #: given on every invocation and the CLI level would outrank the environment and the
    #: config file for a value nobody typed.
    late_default: bool = False
    enum: tuple[str, ...] | None = None
    required: bool = False
    env: str | None = None
    repeatable: bool = False
    #: True builds the Click pair `--flag/--no-flag` from one row, so the
    #: negative spelling can never drift from the positive one. Published in
    #: the manifest: an agent reading `"negatable": true` knows `--no-<flag>`
    #: exists without discovering it from prose.
    negatable: bool = False


@dataclass(frozen=True, slots=True)
class Argument:
    name: str
    help: str
    type: OptionType = "string"
    required: bool = True
    enum: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class CommandMeta:
    path: str
    help: str
    schema: str
    mutates: bool
    exit_codes: tuple[int, ...]
    #: Every `error.code` this command's envelope can carry. Since 0.3.0 this is
    #: the field that says WHICH failures a command has - `exit_codes` says only
    #: what the process status can be, and thirty-odd failures share one of those.
    #: A caller deciding whether a command can hit a condition reads this.
    error_codes: tuple[str, ...]
    arguments: tuple[Argument, ...] = ()
    options: tuple[Option, ...] = ()
    confirms: bool = False


# Order is quoted from the design spec's global option table (L2). Each `default` is the
# value a caller actually gets when nothing is typed - read off the constant
# `build_settings` applies, never retyped - and `late_default` is what says Typer must be
# handed `None` so `pick()` can still tell "not typed" from "typed the default".
GLOBAL_OPTIONS: Final[tuple[Option, ...]] = (
    Option(
        name="--target",
        help="auto, serial:<path>, or z21:<host>:<port>",
        type="string",
        default=DEFAULT_TARGET,
        late_default=True,
        env="RAILCTL_TARGET",
    ),
    Option(
        name="--address",
        help="locomotive address, 1..9999",
        type="integer",
        short="-a",
        # No address is the real default, so the published value and Typer's sentinel are
        # the same `None` here - `late_default` would change nothing.
        default=None,
        env="RAILCTL_ADDRESS",
    ),
    Option(
        name="--format",
        help=_one_of(ALLOWED_FORMATS),
        type="enum",
        enum=ALLOWED_FORMATS,
        default=DEFAULT_FORMAT,
        late_default=True,
        env="RAILCTL_FORMAT",
    ),
    Option(name="--json", help="alias for --format=json", type="boolean", default=False),
    Option(
        name="--verbose",
        help="repeatable: -v decoded frames, -vv raw bytes",
        type="integer",
        short="-v",
        default=DEFAULT_VERBOSE,
        late_default=True,
        env="RAILCTL_VERBOSE",
        repeatable=True,
    ),
    # `--color`'s only environment input is NO_COLOR (design spec table), read
    # later at render time - `NO_COLOR`/`TERM=dumb` are a force-plain-text
    # override, not a value in the same precedence chain as the three above.
    # Like every other `env` in this table it is published metadata and nothing
    # more; `typer_option` below hands no environment variable to Click.
    Option(
        name="--color",
        help=_one_of(ALLOWED_COLORS),
        type="enum",
        enum=ALLOWED_COLORS,
        # Applied by Click, not by `pick()`: `--color` has no config-file level, so the
        # root parameter carries the real default and `check_choice` sees a valid value
        # even when the flag is absent.
        default="auto",
        env="NO_COLOR",
    ),
    Option(
        name="--yes",
        help="answer every confirmation yes",
        type="boolean",
        short="-y",
        default=False,
    ),
    Option(
        name="--non-interactive",
        help="never prompt, even on a real terminal",
        type="boolean",
        default=False,
    ),
)

_GLOBAL_BY_NAME: Final[dict[str, Option]] = {o.name: o for o in GLOBAL_OPTIONS}


#: What an operator interrupt leaves the process with, in every command and on all three
#: routes (`_errors.run()`, `main()`'s `typer.Abort` branch, and `main()`'s parse-time
#: branch): they all publish `AbortedError`, which takes `RailctlError`'s own code because
#: it has no row of its own. Read through `exit_code_for` rather than written as the number,
#: so the set a command PUBLISHES is taken from the same table the envelope's `exit_code`
#: field is.
def _for(klass: type[errors.RailctlError]) -> int:
    """The exit code a class resolves to, asked of the map rather than typed out.

    Every published tuple below is written in these terms. Before #65 they were
    literals, which made them a second copy of `errors.EXIT_CODES` that a remap had to
    remember to update - and the `--help` page would have gone on advertising codes the
    map no longer produced, silently, because nothing compares the two. Written this way
    the tuples cannot drift: they say WHICH FAILURES a command can reach, and the numbers
    follow from that.

    `__new__` rather than a constructor: several classes take required keyword arguments
    (`cv=`, `condition=`), and nothing here needs an initialised instance.
    """
    return errors.exit_code_for(klass.__new__(klass))


ABORTED_EXIT_CODE: Final[int] = _for(errors.AbortedError)

#: One family of failures, named by class. Both published tuples a command
#: carries are derived from one of these, which is what stops `exit_codes` and
#: `error_codes` from describing two different commands: they are two
#: renderings of a single list.
#:
#: Classes rather than numbers for a second reason, which #65 turned from a
#: preference into a requirement. `RESTORE_ERRORS` and `DIFF_ERRORS` are their
#: parent family minus a failure that cannot happen there, and while every
#: class owned a number of its own that subtraction could be done on the
#: numbers. After the collapse `set(CV_WRITE_EXIT_CODES) - {_for(
#: PomReadUnsupportedError)}` deletes 9 - the code some thirty failures share -
#: and `restore` would publish a set with no domain failure in it at all, on a
#: command whose ordinary ending is one. Subtracting a class removes exactly
#: the failure meant.
ErrorFamily = tuple[type[errors.RailctlError], ...]

#: What every command can raise whatever else it does: the operator interrupt.
#: It sits here rather than in each family so that a new family cannot forget
#: it - it was missing once, while it was reachable, and `railctl schema`
#: documented three codes for a command that could leave the process with a
#: fourth.
BASE_ERRORS: Final[ErrorFamily] = (errors.AbortedError,)


def _exit_codes(family: ErrorFamily, *, extra: Sequence[int] = ()) -> tuple[int, ...]:
    """The process statuses a command carrying `family` can exit with.

    Success, the internal-error safety net and a refused invocation come with
    every command and name no class, so they are added here; everything else is
    asked of `errors.EXIT_CODES` through `_for`.

    Sorted, because `help_epilog` and the manifest publish this tuple in the
    order it is written, and appending the partial code after the base set's
    listed the codes as `0 1 2 7 9 130 8` on the `--help` page.

    `extra` carries the codes that name no exception - the partial code is the
    only one today. A command publishes it when some of its steps can complete
    before a later one fails, which is a result and not an error envelope.
    """
    return tuple(
        sorted(
            {
                SUCCESS_EXIT_CODE,
                INTERNAL_EXIT_CODE,
                USAGE_EXIT_CODE,
                *(_for(klass) for klass in (*BASE_ERRORS, *family)),
                *extra,
            }
        )
    )


def _error_codes(family: ErrorFamily) -> tuple[str, ...]:
    """The `error.code` values a command carrying `family` can put in an envelope.

    Since 0.3.0 this is the tuple that carries the capability claim the exit
    codes used to: `{2, 9, 14, 15, 17} <= set(meta.exit_codes)` said "restore
    can fail these five ways" only while five numbers meant five things. The
    numbers collapsed and the claim moved here intact.

    `_exit_codes`'s `extra` has no counterpart, deliberately. The codes it
    carries belong to results rather than to error envelopes, so there is no
    `error.code` to publish alongside them.
    """
    return tuple(
        sorted({USAGE_CODE, INTERNAL_CODE, *(klass.code for klass in (*BASE_ERRORS, *family))})
    )


# The codes a command publishes whatever else it does: success, the internal-error safety
# net, a refused invocation, and the interrupt. The interrupt was missing while it was
# reachable, so `railctl schema` - the one command whose whole set this is - documented
# three codes and could leave the process with a fourth. That is the documented-lie defect
# `STATION_ERRORS`'s comment describes: a published code that never arrives costs a
# caller one unused branch, a code that arrives unpublished drops them into their
# unknown-exit-code arm. Pinned by
# `tests/cli/test_usage_envelope.py::test_every_command_publishes_the_exit_code_an_interrupt_leaves`,
# which walks every row in the manifest.
BASE_EXIT_CODES: Final[tuple[int, ...]] = _exit_codes(())
BASE_ERROR_CODES: Final[tuple[str, ...]] = _error_codes(())

# Every failure a command that opens a `Station` and goes through `Station.exchange()` can
# actually reach: a transport fault, a malformed reply, silence, the `61 82` refusal,
# out-of-scope (a `z21:` target - one of the three `--target` forms this same table
# advertises), and `RailctlError` itself. Two of these were missing while both were
# reachable, so `railctl status --target z21:...` refused a target against a manifest that
# said it could not.
#
# This is a "can produce" set, not a "has been observed" one, and the two errors are not
# symmetric. A published code that never arrives costs a caller one unused branch. A code that
# arrives unpublished drops them into their unknown-exit-code arm on a failure this tool
# documents everywhere else. So when a failure is arguable, publish it. Only the refusal and
# out-of-scope are driven by a test today (`tests/cli/test_schema.py`, the two reachability
# guards); the rest are reachable by reading `Station.exchange` and its callers but are not
# exercised end to end. Do NOT "tighten" this family to the observed four - that is the same
# defect the comment above describes, running the other way.
#: The failures opening or configuring the serial port can raise. Named one by
#: one rather than left to `TransportError`, which is their common parent, and
#: this is the second place #65 turned a shorthand into a lie. While every class
#: took its parent's number, publishing `TransportError` published the whole
#: subtree with it. After the collapse `PortNotFound` resolves to the
#: not-found code and `PortBusy` to the retryable one - neither of them their
#: parent's - so a set built from the parent alone would omit two of the three
#: process statuses a missing or occupied port can leave, and omit every one of
#: their `error.code` strings.
PORT_ERRORS: Final[ErrorFamily] = (
    errors.AmbiguousPort,
    errors.PortBusy,
    errors.PortConfigError,
    errors.PortNotFound,
    errors.PortNotOpen,
    errors.PortNotXpressNet,
    errors.PortPermissionDenied,
)

#: The decode failures a reply can produce, named for the same reason
#: `PORT_ERRORS` are: they are `ProtocolError` subclasses, they used to be
#: covered by publishing their parent, and each one carries an `error.code` of
#: its own that no parent can stand in for.
FRAME_ERRORS: Final[ErrorFamily] = (
    errors.LinkProtocolError,
    errors.XBusChecksumError,
    errors.XBusDecodeError,
    errors.XBusEncodeError,
    errors.XBusIncompleteError,
)

STATION_ERRORS: Final[ErrorFamily] = (
    *PORT_ERRORS,
    *FRAME_ERRORS,
    errors.TransportError,
    errors.ProtocolError,
    errors.LinkTimeout,
    errors.UnsupportedCommandError,
    errors.UnsupportedFeatureError,
    errors.StationError,
    errors.RailctlError,
)
STATION_EXIT_CODES: Final[tuple[int, ...]] = _exit_codes(STATION_ERRORS)
STATION_ERROR_CODES: Final[tuple[str, ...]] = _error_codes(STATION_ERRORS)

# All three `power` states go through `Station._settle_power`, which raises
# `TrackPowerError` when the station still disagrees after the settle pause.
# `power on` and `power resume` also publish the partial code: each one
# energises the track before its remaining steps, and `power resume` releases
# the hold in the same call, so a failure after that point leaves the layout in
# a state that is a different thing from the command having done nothing.
POWER_ERRORS: Final[ErrorFamily] = (*STATION_ERRORS, errors.TrackPowerError)
POWER_EXIT_CODES: Final[tuple[int, ...]] = _exit_codes(POWER_ERRORS, extra=(PARTIAL_EXIT_CODE,))
POWER_ERROR_CODES: Final[tuple[str, ...]] = _error_codes(POWER_ERRORS)

# `drive SPEED>0` and `function` both run `throttle.preflight`, which refuses
# with `TrackPowerError` on emergency off or emergency stop and with
# `StationBusyError` on an active service-mode session. Published because they
# are reachable, not because a test happens to drive them - though
# tests/cli/test_schema.py drives both, per the rule in design spec L6.
THROTTLE_ERRORS: Final[ErrorFamily] = (
    *STATION_ERRORS,
    errors.FunctionGroupUnreadableError,
    errors.StationBusyError,
    errors.TrackPowerError,
)
THROTTLE_EXIT_CODES: Final[tuple[int, ...]] = _exit_codes(THROTTLE_ERRORS)
THROTTLE_ERROR_CODES: Final[tuple[str, ...]] = _error_codes(THROTTLE_ERRORS)

#: `doctor` publishes the partial code for the same reading `power on` publishes it
#: for: the track is live because this run energised it, and the station never
#: confirmed the hold that should be under it. The probe itself may have gone
#: perfectly - what did not is the promise about the layout - so that is a partial
#: result, not an error.
DOCTOR_ERRORS: Final[ErrorFamily] = STATION_ERRORS
DOCTOR_EXIT_CODES: Final[tuple[int, ...]] = _exit_codes(DOCTOR_ERRORS, extra=(PARTIAL_EXIT_CODE,))
DOCTOR_ERROR_CODES: Final[tuple[str, ...]] = _error_codes(DOCTOR_ERRORS)

DOCTOR_POWER_ON = Option(
    name="--power-on",
    type="boolean",
    default=False,
    help=(
        "energise the track if it is off, so D4 and D10 can run; the layout comes up HELD "
        "and stays held - `railctl power resume` is the release"
    ),
)
DOCTOR_NO_PROGRAMMING_TRACK = Option(
    name="--no-programming-track",
    type="boolean",
    default=False,
    help=(
        "skip D5-D8 (they need a decoder on the programming track); records their "
        "capabilities as unknown, never as false"
    ),
)
#: Opt-in because the measurement HOLDS the layout and then releases it. The
#: doctor otherwise holds only a layout it energised or found held, and never
#: releases one at all - the release is the moment stored speeds start
#: locomotives (measured 2026-08-09, run 5), and a diagnostic must not be what
#: chooses that moment. With this flag the operator chooses it.
DOCTOR_MEASURE_STATUS_BITS = Option(
    name="--measure-status-bits",
    type="boolean",
    default=False,
    help=(
        "measure which status bit is emergency stop and which is emergency off (D13); "
        "HOLDS the whole layout for one telegram and then releases it, so run it on a "
        "track that is live with nothing held"
    ),
)
DOCTOR_NO_SAVE = Option(
    name="--no-save",
    type="boolean",
    default=False,
    help="do not write capabilities.json",
)
_DOCTOR = CommandMeta(
    path="doctor",
    help="Probe the command station's capabilities and save capabilities.json",
    # Matches commands/doctor.py's own DOCTOR_SCHEMA, which reads it back off this
    # row - `_meta` never imports a command module, so the row is the source.
    schema="railctl/doctor/v1",
    mutates=True,  # --power-on energises the track and holds the layout
    exit_codes=DOCTOR_EXIT_CODES,
    error_codes=DOCTOR_ERROR_CODES,
    options=(
        DOCTOR_POWER_ON,
        DOCTOR_NO_PROGRAMMING_TRACK,
        DOCTOR_MEASURE_STATUS_BITS,
        DOCTOR_NO_SAVE,
    ),
)

_STATUS = CommandMeta(
    path="status",
    help="Command station status: raw byte and decoded bits",
    schema="railctl/status/v1",
    mutates=False,
    exit_codes=STATION_EXIT_CODES,
    error_codes=STATION_ERROR_CODES,
)
_VERSION = CommandMeta(
    path="version",
    help="XpressNet version and command station id",
    schema="railctl/version/v1",
    mutates=False,
    exit_codes=STATION_EXIT_CODES,
    error_codes=STATION_ERROR_CODES,
)
_SCHEMA = CommandMeta(
    path="schema",
    help="Machine-readable manifest of the command tree",
    schema=SCHEMA_SCHEMA,
    mutates=False,
    # Opens no station and reads no port, so the base codes are the whole set - which
    # includes the interrupt: a command that talks to no hardware can still be stopped by
    # the operator, and it answers that with the same `aborted` envelope as every other.
    exit_codes=BASE_EXIT_CODES,
    error_codes=BASE_ERROR_CODES,
    arguments=(
        Argument(
            name="path",
            help="command path words, for example: status",
            type="string",
            required=False,
        ),
    ),
)

DRIVE_SPEED_ARG = Argument(
    name="speed",
    help=f"speed step 0-{MAX_SPEED_STEP}",
    type="integer",
)
#: Two states, not three: given means reverse, omitted means keep whatever
#: direction the locomotive is already running. `default=None` rather than
#: `False` because `false` would publish "forward" as the default, and there is
#: no default direction - `drive` REFUSES a positive speed when it cannot read
#: the current one. Typer builds no `--no-reverse` counterpart for an
#: explicitly named flag, and the spec's command tree names none either.
DRIVE_REVERSE_OPT = Option(
    name="--reverse",
    help="run in reverse; omit to keep the locomotive's current direction",
    type="boolean",
    default=None,
)
#: The other half of `--reverse`, and the reason it exists: `drive` refuses a
#: positive speed when the station's reported direction is unknown, and a
#: refusal an operator cannot act on is not a refusal, it is a dead end. With
#: `--reverse` the only way to state a direction, there was no runnable answer
#: to "the direction could not be read" that meant forward.
DRIVE_FORWARD_OPT = Option(
    name="--forward",
    help="run forward; omit to keep the locomotive's current direction",
    type="boolean",
    default=None,
)
_DRIVE = CommandMeta(
    path="drive",
    help="Set speed step and direction",
    schema="railctl/drive/v1",
    mutates=True,
    exit_codes=THROTTLE_EXIT_CODES,
    error_codes=THROTTLE_ERROR_CODES,
    arguments=(DRIVE_SPEED_ARG,),
    options=(DRIVE_REVERSE_OPT, DRIVE_FORWARD_OPT),
)

FUNCTION_FUNC_ARG = Argument(
    name="function",
    help="f0-f28, a bare number, or an alias such as 'light'",
    type="string",
)
#: Published as an `enum` row, not a bare string. `parse_state` has always
#: accepted exactly these three, and publishing `type: "string", enum: null`
#: told an agent to discover them by trying. `commands/throttle.parse_state`
#: reads this tuple, so the manifest's list and the check are one object.
FUNCTION_STATE_ARG = Argument(
    name="state",
    help="on, off or toggle - defaults to on",
    type="enum",
    enum=("on", "off", "toggle"),
    required=False,
)
FUNCTION_FORCE_GROUP_OPT = Option(
    name="--force-group",
    help="skip reading the current function group; clears the rest of the group",
    type="boolean",
    default=False,
)
_FUNCTION = CommandMeta(
    path="function",
    help="Set F0-F28 on, off or toggle",
    schema="railctl/function/v1",
    mutates=True,
    exit_codes=THROTTLE_EXIT_CODES,
    error_codes=THROTTLE_ERROR_CODES,
    arguments=(FUNCTION_FUNC_ARG, FUNCTION_STATE_ARG),
    options=(FUNCTION_FORCE_GROUP_OPT,),
)

#: Three states, and `resume` is not an invented word: it is the name of the
#: XpressNet primitive `RESUME_OPS` (`21 81`). It exists as a state of its own
#: because `power on` now ends with the layout HELD - MEASURED 2026-08-09,
#: docs/probe-results.md, "`power on`'s stop-all was in the wrong order". An
#: emergency stop holds the station's refresh buffer and never clears it, so
#: nothing can hold and then quietly release; the release is a separate command
#: the operator runs when they are watching the layout.
_POWER_STATES: Final[tuple[str, ...]] = ("on", "off", "resume")
#: `enum` here is published metadata that `power_cmd` enforces in its own body.
#: `typer_argument` attaches no Click-level check, for the same reason
#: `typer_option` attaches no `callback=`: a `typer.BadParameter` is answered by
#: the PARSE-failure envelope, whose `details` name the Click class and nothing
#: else - not the argument, not the allowed values, not what was typed.
POWER_STATE_ARG = Argument(
    name="state", help=_one_of(_POWER_STATES), type="enum", enum=_POWER_STATES
)
#: Named in the row rather than only in the source, because a caller cannot see
#: either fact from the command's name and nothing else published them: `power
#: on` leaves the whole layout held in emergency stop, and it sends a speed-0
#: telegram to `--address` - a write to a locomotive from a command called
#: "power". The speed 0 is what keeps that one locomotive standing when the
#: hold is later released; every other locomotive is still holding whatever
#: speed the station had for it (measured 2026-08-09).
_POWER_HELP: Final[str] = (
    "Track power on, off, or resume. `power on` energises the track and leaves every "
    "locomotive held in emergency stop, and sends speed 0 to --address, keeping its stored "
    "direction where the station reports one; `power resume` releases the hold, which is the "
    "moment stored speeds start locomotives"
)
_POWER = CommandMeta(
    path="power",
    help=_POWER_HELP,
    schema="railctl/power/v1",
    mutates=True,
    exit_codes=POWER_EXIT_CODES,
    error_codes=POWER_ERROR_CODES,
    arguments=(POWER_STATE_ARG,),
)

#: `monitor`-only, never a global: no other command runs a loop there is anything to
#: bound. It exists so a caller - a test, or a script sampling the bus - can end the
#: run without an interrupt at all.
MONITOR_LIMIT = Option(
    name="--limit",
    type="integer",
    default=None,
    help="stop after N events instead of running until Ctrl-C",
)
_MONITOR = CommandMeta(
    path="monitor",
    help="Decode broadcasts and own traffic until Ctrl-C",
    schema="railctl/monitor/v1",  # matches commands/monitor.py's MONITOR_SCHEMA
    mutates=False,
    # The interrupt code is how a monitor normally ends, and every family carries it:
    # `run()` turns the operator's Ctrl-C into `AbortedError`, and the ndjson path
    # leaves with the same code by hand after its stream has been closed off. Since
    # 0.3.0 that is 130 rather than a 9 shared with real failures, which is why this
    # command's `_COMMAND_EXIT_MEANINGS` row moved to the interrupt code with it.
    exit_codes=STATION_EXIT_CODES,
    error_codes=STATION_ERROR_CODES,
    options=(MONITOR_LIMIT,),
)

# -- cv read / cv write - the first two-word command paths --------------------

#: `auto` resolves off capabilities.json (`station.resolve_mode`): POM unless
#: it is a measured no, then a proven service-mode encoding.
CV_MODES: Final[tuple[str, ...]] = ("auto", "pom", "service")
#: The user-facing flag names the TRACK the locomotive stands on, not the
#: protocol (design: "programming track" is a thing you can point at; "POM"
#: is not). `prog` runs service mode, `main` runs POM.
CV_TRACKS: Final[tuple[str, ...]] = ("prog", "main")

CV_SPEC_ARG = Argument(
    name="cvspec",
    help=(
        "one or more of: a CV number (29), a range (3-8), a comma list (1,3,29), or a "
        "catalog slug (accel_rate); tokens concatenate, duplicates collapse, "
        "first-appearance order is kept"
    ),
    type="string",
)
CV_READ_MODE_OPT = Option(
    name="--mode",
    help=f"{_one_of(CV_MODES)}; auto resolves off what `railctl doctor` measured",
    type="enum",
    enum=CV_MODES,
    default="auto",
)
CV_PAGE_OPT = Option(
    name="--page",
    help=(
        "select the ZIMO index page for CV257-512 by writing CV31:CV32, for example 145:0 "
        "(confirmed; --yes answers it); the pair is read first and re-selected as found "
        "afterwards. Without it an indexed CV aborts with index_page_required; refused "
        "when no requested CV is in 257-512"
    ),
    type="string",
    default=None,
)
#: `cv write`'s `--page`: the same flag, the same CV31:CV32 token and the same
#: parser as `cv read`'s, with help that says what a WRITE does with it, per
#: track. On the programming track the station reads the pair first and puts it
#: back afterwards, as a read does (the ZIMO MS manual, EN p. 68, says to reset
#: the CV page after programming). Over POM the pair cannot even be read on the
#: reference station (docs/probe-results.md R1), so the decoder is left on the
#: selected page, and the help says so rather than borrowing the read's promise.
CV_WRITE_PAGE_OPT = Option(
    name="--page",
    help=(
        "select the ZIMO index page for CV257-512 by first writing CV31:CV32, for example "
        "0:1 (confirmed; --yes answers it). On --track prog the pair is read first and "
        "re-selected as found afterwards; on --track main nothing can read it, so the "
        "decoder is left on that page. Refused for a CV outside 257-512; without it such "
        "a CV aborts with index_page_required"
    ),
    type="string",
    default=None,
)
CV_WRITE_CV_ARG = Argument(
    name="cv",
    help="exactly one CV number or catalog slug",
    type="string",
)
CV_WRITE_VALUE_ARG = Argument(
    name="value",
    help="the value to write, 0-255; the catalog's min/max are enforcing on write",
    type="integer",
)
#: `default=True` is what a caller gets when nothing is typed on the
#: programming track, and the manifest publishes that. `late_default` hands
#: Click `None` so the command can tell "not typed" from "typed --verify":
#: an EXPLICIT `--verify` with `--track main` is a usage error (nothing can
#: confirm a POM write), while the untyped default on `main` is simply off -
#: a silent downgrade of a typed flag is the thing the design forbids.
CV_WRITE_VERIFY_OPT = Option(
    name="--verify",
    help=(
        "read the CV back after writing (default on; --no-verify skips it; on "
        "--track main nothing can verify, so typing --verify there is refused)"
    ),
    type="boolean",
    default=True,
    late_default=True,
    negatable=True,
)
CV_WRITE_TRACK_OPT = Option(
    name="--track",
    help=(
        f"the track the locomotive stands on: {_one_of(CV_TRACKS)}. prog is the "
        f"programming track (service mode); main writes to a running locomotive (POM) "
        f"and needs --address"
    ),
    type="enum",
    enum=CV_TRACKS,
    default="prog",
)

#: What a CV read can fail with beyond a station command's own family: the
#: whole programming-error family (`CvVerifyError` included, because a `--page`
#: read verifies its CV31/CV32 selection and the restore of the pair it found,
#: and either read-back can disagree) and `TrackPowerError` from the POM
#: pre-flight and the POM track-power check. It also publishes the partial exit
#: code, for a batch where some CVs answered and others did not. Like
#: `STATION_ERRORS` this is a "can produce" family: reachability drives in
#: tests/cli/test_cv.py cover the out-of-range and index-page refusals among
#: others.
CV_PROGRAMMING_ERRORS: Final[ErrorFamily] = (
    errors.DecoderNoAckError,
    errors.ShortCircuitError,
    errors.StationBusyError,
    errors.DecoderNotRespondingError,
    errors.CvVerifyError,
    errors.CvOutOfRangeError,
    errors.PomReadUnsupportedError,
    errors.IndexPageRequiredError,
    errors.ServiceEncodingUnknownError,
    errors.ProgrammingError,
    errors.TrackPowerError,
)
#: Raised by `deps`' confirmation gate, so it belongs to exactly the commands
#: whose row says `confirms=True`. It exits 2 rather than 9 - a refused
#: invocation is fixed on the command line, not at the layout.
CONFIRM_ERRORS: Final[ErrorFamily] = (errors.ConfirmationRequiredError,)

#: The catalog refuses a CV name or a value on the way in, in every command that
#: takes one.
CATALOG_ERRORS: Final[ErrorFamily] = (errors.CatalogError,)

#: What a command that only ever speaks to the programming track cannot reach.
#: `restore` and `diff` both run at `ProgMode.SERVICE` and nothing else (M10 D1),
#: so neither can raise the POM refusal - and neither can raise `TrackPowerError`,
#: which comes from the POM pre-flight and from `Station._settle_power`. Service
#: mode energises the track by sending `21 81` through `exchange` directly, never
#: through `power_on()`, so the settle check that raises it is not on this path.
#:
#: Publishing a failure a command cannot produce costs a caller one unused branch
#: and is the safe direction - but it also makes `error_codes` stop being an
#: answer to "can this command hit this condition", which is the whole reason the
#: field exists. Where a path demonstrably does not exist, say so.
_SERVICE_ONLY_EXCLUSIONS: Final[frozenset[type[errors.RailctlError]]] = frozenset(
    {errors.PomReadUnsupportedError, errors.TrackPowerError}
)

CV_READ_ERRORS: Final[ErrorFamily] = (
    *STATION_ERRORS,
    *CV_PROGRAMMING_ERRORS,
    *CATALOG_ERRORS,
    *CONFIRM_ERRORS,
)
CV_READ_EXIT_CODES: Final[tuple[int, ...]] = _exit_codes(CV_READ_ERRORS, extra=(PARTIAL_EXIT_CODE,))
CV_READ_ERROR_CODES: Final[tuple[str, ...]] = _error_codes(CV_READ_ERRORS)

#: A write reaches the same failures and drops the partial code - one CV either
#: was written or the command failed saying why.
CV_WRITE_ERRORS: Final[ErrorFamily] = CV_READ_ERRORS
CV_WRITE_EXIT_CODES: Final[tuple[int, ...]] = _exit_codes(CV_WRITE_ERRORS)
CV_WRITE_ERROR_CODES: Final[tuple[str, ...]] = _error_codes(CV_WRITE_ERRORS)

_CV_READ = CommandMeta(
    path="cv read",
    help="Read CVs from the decoder",
    schema="railctl/cv-read/v1",
    # One path through a read WRITES the decoder: `--page` on an indexed CV
    # (CV257-512) writes the ZIMO index selectors CV31/CV32 to select the
    # page. The command reads the pair first and re-selects what it found in a
    # `finally`, but "writes two CVs and puts them back" is still a mutation,
    # and an agent deciding whether this is safe to run unattended reads this
    # field. That same path is confirmed, exactly like a `cv write` to
    # CV31/CV32 (commands/cv.py's page gate).
    mutates=True,
    exit_codes=CV_READ_EXIT_CODES,
    error_codes=CV_READ_ERROR_CODES,
    arguments=(CV_SPEC_ARG,),
    options=(CV_READ_MODE_OPT, CV_PAGE_OPT),
    confirms=True,
)
CV_WRITE_CONFIRM_OPT = Option(
    name="--confirm",
    help=(
        "the word 'factory-reset', required before CV8 can be set to 8 - which wipes every "
        "setting including the address (vendor manual p.30); --yes does not answer that "
        "one question"
    ),
    type="string",
    default=None,
)

_CV_WRITE = CommandMeta(
    path="cv write",
    help="Write one CV on the decoder, read back by default",
    schema="railctl/cv-write/v1",
    mutates=True,
    exit_codes=CV_WRITE_EXIT_CODES,
    error_codes=CV_WRITE_ERROR_CODES,
    arguments=(CV_WRITE_CV_ARG, CV_WRITE_VALUE_ARG),
    options=(CV_WRITE_VERIFY_OPT, CV_WRITE_TRACK_OPT, CV_WRITE_PAGE_OPT, CV_WRITE_CONFIRM_OPT),
    # The confirmation set {1, 8, 17, 18, 29, 31, 32, 144} lives in
    # commands/cv.py, derived from the station layer's own constants. `--page`
    # on an indexed CV writes CV31/CV32, two members of that set, so it is
    # confirmed through the same gate - on the programming track the pair is
    # put back afterwards, on the main track it is left where it was selected.
    confirms=True,
)


# -- backup - the curated-set CV backup ---------------------------------------

BACKUP_OUT_OPT = Option(
    name="--out",
    help=(
        "where the backup lands: a file path, an existing directory (the generated "
        "name is appended), or - for stdout; default ~/railctl-backups/"
        "loco-<address>-<set>.json, where <set> is curated or all"
    ),
    type="string",
    default=None,
)
BACKUP_NOTE_OPT = Option(
    name="--note",
    help="free-text note stored in the file's note field",
    type="string",
    default=None,
)
BACKUP_FORCE_OPT = Option(
    name="--force",
    help="overwrite an existing backup file; without it an existing file is refused",
    type="boolean",
    default=False,
)
#: Same three words as `cv read`'s `--mode`, but backup's `auto` is stricter:
#: it resolves to the programming track unless POM reading is MEASURED working
#: - `auto` on an unprobed station must not gamble an 80-CV run on a channel
#: nobody has seen answer (docs/probe-results.md R1: POM silence costs 6.7 s
#: per CV on this station).
BACKUP_MODE_OPT = Option(
    name="--mode",
    help=(
        f"{_one_of(CV_MODES)}; auto backs up on the programming track unless "
        f"`railctl doctor` measured POM reading as working"
    ),
    type="enum",
    enum=CV_MODES,
    default="auto",
)
#: M11's sweep, and the only spelling of it. The design's flag list also
#: mentions `--set`, which is deliberately not implemented: with `--all` it
#: would be a second way to say the same thing, and two spellings of one
#: choice is how a CLI grows a contradiction.
BACKUP_ALL_OPT = Option(
    name="--all",
    help=(
        "sweep every CV the resolved mode can reach, not only the ones the catalog "
        "names; the file records the range and marks unnamed rows source=sweep"
    ),
    type="boolean",
    default=False,
)
#: Unlike `cv read`'s `--page`, this DECLARES the page the decoder is known to
#: sit on - a backup never writes CV31/CV32, so a non-default pair read off
#: the decoder without this flag aborts rather than record rows against a
#: page the operator did not name.
BACKUP_PAGE_OPT = Option(
    name="--page",
    help=(
        "acknowledge the CV31:CV32 index page the decoder sits on, for example 145:0; "
        "a backup never writes the selectors, so a non-default pair without this aborts"
    ),
    type="string",
    default=None,
)
#: The default and the ceiling of `--retry-passes`. They live here, not in
#: `commands/backup.py`, only because this module cannot import a command; the
#: reasoning for both numbers is beside `HOLE_PASSES` there.
BACKUP_RETRY_PASSES_DEFAULT: Final[int] = 2
BACKUP_RETRY_PASSES_MAX: Final[int] = 5
#: The warning that summarises the passes. Named here because the option's
#: help quotes it, and `commands/backup.py` emits it under this same constant.
BACKUP_HOLES_RETRIED_EVENT: Final[str] = "backup.holes_retried"
#: Said when CV29 or CV8 answered only on an extra pass; named here for the
#: same reason.
BACKUP_LATE_ANSWER_EVENT: Final[str] = "backup.late_answer_not_applied"
#: The ndjson line type of one re-read; `commands/backup.py` emits it under
#: this same constant.
BACKUP_REREAD_LINE: Final[str] = "cv_reread"
#: This row's help is also where `railctl schema` documents how the ndjson
#: stream reports a re-read: the manifest publishes command and option help and
#: nothing about stream lines, so the rule rides on the option that causes it.
BACKUP_RETRY_PASSES_OPT = Option(
    name="--retry-passes",
    help=(
        f"how many extra passes re-read the CVs that were not acknowledged, 0 to "
        f"{BACKUP_RETRY_PASSES_MAX}; 0 turns them off. Programming track only. A CV that "
        f"answers on a pass is filled in, one that never does stays no_response, and the "
        f"{BACKUP_HOLES_RETRIED_EVENT} warning lists both; a CV29 or CV8 that answers only "
        f"on a pass is recorded, re-plans nothing and leaves the file incomplete, which "
        f"{BACKUP_LATE_ANSWER_EVENT} says. Each pass re-reads every CV still "
        f"unacknowledged, so a run in which most are takes up to passes + 1 times as long; "
        f"no pass is made when nothing answered at all. In ndjson there is still exactly "
        f"one cv line per planned CV; every re-read is a {BACKUP_REREAD_LINE} line after "
        f"them, carrying pass and attempts, and the last line of a CV, of either type, is "
        f"the row in the file"
    ),
    type="integer",
    default=BACKUP_RETRY_PASSES_DEFAULT,
)

#: `cv read`'s whole family, unchanged: a backup is a batch of CV reads through
#: the same station paths, so everything that family can produce - the
#: programming errors, `TrackPowerError` from the POM pre-flight, the station
#: failures - this command can produce too. Three backup-specific failures
#: share the domain-failure code (see `_COMMAND_EXIT_MEANINGS`), and
#: `PomReadUnsupportedError` is the `--mode pom` refusal when POM reading is a
#: measured no. Like the families above this is "can produce", not "has been
#: observed": the reachability drives in tests/cli/test_backup.py cover the
#: backup-specific codes, and dropping a failure an inherited path can still
#: reach is the documented-lie defect `STATION_ERRORS`'s comment describes.
#: Plus the three endings that are about the FILE rather than the decoder, all
#: three of them named in this command's `_COMMAND_EXIT_MEANINGS` row.
BACKUP_ERRORS: Final[ErrorFamily] = (
    *CV_READ_ERRORS,
    errors.BackupFileError,
    errors.BackupIncompleteError,
)
BACKUP_EXIT_CODES: Final[tuple[int, ...]] = _exit_codes(BACKUP_ERRORS, extra=(PARTIAL_EXIT_CODE,))
BACKUP_ERROR_CODES: Final[tuple[str, ...]] = _error_codes(BACKUP_ERRORS)

_BACKUP = CommandMeta(
    path="backup",
    help=(
        "Back up decoder CVs to a railctl/backup/v1 file: the curated set, or every CV "
        "the resolved mode can reach with --all"
    ),
    schema="railctl/backup/v1",
    # Reads only: a backup that changes decoder state is not a backup, and the
    # one CV pair a read path could write (the CV31/CV32 selectors) is exactly
    # what this command refuses to touch - a non-default page is acknowledged
    # with --page or the run aborts.
    mutates=False,
    # True since M11: `--all` always asks. The smallest bound `sweep_bound`
    # can return is 255 CVs, about 612 s at the measured 2.4 s each, so every
    # sweep passes the 60 s gate and a non-interactive run without `--yes`
    # exits 2 before the first CV is read. `confirms` has no per-option
    # granularity - `cv read` publishes True for a confirm that is just as
    # conditional - so the curated path never asking does not make this false.
    confirms=True,
    exit_codes=BACKUP_EXIT_CODES,
    error_codes=BACKUP_ERROR_CODES,
    options=(
        BACKUP_OUT_OPT,
        BACKUP_NOTE_OPT,
        BACKUP_FORCE_OPT,
        BACKUP_ALL_OPT,
        BACKUP_MODE_OPT,
        BACKUP_PAGE_OPT,
        BACKUP_RETRY_PASSES_OPT,
    ),
)


# -- restore - writing a curated set back out of a file -----------------------

RESTORE_FILE_ARG = Argument(
    name="file",
    help="the railctl/backup/v1 file to restore from",
    type="string",
)

#: One word, and that is the whole decision (M10 D1). `restore` runs on the
#: programming track alone: the identity gate needs reads, and on this station
#: a POM CV read is measured silent (docs/probe-results.md R1), so a main-track
#: restore could be neither gated nor verified. The option exists rather than
#: being dropped because someone will type `--track main` by analogy with
#: `cv write`, and they deserve the reason instead of "no such option" - which
#: is also why `main` is NOT published here: the manifest lists what is
#: accepted, and `commands/restore.py` answers the refused word by name.
RESTORE_TRACKS: Final[tuple[str, ...]] = ("prog",)
RESTORE_TRACK_OPT = Option(
    name="--track",
    help=(
        "prog, the programming track - the only track a restore runs on: --track main is "
        "refused because nothing there can gate the identity or verify a write"
    ),
    type="enum",
    enum=RESTORE_TRACKS,
    default="prog",
)
RESTORE_DRY_RUN_OPT = Option(
    name="--dry-run",
    help="read and compare everything, then print the plan; writes nothing at all",
    type="boolean",
    default=False,
)
RESTORE_WITH_ADDRESS_OPT = Option(
    name="--with-address",
    help=(
        "also write CV17, CV18 and CV1 (in that order, last but for CV144) and CV29 whole; "
        "needs all four read ok in the file"
    ),
    type="boolean",
    default=False,
)
RESTORE_MERGE_CV29_OPT = Option(
    name="--merge-cv29",
    help=(
        "write the file's CV29 with the decoder's own long-address bit preserved; "
        "contradicts --with-address, which writes the byte whole"
    ),
    type="boolean",
    default=False,
)
RESTORE_INCLUDE_SWEEP_OPT = Option(
    name="--include-sweep",
    help=(
        "also write rows no catalog entry names: --all sweep rows; a decoder that is not "
        "a ZIMO is refused with or without it"
    ),
    type="boolean",
    default=False,
)
RESTORE_ALLOW_INCOMPLETE_OPT = Option(
    name="--allow-incomplete",
    help=(
        "restore from an incomplete file: one with holes, or one whose set was planned "
        "without CV8 or CV29 because that value answered only on an extra pass of the "
        "backup (details.reasons on the refusal says which). The holes themselves are "
        "never written, with or without this, and it does not get a file past the "
        "refusal of a decoder that is not a ZIMO"
    ),
    type="boolean",
    default=False,
)
#: A resource-bound token, not a bare yes: the value is the serial just read
#: off the decoder, so it cannot be typed ahead of the refusal that prints it.
#: `--yes` deliberately does not answer this one - `--yes` is a habit, and the
#: whole point of the serial gate is the one case where a habit is wrong.
RESTORE_CONFIRM_OPT = Option(
    name="--confirm",
    help=(
        "the live decoder serial, as the refusal printed it (for example 251.105.75); "
        "the only way past a serial mismatch"
    ),
    type="string",
    default=None,
)

#: `cv write`'s family minus the POM refusal. A restore is a batch of
#: programming-track CV writes and reads, so the whole programming family and
#: the station failures come with it, `CvVerifyError` is the verification
#: mismatch this command is judged on, and `CvOutOfRangeError` is a file value
#: the catalog refuses. `PomReadUnsupportedError` is dropped because nothing
#: here can reach it: it is raised only where POM was asked for, and `restore`
#: has no POM path at all (D1). Several restore-specific failures share the
#: domain-failure exit code - see `_COMMAND_EXIT_MEANINGS`.
RESTORE_ERRORS: Final[ErrorFamily] = (
    *(klass for klass in CV_WRITE_ERRORS if klass not in _SERVICE_ONLY_EXCLUSIONS),
    errors.AddressSetIncompleteError,
    errors.BackupFileError,
    errors.DecoderIdentityMismatchError,
    errors.ProgrammingLockedError,
    errors.RestoreFileIncompleteError,
)
RESTORE_EXIT_CODES: Final[tuple[int, ...]] = _exit_codes(RESTORE_ERRORS)
RESTORE_ERROR_CODES: Final[tuple[str, ...]] = _error_codes(RESTORE_ERRORS)

_RESTORE = CommandMeta(
    path="restore",
    help="Write decoder CVs back from a railctl/backup/v1 file, in four verified stages",
    schema="railctl/restore/v1",
    mutates=True,
    exit_codes=RESTORE_EXIT_CODES,
    error_codes=RESTORE_ERROR_CODES,
    arguments=(RESTORE_FILE_ARG,),
    options=(
        RESTORE_DRY_RUN_OPT,
        RESTORE_WITH_ADDRESS_OPT,
        RESTORE_MERGE_CV29_OPT,
        RESTORE_INCLUDE_SWEEP_OPT,
        RESTORE_ALLOW_INCOMPLETE_OPT,
        RESTORE_TRACK_OPT,
        RESTORE_CONFIRM_OPT,
    ),
    # Every run but `--dry-run`, which writes nothing and therefore asks
    # nothing. The question names the file, the locomotive the file carries,
    # how many CVs would be written and what that costs at the measured 6 s
    # per CV.
    confirms=True,
)


# -- diff - one file against the decoder, or two files against each other -----

DIFF_FILE_ARG = Argument(
    name="file",
    help="the railctl/backup/v1 file to compare",
    type="string",
)
#: Optional, and the whole difference between the two forms of this command:
#: given, the comparison is file-to-file and opens no link at all; omitted, the
#: decoder on the programming track stands in for it.
DIFF_OTHER_ARG = Argument(
    name="file2",
    help=(
        "a second railctl/backup/v1 file to compare FILE against; the comparison is then "
        "offline and never opens a link. Omitted, FILE is compared against the decoder"
    ),
    type="string",
    required=False,
)
#: The same three words `restore` uses, because they shape the same plan - the
#: help text says "compare" rather than "write" because that is all this
#: command does with the answer.
DIFF_WITH_ADDRESS_OPT = Option(
    name="--with-address",
    help=(
        "also compare CV17, CV18, CV1 and CV29 whole; needs all four read ok in FILE. "
        "Without it they are reported as not compared, both values still shown"
    ),
    type="boolean",
    default=False,
)
DIFF_MERGE_CV29_OPT = Option(
    name="--merge-cv29",
    help=(
        "compare CV29 with the decoder's own long-address bit standing in for the file's; "
        "contradicts --with-address, which compares the byte whole"
    ),
    type="boolean",
    default=False,
)
DIFF_INCLUDE_SWEEP_OPT = Option(
    name="--include-sweep",
    help=(
        "also compare rows no catalog entry that applies to both sides names: --all sweep "
        "rows, and the ZIMO-specific rows when the two sides are not both a ZIMO"
    ),
    type="boolean",
    default=False,
)

#: `cv read`'s family minus two failures nothing in a diff can reach, and
#: without the partial code. The partial code is gone because a diff has no
#: partial ending: a live CV that does not answer is a row the plan marks
#: "live value not known", which is a reported comparison and not a
#: half-finished command. `CvVerifyError` is gone because nothing is written,
#: so nothing is verified - `cv read` publishes it only for the `--page` path
#: that writes the CV31/CV32 selectors and puts them back, and a diff refuses a
#: wrong page instead of moving it. `PomReadUnsupportedError` is gone for the
#: reason `restore` drops it: there is no POM path here to raise it (M10 D1).
DIFF_ERRORS: Final[ErrorFamily] = (
    *(
        klass
        for klass in CV_READ_ERRORS
        if klass not in {errors.CvVerifyError, *_SERVICE_ONLY_EXCLUSIONS, *CONFIRM_ERRORS}
    ),
    errors.AddressSetIncompleteError,
    errors.BackupFileError,
)
DIFF_EXIT_CODES: Final[tuple[int, ...]] = _exit_codes(DIFF_ERRORS)
DIFF_ERROR_CODES: Final[tuple[str, ...]] = _error_codes(DIFF_ERRORS)

_DIFF = CommandMeta(
    path="diff",
    help="Compare a railctl/backup/v1 file against the decoder, or against a second file",
    schema="railctl/diff/v1",
    # Reads only, on both forms, and the two-file form does not even open a
    # link. The CV31/CV32 selectors are read and never written, exactly as in
    # `backup` - and unlike `restore`, which selects the file's page because a
    # write above CV256 is refused without one. A diff that moved the index
    # bank would be comparing the CVs above 256 against registers the file
    # never described.
    mutates=False,
    exit_codes=DIFF_EXIT_CODES,
    error_codes=DIFF_ERROR_CODES,
    arguments=(DIFF_FILE_ARG, DIFF_OTHER_ARG),
    options=(DIFF_WITH_ADDRESS_OPT, DIFF_MERGE_CV29_OPT, DIFF_INCLUDE_SWEEP_OPT),
)


#: Command-scoped, and deliberately NOT the global `--address` /
#: RAILCTL_ADDRESS / config default that `drive` and `function` read through
#: `settings.address`. A user with `address = 3` configured who hits the panic
#: button `railctl stop` means "stop everything"; inheriting the convenient
#: default would stop only locomotive 3. `stop_cmd` therefore declares seven
#: global options instead of eight - this row owns the `--address`/`-a` names
#: for that command.
STOP_ADDRESS_OPT = Option(
    name="--address",
    help="stop only this locomotive; omitted means every locomotive",
    type="integer",
    short="-a",
    default=None,
)
_STOP = CommandMeta(
    path="stop",
    help="Emergency stop: all locomotives, or one with --address",
    schema="railctl/stop/v1",
    mutates=True,
    exit_codes=STATION_EXIT_CODES,
    error_codes=STATION_ERROR_CODES,
    options=(STOP_ADDRESS_OPT,),
)

# Tree order per the design spec's L2 ASCII listing: status, version, ...,
# schema last. Each later task that adds a command rebuilds this literal in
# full, its own row inserted where the nine-path tree order puts it - never
# appended to the end - so `doctor`, added last (Task 12), still lands first.
#
# This tuple is the ONE place that order is decided. Typer lists commands in the order
# `register()` calls declare them, and `railctl --help` used to say version, status, schema
# against a manifest that said status, version, schema, with a comment right here claiming
# they matched. `tests/cli/test_schema.py` compares the Click tree against this tuple, so a
# command registered out of order fails rather than quietly giving an agent and an operator
# two different tables of contents.
COMMANDS: Final[tuple[CommandMeta, ...]] = (
    _DOCTOR,
    _STATUS,
    _VERSION,
    _POWER,
    _STOP,
    _DRIVE,
    _FUNCTION,
    _MONITOR,
    _CV_READ,
    _CV_WRITE,
    _BACKUP,
    _RESTORE,
    _DIFF,
    _SCHEMA,
)

_BY_PATH: Final[dict[str, CommandMeta]] = {c.path: c for c in COMMANDS}


def _first_words() -> tuple[str, ...]:
    words: list[str] = []
    for meta in COMMANDS:
        word = meta.path.split(" ")[0]
        if word not in words:
            words.append(word)
    return tuple(words)


#: The first word of every path, in tree order, deduplicated - what the root
#: help page lists. Needed since the tree grew its first two-word paths:
#: Typer assembles plain commands first and `add_typer` groups after them,
#: whatever order the `register()` calls ran in, so without an explicit order
#: the `cv` group would list after `schema` while this table says it comes
#: before. `main._TreeOrderGroup` sorts by this tuple.
TREE_ORDER: Final[tuple[str, ...]] = _first_words()


def command_meta(path: str) -> CommandMeta:
    """The row for `path`, or a `UsageProblem` carrying something runnable.

    A bare `ValueError` published `"suggestions": []` and left the only recovery
    information in the prose of `message`, which an agent would have to parse back apart.
    The near misses stay in the message for a human; the array says what to RUN to get the
    real list, which is the one answer that is right whatever the mistyped path was.
    """
    try:
        return _BY_PATH[path]
    except KeyError:
        near = difflib.get_close_matches(path, _BY_PATH, n=3, cutoff=0.0)
        raise UsageProblem(
            f"no such command {path!r}; closest known paths: {', '.join(near)}",
            suggestions=[["railctl", _SCHEMA.path]],
        ) from None


def typer_option(option: Option) -> Any:
    """The one place a `typer.Option` is built, from one metadata row.

    No `callback=`. An `enum` row is published metadata that `deps.check_choice`
    enforces on the resolved value, NOT a Click-level check. The fix for issue
    #30 changed what a Click-level refusal looks like but not this rule: a
    callback raising `typer.BadParameter` now does reach `railctl/error/v1` with
    `"code": "usage"`, because `main()` catches the vendored `UsageError` - it
    just reaches it through `parse_failure_report`, which is a different answer
    from the one `deps.check_choice` gives. That builder writes
    `details = {"parse_error": ..., "command": ...}` and one `--help` argv array,
    where a `UsageProblem` carries the argument, the allowed values, the value
    that was typed and a suggestion that RUNS. Both positions of the flag are
    validated instead, in `build_settings` and `merge_settings`, which is what
    makes them fail identically.

    No `envvar=` either, for the same reason one layer down. `Option.env` is
    published metadata - the manifest names RAILCTL_TARGET, RAILCTL_ADDRESS,
    RAILCTL_FORMAT and RAILCTL_VERBOSE from these rows - and `build_settings`
    is the single place that READS those variables, at the environment level of
    `pick()`, below the CLI flag. Handing the same name to Click makes Click
    read and type-cast it first, before any railctl code runs, which costs two
    behaviours. `RAILCTL_ADDRESS=abc railctl schema` is then refused by the
    parser instead of by `build_settings`, so the environment level stops being
    railctl's to describe - measured before issue #30 it left Click's own rich
    usage box on stderr and no envelope at all; since that fix it would be the
    parse-failure envelope, which is the same loss of `details` the paragraph
    above describes. And `RAILCTL_FORMAT=human railctl --json status` is refused
    as a `--json`/`--format` conflict even though no `--format` was typed,
    because the environment value arrived in the slot a typed flag occupies -
    that one issue #30 did not touch.
    """
    spelled = (
        f"{option.name}/--no-{option.name.removeprefix('--')}" if option.negatable else option.name
    )
    names: list[str] = [spelled]
    if option.short is not None:
        names.append(option.short)
    return typer.Option(
        None if option.late_default else option.default,
        *names,
        help=option.help,
        count=option.repeatable,
    )


def typer_argument(argument: Argument) -> Any:
    """The one place a `typer.Argument` is built, from one metadata row."""
    return typer.Argument(... if argument.required else None, help=argument.help)


def _bare_default(option: Option) -> object:
    """The "nothing typed at the command level" default for `global_option`'s
    per-command copy - never the row's own real default, which belongs to the
    root callback alone."""
    if option.type == "boolean":
        return False
    if option.repeatable:
        return 0
    return None


def global_option(name: str) -> Any:
    """A per-command copy of a `GLOBAL_OPTIONS` row: same flags and help, but a
    bare "nothing typed here" default.

    Every registered command declares all eight of these because Click parses
    a Typer group's own options only *before* the subcommand name - without a
    per-command copy, `railctl doctor --address 3` is a usage error before
    `doctor` ever runs, even though the design's own examples put the flag
    after the verb. Only the default differs from the root copy: `merge_settings`
    layers this level over the already-resolved `Settings`, so a bare default is
    what tells "not typed after the verb" from "typed the same value again".
    Neither copy carries an `envvar` - see `typer_option`.
    """
    row = _GLOBAL_BY_NAME[name]
    return typer_option(replace(row, default=_bare_default(row), late_default=False))


#: Why a THROTTLE command refuses - the pre-flight found the station in a
#: service-mode session, which is not the `61 1F` reply `StationBusyError`'s
#: own docstring describes.
#: `drive` and `function` share one preflight, so they share one sentence.
#:
#: It names `track_power` and NOT `station_busy`, and that is the correction a
#: review caught: the two refusals come from the same preflight and read as a
#: pair, but `StationBusyError` is retryable and resolves to a different code -
#: the session it names ends on its own. Naming it here would have put a code
#: under a number it does not carry, which is the same documented lie in
#: miniature that #65 was raised to remove. `test_every_code_a_help_sentence_names
#: _carries_the_code_it_is_filed_under` is the guard.
_THROTTLE_MEANING: Final[str] = (
    "the command was refused or the station failed. The error.code says which: track_power "
    "(the layout is in emergency off or emergency stop - nothing was sent, and the layout was "
    "not touched), function_group_unreadable (the current state of the function group could "
    "not be read, so flipping one bit would have cleared the rest), or one of the station and "
    "link failures every command shares. A service-mode session blocking the throttle is "
    f"station_busy and exits {RETRYABLE_EXIT_CODE}, not this - it ends on its own, so that "
    "one is worth retrying and this one is not"
)

# `_BASE_EXIT_MEANINGS` was the four codes that named no exception class, kept here
# because `_meta` owned the prose for them alone. After #65 none of the eight names
# a class, so the table generalised and moved to `railctl/exit_codes.py` as
# `EXIT_MEANINGS`. Per-command overrides below stay here: those ARE command-specific.

# The two published codes that name no class in the exception tree, so these two sentences
# are the only error meanings this module owns. `result.RESERVED_CODES` is the set they are
# looked up from, so a third reserved code raises a KeyError here rather than going missing
# from the manifest.
_RESERVED_EXIT_CODES: Final[dict[str, int]] = {
    USAGE_CODE: USAGE_EXIT_CODE,
    INTERNAL_CODE: INTERNAL_EXIT_CODE,
}
_RESERVED_SUMMARIES: Final[dict[str, str]] = {
    USAGE_CODE: "The invocation was malformed. Fix the command line; do not retry.",
    INTERNAL_CODE: "A bug in railctl itself, never a domain answer and never the caller's fault.",
}


def _first_paragraph(text: str | None) -> str:
    """The opening paragraph of a docstring, rewrapped onto one line.

    The first PHYSICAL line is what this used to take, which made the summary depend on
    where the author's editor wrapped: `PortBusy`'s docstring breaks after a comma, so it
    published "The port exists but could not be opened - another process holds it," - a
    fragment, in the field a caller reads to find out what happened.

    A paragraph rather than a first sentence, deliberately. Cutting at the first full stop
    would publish "No reply arrived within the budget." for `LinkTimeout` and drop
    "Silence - never a negative answer.", which is the one clause this whole project turns
    on, and it would reduce `usage` to "The invocation was malformed." without the "do not
    retry" a caller is meant to act on. Everything after the first blank line is the
    reasoning behind the class, which belongs in the source and not in a manifest.

    Total by construction: a class with no docstring publishes an empty summary rather than
    taking the whole manifest down with an IndexError.
    """
    paragraph = (text or "").strip().split("\n\n", 1)[0]
    return " ".join(paragraph.split())


def _error_classes(root: type[errors.RailctlError]) -> set[type[errors.RailctlError]]:
    """Every exception class railctl defines, and ONLY those.

    The `__module__` filter is load-bearing, not tidiness, and it is the same one
    `tests/cli/test_errors.py::_tree` explains at length: CPython registers a class with its
    bases BEFORE running `__init_subclass__`, so a subclass that forgets its `code` stays in
    `__subclasses__()` as a zombie - defined enough to be walked, never finished enough to
    have a code to publish.

    Walked rather than listed so that a 32nd exception class appears in the manifest with no
    edit here. A hand-written table would be the second source of truth this whole module
    exists to prevent one layer up.
    """
    found = {root} if root.__module__ == "railctl.errors" else set()
    for sub in root.__subclasses__():
        found |= _error_classes(sub)
    return found


#: The `details` keys of an error envelope that are part of the published contract,
#: per `error.code`: the key, what it says, and - where the set is closed - every value
#: it can take. A row whose code is not here publishes NO `details` key in the manifest.
#: Absent rather than empty on purpose: an empty list would claim the error carries no
#: details at all, and most carry some that nothing has documented yet.
#: `details.reasons` of the two errors an incomplete backup file produces: why
#: `summary.complete` is false, as the tokens `BackupDocument.incomplete_reasons`
#: returns. One field for both rows, built from the constants that property is built
#: from, so a reason cannot be added there without a value here failing a test.
_INCOMPLETE_REASONS_FIELD: Final[dict[str, object]] = {
    "name": "reasons",
    "summary": (
        "Why the backup file is not complete: a list, in a fixed order, never empty on "
        "this error. A file can be incomplete with every row ok - the two planned_without "
        "values - so the counts alone do not say why."
    ),
    "values": [
        {
            "value": INCOMPLETE_HOLES,
            "summary": (
                "At least one row is no_response or error. A no_response row is unknown, "
                "not absent."
            ),
        },
        {
            "value": INCOMPLETE_INTERRUPTED,
            "summary": 'The file is the partial one an interrupted backup left ("interrupted": true).',
        },
        {
            "value": CAVEAT_PLANNED_WITHOUT_MANUFACTURER,
            "summary": (
                "CV8 answered only on an extra pass, after the set had been planned and the "
                'rows named for a decoder of unknown make: catalog.family is "unknown" and '
                "the vendor CVs are in the file unnamed. The file's caveats array carries "
                "the same code."
            ),
        },
        {
            "value": CAVEAT_PLANNED_WITHOUT_CV29,
            "summary": (
                "CV29 answered only on an extra pass, after the set had been planned "
                "without it: the file holds the speed-table CVs whether or not the decoder "
                "uses the table. The file's caveats array carries the same code."
            ),
        },
    ],
}

_ERROR_DETAIL_FIELDS: Final[dict[str, tuple[dict[str, object], ...]]] = {
    errors.BackupIncompleteError.code: (_INCOMPLETE_REASONS_FIELD,),
    errors.RestoreFileIncompleteError.code: (_INCOMPLETE_REASONS_FIELD,),
    errors.DecoderNoAckError.code: (
        {
            "name": errors.NO_ACK_SOURCE_KEY,
            "summary": (
                "Who said the decoder did not acknowledge. Neither value is a negative "
                "answer - both mean the read or write produced nothing, and only a 61 82 "
                "ever means no. Absent when the raiser recorded no source."
            ),
            "values": [
                {
                    "value": errors.NO_ACK_SOURCE_STATION,
                    "summary": "The command station sent 61 13. A telegram was received.",
                },
                {
                    "value": errors.NO_ACK_SOURCE_INFERRED,
                    "summary": (
                        "railctl decided it: the station kept answering 61 11 (ready, no "
                        "result stored) until the wait gave up, and never sent 61 13."
                    ),
                },
            ],
        },
        # The one key that changes this row's own two columns. `exit_code` and
        # `retryable` above are computed from the bare class, which can never
        # carry a detail, so the instance that answers differently has to be
        # published here or a caller reading only the manifest is told the
        # wrong thing about it.
        {
            "name": errors.PAGE_PHASE_KEY,
            "summary": (
                "Which CV31/CV32 index-page step the missing acknowledgement belongs "
                "to. Absent when it was the CV read or write itself. An open set: treat "
                "a value not listed here as the row's default."
            ),
            "values": [
                {
                    "value": "pre_read",
                    "summary": (
                        "Reading the pair as found, before anything was written. "
                        f"Exit {RETRYABLE_EXIT_CODE}, retryable true, like the row."
                    ),
                },
                {
                    "value": "select",
                    "summary": (
                        "Selecting the requested page. The indexed CV was not written. "
                        f"Exit {RETRYABLE_EXIT_CODE}, retryable true, like the row."
                    ),
                },
                {
                    "value": errors.PAGE_PHASE_RESTORE,
                    "summary": (
                        "Putting the pair found back. THIS INSTANCE IS EXIT "
                        f"{DOMAIN_FAILURE_EXIT_CODE}, RETRYABLE "
                        "FALSE, unlike the row: the index page was not put back, and a "
                        "rerun would take the page the failed run left selected for the "
                        "one the decoder started on. Read CV31/CV32 first."
                    ),
                },
            ],
        },
        {
            "name": "attempts",
            "summary": (
                "How many attempts stand behind this error, when more than one was made: "
                "2 after a service-mode operation that railctl ran again once the session "
                "gap had been waited out, the POM read's own attempt count on the main "
                "track. Absent after a single attempt. The error stays retryable either "
                "way; retry a few times, not without end - a CV that still does not "
                "acknowledge is unknown, not absent."
            ),
        },
        {
            "name": "ready_streak",
            "summary": (
                "Only with no_ack_source inferred: how many times in a row the station "
                "answered 61 11 before railctl stopped waiting."
            ),
        },
        {
            "name": "write",
            "summary": (
                "Present when a write had already gone out before this error: an object "
                "{cv, value, state, verified}. On the error of a verification read-back "
                "it is state written, verified null - the write was sent, and nothing "
                "read it back; do not assume the CV is unchanged. On a page_phase "
                "restore error it says what happened to the indexed CV (state not_sent, "
                "failed or written; an open set)."
            ),
        },
    ),
}


def _class_error_row(klass: type[errors.RailctlError]) -> dict[str, object]:
    # `klass.__new__(klass)` and never `klass(...)`: several of these take required keyword
    # arguments, and nothing here needs an initialised instance - `error_code` and
    # `exit_code_for` both answer off the class. Going through those two functions rather
    # than reading `klass.code` and `EXIT_CODES[klass]` directly is what keeps the manifest
    # answering exactly what the running CLI answers, including `StationError`'s inherited 9.
    probe = klass.__new__(klass)
    code = error_code(probe)
    row: dict[str, object] = {
        "code": code,
        "exit_code": errors.exit_code_for(probe),
        "retryable": code in RETRYABLE_CODES,
        "summary": _first_paragraph(klass.__doc__),
    }
    fields = _ERROR_DETAIL_FIELDS.get(code)
    if fields:
        row["details"] = [dict(field) for field in fields]
    return row


def _reserved_error_row(code: str) -> dict[str, object]:
    return {
        "code": code,
        "exit_code": _RESERVED_EXIT_CODES[code],
        "retryable": code in RETRYABLE_CODES,
        "summary": _RESERVED_SUMMARIES[code],
    }


def error_codes() -> list[dict[str, object]]:
    """Every machine-readable `code` string `railctl/error/v1` can carry, sorted by code.

    This is the half of the error contract the exit code cannot carry: the design's own rule
    is that domain detail belongs in `error.code` and not in the process status, so a
    manifest that published only `exit_codes` would document the coarse channel and leave a
    script to discover the useful one by triggering every failure in turn (issue #28).
    """
    rows = [_class_error_row(klass) for klass in _error_classes(errors.RailctlError)]
    rows += [_reserved_error_row(code) for code in RESERVED_CODES]
    return sorted(rows, key=lambda row: str(row["code"]))


def _output_lines(schema: str) -> list[str]:
    # `ALLOWED_FORMATS`, not the words "human, json, ndjson": the same list is already the
    # `enum` of `--format` and the tuple `deps.check_choice` validates against, and a fourth
    # format must not be able to reach the validator without reaching this line.
    return ["OUTPUT", f"  schema: {schema}", f"  formats: {', '.join(ALLOWED_FORMATS)}", ""]


#: Where an exception's own docstring is not why THIS command exits with that
#: code. `drive`/`function` refuse from the pre-flight finding a service-mode
#: session on the station, and `StationBusyError`'s docstring opens "The station
#: reported 61 1F" - a reply neither command has sent anything to provoke. The
#: class summary is right for the error-code table, where it describes the
#: class; it is wrong in a command's EXIT CODES section, where it has to
#: describe that command.
_COMMAND_EXIT_MEANINGS: Final[dict[str, dict[int, str]]] = {
    # Before #65 an override corrected a class summary: the command exited with a
    # number that named one exception, and this table said why THAT command reached
    # it. The collapse changed what an override is for. Nine now means "a real
    # failure" for every command, so the useful command-specific sentence is the
    # list of which failures this command's nine can be - the same list `error_codes`
    # publishes in the manifest, written out for a human reading `--help`.
    #
    # Four of restore's rows and three of diff's used to be separate numbers and are
    # merged here into one sentence each, because their numbers merged. Nothing was
    # dropped in the merge: every `error.code` those rows named is still named.
    "drive": {DOMAIN_FAILURE_EXIT_CODE: _THROTTLE_MEANING},
    "function": {DOMAIN_FAILURE_EXIT_CODE: _THROTTLE_MEANING},
    "doctor": {
        DOMAIN_FAILURE_EXIT_CODE: (
            "the probe could not establish the basics - D0, D1 or D2 failed, or D3 failed "
            "outright - or the link itself failed. A capability that came back unknown is "
            "NOT this: that is exit 0 with the gap named in the report"
        ),
        PARTIAL_EXIT_CODE: (
            "partial - the probe ran, but the layout is not confirmed held: this run either "
            "energised the track or released a hold it found, and the station never confirmed "
            "the hold that should be under it, or a locomotive refused the speed-0 telegram. "
            "Treat the layout as able to move"
        ),
    },
    # Three distinct endings share this command's nine, and the `error.code` string is
    # what tells them apart. That was true before the collapse too - this is the row
    # that showed the rest of the table what it would become.
    "backup": {
        DOMAIN_FAILURE_EXIT_CODE: (
            "the backup ran and the file was written, but it has holes - a no_response or "
            "error row (code backup_incomplete); or the backup file itself could not be "
            "written (code backup_file); or a station or programming failure stopped it. A "
            "skipped row never causes this - a recorded decision is not a hole. On the "
            "programming track a CV that was not acknowledged is read again first, a "
            "bounded number of times (--retry-passes), and only one still silent after "
            "that is a hole: unknown, not absent. A file with no hole is incomplete "
            "too, under the same code, when CV8 or CV29 answered only on such a pass: its "
            "set was planned without that value, and details.reasons says which "
            "(planned_without_manufacturer, planned_without_cv29; holes for the rest). An --all "
            "sweep ends here whenever one CV stays unacknowledged: silence and "
            '"this CV does not exist" cannot be told apart on this hardware, so such a '
            "row is no_response and the file is incomplete. The one sweep measured on "
            "this bench got an answer from 1023 of 1024 CVs and ended here on the one. "
            "The file is the product either way. An interrupt is exit 130 and "
            'leaves the partial file carrying "interrupted": true'
        )
    },
    "restore": {
        DOMAIN_FAILURE_EXIT_CODE: (
            "the run refused before writing anything, or stopped part-way. The error.code "
            "says which: cv_verify (a stage's read-back disagreed with what that stage "
            "intended to write, after one retry and one re-read - the mismatch table names "
            "every CV, nothing is rolled back, and re-running restore is the recovery); "
            "cv_out_of_range (a VALUE in the file falls outside the catalog's min/max for "
            "its CV, listed offender by offender, refused before the first write); "
            "index_page_required (the decoder sits on a different CV31/CV32 index page than "
            "the file was taken on, and a restore refuses rather than moving the bank); "
            "decoder_identity_mismatch (the decoder on the programming track is not the one "
            "the file came from - or, details.reason identity_unverifiable, it is not a ZIMO "
            "and so has no serial to tell it from another decoder of its make: a restore "
            "onto it is refused, dry run included, with no override, while backup and diff "
            "still work); restore_file_incomplete (the file is incomplete - it has holes, or "
            "its set was planned without CV8 or CV29, details.reasons says which - and "
            "--allow-incomplete was not given); programming_locked (live CV144 is not 0 on a "
            "decoder family that locks on it); address_set_incomplete (--with-address with "
            "CV1/CV17/CV18/CV29 not all ok in the file); or backup_file (the file is "
            "unreadable or malformed). It can also be one of the programming and station "
            "failures every CV command inherits - decoder_not_responding, short_circuit and "
            "the rest - which stop a stage part-way rather than refusing it; a "
            "decoder_no_ack is among them only when it happened while CV31/CV32 were being "
            f"put back (details.page_phase restore), and exits {RETRYABLE_EXIT_CODE} otherwise. "
            "Ctrl-C is exit 130, and nothing is rolled back"
        ),
    },
    # 0 is the row this command exists to state out loud. Every other command's
    # 0 means "nothing went wrong"; this one's also means "the answer is in the
    # payload, whatever it says", and a caller who assumed diff(1)'s convention
    # would read a decoder that differs in forty CVs as a clean match.
    "diff": {
        SUCCESS_EXIT_CODE: (
            "the comparison completed - result.differences says how many CVs differ, and 0 "
            "of them is not a different exit code. diff deliberately does NOT mirror "
            "diff(1)'s exit 1 on a difference: every non-zero code in this tool is an "
            "exception, and inventing one for a successful answer would make this table lie"
        ),
        DOMAIN_FAILURE_EXIT_CODE: (
            "no comparison was reported. The error.code says which: cv_out_of_range (a VALUE "
            "in the file falls outside the catalog's min/max for its CV - the shared planner "
            "refuses it, because a file this diff would report on is a file no restore could "
            "write); index_page_required (the decoder, or the second file, sits on a "
            "different CV31/CV32 index page than the file was taken on, so the CVs above 256 "
            "do not name the same registers); backup_file (a file is unreadable or "
            "malformed); or address_set_incomplete (--with-address with CV1/CV17/CV18/CV29 "
            "not all ok in the file, so there is no address set to compare). It can also be "
            "one of the programming and station failures every CV command inherits, which "
            "stop the live pass part-way rather than refusing it"
        ),
        ABORTED_EXIT_CODE: (
            "the operator stopped the comparison (error.code aborted). The online form "
            "reads every curated CV at about 6 s each, so an interrupt is a normal way for "
            "this command to end rather than a fault - nothing was written, and re-running "
            "costs only the time"
        ),
    },
    # The interrupt is how a normal `monitor` run ends, so its row says what the stream
    # does on the way out rather than treating it as a failure. This was a nine before
    # 0.3.0, sharing a code with real failures; it is 130 now and the sentence is the
    # same one.
    "monitor": {
        ABORTED_EXIT_CODE: (
            "the operator stopped the monitor with Ctrl-C. The ndjson stream still ends with "
            "its summary line, carrying complete: false - a monitor that ran until it was "
            "interrupted did its job"
        )
    },
    # `schema` opens no station and reads no port, so the interrupt is the only way it
    # ends other than success or a bad command line - and saying so is what makes the
    # code it publishes useful rather than merely present.
    "schema": {
        ABORTED_EXIT_CODE: (
            "the operator interrupted the run (error.code aborted). This command talks to "
            "no hardware and reads no file, so it has no other way to reach this code"
        )
    },
}


def _exit_code_lines(
    codes: Sequence[int], overrides: Mapping[int, str] = MappingProxyType({})
) -> list[str]:
    # `EXIT_MEANINGS`, not an inversion of `errors.EXIT_CODES`. That inversion is
    # what this used to do - read the meaning off the docstring of the single class
    # owning each number - and it worked only while the map was one-to-one. Under
    # #65's collapse it does not raise: inverting a non-injective dict is
    # last-writer-wins, so exit 9 would have been published with whichever of some
    # thirty classes happened to sort last. Prose about the CONTRACT lives with the
    # contract, and a published code with no sentence is a KeyError here rather than
    # a wrong answer on a help page.
    lines = ["EXIT CODES"]
    for code in codes:
        meaning = overrides.get(code) or EXIT_MEANINGS[code]
        lines.append(f"  {code}: {meaning}")
    return [*lines, ""]


def _example(meta: CommandMeta) -> str:
    required_args = " ".join(f"<{a.name}>" for a in meta.arguments if a.required)
    return " ".join(w for w in (f"railctl {meta.path}", required_args, "--format json") if w)


def help_epilog(meta: CommandMeta) -> str:
    """The fixed `OUTPUT` / `EXIT CODES` / `EXAMPLES` sections appended as
    this command's Typer `epilog`. Click supplies `Usage:` and `Options:` on
    its own.

    Built from `meta`, `errors.EXIT_CODES` and `ALLOWED_FORMATS` alone, never a clock or a
    terminal size, so this STRING is byte-identical between two runs of the same command.
    What Click then does with it is not: `app`'s
    `context_settings={"max_content_width": 100}` (Task 9) caps the help width at 100
    columns, it does not fix it, so a 40-column terminal still rewraps every line of the
    text below. Determinism is a property of what this function returns, not of what the
    terminal shows.
    """
    return "\n".join(
        [
            *_output_lines(meta.schema),
            *_exit_code_lines(meta.exit_codes, _COMMAND_EXIT_MEANINGS.get(meta.path, {})),
            "EXAMPLES",
            f"  {_example(meta)}",
        ]
    )


def group_epilog(prefix: str) -> str:
    """The same fixed headings for a command GROUP's help page (`railctl cv --help`).

    The design requires OUTPUT / EXIT CODES / EXAMPLES at every level, and a
    group sits between the root and its leaves. Everything here is read off
    the member rows: the schemas are listed per leaf (a group emits no
    envelope of its own), the exit codes are the union of what the members
    publish, and there is one example per member, in tree order.
    """
    members = [meta for meta in COMMANDS if meta.path.startswith(f"{prefix} ")]
    codes = sorted({code for meta in members for code in meta.exit_codes})
    schema_line = "; ".join(f"{meta.schema} ({meta.path})" for meta in members)
    return "\n".join(
        [
            *_output_lines(schema_line),
            *_exit_code_lines(codes),
            "EXAMPLES",
            *(f"  {_example(meta)}" for meta in members),
        ]
    )


def root_epilog() -> str:
    """The same three headings for `railctl --help`, which had none of them.

    The project's rule is fixed headings at every level, and the root is the page an
    operator reaches first. Every fact here is read off `COMMANDS`: the exit codes are the
    union of what the registered commands publish, and there is one example per command, in
    tree order. The root emits no result envelope of its own - a failure while resolving a
    global option is the error envelope, and a success always belongs to some command - so
    the OUTPUT section names `ERROR_SCHEMA` and points at the manifest for the rest.
    """
    codes = sorted({code for meta in COMMANDS for code in meta.exit_codes})
    schema_line = f"{ERROR_SCHEMA} on failure; each command names its own, see railctl schema"
    return "\n".join(
        [
            *_output_lines(schema_line),
            *_exit_code_lines(codes),
            "EXAMPLES",
            *(f"  {_example(meta)}" for meta in COMMANDS),
        ]
    )


def _option_dict(option: Option) -> dict[str, object]:
    return {
        "name": option.name,
        "short": option.short,
        "help": option.help,
        "type": option.type,
        "default": option.default,
        "enum": list(option.enum) if option.enum is not None else None,
        "required": option.required,
        "env": option.env,
        "repeatable": option.repeatable,
        "negatable": option.negatable,
    }


def _argument_dict(argument: Argument) -> dict[str, object]:
    return {
        "name": argument.name,
        "help": argument.help,
        "type": argument.type,
        "enum": list(argument.enum) if argument.enum is not None else None,
        "required": argument.required,
    }


def _command_dict(meta: CommandMeta) -> dict[str, object]:
    return {
        "path": meta.path,
        "help": meta.help,
        "schema": meta.schema,
        "mutates": meta.mutates,
        "confirms": meta.confirms,
        "exit_codes": list(meta.exit_codes),
        # Published beside `exit_codes` rather than instead of it: the two answer
        # different questions since 0.3.0. `exit_codes` is what `$?` can be, and
        # after #65 that no longer names a failure - `error_codes` is the list of
        # failures, and the row for each one in the top-level `errors` table says
        # which exit code it carries and whether it is worth retrying.
        "error_codes": list(meta.error_codes),
        "arguments": [_argument_dict(a) for a in meta.arguments],
        "options": [_option_dict(o) for o in meta.options],
    }


def manifest(paths: Sequence[str] | None = None) -> dict[str, object]:
    """The `railctl/schema/v1` payload: the whole tree, or one command.

    `paths` is `None`/empty for the whole tree; otherwise its words are
    joined with a single space and looked up as one `CommandMeta.path` -
    `command_meta`'s `ValueError` on a miss is left to propagate, uncaught,
    so `run()` (Task 8/9) turns it into the standard exit-2 error envelope.

    `error_codes` rides along in both shapes. A `code` is not a property of one
    command, and a caller who asked about a single command must not have to
    fetch the whole tree to learn the strings it may have to branch on.
    """
    payload: dict[str, object] = {
        "schema": SCHEMA_SCHEMA,
        "global_options": [_option_dict(o) for o in GLOBAL_OPTIONS],
        "error_codes": error_codes(),
    }
    if not paths:
        payload["commands"] = [_command_dict(c) for c in COMMANDS]
        return payload
    payload["command"] = _command_dict(command_meta(" ".join(paths)))
    return payload
