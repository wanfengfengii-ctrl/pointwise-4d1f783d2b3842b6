"""File-media helpers for the demo: a page card and an append-only roll."""

import os

PAGE = 4096
CARD_PAGES = 72
CARD_BYTES = CARD_PAGES * PAGE
ROWS = 64


class FileCard(object):
    def __init__(self, path):
        self.path = path
        self.fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
        if os.fstat(self.fd).st_size < CARD_BYTES:
            os.ftruncate(self.fd, CARD_BYTES)

    def read(self, p):
        return os.pread(self.fd, PAGE, p * PAGE)

    def write(self, p, b):
        b = bytes(b)
        if len(b) != PAGE:
            raise ValueError("card pages are %d bytes" % PAGE)
        os.pwrite(self.fd, b, p * PAGE)
        os.fsync(self.fd)

    def close(self):
        os.close(self.fd)


class FileTape(object):
    def __init__(self, path):
        self.path = path
        self.fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)

    def count(self):
        return min(os.fstat(self.fd).st_size // PAGE, ROWS)

    def append(self, row):
        row = bytes(row)
        if len(row) != PAGE:
            raise ValueError("tape rows are %d bytes" % PAGE)
        n = self.count()
        if n >= ROWS:
            return
        os.pwrite(self.fd, row, n * PAGE)
        os.fsync(self.fd)

    def close(self):
        os.close(self.fd)


def seed_card(path):
    """Write the initial 64 field rows with the example grey levels."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    os.ftruncate(fd, CARD_BYTES)
    for i in range(ROWS):
        value = 10 if i == 0 else 20 if i == 1 else 30
        os.pwrite(fd, bytes([value]) * PAGE, i * PAGE)
    os.fsync(fd)
    os.close(fd)


def read_roll(path):
    with open(path, "rb") as fh:
        data = fh.read()
    n = min(len(data) // PAGE, ROWS)
    return [data[i * PAGE:(i + 1) * PAGE] for i in range(n)]
