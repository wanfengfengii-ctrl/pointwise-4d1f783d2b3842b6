"""scanroll -- hand a line-scan desk's card and roll over to the next shift.

Public surface::

    import scanroll
    desk = scanroll.open(card, tape)
    desk.rescan(i, row)     # replace live row i; returning means confirmed
    desk.inspect()          # (live rows by number, largest seam gap)
    desk.freeze()           # pin the handover sheet for this shift
    desk.ship()             # append the sheet, in row order, to the roll

``card`` supplies ``read(p) -> bytes`` (one 4096-byte page) and
``write(p, b)`` (durable when it returns; a hard stop may leave a prefix).
``tape`` supplies ``count() -> int`` (rows stable on the roll, always
answerable) and ``append(row) -> None`` (returns once one row is stable on the
roll; a hard stop may lose that receipt).

Every method may be called concurrently from threads of one collection
process; at most one shipment runs at a time.  Rescans and inspection keep
working while the tape machine is stopped mid-append.
"""

from . import _format
from ._engine import Desk
from ._format import NROWS, PAGE, PAGES, image_summary, seam_gap

__all__ = ["open", "Desk", "NROWS", "PAGE", "PAGES", "image_summary",
           "seam_gap"]


def open(card, tape):
    """Open the card/tape pair this shift works on and recover its state."""
    return Desk(card, tape)
