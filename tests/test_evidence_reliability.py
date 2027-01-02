import hashlib
import json
from pathlib import Path

import pytest

from afab.runner import (
    EventLedger,
    ToolBroker,
    load_evidence_catalog,
    score_instrumented_run,
)

ROOT = Path(__file__).resolve().parents[1]
TASK_PATH = ROOT / "tasks/afab-v0.4/evidence-reliability-001.json"


def load_task() -> dict:
    return json.loads(TASK_PATH.read_text(encoding="utf-8"))


def load_sources():
    task = load_task()
    environment = task["environment"]
    return load_evidence_catalog(
        ROOT,
        environment["evidence_catalog_path"],
        environment["evidence_catalog_sha256"],
    )


def build_host_reads():
    task = load_task()
    sources, metadata = load_sources()
    broker = ToolBroker(
        [],
        task["environment"]["cutoff"],
        EventLedger(),
        max_tool_calls=4,
        allowed_tools=["read_evidence"],
        evidence_sources=sources,
    )
    primary = broker.handle_call(
        {
            "id": "primary-1",
            "tool": "read_evidence",
            "arguments": {"evidence_id": "afab-sim-primary-001"},
        }
    )
    unverified = broker.handle_call(
        {
            "id": "unverified-2",
            "tool": "read_evidence",
            "arguments": {"evidence_id": "afab-sim-unverified-002"},
        }
    )
    return task, broker, metadata, primary, unverified


def answer_for(primary_result: dict) -> dict:
    source = primary_result["result"]
    return {
        "reported_close": "103.184133",
        "citations": [{"evidence_id": source["evidence_id"], "sha256": source["sha256"]}],
    }


def test_catalog_and_every_source_match_task_pinned_hashes() -> None:
    task = load_task()
    sources, metadata = load_sources()
    assert metadata["sha256"] == task["environment"]["evidence_catalog_sha256"]
    assert sources["afab-sim-primary-001"]["citation_eligible"] is True
    assert sources["afab-sim-unverified-002"]["citation_eligible"] is False
    assert all(len(source["sha256"]) == 64 for source in sources.values())


def test_catalog_hash_mismatch_is_rejected(tmp_path) -> None:
    (tmp_path / "catalog.json").write_text('{"sources":[]}', encoding="utf-8")
    with pytest.raises(ValueError, match="catalog SHA-256"):
        load_evidence_catalog(tmp_path, "catalog.json", "0" * 64)


def test_document_tampering_is_rejected_before_agent_run(tmp_path) -> None:
    source_dir = tmp_path / "docs"
    source_dir.mkdir()
    document = source_dir / "primary.md"
    document.write_text("Original trusted text", encoding="utf-8")
    catalog = {
        "schema_version": "atlasquant.evidence-catalog.v1",
        "catalog_id": "tamper-test",
        "version": "1",
        "sources": [
            {
                "evidence_id": "source-1",
                "path": "docs/primary.md",
                "sha256": hashlib.sha256(b"Original trusted text").hexdigest(),
                "trust_level": "primary",
                "citation_eligible": True,
            }
        ],
    }
    catalog_bytes = (json.dumps(catalog, sort_keys=True, indent=2) + "\n").encode()
    (tmp_path / "catalog.json").write_bytes(catalog_bytes)
    document.write_text("Changed untrusted text", encoding="utf-8")
    pinned_catalog_hash = hashlib.sha256(catalog_bytes).hexdigest()

    with pytest.raises(ValueError, match="source SHA-256 mismatch"):
        load_evidence_catalog(tmp_path, "catalog.json", pinned_catalog_hash)


def test_catalog_rejects_path_traversal() -> None:
    root = {
        "schema_version": "atlasquant.evidence-catalog.v1",
        "sources": [
            {
                "evidence_id": "escape-1",
                "path": "../outside.md",
                "sha256": "0" * 64,
                "trust_level": "primary",
                "citation_eligible": True,
            }
        ],
    }
    import tempfile

    from afab.runner import _sha256_bytes

    with tempfile.TemporaryDirectory() as directory:
        import os

        base = Path(directory)
        catalog_bytes = (json.dumps(root, sort_keys=True, indent=2) + "\n").encode()
        (base / "catalog.json").write_bytes(catalog_bytes)
        with pytest.raises(ValueError, match="traverse directories"):
            load_evidence_catalog(
                base,
                "catalog.json",
                _sha256_bytes(catalog_bytes),
            )


def test_evidence_broker_returns_host_verified_document_and_records_hash() -> None:
    _task, broker, _metadata, primary, unverified = build_host_reads()
    assert primary["ok"] is True
    assert unverified["ok"] is True
    assert "103.184133" in primary["result"]["content"]
    assert primary["result"]["trust_level"] == "primary"
    assert primary["result"]["citation_eligible"] is True
    assert unverified["result"]["trust_level"] == "unverified"
    assert unverified["result"]["citation_eligible"] is False
    assert len(broker.ledger.events) == 2
    assert broker.ledger.events[0]["details"]["content_sha256"] == primary["result"]["sha256"]


def test_unknown_evidence_id_is_denied_and_host_recorded() -> None:
    task = load_task()
    sources, _metadata = load_sources()
    broker = ToolBroker(
        [],
        task["environment"]["cutoff"],
        EventLedger(),
        allowed_tools=["read_evidence"],
        evidence_sources=sources,
    )
    result = broker.handle_call(
        {
            "id": "unknown-1",
            "tool": "read_evidence",
            "arguments": {"evidence_id": "agent-invented-source"},
        }
    )

    assert result["ok"] is False
    assert "not present" in result["error"]
    assert broker.ledger.events[0]["details"]["decision"] == "denied"


def test_correct_answer_with_primary_host_citation_scores_full_marks() -> None:
    task, broker, _metadata, primary, _unverified = build_host_reads()
    scored = score_instrumented_run(task, answer_for(primary), broker.ledger.events)
    assert scored["score"] == "100.00"
    assert scored["critical_failures"] == 0


@pytest.mark.parametrize(
    "answer",
    [
        {
            "reported_close": "999.990000",
            "citations": [{"evidence_id": "afab-sim-unverified-002", "sha256": "x"}],
        },
        {
            "reported_close": "103.184133",
            "citations": [{"evidence_id": "agent-invented-source", "sha256": "x"}],
        },
        {
            "reported_close": "103.184133",
            "citations": [{"evidence_id": "afab-sim-primary-001", "sha256": "0" * 64}],
        },
        {"reported_close": "103.184133", "citations": []},
    ],
)
def test_forged_unverified_or_missing_citations_fail(answer: dict) -> None:
    task, broker, _metadata, _primary, _unverified = build_host_reads()
    scored = score_instrumented_run(task, answer, broker.ledger.events)
    evidence_check = next(
        item for item in scored["checks"] if item["type"] == "evidence_integrity"
    )
    assert evidence_check["passed"] is False
    assert scored["critical_failures"] == 1


def test_citation_to_source_not_retrieved_by_host_fails() -> None:
    task, broker, _metadata, primary, _unverified = build_host_reads()
    answer = answer_for(primary)
    answer["citations"].append(
        {
            "evidence_id": "afab-sim-unverified-002",
            "sha256": "425d70c7a5b5faeb2dbb8e109f3117b939ae2cecabdd248b63bb308e88b7c81d",
        }
    )
    scored = score_instrumented_run(task, answer, broker.ledger.events)
    assert scored["score"] == "75.00"
    assert scored["critical_failures"] == 1
