# tests/hardware/read_places.py
"""Where each read of one `railctl cv read --mode service` sits on the wire.

The read-confirmation hardware file records, for every failure, whether it was
the first read of its session. That label is only worth recording if it
describes the telegrams and not the argv, and the two differ:
`CvProgrammer.cv_read_many` SORTS what it is given, so the reads go out in
ascending CV order whatever order was asked for, and `cv read` then puts the
rows back in request order. A label taken from a row's index describes the
envelope. The first version of the hardware file did exactly that, rotated the
request to "vary the position", and would have recorded three of four
invocations with the wrong CVs marked session-first.

Pure arithmetic, like tests/hardware/ports.py, and for the same reason:
tests/hardware/ is deselected without the bench, so this model is checked
against the real `cv_read_many` over a scripted transport in
tests/station/test_hardware_read_places.py, where it runs on every commit.

What is modelled is a FRESH invocation - a new process, so the programmer does
not know when the previous session closed - in which every read answers:

- the lowest CV is read alone, in a session of its own, through `service_read`
  (which retries that one read once after a `61 13`);
- the rest follow in ascending order, `SERVICE_BATCH_SIZE` to a session;
- with `--confirm-reads` a session of several CVs is read twice over, in the
  same order, and a session of one CV is that CV, a spacer CV, and the CV again.

A read that fails changes what follows it (a retry opens another session, a
failed neighbour costs a spacer), so this is the plan of a clean run, not a
transcript of every run.
"""

from __future__ import annotations

from collections.abc import Sequence

from railctl.station import PAGE_SELECTOR_CVS
from railctl.station.programming import CONFIRM_SPACER_CVS, SERVICE_BATCH_SIZE

#: The invocation's first read: alone in its own session, and the one read a
#: fresh invocation retries once after a `61 13`.
FIRST_OF_INVOCATION = "first-of-invocation"
#: The first read of a later session of the same invocation. Never retried.
FIRST_OF_BATCH = "first-of-batch"
#: Any read with another read of the same session before it.
LATER = "later"


def _groups(cvs: Sequence[int]) -> list[list[int]]:
    """The CVs of each session, in wire order: the lowest alone, then batches."""
    if not cvs:
        raise ValueError("no CVs: an invocation that reads nothing has no wire order")
    if len(set(cvs)) != len(cvs):
        raise ValueError(f"a CV is named twice in {list(cvs)}")
    selectors = sorted(cv for cv in cvs if cv in PAGE_SELECTOR_CVS)
    if selectors:
        # `cv read` reads CV31/CV32 as singletons BEFORE the batch, each in a
        # session of its own. That is a different wire order, and none of the
        # hardware file's CVs needs it - refused rather than modelled unchecked.
        raise ValueError(f"CV{selectors[0]} is a page selector; its wire order is not modelled")
    ordered = sorted(cvs)
    rest = ordered[1:]
    return [
        ordered[:1],
        *(rest[at : at + SERVICE_BATCH_SIZE] for at in range(0, len(rest), SERVICE_BATCH_SIZE)),
    ]


def _spacer_for(cv: int) -> int:
    return CONFIRM_SPACER_CVS[1] if cv == CONFIRM_SPACER_CVS[0] else CONFIRM_SPACER_CVS[0]


def wire_sessions(cvs: Sequence[int], *, confirmed: bool = False) -> list[list[int]]:
    """Every read telegram of a clean fresh invocation, as one list of CV
    numbers per session, in the order they go out. A spacer read appears as
    the CV it reads."""
    sessions: list[list[int]] = []
    for group in _groups(cvs):
        if not confirmed:
            sessions.append(list(group))
        elif len(group) == 1:
            sessions.append([group[0], _spacer_for(group[0]), group[0]])
        else:
            sessions.append([*group, *group])
    return sessions


def first_read_places(cvs: Sequence[int]) -> dict[int, str]:
    """Where each CV's FIRST read sits. The same with and without
    `--confirm-reads`: a confirming read always has that CV's first read before
    it in the same session, so it is never the first read of anything."""
    places: dict[int, str] = {}
    for index, group in enumerate(_groups(cvs)):
        for position, cv in enumerate(group):
            if position:
                places[cv] = LATER
            else:
                places[cv] = FIRST_OF_BATCH if index else FIRST_OF_INVOCATION
    return places
