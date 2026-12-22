"""Test local date boundaries against a generated demo library."""

import json
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "photos_read.py"
BUILDER = ROOT / "tools" / "make_demo_library.py"


@pytest.fixture
def library(tmp_path):
    """Create a fresh fake Photos library using the builder CLI."""
    path = tmp_path / "demo.photoslibrary"
    result = subprocess.run(
        [sys.executable, str(BUILDER), str(path)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return path


def test_tokyo_minimum_date_returns_json_error(library):
    """Report an unrepresentable UTC boundary as a structured error."""
    result = subprocess.run(
        [
            sys.executable, str(SCRIPT), "select",
            "--library", str(library),
            "--zone", "Asia/Tokyo",
            "--start", "0001-01-01",
            "--end", "0001-01-02",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["status"] == "error"
    assert report["matched"] is None


def test_ordinary_date_range_remains_valid(library):
    """Keep normal date selection working."""
    result = subprocess.run(
        [
            sys.executable, str(SCRIPT), "select",
            "--library", str(library),
            "--zone", "Asia/Tokyo",
            "--start", "2024-04-24",
            "--end", "2024-04-25",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["status"] == "ok"
