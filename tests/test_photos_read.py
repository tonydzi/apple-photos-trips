"""Exercise the Photos reader and demo builder using synthetic SQLite libraries."""

import argparse
from contextlib import closing
import datetime as dt
import importlib.util
import json
import sqlite3
import sys
from pathlib import Path
from zoneinfo import ZoneInfoNotFoundError

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import photos_read as p


WINDOW = {"start": "2024-04-24", "end": "2024-04-25"}
COLUMNS = (
    "ZUUID TEXT, ZFILENAME TEXT, ZDATECREATED REAL, ZLATITUDE REAL, "
    "ZLONGITUDE REAL, ZTRASHEDSTATE INTEGER, ZHIDDEN INTEGER"
)
DEFAULT_DATE = "2024-04-24T12:00:00+00:00"


def asset(uuid, stamp=DEFAULT_DATE, lat=38.7, lon=-9.1, trashed=0, hidden=0):
    """Build a database row, accepting raw Cocoa timestamps for malformed dates."""
    if isinstance(stamp, str):
        stamp = (dt.datetime.fromisoformat(stamp) - p.EPOCH).total_seconds()
    return uuid, f"{uuid}.HEIC", stamp, lat, lon, trashed, hidden


@pytest.fixture
def make_library(tmp_path):
    """Create one synthetic library with caller-controlled rows and schema."""
    def build(rows=(), *, kind_column=False, schema=None):
        """Create the database and commit all supplied fixtures before returning."""
        library = tmp_path / "Some Library.photoslibrary"
        database = library / "database" / "Photos.sqlite"
        database.parent.mkdir(parents=True)
        if schema is None:
            columns = COLUMNS + (", ZKIND INTEGER" if kind_column else "")
            schema = f"CREATE TABLE ZASSET ({columns})"
        placeholders = ", ".join(["?"] * (8 if kind_column else 7))
        with closing(sqlite3.connect(database)) as writer, writer:
            writer.execute(schema)
            if rows:  # an empty batch would still compile the INSERT and fail on a custom schema
                writer.executemany(f"INSERT INTO ZASSET VALUES ({placeholders})", rows)
        return library, database

    return build


def request(library, command="select", **overrides):
    """Supply the parser's defaults for direct calls to the reader."""
    args = dict(
        library=str(library), command=command, zone="UTC", start=None, end=None,
        near=None, uuid=[], limit=30, gap_hours=24.0, split_km=50.0,
        min_photos=1, home=None,
    )
    args.update(overrides)
    return argparse.Namespace(**args)


def point(uuid, stamp, lat=10.0, lon=20.0):
    """Create a row in the format consumed by the pure trip clusterer."""
    return dict(uuid=uuid, created_utc=stamp, latitude=lat, longitude=lon)


def cli_result(capsys):
    """Read exactly one stdout JSON object and reject nonstandard constants."""
    def reject_constant(value):
        """Fail on NaN and infinities, which Python's decoder otherwise accepts."""
        pytest.fail(f"stdout contains a non-JSON constant: {value}")

    result = json.loads(capsys.readouterr().out, parse_constant=reject_constant)
    assert isinstance(result, dict)
    return result


@pytest.mark.parametrize("sql", [
    "DELETE FROM ZASSET",
    "INSERT INTO ZASSET VALUES ('new', 'new.HEIC', 0, 1, 1, 0, 0)",
])
def test_connect_refuses_writes(make_library, sql):
    """Guard against a Photos reader connection accepting DELETE or INSERT."""
    library, database = make_library([asset("original")])
    before = database.read_bytes()
    connection, _, _ = p.connect(library)
    with closing(connection):
        with pytest.raises(sqlite3.OperationalError):
            connection.execute(sql)
    assert database.read_bytes() == before


def test_queries_are_read_only_and_see_committed_wal(make_library):
    """Guard against changing the database or ignoring committed, uncheckpointed rows."""
    library, database = make_library([asset("original")])
    with closing(sqlite3.connect(database)) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        writer.execute("PRAGMA wal_autocheckpoint=0")
        before = database.read_bytes()
        with writer:
            writer.execute("INSERT INTO ZASSET VALUES (?, ?, ?, ?, ?, ?, ?)", asset("wal"))
        assert database.with_name(database.name + "-wal").stat().st_size > 32
        assert database.read_bytes() == before

        assert p.run(request(library, "probe"))["visible_assets"] == 2
        assert database.read_bytes() == before
        selected = p.run(request(library, **WINDOW))
        assert [row["uuid"] for row in selected["rows"]] == ["original", "wal"]
        assert database.read_bytes() == before
        trips = p.run(request(library, "trips", **WINDOW))
        assert [trip["photos"] for trip in trips["trips"]] == [2]
        assert database.read_bytes() == before


def test_visibility_across_commands(make_library):
    """Guard against counting or returning hidden, trashed, or unknown-visibility assets."""
    excluded = [
        asset("hidden", hidden=1),
        asset("trashed", trashed=1),
        asset("unknown-hidden", hidden=None),
        asset("unknown-trashed", trashed=None),
        asset("both-unknown", hidden=None, trashed=None),
    ]
    library, _ = make_library([asset("visible"), asset("no-gps", lat=None), *excluded])
    probe = p.run(request(library, "probe"))
    assert probe["visible_assets"] == 2
    assert probe["valid_gps"] == probe["no_valid_gps"] == 1
    assert probe["gps_coverage"] == 0.5
    assert probe["excluded_unknown_visibility_flags"] == 3

    selected = p.run(request(library, **WINDOW))
    assert selected["matched"] == 2
    assert [row["uuid"] for row in selected["rows"]] == ["no-gps", "visible"]
    explicit = p.run(request(library, uuid=[row[0] for row in excluded]))
    assert explicit["matched"] == 0
    assert explicit["rows"] == []

    trips = p.run(request(library, "trips", **WINDOW))
    assert trips["matched"] == 2
    assert trips["skipped_no_gps"] == 1
    assert [trip["sample_uuids"] for trip in trips["trips"]] == [["visible"]]
    for result in (selected, explicit, trips):
        assert result["visible_assets"] == 2
        assert result["excluded_unknown_visibility_flags"] == 3


def test_probe_empty_library(make_library):
    """Guard against division by zero or fabricated coverage for an empty library."""
    library, _ = make_library()
    probe = p.run(request(library, "probe"))
    assert probe["visible_assets"] == probe["valid_gps"] == probe["no_valid_gps"] == 0
    assert probe["gps_coverage"] is None


@pytest.mark.parametrize("lat,lon,expected", [
    (None, 1, False), (1, None, False), (float("nan"), 1, False),
    (1, float("inf"), False), (float("-inf"), 1, False),
    (-90.01, 1, False), (90.01, 1, False),
    (1, -180.01, False), (1, 180.01, False),
    (True, 1, False), (1, False, False), ("1", 1, False),
    (0, 0, False), (0, 1, True), (1, 0, True),
    (-90, -180, True), (90, 180, True),
])
def test_valid_gps(lat, lon, expected):
    """Guard coordinate validation, including poles, sentinels, and boolean inputs."""
    assert p.valid_gps(lat, lon) is expected


def test_select_uses_half_open_local_dates(make_library):
    """Guard the exact local-midnight boundaries and Lisbon's summer UTC offset."""
    library, _ = make_library([
        asset("before", "2024-04-23T22:59:59+00:00"),
        asset("start", "2024-04-23T23:00:00+00:00"),
        asset("late-utc", "2024-04-23T23:30:00+00:00"),
        asset("last", "2024-04-24T22:59:59+00:00"),
        asset("end", "2024-04-24T23:00:00+00:00"),
    ])
    lisbon = p.run(request(library, zone="Europe/Lisbon", **WINDOW))
    assert [row["uuid"] for row in lisbon["rows"]] == ["start", "late-utc", "last"]
    assert lisbon["rows"][1]["created_utc"] == "2024-04-23T23:30:00+00:00"
    assert lisbon["rows"][1]["created_in_zone"] == "2024-04-24T00:30:00+01:00"

    utc = p.run(request(library, **WINDOW))
    assert [row["uuid"] for row in utc["rows"]] == ["last", "end"]


def test_select_orders_rows_and_counts_beyond_limit(make_library):
    """Guard SQL time/UUID ordering, the display cap, and the complete row contract."""
    library, _ = make_library([
        (*asset("z"), 0),
        (*asset("a", lat=38.7, lon=None), 7),
        (*asset("old", "2024-04-24T01:00:00+00:00", lat=1, lon=2), 3),
    ], kind_column=True)
    limited = p.run(request(library, limit=2, **WINDOW))
    assert limited["matched"] == 3
    assert limited["shown"] == len(limited["rows"]) == 2
    assert limited["truncated"] is True
    assert [row["uuid"] for row in limited["rows"]] == ["old", "a"]
    valid, invalid = limited["rows"]
    assert (valid["latitude"], valid["longitude"]) == (1, 2)
    assert invalid["filename"] == "a.HEIC"
    assert invalid["created_utc"] == invalid["created_in_zone"] == DEFAULT_DATE
    assert invalid["latitude"] is invalid["longitude"] is None
    assert invalid["distance_km"] is None
    assert invalid["raw_media"] == {"ZKIND": 7}
    assert invalid["classification"] == invalid["captured_by_owner"] == "unknown"

    exact_fit = p.run(request(library, limit=3, **WINDOW))
    assert exact_fit["shown"] == exact_fit["matched"] == 3
    assert exact_fit["truncated"] is False


def test_select_near_uses_great_circle_and_ignores_invalid_gps(make_library):
    """Guard radius filtering and longitude distances at 60 degrees latitude."""
    library, _ = make_library([
        asset("center", lat=60, lon=10),
        asset("one-degree", lat=60, lon=11),
        asset("outside", lat=60, lon=12),
        asset("missing", lat=None, lon=10),
        asset("sentinel", lat=0, lon=0),
    ])
    result = p.run(request(library, near=[60, 10, 60]))
    assert result["matched"] == result["shown"] == 2
    assert [row["uuid"] for row in result["rows"]] == ["center", "one-degree"]
    center, offset = result["rows"]
    assert center["distance_km"] == 0
    assert offset["distance_km"] == pytest.approx(55.597, abs=0.01)
    assert offset["raw_media"] == {}


def test_select_binds_uuids_and_accepts_exactly_200(make_library):
    """Guard literal UUID matching and the inclusive upper limits for UUIDs and rows."""
    library, _ = make_library([asset("O'Brien"), asset("other")])
    hostile = p.run(request(library, uuid=["' OR 1=1 --"]))
    assert hostile["matched"] == hostile["shown"] == 0
    assert hostile["rows"] == []
    assert hostile["truncated"] is False

    uuids = ["O'Brien"] + [f"absent-{i}" for i in range(199)]
    literal = p.run(request(library, uuid=uuids, limit=200))
    assert literal["matched"] == 1
    assert [row["uuid"] for row in literal["rows"]] == ["O'Brien"]


@pytest.mark.parametrize("overrides,error", [
    ({}, ValueError),
    ({"start": "2024-04-24"}, ValueError),
    ({"end": "2024-04-25"}, ValueError),
    ({**WINDOW, "end": WINDOW["start"]}, ValueError),
    ({**WINDOW, "end": "2024-04-23"}, ValueError),
    ({**WINDOW, "zone": "No_Such_Zone/Photos_Test"}, (ZoneInfoNotFoundError, ValueError)),
    ({**WINDOW, "limit": 0}, ValueError),
    ({**WINDOW, "limit": 201}, ValueError),
    ({"uuid": ["same"] * 201}, ValueError),
    ({"near": [float("nan"), 10, 1]}, ValueError),
    ({"near": [60, 10, float("inf")]}, ValueError),
    ({"near": [91, 10, 1]}, ValueError),
    ({"near": [60, -181, 1]}, ValueError),
    ({"near": [60, 10, 0]}, ValueError),
    ({"near": [60, 10, 20001]}, ValueError),
    ({"command": "trips"}, ValueError),
    ({"command": "trips", "start": "2024-01-01", "end": "2025-01-02"}, ValueError),
    ({"command": "trips", **WINDOW, "home": [60, 181, 10]}, ValueError),
])
def test_bad_input_is_rejected_before_opening_library(tmp_path, monkeypatch, overrides, error):
    """Guard request validation before any attempt to open a Photos library."""
    def unexpected_connect(_library):
        """Make premature library access fail independently of the expected exception."""
        pytest.fail("invalid input reached p.connect")

    monkeypatch.setattr(p, "connect", unexpected_connect)
    with pytest.raises(error):
        p.run(request(tmp_path / "missing.photoslibrary", **overrides))


def test_missing_library_raises_without_creating_it(tmp_path):
    """Guard missing databases as errors and prevent accidental creation."""
    missing = tmp_path / "missing.photoslibrary"
    with pytest.raises(OSError):
        p.run(request(missing, "probe"))
    assert not missing.exists()


@pytest.mark.parametrize("schema", [
    "CREATE TABLE OTHER (id INTEGER)",
    f"CREATE TABLE ZASSET ({COLUMNS.rsplit(', ', 1)[0]})",
])
def test_unsupported_schema_is_reported(make_library, schema):
    """Guard the schema error for a missing table or a missing required column."""
    library, _ = make_library(schema=schema)
    with pytest.raises(ValueError, match="Unsupported schema"):
        p.run(request(library, "probe"))


def test_select_survives_null_and_overflowed_dates(make_library):
    """Guard malformed date conversion and count invalid dates beyond the display limit."""
    library, _ = make_library([
        asset("null", None),
        asset("normal"),
        asset("overflow", 1e300),
    ])
    uuids = ["null", "normal", "overflow"]
    result = p.run(request(library, uuid=uuids))
    assert result["matched"] == 3
    assert result["invalid_dates"] == 2
    by_uuid = {row["uuid"]: row for row in result["rows"]}
    for uuid in ("null", "overflow"):
        assert by_uuid[uuid]["created_utc"] is by_uuid[uuid]["created_in_zone"] is None
    assert by_uuid["normal"]["created_utc"] == DEFAULT_DATE
    assert p.run(request(library, uuid=uuids, limit=1))["invalid_dates"] == 2

    dated = p.run(request(library, **WINDOW))
    assert dated["invalid_dates"] == 0
    assert [row["uuid"] for row in dated["rows"]] == ["normal"]


@pytest.mark.parametrize("uuid,expected", [("present", 1), ("absent", 0)])
def test_cli_success_includes_zero_matches(make_library, capsys, uuid, expected):
    """Guard one strict JSON object and exit code zero for either successful outcome."""
    library, _ = make_library([asset("present")])
    assert p.main(["select", "--library", str(library), "--uuid", uuid]) == 0
    result = cli_result(capsys)
    assert result["status"] == "ok"
    assert result["matched"] == expected


@pytest.mark.parametrize("extra,error_type", [
    ([], "OSError"),
    (["--limit", "0"], "ValueError"),
])
def test_cli_runtime_errors_are_not_zero_matches(tmp_path, capsys, extra, error_type):
    """Guard the JSON error envelope for library and request-validation failures."""
    library = tmp_path / "missing.photoslibrary"
    assert p.main(["probe", "--library", str(library), *extra]) == 2
    result = cli_result(capsys)
    assert result["status"] == "error"
    assert result["matched"] is None
    assert result["error_type"] == error_type


@pytest.mark.parametrize("argv", [
    ["probe"],
    ["probe", "--limit", "not-an-integer"],
])
def test_cli_parse_errors_use_json_contract(tmp_path, capsys, argv):
    """Guard the JSON error contract even when argparse rejects the input."""
    if len(argv) > 1:
        argv = [*argv, "--library", str(tmp_path / "missing.photoslibrary")]
    assert p.main(argv) == 2
    result = cli_result(capsys)
    assert result["status"] == "error"
    assert result["matched"] is None
    assert result["error_type"]


def test_cli_rejects_nonfinite_output(tmp_path, monkeypatch, capsys):
    """Guard against printing an Infinity token or a partial success document."""
    def nonfinite_result(_args):
        """Return a numeric value that cannot be represented in strict JSON."""
        return {"status": "ok", "matched": 1, "distance_km": float("inf")}

    monkeypatch.setattr(p, "run", nonfinite_result)
    assert p.main(["probe", "--library", str(tmp_path / "unused.photoslibrary")]) == 2
    result = cli_result(capsys)
    assert result["status"] == "error"
    assert result["matched"] is None
    assert result["error_type"] == "ValueError"


def test_cluster_sorts_and_splits_only_above_gap():
    """Guard sorting, local trip timestamps, and a pause of exactly 24 hours."""
    first = point("first", "2024-04-23T23:30:00+00:00")
    second = point("second", "2024-04-24T23:30:00+00:00")
    third = point("third", "2024-04-25T23:30:01+00:00")
    trips = p.cluster_trips([third, second, first], zone="Europe/Lisbon")["trips"]
    assert [trip["photos"] for trip in trips] == [2, 1]
    assert [trip["sample_uuids"] for trip in trips] == [["first", "second"], ["third"]]
    assert trips[0]["start_utc"] == first["created_utc"]
    assert trips[0]["end_utc"] == second["created_utc"]
    assert trips[0]["start_in_zone"] == "2024-04-24T00:30:00+01:00"
    assert trips[0]["end_in_zone"] == "2024-04-25T00:30:00+01:00"


def test_cluster_splits_against_running_mean_and_reports_geometry():
    """Guard the moving mean, maximum radius, and three-UUID sample."""
    rows = [
        point("first", "2024-04-24T10:00:00+00:00", lat=10.0),
        point("second", "2024-04-24T11:00:00+00:00", lat=10.1),
        point("third", "2024-04-24T12:00:00+00:00", lat=10.2),
        point("fourth", "2024-04-24T13:00:00+00:00", lat=10.5),
        point("fifth", "2024-04-24T14:00:00+00:00", lat=10.7),
    ]
    # The fourth passes against the mean but would fail against the first point.
    # The fifth fails against the mean but would pass against the previous point.
    trips = p.cluster_trips(rows, split_km=50)["trips"]
    assert [trip["photos"] for trip in trips] == [4, 1]
    assert trips[0]["sample_uuids"] == ["first", "second", "third"]
    assert trips[0]["center_latitude"] == pytest.approx(10.2)
    assert trips[0]["center_longitude"] == pytest.approx(20.0)
    assert trips[0]["radius_km"] == pytest.approx(33.359, abs=0.002)
    assert trips[1]["center_latitude"] == pytest.approx(10.7)
    assert trips[1]["radius_km"] == 0


def test_cluster_skips_invalid_rows_and_drops_small_trips():
    """Guard skip counters and count discarded clusters with too few photos."""
    rows = [
        point("first", "2024-04-24T10:00:00+00:00"),
        point("second", "2024-04-24T11:00:00+00:00"),
        point("solo", "2024-04-27T10:00:00+00:00"),
        point("no-gps", DEFAULT_DATE, lat=0, lon=0),
        point("no-date", None),
        point("broken-date", "not-a-date"),
    ]
    result = p.cluster_trips(rows, min_photos=2)
    assert result["skipped_no_gps"] == 1
    assert result["skipped_no_date"] == 2
    assert result["dropped_small_trips"] == 1
    assert [trip["sample_uuids"] for trip in result["trips"]] == [["first", "second"]]


def test_cluster_empty_input():
    """Guard empty clustering and all three zero-valued counters."""
    assert p.cluster_trips([]) == {
        "trips": [], "skipped_no_gps": 0, "skipped_no_date": 0,
        "dropped_small_trips": 0,
    }


@pytest.mark.parametrize("overrides", [
    {"gap_hours": 0}, {"gap_hours": -1}, {"gap_hours": float("nan")},
    {"split_km": 0}, {"split_km": -1}, {"split_km": float("nan")},
    {"min_photos": 0},
])
def test_cluster_rejects_bad_thresholds_even_without_rows(overrides):
    """Guard validation of clustering thresholds before processing any photos."""
    with pytest.raises(ValueError):
        p.cluster_trips([], **overrides)


def test_trips_clusters_all_assets_then_applies_display_limit(make_library):
    """Guard the 366-day boundary, full clustering, trip caps, and home annotations."""
    library, _ = make_library([
        asset("home-a", "2024-04-24T10:00:00+00:00", lat=60, lon=10),
        asset("home-b", "2024-04-24T11:00:00+00:00", lat=60, lon=10),
        asset("away-a", "2024-04-24T12:00:00+00:00", lat=60, lon=12),
        asset("away-b", "2024-04-24T13:00:00+00:00", lat=60, lon=12),
    ])
    options = dict(
        start="2024-01-01", end="2025-01-01", home=[60, 10, 1], min_photos=2,
    )
    limited = p.run(request(library, "trips", limit=1, **options))
    assert limited["matched"] == 4
    assert limited["trips_total"] == 2
    assert limited["shown"] == len(limited["trips"]) == 1
    assert limited["truncated"] is True
    assert limited["trips"][0]["photos"] == 2
    assert limited["trips"][0]["near_home"] is True
    assert limited["trips"][0]["km_from_home"] == 0

    full = p.run(request(library, "trips", limit=2, **options))
    assert full["shown"] == full["trips_total"] == 2
    assert full["truncated"] is False
    assert full["trips"][0] == limited["trips"][0]
    assert full["trips"][1]["photos"] == 2
    assert full["trips"][1]["near_home"] is False
    assert full["trips"][1]["km_from_home"] == pytest.approx(111.19, abs=0.02)


@pytest.fixture
def demo_module():
    """Load the demo builder directly from its tools directory."""
    spec = importlib.util.spec_from_file_location(
        "make_demo_library", ROOT / "tools" / "make_demo_library.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_demo_library_works_with_reader(demo_module, tmp_path):
    """Guard the demo's documented visible counts and four chronological trips."""
    library = tmp_path / "Demo Library.photoslibrary"
    demo_module.build(library)

    probe = p.run(request(library, "probe"))
    assert probe["visible_assets"] == 19
    assert probe["valid_gps"] == 18
    assert probe["no_valid_gps"] == 1
    trips = p.run(request(
        library, "trips", start="2024-04-01", end="2024-06-01", zone="Europe/Lisbon",
    ))
    assert trips["matched"] == 19
    assert trips["trips_total"] == 4
    assert [trip["photos"] for trip in trips["trips"]] == [4, 8, 3, 3]


def test_demo_main_refuses_overwrite(demo_module, tmp_path, monkeypatch, capsys):
    """Guard exit code one and preservation of an existing destination."""
    destination = tmp_path / "Existing Library.photoslibrary"
    destination.mkdir()
    original = destination / "keep.txt"
    original.write_bytes(b"existing data")
    monkeypatch.setattr(sys, "argv", ["make_demo_library.py", str(destination)])

    assert demo_module.main() == 1
    assert "refusing to overwrite" in capsys.readouterr().err
    assert list(destination.iterdir()) == [original]
    assert original.read_bytes() == b"existing data"
