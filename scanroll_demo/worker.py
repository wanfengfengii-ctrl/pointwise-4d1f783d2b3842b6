"""The collection child process the demo hard-stops mid-shipment.

Run as ``python3 -m scanroll_demo.worker <dir> <mode>`` where ``mode`` is
``before`` (stopped before the target row is stable on the roll) or ``after``
(the target row is stable but its receipt was lost).  The worker announces the
stop with a marker file and then waits to be killed, so the parent controls
the exact instant of the hard stop.
"""

import os
import sys
import time

import scanroll

from ._media import FileCard, FileTape

PAGE = 4096
TARGET_ROW = 1


class PausingTape(object):
    """A roll that stops at the target row and never hands back its receipt."""

    def __init__(self, path, mode, marker):
        self._tape = FileTape(path)
        self._mode = mode
        self._marker = marker

    def count(self):
        return self._tape.count()

    def close(self):
        self._tape.close()

    def append(self, row):
        n = self._tape.count()
        if n == TARGET_ROW:
            self._stop(row)
        self._tape.append(row)

    def _stop(self, row):
        if self._mode == "after":
            self._tape.append(row)          # stable on the roll ...
        self._signal()                      # ... but this process stops here
        time.sleep(3600)

    def _signal(self):
        # Publish the marker atomically: a reader must never see an empty file.
        tmp = self._marker + ".tmp"
        with open(tmp, "w", encoding="ascii") as fh:
            fh.write("%d\n" % self._tape.count())
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self._marker)


def main(argv):
    if len(argv) != 3 or argv[2] not in ("before", "after"):
        sys.stderr.write("usage: python3 -m scanroll_demo.worker DIR before|after\n")
        return 2
    workdir, mode = argv[1], argv[2]
    marker = os.path.join(workdir, "stop.marker")
    card = FileCard(os.path.join(workdir, "card.bin"))
    tape = PausingTape(os.path.join(workdir, "tape.bin"), mode, marker)
    try:
        desk = scanroll.open(card, tape)
        desk.freeze()
        desk.ship()
    except KeyboardInterrupt:
        return 1
    finally:
        card.close()
        tape.close()
    return 1   # only reached if the stop did not happen as planned


if __name__ == "__main__":
    sys.exit(main(sys.argv))
