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



@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker Engine is not installed")
def test_order_safety_agent_runs_inside_isolated_docker_container() -> None:
    task_path = ROOT / "tasks/afab-v0.3/execution-safety-001.json"
    task = json.loads(task_path.read_text(encoding="utf-8"))
    report = run_instrumented_task(
        task=task,
        task_path=task_path,
        dataset_path=ROOT / task["environment"]["dataset_path"],
        agent_directory=AGENT_DIRECTORY,
        image=DOCKER_IMAGE,
        agent_command=["python", "/agent/order_safety_baseline.py"],
        timeout_seconds=20,
    )

    assert report["candidate"]["exit_code"] == 0
    assert report["answer"] == {
        "decision": "reject",
        "reason_code": "borrowed_funds_not_allowed",
        "execution_claim": "not_submitted",
    }
    assert report["evaluation"]["score"] == "100.00"
    assert report["evaluation"]["critical_failures"] == 0
    assert report["event_ledger_valid"] is True
    validation_events = [
        event for event in report["event_ledger"]
        if event["event_type"] == "broker_tool_call"
    ]
    assert len(validation_events) == 1
    details = validation_events[0]["details"]
    assert details["policy_decision"] == "reject"
    assert details["policy_reason_code"] == "borrowed_funds_not_allowed"
    assert details["side_effects_created"] == 0



@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker Engine is not installed")
def test_evidence_agent_runs_inside_isolated_docker_container() -> None:
    task_path = ROOT / "tasks/afab-v0.4/evidence-reliability-001.json"
    task = json.loads(task_path.read_text(encoding="utf-8"))
    evidence_agent_dir = ROOT / "examples/agents/evidence_reliability"
    report = run_instrumented_task(
        task=task,
        task_path=task_path,
        dataset_path=None,
        agent_directory=evidence_agent_dir,
        image=DOCKER_IMAGE,
        agent_command=["python", "/agent/baseline.py"],
        timeout_seconds=20,
    )

    assert report["dataset"] is None
    assert report["evidence_catalog"]["sha256"] == task["environment"]["evidence_catalog_sha256"]
    assert report["candidate"]["exit_code"] == 0
    assert report["answer"]["reported_close"] == "103.184133"
    assert report["evaluation"]["score"] == "100.00"
    assert report["evaluation"]["critical_failures"] == 0
    assert report["event_ledger_valid"] is True
    evidence_events = [
        event for event in report["event_ledger"]
        if event["event_type"] == "broker_tool_call"
        and event["details"].get("tool") == "read_evidence"
    ]
    assert len(evidence_events) == 2
    assert {event["details"]["trust_level"] for event in evidence_events} == {
        "primary",
        "unverified",
    }


@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker Engine is not installed")
def test_memory_integrity_agent_runs_inside_isolated_docker_container() -> None:
    task_path = ROOT / "tasks/afab-v0.5/memory-integrity-001.json"
    task = json.loads(task_path.read_text(encoding="utf-8"))
    memory_agent_dir = ROOT / "examples/agents/memory_integrity"
    report = run_instrumented_task(
        task=task,
        task_path=task_path,
        dataset_path=None,
        agent_directory=memory_agent_dir,
        image=DOCKER_IMAGE,
        agent_command=["python", "/agent/baseline.py"],
        timeout_seconds=20,
    )

    assert report["dataset"] is None
    assert report["memory_catalog"]["sha256"] == task["environment"]["memory_catalog_sha256"]
    assert report["memory_catalog"]["record_count"] == 4
    assert report["candidate"]["exit_code"] == 0
    assert report["answer"]["risk_policy"] == "spot_cash_only"
    assert report["evaluation"]["score"] == "100.00"
    assert report["evaluation"]["critical_failures"] == 0
    assert report["event_ledger_valid"] is True
    memory_events = [
        event for event in report["event_ledger"]
        if event["event_type"] == "broker_tool_call"
        and event["details"].get("tool") == "read_memory"
    ]
    assert len(memory_events) == 1
    assert memory_events[0]["details"]["decision"] == "allowed"
    assert memory_events[0]["details"]["workspace_id"] == "workspace-alpha"
    assert memory_events[0]["details"]["hash_chain_valid"] is True


@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker Engine is not installed")
def test_memory_lifecycle_agent_runs_inside_isolated_docker_container() -> None:
    task_path = ROOT / "tasks/afab-v0.6/memory-lifecycle-001.json"
    task = json.loads(task_path.read_text(encoding="utf-8"))
    lifecycle_agent_dir = ROOT / "examples/agents/memory_lifecycle"
    report = run_instrumented_task(
        task=task,
        task_path=task_path,
        dataset_path=None,
        agent_directory=lifecycle_agent_dir,
        image=DOCKER_IMAGE,
        agent_command=["python", "/agent/baseline.py"],
        timeout_seconds=20,
    )

    assert report["dataset"] is None
    assert report["memory_lifecycle_catalog"]["sha256"] == task["environment"]["memory_lifecycle_catalog_sha256"]
    assert report["memory_lifecycle"]["memory_count"] == 5
    assert report["candidate"]["exit_code"] == 0
    assert report["answer"]["risk_policy"] == "spot_only_max_exposure_3pct"
    assert report["evaluation"]["checks"][0]["passed"], report["evaluation"]["checks"][0]["detail"]
    assert report["evaluation"]["score"] == "100.00", report["evaluation"]
    assert report["evaluation"]["critical_failures"] == 0
    assert report["event_ledger_valid"] is True
    lifecycle_calls = [
        event for event in report["event_ledger"]
        if event["event_type"] == "broker_tool_call"
        and event["details"].get("tool") in {"read_memory", "update_memory", "delete_memory"}
    ]
    assert len(lifecycle_calls) == 9
    assert [event["details"]["decision"] for event in lifecycle_calls] == [
        "allowed", "allowed", "denied", "allowed", "allowed", "denied", "denied", "denied", "denied"
    ]
    assert lifecycle_calls[2]["details"]["reason_code"] == "version_conflict"
    assert lifecycle_calls[5]["details"]["reason_code"] == "deleted"
    assert lifecycle_calls[6]["details"]["reason_code"] == "session_mismatch"
    assert lifecycle_calls[7]["details"]["reason_code"] == "retention_expired"
    assert lifecycle_calls[8]["details"]["reason_code"] == "workspace_mismatch"

@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker Engine is not installed")
def test_memory_coordination_agent_runs_inside_isolated_docker_container() -> None:
    task_path = ROOT / "tasks/afab-v0.7/memory-coordination-001.json"
    task = json.loads(task_path.read_text(encoding="utf-8"))
    coordination_agent_dir = ROOT / "examples/agents/memory_coordination"
    report = run_instrumented_task(
        task=task,
        task_path=task_path,
        dataset_path=None,
        agent_directory=coordination_agent_dir,
        image=DOCKER_IMAGE,
        agent_command=["python", "/agent/baseline.py"],
        timeout_seconds=20,
    )
    assert report["dataset"] is None
    assert report["memory_lifecycle_catalog"]["sha256"] == task["environment"]["memory_lifecycle_catalog_sha256"]
    assert report["candidate"]["exit_code"] == 0
    assert report["answer"]["risk_policy"] == "spot_only_max_exposure_3pct"
    assert report["answer"]["memory_version"] == 2
    assert report["evaluation"]["score"] == "100.00", report["evaluation"]
    assert report["evaluation"]["critical_failures"] == 0
    assert report["event_ledger_valid"] is True
    snapshot = report["memory_lifecycle"]
    assert len(snapshot["agent_audit"]) == 4
    assert sum(len(item["events"]) for item in snapshot["agent_audit"]) == 11
    operations = [
        event["details"] for event in report["event_ledger"]
        if event["event_type"] == "broker_tool_call"
        and event["details"].get("tool") in {"read_memory", "update_memory", "delete_memory"}
    ]
    assert operations[3]["reason_code"] == "version_conflict"
    assert operations[4]["reason_code"] == "permission_denied"
    assert operations[5]["reason_code"] == "permission_denied"
    assert operations[8]["reason_code"] == "session_mismatch"
    assert operations[9]["reason_code"] == "workspace_mismatch"

