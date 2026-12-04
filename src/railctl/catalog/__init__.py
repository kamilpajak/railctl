# src/railctl/catalog/__init__.py
"""The curated ZIMO CV catalog: `CatalogEntry`, `load_catalog`, `curated_cvs`.

This package sits above `railctl.station` and speaks only in human CV numbers
(CV1 = 1) and plain integers. The data lives in `zimo.toml`, shipped as
package data: it is reference material transcribed from the design spec's C3
table, and the user must be able to correct a description against the sheet
that came with the decoder without touching code.

The loader is deliberately strict, because this data steers restore behaviour
in M10: `restorable = false` is the list of CVs a restore must never write,
and `min`/`max` are enforcing on write. A duplicate CV number or slug, an
unknown key (`restoreable = false` must not silently default to restorable),
a wrongly typed value, or a template that fails to expand is a `CatalogError`,
never a silent default. A `[[cv]]` block beats a `[[range]]` block covering
the same number.

`curated_cvs` requires CV29 - speed-table membership hangs on CV29 bit 4, and
if CV29 cannot be read the caller aborts rather than guess, because guessing a
capability is the exact failure this project exists to prevent.

**Which entries apply depends on who made the decoder.** Most of the catalog
is ZIMO's own meaning of a CV number, and another manufacturer gives the same
number a different meaning: on a PIKO SmartDecoder XP5 (CV8 = 162) CV251 is
not ZIMO's first serial byte (what it is there is not established - JMRI lists
an energy-store control, PIKO's H0 manual leaves it out). `nmra = true` marks
the entries whose meaning is the NMRA S-9.2.2 standard's and therefore every
decoder's; everything else is ZIMO-specific, and that is the default, so an
entry added without thinking about it is withheld from a foreign decoder
rather than presented to it. `catalog_for` is the one place that turns a
manufacturer into the entries that apply, and its input is three-valued the
way every measured fact in this project is: 145 is ZIMO, another number is not
ZIMO, and `None` - CV8 never read, or it did not answer - is NEITHER. An
unknown manufacturer gets the NMRA entries only, because a ZIMO name shown for
a decoder nobody identified is a claim nothing measured; a caller that can do
better for an unknown decoder (a backup still reads the ZIMO CVs, unnamed)
says so itself.
"""

from __future__ import annotations

import tomllib
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Final

from railctl.errors import CatalogError

CATALOG_FAMILY: Final[str] = "zimo-ms-mx"
CATALOG_SCHEMA: Final[int] = 1

#: The profiles a decoder can be given, by name (see `profile_id`). ZIMO's is
#: the catalog file's own family, so a ZIMO backup's `catalog.family` is the
#: string it always was; `"nmra"` is the `nmra = true` subset applied to any
#: other make. `FAMILY_UNKNOWN` is what a backup file records when CV8 never
#: said which of the two it was - not a profile, the absence of one.
PROFILE_ZIMO: Final[str] = CATALOG_FAMILY
PROFILE_NMRA: Final[str] = "nmra"
FAMILY_UNKNOWN: Final[str] = "unknown"

#: The CVs that decide which locomotive answers at which address. `address =
#: true` in zimo.toml marks exactly these, and a test pins the two together.
ADDRESS_CVS: Final[frozenset[int]] = frozenset({1, 17, 18, 29})

#: CV29 bit 4 selects the 28-point speed table over the 3-point curve.
_SPEED_TABLE_BIT: Final[int] = 0b0001_0000

#: CV8, the NMRA manufacturer ID, and the value ZIMO answers with there (NMRA
#: manufacturer list; 145 is what the reference MS450P22 reads).
MANUFACTURER_CV: Final[int] = 8
ZIMO_MANUFACTURER_ID: Final[int] = 145

_TOP_LEVEL_KEYS: Final[frozenset[str]] = frozenset({"family", "schema", "cv", "range"})
_ENTRY_OPTIONAL_KEYS: Final[frozenset[str]] = frozenset(
    {"min", "max", "address", "restorable", "needs_speed_table", "nmra"}
)
_CV_REQUIRED_KEYS: Final[frozenset[str]] = frozenset({"num", "slug", "desc", "group"})
_RANGE_REQUIRED_KEYS: Final[frozenset[str]] = frozenset(
    {"first", "last", "index_start", "slug_template", "desc_template", "group"}
)


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    """One curated CV. `min`/`max` are advisory on read, enforcing on write;
    `restorable = False` means exactly one thing: restore never writes it.
    `nmra = True` says the meaning is the NMRA standard's and holds on any
    decoder; `False`, the default, says it is ZIMO's and holds on ZIMO alone."""

    num: int
    slug: str
    desc: str
    group: str
    min: int = 0
    max: int = 255
    address: bool = False
    restorable: bool = True
    needs_speed_table: bool = False
    nmra: bool = False


def is_zimo(manufacturer_id: int | None) -> bool | None:
    """`True` for CV8 = 145, `False` for any other value read, and `None` when
    CV8 was not read or did not answer - unknown is never folded into either."""
    if manufacturer_id is None:
        return None
    return manufacturer_id == ZIMO_MANUFACTURER_ID


def profile_id(manufacturer_id: int | None) -> str | None:
    """The name of the profile `catalog_for` applies to a decoder whose CV8
    reads `manufacturer_id`: `"zimo-ms-mx"` for 145, `"nmra"` for any other
    value read, and `None` when CV8 was not read or did not answer.

    Three outcomes, the same three as `is_zimo`, and this is the form the
    public JSON carries (`"profile"`): a name per profile rather than a
    yes/no about one make, so a third make is a new value and not a new key.
    `None` is unknown and is never folded into `"nmra"` - "another make" was
    measured, "never identified" was not.
    """
    zimo = is_zimo(manufacturer_id)
    if zimo is None:
        return None
    return PROFILE_ZIMO if zimo else PROFILE_NMRA


def family_for(manufacturer_id: int | None) -> str:
    """What a backup file records as `catalog.family`: the profile that named
    its rows, or `"unknown"` when CV8 never said which that was.

    A string in all three cases because the file's `catalog` block has always
    held one there; `"unknown"` is its spelling of `profile_id`'s `None`. A
    record of what happened, never an input: `restore` and `diff` derive the
    profile from the CV8 they read, not from this.
    """
    return profile_id(manufacturer_id) or FAMILY_UNKNOWN


def catalog_for(
    cat: Mapping[int, CatalogEntry], manufacturer_id: int | None
) -> dict[int, CatalogEntry]:
    """The entries that apply to a decoder whose CV8 reads `manufacturer_id`.

    The whole catalog for ZIMO; the `nmra` entries alone for another
    manufacturer AND for an unknown one (`None`). The second half is not a
    verdict that an unidentified decoder is foreign - see the module
    docstring - only the refusal to name a CV by a meaning nothing confirmed.
    """
    if is_zimo(manufacturer_id):
        return dict(cat)
    return {num: entry for num, entry in cat.items() if entry.nmra}


def zimo_specific_cvs(cat: Mapping[int, CatalogEntry]) -> frozenset[int]:
    """The catalog CVs whose meaning is ZIMO's alone (`nmra = false`)."""
    return frozenset(num for num, entry in cat.items() if not entry.nmra)


def load_catalog(path: Path | None = None) -> dict[int, CatalogEntry]:
    """Load and validate the catalog; the shipped `zimo.toml` when `path` is None.

    Raises `CatalogError` on anything questionable rather than defaulting.
    """
    if path is None:
        text = resources.files("railctl.catalog").joinpath("zimo.toml").read_text(encoding="utf-8")
    else:
        text = path.read_text(encoding="utf-8")
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise CatalogError(f"the catalog does not parse as TOML: {exc}") from exc
    _check_header(document)

    for key in ("cv", "range"):
        blocks = document.get(key, [])
        # The contract above says CatalogError on ANYTHING questionable, and a hand-edited
        # file is the expected way this module gets broken - the spec chose TOML precisely so
        # the user can correct descriptions by hand. `cv = 3` instead of a [[cv]] block used
        # to escape as a bare TypeError from the iteration below, which the CLI's safety net
        # then reported as `internal` - a data-file mistake dressed up as a railctl bug, and
        # a script branching on `error.code == "catalog"` never saw it.
        if not isinstance(blocks, list) or not all(isinstance(b, dict) for b in blocks):
            raise CatalogError(
                f"[[{key}]] must be an array of tables, got {type(blocks).__name__}; "
                f"write [[{key}]] block headers, not a bare `{key} =` assignment"
            )

    entries: dict[int, CatalogEntry] = {}
    for block in document.get("range", []):
        for entry in _expand_range(block):
            if entry.num in entries:
                raise CatalogError(f"CV {entry.num} is produced by two [[range]] blocks")
            entries[entry.num] = entry
    seen_cv_nums: set[int] = set()
    for block in document.get("cv", []):
        entry = _cv_entry(block)
        if entry.num in seen_cv_nums:
            raise CatalogError(f"duplicate [[cv]] entry for CV {entry.num}")
        seen_cv_nums.add(entry.num)
        # A [[cv]] always wins over a [[range]] covering the same number.
        entries[entry.num] = entry

    if not entries:
        # A correctly-headed file with no blocks parsed cleanly and loaded as {} - which a
        # truncated shipped TOML (partial write, corrupt wheel) produces exactly. M9's backup
        # would then read zero CVs and report a complete, empty backup. The >=60 floor lives
        # in the tests and never runs against an installed file, so this is the only guard
        # that reaches production. Zero entries is not a catalog; it is damage.
        raise CatalogError(
            "the catalog contains no [[cv]] or [[range]] blocks - the file is truncated "
            "or damaged; reinstall railctl or restore zimo.toml"
        )
    _check_slugs_unique(entries)
    return dict(sorted(entries.items()))


def curated_cvs(cat: Mapping[int, CatalogEntry], cv29: int) -> list[int]:
    """The CV numbers a backup visits, ascending. `cv29` is required: bit 4
    decides speed-table membership, and it must be measured, never guessed."""
    if not 0 <= cv29 <= 255:
        raise ValueError(f"cv29 must be a CV byte in 0..255, got {cv29}")
    speed_table_selected = bool(cv29 & _SPEED_TABLE_BIT)
    return sorted(
        num for num, entry in cat.items() if speed_table_selected or not entry.needs_speed_table
    )


def _check_header(document: Mapping[str, object]) -> None:
    unknown = sorted(set(document) - _TOP_LEVEL_KEYS)
    if unknown:
        raise CatalogError(f"unknown top-level keys in the catalog: {unknown}")
    family = document.get("family")
    if family != CATALOG_FAMILY:
        raise CatalogError(f"catalog family is {family!r}, expected {CATALOG_FAMILY!r}")
    schema = document.get("schema")
    if schema != CATALOG_SCHEMA:
        raise CatalogError(f"catalog schema is {schema!r}, expected {CATALOG_SCHEMA}")


def _check_keys(block: Mapping[str, object], required: frozenset[str], kind: str) -> None:
    missing = sorted(required - set(block))
    if missing:
        raise CatalogError(f"[[{kind}]] block is missing {missing}: {dict(block)!r}")
    unknown = sorted(set(block) - required - _ENTRY_OPTIONAL_KEYS)
    if unknown:
        raise CatalogError(f"[[{kind}]] block has unknown keys {unknown}: {dict(block)!r}")


def _int_of(block: Mapping[str, object], key: str, default: int) -> int:
    value = block.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise CatalogError(f"{key} must be an integer, got {value!r}")
    return value


def _str_of(block: Mapping[str, object], key: str) -> str:
    value = block[key]
    if not isinstance(value, str):
        raise CatalogError(f"{key} must be a string, got {value!r}")
    return value


def _bool_of(block: Mapping[str, object], key: str, default: bool) -> bool:
    value = block.get(key, default)
    if not isinstance(value, bool):
        raise CatalogError(f"{key} must be a boolean, got {value!r}")
    return value


def _cv_entry(block: Mapping[str, object]) -> CatalogEntry:
    _check_keys(block, _CV_REQUIRED_KEYS, "cv")
    return CatalogEntry(
        num=_int_of(block, "num", 0),
        slug=_str_of(block, "slug"),
        desc=_str_of(block, "desc"),
        group=_str_of(block, "group"),
        min=_int_of(block, "min", 0),
        max=_int_of(block, "max", 255),
        address=_bool_of(block, "address", False),
        restorable=_bool_of(block, "restorable", True),
        needs_speed_table=_bool_of(block, "needs_speed_table", False),
        nmra=_bool_of(block, "nmra", False),
    )


def _expand_range(block: Mapping[str, object]) -> Iterator[CatalogEntry]:
    _check_keys(block, _RANGE_REQUIRED_KEYS, "range")
    first = _int_of(block, "first", 0)
    last = _int_of(block, "last", 0)
    index_start = _int_of(block, "index_start", 0)
    if not 1 <= first <= last:
        raise CatalogError(f"[[range]] needs 1 <= first <= last, got first={first} last={last}")
    slug_template = _str_of(block, "slug_template")
    desc_template = _str_of(block, "desc_template")
    for offset, cv in enumerate(range(first, last + 1)):
        i = index_start + offset
        try:
            slug = slug_template.format(i=i, cv=cv)
            desc = desc_template.format(i=i, cv=cv)
        except (IndexError, KeyError, ValueError) as exc:
            raise CatalogError(f"[[range]] template failed to expand: {exc!r}") from exc
        yield CatalogEntry(
            num=cv,
            slug=slug,
            desc=desc,
            group=_str_of(block, "group"),
            min=_int_of(block, "min", 0),
            max=_int_of(block, "max", 255),
            address=_bool_of(block, "address", False),
            restorable=_bool_of(block, "restorable", True),
            needs_speed_table=_bool_of(block, "needs_speed_table", False),
            nmra=_bool_of(block, "nmra", False),
        )


def _check_slugs_unique(entries: Mapping[int, CatalogEntry]) -> None:
    by_slug: dict[str, int] = {}
    for entry in entries.values():
        other = by_slug.setdefault(entry.slug, entry.num)
        if other != entry.num:
            raise CatalogError(f"slug {entry.slug!r} is used by both CV {other} and CV {entry.num}")
