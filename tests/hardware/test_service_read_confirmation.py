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
    3. CV1, CV7, CV29 and CV251 read together, many times: does any CV ever answer
       with two different values, and does a failure sit at the start of a session?
       (2026-12-03: CV251 read 0 once and 61 13 the next time; CV1, CV7 and CV29
       each failed 61 13 once and then answered.)
    4. the wall time of each single read against its value - a byte-wise scan from 0
       would take longer for larger values; a bit-wise read would not
    5. the same CVs with --confirm-reads: how often a confirmation disagrees

WHAT STAGES 3 AND 5 CANNOT SEPARATE
railctl sends a batch in ASCENDING CV order whatever order is asked for: the lowest
CV alone in the invocation's first session, the rest in a second one
(tests/hardware/read_places.py, checked against the real read in
tests/station/test_hardware_read_places.py). So CV1 is always the invocation's first
read and CV7 always the first read of the batch session - a CV's place is fixed by
its number, and asking in another order changes only the order of the rows printed.
"CV1 fails" and "the first read fails" are therefore ONE observation in these two
stages. The comparison is stages 2 and 4, where each CV is read alone and so is the
first read of its own invocation.

THE RETRY THAT WOULD OTHERWISE HIDE A 61 13
Each `cv read` here is a new process, and a new process retries its FIRST read once
after a `61 13` (it cannot know when the last session closed). When the retry
answers, the row is a plain `ok` - "failed 61 13, then answered", the 2026-12-03
symptom itself, would be counted as a clean value. The envelope says so in a
`service.session_retried` warning, and every stage reads it
(tests/hardware/read_outcomes.py): such a read is recorded as `61 13 then <value>`,
counted as a failure at its place, and kept out of stage 4's timing table (it cost
two sessions and the gap between them).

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
from tests.hardware.read_outcomes import (
    NOT_ON_THE_WIRE,
    RETRIED,
    first_cv_of_whole_failure,
    measure,
    single_token,
    token_for,
    value_of,
    whole_failure,
)
from tests.hardware.read_places import first_read_places, wire_sessions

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


def _require_values(tokens, what: str) -> int:
    """Fail the stage when not one read produced a value; return how many did.
    A stage that saw only `61 13` measured the station's honesty, not whether
    its values are right, and must not read as a clean run in Task 8."""
    values = sum(1 for token in tokens if value_of(token) is not None)
    assert values, f"{what}: no read produced a VALUE, so nothing here was measured"
    return values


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
        seen.append((single_token(measure(result)), time.monotonic() - start))
    observations["cv8"] = seen
    print(f"\nCV8 outcomes: {Counter(token for token, _ in seen)}")
    observations["cv8_values"] = _require_values([token for token, _ in seen], "stage 2")
    observations["cv8_retried"] = sum(1 for token, _ in seen if token.startswith(RETRIED))
    print(
        f"first read answered 61 13 and was read again: {observations['cv8_retried']} of "
        f"{REPEATS} invocations"
    )
    values = [value for token, _ in seen if (value := value_of(token)) is not None]
    wrong = [value for value in values if value != EXPECTED_CV8]
    consistent = bool(wrong) and len(wrong) == len(values) and len(set(wrong)) == 1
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
    # Asked for in ascending order, which is the order they are sent in anyway:
    # row `index` is then also the order of the CVs' first reads on the wire.
    order = tuple(sorted(WATCHED_CVS))
    places = first_read_places(order)
    sessions = wire_sessions(order)
    _gate(
        f"STAGE 3 of 5 - CV{', CV'.join(map(str, order))} read together, {REPEATS} times, "
        f"one invocation each,\nthen CV{UNVERIFIED_CV} once for the record.\n"
        f"On the wire, every time: {sessions} - one list per session. A CV's place is "
        "fixed by its number;\nstage 4 is where each CV is a first read."
    )
    per_cv: dict[int, list[str]] = {cv: [] for cv in order}
    #: one entry per read that was ON THE WIRE and reported: the invocation,
    #: the CV, the place of its read in the session, and the outcome token
    placed: list[dict] = []
    whole_failures: list[dict] = []
    for repeat in range(REPEATS):
        result = _run(
            "cv", "read", ",".join(map(str, order)), "--mode", "service", "--format", "json"
        )
        reading = measure(result)
        if reading["rows"] is None:
            whole_failures.append(whole_failure(repeat, order, reading["whole"]))
            first = first_cv_of_whole_failure(order, reading["whole"])
            if first is not None:
                code = reading["whole"]["code"]
                per_cv[first].append(code)
                placed.append(
                    {"invocation": repeat, "cv": first, "place": places[first], "outcome": code}
                )
            continue
        rows = reading["rows"]
        assert [row["cv"] for row in rows] == list(order), (
            "cv read did not report the CVs in the order given; the places recorded "
            "below would be wrong"
        )
        for index, row in enumerate(rows):
            token = token_for(row, retried=reading["retried"] and index == 0)
            per_cv[row["cv"]].append(token)
            if row.get("status") == NOT_ON_THE_WIRE:
                continue
            placed.append(
                {
                    "invocation": repeat,
                    "cv": row["cv"],
                    "place": places[row["cv"]],
                    "outcome": token,
                }
            )
    unverified = single_token(
        measure(_run("cv", "read", str(UNVERIFIED_CV), "--mode", "service", "--format", "json"))
    )
    observations["watched"] = per_cv
    observations["watched_wire"] = sessions
    observations["watched_placed"] = placed
    observations["watched_whole_failures"] = whole_failures
    observations["watched_values"] = _require_values(
        [token for tokens in per_cv.values() for token in tokens], "stage 3"
    )
    observations["cv125_meaning_unverified"] = unverified
    observations["variant"] = {"cv7": per_cv[7], "article": ARTICLE or "not given"}
    for cv, tokens in per_cv.items():
        print(f"CV{cv} ({places[cv]}): {Counter(tokens)}")
    # A token that is not a bare number is a read that did not simply answer:
    # an error, or `61 13 then <value>`. The denominator is printed with it.
    print("\nreads on the wire, by place in session:")
    print(f"  {Counter(entry['place'] for entry in placed)}")
    print("of those, reads that did not simply answer with a value:")
    print(f"  {Counter(entry['place'] for entry in placed if not entry['outcome'].isdigit())}")
    print(f"invocations in which NO CV produced a value: {whole_failures}")
    print(f"CV{UNVERIFIED_CV} (meaning unverified, read only): {unverified}")
    split = {}
    for cv, tokens in per_cv.items():
        values = sorted({value for token in tokens if (value := value_of(token)) is not None})
        if len(values) > 1:
            split[cv] = values
    assert not split, (
        f"these CVs answered with more than one VALUE: {split}. At most one of each can "
        f"be the decoder's - the station reported the others as ok."
    )


def test_4_read_time_against_value(bench_config, observations):
    """An observation, not a check: it prints and never fails on what it sees.

    Each CV is read alone, by a new process, so every read that simply
    answers carries the same fixed cost (one session) and differs only in what
    the station did for the value. A first read that answered `61 13` and was
    read again cost two sessions and the gap between them: it is listed apart
    and never enters the table.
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
            timed.append((single_token(measure(result)), cv, time.monotonic() - start))
    observations["timing"] = timed
    # It does not judge the values, but a timing table with no single-session
    # value in it answers nothing about time against value.
    clean = [entry for entry in timed if entry[0].isdigit()]
    assert clean, "stage 4: no read simply answered with a VALUE, so no time was measured"
    print("\nsingle-read wall times, sorted by value (value, CV, seconds):")
    for token, cv, seconds in sorted(clean, key=lambda entry: int(entry[0])):
        print(f"  {token:>24}  CV{cv:<4} {seconds:6.2f}")
    print("\nNOT comparable with the table (an error, or a 61 13 and a second session):")
    for token, cv, seconds in timed:
        if not token.isdigit():
            print(f"  {token:>24}  CV{cv:<4} {seconds:6.2f}")
    print(
        "\nA byte-wise scan from 0 costs one verify per candidate value, so a read of "
        "~160 takes many seconds longer than a read of ~3; a bit-wise read takes about "
        "the same time for any value. Record which shape these numbers have."
    )


def test_5_confirmed_reads_say_how_often_two_reads_disagree(bench_config, observations):
    _require_stage_1(bench_config)
    cvs = tuple(sorted((8, *WATCHED_CVS)))
    places = first_read_places(cvs)
    sessions = wire_sessions(cvs, confirmed=True)
    _gate(
        f"STAGE 5 of 5 - CV{', CV'.join(map(str, cvs))} with --confirm-reads, "
        f"{REPEATS} times.\n"
        "Each CV is read twice per session (plus a spacer when needed): about twice "
        f"stage 3's time.\nOn the wire, every time: {sessions} - one list per session."
    )
    tokens: dict[int, list[str]] = {cv: [] for cv in cvs}
    #: every cv_read_unconfirmed: the invocation, the CV, the place of the CV's
    #: FIRST read in its session (the confirming read is never a first read),
    #: the REASON_* code, every byte measured, and every other outcome of the
    #: same invocation (did it also meet `61 13`? - Task 8 asks, to choose
    #: between default and on-evidence confirmation). `same_invocation` is None
    #: when the whole command failed: the envelope then names one CV only.
    unconfirmed: list[dict] = []
    whole_failures: list[dict] = []
    spec = ",".join(map(str, cvs))
    for repeat in range(REPEATS):
        result = _run(
            "cv", "read", spec, "--confirm-reads", "--mode", "service", "--format", "json"
        )
        reading = measure(result)
        if reading["rows"] is None:
            whole = reading["whole"]
            whole_failures.append(whole_failure(repeat, cvs, whole))
            first = first_cv_of_whole_failure(cvs, whole)
            if first is not None:
                tokens[first].append(whole["code"])
            if whole["code"] == "cv_read_unconfirmed":
                # No row carries it, so the error envelope is the only record
                # of the reason and the bytes - kept, under the same keys.
                named = whole["details"].get("cv")
                entry = {
                    "invocation": repeat,
                    "cv": named,
                    "place": places.get(named),
                    "reason": whole["details"].get("reason"),
                    "reads": whole["details"].get("reads"),
                    "same_invocation": None,
                }
                unconfirmed.append(entry)
                print(f"UNCONFIRMED (whole command) {entry}")
            continue
        rows = reading["rows"]
        assert [row["cv"] for row in rows] == list(cvs), (
            "cv read did not report the CVs in the order given; the places recorded "
            "below would be wrong"
        )
        same_invocation = [
            token_for(row, retried=reading["retried"] and index == 0)
            for index, row in enumerate(rows)
        ]
        for row, token in zip(rows, same_invocation, strict=True):
            tokens[row["cv"]].append(token)
            if row.get("status") == "ok":
                assert row["confirmed"] is True, row
            if row.get("error") == "cv_read_unconfirmed":
                entry = {
                    "invocation": repeat,
                    "cv": row["cv"],
                    "place": places[row["cv"]],
                    "reason": row["unconfirmed_reason"],
                    "reads": row["reads"],
                    "same_invocation": same_invocation,
                }
                unconfirmed.append(entry)
                print(f"UNCONFIRMED {entry}")
    observations["confirmed"] = tokens
    observations["confirmed_wire"] = sessions
    observations["unconfirmed"] = unconfirmed
    observations["confirmed_whole_failures"] = whole_failures
    observations["confirmed_values"] = _require_values(
        [token for seen in tokens.values() for token in seen], "stage 5"
    )
    for cv, seen in sorted(tokens.items()):
        print(f"CV{cv} ({places[cv]}): {Counter(seen)}")
    print(f"invocations in which NO CV produced a value: {whole_failures}")
    # N for Task 8: reads that returned a value. A confirmed `ok` row is two
    # such reads; stage 4 is excluded because it re-reads the same CVs to time
    # them, not to count wrong values.
    observations["N_value_reads"] = (
        observations.get("cv8_values", 0)
        + observations.get("watched_values", 0)
        + 2 * observations["confirmed_values"]
    )
    print(f"\nTHE RECORD\n{json.dumps(observations, indent=2, default=str)}")
    wrong = [value for token in tokens[8] if (value := value_of(token)) not in (None, EXPECTED_CV8)]
    assert not wrong, f"a CONFIRMED CV8 read {wrong}: two reads agreed on a wrong value"
