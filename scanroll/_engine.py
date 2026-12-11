"""The desk engine: rescan, freeze and ship over a ``card`` and a ``tape``.

Threading contract
------------------
One collection process may call :meth:`Desk.rescan`, :meth:`Desk.inspect`,
:meth:`Desk.freeze` and :meth:`Desk.ship` from many threads at once.  Card
mutation is serialised by a single re-entrant lock.  ``ship`` never holds that
lock while it calls the tape, so a tape machine that is stopped mid-append
blocks only the shipment; rescans and inspection keep working on the card.

The tape is only ever touched through ``count()`` (always answerable) and
``append(row)`` (returns a receipt only once the row is stable).  Shipment
therefore resumes from ``tape.count()`` and can never duplicate or skip a row,
even when a stable row's receipt was lost with the process.
"""

import threading

from . import _format as F


class Desk(object):
    """A card/tape pair opened for one shift."""

    def __init__(self, card, tape):
        self._card = card
        self._tape = tape
        self._lock = threading.RLock()
        self._ship_lock = threading.Lock()

        self._frozen = False
        self._overlays = {}          # row -> frozen-sheet bytes (unsent rows)
        self._slot_of = {}           # row -> slot index
        self._slot_rows = [None, None]

        self._recover_rollback()
        self._frozen = F.parse_freeze(self._card.read(F.FREEZE_PAGE))
        self._load_slots()
        self._archived = self._read_count()
        self._forget_archived()

    # -- open -------------------------------------------------------------

    def _read_count(self):
        # ``count()`` is always answerable, even while the machine is stopped.
        # Never guess a smaller value: guessing could append a row twice.
        n = int(self._tape.count())
        if n < 0:
            raise RuntimeError("tape reported a negative row count")
        return min(n, F.NROWS)

    def _recover_rollback(self):
        rec = F.parse_rollback(self._card.read(F.RB_HDR_PAGE))
        if rec is None or rec.state == F.RB_DONE:
            return
        live = bytes(self._card.read(rec.idx))
        if F.digest(live) not in (rec.old, rec.new):
            payload = bytes(self._card.read(F.RB_DATA_PAGE))
            if F.digest(payload) == rec.old:
                self._card.write(rec.idx, payload)
        self._card.write(F.RB_HDR_PAGE,
                         F.encode_rollback(F.RB_DONE, rec.idx,
                                           rec.old, rec.new))

    def _load_slots(self):
        for si, (hdr_page, data_page) in enumerate(F.SLOTS):
            rec = F.parse_slot(self._card.read(hdr_page))
            if rec is None or rec.idx in self._overlays:
                continue
            payload = bytes(self._card.read(data_page))
            if F.digest(payload) != rec.digest:
                continue
            self._overlays[rec.idx] = payload
            self._slot_of[rec.idx] = si
            self._slot_rows[si] = rec.idx

    def _forget_archived(self):
        with self._lock:
            for idx in [i for i in self._overlays if i < self._archived]:
                self._drop_overlay(idx)

    # -- inspection -------------------------------------------------------

    def inspect(self):
        """Return ``(live rows by number, largest seam gap)`` at one instant."""
        with self._lock:
            rows = [bytes(self._card.read(i)) for i in range(F.NROWS)]
            return rows, F.seam_gap(rows)

    # -- rescan -----------------------------------------------------------

    def rescan(self, idx, row):
        """Replace live row ``idx`` with ``row``; returning means confirmed."""
        if isinstance(idx, bool) or not isinstance(idx, int):
            raise ValueError("row number must be an int")
        if not 0 <= idx < F.NROWS:
            raise ValueError("row number %r out of range" % (idx,))
        if not F.row_ok(row):
            raise ValueError("row must be exactly %d bytes" % F.PAGE)
        data = bytes(row)

        with self._lock:
            live = bytes(self._card.read(idx))
            if live == data:
                return
            if self._frozen and idx >= self._archived:
                self._ensure_overlay(idx, live)
            self._write_field(idx, live, data)

    def _write_field(self, idx, old, new):
        old_digest = F.digest(old)
        new_digest = F.digest(new)
        self._card.write(F.RB_DATA_PAGE, old)
        self._card.write(F.RB_HDR_PAGE,
                         F.encode_rollback(F.RB_PENDING, idx,
                                           old_digest, new_digest))
        self._card.write(idx, new)
        self._card.write(F.RB_HDR_PAGE,
                         F.encode_rollback(F.RB_DONE, idx,
                                           old_digest, new_digest))

    def _ensure_overlay(self, idx, live):
        if idx in self._overlays:
            return
        si = self._free_slot()
        if si is None:
            raise RuntimeError("handover sheet has no free slot")
        hdr_page, data_page = F.SLOTS[si]
        self._card.write(data_page, live)
        self._card.write(hdr_page, F.encode_slot(idx, F.digest(live)))
        self._overlays[idx] = live
        self._slot_of[idx] = si
        self._slot_rows[si] = idx

    def _free_slot(self):
        for si in range(len(self._slot_rows)):
            if self._slot_rows[si] is None:
                return si
        for si, idx in enumerate(self._slot_rows):
            if idx is not None and idx < self._archived:
                self._drop_overlay(idx)
                return si
        return None

    def _drop_overlay(self, idx):
        self._overlays.pop(idx, None)
        si = self._slot_of.pop(idx, None)
        if si is not None:
            self._slot_rows[si] = None

    # -- freeze -----------------------------------------------------------

    def freeze(self):
        """Pin the handover sheet; further calls keep the same sheet."""
        with self._lock:
            if self._frozen:
                return
            # A lost/partial freeze marker may be retried: ship only becomes
            # possible once this write has returned.
            self._card.write(F.FREEZE_PAGE, F.encode_freeze())
            self._frozen = True

    # -- ship -------------------------------------------------------------

    def ship(self):
        """Append the handover sheet, in row order, to the end of the roll."""
        if not self._frozen:
            raise RuntimeError("freeze() must be confirmed before ship()")
        with self._ship_lock:
            if not self._frozen:
                raise RuntimeError("freeze() must be confirmed before ship()")
            self._ship_loop()

    def _ship_loop(self):
        while True:
            n = self._read_count()
            with self._lock:
                self._archived = max(self._archived, n)
                # Rows the roll already carries no longer need their sheet
                # copies, even when a receipt was lost before we noticed.
                for idx in [i for i in self._overlays if i < n]:
                    self._drop_overlay(idx)
            if n >= F.NROWS:
                return
            with self._lock:
                row = self._overlays.get(n)
                if row is None:
                    row = bytes(self._card.read(n))
            self._tape.append(row)
            after = self._read_count()
            with self._lock:
                self._archived = max(self._archived, after)
                if n < self._archived:
                    self._drop_overlay(n)
            if after <= n:
                raise RuntimeError("tape append returned without progress")

    # -- handover sheet value --------------------------------------------

    def sheet(self):
        """The 64 rows of the frozen handover sheet (for tests and demos)."""
        with self._lock:
            rows = []
            for i in range(F.NROWS):
                rows.append(self._overlays.get(i, bytes(self._card.read(i))))
            return rows

    @property
    def frozen(self):
        return self._frozen
