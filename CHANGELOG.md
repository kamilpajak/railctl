# Changelog

All notable changes to this project are documented in this file. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **`backup` reads its unacknowledged CVs again before it calls them holes:
  `--retry-passes N`.** After the normal collection the command makes up to 4 extra passes
  over the CVs that ended `no_response` because no acknowledgement came, re-reading only
  those, in the same shared service sessions as the first reads. `--retry-passes` takes 0
  to 5; 0 turns the passes off. Each pass re-reads every CV still unacknowledged, so the
  bound is the set: a run in which most CVs are not acknowledged takes up to passes + 1
  times as long.
  - **What was measured - one decoder, one bench** (PIKO 52388; docs/probe-results.md,
    "A backup with extra passes read all 80"). Without passes, two backups of its 80
    curated CVs left 13 and 14 rows
    unacknowledged, about one in six, and CV3, CV5, CV7, CV8 and CV57 were
    holes in both. One run with `--retry-passes 5` started from 12 holes: pass 1 asked 12
    and filled 9, pass 2 asked 3 and filled 1, pass 3 asked 2 and filled none, pass 4
    asked 2 and filled both - 80 of 80, the four passes taking about 54 s of a 280 s run.
    A second run, with two passes, started from 15 holes and filled 8 and then the last
    7. **The default is 4, for the curated set and for `--all`:** the smallest number
    that would have completed both runs; three would have changed neither. Two runs do
    not say how many passes the next one needs, and a run that ends with holes says so. No sweep of that decoder
    exists; the only measured sweep (the reference ZIMO) had 1 unacknowledged CV in 1024.
  - **Two runs get no pass at all**, and `backup.holes_retried` then says `passes: 0`
    with the reason in `stopped` and the holes under `not_reread`. One in which not one
    CV answered (`stopped: "nothing_answered"`): that is an empty or unseated
    programming track. And one whose collection itself ended a group of reads on a bench
    fault - a short circuit, a busy station, a dead link, a session that would not close
    (`stopped` is that code, or `"not_attempted"`): the station layer opens no further
    session after those, and a pass would be one.
  - **What is not asked again:** a row that is `no_response` for total silence, an
    `error` row, a `skipped` row, the CVs of an unknown index page - and CV31/CV32
    themselves, whose late answer could only turn a file "complete" with its indexed CVs
    still unread. The main track is left out: POM makes its own attempts inside each read.
  - **A CV that never acknowledges stays a hole.** CV100 on the reference ZIMO is read
    once more per pass and is `no_response` afterwards as before; the run still ends
    `backup_incomplete` with the same exit code.
  - **Visible on every channel.** A re-read row carries its `attempts` (the human line
    says `[2 attempts]`). One warning, `backup.holes_retried`, gives `passes`,
    `max_passes`, `retried`, `filled` (`cv`, `pass`, `attempts`) and `unanswered` (`cv`,
    `attempts`), plus `failed` and `stopped` when a pass met something other than a
    missing acknowledgement - which ends the passes and leaves the rows as they were.
    `unanswered` holds only CVs a pass really read again; one whose re-read met another
    failure is under `failed` alone, and one no pass reached is under `not_reread`.
  - **In ndjson a re-read is a line of its own type, `cv_reread`.** `cv` lines are what
    they were: exactly `total` of them, each CV once, so the last `cv` line is still the
    last CV the collection completed. Every re-read is a `cv_reread` line after them,
    with the fields of a `cv` line plus `pass` (from 1) and `attempts`. The row the file
    holds for a CV is its last line of either type, and `summary` counts those rows - a
    consumer that ignores the new type can therefore tally more `no_response` than the
    summary reports. `railctl schema` says so in the option's help.
  - **CV29 and CV8 get up to 6 leading reads before the plan is made** (CV31 and CV32
    keep 3), each in its own session and reported by `backup.singleton_retried` as
    before. The set and the names hang on these two, and in three backups of the PIKO
    CV8 was never acknowledged in its leading reads (one session in the first, three in
    each of the other two); the one time it then answered was its fourth read, inside a
    session shared with other re-reads. Six one-CV sessions have not been run on the
    bench: whether they get CV8 before the plan is made is not known.
  - **A CV29 or CV8 that still answers only on a pass is recorded, not applied - and
    the backup is then not complete.** Its row gets the value and nothing already
    decided is decided again: the rows keep their names and sources, `catalog.family`
    stays `"unknown"`, the speed-table CVs stay in the file, and the `decoder` block,
    which is built from the rows, carries a late CV8. The run ends `backup_incomplete`
    (same exit code as any incomplete backup) with every row `ok`, and says why in
    **`details.reasons`** - new on `backup.incomplete` and on the `backup_incomplete`
    error: `"holes"`, `"planned_without_manufacturer"`, `"planned_without_cv29"`.
    The ndjson `summary` line of an incomplete backup carries the same list as
    `reasons` (absent on a complete run), and `railctl schema` publishes the values on
    the `backup_incomplete` and `restore_file_incomplete` rows.
    `backup.late_answer_not_applied` names each decision and its `caveat`, and
    `backup.vendor_catalog_withheld` then carries `late_manufacturer_id`. A sweep's late
    CV29 decided nothing and changes nothing.
  - **Backup file: two new caveat codes, and they make the file incomplete.** A file
    planned without CV8 or CV29 carries `planned_without_manufacturer` or
    `planned_without_cv29` in its existing `caveats` array, and its `summary.complete`
    is `false` whatever its rows say, so the file tells a later reader by itself. An
    older railctl recomputes `complete` from the rows alone and rejects such a file as
    inconsistent (`backup_file`) rather than taking it for a clean one.
  - **Backup file: optional row keys `attempts` and `pass`.** `attempts` is how many
    reads stand behind the row, written when it is more than 1; `pass` is the extra pass
    that accepted the row's value. A row read once carries neither, so a file without a
    repeated read is byte for byte what it was. A value with a `pass` is a single read:
    nothing read it a second time to confirm it.
  - **`restore` and these files.** `restore` refuses a file planned without CV8 or CV29
    as incomplete (`restore_file_incomplete`, now with `details.reasons`; the same list
    is on `restore.file_incomplete`) unless `--allow-incomplete` is given - so
    **`--allow-incomplete` changed meaning**: it used to waive holes only, and now also
    waives a set planned without CV8 or CV29; its help, both error summaries and
    restore's exit meaning say "incomplete" where they said "with holes". With it: a
    late CV29's speed-table rows are written back like any other row on a ZIMO, and on
    any other make the file is refused regardless (the warning used to promise the ZIMO
    ending to every decoder); a late ZIMO CV8's
    unnamed rows are written as ZIMO's CVs without `--include-sweep`, because restore
    goes by the decoder's live CV8 and not by a row's `source`; a late CV8 of any other
    make is refused regardless, as every decoder that is not a ZIMO is. The two backup
    warnings said "restore accepts this file" for all of these and now say what happens.
  - **`elapsed_ms` on an unacknowledged row.** The ndjson `cv` and `cv_reread` lines of a
    service-mode read that ended without a value now carry `elapsed_ms`, timed like an
    answered read's (from the moment its telegram went out), so what an unanswered read
    costs can be taken from a run. A read nobody timed carries none.
  - An `--all` sweep gets the passes too: its confirmation question says they can
    lengthen the run, and each pass announces itself on stderr (`sweep: pass 1 of at most
    2 over N unacknowledged CVs, about ... more`), so a `--yes` run says it as well. The
    question no longer says "most CV numbers answer nothing": it states what the one
    measured sweep did.

- **`decoder_no_ack` says who said it: `details.no_ack_source`.** `"station"` when the
  command station sent `61 13`; `"inferred"` when railctl decided it, because the station
  kept answering `61 11` (ready, no result stored) until the wait gave up and never sent
  `61 13`. Both used to publish one message, "no acknowledgement from the decoder (61 13)",
  including when no `61 13` had been on the wire. The code string is unchanged, and neither
  value is a negative answer: both stay `no_response` in a backup and `unknown` in the
  doctor, whose D4-D6 text no longer says the decoder "answered 61 13" for the inferred
  kind (and D4 says "was not recorded" for an error that carries no source, rather than
  calling it inferred). The inferred error also carries `details.ready_streak`. `railctl schema` lists the
  field and both values on the `decoder_no_ack` row, under a new optional `details` key
  that only rows with a documented field carry.

- **The error envelope carries `warnings`.** `railctl/error/v1` gains one optional key,
  `warnings`: always an array, in the result envelope's `{name, message, details}` shape,
  holding what the run gathered before it failed. Until now a failed command dropped them,
  so a service-mode read that was retried (`service.session_retried`) and then failed was
  published exactly like one that was never retried. The human text prints each as a
  `warning: <name>: <message>` line on stderr under the `error:` line. `cv read`,
  `cv write`, `backup`, `restore` and `diff` carry their station events this way, on the
  ndjson paths too (the stream still has each as an `event` line; the stderr envelope is a
  second channel). `service.session_retried` also got its own sentence in place of the
  generic "the station reported ..." one.

- **`cv write` takes `--page CV31:CV32`, so CV257-512 can be written at all.** Before this,
  `Programming.cv_write` demanded a page for an indexed CV and `cv write` had no way to pass
  one, so CV266 (`volume_master`) was unwritable on both tracks. The flag parses exactly as
  `cv read --page` does, and because selecting the page WRITES CV31/CV32 it is confirmed
  through the same gate before the station opens (`--yes` answers it).

- **`cv write --page` puts the index page back on the programming track.** The station
  reads CV31/CV32 before anything is written, selects the page, writes the CV, and then
  re-selects the pair it found and reads it back - the leave-as-found `cv read --page`
  already had. The restore runs after a failed write and after Ctrl-C as well. A pre-read
  that fails writes nothing; a restore that fails turns the command into an error, even
  after a successful write, because the decoder is then not as it was found - and that
  error carries `details.write` (`cv`, `value`, `state`: `written` with its `verified`,
  `failed` with the `error` code, or `not_sent`; an open set), with the hint opening on
  it, so a write that landed is never read as one that failed. The pair found is put back rather than a fixed "neutral" one: the ZIMO
  MS manual (EN) says to reset the CV page after programming (p. 68) but names three
  different neutral pairs (pp. 68, 69, 70), and NMRA S-9.2.2 defines none. It matters
  beyond railctl: JMRI's ZIMO MS decoder definitions address CV257-512 by plain number and
  never select a page, so a decoder left on another page sends JMRI into the wrong bank.
  On the main track nothing can read the pair (docs/probe-results.md R1), so the decoder
  is left on the selected page, as JMRI's indexed-CV facade leaves it in every mode. The
  confirmation question and `--help` say which applies, per track.

- **`cv write`'s result reports the page as the station established it.** `page` is
  `null` for a CV outside 257-512, otherwise an object: `pair` (the CV31/CV32 values
  selected), `verified` (`true` when the pair was read back and matched, `null` when
  nothing could read it - never `false`, a mismatch is an error), `source` (`"selected"`;
  an open set) and `restore` (`{pair, verified}` of the pair put back, or `null` when
  nothing was - the main track). The human output says "selected and confirmed" or
  "selected, not confirmed", and either "put back to ..." or "the decoder is left on ...".

- **A `--page` that no requested CV can use is refused**, as a usage error with
  `details.reason: "page_not_applicable"`, before any question is asked and before the
  station opens; the suggestion is the same command without `--page`. This covers
  `cv write` on a CV outside 257-512 and a `cv read` with no CV in that window, where the
  flag used to be ignored. A `cv read` batch mixing indexed and plain CVs still takes it.
  The suggestion keeps a `--yes` already given (a `cv read` sweep asks again), and a
  malformed `--page` on such a command suggests the same no-`--page` argv rather than an
  example page that would only be refused next.

### Changed

- **`decoder_no_ack` is retryable: exit code 7 and `retryable: true`, where it was 9 and
  `false`.** This changes what an existing field says for an existing code. The old value
  was measured wrong (docs/probe-results.md, "The session gap crosses invocations"): a
  service-mode session opened too soon after the previous one is answered `61 13` and
  heals with a 3 s wait, and one decoder on this station acknowledges only about half its
  reads. A rerun is safe for a write as well - it writes the same absolute value and reads
  it back. **One instance keeps exit 9 and `retryable: false`:** a `decoder_no_ack` with
  `details.page_phase: "restore"`, raised while CV31/CV32 were being put back after an
  indexed read or write. A rerun of that would take the page the failed run left selected
  for the one the decoder started on, so it must be put back by hand first. `retryable`
  and `exit_code` always agree inside one envelope. `railctl schema` lists the code with
  `retryable: true`, `exit_code: 7`, and names the exception on the same row: its
  `details` now document `page_phase` (with `restore` marked exit 9, retryable false),
  `attempts`, `ready_streak` and `write` beside `no_ack_source`.
- **The no-acknowledgement hint no longer names a cause nobody established.** It lists the
  candidates as candidates (a session opened too soon, a decoder that acknowledges only
  some of the time, wheel contact) and says a rerun is safe. "The session-gap retry
  already ran" is gone from the fixed text: it was printed on failures no retry had been
  run for. When the first-session retry did run and failed too, the error says so -
  `details.attempts: 2`, a sentence appended to the hint, and the
  `service.session_retried` warning in the envelope - and the hint then leaves "a session
  opened too soon" off its list, since that gap was just waited out. A read's list also
  names a CV that never acknowledges a read (CV100 on the reference decoder).
- **"Try again" has a bound, and the hint states it.** `decoder_no_ack` exits 7 because a
  rerun usually helps, not because it always will: CV100 never acknowledges, in any
  session, and one failed attempt cannot tell it from a flaky read. Every
  no-acknowledgement hint now ends "retry a few times, not without end: a CV that still
  does not acknowledge is unknown, not absent", and exit code 7's sentence in `--help`
  and `railctl schema` says the same. `retryable` stays `true` after the programmer's own
  retry failed (`details.attempts: 2`): on a decoder that acknowledges half its reads two
  misses in a row is one run in four, and a rerun is still the measured remedy.
- **A `cv write` whose read-back was not acknowledged says the write went out.** The
  write was sent (and on the programming track echoed by the station), and only the
  verification read failed; that used to be published as a plain read failure. The error
  keeps its code, exit 7 and `no_ack_source`, and gains
  `details.write: {cv, value, state: "written", verified: null}` - the shape a failed
  page restore already publishes; `null` because nothing measured a mismatch - and a hint
  that opens on the write and says not to assume the CV is unchanged. Any other failure
  of the read-back gets the same `details.write`. A page restore that fails after such a
  read-back reports that write as `written`, not `failed`.

- **JSON shapes around the decoder's maker (catalog by manufacturer).**
  - The decoder's make is published as **`profile`**: the name of the catalog profile CV8
    selected - `"zimo-ms-mx"` (CV8 = 145), `"nmra"` (any other value read: the
    NMRA-standard entries only) or `null` (CV8 not read, or no answer). A name per
    profile rather than a yes/no about one make, so another make is a new value and
    never a new key. `null` is unknown and is not `"nmra"`.
  - `restore`: `identity.profile` is new, and `identity.decoder_type` may be `null` (it
    was always an integer). `restore.identity_degraded` has a new `details.reason`:
    `"no_serial_in_file"` (the only case before) or `"no_serial_for_profile"` (the
    decoder's profile defines no serial to read). A caller that read the warning as "the
    file lacks a serial" should read `reason`.
  - `cv read`: the result has new keys `manufacturer_id` and `profile`, and a new warning
    `cv.vendor_names_withheld` (`details.cvs`, `manufacturer_id`, `profile`). `cv write`
    carries the same warning when a ZIMO-specific CV was written unnamed, and its
    `cv_out_of_range` for a ZIMO-specific CV adds `details.manufacturer_id` and
    `details.profile`.
  - `backup`: a new warning (and ndjson `event`) `backup.vendor_catalog_withheld`, with
    `details.manufacturer_id`, `profile` and `cvs`. A non-ZIMO file's `decoder` block
    leaves out `decoder_type` and `serial_bytes`.
  - `backup`: **`catalog.family` in the file records the profile that named its rows** -
    `"zimo-ms-mx"`, `"nmra"`, or `"unknown"` when CV8 did not answer. It was
    `"zimo-ms-mx"` in every file, a PIKO's included. A ZIMO file is unchanged, the
    format stays `railctl/backup/v1`, and no reader ever checked the value, so files
    old and new load in every version. It is a record, never an input: `restore` and
    `diff` take the profile from the CV8 they read.
  - `diff`: a ZIMO-only row withheld for a non-ZIMO decoder is a `skip` with an empty
    `name`, and `--include-sweep` now also covers those rows; its help text says so.

- **`restore` refuses a decoder that is not a ZIMO.** When live CV8 equals the file's
  and is not 145, the run stops before anything is planned or written with
  `decoder_identity_mismatch`, `details.reason: "identity_unverifiable"` (plus
  `manufacturer_id` and `profile`), exit 9 like every other gate refusal; `--dry-run` is
  refused the same way and no flag overrides it. CV250-253 are a type and a serial on a
  ZIMO only, so on any other make CV8 is all the gate can check, and CV8 tells a make
  apart, not a locomotive. Such a restore used to be gated on a ZIMO serial read out of
  the other make's settings. `backup` and `diff` work on these decoders as before, and a
  ZIMO restore is unchanged. The refusal stays until the gate can check a serial-less
  decoder's address against the file's
  (docs/superpowers/specs/2026-12-04-multi-manufacturer-decoders.md, Decision B); until
  then `identity.profile` is always `"zimo-ms-mx"` and the `"no_serial_for_profile"`
  reason is not emitted.

- **CV65 is ZIMO's firmware sub-version, not a kick start, and is never restored.** The
  catalog named it `kick_start` and let `restore` write it. On a ZIMO it is the read-only
  sub-version (MS manual p.30; the reference decoder reads CV7 = 5, CV65 = 15 for
  firmware 5.15), so a file taken before a firmware update planned a write the decoder
  would not keep. It is now `decoder_subversion`, in the `identity` group, skipped by
  `restore` like CV7, and ZIMO-only: another make's CV65 is shown unnamed.

- **The catalog entries every make is shown say the standard's meaning only.** CV7 is the
  manufacturer's version number in the manufacturer's encoding, CV8's reset by writing 8
  is what RCN-225 allows a decoder to do (S-9.2.2 says read-only and no more), CV9 is the
  PWM period with no encoding claimed, CV22 covers F0 and F9-F12, and CV28's bits are
  RCN-217's two channels. `cv write 144`'s question and the silent-programming-track
  guidance no longer state ZIMO's meaning or ZIMO's CV8 value as the decoder's own.

- **An indexed CV written without `--page` is refused before the station opens**, still as
  `index_page_required`, now with a hint that names `--page` and a runnable example, and
  points at `railctl cv read 31 32` to find the live pair first.

- **`page.unverified` says what it means.** Over POM the CV31/CV32 selection cannot be read
  back on the reference station (docs/probe-results.md R1), and the warning now says the
  page was written and that whether the decoder is on it is unknown, instead of only naming
  the event. A main-track write's `cv.write_unverified` advice includes `--page` for an
  indexed CV, so the read-back it recommends is one that runs.

- **A failed `cv write --page` says what is known about the index page.** The error
  envelope carries no warnings, so a failure after the selection started used to drop both
  `page.unverified` and the fact that CV31/CV32 may have been written. It now records
  `details.page_selection` (`page`, `state`, the station events seen); `state` is
  `"unknown"` today and is an open set of values, so a consumer should treat one it does
  not know as unknown. The station adds `details.page_phase` when a page step failed
  (`pre_read`, `select` or `restore`; an open set). It is a station fact, so it appears on
  every command whose error came from a page step - `cv read --page` and `backup --page`
  (pre-read, selection, restore) and `restore`'s indexed rows (selection) too - always
  with the same meaning; `cv write` is the one that also turns it into a hint. On the programming
  track, `details.page_restore` (`{pair, verified}`) when the found pair was put back after
  the failure. The hint follows them: nothing was written after a failed pre-read, the
  indexed CV was not written after a failed selection, the pair is back after a confirmed
  restore, and otherwise the page is unknown, with `railctl cv read 31 32` to settle it.
  A selection that reads back as another pair is still `cv_verify` against CV31, now with
  `reason: "page_selection_mismatch"`, `wrote` and `read_back` (both `[cv31, cv32]`), so it
  is never mistaken for the indexed CV failing to verify. An interrupt (Ctrl-C) during the
  write carries the same record on its `aborted` envelope, and a silent decoder's
  suggested `cv read` names the same `--page` when the silent CV is in 257-512, so it reads
  the write's own bank; a page step silent on CV31/CV32 suggests a plain `cv read 31`,
  since `--page` there is `page_not_applicable`.

### Fixed

- **`backup` no longer aborts when CV31, CV32, CV29 or CV8 is not acknowledged.** These
  four are read first, one at a time, and a `decoder_no_ack` on any of them used to end
  the run before a file existed. Now:
  - The read is asked again, in service mode up to 3 times for CV31 and CV32 and up to 6
    for CV29 and CV8, each in its own session after the session gap. Every repeat is reported: warning (and ndjson `event`)
    **`backup.singleton_retried`** with `details: {cv, attempts, answered}`; the ndjson
    `cv` line and the human row carry the attempt count for that row. The warning is also
    in the error envelope of a run that one of these reads then stopped for another reason
    (`answered: false`). A row's `attempts` is the number of read attempts the station
    layer reports, as it already was for every other row: service sessions on the
    programming track, the POM read's own attempts on the main track.
  - A read that never answers is a `no_response` row with no value, and the run goes on.
    The file is incomplete (exit 9, `backup_incomplete`), as with any other hole.
  - **The index page is unknown when CV31 or CV32 stayed silent** - not assumed to be
    the default page. The planned CVs in 257..512 are not read (rows `skipped`, with the
    reason), the neutral-page check is not run on half a pair, and the warning is
    **`backup.index_page_unknown`** with `details: {cv31, cv32, not_read}`. `not_read`
    lists exactly the rows skipped for the page; a CV the mode could not reach anyway
    keeps that reason on its row and is not counted. A `--page` given on such a run is
    neither checked nor used, and the warning says so (`details.declared`, present only
    then).
  - A file with `"page_known": false` reads back whatever the selector that did answer
    read; the reader no longer compares that row against the placeholder pair.
  - **Backup file: new optional top-level key `"page_known": false`**, written only in
    that case (absent means known, as in every file written before). `page` keeps its
    type and is then a placeholder `[0, 0]`, not a measurement. `restore` skips its page
    comparison for such a file (it holds nothing above CV256, and one that does is
    refused with `index_page_required`, `details.reason: "file_page_unknown"`); `diff`
    refuses such a file with the same code and reason. A railctl older than this one
    reads the file but treats the placeholder as the page.
  - **The speed-table choice is unknown when CV29 stayed silent**: the speed-table CVs
    are read as well rather than left out on a guess, and the warning is
    **`backup.cv29_unknown`** with `details: {speed_table_cvs}`.
  - CV8 silent was already "make unknown" (`backup.vendor_catalog_withheld`); it now gets
    the same retry first.
  - Unchanged: `decoder_not_responding` (nothing answered at all), a refusal and a short
    circuit on CV31/CV32/CV29 still stop the run. On the main track (POM) nothing is
    asked twice - POM makes its own attempts - but a no-ack there is a hole too.

- **ZIMO's CV meanings are applied only to a decoder whose CV8 reads 145.** The catalog is
  ZIMO's, and every command used to name, range-check and gate on it whatever the decoder
  was: on a PIKO SmartDecoder XP5 (CV8 = 162) `cv read 251` printed `serial_byte_1` for a
  CV that is no serial byte there, and `restore` gated on CV250-253 as a type and serial when they are
  that decoder's settings. Catalog entries whose meaning is the NMRA standard's (CV1-9,
  17-19, 21, 22, 27-29, 31-46, 67-94, 105, 106) apply to every decoder; the rest only
  to a ZIMO. CV8 is three-valued throughout: 145 is ZIMO, another value is another make,
  and a CV8 that was not read or did not answer is unknown - never reported as either.
  - `cv read` reads CV8 once more when a requested CV is ZIMO-specific (not when only NMRA
    CVs are asked for, nor when CV8 was itself requested) and leaves those rows unnamed
    unless it reads 145.
  - `cv write` of a ZIMO-specific CV on the programming track reads CV8 first. On another
    make neither ZIMO's name nor ZIMO's bound applies, so a value such as `cv write 56 150`
    is no longer refused as `cv_out_of_range` there. When the maker is unknown - always on
    the main track, where no POM read answers - ZIMO's bound still holds, and the refusal
    says it is ZIMO's bound and the maker unknown.
  - `backup` reads CV8 before the plan. Another make's backup reads and names the NMRA
    CVs only. An unknown make's curated backup still reads ZIMO's CVs, but records them
    unnamed (`cv0251`, `source: "sweep"`) instead of as named `catalog` rows.
  - `restore` no longer reads a non-ZIMO decoder's CV250-253 as a type and a serial, so
    it is neither refused nor passed on an older file's `decoder_type` and `serial_bytes`,
    and that file's ZIMO-named rows (CV56, CV250-253, ...) are no longer written. Such a
    decoder is refused outright instead - see "Changed".
  - `diff` withholds ZIMO-only rows unless both sides read 145, and the online form now
    reads live CV8 for that (one more service read), so a ZIMO file compared against
    another make's decoder no longer compares that decoder's CVs under ZIMO's meanings.
    The skip reason says which case it was: CV8 read and not 145, CV8 not known for one
    side, or two sides that disagree.

- **`cv write`'s confirmation retry is the command that was typed.** The suggested
  `--yes` retry dropped `--address`, `--target` and `--verify`/`--no-verify`, so on the main
  track it named no locomotive - it exited 2, or wrote to the config's default loco. The
  address and target are the resolved ones, so `railctl --address 7 cv write ...`, with the
  flag before the verb, keeps it too. A missing-address suggestion now keeps a `--yes` given
  at either level, and a malformed `cv write --page`
  suggests the resting `0:1` instead of `cv read`'s `145:0`, which a main-track write would
  have left the decoder parked on.

- **`cv write` publishes `cv.write_unverified` once.** Every unverified write carried it
  twice: the command's own warning, which says how to check the write, and the station's
  event of the same name under the generic "the station reported ..." sentence. The
  station's copy is now folded into the command's: its `reason` moves into that warning's
  `details` (JSON only), and the second entry, with its `details.value`, is gone. A script
  that counted `warnings` or read the station copy's `value` sees one entry fewer. Every
  other station event reaches the envelope as before.

## [0.4.0] - 2026-11-12

### Added

- **`--target auto` now finds the station on Linux as well as macOS.** Discovery globs
  `/dev/serial/by-id/usb-YaMoRC_YD700x*-if02` there. The interface number differs from the
  macOS `/dev/cu.usbmodem*3` and that is not a typo: macOS names a device node after each
  CDC function's data interface (1, 3, 5) while Linux's by-id name is the control interface
  (if00, if02, if04), so macOS's "3" and Linux's "-if02" are the same wire and a pattern
  written `-if03` matches nothing at all. Measured 2026-10-14 on 03eb:245a, serial
  7010A0001194, over usbipd/WSL2; `docs/probe-results.md` carries the bytes. There is no
  fallback to `/dev/ttyACM*`: where udev has not populated `/dev/serial/by-id`,
  `PortNotFound` is the right answer, because a bare `ttyACM` number says nothing about
  which of this one composite device's three functions it names. An explicit
  `serial:/dev/serial/by-id/...` target needed no change and already worked (#67).

- **A platform with no measured pattern is refused by name.** `auto` on anything other than
  macOS or Linux raises `unsupported_feature` naming the platform and pointing at
  `serial:<device path>`, rather than reporting `port_not_found` — which would have recorded
  the station as absent because the instrument was never built for that machine (#67).

### Changed

- **The device paths are gone from the error hints.** `use serial:/dev/cu.usbmodem... or
  auto` told a Linux operator to type a path their kernel cannot produce; the hints now say
  `serial:<device path>`. The `port_not_found` hint is per platform, so on Linux it names
  udev and usbipd instead of advising a cable check that is rarely the cause there (#67).

- **The failed-handshake hint names both platforms' interface numbering.** It said "3 is
  XpressNet", which on Linux points at a node that cannot exist, so it sent an operator
  looking for hardware instead of at their own command. It now names the interface by its
  position — the middle of the station's three CDC functions — and gives both numberings (#67).

- **BREAKING: `railctl.transport.PORT_GLOB` no longer exists.** It was a single module-level string and
  could not describe two platforms. The replacement is `PORT_DISCOVERY`, a sealed table keyed
  by `sys.platform`, read through `discovery_for()`. Nothing outside the module imported the
  old name (#67).

### Fixed

- **A second `railctl` on a port another one holds now says so, instead of blaming the station.**
  `os.open` on a CDC-ACM node is not exclusive, so two processes both opened the port, both wrote
  their telegrams, and either could consume the reply meant for the other; the second then
  reported `link_timeout` — "the station did not answer" — about a station that had answered, with
  `retryable: true` making the real cause, usually a `monitor` left running in another terminal,
  never surface. The open now takes `flock(LOCK_EX | LOCK_NB)` and reports `port_busy` when it is
  refused, which is what that code has always claimed to mean. `flock` rather than `lockf` and
  rather than `ioctl(TIOCEXCL)`: JMRI drives these same nodes through jSerialComm, which takes the
  same `flock` and which JMRI never disables, so this also gives mutual exclusion with JMRI, while
  a kernel-wide `TIOCEXCL` would additionally refuse passive readers that ask for no lock. A
  device that rejects locking outright is still opened, and **now says so** — a warning at the
  default log level and a `lock_held` field on the transport, because a guarantee that
  evaporates in silence is indistinguishable from one that held, and the old misdiagnosis could
  have come back with nothing recording that the guard was never armed. Re-opening a transport
  that is already open now raises rather than reporting `port_busy` about itself, which it did,
  because a BSD lock belongs to the open file description and the second open conflicts with the
  first. See `docs/probe-results.md`, "JMRI holds `flock` on the same CDC node, so railctl must
  too". (#68)

- **A `61 80` Transfer Error on the handshake no longer condemns the port.** `Link.open()`
  checked the reply header and raised `port_not_xpressnet` on anything else, so a Transfer
  Error — the station saying our telegram did not arrive intact, which says nothing about what
  kind of port it is — was reported as "this is not an XpressNet port". `request()` has always
  treated `61 80` as resend-and-continue, and `xbus/replies.py` files it under
  `TRANSIENT_REPLIES` for exactly that reason, so the one exchange in the tool that could not
  tolerate it was the first one it ever sends. The handshake now resends once, under the same
  `MAX_RETRIES` bound, for either reply in `_RETRY_PREFIXES` - `61 80` and `01 0a`, the
  latter being "the station did not understand the telegram", which says no more about the
  port than a bad XOR does - and a second Transfer Error raises `link_protocol` rather than the same
  false verdict one attempt later. A reply that is simply wrong — an ASCII line from the
  YD.Control telemetry interface, say — still fails on the first attempt with its bytes quoted.
  This was costing every first command on the Linux bench: measured 2026-10-14, the first
  exchange after each `usbipd attach` answered `61 80` and every later one succeeded. The
  resend waits `SETTLE_TIME` first, and that wait is the mechanism rather than caution: a
  resend sent immediately is never answered, a resend after flushing the input is never
  answered either, and a resend 50 ms later is answered in 2 ms — three fresh attaches, one
  variable each. Without the wait the retry fires, counts itself and still fails, which is how
  the missing wait was found. Two consequences worth knowing: the resend gets a handshake
  budget of its own, so the worst case before `open()` gives up is now `2 x 2.0 + 0.05 =
  4.05` s rather than 2.0 s; and a timeout that follows a retry raises `link_timeout`, not
  `port_not_xpressnet`, because a station that answered `61 80` has proved the port speaks
  XpressNet and a later silence says nothing against it (#67).

- **A path that cannot be a serial device is no longer reported as a busy port.** Pointing
  `--target serial:` at a directory gave `port_busy`, exit 7, `retryable: true` — "transient,
  retry may work" — and a directory does not become a serial port on the second attempt.
  `EISDIR`, `ENOTDIR` and `ELOOP` are structural facts about the path, so they now give
  `port_config` with the same "is not a serial device" wording that `/dev/null` already
  produced through `termios`: the right class existed and these errnos never reached it. Found
  by exploratory testing, and the same misdiagnosis as the permission case below (#67).

- **A permission denial on the port no longer reports itself as an occupied port.** Opening
  the device raised `port_busy` for every `OSError` that was not `FileNotFoundError`, so an
  `EACCES` — on Linux the ordinary first run of an account that is not yet in the `dialout`
  group — was reported as "another process holds it", under a code whose published meaning is
  "transient, retry may work". No retry clears a group membership: a human went looking for a
  process that was never there, and an agent reading `retryable: true` would try for ever.
  There is now a `port_permission_denied` code, non-retryable, whose hint names `ls -l` and
  `usermod -aG dialout`. This adds a published error code, so a caller enumerating them will
  see 42 where it saw 41; `port_busy` keeps its code and its meaning, minus the permission
  case its summary used to claim (#67).


## [0.3.0] - 2026-08-26

### Changed

- **BREAKING: `railctl` now publishes eight exit codes instead of twenty-one.** A script
  that branches on the exit code needs updating; a script that reads `error.code` from the
  JSON envelope needs no change at all, and that was the point. Eleven of the retired codes
  (10-20) named one failure each and said nothing `error.code` did not already say, so an
  agent had to carry a 21-branch table where this project's own CLI rules promise six.
  Three of the numbers actively misled anyone following the convention: `4` meant a
  malformed reply rather than "not found", `7` meant a permanent refusal where the
  convention promises "transient, retry it", and `130` was documented nowhere and never
  emitted. (#65)

  The eight: `0` success, `1` a bug in railctl, `2` a malformed command line, `4` a named
  port that is not there, `7` transient - retry may work, `8` partial, `9` the operation
  failed for a real reason, `130` the operator interrupted the run.

  **What `$?` is for now:** the one decision you can make without reading anything. `7`
  means try again; every other non-zero value means it will not help. Which failure it was
  is `error.code` - one value per class, 39 of them, unchanged by this release, and
  `railctl schema` lists every one.

  **Migration.** Replace a test for a specific number with a test on `error.code`. For
  example `[ $? -eq 14 ]` becomes a check that `code` is `cv_verify`; `[ $? -eq 16 ]`
  becomes `pom_read_unsupported`; `[ $? -eq 20 ]` becomes `track_power`. A retry loop that
  keyed on `5`, `12` or `3` keys on `7` alone now, and that is a fix rather than a
  translation: the old `7` was `unsupported_feature`, a permanent refusal that a retry loop
  would have hammered forever.

- **A Ctrl-C now exits 130**, the shell's convention for a run ended by SIGINT, and still
  carries `code: aborted`. It exited 9 before, sharing a code with real failures. All three
  interrupt routes - during parsing, inside a command body, and an `EOFError` reaching
  typer - end the same way, with exactly one envelope on stderr. (#65)

- `railctl doctor` reports a failed probe as exit 9 rather than the old exit 3. What failed
  is in the report, which is this command's whole output. Success and "a capability came
  back unknown" are both still exit 0. (#65)

### Added

- Every command's row in `railctl schema` now carries `error_codes`: the `error.code`
  values that command can produce, alongside the `exit_codes` it can exit with. This is
  where the detail went. Asking "can `restore` hit an index-page refusal?" used to be a
  question about exit 17 and is now a question about `index_page_required` in this list;
  each code's row in the manifest's top-level `error_codes` table gives its exit code and
  whether it is worth retrying. (#65)

## [0.2.0] - 2026-08-22

### Added

- The status byte's bit order is now something the tool measures rather than something it
  asserts. Two manuals disagree about which of bits 0 and 1 is emergency stop and which is
  emergency off; both readings are carried as named data, the order measured on the YD7010
  stays the default, and `railctl doctor --measure-status-bits` (check D13) measures which
  one the attached station actually uses and records it as a capability. The flag is opt-in
  because the measurement holds the whole layout for one telegram and then releases it. No
  reading changes on a station that has not been measured. (#13)
- The `doctor` envelope's `layout` block gains `hold_applied`: whether the run sent an
  emergency stop of its own, so a hold present at the end can be told apart from one the run
  found already there. The human report now says when a run stopped the whole layout and
  released it again, and the "hold not confirmed" warning no longer tells the operator that
  such a run released a hold it found - the hold was its own. (#13)
- A swept backup document now says in the file what the sweep only said to the person
  running it: an optional top-level `caveats` array, each entry `{"code", "message"}`,
  carrying `zero_is_not_proof`. A row that answered `0` may be an implemented CV holding
  zero or a CV the decoder does not implement answering zero, and no read can settle it -
  so the file that is read months later now states that itself rather than leaving it in
  the run's console output. The key is absent from documents that have nothing to say, and
  `restore` and `diff` ignore it, so files written before this change still load and older
  readers still accept files that carry it. (#53)
- The catalog learned the ZIMO smoke generator characteristic: CV137, CV138 and CV139, in
  the `lights` group, named by the driving state the MS manual gives each one -
  `smoke_pwm_standstill`, `smoke_pwm_steady_speed` and `smoke_pwm_acceleration`. The
  CV127-132 effect entries now name the two effect codes (72 for steam, 80 for diesel) and
  the trap behind them: an effect code produces no smoke at all until CV137-139 are given
  values, and they default to 0. A curated backup therefore reads 80 CVs where it read 77,
  and 108 with the speed table.

### Fixed

- Every way of typing the command wrong now answers like everything else. An unknown command,
  an unknown option, a bad option value and a missing argument used to leave Click's own boxed
  text on stderr - escape codes included, even when stderr was a file - so a script doing
  `json.loads(stderr)` on a non-zero exit got a parse error and no `code` to branch on, for the
  two most common script bugs there are. They now publish the same `railctl/error/v1` envelope
  with `"code": "usage"`, and the one runnable suggestion names the level that refused the
  invocation: `railctl cv read --help`, not the root's. (#30)

- The sweep's `sweep.unexercised_range` warning no longer claims more than the bench
  established. It said no value above CV511 had been checked against a known quantity, which
  stopped being true once CV523 was corroborated across two encodings; and it blamed the high
  range for the zero-versus-unimplemented ambiguity, which applies at every CV number and which
  the run already states once. The text now names what was measured and through which opcode,
  and calls the range thinly measured rather than unmeasured. `reason` is the only published
  string that changed. (#52)

- An interrupt is now readable however early it lands. Pressing Ctrl-C while the arguments
  were still being parsed ended the run with nothing at all on stderr - no `code` for a
  script to branch on - while the same key press inside a command published the `aborted`
  envelope. All three routes now publish the same envelope with the same wording and the
  same exit code, so a caller asking "did the operator stop this?" always has a `code` to
  read. This also removes exit 130, a status typer produced that `railctl schema` never
  published. `railctl schema` now publishes exit 9 in its manifest row and on its `--help`
  page, with the meaning it has there: it opens no station, but it can still be stopped by
  the operator, and a published set that left out the one non-zero code it could really
  reach sent callers into their unknown-exit-code branch. (#50)
- `railctl cv read --page` no longer contradicts itself. It asks the operator to approve
  writing CV31/CV32, performs that selection, and then used to report `page.not_selected`
  for the very read the selection was made for. The warning now fires only when nothing
  selected the page it names - a page named for a read that no selection backs. (#39)
- The `61 13` hint no longer sends the operator to the track when the decoder has already
  answered. A CV that fails inside a service session where another CV answered cannot be
  a contact or a programming-current problem, and the hint now says so instead of
  suggesting the wheels be checked. The original advice is kept for the case it was
  written for: the first failure of a session, where nothing has been proven yet. (#46)
- `railctl restore` no longer reports the index page as unselected while verifying a write
  that selected it. Every read-back of a CV above 256 carried that warning - fourteen of
  them in a curated restore - saying the selection had not happened, in the run that made
  it.
- One selected CV31/CV32 page is now recorded under one key on the programming track.
  `PageKey` always documented that service mode is addressed by track and carries no
  locomotive address, but nothing enforced it and the callers disagreed, so the same
  physical selection could land under two keys and neither path saw the other's record.

## [0.1.0] - 2026-08-19

First release. `railctl` drives a YaMoRC YD7010 command station over XpressNet on a USB
serial port, and reads and writes CVs on ZIMO decoders. macOS, Python 3.11+, `typer` as
the only runtime dependency.

Every claim this tool makes about the hardware was measured on a real station and a real
decoder; what was not measured is reported as unknown rather than guessed. That rule is
the reason the project exists, and it is visible in the output: a capability is `true`
only when it was seen to work, `false` only when the station refused it in so many words,
and `null` when nobody has established either.

### Added

**Finding out what you have**

- `railctl doctor` probes the command station and writes
  `~/.config/railctl/capabilities.json`, which every later command resolves against. It
  reports each capability as measured, refused or unknown - in the JSON (`true` / `false`
  / `null`), in the human text (`yes` / `no` / `unknown`) and in the exit code. `--power-on`
  energises a dead track, `--no-programming-track` skips the checks that need a decoder in
  place, `--no-save` writes nothing. The report says what the run left the layout doing:
  whether it energised the track, whether the layout is held, and which locomotive was
  sent speed 0. A probe it cannot save is still printed, with `saved_to: null` and a
  warning saying why. A capability file written by one run is never erased by a narrower
  one: `null` - "this run established nothing here" - does not overwrite what an earlier
  run measured.
- `railctl status`, `railctl version` and `railctl schema`. The last one is the
  machine-readable manifest of the whole command tree: paths, options, types, defaults,
  exit codes and risk metadata, so an agent can discover the CLI without loading its help.

**Running trains**

- `railctl power on | resume | off`. `power on` comes up **held**: it energises, stops
  everything, and sends speed 0 to the address it can resolve - in that order, because a
  stop sent before the track is live does nothing. `power resume` is the release, and it
  is the command to run while you are watching the layout.
- `railctl drive`, `railctl function` (F0-F28) and `railctl stop`. Anything that could
  start a train refuses on emergency stop, emergency off or an open service-mode session;
  `speed 0` is always allowed. A command that exits with a locomotive still moving says so
  on stderr.
- `railctl monitor` decodes broadcasts until Ctrl-C. `--format=ndjson` streams one object
  per line and always closes with a `summary`, even when interrupted.

**Reading and writing CVs**

- `railctl cv read` and `railctl cv write`, on the main track (POM) or the programming
  track (service mode), with `--mode auto` choosing from measured capabilities. A write is
  read back by default: a station's acknowledgement proves the station produced a value,
  not that the decoder kept it. The ZIMO CV31/CV32 index page is handled explicitly rather
  than assumed.
- `railctl backup` writes the curated ZIMO CV set to a `railctl/backup/v1` file. Reads
  only - it never writes a CV, not even the index selectors. Two backups of an unchanged
  decoder are byte-identical, so a file in git shows one line per changed CV.
- `railctl backup --all` sweeps every CV the resolved mode can reach. The range comes from
  measured capabilities alone, an encoding nobody probed never widens it, and the file
  records the range it covered. CVs the catalog names keep their names; the rest are
  `cv0617` with `source: sweep`. A sweep estimated over a minute asks first and revises its
  estimate as it goes, with progress on stderr and never on stdout. Past CV511 it says that
  no value up there has been checked against a known quantity. A full sweep normally ends
  at exit 9 with many `no_response` rows: most CV numbers are not implemented in any
  decoder, and this hardware cannot tell that from silence.
- `railctl restore` writes a file back in four stages, ordinary settings first and the
  dangerous ones last: the RailCom and configuration bytes, then the address CVs only if
  you ask for them, then CV144 - which on the older ZIMO MX family is the programming
  lock, so writing it any earlier would block the rest of the run including the checks.
  Each stage is verified by reading every CV it wrote back against the value that was
  intended, with one retry on a mismatch. The decoder's identity is checked before
  anything is written at all, and a serial that does not match the file is refused
  outright unless you name it. A stage that fails is reported with what it wrote and what
  it verified; nothing is silently rolled back.
- `railctl diff` compares a file against the decoder, or two files against each other with
  no station attached.

**How every command behaves**

- `--format=human | json | ndjson`. In JSON mode stdout carries exactly one value; logs,
  progress and warnings go to stderr. Errors carry a stable `code`, a `retryable` flag and
  suggestions as runnable argument lists rather than sentences.
- A small, documented exit-code set, published per command in `railctl schema`.
- Confirmation is required where it is earned - a restore, a write to an address or
  configuration CV, a long sweep - and never for throttle commands. `--yes` answers them;
  with no terminal a command that needs an answer refuses immediately instead of blocking.
