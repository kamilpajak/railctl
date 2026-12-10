# railctl

A command-line tool for a YaMoRC YD7010 command station on its XpressNet USB serial port.
It drives locomotives, switches track power and functions, and reads, writes, backs up and
restores decoder CVs. It runs on macOS and Linux; Linux has been measured only under WSL2
with usbipd.

## Install

railctl needs Python 3.11 or newer and [uv](https://docs.astral.sh/uv/). Its one runtime
dependency is `typer`.

```sh
uv sync --frozen
uv run railctl --help
```

`uv sync` installs `railctl` into `.venv`; activate it to drop the `uv run` prefix.

## Start here

```sh
uv run railctl doctor --address 3 --power-on   # probe station and decoder, write capabilities.json
uv run railctl cv read --address 3 1-8 29
uv run railctl backup --address 3              # curated CV set to ~/railctl-backups/
```

`doctor` is the first command to run on a new bench. It measures what the station and the
decoder can do and writes the answers to `~/.config/railctl/capabilities.json`
(`$XDG_CONFIG_HOME/railctl/capabilities.json` when that is set). Other commands read that
file, for example to pick the programming mode for `cv read --mode auto`. `--no-save` runs
the probe without writing anything.

For `--mode auto` to read on the programming track, run `doctor` with the track powered (or
with `--power-on`), with `--address`, and with the decoder on the programming track. Each
run is merged into the saved file: a check this run skipped keeps what an earlier run
measured. If no run has measured POM read, `auto` tries POM first, which costs several
seconds of silence per call on this station. `--no-programming-track` skips the
service-mode checks and reports them as unknown, not as absent. If no run has proven a
service-mode encoding, `backup --all` refuses with an error that says to run `doctor`, and
`cv read` does the same only once POM read is recorded as unavailable; until then it keeps
trying POM.

`railctl --help`, `railctl <command> --help` and `railctl schema` never open the port.

## Commands

| Command | What it does |
| --- | --- |
| `doctor` | Probe the station and decoder; save `capabilities.json` |
| `status` | Station status as the raw byte and the decoded bits |
| `version` | XpressNet version and command station id |
| `power on\|off\|resume` | Track power. `on` leaves the layout held; `resume` releases it |
| `stop` | Emergency stop for every locomotive, or only `--address` |
| `drive SPEED` | Speed step 0-126; `--forward`/`--reverse`, otherwise direction is kept |
| `function F [STATE]` | F0-F28, a number or an alias such as `light`; `on`, `off` or `toggle`, default `on` |
| `monitor` | Decode broadcasts and railctl's own traffic until Ctrl-C or `--limit N` |
| `cv read CVSPEC...` | Read CVs by number, range (`3-8`), list (`1,3,29`) or catalog name (`accel_rate`) |
| `cv write CV VALUE` | Write one CV, programming track by default, read back unless `--no-verify`; a `--track main` write is never read back |
| `backup` | Save decoder CVs to a `railctl/backup/v1` JSON file |
| `restore FILE` | Write a backup back to a ZIMO decoder on the programming track |
| `diff FILE [FILE2]` | Compare a backup with the live decoder, or two backups offline |
| `schema [PATH...]` | Machine-readable manifest of commands, options and error codes |

Each command's `--help` has fixed `OUTPUT`, `EXIT CODES` and `EXAMPLES` sections and is the
reference for its options.

## Decoders and CVs

The reference decoder is a ZIMO MS450P22 (CV8=145, firmware 5.15) at address 3. The CV
catalog is ZIMO MS/MX. Its ZIMO-specific names and bounds apply only when CV8 reads 145;
any other manufacturer gets the NMRA subset, and a CV8 that does not answer leaves the
profile unknown. The second decoder measured is the PIKO SmartDecoder XP5 in a PIKO 52388
(CV8=162). It has been read and backed up, never written.

On this station a POM CV read is acknowledged and then returns nothing; once `doctor` has
recorded that and proven a service-mode encoding, `--mode auto` reads on the programming
track. POM writes work: a value written on the main track read back correctly on the
programming track. `cv write --track main` cannot verify its own write and refuses
`--verify`. `docs/probe-results.md` section R1 has the bytes.

CV257-512 on ZIMO decoders sit behind the index page in CV31:CV32. `cv read` and `cv write`
take `--page`, ask before changing the page, and on the programming track put the pair back
afterwards. Without `--page` an indexed CV fails with `index_page_required`.

`backup` reads the curated set by default (80 CVs on a ZIMO, 108 with the speed table; 35
NMRA CVs on another make, 63 with the speed table) and `--all` sweeps every CV the mode can
reach. A full sweep of CV1-1024 on the MS450P22 took 39 minutes. The default file is
`~/railctl-backups/loco-<address>-<set>.json`, for example `loco-0003-curated.json`, and an
existing file is refused unless `--force` is given; `--out` takes another path, a directory,
or `-` for stdout.

In YaMoRC's own Windows tool, 4 of 8 single service-mode reads of the PIKO failed. A backup
of the PIKO without extra passes left about one row in six unacknowledged. `--retry-passes`
(default 4) re-reads what went unanswered, and a CV that never answers is recorded as
`no_response` rather than guessed. A backup with any such hole still writes the file, then
exits 9 with `backup_incomplete`. The one measured `--all` sweep left 1 of 1024 CVs silent.
`restore` accepts such a file only with `--allow-incomplete` and never writes the holes.

`restore` writes in four stages, each verified before the next, and leaves the address
CVs and CV29 alone unless `--with-address` or `--merge-cv29` asks for them. Before writing
anything it refuses a decoder that is not a ZIMO (live CV8 other than 145, no override), a
locked one, one on another CV31:CV32 page, and a serial-number mismatch; `restore --help`
names the codes and the overrides. `--dry-run` writes nothing. `diff` exits 0 whether or not the CVs differ;
`result.differences` carries the count.

`cv write` refuses CV8=8, the factory reset, without `--confirm factory-reset`. `--yes` does
not answer that question.

## Track power comes up held

`railctl power on` energises the track, leaves the whole layout held in emergency stop and
sends speed 0 to `--address`. `railctl power resume` is the release, and it is a separate
command on purpose: an emergency stop holds the station's refresh buffer and never clears
it, so the release is the moment stored speeds start locomotives. Run it with the layout in
view. While the layout is held or the track is off, `function` and `drive` with a speed
above 0 send nothing and fail with `track_power`, so `power resume` comes before them.
`drive 0` is always sent.

`railctl doctor --power-on` energises a dead track in the same order and leaves it held. A
track that is already live is left as found.
`doctor --measure-status-bits` is the exception: it holds the whole layout for one telegram
and then releases it, so run it only on a live track with nothing held.

## Output, errors and exit codes

stdout carries the result and nothing else; logs, progress, warnings and errors go to
stderr. `--format` takes `human`, `json` or `ndjson`, and `--json` is an alias for
`--format=json`. In `json` mode stdout holds exactly one JSON value whose `schema` field names
the command's result, for example `railctl/cv-read/v1`. `monitor` in `ndjson` writes one
object per line and always ends with a `summary` line, including on Ctrl-C.

With `--format json` or `ndjson`, a failure is written to stderr as one `railctl/error/v1`
object, whose fields `railctl schema --format json` describes. In `human` format the same
failure is plain `error:` lines, followed by any `warning:`, `hint:` and `try:` lines.

| Exit | Meaning |
| --- | --- |
| 0 | Success |
| 1 | Internal error, a railctl bug |
| 2 | Usage error, or a confirmation was needed and nobody could answer it |
| 4 | No port found: `auto` matched nothing, or the named device does not exist |
| 7 | Transient; retrying may succeed |
| 8 | Partial: some steps completed and a later one failed |
| 9 | Failed for a real reason; `error.code` says which |
| 130 | Interrupted, or a confirmation declined, by the operator |

Read `error.code`, not the exit status, to learn what went wrong; from `$?` alone, only 7
(retry) is worth acting on. `railctl schema --format json` lists every error code with its
exit code and retry flag, and which codes each command can produce.

## Options and configuration

Global options (`railctl --help`) work before or after the command: `railctl --address 3
doctor` and `railctl doctor --address 3` are the same. For `cv`, put them after `read` or
`write`.

A value comes from the flag, then the environment (`RAILCTL_TARGET`, `RAILCTL_ADDRESS`,
`RAILCTL_FORMAT`, `RAILCTL_VERBOSE`; `NO_COLOR` is honoured), then
`$XDG_CONFIG_HOME/railctl/config.toml` (default `~/.config/railctl/config.toml`), then the
built-in default. The file accepts only `target`, `address` and `verbose`; a malformed file,
an unknown key, or a value of the wrong type is a usage error (exit 2) naming the file, line
and key. The content of `target` is checked only when a command connects, and that error
does not point at the file.

`cv read`, `cv write`, `backup` and `restore` can ask for confirmation. `--yes` answers yes;
any answer other than `y` or `yes` at the prompt ends the run as `aborted` (exit 130).
Without a terminal on stdin, or with `--non-interactive`, railctl does not prompt: it fails
with `confirmation_required` (exit 2) and suggests the same command with `--yes`.

## Platforms

`--target auto` carries one discovery pattern per platform: `/dev/cu.usbmodem*3` on macOS
and `/dev/serial/by-id/usb-YaMoRC_YD700x*-if02` on Linux. `CLAUDE.md` explains why the
numbers differ. A platform with no measured pattern is refused by name rather than reported
as a missing port. `--target serial:<device path>` skips discovery. Several matching ports
fail with `ambiguous_port`, which `--target serial:` resolves. railctl takes an exclusive
`flock` on the port, as JMRI does, so a port held by JMRI or another railctl fails with
`port_busy` (exit 7). The Z21 LAN transport (`--target z21:<host>:<port>`) is not
implemented and fails with `unsupported_feature`.

On Linux `auto` needs `/dev/serial/by-id`, which udev creates; under WSL2 the station must
first be attached with `usbipd`. The node is usually owned by the `dialout` group; if the
first run says *Permission denied*, add your account to that group
(`sudo usermod -aG dialout $USER`) and log in again. The port path is also the key
`capabilities.json` is stored under, so a `doctor` run on macOS does not carry over to Linux:
the second platform starts at unknown, never at no.

## What has been measured

macOS is the bench this tool was written on. Linux was first measured on 2026-10-14, and
later sessions ran there through December 2026, all under WSL2 with the station forwarded by
usbipd. `railctl version` answers XpressNet 4.0 and command station id `0x12` over the
`-if02` path. Bare-metal Linux has not been tested. On 2026-10-14 the first exchange after a
fresh usbipd attach answered `61 80`, a Transfer Error, each of the few times it was tried;
the handshake resends once after a 50 ms gap, which was enough on that bench. Why the
station needs the gap, and whether the attach is the trigger, is not established, and a
resend that is itself unanswered still fails.

The automated suite runs on Linux in CI with no station attached. It tests port discovery
and the serial code against a pseudo-terminal, never against the station. Every hardware number here comes from one bench and one operator and cannot
be re-run from this repository. `docs/probe-results.md` has the request and reply bytes for
each claim, and where this README disagrees with it, the README is wrong.

`tools/probe/` is the frozen M1 probe and finds the station only on macOS; use `railctl` on
Linux.

## The rule this project enforces

A capability is never recorded as absent because the instrument measuring it was broken.
Three outcomes stay distinguishable in the JSON (`true`, `false`, `null`), in the human text
(`yes`, `no`, `unknown`) and in `error.code`. `true` means measured working. `false` means
the station answered *Unsupported* (`61 82`). `unknown` means no answer, an answer railctl
could not parse, or never tried. `CLAUDE.md` describes the one deliberate exception, POM read
after silence, and the `pom_read_provenance` field that records it.

## Development

```sh
uv sync --frozen                  # what CI does
uv run pytest                     # the suite; never add -q
uv run ruff check .
uv run ruff format --check .
uv run pytest -m hardware -s      # needs the YD7010 attached; deselected by default
```

CI runs Python 3.11 to 3.14. `CHANGELOG.md` lists changes per release. `CLAUDE.md` lists the
project's traps, such as the reinstall needed after a version bump.
