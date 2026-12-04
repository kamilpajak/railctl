# railctl — decoders of more than one manufacturer

Status: **approved 2026-12-04, with the amendment below.** PR2 ("truth and vocabulary") is implemented on `fix/truthful-catalog-vocabulary`; nothing after it is. Written 2026-12-04 against `fix/catalog-by-manufacturer` at `360da57` and `docs/service-read-confirmation` at `b06209b`; `main` is `573e788`, version 0.4.0.

## Amended 2026-12-04

Recorded after the owner read the proposal. Where this section and the text below disagree, this section holds; the places it overrides carry a pointer back here.

### Owner question 1 is answered: refusal

**A restore onto a decoder whose CV8 is not 145 is refused in code** until the address gate of PR6 exists. The default ("no", a written rule) is not taken.

- It lands in PR2, as `refuse_unverifiable` in `cli/commands/restore.py`, run right after the identity gate and before anything else is read, planned or printed.
- `error.code` is the existing `decoder_identity_mismatch`, `details.reason = "identity_unverifiable"` (the reason Decision B point 3 already names), with `manufacturer_id` and `profile`. Exit code 9, as for every other gate refusal. No new code of either kind.
- There is no override flag, and the dry run is refused as well: a plan for a restore that will be refused is a plan for nothing, and `diff` is the command that compares without intending to write.
- The message says why, and that `backup` and `diff` still work. A ZIMO restore is unchanged.
- `check_identity` still returns the CV8-only result for such a decoder; the refusal is a separate function. PR6 replaces that function with the address check and reopens nothing else.

What this changes below: Decision B point 1 (0.5.0 ships a refusal, not the branch's warning), point 4 (the rule is code), risk 2 (gone), and H0's expectations are unaffected because H0 is a backup. Until PR6, `identity.profile` in a restore result is always `"zimo-ms-mx"` and the warning reason `no_serial_for_profile` is emitted by no run; both are fixed now anyway, because they are contract the moment a version is tagged, and both are pinned by tests at function level.

### Owner question 2 is answered: PIKO documentation exists

Three documents were found on PIKO's own site. They are listed in `docs/vendor-references.md`.

| Document | Where |
| --- | --- |
| Short manual for this exact decoder, doc `52388-90-7001_2025` | https://www.piko-shop.de/is.php?id=49003 |
| Decoder firmware release notes; 1.21.0 is dated 2026-07-29 | https://www.piko-shop.de/en/seite/decoder-firmware-122.html |
| Detailed manual, PIKO SmartDecoder XP 5.1 Sound | https://www.piko-shop.de/is.php?id=31761 |

What they say that bears on this design:

- **CV7 holds the second digit of the firmware version**, so CV7 = 21 is firmware 1.21 - the newest release, not an unknown "version 21". The "Facts" row about JMRI stopping at version 20 still holds for JMRI; it no longer means nothing documents this firmware.
- **Factory values: CV3 = 200 and CV4 = 80.** The bench read 150 and 150, once each. That disagreement is **unconfirmed** in both directions - one read on a decoder with intermittent ACKs proves neither a changed setting nor a misread - and needs a re-read before anything is concluded from it. It is a natural extra measurement for H1.
- **CV251 is documented only for the G-scale decoders and is absent from the H0 CV table.** The code comments and tests that call a PIKO XP5's CV251 "the energy-store control" took that from JMRI's definition, not from PIKO; for this H0 decoder it is undocumented. The conclusion they support is unchanged - CV251 is not a ZIMO serial byte there - but the stated meaning is not established.
- **CV156** is the function key that switches the acceleration and braking delay off, **CV157** the shunting-gear key, **CV53** the soft-start ramp.
- **Firmware 1.21 added a decoder lock through CV15/CV16.** That is the documented reason for Decision B point 5: neither is ever written by a restore, on any profile.

**A PIKO overlay remains deferred.** The trigger in "Deferred" is now half met (a manual covering CV7 = 21 exists; it is not yet on disk, and the two agreeing sweep backups do not exist). If the overlay is built, **these documents are its source and JMRI is not** - Decision A point 9 stands, now with something to put in JMRI's place.

### Found by the audit of Decision A point 8

- **CV65 left the `nmra = true` set, which is now 25 blocks.** S-9.2.2 calls CV65 "Kick Start"; on a ZIMO it is the firmware sub-version (MS manual p.30, and `docs/probe-results.md`: CV7 = 5, CV65 = 15 for firmware 5.15), read-only. One entry cannot say both, so it is ZIMO's `decoder_subversion`, `restorable = false`, and another make is shown no name for CV65 - the same treatment as CV10.
- **Where S-9.2.2 and RCN-225 differ, the entry's comment names the one followed.** CV8's reset by writing 8 is RCN-225's and optional ("may"); CV28's channel bits are RCN-217 / RCN-225's wording; CV9's description claims no encoding (S-9.2.2 recommends a formula, RCN-225 names none).
- **The descriptions of all `nmra = true` entries are pinned in `tests/cli/test_catalog_by_manufacturer.py`**, because the wording guard only catches a claim that names a maker.

## Purpose

`railctl` was built against ZIMO decoders. The bench now also holds a PIKO 52388 SM41 with a PIKO SmartDecoder XP5 sound decoder (CV8 = 162, CV7 = 21) and a stay-alive capacitor, whose programming-track ACKs are intermittent. More locomotives of other makes may follow.

This document settles four open decisions and the order the work lands in:

- **A.** how the CV catalog is structured for more than one make;
- **B.** what "the same decoder" means when a make has no serial number to read;
- **C.** when a service-mode read is confirmed by a second read;
- **D.** which pull requests, in which order, as which versions, and what has to be measured on hardware before what.

It was synthesised from three competing proposals (smallest safe step, data-driven registry, risk first) and three independent reviews of them. The reviews tied the first and the third; this document takes the first's landing order and the third's corrections to it.

## The principle behind every decision below

The project's rule is that a capability must never be recorded as absent, or present, because of something nobody measured. Applied to a second manufacturer it becomes:

**Write down nothing about a decoder that the bench has not shown, and make nothing permanent that is cheap to change later.**

Two things are permanent the moment a version is tagged: what gets written into backup files, and the keys and codes in the JSON output. Everything else - how many TOML files the catalog is, what a function is called - sits behind one function, `catalog_for` (`src/railctl/catalog/__init__.py:102`), with seven call sites, and can be reshaped later at the same price as today.

So the permanent things are fixed now, before the first tag, and the reshaping waits for a decoder that needs it.

## Facts this rests on

Checked against the code on `fix/catalog-by-manufacturer`, not taken from the proposals:

| Fact | Where |
| --- | --- |
| `catalog_for(cat, manufacturer_id)` is the only place a CV8 value becomes a set of entries | `catalog/__init__.py:102-114` |
| Every backup is stamped `catalog.family = "zimo-ms-mx"`, a PIKO's included | `cli/commands/backup.py:950` |
| The backup reader takes the `catalog` block as an opaque object and checks no value in it; the same holds on `main` | `backup/file.py:265` |
| The JSON key `"zimo"` and the reason `"not_zimo"` exist on the branch only. `main` at 0.4.0 has neither (grep of `main`'s `src` for `"zimo"`, `not_zimo`, `zimo_only`: 0 hits) | `backup.py:1254`, `cv.py:482`, `cv.py:779`, `restore.py:968`, `restore.py:238` |
| `zimo.toml` has 26 entries marked `nmra = true` in 65 blocks | `catalog/zimo.toml` |
| The CV8 entry is `nmra = true` and its description reads "145 = ZIMO. Writing 8 factory-resets" | `catalog/zimo.toml:79-84` |
| A decoder that is not a ZIMO passes the restore gate on CV8 alone, with the warning `restore.identity_degraded` | `restore.py:485-491`, `restore.py:1033-1041` |
| CV7 is deliberately not a hard identity field: firmware changes on the same decoder | `restore.py:193-196` |
| Restore's own reads (identity, live probe, stage verify) are single reads, and the read-confirmation plan leaves them out of scope | `restore.py:434`, plan decision 6 |
| CV15 and CV16 (decoder lock) are in no catalog; `--include-sweep` would write them | `restore.py:596-602` |
| JMRI's PIKO SmartDecoder XP5.1 definitions stop at version 20; this decoder reads CV7 = 21 | `~/src/JMRI/xml/decoders/Piko_SmartDecoder_XP5.1*.xml` |

## Decision A — catalog: keep the flag, make the file and the JSON honest

### What is decided

1. **The structure stays as it is on the branch.** One file, `zimo.toml`, with `nmra = true` on the entries whose meaning is the standard's. No `nmra.toml`, no `piko.toml`, no registry file. There is no PIKO-specific entry to put anywhere yet.
2. **A profile gets a name.** One new function next to `catalog_for`:

   ```python
   def profile_id(manufacturer_id: int | None) -> str | None:
       """"zimo-ms-mx" for CV8 = 145, "nmra" for any other value read,
       None when CV8 was not read or did not answer."""
   ```

   Three outcomes, matching `is_zimo`'s `True` / `False` / `None`.
3. **`catalog.family` in a backup file records the profile that named the rows:** `"zimo-ms-mx"`, `"nmra"`, or `"unknown"` when CV8 was not read. A ZIMO file stays byte-identical to today's. `"unknown"` is kept apart from `"nmra"` because "another make" and "never identified" are different outcomes.
4. **The file format stays `railctl/backup/v1` and `CATALOG_SCHEMA` stays 1.** The reader never validated the value, on any released version, so a 0.4.0 reader loads a file stamped `"nmra"`.
5. **`family` is a record, never an input.** Restore and diff keep deriving the profile from the live CV8, as they do now.
6. **The public JSON stops being two-valued about make.** `"zimo": true | false | null` becomes `"profile": "zimo-ms-mx" | "nmra" | null` in the four places it is emitted. The warning reason `"not_zimo"` becomes `"no_serial_for_profile"`. This is free today and a contract break after the first tag.
7. **Internal names stay.** `is_zimo`, `zimo_specific_cvs`, `reason_zimo_only_*` are not public; the `reason_zimo_only_*` functions build prose, not codes. Renaming them is churn with no caller who benefits.
8. **The 26 `nmra = true` descriptions are audited once.** The flag certifies what the CV number means, and today it also carries ZIMO wording to a PIKO: CV8 says "145 = ZIMO", CV28 mentions a ZIMO-specific value. Each description is reworded to what S-9.2.2 says; ZIMO detail that is worth keeping moves into a clause that names ZIMO. Bounds are checked the same way.
9. **Nothing is derived from JMRI.** Not at build time, not at run time, not as a starting table.

### Rejected alternatives

| Alternative | Why not |
| --- | --- |
| Split now into `nmra.toml` plus `overlays/zimo-ms-mx.toml` | Pure churn against 3294 tests while exactly one overlay exists. The split is loader-internal because of the `catalog_for` seam, so it costs the same later. |
| A `registry.toml` mapping CV8 to overlay, identity and quirks | A second indirection for one row. A per-file header (below) does the same job when a second file exists. |
| A `piko-xp5.toml` transcribed from JMRI | JMRI covers versions up to 20 and this decoder is 21, so every entry would start as a claim nothing measured, and its `min`/`max` would then steer writes. JMRI is GPL. |
| PIKO names shown when CV8 matches but CV7 is unverified | Names nobody measured on the only decoder that would see them. The catalog module's docstring already rejects this for ZIMO names. |
| `CATALOG_SCHEMA = 2` | Nothing reads the number from a backup file, and a second TOML file does not change what an existing entry means. |
| `family = "nmra"` for an unread CV8 | Folds "unknown" into "no". |
| Leaving `"zimo"` in the JSON for 0.5.0 | It ships a two-make world as a contract. A third make would then need a breaking change. |

### The shape the split takes when it is triggered

Recorded now so the decision is not re-argued later. Nothing here is built until a trigger in "Deferred" fires.

- One file per make, same block schema as today, with a header `manufacturer = 145` (and optionally `cv7_min` / `cv7_max`). The NMRA entries move to `nmra.toml`. `load_catalog` loads all files; `catalog_for` returns the base plus the overlay whose header matches.
- **A CV7 outside an overlay's declared range gets the base only, plus a warning.** Unknown firmware is an unknown decoder.
- An overlay entry exists only for a CV that was **read on the bench**, and carries a `source` comment (manual page, or probe-results section).
- In an overlay other than ZIMO's, `restorable` has **no default**: it must be written, so a CV cannot become writable by omission.
- An overlay may redefine a base CV only with `overrides_nmra = true`.
- The split is guarded by a golden test - merged ZIMO view equals the old `load_catalog()` entry for entry, base view equals the old flag subset - and that test must be **seen red once** before it is trusted.
- New files written for the make record its own family (`"piko-xp5"`).

## Decision B — identity on a decoder with no serial

### What is decided

1. *(Overridden - see "Amended 2026-12-04": 0.5.0 refuses the restore instead.)* **0.5.0 ships what the branch does:** CV8 hard, CV250-253 not read, warning `restore.identity_degraded` with reason `no_serial_for_profile`. No new refusal, no new field. The existing `identity.serial_checked: false` already says the serial half did not run.
2. **CV7 never becomes a hard field.** The hard gate has no override; a firmware update, or one misread on a decoder with intermittent ACKs, would refuse a legitimate restore.
3. **Before the first restore onto a non-ZIMO decoder, the gate gains one check (PR6):** the decoder's **live address must equal the file's `loco.address`**. Address CVs are skipped on restore by default, so on the right locomotive the two agree and nothing is asked of the user.
   - Agreement: the restore proceeds, and the degraded warning still fires - an address is weak identity and the output keeps saying so.
   - Disagreement, or `--with-address`: refused with the existing `decoder_identity_mismatch`, `details.reason = "identity_unverifiable"`, overridable only by `--confirm=<token>`.
   - The token is built from the values **just read from the decoder** (CV8, CV7, address), like the existing serial token. A token derived from the file could be pasted without looking at the locomotive.
   - CV7 differing from the file is a warning, never a refusal.
   - No new `error.code`, no new exit code.
4. **Until PR6 lands, no restore onto the PIKO.** ~~This is a written rule, not code - see owner question 1.~~ It is code: see "Amended 2026-12-04".
5. **CV15 and CV16 join the never-written set for every profile**, ZIMO included, in the same PR. A restored lock pair that disagrees locks the decoder against every later write.

### Rejected alternatives

| Alternative | Why not |
| --- | --- |
| Mandatory `--confirm` on every serial-less restore | The owner's only non-ZIMO locomotive would need it every time. A token pasted by habit is a ceremony, not a guard. |
| CV7 hard in the base profile | See point 2. |
| An `[identity]` table per overlay, now | There is no overlay. The address check needs no per-make knowledge and covers every future make. |
| Address as the whole answer | Two factory-fresh locomotives at address 3 pass. Hence the warning stays, and a make-specific identity is deferred with a trigger rather than declared unnecessary. |
| A new `identity.individual: true \| null` field | `serial_checked` already carries it; two fields for one fact drift apart. |

## Decision C — read confirmation

### What is decided

1. **The plan ships as written** (`docs/superpowers/plans/2026-12-03-service-read-confirmation.md` on `docs/service-read-confirmation`): opt-in `--confirm-reads`, new `error.code` `cv_read_unconfirmed`, write read-back escalation always on, read-only hardware test on the PIKO.
2. **The catalog carries no "flaky" field, for any make.** Intermittent ACKs belong to one locomotive, its capacitor and the station's timing - the plan's own open item I3 says the station's session gap is not excluded as the cause. Keyed on CV8 it would be a guess stored as knowledge, and it would leave a ZIMO with a stay-alive unprotected by the same table.
3. **What becomes the default is decided by the hardware run, in advance:**

   | The run (H1) shows | Then |
   | --- | --- |
   | A wrong byte ever returned as a value | Confirmation becomes the default for `backup`, `diff` and `restore`. Backup rows gain an additive `confirmed: true \| null`. |
   | Only `61 13` failures, no wrong byte | Confirmation switches on **by evidence**: any `61 13` or session retry during the opening reads of a run (CV31, CV32, CV29, CV8, CV7 - already made first) turns it on for the whole run. The decision falls before the first row is emitted, so no streamed row ever has to be retracted. An unread CV8 counts as evidence. |
   | Neither | It stays opt-in. |

4. **Restore gets a known-value canary for free:** live CV8 against the file's. Evidence-triggered confirmation cannot catch a systematic misread that produces no `61 13`; only a known value can.

### Rejected alternatives

| Alternative | Why not |
| --- | --- |
| Confirmation on by default now | Doubles the time of every backup for a failure nobody has yet seen return a wrong value. |
| Default taken from the manufacturer profile | See point 2. |
| Evidence-triggered with a closing re-read of earlier rows | Needs retraction of NDJSON rows already streamed, which the plan defers for good reason. Deciding during the opening reads avoids it. |
| Committing a version number to the default now | It depends on a measurement that has not been made. |

## Decision D — landing order

Ship the finished fix first, make the permanent things honest before any tag, then read confirmation, then the hardware runs decide the rest.

| # | PR | Contents | Size | Hardware first |
| --- | --- | --- | --- | --- |
| PR1 | `fix(catalog): apply ZIMO names and identity only when CV8 = 145` | `fix/catalog-by-manufacturer` exactly as it is (`aa77fff`, `360da57`). **Merge, do not tag.** | +1487/-78, 16 files, done | none |
| PR2 | `fix(backup)!: record the profile that was applied` | Decision A points 2-8: `profile_id`, truthful `catalog.family`, `zimo` → `profile` in JSON, `not_zimo` → `no_serial_for_profile`, the 26-description audit, `railctl schema`, CHANGELOG. This spec rides along. | about 250 lines, most of it test text in `tests/cli/test_catalog_by_manufacturer.py` | none |
| H0 | — | One read-only `backup` of the PIKO. Expect `decoder.manufacturer_id = 162`, no `decoder_type`, no `serial_bytes`, `catalog.family = "nmra"`, `profile: "nmra"`. | — | this is it |
| | **tag 0.5.0** | After H0. `uv sync --reinstall-package railctl` on the bump. | | |
| PR3 | `docs(plan): service read confirmation` | The plan document, rebased onto the new `main`. Its baseline ("3253 passed") and its `cv.py` line references are stale after PR1; re-measure both before anything executes it. | 2009 lines, docs only | none |
| PR4 | `feat(cv): confirm service-mode reads on request` | Plan Tasks 1-6. | about 600 lines | none |
| | **tag 0.6.0** | | | |
| H1 | — | Plan Task 7 on the PIKO, read-only, announced first. Extended by two measurements: CV7 and CV8 read ten times each (are the identity CVs stable?), and the failing reads repeated with waits longer than the 1.75 s session gap (decoder or station?). | — | this is it |
| PR5 | `docs(probe): record the read-confirmation run` | Plan Task 8: the run goes into `docs/probe-results.md`, and the row of Decision C's table that applies is named. | small | H1 |
| PR6 | `feat(restore): gate a decoder that has no serial` | Decision B points 3 and 5; restore's identity and verify reads go through the confirmation path; the default from Decision C's table. | about 400 lines | H1 |
| | **tag 0.7.0** | | | |
| H2 | — | The first restore onto the PIKO. **This writes CVs**: only on the owner's explicit go, one CV first, read back to be believed. | — | this is it |

Rules that hold across the list:

- Each PR is proven alive the project's way: commit, break the line, run the test's own file, restore, one full run at the end.
- PR1 and PR2 are separate so the reviewed fix is not reopened; they are tagged together because PR1 alone would publish the `"zimo"` key.
- Nothing is pushed or tagged by this proposal. The two existing branches are untouched; this spec sits on `docs/multi-manufacturer-proposal`, cut from `fix/catalog-by-manufacturer`.

### Rejected alternatives

| Alternative | Why not |
| --- | --- |
| Restructure first, then ship | Leaves a live hazard - ZIMO bounds and a ZIMO identity gate applied to a PIKO's settings - unmerged behind a refactor. |
| Tag 0.5.0 straight after PR1 | Freezes `"zimo"` and `"not_zimo"` into the contract and releases a version that stamps PIKO files `"zimo-ms-mx"`. |
| Four PRs (split, identity gate) before the first tag | About 1100 lines between the fix and its release, for a solo developer. |
| No hardware before 0.5.0 | H0 is one read-only command and the only check that the non-ZIMO path works on a real non-ZIMO decoder. |

## Deferred, each with its trigger

| Deferred | Trigger |
| --- | --- |
| Split into `nmra.toml` plus per-make files (shape under Decision A) | The first CV outside the NMRA set that has to be named, bounded or marked never-restored on a decoder that is not a ZIMO |
| `piko.toml` | A PIKO manual covering CV7 = 21 is on disk **and** two full sweep backups of the SM41 exist and agree |
| CV7-ranged overlays | Two firmware versions of one make shown on the bench to disagree on what a CV means |
| Make-specific identity (`[identity]` in an overlay) | A second decoder with the same non-145 CV8 arrives |
| Confirmation by default, `confirmed` on backup rows | H1, first row of Decision C's table |
| Evidence-triggered confirmation | H1, second row |
| `CATALOG_SCHEMA = 2` | A new key that changes what an existing entry means |
| `railctl/backup/v2` | A field a reader must understand to restore safely |
| A JMRI-to-draft converter (dev-time only, under `tools/`) | A third make, or an overlay past about 40 entries |
| Per-locomotive quirks in user configuration | Two locomotives of one make measured behaving differently |
| Renaming `is_zimo` and friends | The split above; they change together |
| LocoNet turnouts and sensors | Independent of everything here |
| RailCom | Independent; when POM read stops being silent it becomes a second instrument for confirmation and identity, and reopens Decisions B and C |

The triggers depend on someone noticing them. That is why they are in this file and not in a head.

## Risks

1. **The PIKO stays second-class for now.** 26 named CVs, everything else `cv0NNN`; a complete snapshot needs `--all` (about 39 minutes). Deliberate: the alternative is names nobody measured.
2. ~~**"No restore onto the PIKO before PR6" is discipline, not code** - unless the owner answers question 1 the other way.~~ The owner did: it is code ("Amended 2026-12-04").
3. **Files written by 0.5.0 for a non-ZIMO decoder carry CV8 and an address as their whole identity.** They can never be gated more strictly later; a make-specific identity will mean backing up again.
4. **The address check is weak.** It catches the wrong locomotive on the programming track; it does not tell two same-make locomotives at the same address apart.
5. **The `nmra` flag accumulates strain.** Every new entry makes the eventual split slightly larger. The golden test is what keeps that split honest.
6. **Evidence-triggered confirmation misses a systematic misread with no `61 13`.** Only the CV8 canary covers it, and only in restore.
7. **Sizes are estimates.**

## Open questions

Only the owner can answer these. Each has the default that applies if nothing is said.

1. **Should 0.5.0 refuse a restore onto a decoder that is not a ZIMO, in code, until PR6 exists?** *Default: no.* It keeps the branch's behaviour (CV8 gate plus warning) and the written rule. Saying yes adds a few lines to PR2 and makes the PIKO unrestorable by the tool until 0.7.0. **Answered 2026-12-04: yes.**
2. **Is there a PIKO SmartDecoder XP5 manual on hand that covers firmware 21 (CV7 = 21)?** *Default: assume not.* Then no `piko.toml` is written and the PIKO keeps NMRA names only. If there is one, the first trigger for `piko.toml` is half met and two sweep backups complete it. **Answered 2026-12-04: there is - see "Amended 2026-12-04".**
3. **Does anything outside this repository read 0.4.0's JSON output or backup files - a script, another tool?** *Default: no.* PR2's rename touches only keys that 0.4.0 never emitted, so the answer matters only if something was already built against the unreleased branch.
