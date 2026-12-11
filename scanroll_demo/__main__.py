"""scanroll demo: a hard stop mid-shipment on real files, then a resume.

The demo stages a card and roll in a work directory and runs the collection
child as a separate process.  The child is hard-killed (SIGKILL) at one of two
instants around the receipt of a row that a rescan will touch:

* ``before`` -- the roll machine stopped before the target row was stable;
* ``after``  -- the target row is stable on the roll but the receipt was lost.

In both cases the parent rescans and inspects while the roll is stopped,
reopens the same directory, and ships to completion.  It prints the summary
and seam gap of the paused live sheet, the reopened live sheet and the roll as
actually read back, and exits non-zero if anything disagrees with the expected
acceptance result.
"""

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

import scanroll

from ._media import FileCard, FileTape, PAGE, read_roll, seed_card

EXPECTED_ARCHIVE = [10, 20] + [30] * 62
EXPECTED_LIVE_GAP = 70
EXPECTED_ARCHIVE_GAP = 10


def _summary(rows):
    return scanroll.image_summary(rows)


def _seam(rows):
    return scanroll.seam_gap(rows)


def _grey_heads(rows):
    return list(rows[:3])


def _await_stop(proc, marker, stop_timeout):
    """Wait until the child has published its stop marker; report the count."""
    deadline = time.time() + stop_timeout
    while True:
        try:
            with open(marker, "r", encoding="ascii") as fh:
                text = fh.read().strip()
        except FileNotFoundError:
            text = ""
        if text:
            try:
                return int(text)
            except ValueError:
                pass
        if proc.poll() is not None:
            raise RuntimeError("collection child exited before the stop marker")
        if time.time() > deadline:
            raise RuntimeError("collection child never announced its stop")
        time.sleep(0.005)


def run_scenario(workdir, mode, stop_timeout=30):
    """Run one hard-stop scenario; return a dict describing what was observed."""
    os.makedirs(workdir, exist_ok=True)
    card_path = os.path.join(workdir, "card.bin")
    tape_path = os.path.join(workdir, "tape.bin")
    marker = os.path.join(workdir, "stop.marker")
    seed_card(card_path)
    open(tape_path, "wb").close()

    # The collection child opens the same card and roll.
    proc = subprocess.Popen(
        [sys.executable, "-B", "-m", "scanroll_demo.worker", workdir, mode],
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        n_at_stop = _await_stop(proc, marker, stop_timeout)
    finally:
        # Whatever happened, the child must not outlive this run and keep the
        # card and roll open.
        try:
            os.kill(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(10)

    # First shift pauses: open the same card and roll, rescan row 1 while the
    # roll is stopped, and inspect.
    card = FileCard(card_path)
    tape = FileTape(tape_path)
    desk = scanroll.open(card, tape)
    paused_count = tape.count()
    live_rows, paused_gap = desk.inspect()
    desk.rescan(1, bytes([80]) * PAGE)
    live_rows, paused_gap = desk.inspect()
    card.close()
    tape.close()

    # The next shift reopens the same directory and sees the confirmed rescan.
    card = FileCard(card_path)
    tape = FileTape(tape_path)
    desk = scanroll.open(card, tape)
    reopened_rows, reopened_gap = desk.inspect()
    desk.ship()
    card.close()
    tape.close()

    archive = read_roll(tape_path)
    result = {
        "mode": mode,
        "stop_reported_count": n_at_stop,
        "paused_tape_count": paused_count,
        "reopened_tape_count": len(archive),
        "paused_gap": paused_gap,
        "reopened_gap": reopened_gap,
        "archive_gap": _seam(archive),
        "paused_summary": _summary(live_rows),
        "reopened_summary": _summary(reopened_rows),
        "archive_summary": _summary(archive),
        "archive_rows": [r[0] for r in archive],
    }
    result["ok"] = (
        len(archive) == 64
        and result["archive_rows"] == EXPECTED_ARCHIVE
        and paused_gap == EXPECTED_LIVE_GAP
        and reopened_gap == EXPECTED_LIVE_GAP
        and result["archive_gap"] == EXPECTED_ARCHIVE_GAP
        and len(reopened_rows) == 64
        and reopened_rows[1] == bytes([80]) * PAGE
        and paused_count in (1, 2)
        and reopened_rows[0] == bytes([10]) * PAGE
        and n_at_stop == paused_count
    )
    result["paused_greys"] = [r[0] for r in live_rows]
    result["reopened_greys"] = [r[0] for r in reopened_rows]
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python3 -m scanroll_demo")
    parser.add_argument("--workdir", default=None,
                        help="directory to stage card and roll (default: temp)")
    parser.add_argument("--keep", action="store_true",
                        help="keep the work directory after the run")
    args = parser.parse_args(argv)

    base = args.workdir or tempfile.mkdtemp(prefix="scanroll-demo-")
    if args.workdir and os.path.isdir(base):
        for mode in ("before", "after"):
            stale = os.path.join(base, mode)
            if os.path.isdir(stale):
                shutil.rmtree(stale)
    results = []
    ok = True
    for mode in ("before", "after"):
        workdir = os.path.join(base, mode)
        try:
            result = run_scenario(workdir, mode, stop_timeout=15)
        except Exception as exc:
            print("[%s] FAILED: %s" % (mode, exc))
            ok = False
            results.append({"mode": mode, "error": str(exc), "ok": False})
            continue
        results.append(result)
        print("[%s] stop reported count=%d, paused tape count=%d"
              % (mode, result["stop_reported_count"], result["paused_tape_count"]))
        print("  paused live sheet   = rows=64 greys=%s..%s summary=%s seam=%d"
              % (result["paused_greys"][:3], result["paused_greys"][-1],
                 result["paused_summary"], result["paused_gap"]))
        print("  reopened live sheet = rows=64 greys=%s..%s summary=%s seam=%d"
              % (result["reopened_greys"][:3], result["reopened_greys"][-1],
                 result["reopened_summary"], result["reopened_gap"]))
        print("  read-back archive   = rows=%d summary=%s seam gap=%d"
              % (len(result["archive_rows"]), result["archive_summary"],
                 result["archive_gap"]))
        print("  archive row greys   = %s (row 1 must be 20)"
              % _grey_heads(result["archive_rows"]))
        print("  -> %s" % ("OK" if result["ok"] else "MISMATCH"))
        ok = ok and result["ok"]

    keep_dir = args.keep or bool(args.workdir)
    if keep_dir:
        report = {"ok": ok, "results": results}
        report_path = os.path.join(base, "report.json")
        try:
            with open(report_path, "w", encoding="utf-8") as fh:
                json.dump(report, fh, ensure_ascii=False, indent=2)
            print("report: %s" % report_path)
        except OSError as exc:
            print("could not write report: %s" % exc)

    if not args.keep:
        for mode in ("before", "after"):
            shutil.rmtree(os.path.join(base, mode), ignore_errors=True)
        if not args.workdir:
            shutil.rmtree(base, ignore_errors=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
