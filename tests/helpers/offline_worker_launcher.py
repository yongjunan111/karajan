"""Subprocess test entry point: real identity checks, authored offline latest."""

import runpy
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root))
from lib import cli_latest

cli_latest.require_latest = lambda identity, provider="codex": {
    "version": identity["version"],
    "source": "offline test fixture",
}
runpy.run_path(str(root / "lib" / "worker_launch.py"), run_name="__main__")
