# railctl — Service-Mode Read Confirmation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stop a service-mode CV value from being reported as a fact when nothing established that it is the decoder's. Today one `63 14` reply becomes `status: ok` with no further check (`src/railctl/station/programming.py:1197-1207`). This plan adds an opt-in confirmation - a second read of the same CV in the same session, separated from the first by a read of a different CV - whose disagreement is UNKNOWN with its own `error.code`, `cv_read_unconfirmed`. It also changes, always on, the one place where a single read already decides something irreversible-looking: a `cv write` read-back that disagrees with the written value is re-read, confirmed, before the write is called failed - and if the confirmed re-read does not agree with that read-back, the write is neither failed nor verified but UNKNOWN (`cv_read_unconfirmed`). It ends with a read-only hardware test for the PIKO SmartDecoder XP5 that measures whether the YD7010 ever reports a wrong byte at all, and a decision gate that uses that measurement to set the defaults.

**Architecture:** The switch lives on `CvProgrammer` (`read_confirmation`, set through `Station.set_read_confirmation`), not in each command's call: every service read already funnels through `_read_in_open_session`, so a switch at that level covers by construction the reads no command names - CV31/CV32 page reads, a write's read-back, the first singleton read `cv_read_many` makes. A single `service_read` becomes read -> spacer -> read; `service_read_many` becomes two passes over the group in one session. Nothing below `station/` changes: XpressNet has no service-mode verify request a client could send instead (see "What is known"), so a second read is the only instrument available.

**Tech Stack:** unchanged - Python 3.11+, `typer` only, uv, pytest + hypothesis + ruff.

## Global Constraints

Every task's requirements implicitly include this section, and the project's `CLAUDE.md`, which governs where the two disagree.

- **uv only.** `uv run pytest ...`, `uv run ruff check .`, `uv run ruff format --check .`. Never `pip`. **Never add `-q`** to a pytest command: `addopts` carries it, and a second one hides the summary line every step below compares against.
- **Where to run.** The repo lives in WSL. Run every command inside the worktree, e.g. `wsl -d ubuntu-24.04 -- bash -lc "cd ~/Developer/railctl-wt/<name> && uv run pytest"`. Anything with `$`, a loop or nested quotes goes into a script under `/tmp` first (PowerShell mangles `$` inside `bash -lc "..."`).
- **State of the tree when this plan starts:** `main` at `573e788`. Measured on 2026-12-03 in a fresh worktree after `uv sync --frozen`: **`3253 passed, 2 skipped, 30 deselected`**.
- **The three outcomes.** A confirmed value is `confirmed: true`; a value read once is `confirmed: null`; there is no `confirmed: false` - two reads that disagree raise `CvReadUnconfirmedError` and the row carries no value at all. `false` would hand back a value nobody can trust.
- **`error.code` is the channel.** `cv_read_unconfirmed` is a new code, not a reuse of `decoder_no_ack` (the decoder DID answer) or `cv_verify` (nothing was written). It takes the domain-failure exit status like every programming error; it is not added to `EXIT_CODES` and not to `RETRYABLE_CODES` - a blind retry loop over an instrument that disagrees with itself can converge on a wrong value by chance, so the operator is meant to read the bytes first (`details.reads` on the error; `reads` and `unconfirmed_reason` on a `cv read` row, Task 5).
- **Layering** (`tests/test_layering.py`): no framing bytes, port names, `socket` or words starting with `tty` under `station/` or `cli/`; no CV arithmetic outside `xbus/cv.py` (the spacer choice below is an equality test, not arithmetic); only `errors.py` defines `*Error` classes.
- **Test-first.** Write the failing test, run it and see it fail for the named reason, implement, see it pass, lint, commit. **Commit before you mutate** (CLAUDE.md, "Proving a test is alive"): `git checkout -- <path>` restores HEAD, so an uncommitted fix is destroyed by its own mutation proof.
- **Counts.** The counts below were MEASURED, not computed: the code in this plan was applied to a scratch worktree on 2026-12-03, run, mutated and discarded before the plan was committed. **Exception, after the 2026-12-03 review:** Task 2 was re-measured as revised; the review then changed code in Tasks 3-5 (the write read-back rule, the event that rule no longer needs, the `cv read` failed row), and every count from Task 3 on that depends on those changes is marked **(computed)** - derived from the measured ones, not run. Treat a mismatch on a **(computed)** count as a question about the arithmetic before you treat it as a regression, and replace the figure with the measured one when you execute. Tests that take the `bench`/`bench_factory` fixtures run twice (whole-frame and byte-at-a-time envelopes), which is why a file of 16 functions reports 31.
- **Hardware.** Task 7's file is the only one that touches the station, it is deselected by default, it writes no CV, and it is run only after the plan announced in it has been read out to the owner and the owner has said go (memory: "Announce hardware tests").
- Conventional Commits; commit trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

---

## The question, and what is known

When railctl reads a CV in service mode (`22 15`, `22 18`, `23 11`) and the YD7010 answers with a value, does anything establish that the value is right?

On 2026-12-03, with a PIKO SmartDecoder XP5 with a stay-alive capacitor on the programming track, CV1, CV7 and CV29 each failed with `61 13` and then answered on a retry, and CV251 read **0** once and `61 13` on the very next read (operator-reported; no bytes were captured, and neither the tool used nor the spacing of the reads was recorded). That is a symptom, not a cause: the decoder acknowledging intermittently is one explanation, and the station's own inter-session gap - sessions opened within ~1.5-1.75 s of the previous close "fail wholesale with `61 13`" (`docs/probe-results.md`, "The session gap crosses invocations") - produces the same `61 13`-then-a-value pattern and is not excluded. If the station builds a byte from bit-wise verifies and treats a missing acknowledgement as a 0 bit, an intermittent decoder yields a wrong byte reported as `ok` - the "broken instrument recorded as a fact" failure `CLAUDE.md` forbids. Nothing in railctl today would notice.

### Known - measured on this bench, or read in source

| # | Fact | Source |
| --- | --- | --- |
| K1 | Service mode works in all three encodings; every value read against a known constant was right (CV1 = 3, CV8 = 145, CV265 = 0, CV266 = 64, three rounds each). | `docs/probe-results.md:30`, `:590-592` |
| K2 | **A total absence of acknowledgement yields `61 13`, not 0.** With the programming output latched off, so that no decoder could acknowledge anything, CV8 read `61 13` three times in a row. Sessions opened too soon after the last one fail "wholesale with `61 13`", never with zeroes. | `docs/probe-results.md:258-270`, `:946-958` |
| K3 | CV100 (a live, read-only measurement on the ZIMO) answers `61 13` reproducibly while CV99 and CV101 in the same session answer. | `docs/probe-results.md:1400-1416` |
| K4 | No wrong value has ever been observed on the ZIMO MS450P22: nine consecutive CV8 reads all 145; CV251-253 identical on three runs; a 77-CV backup identical to the keeper file "including all 77 values"; the 1024-CV sweep left every curated value unchanged. | `docs/probe-results.md:709-711`, `:1124-1128`, `:1236-1242`, `:1350-1354` |
| K5 | `21 10` asks for the station's *stored* result; a request that fails quietly can be answered with the previous operation's. | `docs/probe-results.md:696-701` |
| K6 | **XpressNet offers no service-mode verify a client can send.** The read requests are register (`22 11`), paged (`22 14`), direct (`22 15`) and the v3.6 bands (`22 18`-`1B`); verify telegrams exist only for operations mode (`E6 30 ... E4/E8`), i.e. POM on the main track, answered through RailCom - silent on this bench (R1). | JMRI `java/src/jmri/jmrix/lenz/XNetConstants.java:198-204`; `XNetMessage.java:452` (`getVerifyOpsModeCVMsg`), `:499` (`getBitVerifyOpsModeCVMsg`); `docs/probe-results.md` R1 |
| K7 | **JMRI's XpressNet programmer has no confirmation either:** `confirmCV` is `readCV` (`XNetProgrammer.java:234-236`), and `DIRECTBITMODE` sends the same direct-read telegram as `DIRECTBYTEMODE` (`:261-266`). Whether a read is bit-wise or byte-wise is invisible to the client: the command station decides. | JMRI `java/src/jmri/jmrix/lenz/XNetProgrammer.java` |
| K8 | `61 13` is Lenz's "requested data byte not found". | JMRI `XNetConstants.java:43-44` |
| K9 | railctl reports the first value as-is: `_finish_service_read` turns a matching `CvValue` into `CvResult(verified=None)` with no plausibility check, and `CvResult.verified` is documented "read: always `None`". A write's read-back is ONE read, and a mismatch raises `CvVerifyError` immediately. | `src/railctl/station/programming.py:1189-1207`, `:2264-2271`; `src/railctl/station/types.py:96-101` |
| K10 | Neither the repository nor the bench holds a YaMoRC or XpressNet document: `docs/vendor-references.md` records only the ZIMO manual, and `~/Developer/Personal/reference/` holds only that PDF. The XpressNet quotations in `probe-results.md` (2.2.8, Lenz 23151 3.1.2.6) were taken from a copy that is no longer on disk. | `docs/vendor-references.md` |

### Inferred - reasoning over the measurements above, not measured

- **I1. The station does not run a bare "ask bit = 1; no ACK means 0" read.** If it did, K2's dead output would have read 0, not `61 13`. So it has *some* check that notices total silence: a final verify-byte, or asking each bit both ways, or a byte scan that fails when nothing acknowledges. This does NOT tell us what happens on a *partial* failure - one lost or one spurious acknowledgement inside an otherwise answered read - which is exactly the PIKO case. (Caveat: K3 is weaker evidence than K2, because whether the ZIMO acknowledges anything at all for CV100 is not measured.)
- **I2. It is probably not a linear byte scan from 0.** Every non-first read in a session costs 1481-1788 ms (`docs/probe-results.md:1249-1252`); the first read of a session costs 2947-3063 ms, and that population is left out here because its extra cost is the session's, not the value's. The 77 curated CVs' values range from small addresses to CV8 = 145; a scan with one verify per candidate value would take seconds longer for the large ones. The record keeps the two ranges, not a per-value table, and some of the large values (CV8, the CV31/CV32/CV29 singletons) fell in the first-of-session population - so this is a reading of a summary, not a correlation. Stage 4 of the hardware test measures this on the PIKO directly instead of inferring it.
- **I3 - a HYPOTHESIS, with evidence against it.** A stay-alive capacitor could produce a *spurious* acknowledgement: charging current when the programming output comes on can exceed an ACK threshold. The sources are not on disk (NMRA S-9.2.3, on why stations send a power-on cycle before measuring; the YD7010's configuration tool, said on a forum to expose an "ACK delta current" and a power-stability delay), and nothing in `docs/probe-results.md` measures where in a session a spurious acknowledgement falls. **The only PIKO observation points the other way:** three of its four events (CV1, CV7, CV29) were `61 13` - acknowledgements missing, not spurious - and the fourth (CV251 = 0) is not known to be wrong. So "session-start artefact" is not an established failure mode of this decoder, and decision 2's ordering is cheap insurance against it, not a fix for a known mechanism. Hardware stages 3 and 5 record each read's position in its session, so Task 8 can confirm or drop I3.

### Unknown - and how this plan treats each

| Unknown | Treatment |
| --- | --- |
| The YD7010's read algorithm (bit-wise or byte-wise; final verify or not; internal retries). YaMoRC does not document it. The docstring at `programming.py:990-993` says "the command station retries the decoder handshake internally" - that sentence was never measured. | Not assumed in either direction. Hardware stage 4 times reads against values; stage 2/3 count wrong values. |
| Whether the station EVER reports a wrong byte as a value. | Hardware stages 2, 3 and 5. The decision gate (Task 8) sets defaults from the answer. |
| Whether CV251 = 0 on the PIKO is wrong. JMRI documents PIKO CV251 as the **energy buffer** (stay-alive) setting - read-only, default 132, bit 7 = on, bits 0-3 = buffer time (`~/src/JMRI/xml/decoders/piko/cv251-256_v5.1.xml:35`). On a decoder with that definition a 0 is a documented anomaly tied to the very stay-alive this plan suspects, not the ordinary silence-versus-zero ambiguity (`docs/probe-results.md:1489-1493`). But JMRI includes that file only from `Piko_SmartDecoder_XP5.1-G_Sound_v1.17.xml`; the other XP5.1 definitions stop at `cv240-250_v5.1.xml`, so whether it applies depends on the variant on the bench. | Stage 3 repeats it and records CV7 (and stage 2 CV8), with the article number if the operator knows it (`RAILCTL_CONFIRM_ARTICLE`), so the variant is known when CV251 is interpreted. One value seen twice is not proof either, which is why stage 2 uses a KNOWN value. |
| PIKO CV125 on the XP5 - **meaning unverified.** A forum calls it "ACK motor-current strength, 1-32, 0 = 10". JMRI contradicts that for the XP4.1: `~/src/JMRI/xml/decoders/piko/cv124.129_v4.1.xml:57` defines CV125 as "Coupling option 2 / On time - coupling", value x 100 ms, default 10 - the same 10 as the forum's "0 = 10", so the two are easy to mix up. None of JMRI's `Piko_SmartDecoder_XP5.1*.xml` definitions defines CV125 at all. | Read once in stage 3 and recorded as "CV125 (meaning unverified)". Never written by this plan, and no write is proposed until a PIKO XP5 manual establishes what it is (see "Out of scope"). |

## Design decisions

1. **The confirmation is a second read in the same session, separated by a read of a different CV.** Not a re-read straight after: K5 says a quietly failed request can be answered with the stored result, and the stored result of "read CV29" carries CV29's echo and value, so it would "agree" without the decoder being asked again. That hazard is established for the `21 10`-polled Lenz opcodes (`docs/probe-results.md:696-701`); it is NOT measured for the Z21 reply (`23 11`), which arrives unsolicited without a poll (`:585`) and is the encoding this station resolves to in every recorded backup. The spacer is kept on the Z21 path as a precaution, at its cost (one extra read per single confirmed `cv read`, about 1.7 s on the ZIMO bench), not because the hazard was shown there. The rule the code enforces is general - *a confirming read is sent only when the last CV to answer in this session is a different CV* - and when it is not, a spacer is read first: **CV8, or CV7 when CV8 is the one being confirmed** (`CONFIRM_SPACER_CVS = (8, 7)`; read-only and mandatory on every NMRA decoder). A spacer that does not answer means no confirming read is made (`reason: spacer_unanswered`).

2. **A group is confirmed in two passes, not CV by CV.** `service_read_many([a, b, c])` reads a, b, c, then a, b, c again in the same session. The CV before each confirming read is then normally a different one, so no spacer is spent, and **the confirming read is never the first read of the session** - so a session-start artefact, if there is one (I3 is a hypothesis), cannot hit both reads. That is cheap insurance, not a fix for a known mechanism; two passes are chosen mainly because they spend no spacer. Outcomes are delivered during the second pass, in list order, once each.

3. **What a disagreement is:** `CvReadUnconfirmedError`, `code = "cv_read_unconfirmed"`, `details = {"reads": [first, second_or_None], "reason": ...}` with `reason` one of `reads_disagreed`, `second_read_failed`, `spacer_unanswered`, `batch_ended`, and `read_back_disagreed` for a write (decision 6) - an open set, constants in `errors.py`. No majority vote, anywhere: a third read that sides with one of two disagreeing reads turns an unreliable instrument into a fact by counting, and that is the failure this exists to prevent. The rule holds for a write's read-back too (decision 6), where the written value makes a vote look tempting. A batch-ending error (short, busy, dead link) is always reported as itself.

4. **Does a matching second read prove anything if the failure is systematic? No, and the plan does not claim it does.** It catches errors that are intermittent (two independent reads must lose or gain the same acknowledgement in the same bit) and errors tied to session position (decision 2). It does NOT catch an error that is a property of the decoder-station pair for that CV - the same bit misjudged every time - because two reads made the same way agree on the same wrong byte. Only a **known value** catches that class, and only in the bits it exercises: PIKO CV8 = 162 = `1010 0010` tests bits 1, 5 and 7 as set and the other five as clear, never the reverse. That is what the hardware canary (stage 2) is for - and it only works if its expected value comes from outside the instrument: 162 is PIKO's NMRA manufacturer id (`~/src/JMRI/xml/decoderIndex.xml:124`), fixed in the test file, and a CV8 that reads something else consistently is the finding, never a constant to adjust. That is also why a production canary is a follow-up rather than part of this plan: it needs a stored expectation per decoder (the backup's `decoder.manufacturer_id`, the doctor's D9), and two canaries whose bits are complementary to cover every bit in both states.

5. **Off by default, opt-in with `cv read --confirm-reads`.** K4 is a long record with no wrong value on the reference decoder, and confirmation doubles the cost of every read. The type keeps the doubt visible instead: an unconfirmed value is `confirmed: null`, which is "not checked", exactly as `verified: null` is for a write. Three options were weighed, and the hardware test chooses between them (Task 8):
   - **always confirm** - doubles every read on a bench that has never shown a wrong byte;
   - **never confirm unless asked** - this plan's starting point, and it leaves the motivating case unprotected: the operator of 2026-12-03 passed no flag, so a plain `cv read 1,7,29,251` or `backup` on that PIKO would report every value `ok` with `confirmed: null` while the same session showed `61 13` after `61 13`;
   - **confirm on evidence** - any service session that meets a `DecoderNoAckError`, or in which `_retry_once_for_unknown_gap` fires, switches confirmation on for the rest of the invocation and re-reads the CVs it has already read. Expected cost on the ZIMO bench: zero, since K4 shows no `61 13` there in normal operation (to be checked against the recorded runs before it is chosen). **Not built in this plan**, for one concrete reason: `service_read_many` already hands each outcome to `on_result` as it arrives, and `cv read` streams it, so "re-read what was already reported" needs a way to retract or hold a streamed row - a contract change for NDJSON output, not a flag. Task 8 decides between it and full default confirmation, and the follow-up plan designs the retraction if it wins.

6. **A write's read-back is escalated always, at no cost when it agrees - and the escalation never votes.** A single read-back that disagrees with the written value currently becomes `CvVerifyError` - "the decoder did not keep it" - on one read from the instrument in question. After this plan: if that read was not already confirmed, it is re-read with `confirm=True`, and the three reads are judged together:
   - the confirmed re-read **agrees with the first read-back** (99, then 99 and 99, for a write of 145): three reads agree, the decoder holds 99 - `CvVerifyError` as before, `details` unchanged;
   - the confirmed re-read **does not agree with the first read-back** - whether it matches the written value (99, then 145 and 145) or not (99, then 120 and 120): the instrument disagreed with itself on this CV, so whether the decoder kept the value is not established in either direction - `CvReadUnconfirmedError`, `reason: read_back_disagreed`, `details = {"reads": [99, 145, 145], "reason": ..., "wrote": 145}`. Never `verified: true`: two of three reads siding with the written value is the vote decision 3 rules out, and the written value is no tie-breaker - it is exactly the value a stale or echoed result could carry;
   - the confirmation itself fails (disagreeing pair, silent spacer, `61 13`): its own `cv_read_unconfirmed`.
   Every write measured on this bench agreed on its first read-back, so the success path is unchanged. **This does NOT reach `restore`:** restore writes with `verify=False` (`src/railctl/cli/commands/restore.py:768-775`), so `service_write` returns before the read-back, and restore verifies each stage itself with single `cv_read_many` reads (`_verify`) and decides skip-or-write from a single live probe (`restore.py:702`). Both of those are single-read decisions this plan leaves as they are - see "Out of scope". Known limit, recorded not fixed: a read-back that *agrees* is still one read, and a write of 0 is the weakest case, because 0 is the byte a total loss of acknowledgement would produce if the station had no check (I1 says it has one).

7. **Cost.** On the ZIMO bench: a confirmed single `cv read` is three reads plus one session (about 6.4 s against 3.0 s); a confirmed group of eight costs about 1.7 s more per CV (backup: ~185 s -> ~320 s; a 1024-CV sweep: ~39 min -> ~68 min). On the PIKO no read has been timed (an earlier draft's "3-10 s" had no source and is withdrawn); stage 4 measures it, and the stage durations printed by Task 7 assume the ZIMO's ~3 s per single-read invocation until then. `cv read`'s 60 s sweep gate counts two reads per CV when confirming.

8. **Scope.** This plan wires `cv read`, and `cv write`'s own read-back. `backup`, `diff` and `restore` are NOT wired, and therefore do not publish `cv_read_unconfirmed` (Task 2's `_READ_CONFIRMATION_ONLY`): a code a command cannot raise is a branch its caller can never take. `backup` and `diff` are left deliberately: a backup made with confirmation must say so in the file (a `railctl/backup/v1` field the reader tolerates), and that format change is worth making only if Task 8 says confirmation should be the default there. The doctor is unchanged: D5-D7 ask whether an encoding answers, which a misread value does not falsify; D9's identity CVs are the first candidate for the follow-up (six CVs, and `decoder_type` decides the CV144 lock).

## File Structure

```
src/railctl/errors.py                  CvReadUnconfirmedError + five REASON_* constants          (Task 2)
src/railctl/cli/_meta.py               CV_PROGRAMMING_ERRORS gains the class, _READ_CONFIRMATION_ONLY
                                       keeps it off backup/diff/restore (Task 2);
                                       CV_READ_CONFIRM_READS_OPT, on cv read's row (Task 5)
tests/cli/test_backup.py               the backup row's subset claim, less the new code          (Task 2)
src/railctl/station/types.py           CvResult.confirmed                                        (Task 3)
src/railctl/station/programming.py     CONFIRM_SPACER_CVS, read_confirmation, _last_answered_cv,
                                       _reread_in_open_session, _read_many_confirmed (Task 3);
                                       cv_read(confirm=), the write read-back escalation (Task 4)
src/railctl/station/facade.py          Station.set_read_confirmation                             (Task 3)
src/railctl/cli/commands/cv.py         --confirm-reads, rows carry `confirmed`; an unconfirmed
                                       row carries `reads` and `unconfirmed_reason`              (Task 5)
tests/station/test_cv_read_confirmation.py                                          new           (Task 3)
tests/hardware/test_service_read_confirmation.py                                    new           (Task 7)
docs/probe-results.md                  the 2026-12-03 observation (Task 1); the run (Task 8)
CHANGELOG.md                           Unreleased entry                                           (Task 6)
```

## Tasks

### Task 1: Record the 2026-12-03 observation in `docs/probe-results.md`

**Files:** Modify `docs/probe-results.md` (append at the end).

- [ ] **Step 1: Append the section**

Append exactly:

```markdown

## A PIKO XP5 with a stay-alive: service reads failed, then answered, on retry — operator-reported 2026-12-03, bytes NOT captured

A PIKO SmartDecoder XP5 with a stay-alive capacitor on the programming track. Reported by the
operator from a session whose request and reply bytes were not kept, and whose tool and read
spacing were not recorded, so this records what was seen, not what the wire carried:

| CV | first attempt | next attempt |
| --- | --- | --- |
| 1 | `61 13` | a value |
| 7 | `61 13` | a value |
| 29 | `61 13` | a value |
| 251 | **0** | `61 13` |

### What this does NOT establish

That the decoder acknowledges intermittently. A session opened within ~1.5-1.75 s of the
previous close fails wholesale with `61 13` and the same CV then reads later ("The session gap
crosses invocations" above) - the same `61 13`-then-a-value pattern, caused by the station's
timing, not the decoder. Without the tool and the spacing of these reads, that explanation
cannot be excluded.

That 0 was wrong - but it is more suspect than an ordinary zero. JMRI documents PIKO CV251 as
the energy-buffer (stay-alive) setting: read-only, default 132, bit 7 = on, bits 0-3 = buffer
time (`~/src/JMRI/xml/decoders/piko/cv251-256_v5.1.xml:35`). JMRI includes that file only
from the XP5.1-G definition (`Piko_SmartDecoder_XP5.1-G_Sound_v1.17.xml`); the other XP5.1
definitions do not define CV251. So on an XP5.1-G a 0 there is a documented anomaly tied to
the stay-alive itself, and on other variants it is the ordinary silence-versus-zero ambiguity
(see "What is still open" above). Which variant was on the bench was not recorded; the
hardware test records CV7 and CV8 for that reason. What it does establish is that the
same CV, read twice in a row, came back once as a value and once as no acknowledgement - and
that railctl would have reported the first as `ok` with nothing to say it was the only read.
`docs/superpowers/plans/2026-12-03-service-read-confirmation.md` is the plan this opened, and its
hardware test is the measurement this section is waiting for.
```

- [ ] **Step 2: Commit**

```
git add docs/probe-results.md
git commit -m "docs(probe): record service reads failing then answering on a PIKO XP5" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 2: `CvReadUnconfirmedError` and its published code

**Files:**
- Modify: `src/railctl/errors.py` (class and constants immediately after `CvVerifyError`)
- Modify: `src/railctl/cli/_meta.py` (`CV_PROGRAMMING_ERRORS`; `_READ_CONFIRMATION_ONLY` and the `BACKUP_ERRORS`, `RESTORE_ERRORS`, `DIFF_ERRORS` filters)
- Modify: `tests/cli/test_errors.py` (`PUBLISHED_ERROR_CODES`)
- Modify: `tests/cli/test_schema.py` (`test_error_codes_list_exactly_the_exception_tree_plus_the_two_reserved_codes`, and one new test)
- Modify: `tests/cli/test_backup.py` (`test_the_backup_row_publishes_its_safety_facts`)

- [ ] **Step 1: Freeze the new code in the two contract tables**

In `tests/cli/test_errors.py`, `PUBLISHED_ERROR_CODES`, between `"CvOutOfRangeError"` and `"CvVerifyError"`:

```python
    "CvOutOfRangeError": "cv_out_of_range",
    "CvReadUnconfirmedError": "cv_read_unconfirmed",
    "CvVerifyError": "cv_verify",
```

In `tests/cli/test_schema.py`, replace the count assertion at the end of `test_error_codes_list_exactly_the_exception_tree_plus_the_two_reserved_codes`:

```python
    # 42 since port_permission_denied split out of port_busy: the two shared an
    # errno class and nothing else, and port_busy is retryable where a group
    # membership never clears on a retry. 43 since cv_read_unconfirmed: a value
    # two service reads disagreed on is unknown, and no older code says that.
    assert len(published) == 43
```

and directly after that test function, add:

```python


def test_cv_read_unconfirmed_is_published_only_where_it_can_be_raised():
    """`cv read --confirm-reads` and `cv write`'s own read-back can raise it.
    backup and diff never switch confirmation on, and restore writes with
    `verify=False` and checks each stage with single reads of its own - so a
    caller of those three would be branching on a code that never arrives."""
    reach = {
        path: "cv_read_unconfirmed" in command_meta(path).error_codes
        for path in ("cv read", "cv write", "backup", "diff", "restore")
    }
    assert reach == {
        "cv read": True,
        "cv write": True,
        "backup": False,
        "diff": False,
        "restore": False,
    }
```

In `tests/cli/test_backup.py`, `test_the_backup_row_publishes_its_safety_facts`, the subset claim excludes the new code:

```python
    # the exit-code sets are equal and the error-code sets are not. Less
    # `cv_read_unconfirmed`: a backup never switches read confirmation on.
    assert meta.exit_codes == command_meta("cv read").exit_codes
    assert set(command_meta("cv read").error_codes) - {"cv_read_unconfirmed"} < set(
        meta.error_codes
    )
```

- [ ] **Step 2: Run them and see them fail**

```
uv run pytest tests/cli/test_schema.py tests/cli/test_errors.py
```

Expected (measured): **`3 failed, 269 passed`** - `test_error_codes_list_exactly_the_exception_tree_plus_the_two_reserved_codes` and `test_every_published_error_code_is_exactly_what_it_was` because `cv_read_unconfirmed` is in the frozen tables and in no class, and `test_cv_read_unconfirmed_is_published_only_where_it_can_be_raised` because no command publishes it yet. The `test_backup.py` edit passes either way.

- [ ] **Step 3: Add the class**

In `src/railctl/errors.py`, immediately after `class CvVerifyError` (its `code` line is `code: ClassVar[str] = "cv_verify"`):

```python
class CvReadUnconfirmedError(ProgrammingError):
    """A service-mode value was read but not confirmed, so no value is reported.

    Raised only when read confirmation is switched on, or by a write whose
    read-back the instrument could not settle. The first read answered; what
    followed either disagreed with it, failed, or could not be made safely.
    That is UNKNOWN, never a value and never a refusal: a decoder whose
    acknowledgement pulses are intermittent can make a station produce a byte
    the decoder does not hold, and one byte from that instrument is not a
    fact. `details["reads"]` carries every value that was measured, `None` for
    a read that produced none, and `details["reason"]` says which of the
    `REASON_*` cases below it was.
    """

    code: ClassVar[str] = "cv_read_unconfirmed"


#: `CvReadUnconfirmedError.details["reason"]` values, an open set. Declared
#: beside the class for the same reason `REASON_VALUE_OUT_OF_RANGE` is: the
#: raiser (`station/programming.py`) and any reader must not each spell them.
#: The two reads answered with different values.
REASON_READS_DISAGREED: Final[str] = "reads_disagreed"
#: The first read answered; the confirming read raised.
REASON_SECOND_READ_FAILED: Final[str] = "second_read_failed"
#: The spacer read that has to separate the two reads of one CV did not answer,
#: so a second read could have been handed the first one's stored result.
REASON_SPACER_UNANSWERED: Final[str] = "spacer_unanswered"
#: A batch-ending error (a short, a busy station, a dead link) stopped the
#: session before this CV's confirming read was sent.
REASON_BATCH_ENDED: Final[str] = "batch_ended"
#: A write's read-back disagreed with the written value, and the confirmed
#: re-read that followed did not agree with that read-back. The instrument
#: disagreed with itself on this CV; whether the decoder kept the value is
#: not established, in either direction.
REASON_READ_BACK_DISAGREED: Final[str] = "read_back_disagreed"
```

In `src/railctl/cli/_meta.py`, `CV_PROGRAMMING_ERRORS`, after `errors.CvVerifyError,`:

```python
    errors.CvVerifyError,
    errors.CvReadUnconfirmedError,
    errors.CvOutOfRangeError,
```

That line alone would publish the code for every family derived from `CV_READ_ERRORS` - `backup`, `diff` and `restore` included - and none of those three can raise it: `backup` and `diff` never switch confirmation on and never write, and `restore` writes with `verify=False` (`restore.py:768-775`), so the write read-back escalation of Task 4 never runs there. So, directly after the `_SERVICE_ONLY_EXCLUSIONS` assignment:

```python

#: Reachable only where read confirmation is switched on (`cv read
#: --confirm-reads`) or where a write's own read-back runs (`cv write`, which
#: verifies by default). `backup` and `diff` never switch confirmation on and
#: never write; `restore` writes with `verify=False` and verifies each stage
#: with single reads of its own. Publishing the code there would be a branch a
#: caller can never take - wire the command first, then drop it from this set.
_READ_CONFIRMATION_ONLY: Final[frozenset[type[errors.RailctlError]]] = frozenset(
    {errors.CvReadUnconfirmedError}
)
```

and the three families filter it out. `BACKUP_ERRORS`:

```python
BACKUP_ERRORS: Final[ErrorFamily] = (
    *(klass for klass in CV_READ_ERRORS if klass not in _READ_CONFIRMATION_ONLY),
```

`RESTORE_ERRORS`, its first entry:

```python
    *(
        klass
        for klass in CV_WRITE_ERRORS
        if klass not in _SERVICE_ONLY_EXCLUSIONS | _READ_CONFIRMATION_ONLY
    ),
```

`DIFF_ERRORS`, its exclusion set:

```python
        if klass
        not in {
            errors.CvVerifyError,
            *_SERVICE_ONLY_EXCLUSIONS,
            *_READ_CONFIRMATION_ONLY,
            *CONFIRM_ERRORS,
        }
```

(That is the shape `ruff format` gives it; run `uv run ruff format src/railctl/cli/_meta.py` if yours differs.)

- [ ] **Step 4: Run, lint, see the whole suite green**

```
uv run pytest tests/cli/test_schema.py tests/cli/test_errors.py
uv run ruff check . && uv run ruff format --check .
uv run pytest
```

Expected (measured): the two files pass, `272 passed`; the suite reports **`3254 passed, 2 skipped, 30 deselected`** (one new test function; two existing tables and one assertion changed).

- [ ] **Step 5: Commit**

```
git add src/railctl/errors.py src/railctl/cli/_meta.py tests/cli/test_errors.py tests/cli/test_schema.py tests/cli/test_backup.py
git commit -m "feat(errors): add cv_read_unconfirmed for a service read two reads disagree on" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

- [ ] **Step 6: Prove it alive (after the commit)**

In `BACKUP_ERRORS`, `*(klass for klass in CV_READ_ERRORS if klass not in _READ_CONFIRMATION_ONLY),` -> `*CV_READ_ERRORS,`; run only `tests/cli/test_schema.py`: **`1 failed, 212 passed`** (measured). Restore with `git checkout -- src/railctl/cli/_meta.py`, then `PYTHONDONTWRITEBYTECODE=1 uv run pytest` once.

---

### Task 3: Confirmed service reads in `CvProgrammer`

**Files:**
- Modify: `src/railctl/station/types.py` (`CvResult.confirmed`)
- Modify: `src/railctl/station/programming.py`
- Modify: `src/railctl/station/facade.py`
- Create: `tests/station/test_cv_read_confirmation.py`

(An earlier draft added a `cv.read_retracted` event here for Task 4. The review removed it: a write read-back that a confirmed re-read contradicts is now `cv_read_unconfirmed`, not a verified write with a warning, so nothing emits it. `EVENT_NAMES` and `tests/station/test_types.py` are untouched.)

- [ ] **Step 1: Write the failing tests**

Create `tests/station/test_cv_read_confirmation.py`:

```python
"""Service-mode read confirmation: a second read of the same CV, in the same
session, separated from the first by a read of another CV.

Every test scripts the WHOLE session - the power-before status, each read
telegram in the order it must go out, and the one exit - so the proof of what
was sent is the script being consumed exactly: `FakeTransport` raises on any
telegram nobody scripted. `await_result` is stubbed with a queue of answers,
because this file is about which reads are made and how their values are
compared, not about polling, which tests/station/test_cv_service_mode.py owns.
"""

from __future__ import annotations

import pytest

from railctl.errors import (
    REASON_BATCH_ENDED,
    REASON_READS_DISAGREED,
    REASON_SECOND_READ_FAILED,
    REASON_SPACER_UNANSWERED,
    CvReadUnconfirmedError,
    DecoderNoAckError,
    ShortCircuitError,
)
from railctl.station.capabilities import Capabilities
from railctl.station.programming import CONFIRM_SPACER_CVS
from railctl.xbus.codec import encode
from railctl.xbus.commands import cmd_station_status, cmd_track_power_on, cmd_z21_cv_read
from railctl.xbus.replies import CvValue, NoAck, ShortCircuit

STATUS_REQUEST = cmd_station_status()
STATUS_POWER_ON = encode(0x62, 0x22, 0x00)
ACK = encode(0x01, 0x04)


def _bench(bench_factory, *, confirmation: bool):
    bench = bench_factory(
        capabilities=Capabilities.unknown("bench").with_learned(z21_cv_opcodes=True)
    )
    # Known history: a first-session 61 13 would otherwise be retried once,
    # and these tests pin what ONE session sends.
    bench.station.programmer._session_history_unknown = False
    bench.station.programmer.read_confirmation = confirmation
    return bench


def _script_session(bench, cvs: list[int]) -> None:
    """One session: the power-before status, one read telegram per entry of
    `cvs` in order, and exactly one exit."""
    bench.expect(STATUS_REQUEST, reply=STATUS_POWER_ON)
    for cv in cvs:
        bench.expect(cmd_z21_cv_read(cv), reply=ACK)
    bench.expect(cmd_track_power_on(), reply=ACK)
    bench.expect(STATUS_REQUEST, reply=STATUS_POWER_ON)


def _answer(bench, monkeypatch, answers: list[object]) -> None:
    """`await_result` returns these in order: an int is a value for whichever
    CV the matcher asks about, anything else is returned as the reply."""
    queue = list(answers)

    def fake_await_result(matcher, **kwargs):
        answer = queue.pop(0)
        if isinstance(answer, int):
            return CvValue(raw_cv=matcher.cv, value=answer, ident=0x14, z21_form=True)
        return answer

    monkeypatch.setattr(bench.station.programmer, "await_result", fake_await_result)


def test_the_spacer_is_cv8_and_cv7_stands_in_when_cv8_is_the_one_confirmed():
    assert CONFIRM_SPACER_CVS == (8, 7)


def test_confirmation_is_off_by_default(bench_factory):
    """No wrong value has been measured on the reference bench, and a
    confirmation doubles the cost of every read: it is asked for, not assumed."""
    bench = bench_factory()
    assert bench.station.programmer.read_confirmation is False


def test_an_unconfirmed_read_sends_one_telegram_and_reports_confirmed_none(
    bench_factory, monkeypatch
):
    bench = _bench(bench_factory, confirmation=False)
    _script_session(bench, [29])
    _answer(bench, monkeypatch, [14])

    result = bench.station.programmer.service_read(29)

    assert result.value == 14
    assert result.confirmed is None
    assert bench.transport.script_pending == []


def test_a_confirmed_single_read_is_read_spacer_read_in_one_session(bench_factory, monkeypatch):
    """CV29, then CV8, then CV29 again - and one exit. Reading CV29 twice in
    a row would let a quietly failed second request be answered with the
    first read's stored result, which carries CV29's number and value and
    would "agree" without the decoder being asked again."""
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [29, 8, 29])
    _answer(bench, monkeypatch, [14, 145, 14])

    result = bench.station.programmer.service_read(29)

    assert result.value == 14
    assert result.confirmed is True
    assert bench.transport.script_pending == []


def test_confirming_cv8_itself_uses_cv7_as_the_spacer(bench_factory, monkeypatch):
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [8, 7, 8])
    _answer(bench, monkeypatch, [145, 5, 145])

    assert bench.station.programmer.service_read(8).confirmed is True
    assert bench.transport.script_pending == []


def test_confirm_true_overrides_the_switch_for_one_call(bench_factory, monkeypatch):
    bench = _bench(bench_factory, confirmation=False)
    _script_session(bench, [29, 8, 29])
    _answer(bench, monkeypatch, [14, 145, 14])

    assert bench.station.programmer.service_read(29, confirm=True).confirmed is True


def test_two_reads_that_disagree_report_no_value(bench_factory, monkeypatch):
    """The case this exists for: 0 once, 14 the next time. Neither is
    reported, both are kept in the error, and the session still closes."""
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [29, 8, 29])
    _answer(bench, monkeypatch, [0, 145, 14])

    with pytest.raises(CvReadUnconfirmedError) as caught:
        bench.station.programmer.service_read(29)

    assert caught.value.cv == 29
    assert caught.value.details == {"reads": [0, 14], "reason": REASON_READS_DISAGREED}
    assert bench.transport.script_pending == []


def test_a_confirming_read_that_fails_leaves_the_value_unknown(bench_factory, monkeypatch):
    """The first read answered and the second said 61 13. Not a value, and
    not a no-ack either - the decoder DID answer once."""
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [29, 8, 29])
    _answer(bench, monkeypatch, [14, 145, NoAck()])

    with pytest.raises(CvReadUnconfirmedError) as caught:
        bench.station.programmer.service_read(29)

    assert caught.value.details == {
        "reads": [14, None],
        "reason": REASON_SECOND_READ_FAILED,
        "second_error": DecoderNoAckError.code,
    }
    assert isinstance(caught.value.__cause__, DecoderNoAckError)


def test_a_silent_spacer_means_the_second_read_is_never_sent(bench_factory, monkeypatch):
    """Without the spacer's answer the stored result could still be the first
    read's, so a second read proves nothing - and is not made. The script
    holds no second CV29 telegram: sending one fails the test."""
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [29, 8])
    _answer(bench, monkeypatch, [14, NoAck()])

    with pytest.raises(CvReadUnconfirmedError) as caught:
        bench.station.programmer.service_read(29)

    assert caught.value.details == {
        "reads": [14, None],
        "reason": REASON_SPACER_UNANSWERED,
        "spacer_cv": 8,
        "spacer_error": DecoderNoAckError.code,
    }
    assert bench.transport.script_pending == []


def test_a_short_circuit_during_confirmation_is_the_short_circuit(bench_factory, monkeypatch):
    """A batch-ending condition is reported as itself, never folded into
    "unconfirmed": a shorted track is the fact the operator must act on."""
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [29, 8, 29])
    _answer(bench, monkeypatch, [14, 145, ShortCircuit()])

    with pytest.raises(ShortCircuitError):
        bench.station.programmer.service_read(29)


def test_a_confirmed_group_is_read_twice_in_order_with_no_spacer(bench_factory, monkeypatch):
    """7, 8, 250, then 7, 8, 250 - the read before each confirming read is
    already a different CV, so no spacer is spent. One session."""
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [7, 8, 250, 7, 8, 250])
    _answer(bench, monkeypatch, [5, 145, 6, 5, 145, 6])

    outcomes = bench.station.programmer.service_read_many([7, 8, 250])

    assert [outcome.result.value for outcome in outcomes] == [5, 145, 6]
    assert all(outcome.result.confirmed is True for outcome in outcomes)
    assert bench.transport.script_pending == []


def test_one_disagreement_in_a_group_fails_that_cv_only(bench_factory, monkeypatch):
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [7, 8, 250, 7, 8, 250])
    _answer(bench, monkeypatch, [5, 145, 6, 5, 0, 6])

    outcomes = bench.station.programmer.service_read_many([7, 8, 250])

    assert outcomes[0].result.confirmed is True
    assert outcomes[1].result is None
    assert isinstance(outcomes[1].error, CvReadUnconfirmedError)
    assert outcomes[1].error.details["reads"] == [145, 0]
    assert outcomes[2].result.confirmed is True


def test_a_spacer_is_read_when_the_cv_before_the_confirming_read_failed(bench_factory, monkeypatch):
    """[7, 8] where CV8 fails in the first pass: the last CV to ANSWER is CV7,
    so its confirming read needs a spacer first - CV8 again, which answers
    this time. CV8's own row keeps its first-pass failure."""
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [7, 8, 8, 7])
    _answer(bench, monkeypatch, [5, NoAck(), 145, 5])

    outcomes = bench.station.programmer.service_read_many([7, 8])

    assert outcomes[0].result.confirmed is True
    assert isinstance(outcomes[1].error, DecoderNoAckError)
    assert bench.transport.script_pending == []


def test_a_short_in_the_first_pass_ends_the_batch_and_names_what_it_cost(
    bench_factory, monkeypatch
):
    """CV7 answered once, CV8 met a short, CV250 was never tried. CV7 is not
    a value (it was never confirmed) and not silence either (it answered):
    `batch_ended`. No confirming read goes out onto a shorted track."""
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [7, 8])
    _answer(bench, monkeypatch, [5, ShortCircuit()])

    outcomes = bench.station.programmer.service_read_many([7, 8, 250])

    assert isinstance(outcomes[0].error, CvReadUnconfirmedError)
    assert outcomes[0].error.details == {
        "reads": [5, None],
        "reason": REASON_BATCH_ENDED,
        "batch_error": ShortCircuitError.code,
    }
    assert isinstance(outcomes[1].error, ShortCircuitError)
    assert outcomes[2].result is None and outcomes[2].error is None
    assert bench.transport.script_pending == []


def test_outcomes_reach_on_result_once_each_in_list_order(bench_factory, monkeypatch):
    bench = _bench(bench_factory, confirmation=True)
    _script_session(bench, [7, 8, 7, 8])
    _answer(bench, monkeypatch, [5, 145, 5, 145])
    seen: list[int] = []

    bench.station.programmer.service_read_many(
        [7, 8], on_result=lambda outcome: seen.append(outcome.spec.cv)
    )

    assert seen == [7, 8]


def test_the_station_switch_reaches_the_programmer(bench):
    bench.station.set_read_confirmation(True)
    assert bench.station.programmer.read_confirmation is True
    bench.station.set_read_confirmation(False)
    assert bench.station.programmer.read_confirmation is False
```

- [ ] **Step 2: Run and see it fail**

```
uv run pytest tests/station/test_cv_read_confirmation.py
```

Expected: a collection error, not a test failure - `ERROR collecting tests/station/test_cv_read_confirmation.py`, `ImportError: cannot import name 'CONFIRM_SPACER_CVS' from 'railctl.station.programming'`, then `Interrupted: 1 error during collection`. No test in the file runs.

- [ ] **Step 3: `CvResult.confirmed`**

In `src/railctl/station/types.py`, `CvResult`, after the `page_restore` field:

```python
    #: read only: `True` = a second service-mode read of the same CV, in the
    #: same session and separated from the first by a read of another CV,
    #: returned the same byte. `None` = read once, not checked - the default,
    #: and always the case for a write and for a POM read. Never `False`: two
    #: reads that disagree raise `CvReadUnconfirmedError` instead of returning,
    #: so `False` would hand back a value nobody could trust.
    confirmed: bool | None = None
```

- [ ] **Step 4: The programmer**

In `src/railctl/station/programming.py`:

(a) Extend the `railctl.errors` import:

```python
from railctl.errors import (
    REASON_BATCH_ENDED,
    REASON_READS_DISAGREED,
    REASON_SECOND_READ_FAILED,
    REASON_SPACER_UNANSWERED,
    AbortedError,
    CvOutOfRangeError,
    CvReadUnconfirmedError,
    CvVerifyError,
```

(b) Add `"CONFIRM_SPACER_CVS",` as the first entry of `__all__`.

(c) Immediately after `_REGISTER_COLLISION_MAX: Final[int] = 8  # registers 1..8 collide with CV1..8`:

```python
#: The CV read BETWEEN two reads of the same CV when nothing else in the
#: session answered in between: CV8 (manufacturer id), or CV7 (version) when
#: the CV being confirmed is CV8 itself. Both are read-only and mandatory on
#: every NMRA decoder, so reading them changes nothing and should answer.
#:
#: Why a spacer at all: `21 10` asks the station for its STORED result
#: (docs/probe-results.md, "Stale-result hazard"), and a request that fails
#: quietly can be answered with the previous operation's result. If the
#: previous operation was the first read of the same CV, that stale answer
#: carries the right CV number and the first read's value - a second read
#: that "agrees" without the decoder having been asked again. With a
#: different CV answered in between, a stale answer carries that CV's number
#: and value instead, which the matcher or the comparison will not accept.
CONFIRM_SPACER_CVS: Final[tuple[int, int]] = (8, 7)
```

(d) In `CvProgrammer.__init__`, after `self._session_answered = False`:

```python
        # The CV whose read last produced a value inside the session that is
        # open right now, or None. A confirming read is only sent when this is
        # a DIFFERENT CV - see `CONFIRM_SPACER_CVS`. Cleared with
        # `_session_answered`, because a stored result is a session-scoped
        # hazard only as far as this code can show.
        self._last_answered_cv: int | None = None
        # Whether every service-mode read is confirmed by a second read of the
        # same CV in the same session. Off by default: no wrong value has been
        # measured on the reference bench (docs/probe-results.md), and a
        # confirmation doubles the cost of every read. Switched on per
        # invocation through `Station.set_read_confirmation`, and read by
        # `_read_in_open_session`'s callers - so every service read path,
        # including the internal ones a command never names (CV31/CV32 page
        # reads, a write's read-back), follows the same switch.
        self.read_confirmation = False
```

(e) In `exit_service_mode`'s `finally`, after `self._session_answered = False`:

```python
            self._last_answered_cv = None
```

(f) `service_read`'s signature becomes

```python
    def service_read(
        self,
        cv: int,
        *,
        page: CvPage | None = None,
        page_selected: bool = False,
        confirm: bool | None = None,
    ) -> CvResult:
```

append to its docstring, as a last paragraph:

```python
        `confirm` overrides `read_confirmation` for this one call; `None`
        follows it. Confirmed, the CV is read, then a spacer CV, then the CV
        again, all inside this one session - see `_reread_in_open_session`.
```

and replace the start of its body, up to the `finally:` line, with:

```python
        confirmed = self.read_confirmation if confirm is None else confirm

        def attempt() -> CvResult:
            before = self._station.status()
            try:
                first = self._read_in_open_session(cv, page=page, page_selected=page_selected)
                if not confirmed:
                    return first
                return self._reread_in_open_session(cv, first)
            finally:
```

(g) In `service_read_many`, the first statements inside its `try:` become:

```python
        try:
            if self.read_confirmation:
                self._read_many_confirmed(cvs, record)
                return outcomes
            for cv in cvs:
```

(h) At the end of `_read_in_open_session`, after `self._session_answered = True`:

```python
        self._last_answered_cv = cv
        return result
```

and directly after `_read_in_open_session`, add the two methods:

```python
    def _reread_in_open_session(self, cv: int, first: CvResult) -> CvResult:
        """Read `cv` a second time in the session `first` answered in.

        Returns `first` with `confirmed=True` when the two bytes agree, and
        raises `CvReadUnconfirmedError` for every other ending: the bytes
        differ, the second read fails, or the spacer it needs does not answer.
        A batch-ending error is re-raised as itself, because it says something
        about the track and the station that no later CV can get past.

        If the last CV to answer in this session is `cv` itself, a spacer CV
        (`CONFIRM_SPACER_CVS`) is read first, so the station's stored result
        belongs to another CV before the second request goes out. The spacer's
        value is not reported and not compared with anything.

        What agreement does NOT show: that the byte is right when the error
        is systematic. Two reads made the same way, in the same session, can
        lose the same acknowledgement twice; this catches an instrument that
        is wrong intermittently, not one that is wrong consistently. The
        hardware test in docs/superpowers/plans/2026-12-03-service-read-
        confirmation.md exists to find out which kind this bench has.
        """
        if self._last_answered_cv == cv:
            spacer = CONFIRM_SPACER_CVS[1] if cv == CONFIRM_SPACER_CVS[0] else CONFIRM_SPACER_CVS[0]
            try:
                self._read_in_open_session(spacer)
            except BATCH_ENDING_ERRORS:
                raise
            except RailctlError as exc:
                raise CvReadUnconfirmedError(
                    f"CV{cv} read {first.value}, but the spacer read of CV{spacer} that "
                    f"has to come before a second read did not answer "
                    f"({exc.code}), so the value is not confirmed",
                    cv=cv,
                    details={
                        "reads": [first.value, None],
                        "reason": REASON_SPACER_UNANSWERED,
                        "spacer_cv": spacer,
                        "spacer_error": exc.code,
                    },
                ) from exc
        try:
            second = self._read_in_open_session(cv)
        except BATCH_ENDING_ERRORS:
            raise
        except RailctlError as exc:
            raise CvReadUnconfirmedError(
                f"CV{cv} read {first.value}, and the confirming read failed ({exc.code}), "
                f"so the value is not confirmed",
                cv=cv,
                details={
                    "reads": [first.value, None],
                    "reason": REASON_SECOND_READ_FAILED,
                    "second_error": exc.code,
                },
            ) from exc
        if second.value != first.value:
            raise CvReadUnconfirmedError(
                f"CV{cv} read {first.value} and then {second.value} in the same session; "
                f"neither value is reported",
                cv=cv,
                details={"reads": [first.value, second.value], "reason": REASON_READS_DISAGREED},
            )
        return replace(first, confirmed=True, elapsed=first.elapsed + second.elapsed)

    def _read_many_confirmed(
        self, cvs: Sequence[int], record: Callable[[CvReadOutcome], None]
    ) -> None:
        """`service_read_many`'s body when `read_confirmation` is on.

        Two passes over the same CVs, inside the one session the caller opened
        and will close: every CV is read once, then every CV that answered is
        read again, in the same order. Reading the group twice rather than each
        CV twice in a row means the read before a confirming read is normally a
        different CV, so no spacer is spent on it; `_reread_in_open_session`
        still adds one when it is not (a group of one, or a CV whose neighbours
        all failed).

        Outcomes are recorded during the SECOND pass, in list order, once
        each - a value is not an outcome until it is confirmed. A CV the first
        pass could not read keeps that first error. A batch-ending error in
        either pass is recorded on the CV it met; every CV after it that had
        no value yet is not attempted (both fields `None`), and every CV
        that had a value but no confirming read is `CvReadUnconfirmedError`
        with `reason="batch_ended"` - it was measured once, which is not
        nothing and is not a confirmed value either.
        """
        first_pass: list[CvResult | RailctlError] = []
        ended: RailctlError | None = None
        for cv in cvs:
            try:
                first_pass.append(self._read_in_open_session(cv))
            except BATCH_ENDING_ERRORS as exc:
                first_pass.append(exc)
                ended = exc
                break
            except RailctlError as exc:
                first_pass.append(exc)
        for index, cv in enumerate(cvs):
            spec = CvSpec(cv=cv)
            if index >= len(first_pass):
                record(CvReadOutcome(spec=spec, result=None, error=None))
                continue
            first = first_pass[index]
            if isinstance(first, RailctlError):
                record(CvReadOutcome(spec=spec, result=None, error=first))
                continue
            if ended is not None:
                unconfirmed = CvReadUnconfirmedError(
                    f"CV{cv} read {first.value}, but the session ended ({ended.code}) "
                    f"before the confirming read, so the value is not confirmed",
                    cv=cv,
                    details={
                        "reads": [first.value, None],
                        "reason": REASON_BATCH_ENDED,
                        "batch_error": ended.code,
                    },
                )
                record(CvReadOutcome(spec=spec, result=None, error=unconfirmed))
                continue
            try:
                confirmed = self._reread_in_open_session(cv, first)
            except BATCH_ENDING_ERRORS as exc:
                ended = exc
                record(CvReadOutcome(spec=spec, result=None, error=exc))
            except RailctlError as exc:
                record(CvReadOutcome(spec=spec, result=None, error=exc))
            else:
                record(CvReadOutcome(spec=spec, result=confirmed, error=None))
```

`_read_chunk_in_one_session` needs no change: it already stops the batch on any outcome whose error is a `BATCH_ENDING_ERRORS` member, and `_read_specs_in_service_sessions`' first singleton read goes through `service_read`, which follows the switch.

- [ ] **Step 5: The facade**

In `src/railctl/station/facade.py`, directly under `# -- CV programming ---...`, before `def cv_read(` - on `main` the comment is followed by `def cv_read(` with no blank line, so the snippet ends with ONE blank line that separates it from `def cv_read(` (without it, Step 6's `ruff format --check .` reports `facade.py` as "would be reformatted"):

```python
    def set_read_confirmation(self, enabled: bool) -> None:
        """Confirm every service-mode read from here on with a second read of
        the same CV (`CvProgrammer.read_confirmation`). Per Station, so per
        CLI invocation: nothing persists it, and a run that did not ask for
        it reads each CV once, as before."""
        with self._lock:
            self.programmer.read_confirmation = enabled

```

- [ ] **Step 6: Run, lint, suite**

```
uv run pytest tests/station/test_cv_read_confirmation.py
uv run ruff check . && uv run ruff format --check .
uv run pytest
```

Expected: `test_cv_read_confirmation.py` reports **`31 passed`** (15 fixture-taking functions run twice, one plain; measured); the suite **`3285 passed, 2 skipped, 30 deselected`** **(computed)**: 3254 after Task 2 + 31. (The pre-review figure was also 3285, as 3253 + 31 + one `test_format_modes.py` case for the event this revision drops.)

- [ ] **Step 7: Commit**

```
git add src/railctl/station tests/station
git commit -m "feat(station): confirm a service read with a second read in the same session" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

- [ ] **Step 8: Prove the tests alive (after the commit)**

Each mutation below: make it, run ONLY `tests/station/test_cv_read_confirmation.py`, record the result, restore with `git checkout -- src/railctl/station/programming.py`. Measured on the scratch run:

| mutation in `programming.py` | expected |
| --- | --- |
| `if self._last_answered_cv == cv:` -> `if False:` (no spacer, ever) | `16 failed, 15 passed` |
| in `service_read`'s `attempt`, `return self._reread_in_open_session(cv, first)` -> `return first` | `14 failed, 17 passed` |
| `self._last_answered_cv = cv` (end of `_read_in_open_session`) -> `pass` | `16 failed, 15 passed` |
| `self._last_answered_cv = None` (in `exit_service_mode`'s `finally`) -> `pass` | **`31 passed` - an equivalent mutant, record it as such.** Every confirming read is preceded by its own CV's first read in the same session, which sets the field, so the value left over from a closed session is always overwritten before it is read. The line stays as hygiene for a future caller of `_reread_in_open_session`; it is not evidence of anything today. |

Then once: `PYTHONDONTWRITEBYTECODE=1 uv run pytest` -> `3285 passed, 2 skipped, 30 deselected` **(computed)**.

---

### Task 4: `cv_read(confirm=)` and the write read-back escalation

**Files:**
- Modify: `src/railctl/station/programming.py` (`cv_read`, `service_write`)
- Modify: `tests/station/test_cv_service_mode.py` (one stub signature)
- Modify: `tests/station/test_cv_write.py`

- [ ] **Step 1: Write the failing tests**

In `tests/station/test_cv_write.py`, add `from dataclasses import replace` after `from __future__ import annotations`; in the `railctl.errors` import, `REASON_READ_BACK_DISAGREED,` as its first entry (ruff's isort puts constants first) and `CvReadUnconfirmedError,` after `CvOutOfRangeError,`.

Replace the body of `test_service_write_raises_cv_verify_error_when_the_read_back_disagrees_with_the_echo` from `monkeypatch.setattr(programmer, "exit_service_mode", lambda **_: None)` to its end with:

```python
    monkeypatch.setattr(programmer, "exit_service_mode", lambda **_: None)
    confirms: list[bool | None] = []

    def fake_cv_read(cv, *, address=None, mode=ProgMode.AUTO, page=None, confirm=None):
        # Since read confirmation: one unconfirmed read is not enough to call a
        # write failed, so the mismatch is asked again, confirmed - and only a
        # confirmed 99, agreeing with the first read-back, makes this a
        # CvVerifyError: three reads, one value.
        confirms.append(confirm)
        return replace(make_cv_result(cv=cv, value=99, mode=mode), confirmed=confirm)

    monkeypatch.setattr(programmer, "cv_read", fake_cv_read)
    with pytest.raises(CvVerifyError) as caught:
        programmer.service_write(8, 145, verify=True)
    assert confirms == [None, True]
    assert caught.value.cv == 8
    assert "145" in str(caught.value) and "99" in str(caught.value)
    assert caught.value.details == {"wrote": 145, "read_back": 99}


def _echo_confirmed_write(bench_factory, monkeypatch, reads):
    """A service write the station confirms only by its echo, so the read-back
    runs; `reads` is what each `cv_read` call returns, in order, or raises."""
    from railctl.xbus.replies import CvValue

    bench = bench_factory(capabilities=make_capabilities(z21_cv_opcodes=True))
    programmer = bench.station.programmer
    bench.expect(cmd_station_status(), reply=STATUS_POWERED)
    bench.expect(cmd_z21_cv_write(8, 145), reply=ACK)
    monkeypatch.setattr(
        programmer,
        "await_result",
        lambda *a, **k: CvValue(raw_cv=8, value=145, ident=0x14, z21_form=True),
    )
    monkeypatch.setattr(programmer, "exit_service_mode", lambda **_: None)
    calls: list[bool | None] = []
    queue = list(reads)

    def fake_cv_read(cv, *, address=None, mode=ProgMode.AUTO, page=None, confirm=None):
        calls.append(confirm)
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(programmer, "cv_read", fake_cv_read)
    return bench, programmer, calls


@pytest.mark.parametrize("confirmed_value", [145, 120])
def test_a_read_back_a_confirmed_reread_contradicts_is_unknown_not_a_vote(
    bench_factory, monkeypatch, confirmed_value
):
    """One read-back of 99 after writing 145, then a CONFIRMED read of another
    value. The instrument disagreed with itself on this CV, so whether the
    decoder kept 145 is not established - in either direction. With 145, two
    of three reads siding with the written value is a vote (plan decision 3),
    and the written value is no tie-breaker: it is exactly what a stale or
    echoed result could carry. Never `verified: true`, never `cv_verify`."""
    first = make_cv_result(cv=8, value=99, mode=ProgMode.SERVICE)
    again = replace(
        make_cv_result(cv=8, value=confirmed_value, mode=ProgMode.SERVICE), confirmed=True
    )
    _, programmer, calls = _echo_confirmed_write(bench_factory, monkeypatch, [first, again])

    with pytest.raises(CvReadUnconfirmedError) as caught:
        programmer.service_write(8, 145, verify=True)

    assert calls == [None, True]
    assert caught.value.cv == 8
    assert caught.value.details == {
        "reads": [99, confirmed_value, confirmed_value],
        "reason": REASON_READ_BACK_DISAGREED,
        "wrote": 145,
    }


def test_a_read_back_whose_confirmation_fails_is_unknown_not_a_failed_write(
    bench_factory, monkeypatch
):
    """A mismatch the confirmed re-read cannot settle is UNKNOWN. Raising
    CvVerifyError here would say the decoder did not keep the value, on the
    word of one read nobody could repeat."""
    first = make_cv_result(cv=8, value=99, mode=ProgMode.SERVICE)
    unconfirmed = CvReadUnconfirmedError("x", cv=8, details={"reads": [99, 145]})
    _, programmer, calls = _echo_confirmed_write(bench_factory, monkeypatch, [first, unconfirmed])

    with pytest.raises(CvReadUnconfirmedError):
        programmer.service_write(8, 145, verify=True)
    assert calls == [None, True]


def test_a_read_back_that_was_already_confirmed_fails_the_write_at_once(bench_factory, monkeypatch):
    """With read confirmation on, the read-back is already two agreeing reads;
    asking a third time would only pay for the same answer."""
    confirmed = replace(make_cv_result(cv=8, value=99, mode=ProgMode.SERVICE), confirmed=True)
    _, programmer, calls = _echo_confirmed_write(bench_factory, monkeypatch, [confirmed])

    with pytest.raises(CvVerifyError):
        programmer.service_write(8, 145, verify=True)
    assert calls == [None]
```

In `tests/station/test_cv_service_mode.py`, `test_cv_read_uses_service_mode_when_the_resolved_mode_is_service`, the `service_read` stub gains the new keyword:

```python
        lambda cv, *, page=None, page_selected=False, confirm=None: "SERVICE-RESULT",
```

- [ ] **Step 2: Run and see it fail**

```
uv run pytest tests/station/test_cv_write.py
```

Expected: FAIL - the rewritten mismatch test with `assert confirms == [None, True]` (`[None]` today: one read and an immediate `CvVerifyError`), both cases of the contradicted-read-back test and the unconfirmed test with `CvVerifyError` instead of `CvReadUnconfirmedError`. The "already confirmed" test passes before the change: it pins that the guard does not ask a third time. **(computed)** four failing cases - the rewritten test, two parametrized cases, the unconfirmed test - so `8 failed` if each runs in both envelopes.

- [ ] **Step 3: Implement**

Add `REASON_READ_BACK_DISAGREED,` to the `railctl.errors` import, between `REASON_BATCH_ENDED,` and `REASON_READS_DISAGREED,` (Task 3 left it out because nothing used it yet, and ruff would have flagged it).

In `cv_read`, add the keyword after `page_selected: bool = False,`:

```python
        confirm: bool | None = None,
```

open its docstring's body with:

```python
        `confirm` reaches `service_read` only: a POM read is never confirmed
        (on this bench it returns nothing at all, docs/probe-results.md R1),
        and its result keeps `confirmed=None`.
```

and pass it on:

```python
            return self.service_read(cv, page=page, page_selected=page_selected, confirm=confirm)
```

In `service_write`, replace

```python
        if echo_confirmed_only:
            read = self.cv_read(cv, address=None, mode=ProgMode.SERVICE)
            if read.value != value:
```

with

```python
        if echo_confirmed_only:
            read = self.cv_read(cv, address=None, mode=ProgMode.SERVICE)
            if read.value != value and read.confirmed is not True:
                # One unconfirmed read against the write is one byte from an
                # instrument that can be wrong. Calling the write failed on it
                # would record a mismatch nobody established - so ask again,
                # confirmed, before deciding. Costs nothing when the read-back
                # agrees. The one disagreement recorded on this bench was a
                # real refusal (CV32=0, docs/probe-results.md, "The ZIMO index
                # bank rests at 0:1 and will not leave it"): it now costs the
                # confirmed re-read and still ends in `cv_verify`.
                first_read_back = read.value
                read = self.cv_read(cv, address=None, mode=ProgMode.SERVICE, confirm=True)
                if read.value != first_read_back:
                    # The instrument disagreed with itself on this CV. Siding
                    # with the confirmed pair - least of all because it matches
                    # what was written - would be a vote, and the written value
                    # is exactly what a stale or echoed result could carry.
                    raise CvReadUnconfirmedError(
                        f"CV{cv} was written {value}; the read-back said "
                        f"{first_read_back} and a confirmed re-read then said "
                        f"{read.value} twice, so whether the decoder kept {value} "
                        f"is not established",
                        cv=cv,
                        details={
                            "reads": [first_read_back, read.value, read.value],
                            "reason": REASON_READ_BACK_DISAGREED,
                            "wrote": value,
                        },
                    )
            if read.value != value:
```

The `CvVerifyError` that follows is untouched, `details` included: a caller keyed on `{"wrote", "read_back"}` sees the same shape, now backed by three reads of one value. A confirmation that itself fails raises its own `CvReadUnconfirmedError` out of `cv_read` and is not caught here.

- [ ] **Step 4: Run, lint, suite**

```
uv run pytest tests/station/test_cv_write.py tests/station/test_cv_service_mode.py
uv run ruff check . && uv run ruff format --check .
uv run pytest
```

Expected: both files pass; the suite **`3293 passed, 2 skipped, 30 deselected`** **(computed)**: +8 - four new cases (one function parametrized twice, two plain functions), each run in both envelopes.

- [ ] **Step 5: Commit**

```
git add src/railctl/station/programming.py tests/station
git commit -m "fix(station): re-read a disagreeing write read-back, confirmed, before failing the write" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

- [ ] **Step 6: Prove it alive (after the commit)**

| mutation in `programming.py` | run | expected |
| --- | --- | --- |
| `if read.value != value and read.confirmed is not True:` -> `if read.value != value:` | `tests/station/test_cv_write.py` | **`2 failed, 218 passed`** **(computed** from the measured `2 failed, 216 passed` plus the two new cases**)** - the "already confirmed" test, both envelopes |
| `if read.value != first_read_back:` -> `if False:` (the vote comes back) | `tests/station/test_cv_write.py` | **`4 failed, 216 passed`** **(computed)** - both parametrized cases, both envelopes: 145 becomes `verified: true`, 120 becomes `cv_verify` |

Restore each with `git checkout -- src/railctl/station/programming.py`, then `PYTHONDONTWRITEBYTECODE=1 uv run pytest` once.

---

### Task 5: `cv read --confirm-reads`

**Files:**
- Modify: `src/railctl/cli/_meta.py` (`CV_READ_CONFIRM_READS_OPT`, `_CV_READ.options`)
- Modify: `src/railctl/cli/commands/cv.py`
- Modify: `tests/cli/test_cv.py`

- [ ] **Step 1: Write the failing tests**

In `tests/cli/test_cv.py`:

(a) In the `railctl.errors` import, `REASON_READS_DISAGREED,` as its first entry and `CvReadUnconfirmedError,` after `CvOutOfRangeError,`.

(b) `FakeCvStation.__init__`, after `self.on_event: object | None = None`:

```python
        #: Every `set_read_confirmation` call, in order. The real switch lives
        #: on the programmer; here it decides what `confirmed` reads report.
        self.read_confirmation_calls: list[bool] = []
```

and after its `version` method:

```python
    def set_read_confirmation(self, enabled: bool) -> None:
        self.read_confirmation_calls.append(enabled)

    def _confirmed(self) -> bool | None:
        """What the real programmer reports once the switch is on: every
        value that comes back was confirmed, and `None` when it is off."""
        calls = self.read_confirmation_calls
        return True if calls and calls[-1] else None
```

and in BOTH `CvResult(...)` constructions of `FakeCvStation.cv_read` and `.cv_read_many`, after `elapsed=0.01,`:

```python
            confirmed=self._confirmed(),
```

(c) The four exact-row assertions gain the new key, `"confirmed": None` - in `test_build_cv_read_all_ok_names_the_cvs_and_exits_zero` (both rows), `test_cv_read_service_happy_path_carries_both_keys_and_the_notice`, and `test_cv_read_31_alone_is_served_as_a_singleton_read`:

```python
    assert rows[0] == {
        "cv": 8,
        "name": "manufacturer_id",
        "status": "ok",
        "value": 145,
        "confirmed": None,
    }
    # No catalog entry -> empty name, a smaller claim than an invented one.
    assert rows[1] == {
        "cv": UNCURATED_CV,
        "name": "",
        "status": "ok",
        "value": 5,
        "confirmed": None,
    }
```

```python
    assert payload["result"]["cvs"] == [
        {"cv": 8, "name": "manufacturer_id", "status": "ok", "value": 145, "confirmed": None}
    ]
```

```python
    assert rows == [
        {"cv": 31, "name": "index_page_high", "status": "ok", "value": 145, "confirmed": None}
    ]
```

(d) Append at the end of the file:

```python
# -- read confirmation -----------------------------------------------------------


def test_cv_read_without_confirm_reads_never_touches_the_switch(monkeypatch):
    fake = _install(monkeypatch, FakeCvStation(read_values={8: 145}))
    result = runner.invoke(app, ["cv", "read", "8", "--format", "json"])
    assert result.exit_code == 0, result.stderr
    assert fake.read_confirmation_calls == []
    assert json.loads(result.stdout)["result"]["cvs"][0]["confirmed"] is None


def test_cv_read_confirm_reads_switches_the_station_before_any_read(monkeypatch):
    fake = _install(monkeypatch, FakeCvStation(read_values={8: 145, 31: 0}))
    result = runner.invoke(app, ["cv", "read", "8,31", "--confirm-reads", "--format", "json"])
    assert result.exit_code == 0, result.stderr
    assert fake.read_confirmation_calls == [True]
    rows = json.loads(result.stdout)["result"]["cvs"]
    # The batch and the CV31 singleton both follow the one switch.
    assert [row["confirmed"] for row in rows] == [True, True]


def test_cv_read_confirm_reads_says_so_in_the_human_text(monkeypatch):
    _install(monkeypatch, FakeCvStation(read_values={8: 145}))
    result = runner.invoke(app, ["cv", "read", "8", "--confirm-reads"])
    assert result.exit_code == 0, result.stderr
    assert "CV8 manufacturer_id = 145 (confirmed by a second read)" in result.stdout


def test_cv_read_an_unconfirmed_cv_is_a_failed_row_with_its_own_code(monkeypatch):
    """Two reads that disagreed are neither a value nor silence: the row fails
    with `cv_read_unconfirmed`, carries no `value`, and the batch is partial.
    The bytes and the reason are machine-readable on the row - a script must
    tell a real disagreement from a silent spacer without parsing prose."""
    unconfirmed = CvReadUnconfirmedError(
        "CV251 read 0 and then 251",
        cv=251,
        details={"reads": [0, 251], "reason": REASON_READS_DISAGREED},
    )
    _install(
        monkeypatch,
        FakeCvStation(read_values={8: 145}, read_errors={251: unconfirmed}),
    )
    result = runner.invoke(app, ["cv", "read", "8,251", "--confirm-reads", "--format", "json"])
    assert result.exit_code == PARTIAL_EXIT_CODE, result.stderr
    rows = json.loads(result.stdout)["result"]["cvs"]
    assert rows[1]["status"] == "failed"
    assert rows[1]["error"] == "cv_read_unconfirmed"
    assert rows[1]["reads"] == [0, 251]
    assert rows[1]["unconfirmed_reason"] == "reads_disagreed"
    assert "value" not in rows[1]


def test_cv_read_unconfirmed_is_a_published_cv_read_code():
    assert "cv_read_unconfirmed" in command_meta("cv read").error_codes


def test_the_sweep_gate_counts_two_reads_per_cv_when_confirming(monkeypatch):
    """18 CVs is under the gate read once (18 x 1.7 s) and over it read twice
    (36 reads), so it asks - and the suggestion keeps --confirm-reads, or the
    operator who answers it would get a different run from the one refused."""

    def explode(*_a, **_k):
        raise AssertionError("the station must not be opened for a refused sweep")

    monkeypatch.setattr(Station, "open", staticmethod(explode))
    result = runner.invoke(
        app,
        ["cv", "read", "1-18", "--confirm-reads", "--non-interactive", "--format", "json"],
    )
    assert result.exit_code == USAGE_EXIT_CODE
    body = _stderr_envelope(result)
    assert body["code"] == "confirmation_required"
    assert ["railctl", "cv", "read", "1-18", "--confirm-reads", "--yes"] in body["suggestions"]
```

- [ ] **Step 2: Run and see it fail**

```
uv run pytest tests/cli/test_cv.py
```

Expected (measured by the review on the pre-review code; this revision adds assertions, not tests): **`8 failed, 130 passed`**. The four exact-row assertions fail on the missing `confirmed` key; `test_cv_read_without_confirm_reads_never_touches_the_switch` passes no flag and fails with a `KeyError` on `confirmed`; `test_cv_read_an_unconfirmed_cv_is_a_failed_row_with_its_own_code` fails with a `JSONDecodeError` on the empty stdout of a usage error; the other flag-taking tests fail with Click's `No such option: --confirm-reads`. `test_cv_read_unconfirmed_is_a_published_cv_read_code` already passes (Task 2 published the code).

- [ ] **Step 3: The metadata row**

In `src/railctl/cli/_meta.py`, directly before the comment block that opens `#: \`cv write\`'s \`--page\`: the same flag, ...`:

```python
#: Off by default: no wrong service-mode value has been measured on the
#: reference bench, and confirming doubles the time of every read. The hardware
#: test in docs/superpowers/plans/2026-12-03-service-read-confirmation.md is
#: what decides whether the default moves.
CV_READ_CONFIRM_READS_OPT = Option(
    name="--confirm-reads",
    help=(
        "read every CV a second time in the same programming-track session and report "
        "it only if both reads agree; a disagreement fails that CV with "
        "cv_read_unconfirmed instead of reporting either value. About twice as slow. "
        "Service mode only: a POM read is never confirmed"
    ),
    type="boolean",
    default=False,
)
```

and on `_CV_READ`:

```python
    options=(CV_READ_MODE_OPT, CV_PAGE_OPT, CV_READ_CONFIRM_READS_OPT),
```

- [ ] **Step 4: The command**

In `src/railctl/cli/commands/cv.py`:

(a) Import `CV_READ_CONFIRM_READS_OPT,` after `CV_PAGE_OPT,` in the `railctl.cli._meta` import, and after `_PAGE_OPT = typer_option(CV_PAGE_OPT)`:

```python
_CONFIRM_READS_OPT = typer_option(CV_READ_CONFIRM_READS_OPT)
```

(b) In `build_cv_read`, the `if outcome.result is not None:` branch's first lines become:

```python
        if outcome.result is not None:
            value = outcome.result.value
            row["status"] = STATUS_OK
            row["value"] = value
            # `true` = a second read in the same session agreed; `null` = read
            # once. Never `false` - two reads that disagree are a failed row
            # with `cv_read_unconfirmed`, not a value with a doubt attached.
            row["confirmed"] = outcome.result.confirmed
            ok_count += 1
            suffix = " (confirmed by a second read)" if outcome.result.confirmed else ""
            result.say(f"{label} = {value}{suffix}")
```

(b2) Add `CvReadUnconfirmedError,` to the `railctl.errors` import (after `CvOutOfRangeError,`), and in `build_cv_read`'s final `else:` branch - the failed row - carry the bytes and the reason, which `reason=str(exc)` alone would leave as prose:

```python
        else:
            row["status"] = STATUS_FAILED
            row["error"] = error_code(outcome.error)
            row["reason"] = str(outcome.error)
            if isinstance(outcome.error, CvReadUnconfirmedError):
                # Every byte measured (None for a read that produced none) and
                # which REASON_* it was - so a caller can tell two reads that
                # disagreed from a spacer that never answered without parsing
                # `reason`. Only this error: other failed rows keep their shape.
                row["reads"] = outcome.error.details.get("reads")
                row["unconfirmed_reason"] = outcome.error.details.get("reason")
            result.say(f"{label}: failed ({error_code(outcome.error)})")
```

(c) `cv_read_command` takes the flag after `page`:

```python
        page: str | None = _PAGE_OPT,
        confirm_reads: bool = _CONFIRM_READS_OPT,
```

(d) The `--page` retry argv keeps it - before `if settings.assume_yes:`:

```python
            if confirm_reads:
                page_retry.append("--confirm-reads")
```

(e) The sweep gate counts both reads and keeps the flag in its suggestion. Replace the block from `if len(cvs) > SWEEP_CONFIRM_CVS:` to the end of its `confirm(...)` call with:

```python
            # A confirmed read is two reads, so the 60 s gate counts both.
            reads_per_cv = 2 if confirm_reads else 1
            if len(cvs) * reads_per_cv > SWEEP_CONFIRM_CVS:
                # Design L6: "any sweep estimated over 60 s" is confirmed. The grammar makes
                # `cv read 1-1024` typable today, and on this station one service read costs
                # about SERVICE_READ_SECONDS (measured 2026-08-04, docs/probe-results.md) -
                # so 1024 CVs is half an hour of bus traffic nobody was asked about. The
                # figure is a floor: a silent POM attempt costs 6.7 s, so a POM-resolved
                # sweep runs LONGER than this estimate, never shorter.
                estimate = int(len(cvs) * reads_per_cv * SERVICE_READ_SECONDS)
                confirm(
                    f"reading {len(cvs)} CVs takes roughly {estimate} s on this station "
                    f"(about {SERVICE_READ_SECONDS} s per service-mode read, measured"
                    f"{', two reads per CV with --confirm-reads' if confirm_reads else ''}; "
                    f"POM is slower). Proceed",
                    settings=settings,
                    stdin=sys.stdin,
                    stderr=output.stderr,
                    retry_argv=[*argv_hint, "--confirm-reads"] if confirm_reads else argv_hint,
                )
```

(f) Switch the station as the first statement inside the `try:` that follows `station = open_station(...)`:

```python
            try:
                if confirm_reads:
                    station.set_read_confirmation(True)
                resolved = resolve_mode(ProgMode(mode), station.capabilities, operation="read")
```

- [ ] **Step 5: Run, lint, suite**

```
uv run pytest tests/cli/test_cv.py tests/cli/test_schema.py
uv run ruff check . && uv run ruff format --check .
uv run pytest
```

Expected: both files pass; the suite **`3299 passed, 2 skipped, 30 deselected`** **(computed)**: 3293 + 6.

- [ ] **Step 6: Commit, then prove it alive**

```
git add src/railctl/cli tests/cli
git commit -m "feat(cli): add cv read --confirm-reads and publish each row's confirmed" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

| mutation in `cli/commands/cv.py` | run | expected |
| --- | --- | --- |
| `station.set_read_confirmation(True)` -> `pass` | `tests/cli/test_cv.py` | `2 failed, 136 passed` |
| `reads_per_cv = 2 if confirm_reads else 1` -> `reads_per_cv = 1` | `tests/cli/test_cv.py` | `1 failed, 137 passed` |
| `if isinstance(outcome.error, CvReadUnconfirmedError):` -> `if False:` | `tests/cli/test_cv.py` | `1 failed, 137 passed` **(computed)** |

Restore each with `git checkout -- src/railctl/cli/commands/cv.py`; then `PYTHONDONTWRITEBYTECODE=1 uv run pytest` once.

---

### Task 6: CHANGELOG

- [ ] **Step 1:** In `CHANGELOG.md`, under `## [Unreleased]` / `### Added`, add as the first entry:

```markdown
- **`cv read --confirm-reads` reads every CV twice in one programming-track session and
  reports it only if both reads agree.** A disagreement is a failed row with the new code
  `cv_read_unconfirmed` and no value; the row's `reads` keeps both bytes and
  `unconfirmed_reason` says why (`reads_disagreed`, `second_read_failed`,
  `spacer_unanswered`, `batch_ended`). Every `ok` row now
  carries `confirmed`: `true` when a second read agreed, `null` when the CV was read once -
  never `false`. A read is never confirmed by reading the same CV twice in a row: when
  nothing else answered in between, CV8 (or CV7, when CV8 is the one confirmed) is read
  first, because the station can answer a quietly failed request with the previous
  operation's stored result. Off by default; about twice as slow. Opened by a PIKO
  SmartDecoder XP5 that answered CV251 with 0 once and `61 13` the next time.
```

and under `### Fixed` (create the heading after `### Added` if it does not exist):

```markdown
- **A service-mode write whose single read-back disagrees is no longer called failed on that
  one read.** The read-back is repeated, confirmed. Only when the confirmed pair agrees with
  the first read-back - three reads, one value - is the write still `cv_verify`. When the
  confirmed pair says something else, including the value that was written, the write is
  `cv_read_unconfirmed` with `reason: read_back_disagreed` and all three bytes in
  `details.reads`: the instrument disagreed with itself, and two reads out of three are a
  vote, not a measurement. A confirmation that cannot settle it is `cv_read_unconfirmed`
  too. Nothing changes when the first read-back agrees. `restore` is unaffected: it writes
  without the station's read-back and verifies each stage itself.
```

- [ ] **Step 2:** `git add CHANGELOG.md && git commit -m "docs(changelog): read confirmation and the write read-back re-read" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"`

---

### Task 7: The hardware test - read-only, announced, run later on the PIKO

**Files:** Create `tests/hardware/test_service_read_confirmation.py`, and the two pure helper modules it reads the wire and the envelopes through - `tests/hardware/read_places.py` and `tests/hardware/read_outcomes.py` - with the tests that run them without the bench: `tests/station/test_hardware_read_places.py` and `tests/cli/test_hardware_read_outcomes.py`. The helpers and their tests are not repeated here; the committed files are the text.

Stages 2-4 use nothing this plan adds; they can be run on `main` as it is today by copying this one file in, and they answer the question even if Tasks 2-5 are never merged. Stage 5 needs Task 5 - on `main` every stage-5 call is a usage error (`No such option`), and stage 5 FAILS on that rather than passing with nothing measured.

**No stage may pass on zero measurements.** Every stage counts the reads that produced a VALUE and fails when that count is 0; a whole-command failure (port busy, station not found, a usage error) is a failed stage, never a skipped row. A run that measured nothing must not reach Task 8 looking like a clean run - that is the broken-instrument-recorded-as-absence failure CLAUDE.md forbids, aimed at this test itself.

**Corrected after review, 2026-12-04, before any bench run.** The file as first written here had three defects in what it would have RECORDED, each a broken instrument producing a fact:

- *Place in session was read off the argv.* `cv_read_many` sorts its specs (`programming.py`, `ordered = sorted(...)`), so the reads go out in ascending CV order whatever order is asked for, and `cv read` puts the rows back in request order. The file rotated the request "so each CV takes each position in turn" and labelled a row by its index: in three of four rotations the wrong CVs were marked session-first, and nothing on the wire had rotated at all. Place now comes from `tests/hardware/read_places.py`, which models the real order (lowest CV alone in the first session, the rest in batches; under `--confirm-reads` two passes, or CV-spacer-CV for a session of one) and is held against the real `cv_read_many` over a scripted transport. The rotation is gone, and so is its claim: **in stages 3 and 5 a CV's place is fixed by its number** - CV1 is always the invocation's first read, CV7 always the first read of the batch - so those stages cannot separate "CV1 fails" from "the first read fails". Stages 2 and 4, where each CV is the first read of its own invocation, are the comparison.
- *A `61 13` that was retried and then answered was counted as a clean value.* A new process retries its first read once (`_retry_once_for_unknown_gap`) and the row is then a plain `ok`; the only trace is the `service.session_retried` warning. Every stage now reads it: the token is `61 13 then <value>`, it counts among the reads that did not simply answer, and stage 4 keeps it out of the timing table (two sessions and a gap).
- *A whole-command failure was copied onto every CV.* When no requested CV produces a value `cv read` prints no rows and exits with the first CV's error. That code is now recorded once, against the invocation (`watched_whole_failures`, `confirmed_whole_failures`), and credited to the first CV only when the envelope names it; a whole-command `cv_read_unconfirmed` keeps its `reason` and `reads` from `error.details`.

- [ ] **Step 1: Create the file**

```python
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
```

- [ ] **Step 2: Check it collects and stays out of the default run**

```
uv run ruff check . && uv run ruff format --check .
uv run pytest -m hardware --collect-only tests/hardware/test_service_read_confirmation.py
uv run pytest
```

Expected: ruff clean and `5 tests collected` (both measured on the file as written here, in a scratch tree); the default suite **`3299 passed, 2 skipped, 35 deselected`** **(computed)**: 30 + these 5 deselected.

- [ ] **Step 3: Commit**

```
git add tests/hardware/test_service_read_confirmation.py tests/hardware/read_places.py tests/hardware/read_outcomes.py tests/station/test_hardware_read_places.py tests/cli/test_hardware_read_outcomes.py
git commit -m "test(hardware): measure whether the YD7010 ever reports a wrong service-mode byte" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

- [ ] **Step 4: ANNOUNCE, then run - only on the owner's go**

Before touching the bench, say this to the owner and wait for an explicit yes:

> Hardware test, read-only. The PIKO XP5 locomotive alone on the programming track. Stage 1 runs `railctl doctor --address <addr>` without `--power-on`: it reads identity CVs and sends the locomotive function commands (lights may switch), no speed and no CV write. Stages 2-5 run only `railctl cv read` - CV8, CV1, CV7, CV29, CV251, and CV125 once (its meaning on the XP5 is unverified, so it is read and recorded, nothing more) - ten times each, some with `--confirm-reads`. If you know the decoder's PIKO article number, I will pass it as `RAILCTL_CONFIRM_ARTICLE`. Nothing writes a CV; `--page` is never passed. The relay clicks on every session. About twenty to thirty minutes. OK to start?

Then:

```
RAILCTL_CONFIRM_ADDRESS=<addr> uv run pytest -m hardware -s tests/hardware/test_service_read_confirmation.py
```

Keep the whole terminal output: stage 5 prints `THE RECORD`, the JSON Task 8 writes into `docs/probe-results.md`.

---

### Task 8: Record the run and decide the defaults

**Files:** Modify `docs/probe-results.md`; open a follow-up issue or plan as the table says.

- [ ] **Step 1: Write the measurement into `docs/probe-results.md`,** under the section Task 1 added, as a new `###` subsection dated the day of the run: the stage 2 counts for CV8 (value vs `61 13`) and `cv8_wrong_kind`, stage 3's per-CV counts, its reads on the wire by place in session and how many of those did not simply answer (both counters - the second means nothing without the first), `cv8_retried` and every `61 13 then <value>` token, the whole-command failures of stages 3 and 5 (`watched_whole_failures`, `confirmed_whole_failures`) as invocations and never as per-CV outcomes, the variant (CV7, and the article number if given), `CV125 (meaning unverified)` = its value - never under a name that asserts a meaning -, stage 4's timing table and which shape it has, stage 5's `cv_read_unconfirmed` entries with each `unconfirmed_reason`, `reads`, place and `same_invocation`, and `N_value_reads`. Quote numbers; do not summarise them into adjectives. If any stage failed its assertion, the failure message goes in verbatim.

**N** below is `N_value_reads` from THE RECORD: the number of reads that returned a VALUE in stages 2, 3 and 5 (a confirmed `ok` row counts as two). Failed invocations, `61 13`s and stage 4's timing reads are not in it.

- [ ] **Step 2: Decide, by the table** - the rule is fixed here, before the numbers exist, so the numbers cannot choose it. Rows are checked top to bottom; the first that matches decides, except the last two, which are recorded whatever else matched:

| what the run showed | decision |
| --- | --- |
| Any stage failed for want of values, or **N < 100** | **No decision.** The run measured too little to bound anything (3/N above 3 %); record what it did show, find out why reads did not return values, and re-run. Nothing about the defaults is written down as decided. |
| Stage 2 shows CV8 reading a wrong value **consistently** (`cv8_wrong_kind: consistent` - every value the same wrong byte) | The systematic class decision 4 describes: a second read cannot catch it, so **confirmation is recorded as ineffective against it** and is not made the default on this evidence. Follow-up: the production canary (CV8 compared with a stored, externally sourced `manufacturer_id`, two complementary canaries for every bit in both states). Never resolve it by changing `EXPECTED_CV8`. |
| An **intermittent** wrong value: stage 2 `cv8_wrong_kind: intermittent`, or stage 3 shows two different values for one CV, or stage 5 shows `cv_read_unconfirmed` with `reads_disagreed` (a disagreement IS a wrong value from one of the two reads) | The station does report wrong bytes, and a second read catches them. Follow-up plan, choosing between decision 5's two remaining options: **confirm on evidence** if every wrong value and every `reads_disagreed` in the record came from an invocation that also met `61 13` (stage 2's invocation, stage 3's `watched_placed`, stage 5's `same_invocation`; a `61 13 then <value>` token IS such an invocation); **confirmation by DEFAULT** otherwise - for `cv read`, `backup`, `diff`, and restore's live probe and stage verification (single reads today, decision 6), with `--no-confirm-reads` to opt out (`negatable=True` on the row); `railctl/backup/v1` gains a `read_confirmation` field the reader tolerates when absent; doctor D9 reads confirmed. Either way, add the production canary. |
| No wrong value and no disagreement, and **N >= 2310** | Keep opt-in, decided. Record the bound: zero wrong values in N reads puts the per-read rate below about 3/N at 95 % confidence (rule of three), so a 77-CV backup expects at most 77 x 3/N <= 0.1 wrong bytes - for this decoder on this bench, not zero, and not for other decoders. |
| No wrong value and no disagreement, but **100 <= N < 2310** | **Not decided.** With the default REPEATS=10, N is about 150, and 3/N is about 2 %: a 77-CV backup could still expect one or two wrong `ok` bytes, and a 1024-CV sweep about twenty, so a clean run does not rule out the risk this plan exists for. Record the bound and the expected wrong bytes per 77-CV backup (77 x 3/N) and per 1024-CV sweep, write "keep opt-in" as the status quo pending a decision - NOT as a decision - and open a follow-up: either a longer run sized for N >= 2310 (`RAILCTL_CONFIRM_REPEATS`, announced, with its duration from stage 4's timing), or confirm-on-evidence, which costs nothing on a clean bench. |
| Stage 4 shows read time growing with the value | The station scans bytes: a spurious acknowledgement early in a scan returns a value LOWER than the true one, which makes 0 the most suspect value of all. Note it beside the "What is still open" paragraph on zeroes. |
| Stage 3 and 5's place-in-session record | I3 is a hypothesis (plan, "Inferred"). The record holds each read's place: `first-of-invocation` (CV1 - one read in four in stage 3, one in five in stage 5), `first-of-batch` (CV7) and `later`. **Place is fixed by CV number in these two stages** (railctl reads in ascending order whatever is asked for), so a surplus of failures at a `first-*` place is also a surplus on CV1 or CV7 and cannot be told from a property of that CV here. Set it beside stages 2 and 4, where CV8, CV29 and CV251 are each the first read of their own invocation: if they fail there as CV1 does in stage 3, record I3 as supported; if only CV1 and CV7 fail, wherever they are read, record it as a property of those CVs; if neither, as not supported by this run. A `61 13 then <value>` token is a failure at `first-of-invocation`. Either way, record the counts, not the verdict alone. |

- [ ] **Step 3: Correct the unmeasured sentence** in `service_read`'s docstring (`programming.py`, "the command station retries the decoder handshake internally"): replace it with what stage 4 and 2 showed, or, if they showed nothing about retries, with "whether the command station retries internally is not established (docs/probe-results.md, <section>)".

- [ ] **Step 4: Commit**

```
git add docs/probe-results.md src/railctl/station/programming.py
git commit -m "docs(probe): record the service-read confirmation run on the PIKO XP5" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

## Out of scope, and why

- **`backup --confirm-reads`, `diff --confirm-reads`.** Three lines each once the switch exists (`station.set_read_confirmation(True)` after `open_station`), but a backup file must then say which kind of read made it, and that format decision belongs to Task 8's outcome.
- **A production canary.** Needs a stored expectation per decoder and two complementary canaries to cover every bit in both states (decision 4); designed in Task 8's first row, not before.
- **`restore`'s single-read decisions.** restore decides skip-or-write from one live-probe read per CV (`restore.py:702`) and verifies each stage with one read per CV (`_verify`); a wrong byte can mark a CV unchanged that was not, or abort a good stage with `cv_verify`. Neither is touched here, and `restore` therefore does not publish `cv_read_unconfirmed` (Task 2). Wiring both is part of Task 8's follow-up if the run shows wrong bytes.
- **Confirm on evidence** (decision 5's third option). Needs a way to retract or hold a row `cv read` has already streamed; designed only if Task 8 chooses it.
- **Majority voting / a third read.** Rejected in decision 3, for reads and for a write's read-back alike (decision 6).
- **POM read confirmation.** POM read returns nothing on this bench (R1); there is no first value to confirm.
- **Changing anything the decoder holds** - including PIKO CV125. That is a CV write, and this plan writes none. CV125's meaning on the XP5 is unverified: a forum calls it the ACK current strength, JMRI's XP4.1 definition calls it a coupler on-time (`piko/cv124.129_v4.1.xml:57`), and JMRI's XP5.1 definitions do not define it. Before any write to it is even proposed, a PIKO XP5 manual has to establish what it is, and be recorded in `docs/vendor-references.md`; only then can a separate, announced, read-back-verified change the owner asks for be considered.
