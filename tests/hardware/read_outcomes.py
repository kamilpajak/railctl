# tests/hardware/read_outcomes.py
"""What one `railctl cv read` run measured, read off its envelopes.

The read-confirmation hardware file counts outcomes per CV, and two shapes of
the `cv read` contract would make it count wrong if it read only `status`,
`value` and `error`:

- a new process retries its FIRST read once after a `61 13`, and when the retry
  answers the row is a plain `ok`. The only trace is a `service.session_retried`
  warning. Unread, "failed 61 13, then answered" is one more clean value;
- when NO requested CV produces a value, `cv read` prints no rows at all and
  exits with the first CV's error. That one code says nothing about the other
  CVs - they may have met something else, or never been on the wire.

Pure functions over stdout, stderr and the exit code, like
tests/hardware/ports.py, and for the same reason: tests/hardware/ is deselected
without the bench. tests/cli/test_hardware_read_outcomes.py runs these against
envelopes the real `cv read` command produces, on every commit.
"""

from __future__ import annotations

import json

import pytest

#: Error codes that ARE a measurement of the CV: the station tried the decoder and
#: reported an outcome for it. A whole-command failure with any other code -
#: port_busy, station not found, a usage error, a short - means the instrument
#: never got to the decoder, and counting it as an outcome would let a broken
#: instrument pass for a clean run.
DECODER_OUTCOMES = frozenset({"decoder_no_ack", "decoder_not_responding", "cv_read_unconfirmed"})
#: The warning a fresh invocation attaches when its first read answered `61 13`
#: and was read again (`CvProgrammer._retry_once_for_unknown_gap`).
RETRY_WARNING = "service.session_retried"
#: Prefix of the token for a first read that failed `61 13` and then answered.
RETRIED = "61 13 then "
#: A row the command never put on the wire (a batch-ending error came first).
NOT_ON_THE_WIRE = "skipped"


def measure(result) -> dict:
    """One `cv read` run as what it measured.

    `rows` - the envelope's `cvs`, or None when the whole command failed.
    `whole` - `{code, details}` of that failure, or None. Only a decoder outcome
        gets this far: any other code FAILS the stage here, because this
        invocation measured nothing and skipping it would let a stage pass on
        zero readings.
    `retried` - whether the invocation's first read answered `61 13` and was
        read again: True or False from the envelope's warnings, None when the
        whole command failed (an error envelope carries no warnings, so it is
        not known from here - never False).
    """
    if result.stdout.strip():
        body = json.loads(result.stdout)
        retried = any(w.get("name") == RETRY_WARNING for w in body.get("warnings") or [])
        return {"rows": body["result"]["cvs"], "whole": None, "retried": retried}
    lines = result.stderr.strip().splitlines()
    if not lines:
        pytest.fail(f"exit {result.exit_code} with no output at all: nothing was measured")
    envelope = json.loads(lines[-1])
    code = envelope["code"]
    if code not in DECODER_OUTCOMES:
        pytest.fail(
            f"the whole command failed with {code} (exit {result.exit_code}): the "
            f"instrument never reached the decoder, so this invocation measured nothing"
        )
    return {
        "rows": None,
        "whole": {"code": code, "details": envelope.get("details") or {}},
        "retried": None,
    }


def token_for(row: dict, *, retried: bool = False) -> str:
    """One row as a short token: the value, or the error code. `retried` marks
    the invocation's first read when it answered `61 13` before this."""
    if row.get("status") == "ok":
        token = str(row["value"])
    else:
        token = row.get("error") or row.get("status", "?")
    return f"{RETRIED}{token}" if retried else token


def value_of(token: str) -> int | None:
    """The value a token carries, or None. `61 13 then 162` carries 162: the
    station did report that byte, after first reporting that it could not read."""
    tail = token.removeprefix(RETRIED)
    return int(tail) if tail.isdigit() else None


def single_token(reading: dict) -> str:
    """The token of an invocation that read ONE CV. A whole-command failure is
    then that CV's own outcome - there is no other CV it could belong to. (A
    `decoder_no_ack` here is already two `61 13`s: the retry ran before it.)"""
    if reading["rows"] is None:
        return reading["whole"]["code"]
    return token_for(reading["rows"][0], retried=reading["retried"])


def whole_failure(invocation: int, cvs: tuple[int, ...], whole: dict) -> dict:
    """A run of several CVs in which NO CV produced a value. `cv read` then
    exits with the FIRST CV's error and no rows, so the envelope says nothing
    about the others: they may have failed the same way, failed another way,
    or never been on the wire. Recorded once, against the invocation - copying
    the code onto every CV would invent measurements."""
    return {
        "invocation": invocation,
        "cvs": list(cvs),
        "code": whole["code"],
        "details": whole["details"],
    }


def first_cv_of_whole_failure(cvs: tuple[int, ...], whole: dict) -> int | None:
    """The one CV a whole-command failure IS a measurement of: the first one
    asked for, which (asked in ascending order) is also the first on the wire.
    Only when the envelope names it - otherwise nobody is credited."""
    return cvs[0] if whole["details"].get("cv") == cvs[0] else None
