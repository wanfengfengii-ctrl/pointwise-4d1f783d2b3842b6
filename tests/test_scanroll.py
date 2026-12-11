import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import scanroll  # noqa: E402
from tests import support  # noqa: E402

PAGE = 4096
GOOD = bytes([30]) * PAGE


def initial():
    buf = bytearray(72 * PAGE)
    for i in range(64):
        v = 10 if i == 0 else 20 if i == 1 else 30
        buf[i * PAGE:(i + 1) * PAGE] = bytes([v]) * PAGE
    return buf


def fresh(**kw):
    card = support.MemoryCard(initial(), **kw)
    tape = support.MemoryTape()
    return card, tape, scanroll.open(card, tape)


class OpenContract(unittest.TestCase):
    def test_live_rows_match_initial_card(self):
        card, tape, desk = fresh()
        rows, gap = desk.inspect()
        self.assertEqual(len(rows), 64)
        self.assertEqual(rows[0], bytes([10]) * PAGE)
        self.assertEqual(rows[1], bytes([20]) * PAGE)
        self.assertEqual(rows[2], bytes([30]) * PAGE)
        self.assertEqual(gap, 10)

    def test_ship_before_freeze_fails_and_tape_stays_empty(self):
        card, tape, desk = fresh()
        with self.assertRaises(RuntimeError):
            desk.ship()
        self.assertEqual(tape.count(), 0)

    def test_open_is_idempotent(self):
        card, tape, desk = fresh()
        again = scanroll.open(card, tape)
        rows, _ = again.inspect()
        self.assertEqual(rows[0], bytes([10]) * PAGE)


class Validation(unittest.TestCase):
    def test_out_of_range(self):
        card, tape, desk = fresh()
        for bad in (-1, 64, 999):
            with self.assertRaises(ValueError):
                desk.rescan(bad, GOOD)
        rows, _ = desk.inspect()
        self.assertEqual(rows[0], bytes([10]) * PAGE)

    def test_bad_length(self):
        card, tape, desk = fresh()
        for bad in (b"", GOOD[:-1], GOOD + b"x", bytearray(PAGE - 1)):
            with self.assertRaises(ValueError):
                desk.rescan(1, bad)
        rows, _ = desk.inspect()
        self.assertEqual(rows[1], bytes([20]) * PAGE)

    def test_bad_index_type(self):
        card, tape, desk = fresh()
        with self.assertRaises(ValueError):
            desk.rescan("1", GOOD)


class SpecExample(unittest.TestCase):
    def _run(self, stop_at):
        card = support.MemoryCard(initial())
        tape = support.MemoryTape()
        desk = scanroll.open(card, tape)
        desk.freeze()
        tape.stop_at = stop_at
        with self.assertRaises(KeyboardInterrupt):
            desk.ship()
        self.assertEqual(tape.count(), stop_at)

        desk.rescan(1, bytes([80]) * PAGE)   # confirmed while tape is stopped
        rows, gap = desk.inspect()
        self.assertEqual(gap, 70)
        self.assertEqual(rows[1], bytes([80]) * PAGE)

        again = scanroll.open(card, tape)    # same card, same tape
        rows, gap = again.inspect()
        self.assertEqual(rows[1], bytes([80]) * PAGE)
        self.assertEqual(gap, 70)

        tape.stop_at = None
        again.ship()
        self.assertEqual(tape.count(), 64)
        self.assertEqual(tape.rows[1], bytes([20]) * PAGE)
        gaps = max(abs(tape.rows[i][-1] - tape.rows[i + 1][0]) for i in range(63))
        self.assertEqual(gaps, 10)

    def test_stop_after_row_0(self):
        self._run(1)

    def test_stop_after_row_1(self):
        self._run(2)

    def test_reopened_count_is_observed(self):
        for stop_at in (1, 2):
            card = support.MemoryCard(initial())
            tape = support.MemoryTape()
            desk = scanroll.open(card, tape)
            desk.freeze()
            tape.stop_at = stop_at
            with self.assertRaises(KeyboardInterrupt):
                desk.ship()
            self.assertEqual(scanroll.open(card, tape).inspect()[0][1],
                             bytes([20]) * PAGE)


class Shipment(unittest.TestCase):
    def test_ship_twice_keeps_roll(self):
        card, tape, desk = fresh()
        desk.freeze()
        desk.ship()
        first = list(tape.rows)
        desk.ship()
        self.assertEqual(tape.rows, first)
        self.assertEqual(tape.count(), 64)
        self.assertEqual([r[0] for r in tape.rows], [10, 20] + [30] * 62)

    def test_second_open_ships_nothing(self):
        card, tape, desk = fresh()
        desk.freeze()
        desk.ship()
        before = list(tape.rows)
        scanroll.open(card, tape).ship()
        self.assertEqual(tape.rows, before)

    def test_lost_receipt_does_not_duplicate(self):
        card, tape, desk = fresh()
        desk.freeze()
        tape.lost_receipt = 5
        with self.assertRaises(KeyboardInterrupt):
            desk.ship()
        self.assertEqual(tape.count(), 5)
        again = scanroll.open(card, tape)
        again.ship()
        self.assertEqual(tape.count(), 64)
        self.assertEqual([r[0] for r in tape.rows], [10, 20] + [30] * 62)


class TornTape(object):
    """A roll where a stop can leave a partial row past the last stable one."""

    def __init__(self):
        self.data = bytearray(64 * PAGE)
        self.stable = 0
        self.torn = False

    def count(self):
        return self.stable

    def append(self, row):
        off = self.stable * PAGE
        if self.torn:
            self.data[off:off + PAGE // 2] = bytes(row)[:PAGE // 2]
            self.torn = False
            raise KeyboardInterrupt("torn append")
        self.data[off:off + PAGE] = bytes(row)
        self.stable += 1

    def rows(self):
        return [bytes(self.data[i * PAGE:(i + 1) * PAGE]) for i in range(self.stable)]


class TornAppend(unittest.TestCase):
    def test_torn_tail_is_retried_not_counted(self):
        card = support.MemoryCard(initial())
        tape = TornTape()
        desk = scanroll.open(card, tape)
        desk.freeze()
        tape.torn = True
        with self.assertRaises(KeyboardInterrupt):
            desk.ship()
        self.assertEqual(tape.count(), 0)
        again = scanroll.open(card, tape)
        again.ship()
        self.assertEqual(tape.count(), 64)
        self.assertEqual([r[0] for r in tape.rows()], [10, 20] + [30] * 62)


class TornCardWrite(unittest.TestCase):
    def test_torn_field_page_keeps_one_whole_row(self):
        for cut in (1, 100, 2048, 4095):
            card = support.PrefixTornCard(initial(), torn_page=3, cut=cut)
            tape = support.MemoryTape()
            desk = scanroll.open(card, tape)
            with self.assertRaises(KeyboardInterrupt):
                desk.rescan(3, bytes([90]) * PAGE)
            again = scanroll.open(card, tape)
            row = again.inspect()[0][3]
            self.assertEqual(row, bytes([30]) * PAGE)   # old row, whole
            # A retried rescan then takes effect.
            again.rescan(3, bytes([90]) * PAGE)
            self.assertEqual(again.inspect()[0][3], bytes([90]) * PAGE)

    def test_whole_page_persisted_without_receipt_is_kept_whole(self):
        card = support.PrefixTornCard(initial(), torn_page=3, cut=PAGE)
        tape = support.MemoryTape()
        desk = scanroll.open(card, tape)
        with self.assertRaises(KeyboardInterrupt):
            desk.rescan(3, bytes([90]) * PAGE)
        row = scanroll.open(card, tape).inspect()[0][3]
        self.assertIn(row, (bytes([30]) * PAGE, bytes([90]) * PAGE))

    def test_torn_rollback_data_page(self):
        card = support.PrefixTornCard(initial(), torn_page=66, cut=17)
        tape = support.MemoryTape()
        desk = scanroll.open(card, tape)
        with self.assertRaises(KeyboardInterrupt):
            desk.rescan(3, bytes([90]) * PAGE)
        again = scanroll.open(card, tape)
        self.assertEqual(again.inspect()[0][3], bytes([30]) * PAGE)
        again.rescan(3, bytes([90]) * PAGE)
        self.assertEqual(again.inspect()[0][3], bytes([90]) * PAGE)

    def test_torn_rollback_header(self):
        for cut in (1, 12, 4000):
            card = support.PrefixTornCard(initial(), torn_page=65, cut=cut)
            tape = support.MemoryTape()
            desk = scanroll.open(card, tape)
            with self.assertRaises(KeyboardInterrupt):
                desk.rescan(3, bytes([90]) * PAGE)
            again = scanroll.open(card, tape)
            self.assertEqual(again.inspect()[0][3], bytes([30]) * PAGE)


class FrozenSemantics(unittest.TestCase):
    def test_freeze_is_sticky_and_repeatable(self):
        card, tape, desk = fresh()
        desk.freeze()
        desk.rescan(0, bytes([99]) * PAGE)
        desk.freeze()
        swept = scanroll.open(card, tape)
        swept.freeze()
        self.assertEqual(swept.sheet()[0], bytes([10]) * PAGE)

    def test_sheet_survives_many_post_freeze_rescans(self):
        card, tape, desk = fresh()
        desk.freeze()
        desk.rescan(7, bytes([1]) * PAGE)
        desk.rescan(8, bytes([2]) * PAGE)
        desk.ship()
        archived = [r[0] for r in tape.rows]
        self.assertEqual(archived[7], 30)
        self.assertEqual(archived[8], 30)

    def test_rescan_before_freeze_is_the_sheet(self):
        card, tape, desk = fresh()
        desk.rescan(5, bytes([55]) * PAGE)
        desk.freeze()
        desk.ship()
        self.assertEqual(tape.rows[5], bytes([55]) * PAGE)

    def test_post_freeze_rescans_of_unsent_rows_are_live_not_sheet(self):
        card, tape, desk = fresh()
        desk.freeze()
        # Two rows already on the tape cannot be rescanned into the sheet.
        tape.stop_at = 5
        with self.assertRaises(KeyboardInterrupt):
            desk.ship()
        desk.rescan(40, bytes([7]) * PAGE)
        desk.rescan(41, bytes([8]) * PAGE)
        rows, gap = desk.inspect()
        self.assertEqual(rows[40], bytes([7]) * PAGE)
        tape.stop_at = None
        scanroll.open(card, tape).ship()
        self.assertEqual([r[0] for r in tape.rows][40], 30)
        self.assertEqual([r[0] for r in tape.rows][7], 30)


class Concurrency(unittest.TestCase):
    def test_rescan_and_inspect_during_blocked_append(self):
        card = support.MemoryCard(initial())
        release = threading.Event()
        started = threading.Event()

        class BlockingTape(support.MemoryTape):
            def append(self, row):
                started.set()
                release.wait(5)
                support.MemoryTape.append(self, row)

        tape = BlockingTape()
        desk = scanroll.open(card, tape)
        desk.freeze()
        err = []

        def ship():
            try:
                desk.ship()
            except BaseException as exc:  # pragma: no cover
                err.append(exc)

        t = threading.Thread(target=ship)
        t.start()
        self.assertTrue(started.wait(5))

        # The tape is stopped mid-append: rescans and inspection still work.
        desk.rescan(10, bytes([44]) * PAGE)
        rows, _ = desk.inspect()
        self.assertEqual(rows[10], bytes([44]) * PAGE)

        release.set()
        t.join(10)
        self.assertFalse(t.is_alive())
        self.assertFalse(err)
        self.assertEqual(tape.count(), 64)

    def test_many_threads_touch_the_bounded_two_slot_workload(self):
        card = support.MemoryCard(initial())
        tape = support.MemoryTape()
        desk = scanroll.open(card, tape)
        desk.freeze()

        # The guaranteed workload is two unsent, post-freeze-rescanned rows;
        # many threads keep rewriting those same two rows while inspection
        # runs, then one shipment carries the fixed sheet.
        def work(i):
            for k in range(50):
                desk.rescan(40 + (i % 2), bytes([(i + k) % 256]) * PAGE)
                desk.inspect()

        threads = [threading.Thread(target=work, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        rows, _ = desk.inspect()
        self.assertEqual(len(rows), 64)
        sheet = desk.sheet()
        self.assertEqual(sheet[40], bytes([30]) * PAGE)  # sheet intact
        desk.ship()
        self.assertEqual(tape.count(), 64)
        self.assertEqual(tape.rows[40], bytes([30]) * PAGE)
        self.assertEqual(tape.rows[41], bytes([30]) * PAGE)

if __name__ == "__main__":
    unittest.main()


class Footprint(unittest.TestCase):
    def test_only_the_72_card_pages_are_used(self):
        card, tape, desk = fresh()
        desk.rescan(0, bytes([1]) * PAGE)          # pre-freeze
        desk.freeze()
        desk.rescan(63, bytes([2]) * PAGE)         # post-freeze, unsent
        tape.stop_at = 3
        with self.assertRaises(KeyboardInterrupt):
            desk.ship()
        desk.rescan(50, bytes([3]) * PAGE)
        tape.stop_at = None
        scanroll.open(card, tape).ship()
        self.assertTrue(card.touched)
        self.assertLess(max(card.touched), 72)
        self.assertEqual(len(card.pages), 72 * PAGE)

    def test_two_unsent_post_freeze_rescans_at_once(self):
        card, tape, desk = fresh()
        desk.freeze()
        desk.rescan(20, bytes([1]) * PAGE)
        desk.rescan(21, bytes([2]) * PAGE)
        desk.ship()
        self.assertEqual(tape.rows[20], bytes([30]) * PAGE)
        self.assertEqual(tape.rows[21], bytes([30]) * PAGE)
        rows, _ = desk.inspect()
        self.assertEqual(rows[20], bytes([1]) * PAGE)


class SingleShipment(unittest.TestCase):
    def test_two_concurrent_ships_do_not_duplicate(self):
        card = support.MemoryCard(initial())
        tape = support.MemoryTape()
        desk = scanroll.open(card, tape)
        desk.freeze()
        errs = []

        def go():
            try:
                desk.ship()
            except BaseException as exc:  # pragma: no cover
                errs.append(exc)

        threads = [threading.Thread(target=go) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        self.assertFalse(errs)
        self.assertEqual(tape.count(), 64)
        self.assertEqual([r[0] for r in tape.rows], [10, 20] + [30] * 62)


class FreezeCrashes(unittest.TestCase):
    def test_torn_freeze_marker_does_not_freeze(self):
        for cut in (0, 1, 20, 4095):
            card = support.PrefixTornCard(initial(), torn_page=64, cut=cut)
            tape = support.MemoryTape()
            desk = scanroll.open(card, tape)
            with self.assertRaises(KeyboardInterrupt):
                desk.freeze()
            again = scanroll.open(card, tape)
            self.assertFalse(again.frozen)
            with self.assertRaises(RuntimeError):
                again.ship()
            self.assertEqual(tape.count(), 0)
            again.freeze()          # losing the receipt means: freeze again
            again.ship()
            self.assertEqual(tape.count(), 64)

    def test_torn_slot_payload_keeps_sheet_on_field(self):
        card = support.PrefixTornCard(initial(), torn_page=None, cut=None)
        tape = support.MemoryTape()
        desk = scanroll.open(card, tape)
        desk.freeze()
        card.torn_page = 68          # slot 0 payload
        card.cut = 100
        with self.assertRaises(KeyboardInterrupt):
            desk.rescan(9, bytes([66]) * PAGE)
        again = scanroll.open(card, tape)
        self.assertEqual(again.inspect()[0][9], bytes([30]) * PAGE)
        self.assertEqual(again.sheet()[9], bytes([30]) * PAGE)
        again.rescan(9, bytes([66]) * PAGE)
        again.ship()
        self.assertEqual(tape.rows[9], bytes([30]) * PAGE)

    def test_torn_slot_header_keeps_sheet_on_field(self):
        card = support.PrefixTornCard(initial(), torn_page=None, cut=None)
        tape = support.MemoryTape()
        desk = scanroll.open(card, tape)
        desk.freeze()
        card.torn_page = 67
        card.cut = 3
        with self.assertRaises(KeyboardInterrupt):
            desk.rescan(9, bytes([66]) * PAGE)
        again = scanroll.open(card, tape)
        self.assertEqual(again.inspect()[0][9], bytes([30]) * PAGE)
        again.ship()
        self.assertEqual(tape.rows[9], bytes([30]) * PAGE)


class Diagnostics(unittest.TestCase):
    def test_image_summary_matches_archive(self):
        card, tape, desk = fresh()
        desk.freeze()
        desk.ship()
        self.assertEqual(scanroll.image_summary(tape.rows),
                         scanroll.image_summary([bytes([10]) * PAGE,
                                                 bytes([20]) * PAGE]
                                                + [bytes([30]) * PAGE] * 62))
