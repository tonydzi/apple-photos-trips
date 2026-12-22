#!/usr/bin/env python3
"""Create a tiny FAKE Photos library so you can try the reader without touching real photos.

What it does: makes `<out>/database/Photos.sqlite` with one `ZASSET` table holding 21 invented rows:
a home base in Lisbon, a two-day trip to Porto, a one-day trip to Madrid, one photo without GPS, one
hidden and one trashed photo. No pictures are created, only the metadata columns the reader queries.
Why: the README Quickstart and a first smoke test must not need access to anyone's real library.
Usage: python tools/make_demo_library.py demo.photoslibrary
Does NOT: overwrite an existing path (it exits 1), and does NOT produce a library the Photos app can open.
"""
import datetime as dt
import sqlite3
import sys
from pathlib import Path

EPOCH = dt.datetime(2001, 1, 1, tzinfo=dt.timezone.utc)  # Cocoa epoch used by Photos timestamps

# (label, latitude, longitude, first shot in UTC, number of shots, minutes between shots)
STOPS = [
    ('home', 38.7223, -9.1393, dt.datetime(2024, 4, 20, 9, 0), 4, 180),
    ('porto', 41.1496, -8.6109, dt.datetime(2024, 4, 24, 10, 0), 8, 240),
    ('home', 38.7223, -9.1393, dt.datetime(2024, 4, 27, 8, 0), 3, 120),
    ('madrid', 40.4168, -3.7038, dt.datetime(2024, 5, 2, 11, 0), 3, 90),
]


def cocoa(moment):
    """Seconds since the Cocoa epoch for a naive UTC datetime."""
    return (moment.replace(tzinfo=dt.timezone.utc) - EPOCH).total_seconds()


def build(out):
    """Write the fake library under `out` (a Path that must not exist yet) and return the row count."""
    (out / 'database').mkdir(parents=True)
    con = sqlite3.connect(out / 'database' / 'Photos.sqlite')
    con.execute('CREATE TABLE ZASSET (ZUUID TEXT, ZFILENAME TEXT, ZDATECREATED REAL, ZLATITUDE REAL, '
                'ZLONGITUDE REAL, ZTRASHEDSTATE INTEGER, ZHIDDEN INTEGER, ZKIND INTEGER)')
    rows, number = [], 0
    for label, lat, lon, first, shots, step in STOPS:
        for i in range(shots):
            number += 1
            # A few hundred metres of jitter so a trip has a visible radius.
            rows.append(('DEMO-%04d' % number, 'IMG_%04d.HEIC' % number,
                         cocoa(first + dt.timedelta(minutes=step * i)),
                         lat + 0.002 * i, lon - 0.002 * i, 0, 0, 0))
    when = cocoa(dt.datetime(2024, 4, 25, 12, 0))
    rows.append(('DEMO-NOGPS', 'IMG_NOGPS.HEIC', when, -180.0, -180.0, 0, 0, 0))   # Photos "no location" sentinel
    rows.append(('DEMO-HIDDEN', 'IMG_HIDDEN.HEIC', when, 41.15, -8.61, 0, 1, 0))  # hidden: never returned
    rows.append(('DEMO-TRASH', 'IMG_TRASH.HEIC', when, 41.15, -8.61, 1, 0, 0))    # trashed: never returned
    con.executemany('INSERT INTO ZASSET VALUES (?,?,?,?,?,?,?,?)', rows)
    con.commit()
    con.close()
    return len(rows)


def main():
    """Entry point: one argument, the folder to create. Returns the process exit code."""
    if len(sys.argv) != 2:
        print('usage: make_demo_library.py OUT.photoslibrary', file=sys.stderr)
        return 1
    out = Path(sys.argv[1])
    if out.exists():
        print('refusing to overwrite existing path: ' + str(out), file=sys.stderr)
        return 1
    print('%s: %d fake rows' % (out, build(out)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
