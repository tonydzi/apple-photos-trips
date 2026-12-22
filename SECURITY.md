# Security policy

## Reporting a vulnerability

Please report security issues privately through a GitHub security advisory:
open https://github.com/tonydzi/apple-photos-trips/security/advisories/new
(repository tab **Security**, then **Report a vulnerability**). Do not open a public issue for a vulnerability.
You should get a first answer within 7 days.

## What this tool touches

- **Network:** none. The code opens no sockets and calls no service. Place names are not looked up.
- **Credentials:** none. The tool reads no API keys, tokens or passwords and needs no account.
- **Files:** it reads local Photos metadata only: `<library>/database/Photos.sqlite` of the library you name,
  opened read-only (SQLite `mode=ro` plus `PRAGMA query_only=ON`). It writes no files; the result goes to
  standard output. SQLite may touch the existing `-wal`/`-shm` lock files next to the database, so byte-for-byte
  filesystem immutability is not claimed. Pictures and videos are never opened, copied or exported.
- **Permissions:** macOS protects the Photos library. The tool works only after the user has granted Full Disk
  Access (or Photos access) to the terminal app that runs it, in System Settings, Privacy & Security. The tool
  never asks for, grants or changes a permission, and does not work around a refusal: a blocked library is an
  error with exit code 2.
- **Output:** the JSON contains location data: coordinates, timestamps, file names and asset identifiers of a
  person's photos. It stays on the machine unless you send it somewhere. The user decides where it goes; treat
  it like any other private location history (do not paste it into public issues, logs or third-party tools).
- **`tools/make_demo_library.py`:** writes a fake library with invented rows to the path you give and refuses
  to overwrite an existing path.

Relevant reports include, for example: an input that makes the reader modify the Photos database, run SQL taken
from an argument, read files outside the named library, or report an unreadable library as an empty result.

## Supported versions

Only the latest commit on `main` is supported.
