"""Fresh-process gate contrasts; no gate function is mocked, no model is invoked."""

import json
from pathlib import Path
import subprocess
import sys
import pytest


@pytest.mark.parametrize("mode", ["codex", "claude-api", "pinned", "pin-then-api"])
def test_fresh_process_gate_modes(tmp_path, mode):
    helper = Path(__file__).parent / "helpers/gate_probe.py"
    process = subprocess.run(
        [sys.executable, str(helper), str(tmp_path), mode], capture_output=True, text=True
    )
    assert process.returncode == 0, process.stderr
    result = json.loads(process.stdout)
    assert result["mode"] == mode and result["model_calls"] == 0
    if mode == "pinned":
        assert result["transport_events"] == []
        assert result["result"]["policy"] == "user-pinned-readiness-2.1.302-v1"
    else:
        assert len(result["transport_events"]) == 1
        assert result["result"]["official_latest"]["version"] == "9.8.7"
