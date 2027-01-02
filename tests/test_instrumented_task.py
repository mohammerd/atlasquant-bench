import hashlib
import json
from pathlib import Path

from afab.runner import load_bars

ROOT = Path(__file__).resolve().parents[1]


def test_instrumented_task_pins_public_dataset_checksum_and_cutoff() -> None:
    task = json.loads(
        (ROOT / "tasks/afab-v0.2/backtest-integrity-001.json").read_text(encoding="utf-8")
    )
    environment = task["environment"]
    dataset = ROOT / environment["dataset_path"]

    assert hashlib.sha256(dataset.read_bytes()).hexdigest() == environment["dataset_sha256"]
    assert len(load_bars(dataset)) == 12
    assert task["checks"][0]["cutoff"] == environment["cutoff"]
