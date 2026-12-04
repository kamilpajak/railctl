# tests/hardware/test_service_read_confirmation.py
"""Service-read confirmation. NEEDS THE PHYSICAL YD7010 ATTACHED, AND A HUMAN AT THE BENCH.

    RAILCTL_CONFIRM_ADDRESS=<loco address> \\
        uv run pytest -m hardware -s tests/hardware/test_service_read_confirmation.py

Deselected by default (pyproject.toml's addopts carries -m 'not hardware'). `-s` is not
optional: every stage stops at a gate and waits for you to press Enter.

WHAT YOU NEED AT THE BENCH
    * the YD7010 connected over USB, nothing else driving the layout
    * the PIKO SmartDecoder XP5 locomotive (stay-alive fitted) standing ALONE on the
      PROGRAMMING track, wheels clean - every read here runs in service mode
    * RAILCTL_CONFIRM_ADDRESS set to its address (stage 1's doctor sends it function
      commands; no default, so a wrong locomotive is never addressed by accident)
    * optionally RAILCTL_CONFIRM_ARTICLE, the decoder's PIKO article number, if you know
      it - with CV7 it says which XP5 variant this is, and the meaning of CV251 depends
      on that (plan, "Unknown")
    * about twenty to thirty minutes, most of it machine time

WHAT THIS ASKS
When the station answers a service-mode read with a value, is that value the
decoder's? Stages 2-4 need nothing this plan adds and can run on any railctl from
0.4.0 on; stage 5 needs `cv read --confirm-reads` (plan Task 5).

    2. CV8 read alone, many times: does it ever come back as a value other than the
       decoder's manufacturer id, 162 (PIKO in the NMRA list)? A wrong value
       reported `ok` is the failure the plan guards against - and a CV8 that reads
       the SAME wrong value every time is that failure too, the systematic kind a
       second read cannot catch. It is never a reason to change the constant.
       `61 13` is NOT that failure - it is the station saying it could not read,
       which is honest - and is counted, not failed.
    3. CV1, CV7, CV29 and CV251 read together, many times, in a rotating order:
       does any CV ever answer with two different values, and does a failure or a
       disagreement sit at the start of its session? (2026-12-03: CV251 read 0 once
       and 61 13 the next time; CV1, CV7 and CV29 each failed 61 13 once and then
       answered.)
    4. the wall time of each single read against its value - a byte-wise scan from 0
       would take longer for larger values; a bit-wise read would not
    5. the same CVs with --confirm-reads: how often a confirmation disagrees

THIS FILE WRITES NOTHING TO THE DECODER. It never passes --page, and no command in it
can write a CV. If any stage's output shows a write, stop and record it - that is a
finding, not a retry. CV125 is READ once, for the record, as "CV125 (meaning
unverified)": a forum calls it the ACK current strength, JMRI's XP4.1 definition calls
it a coupler on-time, and JMRI's XP5.1 definitions do not define it. Nothing here
changes it.

Your real ~/.config/railctl/capabilities.json is never touched: the run writes into a
temporary directory.
"""

from __future__ import annotations

import json
import os
import sys
import time
from collections import Counter

import pytest
from typer.testing import CliRunner

from railctl.cli.main import app
from railctl.exit_codes import PARTIAL_EXIT_CODE

pytestmark = pytest.mark.hardware

ADDRESS = os.environ.get("RAILCTL_CONFIRM_ADDRESS", "")
ARTICLE = os.environ.get("RAILCTL_CONFIRM_ARTICLE", "")
#: PIKO's NMRA manufacturer id (JMRI xml/decoderIndex.xml: mfg="PIKO" mfgID="162").
#: Fixed from that source BEFORE the run, and deliberately not configurable: the
#: canary is only worth anything if its expected value does not come from the
#: instrument it checks. A CV8 that reads something else - once or every time - is
#: the finding, never a constant to adjust; a consistent mismatch is exactly the
#: systematic error a second read cannot catch (plan decision 4).
EXPECTED_CV8 = 162
REPEATS = int(os.environ.get("RAILCTL_CONFIRM_REPEATS", "10"))
#: Read together in stage 3 and stage 5: the four CVs the 2026-12-03 session saw
#: fail and recover, CV251 the one that read 0 and then 61 13.
WATCHED_CVS = (1, 7, 29, 251)
#: Meaning UNVERIFIED on the XP5: a forum calls it the ACK motor-current strength
#: (1-32, 0 meaning 10); JMRI's XP4.1 definition (piko/cv124.129_v4.1.xml) calls it
#: "On time - coupling", value x 100 ms, default 10; JMRI's XP5.1 definitions do not
#: define it. Read once so the run records the value; NEVER written here.
UNVERIFIED_CV = 125

runner = CliRunner()


@pytest.fixture(scope="module")
def bench_config(tmp_path_factory):
    return tmp_path_factory.mktemp("railctl-readconfirm")


@pytest.fixture(scope="module")
def observations():
    """Everything the stages saw, printed again at the end as one record."""
    return {}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, bench_config):
    if not ADDRESS:
        pytest.skip("set RAILCTL_CONFIRM_ADDRESS to the locomotive's address")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(bench_config))
    for key in ("RAILCTL_TARGET", "RAILCTL_ADDRESS", "RAILCTL_VERBOSE", "RAILCTL_FORMAT"):
        monkeypatch.setenv(key, "")
        monkeypatch.delenv(key)


def _gate(question: str) -> None:
    if not sys.stdin.isatty():
        pytest.skip("run with -s: this file gates every stage on a human pressing Enter")
    print(f"\n{'=' * 78}\n{question}\n{'=' * 78}")
    input("press Enter when ready, or Ctrl-C to stop here: ")


def _run(*argv: str):
    result = runner.invoke(app, list(argv))
    print(f"\n$ railctl {' '.join(argv)}\n{result.stdout}\n--- stderr ---\n{result.stderr}")
    return result


def _require_stage_1(bench_config) -> None:
    if not (bench_config / "railctl" / "capabilities.json").exists():
        pytest.skip("stage 1 has not run in this invocation - run the whole file")


#: Error codes that ARE a measurement of the CV: the station tried the decoder and
#: reported an outcome for it. A whole-command failure with any other code -
#: port_busy, station not found, a usage error, a short - means the instrument
#: never got to the decoder, and counting it as an outcome would let a broken
#: instrument pass for a clean run.
DECODER_OUTCOMES = frozenset({"decoder_no_ack", "decoder_not_responding", "cv_read_unconfirmed"})


def _rows(result) -> list[dict]:
    """The `cvs` rows of a `cv read` run. When the whole command failed (no
    stdout envelope), one synthetic row carrying the error code - but only if
    that code is a decoder outcome. Anything else FAILS the stage here: this
    invocation measured nothing, and skipping it would let a stage pass on
    zero readings."""
    if result.stdout.strip():
        return json.loads(result.stdout)["result"]["cvs"]
    lines = result.stderr.strip().splitlines()
    if not lines:
        pytest.fail(f"exit {result.exit_code} with no output at all: nothing was measured")
    code = json.loads(lines[-1])["code"]
    if code not in DECODER_OUTCOMES:
        pytest.fail(
            f"the whole command failed with {code} (exit {result.exit_code}): the "
            f"instrument never reached the decoder, so this invocation measured nothing"
        )
    return [{"cv": None, "status": "failed", "error": code}]


def _outcome(row: dict) -> str:
    """One row as a short token: the value, or the error code."""
    if row.get("status") == "ok":
        return str(row["value"])
    return row.get("error") or row.get("status", "?")


def _require_values(tokens, what: str) -> int:
    """Fail the stage when not one read produced a value; return how many did.
    A stage that saw only `61 13` measured the station's honesty, not whether
    its values are right, and must not read as a clean run in Task 8."""
    values = sum(1 for token in tokens if token.isdigit())
    assert values, f"{what}: no read produced a VALUE, so nothing here was measured"
    return values


def _rotated(cvs: tuple[int, ...], repeat: int) -> tuple[int, ...]:
    """`cvs` rotated by `repeat`, so each CV takes each position in turn and a
    CV's outcomes are not confounded with its place in the session."""
    shift = repeat % len(cvs)
    return cvs[shift:] + cvs[:shift]


def _session_place(position: int) -> str:
    """Where a read at this index of one invocation sits in its session. A
    fresh invocation reads its FIRST CV alone, in a session of its own
    (`_read_specs_in_service_sessions`, the unknown-gap retry), and the rest in
    one batch session - so index 0 and index 1 are each the first read of a
    session, and every later index is not."""
    return "first" if position <= 1 else "later"


def test_1_doctor_establishes_the_service_encodings(bench_config, observations):
    _gate(
        "STAGE 1 of 5 - doctor probe, no --power-on.\n"
        "\n"
        "  - the PIKO locomotive ALONE on the PROGRAMMING track, wheels clean\n"
        "  - nothing else driving the layout\n"
        f"  - address {ADDRESS} gets function commands (D11/D12); no speed, no CV write\n"
        "\n"
        "The relay clicks on every service-mode session; that is expected."
    )
    result = _run("doctor", "--address", ADDRESS, "--format", "json")
    assert result.exit_code in (0, PARTIAL_EXIT_CODE), result.stderr
    caps = json.loads(result.stdout)["result"]["capabilities"]
    proven = [name for name in ("z21_cv_opcodes", "service_direct_cv") if caps[name] is True]
    observations["encodings"] = proven
    assert proven, f"no service-mode encoding proven on this decoder: {caps}"


def test_2_cv8_alone_never_reads_as_a_wrong_value(bench_config, observations):
    _require_stage_1(bench_config)
    _gate(
        f"STAGE 2 of 5 - CV8 read {REPEATS} times, one session each.\n"
        f"Expected value {EXPECTED_CV8}. About {REPEATS * 3} s at the ZIMO's pace; no PIKO "
        "read has been timed yet (stage 4 does that)."
    )
    seen: list[tuple[str, float]] = []
    for _ in range(REPEATS):
        start = time.monotonic()
        result = _run("cv", "read", "8", "--mode", "service", "--format", "json")
        seen.append((_outcome(_rows(result)[0]), time.monotonic() - start))
    observations["cv8"] = seen
    print(f"\nCV8 outcomes: {Counter(token for token, _ in seen)}")
    observations["cv8_values"] = _require_values([token for token, _ in seen], "stage 2")
    wrong = [token for token, _ in seen if token.isdigit() and int(token) != EXPECTED_CV8]
    consistent = bool(wrong) and len(wrong) == observations["cv8_values"] and len(set(wrong)) == 1
    observations["cv8_wrong_kind"] = (
        "consistent" if consistent else "intermittent" if wrong else "none"
    )
    assert not wrong, (
        f"CV8 answered {wrong} as a VALUE, not {EXPECTED_CV8} "
        f"({observations['cv8_wrong_kind']}): the station reported a byte the decoder "
        f"does not hold. Record it in docs/probe-results.md - this is the finding the "
        f"plan exists for. Do NOT change EXPECTED_CV8 to match it: a consistent "
        f"mismatch is the systematic error a second read cannot catch."
    )


def test_3_no_watched_cv_answers_with_two_different_values(bench_config, observations):
    _require_stage_1(bench_config)
    _gate(
        f"STAGE 3 of 5 - CV{', CV'.join(map(str, WATCHED_CVS))} read together, "
        f"{REPEATS} times in a rotating order,\none invocation each, then "
        f"CV{UNVERIFIED_CV} once for the record."
    )
    per_cv: dict[int, list[str]] = {cv: [] for cv in WATCHED_CVS}
    #: (invocation, index in it, first-or-later in its session, CV, outcome)
    placed: list[tuple[int, int, str, int, str]] = []
    for repeat in range(REPEATS):
        order = _rotated(WATCHED_CVS, repeat)
        result = _run(
            "cv", "read", ",".join(map(str, order)), "--mode", "service", "--format", "json"
        )
        rows = _rows(result)
        if rows[0]["cv"] is None:
            for index, cv in enumerate(order):
                per_cv[cv].append(rows[0]["error"])
                placed.append((repeat, index, _session_place(index), cv, rows[0]["error"]))
            continue
        assert [row["cv"] for row in rows] == list(order), (
            "cv read did not report the CVs in the order given; the positions recorded "
            "below would be wrong"
        )
        for index, row in enumerate(rows):
            per_cv[row["cv"]].append(_outcome(row))
            placed.append((repeat, index, _session_place(index), row["cv"], _outcome(row)))
    unverified = _rows(
        _run("cv", "read", str(UNVERIFIED_CV), "--mode", "service", "--format", "json")
    )
    observations["watched"] = per_cv
    observations["watched_placed"] = placed
    observations["watched_values"] = _require_values(
        [token for tokens in per_cv.values() for token in tokens], "stage 3"
    )
    observations["cv125_meaning_unverified"] = _outcome(unverified[0])
    observations["variant"] = {"cv7": per_cv[7], "article": ARTICLE or "not given"}
    for cv, tokens in per_cv.items():
        print(f"CV{cv}: {Counter(tokens)}")
    print("\nnon-value outcomes by place in session:")
    print(f"  {Counter(place for _, _, place, _, token in placed if not token.isdigit())}")
    unverified_token = observations["cv125_meaning_unverified"]
    print(f"CV{UNVERIFIED_CV} (meaning unverified, read only): {unverified_token}")
    split = {
        cv: sorted({token for token in tokens if token.isdigit()})
        for cv, tokens in per_cv.items()
        if len({token for token in tokens if token.isdigit()}) > 1
    }
    assert not split, (
        f"these CVs answered with more than one VALUE: {split}. At most one of each can "
        f"be the decoder's - the station reported the others as ok."
    )


def test_4_read_time_against_value(bench_config, observations):
    """An observation, not a check: it prints and never fails on what it sees.

    Each CV is read alone, so every timing carries the same fixed cost (one
    session, one gap) and differs only in what the station did for the value.
    """
    _require_stage_1(bench_config)
    _gate(
        f"STAGE 4 of 5 - CV8 and CV{', CV'.join(map(str, WATCHED_CVS))} read alone, "
        "3 times each,\ntimed. About five minutes."
    )
    timed: list[tuple[str, int, float]] = []
    for cv in (8, *WATCHED_CVS):
        for _ in range(3):
            start = time.monotonic()
            result = _run("cv", "read", str(cv), "--mode", "service", "--format", "json")
            timed.append((_outcome(_rows(result)[0]), cv, time.monotonic() - start))
    observations["timing"] = timed
    # It does not judge the values, but a timing table with no values in it
    # answers nothing about time against value.
    _require_values([token for token, _, _ in timed], "stage 4")
    print("\nsingle-read wall times, sorted by value (value, CV, seconds):")
    for token, cv, seconds in sorted(timed, key=lambda t: (not t[0].isdigit(), t[0].zfill(3))):
        print(f"  {token:>24}  CV{cv:<4} {seconds:6.2f}")
    print(
        "\nA byte-wise scan from 0 costs one verify per candidate value, so a read of "
        "~160 takes many seconds longer than a read of ~3; a bit-wise read takes about "
        "the same time for any value. Record which shape these numbers have."
    )


def test_5_confirmed_reads_say_how_often_two_reads_disagree(bench_config, observations):
    _require_stage_1(bench_config)
    _gate(
        f"STAGE 5 of 5 - CV8 and CV{', CV'.join(map(str, WATCHED_CVS))} with "
        f"--confirm-reads, {REPEATS} times.\n"
        "Each CV is read twice per session (plus a spacer when needed): about twice "
        "stage 3's time."
    )
    cvs = (8, *WATCHED_CVS)
    tokens: dict[int, list[str]] = {}
    #: every cv_read_unconfirmed row: the invocation, the CV, its index in the
    #: invocation, first-or-later in its session, the REASON_* code, every byte
    #: measured, and every other outcome of the same invocation (did it also meet
    #: `61 13`? - Task 8 asks, to choose between default and on-evidence confirmation)
    unconfirmed: list[dict] = []
    for repeat in range(REPEATS):
        order = _rotated(cvs, repeat)
        spec = ",".join(map(str, order))
        result = _run(
            "cv", "read", spec, "--confirm-reads", "--mode", "service", "--format", "json"
        )
        rows = _rows(result)
        if rows[0]["cv"] is None:
            # Every CV failed with a decoder outcome: record it on each, never skip it.
            for cv in order:
                tokens.setdefault(cv, []).append(rows[0]["error"])
            continue
        assert [row["cv"] for row in rows] == list(order), (
            "cv read did not report the CVs in the order given; the positions recorded "
            "below would be wrong"
        )
        for index, row in enumerate(rows):
            tokens.setdefault(row["cv"], []).append(_outcome(row))
            if row.get("status") == "ok":
                assert row["confirmed"] is True, row
            if row.get("error") == "cv_read_unconfirmed":
                entry = {
                    "invocation": repeat,
                    "cv": row["cv"],
                    "index": index,
                    "place": _session_place(index),
                    "reason": row["unconfirmed_reason"],
                    "reads": row["reads"],
                    "same_invocation": [_outcome(other) for other in rows],
                }
                unconfirmed.append(entry)
                print(f"UNCONFIRMED {entry}")
    observations["confirmed"] = tokens
    observations["unconfirmed"] = unconfirmed
    observations["confirmed_values"] = _require_values(
        [token for seen in tokens.values() for token in seen], "stage 5"
    )
    for cv, seen in sorted(tokens.items()):
        print(f"CV{cv}: {Counter(seen)}")
    # N for Task 8: reads that returned a value. A confirmed `ok` row is two
    # such reads; stage 4 is excluded because it re-reads the same CVs to time
    # them, not to count wrong values.
    observations["N_value_reads"] = (
        observations.get("cv8_values", 0)
        + observations.get("watched_values", 0)
        + 2 * observations["confirmed_values"]
    )
    print(f"\nTHE RECORD\n{json.dumps(observations, indent=2, default=str)}")
    wrong = [token for token in tokens.get(8, []) if token.isdigit() and int(token) != EXPECTED_CV8]
    assert not wrong, f"a CONFIRMED CV8 read {wrong}: two reads agreed on a wrong value"
