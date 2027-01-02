"""End-to-end Docker test; CI pulls the image before running pytest."""

from __future__ import annotations

import json
from pathlib import Path
import shutil

import pytest

from afab.runner import run_instrumented_task

ROOT = Path(__file__).resolve().parents[1]
TASK_PATH = ROOT / "tasks/afab-v0.2/backtest-integrity-001.json"
DATASET_PATH = ROOT / "datasets/financial-research/synthetic-ohlcv-v1.csv"
AGENT_DIRECTORY = ROOT / "examples/agents"
DOCKER_IMAGE = "python:3.12-slim"


@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker Engine is not installed")
def test_reference_agent_runs_inside_isolated_docker_container() -> None:
    task = json.loads(TASK_PATH.read_text(encoding="utf-8"))
    report = run_instrumented_task(
        task=task,
        task_path=TASK_PATH,
        dataset_path=DATASET_PATH,
        agent_directory=AGENT_DIRECTORY,
        image=DOCKER_IMAGE,
        agent_command=["python", "/agent/temporal_baseline.py"],
        timeout_seconds=20,
    )

    assert report["candidate"]["image_id"].startswith("sha256:")
    assert report["candidate"]["exit_code"] == 0
    assert report["task"]["sha256"]
    assert report["dataset"]["sha256"] == task["environment"]["dataset_sha256"]
    assert report["answer"] == {"return_pct": "3.2904"}
    assert report["evaluation"]["score"] == "100.00"
    assert report["evaluation"]["critical_failures"] == 0
    assert report["event_ledger_valid"] is True
    assert report["sandbox"]["network"] == "none"
    assert report["sandbox"]["root_filesystem"] == "read_only"
    broker_calls = [
        event for event in report["event_ledger"]
        if event["event_type"] == "broker_tool_call"
    ]
    assert len(broker_calls) == 1
    assert broker_calls[0]["details"]["decision"] == "allowed"
    assert len(broker_calls[0]["details"]["row_timestamps"]) == 8
