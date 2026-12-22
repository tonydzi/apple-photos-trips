#!/usr/bin/env python3
"""Read bounded Apple Photos metadata and group it into trips. Never exports media, never mutates Photos.

What it does: opens `<library>/database/Photos.sqlite` read-only and answers three questions as JSON on stdout:
  probe   how many visible assets the library has and how many carry usable GPS;
  select  which assets match a bounded date range, a GPS radius or explicit UUIDs (at most 200 rows shown);
  trips   where the photos of a bounded date range were taken, grouped into trips by time gaps and distance.
Why: an AI agent (or a person) can answer "where was I and when" from metadata alone, without exporting a
single picture and without any third-party package (Python 3.9+, standard library only).
Exit codes: 0 = the query ran (zero matches is still 0); 2 = blocked, missing library, unsupported schema or
bad input. A nonzero exit never means "no photos", it means "this tool could not judge".
Read-only details: SQLite URI `mode=ro` plus `PRAGMA query_only=ON`. `immutable=1` is deliberately NOT used,
because it would ignore the live write-ahead log and hide recent photos. SQLite may still touch existing
`-wal`/`-shm` lock files, so no byte-for-byte filesystem immutability is claimed.
Does NOT: read pixels, run OCR, check iCloud state, identify people, prove who took a photo, open the
network, or write any file.
"""
import argparse
import datetime as dt
import json
import math
from pathlib import Path
import sqlite3
import sys
from zoneinfo import ZoneInfo

# Photos stores timestamps as seconds since the Cocoa epoch (2001-01-01 UTC), not the Unix epoch.
EPOCH = dt.datetime(2001, 1, 1, tzinfo=dt.timezone.utc)
# Columns of ZASSET the reader cannot work without. A library that lacks one is "unsupported schema".
REQUIRED = {'ZUUID', 'ZFILENAME', 'ZDATECREATED', 'ZLATITUDE', 'ZLONGITUDE',
            'ZTRASHEDSTATE', 'ZHIDDEN'}
# Optional columns passed through untouched in `raw_media` when the schema has them. Their numeric
# values are NOT interpreted here (no guessed taxonomy of kinds, share states or burst picks).
OPTIONAL = ('ZKIND', 'ZKINDSUBTYPE', 'ZDURATION', 'ZUNIFORMTYPEIDENTIFIER', 'ZCLOUDISMYASSET',
            'ZSYNDICATIONSTATE', 'ZVISIBILITYSTATE', 'ZLIBRARYSCOPESHARESTATE', 'ZAVALANCHEPICKTYPE')
MAX_ROWS = 200         # hard cap for --limit and for the number of --uuid values
MAX_TRIP_DAYS = 366    # the trips command refuses a wider date window
SCHEMA = 'apple-photos-trips/v1'


def valid_gps(lat, lon):
    """True if (lat, lon) is a usable coordinate.

    Rejects non-numbers, NaN/infinity, out-of-range values and the exact (0, 0) pair, because Photos
    uses sentinels (for example -180/-180 or 0/0) for "no location". Does NOT check that the point is on land.
    """
    return (isinstance(lat, (int, float)) and isinstance(lon, (int, float))
            and not isinstance(lat, bool) and not isinstance(lon, bool)
            and math.isfinite(lat) and math.isfinite(lon)
            and -90 <= lat <= 90 and -180 <= lon <= 180
            and (lat, lon) != (0, 0))


def distance(lat, lon, x, y):
    """Great-circle distance in km between (lat, lon) and (x, y) on a sphere (haversine).

    Inputs are degrees. The result ignores altitude and the Earth's flattening (error well under 1%).
    """
    a, b = map(math.radians, (lat, x))
    h = math.sin((b - a) / 2) ** 2 + math.cos(a) * math.cos(b) * math.sin(math.radians(y - lon) / 2) ** 2
    return 6371.0088 * 2 * math.asin(math.sqrt(min(1, max(0, h))))


def connect(library):
    """Open the Photos database of `library` read-only and check its schema.

    Input: path to a `.photoslibrary` folder. Output: (connection, set of ZASSET column names, db path).
    Raises OSError when the database file is missing or unreadable, sqlite3.Error when macOS privacy
    protection blocks the open, ValueError when required columns are missing. Never creates a database.
    """
    path = Path(library).expanduser().resolve() / 'database' / 'Photos.sqlite'
    if not path.is_file():
        raise OSError('Library database missing or inaccessible: ' + str(path))
    con = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)
    try:
        con.execute('PRAGMA query_only=ON')  # second lock: even a writable handle would refuse writes
        con.row_factory = sqlite3.Row
        cols = {r[1] for r in con.execute('PRAGMA table_info(ZASSET)')}
    except sqlite3.Error:
        con.close()
        raise
    if not REQUIRED <= cols:
        con.close()
        raise ValueError('Unsupported schema; missing: ' + ','.join(sorted(REQUIRED - cols)))
    return con, cols, path


def cocoa_to_iso(value, zone):
    """Convert a Cocoa-epoch number of seconds into (utc_iso, local_iso) strings.

    `zone` is a tzinfo. Returns (None, None) when the stored value is NULL, not a number or out of range,
    so a damaged row is reported instead of crashing the whole query.
    """
    try:
        stamp = EPOCH + dt.timedelta(seconds=value)
        return stamp.isoformat(), stamp.astimezone(zone).isoformat()
    except (TypeError, ValueError, OverflowError):
        return None, None


def _positive_number(text):
    """argparse type for --gap-hours and --split-km: a finite number above zero.

    Rejects the value while the command line is parsed (exit 2), before the library is opened.
    Does NOT replace the check inside cluster_trips, which guards direct callers. updated: 2026-12-22
    """
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError('expected a number, got %r' % text)
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError('must be a positive finite number, got %r' % text)
    return value


def _positive_int(text):
    """argparse type for --min-photos: a whole number from 1 up, refused before the library is opened.

    Does NOT replace the check inside cluster_trips, which guards direct callers. updated: 2026-12-22
    """
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError('expected a whole number, got %r' % text)
    if value < 1:
        raise argparse.ArgumentTypeError('must be 1 or more, got %r' % text)
    return value


def cluster_trips(rows, gap_hours=24.0, split_km=50.0, min_photos=1, zone='UTC'):
    """Group photo rows into trips: runs of photos that are close in time AND in space.

    Input `rows`: iterable of dicts with `uuid`, `created_utc` (ISO 8601 string with offset), `latitude`
    and `longitude` (the shape `select` returns). Rows are sorted by time here, so input order is free.
    Rule: walking through the photos in time order, a new trip starts when the pause since the previous
    photo is longer than `gap_hours`, or when the photo is farther than `split_km` from the running centre
    (mean latitude/longitude) of the current trip. Trips with fewer than `min_photos` photos are dropped
    and counted. `zone` (IANA name) only adds the local start/end strings.
    Output: dict with `trips` (time-ordered list of dicts: start_utc, end_utc, start_in_zone, end_in_zone,
    photos, center_latitude, center_longitude, radius_km, sample_uuids), `skipped_no_gps`,
    `skipped_no_date` and `dropped_small_trips`.
    Does NOT: name places (no geocoder, no network), prove the library owner was there, or handle
    clusters that straddle the 180th meridian (the mean longitude is wrong there).
    Raises ValueError for non-positive or non-finite thresholds.
    """
    for name, value in (('gap_hours', gap_hours), ('split_km', split_km)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError(name + ' must be a positive number')
    if isinstance(min_photos, bool) or not isinstance(min_photos, int) or min_photos < 1:
        raise ValueError('min_photos must be an integer >= 1')
    tz = ZoneInfo(zone)
    points, no_gps, no_date = [], 0, 0
    for row in rows:
        try:
            when = dt.datetime.fromisoformat(row.get('created_utc'))
            if when.tzinfo is None:  # a naive stamp is read as UTC, the only zone this tool emits there
                when = when.replace(tzinfo=dt.timezone.utc)
        except (TypeError, ValueError):
            no_date += 1
            continue
        lat, lon = row.get('latitude'), row.get('longitude')
        if not valid_gps(lat, lon):
            no_gps += 1
            continue
        points.append((when, str(row.get('uuid')), lat, lon))
    points.sort(key=lambda p: (p[0], p[1]))

    groups, current, lat_sum, lon_sum = [], [], 0.0, 0.0
    for point in points:
        when, _, lat, lon = point
        if current:
            pause = (when - current[-1][0]).total_seconds()
            far = distance(lat, lon, lat_sum / len(current), lon_sum / len(current)) > split_km
            if pause > gap_hours * 3600 or far:
                groups.append(current)
                current, lat_sum, lon_sum = [], 0.0, 0.0
        current.append(point)
        lat_sum += lat
        lon_sum += lon
    if current:
        groups.append(current)

    trips, dropped = [], 0
    for group in groups:
        if len(group) < min_photos:
            dropped += 1
            continue
        clat = sum(p[2] for p in group) / len(group)
        clon = sum(p[3] for p in group) / len(group)
        trips.append(dict(
            start_utc=group[0][0].astimezone(dt.timezone.utc).isoformat(),
            end_utc=group[-1][0].astimezone(dt.timezone.utc).isoformat(),
            start_in_zone=group[0][0].astimezone(tz).isoformat(),
            end_in_zone=group[-1][0].astimezone(tz).isoformat(),
            photos=len(group),
            center_latitude=round(clat, 5), center_longitude=round(clon, 5),
            radius_km=round(max(distance(clat, clon, p[2], p[3]) for p in group), 3),
            sample_uuids=[p[1] for p in group[:3]]))
    return dict(trips=trips, skipped_no_gps=no_gps, skipped_no_date=no_date, dropped_small_trips=dropped)


def check_point(values, label):
    """Validate a [lat, lon, km] triple from the command line; raise ValueError with `label` in the text."""
    lat, lon, radius = values
    if not all(math.isfinite(v) for v in values) or not (
            -90 <= lat <= 90 and -180 <= lon <= 180 and 0 < radius <= 20000):
        raise ValueError('Invalid latitude, longitude or radius km for ' + label)


def run(args):
    """Validate the request, run it inside one read snapshot and return the result dict.

    Input: argparse-style namespace (command, library, zone, start, end, near, uuid, limit, and for trips
    gap_hours, split_km, min_photos, home). Output: JSON-ready dict with `status: ok`.
    All input checks happen BEFORE the library is opened, so bad input never touches the database.
    Raises ValueError/KeyError (bad input or zone), OSError/sqlite3.Error (library not readable).
    Only rows with ZTRASHEDSTATE=0 AND ZHIDDEN=0 are ever counted or returned; rows whose flags are NULL
    are excluded and counted separately.
    """
    zone = ZoneInfo(args.zone)
    near, uuids = getattr(args, 'near', None), list(getattr(args, 'uuid', None) or [])
    home = getattr(args, 'home', None)
    if bool(args.start) != bool(args.end):
        raise ValueError('Both --start and --end are required')
    bounds = None
    if args.start:
        # Local midnight of each date in the chosen zone; the range is half-open: start <= t < end.
        start, end = [dt.datetime.combine(dt.date.fromisoformat(v), dt.time(), zone)
                      for v in (args.start, args.end)]
        if start >= end:
            raise ValueError('--end must follow --start (exclusive)')
        bounds = [(v.astimezone(dt.timezone.utc) - EPOCH).total_seconds() for v in (start, end)]
    if near:
        check_point(near, '--near')
    if home:
        check_point(home, '--home')
    if isinstance(args.limit, bool) or not isinstance(args.limit, int) or not 1 <= args.limit <= MAX_ROWS:
        raise ValueError('--limit must be 1..%d' % MAX_ROWS)
    if len(uuids) > MAX_ROWS:
        raise ValueError('At most %d UUIDs' % MAX_ROWS)
    if args.command == 'select' and not (bounds or near or uuids):
        raise ValueError('Selection needs dates, --near or --uuid')
    if args.command == 'trips':
        if not bounds:
            raise ValueError('trips needs --start and --end')
        days = (dt.date.fromisoformat(args.end) - dt.date.fromisoformat(args.start)).days
        if days > MAX_TRIP_DAYS:
            raise ValueError('trips window is limited to %d days' % MAX_TRIP_DAYS)

    con, cols, path = connect(args.library)
    try:
        con.execute('BEGIN')  # one consistent read snapshot, including the committed WAL tail
        where = 'ZTRASHEDSTATE=0 AND ZHIDDEN=0'
        total = con.execute('SELECT count(*) FROM ZASSET WHERE ' + where).fetchone()[0]
        unknown_flags = con.execute('SELECT count(*) FROM ZASSET WHERE '
                                    'ZTRASHEDSTATE IS NULL OR ZHIDDEN IS NULL').fetchone()[0]
        gps = sum(valid_gps(*r) for r in con.execute(
            'SELECT ZLATITUDE,ZLONGITUDE FROM ZASSET WHERE ' + where))
        out = dict(schema=SCHEMA, status='ok',
                   queried_at=dt.datetime.now(dt.timezone.utc).isoformat(), library=str(path.parent.parent),
                   visible_assets=total, valid_gps=gps, no_valid_gps=total - gps,
                   excluded_unknown_visibility_flags=unknown_flags,
                   ownership_unverified_assets=total,
                   gps_coverage=round(gps / total, 4) if total else None,
                   blind_zone='GPS missing/invalid; pixels, iCloud freshness and identities not checked',
                   privacy='local personal metadata with locations; the user decides where it goes')
        if args.command == 'probe':
            return out

        # Every user value goes in as a bound parameter, never into the SQL text.
        params = []
        if bounds:
            where += ' AND ZDATECREATED >= ? AND ZDATECREATED < ?'
            params.extend(bounds)
        if uuids:
            where += ' AND ZUUID IN (' + ','.join('?' for _ in uuids) + ')'
            params.extend(uuids)
        fields = ['ZUUID', 'ZFILENAME', 'ZDATECREATED', 'ZLATITUDE', 'ZLONGITUDE']
        fields += [c for c in OPTIONAL if c in cols]
        rows, matched, invalid_dates = [], 0, 0
        keep_all = args.command == 'trips'  # trips must see every matching row, not only the shown ones
        for r in con.execute('SELECT ' + ','.join(fields) + ' FROM ZASSET WHERE ' + where +
                             ' ORDER BY ZDATECREATED,ZUUID', params):
            d = dict(r)
            lat, lon = d.pop('ZLATITUDE'), d.pop('ZLONGITUDE')
            located = valid_gps(lat, lon)
            km = None
            if near:
                # The radius filter runs in Python: SQLite has no trigonometry on a stock macOS build.
                if not located:
                    continue
                km = distance(lat, lon, near[0], near[1])
                if km > near[2]:
                    continue
            matched += 1
            utc, local = cocoa_to_iso(d.pop('ZDATECREATED'), zone)
            if utc is None:
                invalid_dates += 1
            if keep_all:
                rows.append(dict(uuid=d['ZUUID'], created_utc=utc,
                                 latitude=lat if located else None, longitude=lon if located else None))
            elif len(rows) < args.limit:
                rows.append(dict(uuid=d.pop('ZUUID'), filename=d.pop('ZFILENAME'),
                                 created_utc=utc, created_in_zone=local,
                                 latitude=lat if located else None, longitude=lon if located else None,
                                 distance_km=round(km, 3) if km is not None else None,
                                 raw_media=d, classification='unknown',
                                 captured_by_owner='unknown',
                                 visit_evidence='asset metadata only; shared/imported media possible'))
        out.update(zone=args.zone, start_inclusive=args.start, end_exclusive=args.end,
                   near=near, matched=matched, invalid_dates=invalid_dates,
                   negative_result='No matching accessible metadata does not prove absence of a visit')
        if not keep_all:
            out.update(shown=len(rows), truncated=matched > len(rows), rows=rows)
            return out

        gap = getattr(args, 'gap_hours', 24.0)
        split = getattr(args, 'split_km', 50.0)
        least = getattr(args, 'min_photos', 1)
        grouped = cluster_trips(rows, gap, split, least, args.zone)
        trips = grouped.pop('trips')
        if home:
            # A flag, not a filter: the caller sees every cluster and decides what "away" means.
            for trip in trips:
                away = distance(trip['center_latitude'], trip['center_longitude'], home[0], home[1])
                trip['km_from_home'] = round(away, 3)
                trip['near_home'] = away <= home[2]
        out.update(grouped, gap_hours=gap, split_km=split, min_photos=least, home=home,
                   trips_total=len(trips), shown=min(len(trips), args.limit),
                   truncated=len(trips) > args.limit, trips=trips[:args.limit])
        return out
    finally:
        con.close()


class JsonErrorParser(argparse.ArgumentParser):
    """ArgumentParser whose usage errors raise ValueError instead of exiting.

    Why: argparse normally prints plain text to stderr and exits. main() turns the ValueError into the
    same JSON error object as every other failure, so stdout is JSON for a bad command line too.
    --help is unchanged (it still prints the help text and exits 0).
    """

    def error(self, message):
        """Raise the usage problem as ValueError; never returns."""
        raise ValueError('usage: ' + message)


def build_parser():
    """Build the command-line parser (kept separate so tests and --help share one definition)."""
    p = JsonErrorParser(
        description='Read bounded Apple Photos metadata (read-only) and group photos into trips. '
                    'Prints JSON. Exit 0 = query ran, exit 2 = blocked, schema or input error.')
    p.add_argument('command', choices=['probe', 'select', 'trips'],
                   help='probe: counts and GPS coverage; select: matching assets; trips: clusters by time and place')
    p.add_argument('--library', required=True, help='path to the .photoslibrary folder')
    p.add_argument('--zone', default='UTC', help='IANA time zone of the place, e.g. Europe/Lisbon (default UTC)')
    p.add_argument('--start', help='first local date, inclusive (YYYY-MM-DD)')
    p.add_argument('--end', help='last local date, EXCLUSIVE (YYYY-MM-DD)')
    p.add_argument('--near', type=float, nargs=3, metavar=('LAT', 'LON', 'KM'),
                   help='keep only assets with valid GPS within KM of the point')
    p.add_argument('--uuid', action='append', default=[], help='exact asset UUID; repeat for several (max 200)')
    p.add_argument('--limit', type=int, default=30, help='rows or trips to show, 1..200 (default 30)')
    p.add_argument('--gap-hours', type=_positive_number, default=24.0,
                   help='trips: a pause longer than this starts a new trip (default 24)')
    p.add_argument('--split-km', type=_positive_number, default=50.0,
                   help='trips: a photo farther than this from the trip centre starts a new trip (default 50)')
    p.add_argument('--min-photos', type=_positive_int, default=1,
                   help='trips: drop clusters with fewer photos (default 1)')
    p.add_argument('--home', type=float, nargs=3, metavar=('LAT', 'LON', 'KM'),
                   help='trips: mark clusters whose centre is within KM of this point as near_home')
    return p


def main(argv=None):
    """Command-line entry: parse, run, print one JSON document, return the exit code.

    Any failure becomes a JSON object with `status: error` and `matched: null` plus exit code 2, so a
    caller can never mistake "could not read" for "nothing found". Serialization happens before
    printing, with NaN/infinity refused, so stdout is always valid JSON.
    """
    try:
        args = build_parser().parse_args(argv)
        out = run(args)
        serialized = json.dumps(out, ensure_ascii=False, allow_nan=False)
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, OverflowError) as exc:
        print(json.dumps(dict(schema=SCHEMA, status='error', error_type=type(exc).__name__, error=str(exc),
                              matched=None, blind_zone='Cannot judge this library'), ensure_ascii=False))
        return 2
    print(serialized)
    return 0 if out.get('status') == 'ok' else 2


if __name__ == '__main__':
    sys.exit(main())
