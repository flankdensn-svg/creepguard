import os
import subprocess
import sys
from pathlib import Path

import pytest

from creepguard import __version__
from creepguard.cli import main


def test_module_help():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-m", "creepguard.cli", "--help"],
        cwd=root,
        env={**os.environ, "PYTHONPATH": "src", "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr
    for name in ("doctor", "inspect", "fix", "verify", "rollback", "report", "mcp"):
        assert name in result.stdout


def test_invalid_command():
    with pytest.raises(SystemExit) as exc:
        main(["invalid-command"])
    assert exc.value.code == 64


def test_version():
    assert __version__ == "0.1.0"
