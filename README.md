# apple-photos-trips

"Where was I in April, and when exactly was that trip?" The answer is in your Apple Photos library, but the
Photos app will not give it to an AI agent, and scrolling a map by hand is slow.

This tool reads the metadata of a local Photos library (dates, GPS, UUIDs) and prints JSON: how much of the
library has a location, which photos match a date range or a place, and a list of trips grouped by time and
distance. It also ships as an agent skill, so Claude Code, Codex, Cursor or Gemini CLI can answer
"where was I and when", "find the photos of that trip" and "list my trips by date".

- Read-only. It never exports a picture and never changes the Photos library.
- Python 3.9+, standard library only. No network, no API keys, no account.
- Bounded queries only: a date range, a GPS radius or explicit UUIDs, at most 200 rows shown.
- An unreadable library is an error with exit code 2, never an empty result.

## Quickstart

Try it on a fake library first (21 invented rows, no real photos needed):

```sh
git clone https://github.com/tonydzi/apple-photos-trips
cd apple-photos-trips
python3 tools/make_demo_library.py demo.photoslibrary
python3 scripts/photos_read.py probe --library demo.photoslibrary
python3 scripts/photos_read.py trips --library demo.photoslibrary --zone Europe/Lisbon \
    --start 2024-04-01 --end 2024-06-01 --home 38.72 -9.14 30
```

The probe prints counts (output shortened):

```json
{"schema": "apple-photos-trips/v1", "status": "ok", "visible_assets": 19, "valid_gps": 18,
 "no_valid_gps": 1, "gps_coverage": 0.9474, "excluded_unknown_visibility_flags": 0}
```

`trips` finds 4 clusters in the demo: home, a two-day trip, home again, a one-day trip. One of them:

```json
{"start_utc": "2024-04-24T10:00:00+00:00", "end_utc": "2024-04-25T14:00:00+00:00",
 "start_in_zone": "2024-04-24T11:00:00+01:00", "end_in_zone": "2024-04-25T15:00:00+01:00",
 "photos": 8, "center_latitude": 41.1566, "center_longitude": -8.6179, "radius_km": 0.974,
 "sample_uuids": ["DEMO-0005", "DEMO-0006", "DEMO-0007"], "km_from_home": 274.568, "near_home": false}
```

Then point it at your own library on the Mac that holds it:

```sh
LIB="$HOME/Pictures/Photos Library.photoslibrary"
python3 scripts/photos_read.py probe --library "$LIB"
python3 scripts/photos_read.py trips --library "$LIB" --zone Europe/Lisbon --start 2024-04-01 --end 2024-06-01
python3 scripts/photos_read.py select --library "$LIB" --zone Europe/Lisbon --near 41.15 -8.61 5 --limit 30
```

macOS protects the Photos library. If you get `authorization denied` (exit 2), grant Full Disk Access to your
terminal app in System Settings, Privacy & Security, Full Disk Access, and restart the terminal.

## Commands and options

| Command | What it returns |
|---|---|
| `probe` | Counts only: visible assets, assets with valid GPS, GPS coverage |
| `select` | Assets that match a date range, a GPS radius and/or UUIDs (at least one is required) |
| `trips` | Photos of a date range grouped into trips by time gaps and distance |

| Flag | Meaning |
|---|---|
| `--library PATH` | The `.photoslibrary` folder (required, always explicit) |
| `--zone Europe/Lisbon` | IANA time zone of the place; dates are read as local midnights in it (default `UTC`) |
| `--start`, `--end` | Date range `YYYY-MM-DD`; start is included, end is **excluded**. Both or neither |
| `--near LAT LON KM` | Keep only assets with valid GPS within `KM` of the point (great-circle distance) |
| `--uuid UUID` | Exact asset UUID; repeat for several (max 200) |
| `--limit 30` | Rows (`select`) or trips (`trips`) to show, 1..200. `matched` / `trips_total` stay exact |
| `--gap-hours 24` | `trips`: a pause longer than this starts a new trip |
| `--split-km 50` | `trips`: a photo farther than this from the trip centre starts a new trip |
| `--min-photos 1` | `trips`: drop clusters with fewer photos (they are counted in `dropped_small_trips`) |
| `--home LAT LON KM` | `trips`: add `km_from_home` and `near_home` to every trip |

Exit code 0 means the query ran, also when it matched nothing. Exit code 2 means blocked access, a missing
library, an unsupported schema or bad input; stdout is then a JSON object with `"status": "error"` and
`"matched": null`.

## How it works

- It opens `<library>/database/Photos.sqlite` with SQLite `mode=ro` and `PRAGMA query_only=ON`, inside one read
  transaction, so the committed write-ahead log is included and recent photos are visible.
- It reads one table, `ZASSET`, and needs the columns `ZUUID`, `ZFILENAME`, `ZDATECREATED`, `ZLATITUDE`,
  `ZLONGITUDE`, `ZTRASHEDSTATE`, `ZHIDDEN`. If one is missing, it stops with `Unsupported schema`.
- Only rows that are neither hidden nor in the trash are counted or returned, also when you ask for a UUID.
- Photos timestamps count seconds from 2001-01-01 UTC. Each row carries the UTC time and the time in `--zone`.
- A coordinate is valid when it is a finite number inside the latitude/longitude range and not exactly (0, 0).
- All user values are bound SQL parameters. The radius filter runs in Python (haversine on a sphere).
- Trips: photos with a date and valid GPS are walked in time order. A new trip starts when the pause is longer
  than `--gap-hours` or the photo is farther than `--split-km` from the running centre (mean latitude and
  longitude) of the current trip. The same rule is available as a pure function, `cluster_trips(rows, ...)`.
- Optional columns such as `ZKIND` or `ZDURATION` are passed through as raw numbers in `raw_media`. They are not
  interpreted.

## Limits

- macOS only, and only on the Mac that holds the library. It reads an undocumented Apple database, so a future
  macOS can rename columns; the tool then stops with exit 2. Checked by the author on one real library
  (macOS 27.0.1) and on synthetic fixtures; other macOS versions are not verified.
- Metadata only. It does not look at pixels, read text in screenshots, recognize people or check whether an
  original is downloaded from iCloud.
- No place names. It returns coordinates; there is no geocoder and no network call.
- A photo in the library does not prove that the owner took it or was there. Shared albums, saved and imported
  pictures carry someone else's location. Every row says `captured_by_owner: unknown`.
- Zero matches does not prove absence. Photos without GPS are invisible to place queries and to `trips`.
- `visible_assets` is a count of database rows. It can differ from the number in the Photos app (burst frames
  are included, for example).
- The `trips` window is limited to 366 days per run. A trip that crosses the window edge is cut there.
- The trip centre is a plain mean, so it is wrong for clusters that straddle longitude 180.
- A date boundary at a local midnight that does not exist (rare daylight saving rules) is not rejected.
- Not ported from the internal version of this tool: picture export, text recognition, and a helper that
  re-runs the reader through a one-shot `launchd` job when an SSH session is blocked by macOS privacy
  protection. Over SSH you may need to run it from a local terminal instead.

## Install as an agent plugin or skill

The skill lives in [`skills/apple-photos-trips/SKILL.md`](skills/apple-photos-trips/SKILL.md) in the open Agent Skills
format (YAML frontmatter `name` + `description`). It covers when to use the skill, the steps, the checks to run
before saying done, and the known failure modes.
The skill calls `scripts/photos_read.py`, so the agent needs the repository (a plugin install brings it along).

- **Any agent, one command** ([skills CLI](https://github.com/vercel-labs/skills)):
  `npx skills add tonydzi/apple-photos-trips`
- **Claude Code plugin** (manifest `.claude-plugin/plugin.json`, marketplace `.claude-plugin/marketplace.json`):
  `/plugin install apple-photos-trips --marketplace tonydzi/apple-photos-trips`
  (older Claude Code: `/plugin marketplace add tonydzi/apple-photos-trips`, then `/plugin install apple-photos-trips@apple-photos-trips`).
- **Codex plugin** (manifest `.codex-plugin/plugin.json`, icon `assets/icon.png`): add this repository as a plugin
  source in Codex and install `apple-photos-trips`, or copy `skills/apple-photos-trips` into `~/.agents/skills/`.
- **Gemini CLI extension** (manifest `gemini-extension.json`):
  `gemini extensions install https://github.com/tonydzi/apple-photos-trips`
- **Manual:** copy `skills/apple-photos-trips` to `~/.claude/skills/` (Claude Code) or to the skills folder your agent reads,
  or point the agent at `SKILL.md` ("follow skills/apple-photos-trips/SKILL.md").

## Other scripts

- `tools/make_demo_library.py` writes the fake library used in the Quickstart.
- `tools/make_icon.py` redraws `assets/icon.png` with the standard library only.

## Security

See [SECURITY.md](SECURITY.md): report through a private GitHub security advisory. The tool reads local Photos
metadata only, uses no network and no credentials, and needs Full Disk Access granted by you to the terminal.
The output contains location data; you decide where it goes.

## Tests

```sh
python3 -m pytest -q tests
```

The tests build a synthetic SQLite library in a temporary folder. They never touch a real Photos library.

## Who made this

Anton Dziatkovskii, engineer at Palo Alto AI Research Lab - https://github.com/tonydzi

## License

MIT, see [LICENSE.md](LICENSE.md). Copyright 2026 Anton Dziatkovskii ([github.com/tonydzi](https://github.com/tonydzi)),
Palo Alto AI Research Lab.
