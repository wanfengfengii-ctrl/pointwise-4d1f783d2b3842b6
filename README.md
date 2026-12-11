# scanroll

A small, dependency-free Python library for a line-scan inspection desk that
hands its work over to the next shift.

```python
import scanroll

desk = scanroll.open(card, tape)   # same card, same roll -> same shift state
desk.rescan(i, row)                # replace live row i; returning = confirmed
rows, gap = desk.inspect()         # live field at one instant, plus seam gap
desk.freeze()                      # pin this shift's handover sheet
desk.ship()                        # append the sheet, in row order, to the roll
```

## Media contract

* `card.read(p)` -> exactly 4096 bytes for page `p` (pages 0..71).
* `card.write(p, b)` covers page `p` and returns once the whole page is
  durable.  A hard stop *during* that call may leave an arbitrary-length
  prefix of `b` on the page.  Nothing else about the write is promised.
* `tape.count()` -> number of rows stable on the roll.  Always answerable,
  including while the roll machine is stopped.
* `tape.append(row)` -> appends one 4096-byte row at the tail; returns only
  once the row is stable.  A hard stop may lose that receipt.

The card is 72 pages (294912 bytes) in total; only those pages are ever used.
Any `card`/`tape` object with the methods above works; the demo ships file
backed ones and the tests use in-memory doubles.

## What is guaranteed

* **One process, many threads.**  `rescan`, `inspect`, `freeze` and `ship` may
  be called concurrently.  At most one shipment runs at a time; rescans and
  inspection do not wait for the roll machine, so they work while it is
  stopped before or after a row is stable.
* **Bounded live state.**  While rows are rescanned one by one and shipped,
  at most two rows are simultaneously "not yet on the roll and rescanned after
  the freeze".  The whole persistent state therefore fits in the 72 card pages.
* **Freeze pins the sheet.**  `freeze()` pins the whole field as the handover
  sheet at one instant.  Reopening or freezing again keeps that same sheet.
  Rescans after the freeze still change the live field and are visible to
  `inspect`, but a row that was not yet on the roll keeps its frozen value on
  the sheet.
* **Ship is resumable.**  `ship()` continues from `tape.count()` and stops at
  64 rows.  A second `ship()` on the same roll appends nothing.  A stable row
  whose receipt was lost is never appended twice; a row that was never stable
  is never skipped.
* **Crash-safe rescan.**  After a hard stop, reopening the same card keeps a
  confirmed rescan byte for byte.  An unconfirmed rescan may be either the old
  row or the new row, always whole — never a splice of the two.
* **Errors.**  `rescan` raises `ValueError` for an out-of-range row number or
  a row that is not exactly 4096 bytes, and leaves the field unchanged.
  `ship` without a confirmed freeze raises `RuntimeError` and leaves the roll
  empty.

### Worked example

Initial field: rows 0 and 1 are all 10 and all 20, every other row is 30.
Freeze, start shipping, let the roll machine stop after 1 or 2 rows, rescan
row 1 to all 80 there, then reopen and finish.  The paused live field and the
reopened live field both have seam gap 70 and row 1 = 80; the finished archive
has 64 rows, row 1 = 20 and seam gap 10.  `tests/test_scanroll.py` covers both
stop points, and `python3 -m scanroll_demo` reproduces them on files with a
hard-killed child process.

## Card layout

| pages  | use |
| ------ | --- |
| 0..63  | live field, page `i` is row `i` |
| 64     | freeze marker |
| 65, 66 | rollback header + pre-edit row for the rescan in flight |
| 67–70  | two frozen-sheet slots (header + payload) |
| 71     | spare |

Metadata pages are self-checksummed, so a torn write is simply invisible and
recovery falls back to the last complete record.  The rollback header stores
digests of the pre- and post-edit rows so recovery can keep a half-written
field page whole.

## Running

```bash
python3 -B -m unittest discover -s tests   # checks, non-zero on failure
python3 -B -m scanroll_demo                # file-based hard-stop demo
```
