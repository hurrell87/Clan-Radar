"""Tapping someone's live trip shows only the drive they're on, like any other trip (found by a tester on 0.9.8.12)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_a_live_trip_shows_only_that_drive():
    out = subprocess.run(["node", str(Path(__file__).parent / "live-trip.cjs")], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
