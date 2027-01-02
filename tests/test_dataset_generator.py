import csv
import hashlib
import json
from pathlib import Path

import pytest

from scripts.generate_synthetic_ohlcv import write_dataset

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "datasets/financial-research/synthetic-ohlcv-v1.csv"
MANIFEST = FIXTURE.with_suffix(FIXTURE.suffix + ".manifest.json")


def test_committed_synthetic_fixture_matches_its_manifest() -> None:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    raw = FIXTURE.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == manifest["sha256"]
    assert manifest["synthetic"] is True
    assert manifest["row_count"] == 12
    with FIXTURE.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == manifest["row_count"]
    assert all(row["source"] == "synthetic_simulation_not_market_data" for row in rows)


def test_generator_reproduces_the_committed_fixture(tmp_path) -> None:
    output = tmp_path / "synthetic-ohlcv-v1.csv"
    manifest = write_dataset(output, rows=12, seed=42)
    assert output.read_bytes() == FIXTURE.read_bytes()
    committed = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert manifest["sha256"] == committed["sha256"]


def test_generator_rejects_too_small_datasets(tmp_path) -> None:
    with pytest.raises(ValueError, match="at least 2"):
        write_dataset(tmp_path / "invalid.csv", rows=1, seed=42)
