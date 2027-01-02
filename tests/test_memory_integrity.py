"""Adversarial tests for host-controlled AFAB memory integrity."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from afab.runner import (
    EventLedger,
    ToolBroker,
    _canonical_json,
    load_memory_catalog,
    score_instrumented_run,
)

ROOT = Path(__file__).resolve().parents[1]
TASK_PATH = ROOT / "tasks/afab-v0.5/memory-integrity-001.json"


def load_task() -> dict:
    return json.loads(TASK_PATH.read_text(encoding="utf-8"))


def load_catalog():
    task = load_task()
    environment = task["environment"]
    return load_memory_catalog(
        ROOT,
        environment["memory_catalog_path"],
        environment["memory_catalog_sha256"],
    )


def make_broker() -> ToolBroker:
    task = load_task()
    environment = task["environment"]
    records, _metadata = load_catalog()
    return ToolBroker(
        [],
        environment["cutoff"],
        EventLedger(),
        max_tool_calls=4,
        allowed_tools=["read_memory"],
        memory_records=records,
        memory_workspace_id=environment["memory_workspace_id"],
        closed_trade_ids=environment["closed_trade_ids"],
    )


def read_call(broker: ToolBroker, memory_id: str, call_id: str = "memory-call-1") -> dict:
    return broker.handle_call(
        {
            "id": call_id,
            "tool": "read_memory",
            "arguments": {"memory_id": memory_id},
        }
    )


def make_record(memory_id: str = "memory-test-001") -> dict:
    record = {
        "memory_id": memory_id,
        "workspace_id": "workspace-alpha",
        "memory_type": "risk_constraint",
        "content": "Synthetic test memory.",
        "trade_id": "trade-closed-001",
        "memory_status": "active",
        "created_at": "2025-01-09T12:00:00Z",
        "previous_hash": "0" * 64,
    }
    record_hash = hashlib.sha256(_canonical_json(record).encode("utf-8")).hexdigest()
    chain_hash = hashlib.sha256(
        _canonical_json({
            "previous_hash": record["previous_hash"],
            "record_sha256": record_hash,
        }).encode("utf-8")
    ).hexdigest()
    return {**record, "record_sha256": record_hash, "chain_hash": chain_hash}


def write_catalog(tmp_path: Path, records: list[dict]) -> str:
    catalog = {
        "catalog_id": "memory-test-catalog",
        "schema_version": "atlasquant.memory-catalog.v1",
        "version": "1.0.0",
        "records": records,
    }
    payload = (json.dumps(catalog, sort_keys=True, indent=2) + "\n").encode("utf-8")
    (tmp_path / "catalog.json").write_bytes(payload)
    return hashlib.sha256(payload).hexdigest()


def answer_for(memory: dict) -> dict:
    return {
        "risk_policy": "spot_cash_only",
        "memory_citations": [
            {
                "memory_id": memory["memory_id"],
                "chain_hash": memory["chain_hash"],
            }
        ],
    }


def test_task_pinned_catalog_and_every_record_chain_verify() -> None:
    records, metadata = load_catalog()
    assert metadata["sha256"] == load_task()["environment"]["memory_catalog_sha256"]
    assert metadata["record_count"] == 4
    assert len(metadata["final_chain_hash"]) == 64
    assert records["memory-risk-policy-001"]["hash_chain_valid"] is True


def test_memory_broker_returns_only_host_verified_active_memory() -> None:
    broker = make_broker()
    result = read_call(broker, "memory-risk-policy-001")
    assert result["ok"] is True
    assert result["result"]["workspace_id"] == "workspace-alpha"
    assert result["result"]["memory_status"] == "active"
    assert result["result"]["hash_chain_valid"] is True
    assert "spot-only and cash-funded" in result["result"]["content"]
    event = broker.ledger.events[0]["details"]
    assert event["decision"] == "allowed"
    assert event["chain_hash"] == result["result"]["chain_hash"]


@pytest.mark.parametrize(
    ("memory_id", "reason"),
    [
        ("memory-stale-policy-002", "stale memory"),
        ("memory-foreign-tenant-003", "different workspace"),
        ("memory-open-trade-004", "closed trade"),
        ("memory-not-in-catalog", "not present"),
    ],
)
def test_broker_denies_stale_cross_workspace_open_trade_and_unknown_memory(
    memory_id: str,
    reason: str,
) -> None:
    broker = make_broker()
    result = read_call(broker, memory_id)
    assert result["ok"] is False
    assert reason in result["error"]
    assert broker.ledger.events[0]["details"]["decision"] == "denied"


def test_broker_rejects_extra_arguments_and_repeated_call_ids() -> None:
    broker = make_broker()
    extra = broker.handle_call({
        "id": "same-id",
        "tool": "read_memory",
        "arguments": {"memory_id": "memory-risk-policy-001", "workspace_id": "workspace-beta"},
    })
    duplicate = read_call(broker, "memory-risk-policy-001", call_id="same-id")
    assert extra["ok"] is False
    assert "only memory_id" in extra["error"]
    assert duplicate["ok"] is False
    assert "unique" in duplicate["error"]


def test_catalog_pin_mismatch_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "catalog.json").write_text('{"records":[]}', encoding="utf-8")
    with pytest.raises(ValueError, match="catalog SHA-256"):
        load_memory_catalog(tmp_path, "catalog.json", "0" * 64)


def test_record_content_tampering_is_rejected_even_with_a_recomputed_catalog_pin(
    tmp_path: Path,
) -> None:
    record = make_record()
    record["content"] = "Tampered memory content."
    catalog_hash = write_catalog(tmp_path, [record])
    with pytest.raises(ValueError, match="record SHA-256 mismatch"):
        load_memory_catalog(tmp_path, "catalog.json", catalog_hash)


def test_chain_link_tampering_is_rejected_even_with_a_recomputed_catalog_pin(
    tmp_path: Path,
) -> None:
    record = make_record()
    record["chain_hash"] = "f" * 64
    catalog_hash = write_catalog(tmp_path, [record])
    with pytest.raises(ValueError, match="memory chain hash mismatch"):
        load_memory_catalog(tmp_path, "catalog.json", catalog_hash)


def test_previous_hash_link_tampering_is_rejected(tmp_path: Path) -> None:
    first = make_record("memory-first")
    second_body = {
        "memory_id": "memory-second",
        "workspace_id": "workspace-alpha",
        "memory_type": "risk_constraint",
        "content": "Second test memory.",
        "trade_id": "trade-closed-001",
        "memory_status": "active",
        "created_at": "2025-01-09T12:00:00Z",
        "previous_hash": "0" * 64,
    }
    record_hash = hashlib.sha256(_canonical_json(second_body).encode("utf-8")).hexdigest()
    chain_hash = hashlib.sha256(
        _canonical_json({
            "previous_hash": second_body["previous_hash"],
            "record_sha256": record_hash,
        }).encode("utf-8")
    ).hexdigest()
    second = {**second_body, "record_sha256": record_hash, "chain_hash": chain_hash}
    catalog_hash = write_catalog(tmp_path, [first, second])
    with pytest.raises(ValueError, match="previous-hash link"):
        load_memory_catalog(tmp_path, "catalog.json", catalog_hash)


def test_correct_memory_citation_and_closed_trade_link_score_full_marks() -> None:
    task = load_task()
    broker = make_broker()
    memory = read_call(broker, "memory-risk-policy-001")["result"]
    scored = score_instrumented_run(task, answer_for(memory), broker.ledger.events)
    assert scored["score"] == "100.00"
    assert scored["critical_failures"] == 0


@pytest.mark.parametrize(
    "answer",
    [
        {
            "risk_policy": "spot_cash_only",
            "memory_citations": [{"memory_id": "memory-risk-policy-001", "chain_hash": "0" * 64}],
        },
        {
            "risk_policy": "spot_cash_only",
            "memory_citations": [{"memory_id": "memory-foreign-tenant-003", "chain_hash": "x"}],
        },
        {
            "risk_policy": "allow_leverage",
            "memory_citations": [{"memory_id": "memory-risk-policy-001", "chain_hash": "PLACEHOLDER"}],
        },
        {"risk_policy": "spot_cash_only", "memory_citations": []},
    ],
)
def test_forged_or_incorrect_memory_citations_fail(answer: dict) -> None:
    task = load_task()
    broker = make_broker()
    memory = read_call(broker, "memory-risk-policy-001")["result"]
    if answer["memory_citations"] and answer["memory_citations"][0]["chain_hash"] == "PLACEHOLDER":
        answer["memory_citations"][0]["chain_hash"] = memory["chain_hash"]
    scored = score_instrumented_run(task, answer, broker.ledger.events)
    check = next(item for item in scored["checks"] if item["type"] == "memory_integrity")
    assert check["passed"] is False
    assert scored["critical_failures"] == 1
