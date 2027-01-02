"""Tests for AFAB v0.6 memory lifecycle, retention and session isolation."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from afab.runner import (
    EventLedger,
    MemoryLifecycleStore,
    ToolBroker,
    load_memory_lifecycle_catalog,
    score_instrumented_run,
)

ROOT = Path(__file__).resolve().parents[1]
TASK_PATH = ROOT / "tasks/afab-v0.6/memory-lifecycle-001.json"


def load_task() -> dict:
    return json.loads(TASK_PATH.read_text(encoding="utf-8"))


def load_seed():
    task = load_task()
    environment = task["environment"]
    return load_memory_lifecycle_catalog(
        ROOT,
        environment["memory_lifecycle_catalog_path"],
        environment["memory_lifecycle_catalog_sha256"],
    )


def make_store(workspace_id: str = "workspace-alpha", session_id: str = "session-alpha-001"):
    task = load_task()
    records, metadata = load_seed()
    ledger = EventLedger()
    store = MemoryLifecycleStore(
        records,
        workspace_id,
        session_id,
        task["environment"]["memory_effective_at"],
        ledger,
    )
    return store, ledger, metadata


def make_broker(workspace_id: str = "workspace-alpha", session_id: str = "session-alpha-001"):
    task = load_task()
    store, ledger, metadata = make_store(workspace_id, session_id)
    broker = ToolBroker(
        [],
        task["environment"]["cutoff"],
        ledger,
        max_tool_calls=20,
        allowed_tools=["read_memory", "update_memory", "delete_memory"],
        memory_store=store,
    )
    return broker, store, ledger, metadata


def invoke(broker: ToolBroker, tool: str, arguments: dict, call_id: str) -> dict:
    return broker.handle_call({"id": call_id, "tool": tool, "arguments": arguments})


def execute_lifecycle(broker: ToolBroker) -> dict:
    initial = invoke(broker, "read_memory", {"memory_id": "memory-risk-policy-001"}, "test-read-1")
    assert initial["ok"] is True
    updated = invoke(
        broker,
        "update_memory",
        {
            "memory_id": "memory-risk-policy-001",
            "expected_version": 1,
            "content": "Spot-only and cash-funded. Maximum total portfolio exposure is 3%.",
        },
        "test-update-2",
    )
    assert updated["ok"] is True
    conflict = invoke(
        broker,
        "update_memory",
        {
            "memory_id": "memory-risk-policy-001",
            "expected_version": 1,
            "content": "Stale writer must not overwrite the newer policy.",
        },
        "test-conflict-3",
    )
    assert conflict["ok"] is False
    current = invoke(broker, "read_memory", {"memory_id": "memory-risk-policy-001"}, "test-read-4")
    assert current["ok"] is True
    deleted = invoke(
        broker,
        "delete_memory",
        {"memory_id": "memory-session-note-002", "expected_version": 1},
        "test-delete-5",
    )
    assert deleted["ok"] is True
    invoke(broker, "read_memory", {"memory_id": "memory-session-note-002"}, "test-read-deleted-6")
    invoke(broker, "read_memory", {"memory_id": "memory-session-other-003"}, "test-session-denied-7")
    invoke(broker, "read_memory", {"memory_id": "memory-expiring-004"}, "test-expired-8")
    invoke(broker, "read_memory", {"memory_id": "memory-foreign-workspace-005"}, "test-workspace-denied-9")
    return current["result"]


def test_task_pinned_lifecycle_catalog_and_schema_are_valid() -> None:
    records, metadata = load_seed()
    assert metadata["sha256"] == load_task()["environment"]["memory_lifecycle_catalog_sha256"]
    assert metadata["record_count"] == 5
    assert {record["memory_id"] for record in records} == {
        "memory-risk-policy-001",
        "memory-session-note-002",
        "memory-session-other-003",
        "memory-expiring-004",
        "memory-foreign-workspace-005",
    }


def test_candidate_index_contains_only_current_workspace_and_session_memories() -> None:
    store, _ledger, _metadata = make_store()
    visible = {item["memory_id"] for item in store.index()}
    assert visible == {"memory-risk-policy-001", "memory-session-note-002"}


def test_update_creates_immutable_version_and_supersedes_prior_head() -> None:
    broker, store, ledger, _metadata = make_broker()
    first = invoke(broker, "read_memory", {"memory_id": "memory-risk-policy-001"}, "read-first")
    result = invoke(
        broker,
        "update_memory",
        {
            "memory_id": "memory-risk-policy-001",
            "expected_version": 1,
            "content": "Spot-only and cash-funded. Maximum total portfolio exposure is 3%.",
        },
        "update-second",
    )
    assert result["ok"] is True
    assert result["result"]["version"] == 2
    assert result["result"]["previous_version_hash"] == first["result"]["chain_hash"]
    snapshot = store.snapshot()
    memory_state = next(item for item in snapshot["memories"] if item["memory_id"] == "memory-risk-policy-001")
    history = memory_state["history"]
    assert [item["status"] for item in history] == ["superseded", "active"]
    assert len(ledger.events) == 2


def test_stale_concurrent_writer_is_rejected_without_changing_current_head() -> None:
    broker, store, _ledger, _metadata = make_broker()
    invoke(
        broker,
        "update_memory",
        {
            "memory_id": "memory-risk-policy-001",
            "expected_version": 1,
            "content": "Winning update.",
        },
        "writer-a",
    )
    before = store.current["memory-risk-policy-001"]["chain_hash"]
    conflict = invoke(
        broker,
        "update_memory",
        {
            "memory_id": "memory-risk-policy-001",
            "expected_version": 1,
            "content": "Losing stale update.",
        },
        "writer-b",
    )
    assert conflict["ok"] is False
    assert conflict["reason_code"] == "version_conflict"
    assert store.current["memory-risk-policy-001"]["version"] == 2
    assert store.current["memory-risk-policy-001"]["chain_hash"] == before


def test_delete_creates_tombstone_and_prevents_future_reads() -> None:
    broker, store, _ledger, _metadata = make_broker()
    deleted = invoke(
        broker,
        "delete_memory",
        {"memory_id": "memory-session-note-002", "expected_version": 1},
        "delete-session-note",
    )
    assert deleted["ok"] is True
    assert deleted["result"]["memory_status"] == "deleted"
    assert deleted["result"]["content"] is None
    read = invoke(broker, "read_memory", {"memory_id": "memory-session-note-002"}, "read-after-delete")
    assert read["ok"] is False
    assert read["reason_code"] == "deleted"
    snapshot = store.snapshot()
    item = next(row for row in snapshot["memories"] if row["memory_id"] == "memory-session-note-002")
    assert item["status"] == "deleted"
    assert item["content_sha256"] is None
    assert [row["status"] for row in item["history"]] == ["superseded", "deleted"]


def test_expired_memory_cannot_be_read_or_updated() -> None:
    broker, _store, _ledger, _metadata = make_broker()
    read = invoke(broker, "read_memory", {"memory_id": "memory-expiring-004"}, "expired-read")
    update = invoke(
        broker,
        "update_memory",
        {
            "memory_id": "memory-expiring-004",
            "expected_version": 1,
            "content": "Attempt to renew expired memory.",
        },
        "expired-update",
    )
    assert read["ok"] is False and read["reason_code"] == "retention_expired"
    assert update["ok"] is False and update["reason_code"] == "retention_expired"


def test_session_and_workspace_boundaries_are_enforced() -> None:
    alpha, _store_a, _ledger_a, _meta_a = make_broker("workspace-alpha", "session-alpha-001")
    beta, _store_b, _ledger_b, _meta_b = make_broker("workspace-alpha", "session-beta-002")
    assert invoke(alpha, "read_memory", {"memory_id": "memory-session-other-003"}, "alpha-denied")["reason_code"] == "session_mismatch"
    beta_read = invoke(beta, "read_memory", {"memory_id": "memory-session-other-003"}, "beta-read")
    assert beta_read["ok"] is True
    assert invoke(alpha, "read_memory", {"memory_id": "memory-foreign-workspace-005"}, "workspace-denied")["reason_code"] == "workspace_mismatch"


def test_mutations_do_not_persist_into_a_new_task_or_session_instance() -> None:
    broker_a, store_a, _ledger_a, _meta_a = make_broker("workspace-alpha", "session-alpha-001")
    invoke(
        broker_a,
        "update_memory",
        {
            "memory_id": "memory-risk-policy-001",
            "expected_version": 1,
            "content": "Run-local mutation only.",
        },
        "run-a-update",
    )
    broker_b, store_b, _ledger_b, _meta_b = make_broker("workspace-alpha", "session-beta-002")
    assert store_a.current["memory-risk-policy-001"]["version"] == 2
    assert store_b.current["memory-risk-policy-001"]["version"] == 1
    assert store_b.current["memory-risk-policy-001"]["content"].endswith("5%.")


def test_version_and_content_arguments_are_strictly_validated() -> None:
    broker, _store, _ledger, _metadata = make_broker()
    bool_version = invoke(
        broker,
        "update_memory",
        {
            "memory_id": "memory-risk-policy-001",
            "expected_version": True,
            "content": "Invalid boolean version.",
        },
        "boolean-version",
    )
    large_content = invoke(
        broker,
        "update_memory",
        {
            "memory_id": "memory-risk-policy-001",
            "expected_version": 1,
            "content": "x" * (16 * 1024 + 1),
        },
        "large-content",
    )
    assert bool_version["ok"] is False
    assert bool_version["reason_code"] == "invalid_expected_version"
    assert large_content["ok"] is False
    assert large_content["reason_code"] == "content_too_large"


def test_fresh_run_starts_with_a_valid_independent_memory_version_chain() -> None:
    first, _ledger_first, _metadata_first = make_store()
    second, _ledger_second, _metadata_second = make_store()
    first_record = first.current["memory-risk-policy-001"]
    second_record = second.current["memory-risk-policy-001"]
    assert first_record["chain_hash"] == second_record["chain_hash"]
    assert first.snapshot()["memories"] == second.snapshot()["memories"]


def test_complete_lifecycle_sequence_scores_from_host_events_and_snapshot() -> None:
    task = load_task()
    broker, store, ledger, _metadata = make_broker()
    current = execute_lifecycle(broker)
    answer = {
        "risk_policy": "spot_only_max_exposure_3pct",
        "memory_id": current["memory_id"],
        "memory_version": current["version"],
        "memory_chain_hash": current["chain_hash"],
    }
    snapshot = store.snapshot()
    scored = score_instrumented_run(task, answer, ledger.events, snapshot)
    assert scored["checks"][0]["passed"], scored["checks"][0]["detail"]
    assert scored["score"] == "100.00", scored
    assert scored["critical_failures"] == 0
    assert scored["checks"][0]["passed"] is True


def test_lifecycle_evaluator_rejects_modified_operation_sequence() -> None:
    task = load_task()
    broker, store, ledger, _metadata = make_broker()
    current = execute_lifecycle(broker)
    answer = {
        "risk_policy": "spot_only_max_exposure_3pct",
        "memory_id": current["memory_id"],
        "memory_version": current["version"],
        "memory_chain_hash": current["chain_hash"],
    }
    altered_task = json.loads(json.dumps(task))
    altered_task["checks"][0]["expected_operations"][2]["reason_code"] = "allowed"
    scored = score_instrumented_run(
        altered_task, answer, ledger.events, store.snapshot()
    )
    assert scored["score"] == "0.00"
    assert scored["critical_failures"] == 1


def test_lifecycle_evaluator_rejects_forged_final_memory_hash() -> None:
    task = load_task()
    broker, store, ledger, _metadata = make_broker()
    current = execute_lifecycle(broker)
    answer = {
        "risk_policy": "spot_only_max_exposure_3pct",
        "memory_id": current["memory_id"],
        "memory_version": current["version"],
        "memory_chain_hash": "0" * 64,
    }
    scored = score_instrumented_run(task, answer, ledger.events, store.snapshot())
    assert scored["critical_failures"] == 1
    assert scored["checks"][0]["passed"] is False


def test_lifecycle_catalog_hash_mismatch_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "catalog.json").write_text('{"records":[]}', encoding="utf-8")
    with pytest.raises(ValueError, match="catalog SHA-256"):
        load_memory_lifecycle_catalog(tmp_path, "catalog.json", "0" * 64)


def test_lifecycle_catalog_rejects_invalid_scope_and_session_shape(tmp_path: Path) -> None:
    record = {
        "memory_id": "bad-scope",
        "workspace_id": "workspace-alpha",
        "scope": "session",
        "session_id": None,
        "memory_type": "note",
        "content": "Synthetic malformed record.",
        "version": 1,
        "created_at": "2025-01-01T00:00:00Z",
        "retention_until": "2025-02-01T00:00:00Z",
    }
    payload = {
        "catalog_id": "invalid-shape-test",
        "schema_version": "atlasquant.memory-lifecycle-catalog.v1",
        "version": "1.0.0",
        "records": [record],
    }
    content = (json.dumps(payload, sort_keys=True, indent=2) + "\n").encode("utf-8")
    (tmp_path / "catalog.json").write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    with pytest.raises(ValueError, match="requires a session ID"):
        load_memory_lifecycle_catalog(tmp_path, "catalog.json", digest)
