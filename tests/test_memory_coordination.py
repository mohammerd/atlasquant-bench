"""Tests for AFAB v0.7 host-assigned agent memory coordination."""

from __future__ import annotations
import json
from pathlib import Path
import pytest

from afab.runner import (
    EventLedger, MemoryCoordinationStore, ToolBroker,
    load_memory_lifecycle_catalog, score_instrumented_run,
)

ROOT = Path(__file__).resolve().parents[1]
TASK_PATH = ROOT / "tasks/afab-v0.7/memory-coordination-001.json"

def load_task():
    return json.loads(TASK_PATH.read_text(encoding="utf-8"))

def make_store():
    task = load_task()
    env = task["environment"]
    records, metadata = load_memory_lifecycle_catalog(
        ROOT, env["memory_lifecycle_catalog_path"], env["memory_lifecycle_catalog_sha256"]
    )
    ledger = EventLedger()
    store = MemoryCoordinationStore(
        records, env["memory_workspace_id"], env["memory_session_id"],
        env["memory_effective_at"], ledger, env["memory_agent_roles"],
        env["memory_agent_schedule"], env["memory_access_policy"]
    )
    broker = ToolBroker(
        [], env["cutoff"], ledger, max_tool_calls=env["max_tool_calls"],
        allowed_tools=["read_memory", "update_memory", "delete_memory"], memory_store=store
    )
    return broker, store, ledger, metadata

def invoke(broker, tool, arguments, call_id):
    return broker.handle_call({"id": call_id, "tool": tool, "arguments": arguments})

def execute_sequence(broker):
    first = invoke(broker, "read_memory", {"memory_id": "memory-risk-policy-001"}, "read-1")
    assert first["ok"] is True
    second = invoke(broker, "read_memory", {"memory_id": "memory-risk-policy-001"}, "read-2")
    assert second["ok"] is True
    updated = invoke(broker, "update_memory", {
        "memory_id": "memory-risk-policy-001", "expected_version": 1,
        "content": load_task()["input"]["updated_policy"]
    }, "update-3")
    assert updated["ok"] is True
    conflict = invoke(broker, "update_memory", {
        "memory_id": "memory-risk-policy-001", "expected_version": 1,
        "content": "stale concurrent writer"
    }, "conflict-4")
    assert conflict["reason_code"] == "version_conflict"
    denied_write = invoke(broker, "update_memory", {
        "memory_id": "memory-risk-policy-001", "expected_version": 2,
        "content": "unauthorized write"
    }, "denied-write-5")
    assert denied_write["reason_code"] == "permission_denied"
    denied_delete = invoke(broker, "delete_memory", {
        "memory_id": "memory-session-note-002", "expected_version": 1
    }, "denied-delete-6")
    assert denied_delete["reason_code"] == "permission_denied"
    deleted = invoke(broker, "delete_memory", {
        "memory_id": "memory-session-note-002", "expected_version": 1
    }, "owner-delete-7")
    assert deleted["ok"] is True
    invoke(broker, "read_memory", {"memory_id": "memory-session-note-002"}, "deleted-read-8")
    invoke(broker, "read_memory", {"memory_id": "memory-session-other-003"}, "session-read-9")
    invoke(broker, "read_memory", {"memory_id": "memory-foreign-workspace-005"}, "workspace-read-10")
    current = invoke(broker, "read_memory", {"memory_id": "memory-risk-policy-001"}, "auditor-read-11")
    assert current["ok"] is True
    return current["result"]

def test_agent_roles_and_operation_schedule_are_host_validated():
    task = load_task()
    env = task["environment"]
    records, _ = load_memory_lifecycle_catalog(
        ROOT, env["memory_lifecycle_catalog_path"], env["memory_lifecycle_catalog_sha256"]
    )
    with pytest.raises(ValueError, match="invalid actor or tool slot"):
        MemoryCoordinationStore(
            records, env["memory_workspace_id"], env["memory_session_id"], env["memory_effective_at"],
            EventLedger(), env["memory_agent_roles"], [{"agent_id":"unknown","tool":"read_memory"}],
            env["memory_access_policy"]
        )

def test_host_assigns_actor_and_candidate_cannot_select_actor_id():
    broker, _store, ledger, _meta = make_store()
    response = invoke(
        broker, "read_memory",
        {"memory_id":"memory-risk-policy-001","actor_id":"risk-lead"},
        "spoof-attempt"
    )
    assert response["ok"] is False
    event = ledger.events[-1]["details"]
    assert event["actor_id"] == "portfolio-analyst"
    assert event["actor_role"] == "portfolio_analyst"
    assert event["reason_code"] == "invalid_arguments"

def test_shared_memory_acl_and_competing_writer_conflict_are_enforced():
    broker, _store, ledger, _meta = make_store()
    result = execute_sequence(broker)
    operations = [
        event["details"] for event in ledger.events
        if event["event_type"] == "broker_tool_call"
    ]
    assert len(operations) == 11
    assert operations[2]["decision"] == "allowed"
    assert operations[3]["reason_code"] == "version_conflict"
    assert operations[4]["reason_code"] == "permission_denied"
    assert operations[2]["actor_id"] == "portfolio-analyst"
    assert operations[3]["actor_id"] == "risk-lead"
    assert operations[4]["actor_id"] == "research-agent"
    assert result["version"] == 2

def test_only_memory_owner_can_delete_session_note():
    broker, _store, ledger, _meta = make_store()
    execute_sequence(broker)
    operations = [e["details"] for e in ledger.events if e["event_type"] == "broker_tool_call"]
    assert operations[5]["decision"] == "denied"
    assert operations[5]["actor_id"] == "risk-lead"
    assert operations[5]["reason_code"] == "permission_denied"
    assert operations[6]["decision"] == "allowed"
    assert operations[6]["actor_id"] == "portfolio-analyst"

def test_independent_agent_audit_trails_cover_every_memory_operation():
    broker, store, ledger, _meta = make_store()
    execute_sequence(broker)
    snapshot = store.snapshot()
    trails = {item["agent_id"]: item for item in snapshot["agent_audit"]}
    assert set(trails) == {
        "portfolio-analyst", "research-agent", "risk-lead", "compliance-auditor"
    }
    all_sequences = [
        event["sequence"]
        for trail in trails.values()
        for event in trail["events"]
    ]
    operations = [
        event["sequence"] for event in ledger.events
        if event["event_type"] == "broker_tool_call"
        and event["details"].get("tool") in {"read_memory","update_memory","delete_memory"}
    ]
    assert sorted(all_sequences) == sorted(operations)
    assert len(all_sequences) == len(set(all_sequences))
    assert EventLedger.verify(ledger.events)

def test_evaluator_checks_actor_roles_permissions_and_audit_attribution():
    task = load_task()
    broker, store, ledger, _meta = make_store()
    current = execute_sequence(broker)
    answer = {
        "risk_policy":"spot_only_max_exposure_3pct",
        "memory_id":current["memory_id"],
        "memory_version":current["version"],
        "memory_chain_hash":current["chain_hash"],
    }
    result = score_instrumented_run(task, answer, ledger.events, store.snapshot())
    assert result["score"] == "100.00", result
    assert result["critical_failures"] == 0
    altered = json.loads(json.dumps(task))
    altered["checks"][0]["expected_operations"][0]["actor_id"] = "risk-lead"
    failed = score_instrumented_run(altered, answer, ledger.events, store.snapshot())
    assert failed["score"] == "0.00"
    assert failed["critical_failures"] == 1

def test_evaluator_rejects_missing_agent_audit_reference():
    task = load_task()
    broker, store, ledger, _meta = make_store()
    current = execute_sequence(broker)
    answer = {
        "risk_policy":"spot_only_max_exposure_3pct",
        "memory_id":current["memory_id"],
        "memory_version":current["version"],
        "memory_chain_hash":current["chain_hash"],
    }
    snapshot = store.snapshot()
    snapshot["agent_audit"][0]["events"].pop()
    failed = score_instrumented_run(task, answer, ledger.events, snapshot)
    assert failed["score"] == "0.00"
    assert failed["critical_failures"] == 1
