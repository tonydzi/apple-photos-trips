---
name: apple-photos-trips
description: "Answer 'where was I and when', 'find the photos of that trip' and 'list my trips or places by date' from the local Apple Photos library on macOS. Read-only metadata (dates, GPS, UUIDs); never exports media or changes the library. Use when the user asks about trips, places or dates in their own Photos."
---

# Apple Photos trips: where was I and when

This skill reads the metadata of a local Apple Photos library (dates, GPS, UUIDs, file names) and turns it
into answers about trips and places. It runs one Python 3.9+ command (standard library only) on the Mac
that holds the library. It never reads pixels, never exports media and never changes the library.

The repository root is the folder that contains `scripts/photos_read.py`. If this skill was copied
without the repository, clone it first: `git clone https://github.com/tonydzi/apple-photos-trips`.

## When to use

- "Where was I in April 2024?" / "When was I in Porto?"
- "Find the photos of that trip to Madrid."
- "List my trips between two dates." / "Which places did I photograph last summer?"

Do not use it to look at pictures, read text in screenshots, recognize people, export or share media, or
edit albums. It only reads metadata. It also cannot run on Windows or Linux against a remote library:
run it on the Mac that owns the library (over SSH is fine).

## Steps

1. **Pick the library and probe it first.** Name the library explicitly; the usual path is
   `~/Pictures/Photos Library.photoslibrary`.
   ```sh
   python3 scripts/photos_read.py probe --library "$HOME/Pictures/Photos Library.photoslibrary"
   ```
   Exit 0 gives counts: `visible_assets`, `valid_gps`, `no_valid_gps`, `gps_coverage`. Exit 2 means the
   tool could not read the library (see Failure modes). It never means "no photos".
   `visible_assets` counts rows that are neither hidden nor in the trash; it can differ from the number
   the Photos app shows (burst frames are included, for example).
2. **Turn the question into a bounded query.** Every query needs a date range, a GPS radius or UUIDs.
   - Dates are a half-open range: `--start` is included, `--end` is excluded. To cover 24 April use
     `--start 2024-04-24 --end 2024-04-25`.
   - `--zone` is the IANA zone of the place visited, not of the computer (default UTC). A photo taken at
     00:30 in Lisbon is still the previous day in UTC.
   - "When was I at this place": `select --near LAT LON KM` without dates searches the whole library.
   ```sh
   python3 scripts/photos_read.py select --library "$LIB" --zone Europe/Lisbon \
       --start 2024-04-24 --end 2024-04-25 --limit 30
   python3 scripts/photos_read.py select --library "$LIB" --zone Europe/Lisbon --near 41.15 -8.61 5
   ```
   `matched` is the exact number of matches, `rows` holds at most `--limit` (max 200). When
   `truncated` is true, narrow the window instead of guessing about the rows you did not see.
3. **List trips.** For "list my trips" or "where was I", let the tool group photos:
   ```sh
   python3 scripts/photos_read.py trips --library "$LIB" --zone Europe/Lisbon \
       --start 2024-04-01 --end 2024-06-01 --home 38.72 -9.14 30
   ```
   A new trip starts when the pause since the previous photo is longer than `--gap-hours` (default 24)
   or the photo is farther than `--split-km` (default 50) from the centre of the current trip.
   Each trip has start, end, photo count, centre, radius and three sample UUIDs. `--home LAT LON KM`
   adds `near_home` and `km_from_home`, so you can separate real trips from everyday photos. Ask the
   user for their home area if you need it; do not guess it. The window is limited to 366 days: for
   several years run one query per year.
   Tune the thresholds to the question: a road trip needs a larger `--split-km` (300 or more) to stay
   one trip; a city break with a day at home in between needs a smaller `--gap-hours`.
   `--min-photos 3` drops one-off shots (for example a saved picture with a foreign location).
4. **Name the places yourself.** The tool gives coordinates, not place names (it has no geocoder and no
   network). Name a centre from your own knowledge only when you are sure, and say that the name is your
   reading of the coordinates. Give the coordinates with it.
5. **Fetch the photos of one trip** with a second `select` over that trip's dates and centre
   (`--start/--end` plus `--near CENTER_LAT CENTER_LON RADIUS`), or by `--uuid` (repeatable). Tell the
   user the UUIDs or file names; they open the photos in the Photos app themselves.
6. **Report with the limits.** Say: which library, the date range and zone, how many assets matched and
   how many you showed, the GPS coverage from the probe, and what the result does not prove:
   - A photo in the library does not prove the user took it or was there. Shared albums, saved and
     imported pictures carry someone else's location. Every row says `captured_by_owner: unknown`.
   - Zero matches means "nothing in the accessible metadata for this condition", not "was not there".
     Photos without GPS are invisible to place queries. Before a negative answer, try neighbouring
     dates and a wider radius, and say that it is still not proof.
   - Several Macs signed in to the same iCloud library are copies of one source, not independent
     evidence. Do not add their counts together.
7. **Keep the output private.** The JSON holds precise locations and times of a person's life. Do not
   paste it into issues, chats, logs or other tools unless the user asked for exactly that. Quote the few
   rows that answer the question.

## Checks before you say done

- The probe returned exit 0 for the library you name in the answer, and you quoted its GPS coverage.
- The date range in your answer matches the half-open range you queried, in the zone of the place.
- `truncated` was false, or you said plainly that you saw only part of the matches.
- Every place name you gave is marked as your reading of coordinates, with the coordinates next to it.
- A negative answer says "not found in the accessible metadata", never "you were not there".
- You did not export, copy or upload any media, and you did not paste the full JSON anywhere.

## Failure modes

- **Exit 2 with `authorization denied` or `unable to open database file`:** macOS privacy protection
  blocked the process. The user grants Full Disk Access to the terminal app (or to the exact program
  that runs Python) in System Settings, Privacy & Security, Full Disk Access, then restarts that app.
  Name the exact app and stop there for that library. Do not edit the TCC database, do not reset
  privacy settings, do not disable System Integrity Protection, do not copy the library elsewhere to
  get around the block. An SSH session may stay blocked even when a local terminal works.
- **Exit 2 with `Unsupported schema`:** this macOS version stores the columns under other names. Report
  the missing column names from the error. Do not rewrite the SQL on the fly against the live library.
- **Exit 2 with `Library database missing`:** wrong path, or the library lives on a disk that is not
  mounted. Ask for the path.
- **Zero matches where the user expects some:** wrong zone or an `--end` equal to the last day (it is
  exclusive), photos without GPS, a library that has not finished syncing, or the photos are hidden.
  Hidden and trashed assets are never returned, even by UUID.
- **One real trip split into many, or two trips merged:** adjust `--split-km` and `--gap-hours` and say
  which values you used.
- **A trip centre in the ocean near longitude 180:** the centre is a plain mean of coordinates, so it
  is wrong for clusters that straddle the antimeridian. Use `select` on the dates instead.
- **Midnight that does not exist:** in rare zones daylight saving time starts at 00:00. The tool does
  not reject such a boundary; use a one-day wider window and check `created_utc` of each row.
- **Video dates:** the stored creation date of an imported or edited video can differ from the day it
  was filmed. Treat a single video as weak evidence for a date.
