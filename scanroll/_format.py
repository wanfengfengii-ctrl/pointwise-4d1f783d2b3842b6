"""On-card layout, page sealing and record encodings.

Card geometry (72 pages x 4096 bytes, 294912 bytes in total):

=====  ==========================================================
0..63  field image, page ``i`` is row ``i`` (4096 grey bytes)
64     freeze marker (fixes the handover sheet)
65     rollback header for the rescan currently being written
66     rollback payload (the pre-edit field page)
67/68  frozen-sheet slot 0 (header / payload)
69/70  frozen-sheet slot 1 (header / payload)
71     spare
=====  ==========================================================

Crash model: ``card.write`` returns once the whole page is durable, but a hard
stop *during* that call may leave an arbitrary-length prefix of the new page
over the old one.  ``card.read`` always yields a full page.  Every metadata
page is therefore written with a self-checksum: a torn page fails to parse and
is ignored (the write it belonged to had not returned, so it was never
confirmed).  A field page is a bare row with no room for a checksum, so the
rollback header stores digests of both the old and the new row and recovery
uses them to keep the row whole.

The handover sheet is not stored as a second copy: after ``freeze`` the field
*is* the sheet.  A post-freeze rescan of a not-yet-shipped row copies that
row's pre-edit page (the sheet value) into an unused slot before overwriting
the field page.  At most two rows are ever simultaneously in that state, so
two slots are enough.  A slot whose row has already been taken onto the tape
is no longer needed and may be recycled.
"""

import hashlib
import struct

PAGE = 4096
NROWS = 64
PAGES = 72

FREEZE_PAGE = 64
RB_HDR_PAGE = 65
RB_DATA_PAGE = 66
SLOTS = ((67, 68), (69, 70))
SPARE_PAGE = 71

ROW_BYTES = PAGE

_DIGEST_OFF = PAGE - 16


def digest(data):
    return hashlib.blake2b(bytes(data), digest_size=16,
                           person=b"scanroll-page").digest()


def seal(prefix):
    """Pad ``prefix`` with zeros to one page and append the page digest."""
    body = bytes(prefix)
    if len(body) > _DIGEST_OFF:
        raise ValueError("record header too long")
    page = bytearray(PAGE)
    page[:len(body)] = body
    page[_DIGEST_OFF:] = digest(page[:_DIGEST_OFF])
    return bytes(page)


def sealed_ok(page):
    if not isinstance(page, (bytes, bytearray, memoryview)):
        return False
    b = bytes(page)
    return len(b) == PAGE and b[_DIGEST_OFF:] == digest(b[:_DIGEST_OFF])


# -- freeze marker ---------------------------------------------------------

_FREEZE = struct.Struct(">8sI")
FREEZE_MAGIC = b"SRFZ1\x00\x00\x00"


def encode_freeze():
    return seal(_FREEZE.pack(FREEZE_MAGIC, 1))


def parse_freeze(page):
    if not sealed_ok(page):
        return False
    magic, flags = _FREEZE.unpack_from(bytes(page), 0)
    return magic == FREEZE_MAGIC and bool(flags & 1)


# -- rollback record -------------------------------------------------------

RB_PENDING = 0
RB_DONE = 1
_RB = struct.Struct(">4sB3xI16s16s")
RB_MAGIC = b"SRRB"


class Rollback(object):
    __slots__ = ("state", "idx", "old", "new")

    def __init__(self, state, idx, old, new):
        self.state = state
        self.idx = idx
        self.old = old
        self.new = new


def encode_rollback(state, idx, old_digest, new_digest):
    return seal(_RB.pack(RB_MAGIC, state, idx, bytes(old_digest),
                         bytes(new_digest)))


def parse_rollback(page):
    if not sealed_ok(page):
        return None
    magic, state, idx, old, new = _RB.unpack_from(bytes(page), 0)
    if magic != RB_MAGIC or state not in (RB_PENDING, RB_DONE) or idx >= NROWS:
        return None
    return Rollback(state, idx, old, new)


# -- frozen-sheet slot -----------------------------------------------------

SLOT_VALID = 1
_SLOT = struct.Struct(">4sB3xI16s")
SLOT_MAGIC = b"SRFM"


class Slot(object):
    __slots__ = ("idx", "digest")

    def __init__(self, idx, digest_):
        self.idx = idx
        self.digest = digest_


def encode_slot(idx, payload_digest):
    return seal(_SLOT.pack(SLOT_MAGIC, SLOT_VALID, idx, bytes(payload_digest)))


def parse_slot(page):
    if not sealed_ok(page):
        return None
    magic, state, idx, payload_digest = _SLOT.unpack_from(bytes(page), 0)
    if magic != SLOT_MAGIC or state != SLOT_VALID or idx >= NROWS:
        return None
    return Slot(idx, payload_digest)


def row_ok(row):
    if isinstance(row, memoryview):
        return row.nbytes == PAGE and row.ndim == 1 and row.format == "B"
    return isinstance(row, (bytes, bytearray)) and len(row) == PAGE


def seam_gap(rows):
    """Largest unsigned gap between a row's last byte and the next first byte."""
    gap = 0
    for i in range(1, len(rows)):
        d = abs(rows[i - 1][-1] - rows[i][0])
        if d > gap:
            gap = d
    return gap


def image_summary(rows):
    """Short stable digest naming a full field image."""
    h = hashlib.blake2b(digest_size=8, person=b"scanroll")
    for row in rows:
        h.update(bytes(row))
    return h.hexdigest()
