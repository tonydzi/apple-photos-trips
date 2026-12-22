"""Exercise trip option parsing with a synthetic missing library path."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import photos_read as p


@pytest.mark.parametrize("option", ["--gap-hours", "--split-km"])
@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "-inf"])
def test_invalid_trip_option_is_refused_before_the_library(tmp_path, capsys, option, value):
    """Guard that a bad trip threshold is named as a usage error (JSON, exit 2) before the library is opened.

    The parser of this tool turns usage errors into the JSON error object instead of exiting, so the
    proof is the error text: it must name the option, not the missing library.
    """
    library = tmp_path / "missing.photoslibrary"

    result = p.main(["trips", "--library", str(library), f"{option}={value}"])

    assert result == 2
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["status"] == "error"
    assert f"argument {option}:" in report["error"]


def test_valid_trip_options_reach_library_check(tmp_path, capsys):
    """Guard acceptance of positive fractions and the normal missing-library response."""
    library = tmp_path / "missing.photoslibrary"

    result = p.main(
        ["trips", "--library", str(library), "--gap-hours", "0.5", "--split-km", "1.25"]
    )

    assert result == 2
    captured = capsys.readouterr()
    assert captured.err == ""
    report = json.loads(captured.out)
    assert report["status"] == "error"
    assert report["matched"] is None
    assert not library.exists()
    # A parser refusal would also give exit 2, so the proof is that the error is not a usage error.
    assert not report["error"].startswith("usage:")


@pytest.mark.parametrize("value", ["0", "-1", "abc"])
def test_invalid_min_photos_is_refused_before_the_library(tmp_path, capsys, value):
    """Guard that invalid photo counts produce a JSON argument error before library lookup."""
    library = tmp_path / "missing.photoslibrary"

    result = p.main(["trips", "--library", str(library), f"--min-photos={value}"])

    assert result == 2
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "error"
    assert "argument --min-photos:" in report["error"]


def test_valid_min_photos_reaches_library_check(tmp_path, capsys):
    """Guard that a positive photo count reaches the missing-library check."""
    library = tmp_path / "missing.photoslibrary"

    result = p.main(["trips", "--library", str(library), "--min-photos", "2"])

    assert result == 2
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "error"
    assert "argument --min-photos" not in report["error"]
