"""The catalog is ZIMO's, so it applies to a ZIMO - and only CV8 says which decoder that is.

Every command that names a CV from `zimo.toml`, or gates on CV250-253, is
pinned here in the three cases CV8 can leave it in:

* **ZIMO** - CV8 reads 145: the whole catalog, the serial gate, as before;
* **another make** - CV8 reads something else. The case that found the bug is
  a PIKO SmartDecoder XP5 (CV8 = 162, CV7 = 21), where `cv read 251` printed
  `serial_byte_1` for a CV that is no serial byte there (JMRI's
  xml/decoders/piko/cv251-256_v5.1.xml lists an energy-store control; PIKO's
  H0 manual leaves it out). Only the NMRA-standard entries apply;
* **unknown** - CV8 was not read or did not answer. That is NEITHER of the two
  above, and no test here lets it pass for either: it gets no ZIMO name, and
  the warnings say "unknown", never "not ZIMO".

The fakes are the ones each command's own test file already trusts, imported
rather than copied, so a change to what a command asks of the station shows
up in one place.
"""

from __future__ import annotations

import json
import re
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from railctl.backup import SOURCE_SWEEP, CvRecord, ReadStatus, plan_restore, read_backup
from railctl.backup.plan import (
    reason_zimo_only_disagree,
    reason_zimo_only_not_zimo,
    reason_zimo_only_unknown,
)
from railctl.catalog import (
    CATALOG_FAMILY,
    ZIMO_MANUFACTURER_ID,
    catalog_for,
    curated_cvs,
    family_for,
    is_zimo,
    load_catalog,
    profile_id,
    zimo_specific_cvs,
)
from railctl.cli._meta import _COMMAND_EXIT_MEANINGS, RESTORE_INCLUDE_SWEEP_OPT
from railctl.cli.commands.cv import (
    SILENCE_GUIDANCE,
    WARNING_VENDOR_NAMES_WITHHELD,
    _confirm_question,
)
from railctl.cli.commands.restore import (
    DEGRADED_NO_SERIAL_FOR_PROFILE,
    REASON_IDENTITY_UNVERIFIABLE,
    WARNING_IDENTITY_DEGRADED,
    IdentityCheck,
    _identity_json,
    attach_warnings,
    check_identity,
    refuse_unverifiable,
)
from railctl.cli.main import app
from railctl.cli.result import CommandResult
from railctl.errors import DecoderIdentityMismatchError, DecoderNotRespondingError
from railctl.exit_codes import DOMAIN_FAILURE_EXIT_CODE
from tests.cli import test_backup as backup_tests
from tests.cli import test_cv as cv_tests
from tests.cli import test_diff as diff_tests
from tests.cli import test_restore as restore_tests

runner = CliRunner()

CATALOG = load_catalog()

#: The decoder that found the bug, as it read on the bench.
PIKO = 162
PIKO_VERSION = 21

#: The NMRA S-9.2.2 CVs the shipped catalog curates, written out here rather
#: than derived from it - the point is to catch an entry flipped either way.
NMRA_CVS = frozenset(
    {1, 2, 3, 4, 5, 6, 7, 8, 9, 17, 18, 19, 21, 22, 27, 28, 29, 31, 32, 105, 106}
    | set(range(33, 47))
    | set(range(67, 95))
)


@pytest.fixture(autouse=True)
def _isolated_environment(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for key in ("RAILCTL_TARGET", "RAILCTL_ADDRESS", "RAILCTL_VERBOSE", "RAILCTL_FORMAT"):
        monkeypatch.setenv(key, "")
        monkeypatch.delenv(key)


def _silent(cv: int) -> DecoderNotRespondingError:
    return DecoderNotRespondingError(f"CV{cv}: no answer", cv=cv)


def _warnings(result, name: str) -> list[dict[str, object]]:
    return [w for w in json.loads(result.stdout)["warnings"] if w["name"] == name]


# -- the catalog ----------------------------------------------------------------


def test_exactly_the_nmra_standard_entries_are_marked_nmra():
    assert {num for num, entry in CATALOG.items() if entry.nmra} == NMRA_CVS


#: A maker's name, a ZIMO model family (MS, MX, MN, MS450 ...), ZIMO's CV8
#: value, or ZIMO's HLU - wording that belongs to one make and so may not sit
#: in an entry every make is shown. Only the makers' names are matched in any
#: case: a model family and HLU are written in capitals, and "ms" in lower
#: case is a unit of time that a standard's description may well use.
ONE_MAKES_WORDING = re.compile(r"(?i:zimo|piko|esu\b|lenz)|\bM[SXN]\d*\b|\b145\b|\bHLU\b")

#: The only bounds S-9.2.2 itself sets among the curated NMRA CVs: the short
#: address (1-127) and the long address's high byte (192-231). Written out,
#: not derived - a ZIMO bound added to an NMRA entry would refuse a legal
#: write on another make.
NMRA_BOUNDS = {1: (1, 127), 17: (192, 231)}


def test_no_nmra_entry_is_described_in_one_makes_words():
    # `nmra = true` hands the whole entry to every make. CV8 said "145 = ZIMO"
    # and CV28 "POM readback needs value 3" (ZIMO's recommendation) to a PIKO.
    offenders = {
        num: entry.desc
        for num, entry in CATALOG.items()
        if entry.nmra and ONE_MAKES_WORDING.search(f"{entry.slug} {entry.desc}")
    }
    assert offenders == {}


def test_the_wording_guard_would_catch_what_the_audit_removed():
    # The guard is only worth its regex if the removed wording trips it.
    for old in (
        "145 = ZIMO. Writing 8 factory-resets. Never restored",
        "MS family: number of Motorola subsequent addresses",
        "MX62 HLU direction bits",
        "ZIMO extended function-mapping selector",
    ):
        assert ONE_MAKES_WORDING.search(old), old
    # A slug is lower case, and a maker's name is caught there too.
    assert ONE_MAKES_WORDING.search("zimo_fn_map_mode")


@pytest.mark.parametrize(
    "plain",
    ["Packet time-out, in units of 8 ms", "kick pulse length in ms", "mx", "mn"],
)
def test_the_wording_guard_leaves_a_unit_of_time_alone(plain):
    # Matched in any case, the model-family branch took "ms" for ZIMO's MS.
    assert not ONE_MAKES_WORDING.search(plain)


#: Every description an `nmra = true` entry shows to every make, written out
#: and not derived: the wording guard above only catches a claim that NAMES a
#: maker, and "0 = default" (ZIMO's CV9) names nobody. An edit to any of these
#: is an edit to what a decoder of another make is told, and has to be made
#: here as well.
NMRA_DESCRIPTIONS = {
    1: "Short DCC address, used when CV29 bit 5 = 0",
    2: "Starting voltage / lowest motor step",
    3: "Acceleration rate; higher = slower pickup",
    4: "Deceleration rate; higher = longer coast",
    5: "Maximum voltage at top speed step",
    6: "Mid-point voltage of the 3-point curve",
    7: (
        "Manufacturer's version number; what it encodes is the manufacturer's choice. "
        "Read-only, never restored"
    ),
    8: (
        "NMRA manufacturer ID, read-only. Per RCN-225 a write of 8 may reset the decoder "
        "to its factory values. Never restored"
    ),
    9: "Total PWM period of the motor drive",
    17: "Long address, high byte",
    18: "Long address, low byte",
    19: "Consist address; bit 7 = reversed in consist",
    21: "Which of F1..F8 follow the consist address",
    22: "Which of F0 forward, F0 reverse and F9..F12 follow the consist address",
    27: "Braking on DC / asymmetric DCC (ABC)",
    28: (
        "RailCom configuration: bit 0 = channel 1 (address broadcast), "
        "bit 1 = channel 2 (data, which a POM read is answered in)"
    ),
    29: "bit0 dir, bit1 28/128, bit2 analog, bit3 RailCom, bit4 speed table, bit5 long address",
    31: "Indexed page selector, high. Never written",
    32: "Indexed page selector, low. Never written",
    33: "Output mapping for F0 forward",
    34: "Output mapping for F0 reverse",
    **{cv: f"Output mapping for F{cv - 34}" for cv in range(35, 47)},
    **dict.fromkeys(range(67, 95), "28-point table"),
    105: "Free user identification byte 1",
    106: "Free user identification byte 2",
}


def test_every_nmra_description_is_the_one_written_out_here():
    assert {num: entry.desc for num, entry in CATALOG.items() if entry.nmra} == NMRA_DESCRIPTIONS


def test_cv65_is_zimos_sub_version_and_no_other_makes_kick_start():
    # S-9.2.2 calls CV65 "Kick Start"; on the reference ZIMO it read 15, the
    # sub-version of firmware 5.15 (docs/probe-results.md), and is read-only.
    entry = CATALOG[65]
    assert (entry.slug, entry.nmra, entry.restorable) == ("decoder_subversion", False, False)
    assert 65 in zimo_specific_cvs(CATALOG)
    assert 65 not in catalog_for(CATALOG, PIKO)


def test_the_only_bounds_on_nmra_entries_are_the_standards_own():
    bounded = {
        num: (entry.min, entry.max)
        for num, entry in CATALOG.items()
        if entry.nmra and (entry.min, entry.max) != (0, 255)
    }
    assert bounded == NMRA_BOUNDS


@pytest.mark.parametrize("cv", [1, 17, 18, 29, 31, 32])
def test_the_confirmation_for_an_nmra_cv_names_no_make(cv):
    # The question is asked before CV8 is read, of whatever decoder is there;
    # CV31/CV32 are S-9.2.2's index selectors, not ZIMO's.
    assert not ONE_MAKES_WORDING.search(_confirm_question(cv, 0))


def test_the_confirmation_for_cv144_says_whose_meaning_it_states():
    # Asked before CV8 is read: ZIMO's lock is ZIMO's, not this decoder's.
    question = _confirm_question(144, 0)
    assert "on a ZIMO the MX programming lock" in question
    assert "on another make whatever that maker assigns it" in question


def test_the_silence_guidance_expects_no_one_makes_answer_from_cv8():
    # A PIKO answers 162: "a ZIMO decoder answers 145" told its owner to
    # expect a value the decoder on the track will never give.
    assert "every decoder answers it with its manufacturer ID" in SILENCE_GUIDANCE
    assert "(145 on a ZIMO)" in SILENCE_GUIDANCE


def test_restores_include_sweep_help_promises_nothing_the_refusal_forbids():
    # `refuse_unverifiable` stops a decoder that is not a ZIMO before any plan
    # exists, so the flag cannot write "ZIMO-specific rows" onto one.
    text = RESTORE_INCLUDE_SWEEP_OPT.help
    assert "ZIMO-specific" not in text and "CV250" not in text
    assert "not a ZIMO is refused" in text


def test_the_serial_and_type_cvs_are_zimo_specific():
    assert {250, 251, 252, 253} <= zimo_specific_cvs(CATALOG)


def test_is_zimo_keeps_unknown_apart_from_both_answers():
    assert is_zimo(ZIMO_MANUFACTURER_ID) is True
    assert is_zimo(PIKO) is False
    assert is_zimo(None) is None


def test_profile_id_names_the_profile_and_keeps_unknown_apart():
    # The public form of `is_zimo`: a name per profile, and null for unknown.
    assert profile_id(ZIMO_MANUFACTURER_ID) == "zimo-ms-mx"
    assert profile_id(PIKO) == "nmra"
    assert profile_id(None) is None


def test_the_zimo_profile_is_the_catalog_files_own_family():
    # A ZIMO backup's `catalog.family` must stay the string it always was.
    assert profile_id(ZIMO_MANUFACTURER_ID) == CATALOG_FAMILY


def test_family_for_spells_unknown_out_and_never_calls_it_nmra():
    assert family_for(ZIMO_MANUFACTURER_ID) == "zimo-ms-mx"
    assert family_for(PIKO) == "nmra"
    assert family_for(None) == "unknown"


def test_a_zimo_gets_the_whole_catalog():
    assert catalog_for(CATALOG, ZIMO_MANUFACTURER_ID) == CATALOG


@pytest.mark.parametrize("manufacturer", [PIKO, None], ids=["other", "unknown"])
def test_another_make_and_an_unknown_one_get_the_nmra_entries_only(manufacturer):
    view = catalog_for(CATALOG, manufacturer)
    assert set(view) == NMRA_CVS
    assert 251 not in view


# -- cv read --------------------------------------------------------------------


def _cv_read(monkeypatch, *cvs: str, **fake_kwargs):
    fake = cv_tests._install(monkeypatch, cv_tests.FakeCvStation(**fake_kwargs))
    result = runner.invoke(app, ["cv", "read", *cvs, "--format", "json"])
    return fake, result


def test_cv_read_names_a_zimo_cv_by_its_zimo_name_on_a_zimo(monkeypatch):
    fake, result = _cv_read(monkeypatch, "251", read_values={8: 145, 251: 251})
    assert result.exit_code == 0, result.stderr
    body = json.loads(result.stdout)["result"]
    assert body["cvs"] == [
        {"cv": 251, "name": "serial_byte_1", "status": "ok", "value": 251, "confirmed": None}
    ]
    assert (body["manufacturer_id"], body["profile"]) == (145, "zimo-ms-mx")
    assert _warnings(result, WARNING_VENDOR_NAMES_WITHHELD) == []
    # CV8 was asked for once, after the batch, because CV251's name hangs on it.
    assert [call["cv"] for call in fake.singleton_calls] == [8]


def test_cv_read_shows_a_zimo_cv_unnamed_on_another_make(monkeypatch):
    _fake, result = _cv_read(monkeypatch, "251", read_values={8: PIKO, 251: 132})
    assert result.exit_code == 0, result.stderr
    body = json.loads(result.stdout)["result"]
    assert body["cvs"] == [{"cv": 251, "name": "", "status": "ok", "value": 132, "confirmed": None}]
    assert (body["manufacturer_id"], body["profile"]) == (PIKO, "nmra")
    (warning,) = _warnings(result, WARNING_VENDOR_NAMES_WITHHELD)
    assert warning["details"] == {"cvs": [251], "manufacturer_id": PIKO, "profile": "nmra"}
    assert f"CV8 reads {PIKO}" in warning["message"]


def test_cv_read_human_text_carries_no_zimo_name_for_another_make(monkeypatch):
    cv_tests._install(monkeypatch, cv_tests.FakeCvStation(read_values={8: PIKO, 251: 132}))
    result = runner.invoke(app, ["cv", "read", "251"])
    assert result.exit_code == 0, result.stderr
    assert "CV251 = 132" in result.stdout
    assert "serial_byte_1" not in result.stdout


def test_cv_read_treats_a_silent_cv8_as_unknown_not_as_another_make(monkeypatch):
    _fake, result = _cv_read(
        monkeypatch, "251", read_values={251: 132}, read_errors={8: _silent(8)}
    )
    # The CV asked for answered; CV8's silence is not this command's failure.
    assert result.exit_code == 0, result.stderr
    body = json.loads(result.stdout)["result"]
    assert body["cvs"][0]["name"] == ""
    assert (body["manufacturer_id"], body["profile"]) == (None, None)
    (warning,) = _warnings(result, WARNING_VENDOR_NAMES_WITHHELD)
    assert warning["details"]["profile"] is None
    assert "unknown" in warning["message"]
    assert "not ZIMO" not in warning["message"]


def test_cv_read_of_nmra_cvs_alone_costs_no_cv8_read(monkeypatch):
    fake, result = _cv_read(monkeypatch, "3", read_values={3: 20})
    assert result.exit_code == 0, result.stderr
    body = json.loads(result.stdout)["result"]
    assert body["cvs"][0]["name"] == "accel_rate"
    # Never read, so unknown - and nothing was withheld, so nothing to say.
    assert (body["manufacturer_id"], body["profile"]) == (None, None)
    assert fake.singleton_calls == []
    assert _warnings(result, WARNING_VENDOR_NAMES_WITHHELD) == []


def test_cv_read_uses_a_requested_cv8_instead_of_reading_it_again(monkeypatch):
    fake, result = _cv_read(monkeypatch, "8", "251", read_values={8: PIKO, 251: 132})
    assert result.exit_code == 0, result.stderr
    rows = json.loads(result.stdout)["result"]["cvs"]
    assert [(row["cv"], row["name"]) for row in rows] == [(8, "manufacturer_id"), (251, "")]
    assert fake.singleton_calls == []


# -- cv write -------------------------------------------------------------------

#: CV56 is ZIMO's `reg_pi`, 0..99 on a ZIMO; 150 is outside that and a byte.
ZIMO_ONLY_CV = 56
OUTSIDE_ZIMO_BOUND = 150
INSIDE_ZIMO_BOUND = 50


def _cv_write(monkeypatch, *argv: str, **fake_kwargs):
    fake = cv_tests._install(monkeypatch, cv_tests.FakeCvStation(**fake_kwargs))
    result = runner.invoke(app, ["cv", "write", *argv, "--format", "json"])
    return fake, result


def _written(fake) -> list[tuple[int, int]]:
    return [(call["cv"], call["value"]) for call in fake.write_calls]


def test_cv_write_holds_another_make_to_no_zimo_bound_and_no_zimo_name(monkeypatch):
    fake, result = _cv_write(
        monkeypatch, str(ZIMO_ONLY_CV), str(OUTSIDE_ZIMO_BOUND), read_values={8: PIKO}
    )
    assert result.exit_code == 0, result.stderr
    assert _written(fake) == [(ZIMO_ONLY_CV, OUTSIDE_ZIMO_BOUND)]
    assert [call["cv"] for call in fake.singleton_calls] == [8]
    assert json.loads(result.stdout)["result"]["name"] == ""
    (warning,) = _warnings(result, WARNING_VENDOR_NAMES_WITHHELD)
    assert warning["details"] == {
        "cvs": [ZIMO_ONLY_CV],
        "manufacturer_id": PIKO,
        "profile": "nmra",
    }
    assert f"CV8 reads {PIKO}" in warning["message"]


def test_cv_write_holds_a_zimo_to_zimos_bound(monkeypatch):
    fake, result = _cv_write(
        monkeypatch,
        str(ZIMO_ONLY_CV),
        str(OUTSIDE_ZIMO_BOUND),
        read_values={8: ZIMO_MANUFACTURER_ID},
    )
    assert result.exit_code != 0
    envelope = cv_tests._stderr_envelope(result)
    assert envelope["code"] == "cv_out_of_range"
    assert (envelope["details"]["profile"], envelope["details"]["max"]) == ("zimo-ms-mx", 99)
    assert "on a ZIMO" in envelope["message"]
    assert _written(fake) == []


def test_cv_write_names_a_zimo_cv_on_a_zimo(monkeypatch):
    fake, result = _cv_write(
        monkeypatch,
        str(ZIMO_ONLY_CV),
        str(INSIDE_ZIMO_BOUND),
        read_values={8: ZIMO_MANUFACTURER_ID},
    )
    assert result.exit_code == 0, result.stderr
    assert json.loads(result.stdout)["result"]["name"] == "reg_pi"
    assert _warnings(result, WARNING_VENDOR_NAMES_WITHHELD) == []
    assert _written(fake) == [(ZIMO_ONLY_CV, INSIDE_ZIMO_BOUND)]


def test_cv_write_with_a_silent_cv8_keeps_zimos_bound_and_calls_the_maker_unknown(monkeypatch):
    fake, result = _cv_write(
        monkeypatch,
        str(ZIMO_ONLY_CV),
        str(OUTSIDE_ZIMO_BOUND),
        read_errors={8: _silent(8)},
    )
    assert result.exit_code != 0
    envelope = cv_tests._stderr_envelope(result)
    assert envelope["code"] == "cv_out_of_range"
    assert envelope["details"]["profile"] is None
    assert "unknown" in envelope["message"]
    assert "not ZIMO" not in envelope["message"]
    assert _written(fake) == []


def test_cv_write_with_a_silent_cv8_writes_inside_zimos_bound_but_unnamed(monkeypatch):
    fake, result = _cv_write(
        monkeypatch,
        str(ZIMO_ONLY_CV),
        str(INSIDE_ZIMO_BOUND),
        read_errors={8: _silent(8)},
    )
    assert result.exit_code == 0, result.stderr
    assert _written(fake) == [(ZIMO_ONLY_CV, INSIDE_ZIMO_BOUND)]
    assert json.loads(result.stdout)["result"]["name"] == ""
    (warning,) = _warnings(result, WARNING_VENDOR_NAMES_WITHHELD)
    assert warning["details"]["profile"] is None
    assert "unknown" in warning["message"]


def test_cv_write_on_the_main_track_says_the_bound_is_zimos_and_the_maker_unknown(monkeypatch):
    fake, result = _cv_write(
        monkeypatch,
        str(ZIMO_ONLY_CV),
        str(OUTSIDE_ZIMO_BOUND),
        "--track",
        "main",
        "--address",
        "3",
    )
    assert result.exit_code != 0
    envelope = cv_tests._stderr_envelope(result)
    assert envelope["code"] == "cv_out_of_range"
    assert envelope["details"]["profile"] is None
    assert "main track" in envelope["message"] and "programming track" in envelope["hint"]
    # Refused before the station was used at all.
    assert (fake.singleton_calls, fake.write_calls, fake.status_calls) == ([], [], 0)


def test_cv_write_of_an_nmra_cv_costs_no_cv8_read(monkeypatch):
    fake, result = _cv_write(monkeypatch, "3", "20")
    assert result.exit_code == 0, result.stderr
    assert fake.singleton_calls == []
    assert json.loads(result.stdout)["result"]["name"] == "accel_rate"


# -- backup ---------------------------------------------------------------------


def _backup(monkeypatch, tmp_path, *extra: str, **fake_kwargs):
    fake = backup_tests._install(monkeypatch, backup_tests.FakeBackupStation(**fake_kwargs))
    out = tmp_path / "loco.json"
    result = runner.invoke(
        app, ["backup", "--address", "3", "--out", str(out), "--format", "json", *extra]
    )
    return fake, result, out


#: The backup warning (and ndjson event) for a decoder not known to be a ZIMO.
VENDOR_WITHHELD = "backup.vendor_catalog_withheld"


def _asked(fake) -> list[int]:
    return [call["cv"] for call in fake.singleton_calls] + [
        spec.cv for call in fake.batch_calls for spec in call["specs"]
    ]


def test_a_zimo_backup_keeps_the_whole_catalog_and_the_serial(monkeypatch, tmp_path):
    _fake, result, out = _backup(monkeypatch, tmp_path)
    assert result.exit_code == 0, result.stderr
    document = json.loads(out.read_text(encoding="utf-8"))
    assert {"decoder_type", "serial_bytes"} <= set(document["decoder"])
    names = {row["cv"]: row["name"] for row in document["cvs"]}
    assert names[251] == "serial_byte_1"
    assert document["catalog"] == {"family": "zimo-ms-mx", "schema": 1}
    assert _warnings(result, "backup.vendor_catalog_withheld") == []


def test_another_makes_backup_reads_and_names_only_the_nmra_cvs(monkeypatch, tmp_path):
    fake, result, out = _backup(monkeypatch, tmp_path, read_values={8: PIKO, 7: PIKO_VERSION})
    assert result.exit_code == 0, result.stderr
    assert sorted(_asked(fake)) == curated_cvs(catalog_for(CATALOG, PIKO), 0)
    document = json.loads(out.read_text(encoding="utf-8"))
    # No type and no serial: CV250-253 are this decoder's settings.
    assert document["decoder"] == {"manufacturer_id": PIKO, "decoder_version": PIKO_VERSION}
    assert all(CATALOG[row["cv"]].nmra for row in document["cvs"])
    assert all(row["name"] == CATALOG[row["cv"]].slug for row in document["cvs"])
    # The file says which profile named its rows - not ZIMO's, for a PIKO.
    assert document["catalog"] == {"family": "nmra", "schema": 1}
    (warning,) = _warnings(result, "backup.vendor_catalog_withheld")
    assert (warning["details"]["manufacturer_id"], warning["details"]["profile"]) == (PIKO, "nmra")
    assert 251 in warning["details"]["cvs"]


def test_an_unknown_makes_backup_reads_zimos_cvs_but_names_none(monkeypatch, tmp_path):
    fake, result, out = _backup(monkeypatch, tmp_path, read_errors={8: _silent(8)})
    # CV8 is a hole, so the file is incomplete - and still delivered.
    assert result.exit_code != 0
    assert out.exists()
    # Unknown is not "not ZIMO": the ZIMO CVs are still read ...
    assert 251 in _asked(fake) and 56 in _asked(fake)
    document = json.loads(out.read_text(encoding="utf-8"))
    rows = {row["cv"]: row for row in document["cvs"]}
    # ... but none carries a ZIMO name: unnamed, and marked as nothing documents it.
    assert (rows[251]["name"], rows[251]["source"]) == ("cv0251", SOURCE_SWEEP)
    assert (rows[56]["name"], rows[56]["source"]) == ("cv0056", SOURCE_SWEEP)
    assert rows[3]["name"] == "accel_rate"
    assert rows[8]["status"] == "no_response"
    assert not {"manufacturer_id", "decoder_type", "serial_bytes"} & set(document["decoder"])
    # Never identified is its own answer in the file too - not "nmra".
    assert document["catalog"] == {"family": "unknown", "schema": 1}
    (warning,) = _warnings(result, "backup.vendor_catalog_withheld")
    assert warning["details"]["profile"] is None
    assert "unknown" in warning["message"]


def test_another_makes_sweep_leaves_zimos_cvs_unnamed(monkeypatch, tmp_path):
    backup_tests._fake_clock(monkeypatch)
    _fake, result, out = _backup(monkeypatch, tmp_path, "--all", "--yes", read_values={8: PIKO})
    assert result.exit_code == 0, result.stderr
    rows = {row["cv"]: row for row in json.loads(out.read_text(encoding="utf-8"))["cvs"]}
    assert (rows[251]["name"], rows[251]["source"]) == ("cv0251", SOURCE_SWEEP)
    assert rows[29]["name"] == "config_flags"
    # The warning names exactly the ZIMO CVs the sweep read unnamed - those
    # inside its bound - and says they were read, not skipped.
    bound = json.loads(out.read_text(encoding="utf-8"))["sweep_range"][1]
    (warning,) = _warnings(result, VENDOR_WITHHELD)
    assert warning["details"] == {
        "manufacturer_id": PIKO,
        "profile": "nmra",
        "cvs": sorted(cv for cv in zimo_specific_cvs(CATALOG) if cv <= bound),
    }
    assert "recorded unnamed (source sweep)" in warning["message"]
    assert "were not read" not in warning["message"]


def test_an_unknown_makes_sweep_says_unknown_and_lists_what_it_read_unnamed(monkeypatch, tmp_path):
    backup_tests._fake_clock(monkeypatch)
    _fake, result, out = _backup(
        monkeypatch, tmp_path, "--all", "--yes", read_errors={8: _silent(8)}
    )
    # CV8 is a hole, so the file is incomplete - and still delivered.
    assert result.exit_code != 0
    bound = json.loads(out.read_text(encoding="utf-8"))["sweep_range"][1]
    (warning,) = _warnings(result, VENDOR_WITHHELD)
    assert warning["details"] == {
        "manufacturer_id": None,
        "profile": None,
        "cvs": sorted(cv for cv in zimo_specific_cvs(CATALOG) if cv <= bound),
    }
    assert "unknown" in warning["message"]
    assert "not ZIMO's" not in warning["message"]


def test_another_makes_sweep_file_is_stamped_nmra_too(monkeypatch, tmp_path):
    backup_tests._fake_clock(monkeypatch)
    _fake, result, out = _backup(monkeypatch, tmp_path, "--all", "--yes", read_values={8: PIKO})
    assert result.exit_code == 0, result.stderr
    assert json.loads(out.read_text(encoding="utf-8"))["catalog"]["family"] == "nmra"


def _ndjson_withheld(monkeypatch, tmp_path, **fake_kwargs) -> list[dict[str, object]]:
    backup_tests._install(monkeypatch, backup_tests.FakeBackupStation(**fake_kwargs))
    out = tmp_path / "stream.json"
    result = runner.invoke(
        app, ["backup", "--address", "3", "--out", str(out), "--format", "ndjson"]
    )
    lines = backup_tests._ndjson_lines(result.stdout)
    return [line for line in lines if line["type"] == "event" and line["name"] == VENDOR_WITHHELD]


def test_an_ndjson_backup_of_another_make_streams_the_withheld_event(monkeypatch, tmp_path):
    (event,) = _ndjson_withheld(monkeypatch, tmp_path, read_values={8: PIKO, 7: PIKO_VERSION})
    assert (event["details"]["manufacturer_id"], event["details"]["profile"]) == (PIKO, "nmra")
    assert 251 in event["details"]["cvs"]


def test_an_ndjson_backup_of_an_unknown_make_streams_the_withheld_event(monkeypatch, tmp_path):
    (event,) = _ndjson_withheld(monkeypatch, tmp_path, read_errors={8: _silent(8)})
    assert (event["details"]["manufacturer_id"], event["details"]["profile"]) == (None, None)
    assert 251 in event["details"]["cvs"]


def test_an_ndjson_backup_of_a_zimo_streams_no_withheld_event(monkeypatch, tmp_path):
    assert _ndjson_withheld(monkeypatch, tmp_path) == []


# -- restore --------------------------------------------------------------------


def _piko_restore_file(tmp_path, **overrides):
    """A PIKO file. `decoder_type`/`serial_bytes` and the ZIMO-named rows are
    what a railctl older than this change wrote for one: CV250-253 read as
    "identity" and CV251 named `serial_byte_1`."""
    fields = {
        "decoder": {"manufacturer_id": PIKO, "decoder_version": PIKO_VERSION},
        "cvs": (
            *restore_tests.default_records(),
            restore_tests.record(56, 150, name="reg_pi"),
        ),
    }
    fields.update(overrides)
    return restore_tests.backup_file(tmp_path, **fields)


def _old_piko_file(tmp_path):
    return _piko_restore_file(
        tmp_path,
        decoder={
            "manufacturer_id": PIKO,
            "decoder_version": PIKO_VERSION,
            "decoder_type": 0,
            "serial_bytes": [132, 50, 7],
        },
        cvs=(
            *restore_tests.default_records(),
            restore_tests.record(56, 150, name="reg_pi"),
            restore_tests.record(251, 132, name="serial_byte_1"),
        ),
    )


def _piko_station(**values: int):
    # A setting was changed since the backup: CV251 reads 140, not 132.
    return restore_tests.FakeRestoreStation(
        values={8: PIKO, 250: 0, 251: 140, 252: 50, 253: 7, **values}
    )


#: What a restore onto a decoder the gate knows by make alone is refused with.
UNVERIFIABLE = {
    "reason": "identity_unverifiable",
    "manufacturer_id": PIKO,
    "profile": "nmra",
}


def _refusal(result) -> dict[str, object]:
    """The one refusal a restore onto another make ends in: the existing
    identity error at the existing exit code, published in the manifest."""
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE, result.stderr
    report = restore_tests.envelope(result)
    assert report["code"] == "decoder_identity_mismatch"
    assert restore_tests.publishes(report["code"])
    assert report["exit_code"] == DOMAIN_FAILURE_EXIT_CODE
    return report


def test_a_restore_onto_another_make_is_refused_and_says_why(monkeypatch, tmp_path):
    # Owner decision 2026-12-04: CV8 tells a make apart, not a locomotive, so
    # until the gate can check the address a restore onto a PIKO is refused.
    fake = restore_tests.install(monkeypatch, _piko_station())
    report = _refusal(restore_tests.invoke(_piko_restore_file(tmp_path), "--yes"))
    assert report["details"] == UNVERIFIABLE
    assert REASON_IDENTITY_UNVERIFIABLE == "identity_unverifiable"
    # `railctl schema` is where a caller learns the reason exists.
    assert (
        REASON_IDENTITY_UNVERIFIABLE in _COMMAND_EXIT_MEANINGS["restore"][DOMAIN_FAILURE_EXIT_CODE]
    )
    # Refused on CV8 alone: nothing else was read, and nothing was written.
    assert fake.reads == [8]
    assert fake.writes == []
    assert fake.batches == []
    # It says why, that nothing overrides it, and what still works.
    assert f"CV8 = {PIKO}" in report["message"] and "not a ZIMO" in report["message"]
    assert "no flag overrides" in report["message"]
    assert "`railctl backup` and `railctl diff` still work" in report["message"]
    assert "railctl diff" in report["hint"]


@pytest.mark.parametrize(
    "flags",
    [
        ("--dry-run",),
        ("--yes", "--include-sweep"),
        ("--yes", "--with-address"),
        ("--yes", "--merge-cv29"),
        ("--yes", "--allow-incomplete"),
        # The live "serial" of the PIKO fake, which is what a ZIMO's refusal
        # would have asked to be typed back.
        ("--yes", "--confirm", "140.50.7"),
    ],
    ids=["dry-run", "include-sweep", "with-address", "merge-cv29", "allow-incomplete", "confirm"],
)
def test_no_flag_gets_a_restore_onto_another_make_past_the_refusal(monkeypatch, tmp_path, flags):
    fake = restore_tests.install(monkeypatch, _piko_station())
    report = _refusal(restore_tests.invoke(_piko_restore_file(tmp_path), *flags))
    assert report["details"] == UNVERIFIABLE
    assert report["suggestions"] == []
    assert fake.writes == []


def test_an_old_file_of_another_make_is_refused_as_unverifiable_not_on_its_settings(
    monkeypatch, tmp_path
):
    # The file's "serial" 132.50.7 is CV251-253 as they WERE; the decoder reads
    # 140.50.7 now. The refusal must not be the ZIMO serial gate run over a
    # PIKO's settings - no `serial_mismatch`, no token to type back, and
    # CV250-253 not even read.
    fake = restore_tests.install(monkeypatch, _piko_station())
    report = _refusal(restore_tests.invoke(_old_piko_file(tmp_path), "--yes"))
    assert report["details"] == UNVERIFIABLE
    assert not {250, 251, 252, 253} & set(fake.reads)
    assert fake.writes == []


def test_a_different_make_than_the_files_is_still_a_measured_mismatch(monkeypatch, tmp_path):
    # CV8 against the file comes first: "this is not the decoder" was
    # measured, and must not be reported as "cannot be verified".
    restore_tests.install(monkeypatch, _piko_station())
    report = _refusal(restore_tests.invoke(restore_tests.backup_file(tmp_path), "--yes"))
    assert report["details"]["reason"] == "identity_mismatch"
    assert (report["details"]["file"], report["details"]["live"]) == (ZIMO_MANUFACTURER_ID, PIKO)


def test_the_ndjson_refusal_of_another_make_is_a_lone_summary(monkeypatch, tmp_path):
    restore_tests.install(monkeypatch, _piko_station())
    result = restore_tests.invoke(_piko_restore_file(tmp_path), "--yes", fmt="ndjson")
    assert result.exit_code == DOMAIN_FAILURE_EXIT_CODE, result.stderr
    lines = restore_tests.ndjson_lines(result.stdout)
    assert [line["type"] for line in lines] == ["summary"]
    assert (lines[0]["planned"], lines[0]["exit_code"]) == (0, DOMAIN_FAILURE_EXIT_CODE)
    assert restore_tests.envelope(result)["details"] == UNVERIFIABLE


def test_a_zimo_restore_is_not_refused_and_reports_its_profile(monkeypatch, tmp_path):
    fake = restore_tests.install(monkeypatch, restore_tests.FakeRestoreStation())
    result = restore_tests.invoke(restore_tests.backup_file(tmp_path), "--yes")
    assert result.exit_code == 0, result.stderr
    identity = restore_tests.payload(result)["identity"]
    assert (identity["manufacturer_id"], identity["profile"]) == (145, "zimo-ms-mx")
    # The type half of the gate ran, as before.
    assert 250 in fake.reads


def test_refuse_unverifiable_lets_a_zimo_through_whatever_its_serial_state():
    for serial in (None, (251, 105, 75)):
        refuse_unverifiable(
            IdentityCheck(manufacturer_id=ZIMO_MANUFACTURER_ID, decoder_type=6, serial=serial)
        )


def test_the_gate_itself_still_stops_at_cv8_for_another_make(tmp_path):
    # `check_identity` measures; `refuse_unverifiable` decides. Keeping them
    # apart is what lets the address check replace the refusal later.
    fake = _piko_station()
    identity = check_identity(fake, read_backup(_old_piko_file(tmp_path)), confirm_token=None)
    assert (identity.manufacturer_id, identity.zimo, identity.degraded) == (PIKO, False, True)
    assert identity.decoder_type is None
    assert fake.reads == [8]
    with pytest.raises(DecoderIdentityMismatchError) as caught:
        refuse_unverifiable(identity)
    assert caught.value.details == UNVERIFIABLE


def test_the_vocabulary_of_a_serial_less_profile_is_neutral():
    # No run reaches these while the refusal stands, so they are pinned at the
    # function: the reason and the key are fixed before the first tag, and the
    # address check must find them already neutral.
    identity = IdentityCheck(manufacturer_id=PIKO, decoder_type=None, serial=None, zimo=False)
    assert _identity_json(identity) == {
        "manufacturer_id": PIKO,
        "decoder_type": None,
        "serial": None,
        "serial_checked": False,
        "serial_overridden": False,
        "profile": "nmra",
    }
    outcome = CommandResult(schema="x", command="restore")
    invocation = SimpleNamespace(allow_incomplete=False)
    state = SimpleNamespace(identity=identity, plan=SimpleNamespace(invocation=invocation))
    attach_warnings(outcome, state)
    (warning,) = outcome.warnings
    assert warning.name == WARNING_IDENTITY_DEGRADED
    assert warning.details == {"manufacturer_id": PIKO, "reason": "no_serial_for_profile"}
    assert DEGRADED_NO_SERIAL_FOR_PROFILE == "no_serial_for_profile"


def _piko_plan(*, include_sweep: bool):
    records = (
        *restore_tests.default_records(),
        restore_tests.record(56, 150, name="reg_pi"),
        restore_tests.record(251, 132, name="serial_byte_1"),
    )
    rows = plan_restore(
        records,
        {},
        catalog_for(CATALOG, PIKO),
        restore_tests.SERVICE_CAPS,
        with_address=False,
        merge_cv29=False,
        include_sweep=include_sweep,
        zimo_only=zimo_specific_cvs(CATALOG),
        zimo_only_reason=reason_zimo_only_not_zimo(PIKO),
    )
    return {row.num: row for row in rows}


def test_another_makes_plan_skips_zimo_only_rows_unnamed():
    # The plan a diff still builds, and the one a restore will build again
    # once it is allowed onto such a decoder.
    rows = _piko_plan(include_sweep=False)
    for cv in (56, 251):
        assert (rows[cv].action, rows[cv].reason) == ("skip", reason_zimo_only_not_zimo(PIKO))
        # The file's ZIMO name is not repeated for a decoder that is not one.
        assert rows[cv].name == ""


def test_include_sweep_plans_a_zimo_only_row_without_zimos_range():
    # CV56 = 150 is outside ZIMO's 0..99 for reg_pi. On a PIKO that bound is
    # not this CV's, so it must not refuse the plan.
    row = _piko_plan(include_sweep=True)[56]
    assert (row.action, row.new_value, row.name) == ("write", 150, "")


def test_a_zimo_restore_still_refuses_a_serial_mismatch(monkeypatch, tmp_path):
    path = restore_tests.backup_file(
        tmp_path,
        decoder={
            "manufacturer_id": ZIMO_MANUFACTURER_ID,
            "decoder_type": restore_tests.MS450_TYPE,
            "serial_bytes": [1, 2, 3],
        },
    )
    restore_tests.install(monkeypatch, restore_tests.FakeRestoreStation())
    result = restore_tests.invoke(path, "--yes")
    assert result.exit_code != 0
    assert restore_tests.envelope(result)["details"]["reason"] == "serial_mismatch"


# -- diff -----------------------------------------------------------------------


def _zimo_row(value: int) -> tuple[CvRecord, ...]:
    return (*diff_tests.default_records(), diff_tests.record(56, value, name="reg_pi"))


@pytest.mark.parametrize(
    ("decoder", "reason"),
    [
        ({"manufacturer_id": ZIMO_MANUFACTURER_ID, "decoder_type": 6}, None),
        ({"manufacturer_id": PIKO}, reason_zimo_only_not_zimo(PIKO)),
        ({}, reason_zimo_only_unknown("the file or the other file")),
    ],
    ids=["zimo", "other", "unknown"],
)
def test_diff_compares_a_zimo_cv_only_for_a_zimo(monkeypatch, tmp_path, decoder, reason):
    diff_tests.boom_open(monkeypatch)
    left = diff_tests.file_a(tmp_path, decoder=decoder, cvs=_zimo_row(40))
    right = diff_tests.file_b(tmp_path, decoder=decoder, cvs=_zimo_row(45))
    row = diff_tests.rows_by_cv(diff_tests.payload(diff_tests.invoke(str(left), str(right))))[56]
    if reason is None:
        assert (row["action"], row["name"]) == ("write", "reg_pi")
    else:
        assert (row["action"], row["reason"], row["name"]) == ("skip", reason, "")


def test_an_unknown_makes_diff_never_says_cv8_is_not_145(monkeypatch, tmp_path):
    # Neither file recorded CV8: nothing measured it, so the reason must not
    # read as a measurement that the decoder is not a ZIMO.
    diff_tests.boom_open(monkeypatch)
    left = diff_tests.file_a(tmp_path, decoder={}, cvs=_zimo_row(40))
    right = diff_tests.file_b(tmp_path, decoder={}, cvs=_zimo_row(45))
    row = diff_tests.rows_by_cv(diff_tests.payload(diff_tests.invoke(str(left), str(right))))[56]
    assert "not known" in row["reason"]
    assert "not ZIMO's" not in row["reason"]


def test_diff_of_two_makes_applies_neither_makes_names(monkeypatch, tmp_path):
    diff_tests.boom_open(monkeypatch)
    left = diff_tests.file_a(
        tmp_path, decoder={"manufacturer_id": ZIMO_MANUFACTURER_ID}, cvs=_zimo_row(40)
    )
    right = diff_tests.file_b(tmp_path, decoder={"manufacturer_id": PIKO}, cvs=_zimo_row(45))
    row = diff_tests.rows_by_cv(diff_tests.payload(diff_tests.invoke(str(left), str(right))))[56]
    expected = reason_zimo_only_disagree(ZIMO_MANUFACTURER_ID, PIKO, "the other file")
    assert (row["action"], row["reason"], row["name"]) == ("skip", expected, "")


def test_online_diff_of_another_makes_file_does_not_read_its_zimo_cvs(monkeypatch, tmp_path):
    fake = diff_tests.install(monkeypatch, diff_tests.FakeDiffStation(values={8: PIKO, 56: 45}))
    path = diff_tests.file_a(tmp_path, decoder={"manufacturer_id": PIKO}, cvs=_zimo_row(40))
    result = diff_tests.invoke(str(path))
    assert result.exit_code == 0, result.stderr
    assert 56 not in [cv for batch in fake.batches for cv in batch]
    row = diff_tests.rows_by_cv(diff_tests.payload(result))[56]
    assert row["reason"] == reason_zimo_only_not_zimo(PIKO)


def test_online_diff_of_a_zimo_file_against_a_zimo_compares_its_zimo_cvs(monkeypatch, tmp_path):
    fake = diff_tests.install(monkeypatch, diff_tests.FakeDiffStation(values={56: 45}))
    path = diff_tests.file_a(
        tmp_path, decoder={"manufacturer_id": ZIMO_MANUFACTURER_ID}, cvs=_zimo_row(40)
    )
    result = diff_tests.invoke(str(path))
    assert result.exit_code == 0, result.stderr
    assert 8 in fake.reads
    assert 56 in [cv for batch in fake.batches for cv in batch]
    row = diff_tests.rows_by_cv(diff_tests.payload(result))[56]
    assert (row["action"], row["name"]) == ("write", "reg_pi")


def test_online_diff_of_a_zimo_file_against_another_make_reads_no_zimo_cv(monkeypatch, tmp_path):
    # The file is a ZIMO's, the decoder on the track is a PIKO: its CV56 is
    # not ZIMO's reg_pi, and the file's say-so does not make it one.
    fake = diff_tests.install(monkeypatch, diff_tests.FakeDiffStation(values={8: PIKO, 56: 45}))
    path = diff_tests.file_a(
        tmp_path, decoder={"manufacturer_id": ZIMO_MANUFACTURER_ID}, cvs=_zimo_row(40)
    )
    result = diff_tests.invoke(str(path))
    assert result.exit_code == 0, result.stderr
    assert 56 not in [cv for batch in fake.batches for cv in batch]
    row = diff_tests.rows_by_cv(diff_tests.payload(result))[56]
    expected = reason_zimo_only_disagree(ZIMO_MANUFACTURER_ID, PIKO, "the decoder")
    assert (row["action"], row["reason"], row["name"]) == ("skip", expected, "")


def test_online_diff_with_a_silent_live_cv8_treats_the_decoder_as_unknown(monkeypatch, tmp_path):
    fake = diff_tests.install(
        monkeypatch,
        diff_tests.FakeDiffStation(values={56: 45}, read_errors={8: _silent(8)}),
    )
    path = diff_tests.file_a(
        tmp_path, decoder={"manufacturer_id": ZIMO_MANUFACTURER_ID}, cvs=_zimo_row(40)
    )
    result = diff_tests.invoke(str(path))
    # CV8's silence is not the diff's failure: the comparison completes.
    assert result.exit_code == 0, result.stderr
    assert 56 not in [cv for batch in fake.batches for cv in batch]
    row = diff_tests.rows_by_cv(diff_tests.payload(result))[56]
    assert (row["action"], row["reason"], row["name"]) == (
        "skip",
        reason_zimo_only_unknown("the decoder"),
        "",
    )


def test_a_zimo_only_hole_is_reported_as_withheld_not_unreadable(monkeypatch, tmp_path):
    # A withheld row's verdict comes before its status, as a never-restored
    # CV's does: a hole in a ZIMO-only row of a PIKO file is "not this
    # decoder's meaning", and calling it unreadable would imply a read could fix it.
    diff_tests.boom_open(monkeypatch)
    rows = (
        *diff_tests.default_records(),
        CvRecord(cv=56, name="reg_pi", status=ReadStatus.NO_RESPONSE),
    )
    left = diff_tests.file_a(tmp_path, decoder={"manufacturer_id": PIKO}, cvs=rows)
    right = diff_tests.file_b(tmp_path, decoder={"manufacturer_id": PIKO}, cvs=rows)
    body = diff_tests.payload(diff_tests.invoke(str(left), str(right)))
    assert diff_tests.rows_by_cv(body)[56]["reason"] == reason_zimo_only_not_zimo(PIKO)
