"""In-memory and file-backed card/tape doubles used by tests and the demo."""

import os
import threading

PAGE = 4096
SIZE = 72 * PAGE


class MemoryCard(object):
    def __init__(self, init=None, tombstone=None):
        self.pages = bytearray(init if init is not None else SIZE)
        self.tombstone = tombstone or (lambda p: False)
        self.touched = set()
        self.lock = threading.RLock()

    def read(self, p):
        with self.lock:
            return bytes(self.pages[p * PAGE:(p + 1) * PAGE])

    def write(self, p, b):
        b = bytes(b)
        if len(b) != PAGE:
            raise ValueError("bad page length")
        with self.lock:
            if self.tombstone(p):
                raise KeyboardInterrupt("power stop")
            self.pages[p * PAGE:(p + 1) * PAGE] = b
            self.touched.add(p)
            if self.tombstone(p):
                raise KeyboardInterrupt("power stop after full page")


class PrefixTornCard(MemoryCard):
    """A card that simulates a stop that leaves a prefix of a write."""

    def __init__(self, init=None, torn_page=None, cut=None):
        MemoryCard.__init__(self, init)
        self.torn_page = torn_page
        self.cut = cut

    def write(self, p, b):
        b = bytes(b)
        with self.lock:
            if p == self.torn_page and self.cut is not None:
                cut = self.cut
                self.pages[p * PAGE:p * PAGE + cut] = b[:cut]
                self.cut = None
                self.torn_page = None
                raise KeyboardInterrupt("power stop mid-page")
            self.pages[p * PAGE:(p + 1) * PAGE] = b


class MemoryTape(object):
    def __init__(self, count=0, stop_at=None):
        self.rows = [None] * count
        self.stop_at = stop_at      # hard stop before the row index is stable
        self.lost_receipt = None    # stable, but append raises afterwards
        self.lock = threading.Lock()

    def count(self):
        with self.lock:
            return len(self.rows)

    def append(self, row):
        row = bytes(row)
        with self.lock:
            n = len(self.rows)
            if self.stop_at is not None and n == self.stop_at:
                raise KeyboardInterrupt("tape stopped")
            self.rows.append(row)
            if self.lost_receipt is not None and len(self.rows) == self.lost_receipt:
                self.lost_receipt = None
                raise KeyboardInterrupt("receipt lost")


class FileCard(object):
    def __init__(self, path, size=SIZE):
        self.path = path
        self.fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
        if os.fstat(self.fd).st_size < size:
            os.ftruncate(self.fd, size)

    def read(self, p):
        return os.pread(self.fd, PAGE, p * PAGE)

    def write(self, p, b):
        os.pwrite(self.fd, bytes(b), p * PAGE)
        os.fsync(self.fd)

    def close(self):
        os.close(self.fd)


class FileTape(object):
    ROW = PAGE

    def __init__(self, path, rows_needed=None):
        self.path = path
        self.fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
        self.rows_needed = rows_needed or 64

    def count(self):
        n = os.fstat(self.fd).st_size // self.ROW
        return min(n, self.rows_needed)

    def append(self, row):
        n = self.count()
        if n >= self.rows_needed:
            return
        os.pwrite(self.fd, bytes(row), n * self.ROW)
        os.fsync(self.fd)

    def close(self):
        os.close(self.fd)


class ChildTape(object):
    """Tape proxy whose append runs in a forked child that can be killed."""

    def __init__(self, path, rows_needed=None):
        self.path = path
        self.rows_needed = rows_needed or 64

    def _count(self):
        try:
            return min(os.stat(self.path).st_size // PAGE, self.rows_needed)
        except FileNotFoundError:
            return 0

    def count(self):
        return self._count()

    def append(self, row):
        import subprocess
        import sys
        row = bytes(row)
        n = self._count()
        if n >= self.rows_needed:
            return
        payload = row

        def run():
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o666)
            os.pwrite(fd, payload, n * PAGE)
            os.fsync(fd)
            os.close(fd)

        pid = os.fork()
        if pid == 0:
            try:
                run()
            finally:
                os._exit(0)
        os.waitpid(pid, 0)
