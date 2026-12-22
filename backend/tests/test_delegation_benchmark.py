import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.delegation_benchmark import summarize

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "scripts/demo/delegation-runs.json"


def test_cli_reports_outcomes_and_paired_deltas():
    completed = subprocess.run(
        [sys.executable, ROOT / "backend/scripts/delegation_benchmark.py", FIXTURE],
        check=True, capture_output=True, text=True,
    )
    assert json.loads(completed.stdout) == {
        "pairs": 2,
        "solo": {"passed": 1, "median_elapsed_ms": 105000, "median_tokens": 7250},
        "delegated": {"passed": 2, "median_elapsed_ms": 77500, "median_tokens": 10750},
        "delegated_minus_solo": {"median_elapsed_ms": -27500, "median_tokens": 3500},
    }


def test_rejects_missing_duplicate_and_invalid_measurements():
    first, second, *_ = json.loads(FIXTURE.read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match="must have both"):
        summarize([first])
    with pytest.raises(ValueError, match="duplicate strategy"):
        summarize([first, second, first])
    for change in ({"tokens": -1}, {"elapsed_ms": True}, {"passed": 1}, {"prompt": "private"}):
        with pytest.raises(ValueError, match="invalid run at row 2"):
            summarize([first, {**second, **change}])
