"""Playing a trip starts when they left, not at the last reading of the stop before it (#191)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_playback_starts_when_they_left():
    out = subprocess.run(["node", str(Path(__file__).parent / "playback-start.cjs")], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
