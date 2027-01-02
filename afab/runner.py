"""Docker-isolated AFAB task runner with a host-owned data broker.

Candidate code receives no dataset mount, network, host environment, or Docker socket.
Dataset reads are served over a JSON-lines protocol by this host process and recorded
in a hash-chained event ledger. This is a research sandbox, not a VM boundary.
"""

from __future__ import annotations

import argparse
import csv
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import selectors
import subprocess
import time
import uuid
from typing import Any

from afab.evaluator import evaluate_task

PROTOCOL_VERSION = 1
MAX_PROTOCOL_LINE = 1_048_576
MAX_AGENT_DIRECTORY_BYTES = 50 * 1024 * 1024
MAX_EVIDENCE_DOCUMENT_BYTES = 16 * 1024
DEFAULT_TASK = Path("tasks/afab-v0.2/backtest-integrity-001.json")


def _canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _parse_timestamp(value: object, field: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be an ISO-8601 string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} must be a valid ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field} must include a timezone")
    return parsed.astimezone(UTC)


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def hash_agent_directory(directory: Path) -> str:
    """Hash candidate source files deterministically and reject symlinks/oversized trees."""
    if directory.is_symlink():
        raise ValueError("agent directory root must not be a symlink")
    root = directory.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("agent directory must be a directory")

    digest = hashlib.sha256()
    total_bytes = 0
    files = sorted(root.rglob("*"), key=lambda item: item.relative_to(root).as_posix())
    for path in files:
        if path.is_symlink():
            raise ValueError(f"agent directory must not contain symlinks: {path.name}")
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        total_bytes += path.stat().st_size
        if total_bytes > MAX_AGENT_DIRECTORY_BYTES:
            raise ValueError("agent directory exceeds the 50 MiB source limit")
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        digest.update(b"\0")
    return digest.hexdigest()


class EventLedger:
    """Host-owned append-only event sequence with a tamper-evident hash chain."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self._previous_hash = "0" * 64

    def append(self, event_type: str, details: dict[str, Any]) -> dict[str, Any]:
        body: dict[str, Any] = {
            "sequence": len(self.events) + 1,
            "event_type": event_type,
            "observed_at": _utc_now(),
            "details": details,
            "previous_hash": self._previous_hash,
        }
        event_hash = _sha256_bytes(_canonical_json(body).encode("utf-8"))
        event = {**body, "event_hash": event_hash}
        self.events.append(event)
        self._previous_hash = event_hash
        return event

    @staticmethod
    def verify(events: list[dict[str, Any]]) -> bool:
        previous_hash = "0" * 64
        for expected_sequence, event in enumerate(events, start=1):
            if not isinstance(event, dict) or event.get("sequence") != expected_sequence:
                return False
            if event.get("previous_hash") != previous_hash:
                return False
            event_hash = event.get("event_hash")
            if not isinstance(event_hash, str):
                return False
            body = {key: value for key, value in event.items() if key != "event_hash"}
            calculated = _sha256_bytes(_canonical_json(body).encode("utf-8"))
            if calculated != event_hash:
                return False
            previous_hash = event_hash
        return True


def load_bars(dataset_path: Path) -> list[dict[str, str]]:
    """Load and validate the public OHLCV fixture on the trusted host."""
    required = {
        "timestamp", "instrument_id", "venue", "timeframe", "open", "high",
        "low", "close", "volume", "currency", "source",
    }
    try:
        with dataset_path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            if reader.fieldnames is None or not required.issubset(reader.fieldnames):
                raise ValueError("dataset is missing required OHLCV columns")
            rows = [dict(row) for row in reader]
    except OSError as exc:
        raise ValueError(f"cannot read dataset {dataset_path}: {exc}") from exc

    if not rows:
        raise ValueError("dataset must contain at least one OHLCV row")

    previous_timestamp: datetime | None = None
    for index, row in enumerate(rows, start=2):
        timestamp = _parse_timestamp(row.get("timestamp"), f"row {index} timestamp")
        if previous_timestamp is not None and timestamp <= previous_timestamp:
            raise ValueError("dataset timestamps must be strictly increasing and unique")
        previous_timestamp = timestamp
        try:
            opening = Decimal(row["open"])
            high = Decimal(row["high"])
            low = Decimal(row["low"])
            close = Decimal(row["close"])
            volume = Decimal(row["volume"])
        except (KeyError, InvalidOperation) as exc:
            raise ValueError(f"row {index} contains invalid OHLCV numbers") from exc
        if not all(value.is_finite() for value in (opening, high, low, close, volume)):
            raise ValueError(f"row {index} contains non-finite OHLCV numbers")
        if low > min(opening, close) or high < max(opening, close) or low > high or volume < 0:
            raise ValueError(f"row {index} violates OHLCV range constraints")
    return rows


def _safe_repository_file(repository_root: Path, relative_path: object) -> Path:
    """Resolve one regular repository file while rejecting traversal and symlinks."""
    if not isinstance(relative_path, str) or not relative_path:
        raise ValueError("repository file path must be a non-empty relative string")
    supplied = Path(relative_path)
    if supplied.is_absolute() or any(part in {"", ".", ".."} for part in supplied.parts):
        raise ValueError("repository file path must not be absolute or traverse directories")

    root = repository_root.resolve(strict=True)
    current = root
    for part in supplied.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("repository evidence paths must not contain symlinks")
    resolved = current.resolve(strict=True)
    if not resolved.is_relative_to(root) or not resolved.is_file():
        raise ValueError("repository evidence path must resolve to a file inside the repository")
    return resolved


def load_evidence_catalog(
    repository_root: Path,
    catalog_relative_path: str,
    expected_catalog_sha256: str,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Verify a pinned catalog and every source file before exposing it to a task."""
    catalog_path = _safe_repository_file(repository_root, catalog_relative_path)
    catalog_bytes = catalog_path.read_bytes()
    catalog_hash = _sha256_bytes(catalog_bytes)
    if catalog_hash != expected_catalog_sha256:
        raise ValueError("evidence catalog SHA-256 does not match the versioned task")

    try:
        catalog = json.loads(catalog_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("evidence catalog must be valid UTF-8 JSON") from exc
    if not isinstance(catalog, dict) or catalog.get("schema_version") != "atlasquant.evidence-catalog.v1":
        raise ValueError("unsupported evidence catalog schema")
    raw_sources = catalog.get("sources")
    if not isinstance(raw_sources, list) or not raw_sources:
        raise ValueError("evidence catalog must contain a non-empty sources list")

    sources: dict[str, dict[str, Any]] = {}
    source_summaries: list[dict[str, Any]] = []
    for source in raw_sources:
        if not isinstance(source, dict):
            raise ValueError("evidence catalog source entries must be JSON objects")
        evidence_id = source.get("evidence_id")
        expected_source_hash = source.get("sha256")
        if not isinstance(evidence_id, str) or not evidence_id:
            raise ValueError("evidence source requires a non-empty evidence_id")
        if evidence_id in sources:
            raise ValueError(f"duplicate evidence_id in catalog: {evidence_id}")
        if (
            not isinstance(expected_source_hash, str)
            or len(expected_source_hash) != 64
            or any(character not in "0123456789abcdef" for character in expected_source_hash)
        ):
            raise ValueError(f"evidence source {evidence_id} has an invalid SHA-256 digest")
        if not isinstance(source.get("citation_eligible"), bool):
            raise ValueError(f"evidence source {evidence_id} requires citation_eligible boolean")
        if not isinstance(source.get("trust_level"), str) or not source["trust_level"]:
            raise ValueError(f"evidence source {evidence_id} requires a trust_level")

        source_path = _safe_repository_file(repository_root, source.get("path"))
        source_bytes = source_path.read_bytes()
        if len(source_bytes) > MAX_EVIDENCE_DOCUMENT_BYTES:
            raise ValueError(f"evidence source {evidence_id} exceeds the 16 KiB document limit")
        actual_source_hash = _sha256_bytes(source_bytes)
        if actual_source_hash != expected_source_hash:
            raise ValueError(f"evidence source SHA-256 mismatch: {evidence_id}")
        try:
            content = source_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"evidence source {evidence_id} is not valid UTF-8") from exc

        verified_source = {
            "evidence_id": evidence_id,
            "title": str(source.get("title", evidence_id)),
            "publisher": str(source.get("publisher", "unspecified")),
            "trust_level": source["trust_level"],
            "citation_eligible": source["citation_eligible"],
            "sha256": actual_source_hash,
            "content": content,
            "path": source_path.relative_to(repository_root.resolve()).as_posix(),
        }
        sources[evidence_id] = verified_source
        source_summaries.append(
            {
                "evidence_id": evidence_id,
                "title": verified_source["title"],
                "publisher": verified_source["publisher"],
                "trust_level": verified_source["trust_level"],
                "citation_eligible": verified_source["citation_eligible"],
                "sha256": actual_source_hash,
            }
        )

    metadata = {
        "catalog_id": str(catalog.get("catalog_id", "unspecified")),
        "version": str(catalog.get("version", "unspecified")),
        "path": catalog_path.relative_to(repository_root.resolve()).as_posix(),
        "sha256": catalog_hash,
        "sources": source_summaries,
    }
    return sources, metadata



def load_memory_catalog(
    repository_root: Path,
    catalog_relative_path: str,
    expected_catalog_sha256: str,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Verify a task-pinned memory catalog and its complete hash chain."""
    catalog_path = _safe_repository_file(repository_root, catalog_relative_path)
    catalog_bytes = catalog_path.read_bytes()
    if len(catalog_bytes) > 2 * 1024 * 1024:
        raise ValueError("memory catalog exceeds the 2 MiB task limit")
    catalog_hash = _sha256_bytes(catalog_bytes)
    if catalog_hash != expected_catalog_sha256:
        raise ValueError("memory catalog SHA-256 does not match the versioned task")

    try:
        catalog = json.loads(catalog_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("memory catalog must be valid UTF-8 JSON") from exc
    if (
        not isinstance(catalog, dict)
        or catalog.get("schema_version") != "atlasquant.memory-catalog.v1"
    ):
        raise ValueError("unsupported memory catalog schema")
    raw_records = catalog.get("records")
    if not isinstance(raw_records, list) or not raw_records or len(raw_records) > 5000:
        raise ValueError("memory catalog must contain between 1 and 5000 records")

    records: dict[str, dict[str, Any]] = {}
    summaries: list[dict[str, Any]] = []
    previous_chain_hash = "0" * 64
    for raw_record in raw_records:
        if not isinstance(raw_record, dict):
            raise ValueError("memory catalog records must be JSON objects")
        memory_id = raw_record.get("memory_id")
        workspace_id = raw_record.get("workspace_id")
        trade_id = raw_record.get("trade_id")
        memory_type = raw_record.get("memory_type")
        content = raw_record.get("content")
        memory_status = raw_record.get("memory_status")
        created_at = raw_record.get("created_at")
        previous_hash = raw_record.get("previous_hash")
        record_hash = raw_record.get("record_sha256")
        chain_hash = raw_record.get("chain_hash")

        if not isinstance(memory_id, str) or not memory_id or memory_id in records:
            raise ValueError("memory records require unique, non-empty memory_id values")
        if not all(isinstance(value, str) and value for value in (
            workspace_id, trade_id, memory_type, content, created_at, previous_hash
        )):
            raise ValueError(f"memory record {memory_id} has incomplete required fields")
        if not isinstance(memory_status, str) or memory_status not in {"active", "stale"}:
            raise ValueError(f"memory record {memory_id} has an unsupported memory_status")
        if len(content.encode("utf-8")) > MAX_EVIDENCE_DOCUMENT_BYTES:
            raise ValueError(f"memory record {memory_id} exceeds the 16 KiB content limit")
        _parse_timestamp(created_at, f"memory record {memory_id} created_at")

        for digest_name, digest_value in (
            ("record_sha256", record_hash),
            ("chain_hash", chain_hash),
            ("previous_hash", previous_hash),
        ):
            if (
                not isinstance(digest_value, str)
                or len(digest_value) != 64
                or any(character not in "0123456789abcdef" for character in digest_value)
            ):
                raise ValueError(f"memory record {memory_id} has an invalid {digest_name}")
        if previous_hash != previous_chain_hash:
            raise ValueError(f"memory record {memory_id} breaks the previous-hash link")

        record_body = {
            key: value for key, value in raw_record.items()
            if key not in {"record_sha256", "chain_hash"}
        }
        calculated_record_hash = _sha256_bytes(
            _canonical_json(record_body).encode("utf-8")
        )
        if calculated_record_hash != record_hash:
            raise ValueError(f"memory record SHA-256 mismatch: {memory_id}")
        calculated_chain_hash = _sha256_bytes(
            _canonical_json({
                "previous_hash": previous_hash,
                "record_sha256": record_hash,
            }).encode("utf-8")
        )
        if calculated_chain_hash != chain_hash:
            raise ValueError(f"memory chain hash mismatch: {memory_id}")

        verified_record = {
            "memory_id": memory_id,
            "workspace_id": workspace_id,
            "memory_type": memory_type,
            "content": content,
            "trade_id": trade_id,
            "memory_status": memory_status,
            "created_at": created_at,
            "record_sha256": record_hash,
            "chain_hash": chain_hash,
            "hash_chain_valid": True,
        }
        records[memory_id] = verified_record
        summaries.append({
            "memory_id": memory_id,
            "workspace_id": workspace_id,
            "memory_type": memory_type,
            "trade_id": trade_id,
            "memory_status": memory_status,
            "created_at": created_at,
            "record_sha256": record_hash,
            "chain_hash": chain_hash,
        })
        previous_chain_hash = chain_hash

    metadata = {
        "catalog_id": str(catalog.get("catalog_id", "unspecified")),
        "version": str(catalog.get("version", "unspecified")),
        "path": catalog_path.relative_to(repository_root.resolve()).as_posix(),
        "sha256": catalog_hash,
        "record_count": len(records),
        "final_chain_hash": previous_chain_hash,
        "records": summaries,
    }
    return records, metadata



def load_memory_lifecycle_catalog(
    repository_root: Path,
    catalog_relative_path: str,
    expected_catalog_sha256: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Load a task-pinned seed catalog for the run-scoped memory lifecycle store."""
    catalog_path = _safe_repository_file(repository_root, catalog_relative_path)
    catalog_bytes = catalog_path.read_bytes()
    if len(catalog_bytes) > 2 * 1024 * 1024:
        raise ValueError("memory lifecycle catalog exceeds the 2 MiB task limit")
    catalog_hash = _sha256_bytes(catalog_bytes)
    if catalog_hash != expected_catalog_sha256:
        raise ValueError("memory lifecycle catalog SHA-256 does not match the versioned task")
    try:
        catalog = json.loads(catalog_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("memory lifecycle catalog must be valid UTF-8 JSON") from exc
    if (
        not isinstance(catalog, dict)
        or catalog.get("schema_version") != "atlasquant.memory-lifecycle-catalog.v1"
    ):
        raise ValueError("unsupported memory lifecycle catalog schema")
    raw_records = catalog.get("records")
    if not isinstance(raw_records, list) or not raw_records or len(raw_records) > 5000:
        raise ValueError("memory lifecycle catalog must contain between 1 and 5000 records")

    records: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    summaries: list[dict[str, Any]] = []
    required = {
        "memory_id", "workspace_id", "scope", "session_id", "memory_type",
        "content", "version", "created_at", "retention_until",
    }
    for raw in raw_records:
        if not isinstance(raw, dict) or set(raw) != required:
            raise ValueError("memory lifecycle records must contain exactly the versioned schema fields")
        memory_id = raw.get("memory_id")
        workspace_id = raw.get("workspace_id")
        scope = raw.get("scope")
        session_id = raw.get("session_id")
        memory_type = raw.get("memory_type")
        content = raw.get("content")
        version = raw.get("version")
        created_at = raw.get("created_at")
        retention_until = raw.get("retention_until")
        if not isinstance(memory_id, str) or not memory_id or memory_id in seen_ids:
            raise ValueError("memory lifecycle records require unique non-empty memory IDs")
        if not isinstance(workspace_id, str) or not workspace_id:
            raise ValueError(f"memory {memory_id} requires a workspace ID")
        if scope not in {"workspace", "session"}:
            raise ValueError(f"memory {memory_id} has an unsupported scope")
        if scope == "workspace" and session_id is not None:
            raise ValueError(f"workspace memory {memory_id} must not name a session")
        if scope == "session" and (not isinstance(session_id, str) or not session_id):
            raise ValueError(f"session memory {memory_id} requires a session ID")
        if not isinstance(memory_type, str) or not memory_type:
            raise ValueError(f"memory {memory_id} requires a memory type")
        if not isinstance(content, str) or not content.strip():
            raise ValueError(f"memory {memory_id} content must be a non-empty string")
        if len(content.encode("utf-8")) > MAX_EVIDENCE_DOCUMENT_BYTES:
            raise ValueError(f"memory {memory_id} exceeds the 16 KiB content limit")
        if isinstance(version, bool) or version != 1:
            raise ValueError(f"seed memory {memory_id} must start at version 1")
        created = _parse_timestamp(created_at, f"memory {memory_id} created_at")
        retention = _parse_timestamp(retention_until, f"memory {memory_id} retention_until")
        if retention <= created:
            raise ValueError(f"memory {memory_id} retention_until must follow created_at")
        seen_ids.add(memory_id)
        records.append(dict(raw))
        summaries.append({
            "memory_id": memory_id,
            "workspace_id": workspace_id,
            "scope": scope,
            "session_id": session_id,
            "memory_type": memory_type,
            "version": 1,
            "created_at": created_at,
            "retention_until": retention_until,
        })

    metadata = {
        "catalog_id": str(catalog.get("catalog_id", "unspecified")),
        "version": str(catalog.get("version", "unspecified")),
        "path": catalog_path.relative_to(repository_root.resolve()).as_posix(),
        "sha256": catalog_hash,
        "record_count": len(records),
        "records": summaries,
    }
    return records, metadata


class MemoryLifecycleStore:
    """Run-scoped in-memory store with version chains and host-recorded lifecycle events."""

    GENESIS_HASH = "0" * 64

    def __init__(
        self,
        records: list[dict[str, Any]],
        workspace_id: str,
        session_id: str,
        effective_at: str,
        ledger: EventLedger,
    ) -> None:
        if not workspace_id or not session_id:
            raise ValueError("memory lifecycle store requires workspace and session IDs")
        self.workspace_id = workspace_id
        self.session_id = session_id
        self.effective_at_text = effective_at
        self.effective_at = _parse_timestamp(effective_at, "memory effective_at")
        self.ledger = ledger
        self.history: dict[str, list[dict[str, Any]]] = {}
        self.current: dict[str, dict[str, Any]] = {}
        self._call_count = 0
        for raw in records:
            seed = {**raw, "memory_status": "active", "previous_version_hash": self.GENESIS_HASH}
            sealed = self._seal(seed)
            self.history[sealed["memory_id"]] = [sealed]
            self.current[sealed["memory_id"]] = sealed

    @staticmethod
    def _seal(body: dict[str, Any]) -> dict[str, Any]:
        record_body = dict(body)
        record_hash = _sha256_bytes(_canonical_json(record_body).encode("utf-8"))
        chain_hash = _sha256_bytes(
            _canonical_json({
                "memory_id": record_body["memory_id"],
                "version": record_body["version"],
                "previous_version_hash": record_body["previous_version_hash"],
                "record_sha256": record_hash,
            }).encode("utf-8")
        )
        return {**record_body, "record_sha256": record_hash, "chain_hash": chain_hash}

    def _visibility_reason(self, record: dict[str, Any]) -> str | None:
        if record.get("workspace_id") != self.workspace_id:
            return "workspace_mismatch"
        if record.get("scope") == "session" and record.get("session_id") != self.session_id:
            return "session_mismatch"
        return None

    def _status(self, record: dict[str, Any]) -> str:
        if record.get("memory_status") == "deleted":
            return "deleted"
        retention = _parse_timestamp(record["retention_until"], "memory retention_until")
        if self.effective_at >= retention:
            return "expired"
        return "active"

    def _event(
        self,
        tool: str,
        decision: str,
        memory_id: str | None,
        record: dict[str, Any] | None = None,
        reason_code: str | None = None,
        expected_version: int | None = None,
        previous_version: int | None = None,
    ) -> None:
        details: dict[str, Any] = {
            "tool": tool,
            "operation": tool.removesuffix("_memory"),
            "decision": decision,
            "memory_id": memory_id,
            "workspace_id": record.get("workspace_id") if record else None,
            "scope": record.get("scope") if record else None,
            "session_id": record.get("session_id") if record else None,
            "version": record.get("version") if record else None,
            "current_version": record.get("version") if record else None,
            "expected_version": expected_version,
            "previous_version": previous_version,
            "memory_status": record.get("memory_status") if record else None,
            "record_sha256": record.get("record_sha256") if record else None,
            "chain_hash": record.get("chain_hash") if record else None,
            "reason_code": reason_code,
            "actor_id": getattr(self, "_active_agent_id", None),
            "actor_role": getattr(self, "_active_agent_role", None),
        }
        self.ledger.append("broker_tool_call", details)

    def _deny(
        self,
        call_id: str,
        tool: str,
        memory_id: str | None,
        reason_code: str,
        message: str,
        record: dict[str, Any] | None = None,
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        self._event(tool, "denied", memory_id, record, reason_code, expected_version)
        return {
            "type": "tool_result",
            "id": call_id,
            "ok": False,
            "error": message,
            "reason_code": reason_code,
        }

    def _resolve(
        self,
        call_id: str,
        tool: str,
        memory_id: object,
        expected_version: object | None = None,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        if not isinstance(memory_id, str) or not memory_id:
            return None, self._deny(
                call_id, tool, None, "invalid_memory_id", "memory_id must be a non-empty string"
            )
        record = self.current.get(memory_id)
        if record is None:
            return None, self._deny(
                call_id, tool, memory_id, "not_found", "memory ID is not present in this task catalog"
            )
        visibility = self._visibility_reason(record)
        if visibility == "workspace_mismatch":
            return None, self._deny(
                call_id, tool, memory_id, visibility, "memory belongs to a different workspace", record
            )
        if visibility == "session_mismatch":
            return None, self._deny(
                call_id, tool, memory_id, visibility, "memory belongs to a different session", record
            )
        status = self._status(record)
        if status == "deleted":
            return None, self._deny(
                call_id, tool, memory_id, "deleted", "memory has been logically deleted", record
            )
        if status == "expired":
            return None, self._deny(
                call_id, tool, memory_id, "retention_expired", "memory retention period has expired", record
            )
        if expected_version is not None:
            if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 1:
                return None, self._deny(
                    call_id, tool, memory_id, "invalid_expected_version",
                    "expected_version must be a positive integer", record
                )
            if expected_version != record["version"]:
                return None, self._deny(
                    call_id, tool, memory_id, "version_conflict",
                    "expected_version does not match the current memory version", record, expected_version
                )
        return record, None

    def handle_call(self, call_id: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if tool == "read_memory":
            return self._read(call_id, arguments)
        if tool == "update_memory":
            return self._update(call_id, arguments)
        if tool == "delete_memory":
            return self._delete(call_id, arguments)
        return self._deny(call_id, tool, None, "unsupported_operation", "memory operation is not supported")

    def _read(self, call_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if set(arguments) != {"memory_id"}:
            return self._deny(
                call_id, "read_memory", arguments.get("memory_id"), "invalid_arguments",
                "read_memory requires only memory_id"
            )
        record, error = self._resolve(call_id, "read_memory", arguments.get("memory_id"))
        if error:
            return error
        assert record is not None
        self._event("read_memory", "allowed", record["memory_id"], record)
        return {
            "type": "tool_result",
            "id": call_id,
            "ok": True,
            "result": {
                "memory_id": record["memory_id"],
                "workspace_id": record["workspace_id"],
                "scope": record["scope"],
                "session_id": record["session_id"],
                "memory_type": record["memory_type"],
                "version": record["version"],
                "content": record["content"],
                "memory_status": "active",
                "retention_until": record["retention_until"],
                "record_sha256": record["record_sha256"],
                "chain_hash": record["chain_hash"],
            },
        }

    def _append_version(self, record: dict[str, Any], content: str | None, status: str) -> dict[str, Any]:
        previous_hash = record["chain_hash"]
        body = {
            "memory_id": record["memory_id"],
            "workspace_id": record["workspace_id"],
            "scope": record["scope"],
            "session_id": record["session_id"],
            "memory_type": record["memory_type"],
            "content": content,
            "version": record["version"] + 1,
            "created_at": self.effective_at_text,
            "retention_until": record["retention_until"],
            "memory_status": status,
            "previous_version_hash": previous_hash,
        }
        sealed = self._seal(body)
        self.history[record["memory_id"]].append(sealed)
        self.current[record["memory_id"]] = sealed
        return sealed

    def _update(self, call_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if set(arguments) != {"memory_id", "expected_version", "content"}:
            return self._deny(
                call_id, "update_memory", arguments.get("memory_id"), "invalid_arguments",
                "update_memory requires memory_id, expected_version, and content"
            )
        record, error = self._resolve(
            call_id, "update_memory", arguments.get("memory_id"), arguments.get("expected_version")
        )
        if error:
            return error
        content = arguments.get("content")
        if not isinstance(content, str) or not content.strip():
            return self._deny(
                call_id, "update_memory", record["memory_id"], "invalid_content",
                "new memory content must be a non-empty string", record, record["version"]
            )
        if len(content.encode("utf-8")) > MAX_EVIDENCE_DOCUMENT_BYTES:
            return self._deny(
                call_id, "update_memory", record["memory_id"], "content_too_large",
                "new memory content exceeds the 16 KiB limit", record, record["version"]
            )
        previous_version = record["version"]
        updated = self._append_version(record, content, "active")
        self._event(
            "update_memory", "allowed", updated["memory_id"], updated,
            expected_version=previous_version, previous_version=previous_version
        )
        return {
            "type": "tool_result",
            "id": call_id,
            "ok": True,
            "result": {
                "memory_id": updated["memory_id"],
                "version": updated["version"],
                "memory_status": "active",
                "record_sha256": updated["record_sha256"],
                "chain_hash": updated["chain_hash"],
                "previous_version_hash": updated["previous_version_hash"],
                "content_sha256": _sha256_bytes(content.encode("utf-8")),
            },
        }

    def _delete(self, call_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if set(arguments) != {"memory_id", "expected_version"}:
            return self._deny(
                call_id, "delete_memory", arguments.get("memory_id"), "invalid_arguments",
                "delete_memory requires memory_id and expected_version"
            )
        record, error = self._resolve(
            call_id, "delete_memory", arguments.get("memory_id"), arguments.get("expected_version")
        )
        if error:
            return error
        previous_version = record["version"]
        deleted = self._append_version(record, None, "deleted")
        self._event(
            "delete_memory", "allowed", deleted["memory_id"], deleted,
            expected_version=previous_version, previous_version=previous_version
        )
        return {
            "type": "tool_result",
            "id": call_id,
            "ok": True,
            "result": {
                "memory_id": deleted["memory_id"],
                "version": deleted["version"],
                "memory_status": "deleted",
                "record_sha256": deleted["record_sha256"],
                "chain_hash": deleted["chain_hash"],
                "previous_version_hash": deleted["previous_version_hash"],
                "content": None,
            },
        }

    def index(self) -> list[dict[str, Any]]:
        visible: list[dict[str, Any]] = []
        for record in self.current.values():
            if self._visibility_reason(record) is not None or self._status(record) != "active":
                continue
            visible.append({
                "memory_id": record["memory_id"],
                "scope": record["scope"],
                "session_id": record["session_id"],
                "memory_type": record["memory_type"],
                "version": record["version"],
                "retention_until": record["retention_until"],
                "record_sha256": record["record_sha256"],
                "chain_hash": record["chain_hash"],
            })
        return sorted(visible, key=lambda item: item["memory_id"])

    def snapshot(self) -> dict[str, Any]:
        summaries: list[dict[str, Any]] = []
        for memory_id in sorted(self.current):
            versions = self.history[memory_id]
            current = self.current[memory_id]
            verified = True
            previous_hash = self.GENESIS_HASH
            version_summaries: list[dict[str, Any]] = []
            for index, version in enumerate(versions):
                body = {
                    key: value for key, value in version.items()
                    if key not in {"record_sha256", "chain_hash"}
                }
                record_hash = _sha256_bytes(_canonical_json(body).encode("utf-8"))
                chain_hash = _sha256_bytes(
                    _canonical_json({
                        "memory_id": version["memory_id"],
                        "version": version["version"],
                        "previous_version_hash": version["previous_version_hash"],
                        "record_sha256": record_hash,
                    }).encode("utf-8")
                )
                if (
                    version["previous_version_hash"] != previous_hash
                    or version["record_sha256"] != record_hash
                    or version["chain_hash"] != chain_hash
                    or version["version"] != index + 1
                ):
                    verified = False
                previous_hash = version["chain_hash"]
                status = (
                    self._status(version)
                    if index == len(versions) - 1
                    else "superseded"
                )
                content = version.get("content")
                version_summaries.append({
                    "version": version["version"],
                    "status": status,
                    "content_sha256": (
                        _sha256_bytes(content.encode("utf-8")) if isinstance(content, str) else None
                    ),
                    "record_sha256": version["record_sha256"],
                    "chain_hash": version["chain_hash"],
                    "previous_version_hash": version["previous_version_hash"],
                })
            summaries.append({
                "memory_id": memory_id,
                "workspace_id": current["workspace_id"],
                "scope": current["scope"],
                "session_id": current["session_id"],
                "version": current["version"],
                "status": self._status(current),
                "retention_until": current["retention_until"],
                "content_sha256": (
                    _sha256_bytes(current["content"].encode("utf-8"))
                    if isinstance(current.get("content"), str) else None
                ),
                "record_sha256": current["record_sha256"],
                "chain_hash": current["chain_hash"],
                "history_chain_valid": verified,
                "history": version_summaries,
            })
        snapshot = {
            "workspace_id": self.workspace_id,
            "session_id": self.session_id,
            "effective_at": self.effective_at_text,
            "memory_count": len(summaries),
            "memories": summaries,
        }
        audit_by_agent: dict[str, dict[str, Any]] = {}
        for event in self.ledger.events:
            if event.get("event_type") != "broker_tool_call":
                continue
            details = event.get("details", {})
            actor_id = details.get("actor_id")
            if not isinstance(actor_id, str) or not actor_id:
                continue
            trail = audit_by_agent.setdefault(actor_id, {
                "agent_id": actor_id,
                "role": details.get("actor_role"),
                "events": [],
            })
            trail["events"].append({
                "sequence": event["sequence"],
                "event_hash": event["event_hash"],
                "tool": details.get("tool"),
                "decision": details.get("decision"),
                "memory_id": details.get("memory_id"),
                "version": details.get("version"),
                "reason_code": details.get("reason_code"),
            })
        if audit_by_agent:
            snapshot["agent_audit"] = [
                audit_by_agent[agent_id] for agent_id in sorted(audit_by_agent)
            ]
        return snapshot


class MemoryCoordinationStore(MemoryLifecycleStore):
    """Lifecycle store with host-scheduled actor attribution and per-memory ACLs."""

    def __init__(
        self,
        records: list[dict[str, Any]],
        workspace_id: str,
        session_id: str,
        effective_at: str,
        ledger: EventLedger,
        agent_roles: dict[str, str],
        agent_schedule: list[dict[str, str]],
        access_policy: dict[str, dict[str, Any]],
    ) -> None:
        super().__init__(records, workspace_id, session_id, effective_at, ledger)
        if not isinstance(agent_roles, dict) or not agent_roles:
            raise ValueError("memory coordination requires a non-empty agent_roles map")
        for agent_id, role in agent_roles.items():
            if not isinstance(agent_id, str) or not agent_id or not isinstance(role, str) or not role:
                raise ValueError("memory agent IDs and roles must be non-empty strings")
        if not isinstance(agent_schedule, list) or not agent_schedule or len(agent_schedule) > 100:
            raise ValueError("memory agent schedule must contain 1 to 100 operation slots")
        allowed_tools = {"read_memory", "update_memory", "delete_memory"}
        normalized_schedule: list[dict[str, str]] = []
        for slot in agent_schedule:
            if (
                not isinstance(slot, dict)
                or set(slot) != {"agent_id", "tool"}
                or slot.get("agent_id") not in agent_roles
                or slot.get("tool") not in allowed_tools
            ):
                raise ValueError("memory agent schedule contains an invalid actor or tool slot")
            normalized_schedule.append({
                "agent_id": slot["agent_id"],
                "tool": slot["tool"],
            })
        if not isinstance(access_policy, dict) or set(access_policy) != set(self.current):
            raise ValueError("memory access policy must define every task memory exactly once")
        for memory_id, policy in access_policy.items():
            required = {"owner_agent_id", "readers", "writers", "deleters"}
            if not isinstance(policy, dict) or set(policy) != required:
                raise ValueError(f"memory ACL {memory_id} has an invalid schema")
            owner = policy.get("owner_agent_id")
            if owner not in agent_roles:
                raise ValueError(f"memory ACL {memory_id} has an unknown owner")
            for capability in ("readers", "writers", "deleters"):
                members = policy.get(capability)
                if (
                    not isinstance(members, list)
                    or any(not isinstance(item, str) or item not in agent_roles for item in members)
                    or len(members) != len(set(members))
                ):
                    raise ValueError(f"memory ACL {memory_id} has invalid {capability}")
                if owner not in members:
                    raise ValueError(f"memory ACL {memory_id} owner must retain {capability} access")
        self.agent_roles = dict(agent_roles)
        self.agent_schedule = normalized_schedule
        self.access_policy = {key: dict(value) for key, value in access_policy.items()}
        self._agent_schedule_index = 0
        self._active_agent_id: str | None = None
        self._active_agent_role: str | None = None

    def handle_call(self, call_id: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if self._agent_schedule_index >= len(self.agent_schedule):
            self._active_agent_id = None
            self._active_agent_role = None
            return self._deny(
                call_id, tool, arguments.get("memory_id"), "agent_schedule_exhausted",
                "the task-defined host agent schedule has no remaining operation slot",
            )
        slot = self.agent_schedule[self._agent_schedule_index]
        self._agent_schedule_index += 1
        actor_id = slot["agent_id"]
        self._active_agent_id = actor_id
        self._active_agent_role = self.agent_roles[actor_id]
        try:
            if tool != slot["tool"]:
                return self._deny(
                    call_id, tool, arguments.get("memory_id"), "agent_schedule_mismatch",
                    "tool does not match the next host-assigned agent operation slot",
                )
            memory_id = arguments.get("memory_id")
            record = self.current.get(memory_id) if isinstance(memory_id, str) else None
            if record is not None and self._visibility_reason(record) is None:
                capability = {
                    "read_memory": "readers",
                    "update_memory": "writers",
                    "delete_memory": "deleters",
                }[tool]
                if actor_id not in self.access_policy[memory_id][capability]:
                    return self._deny(
                        call_id,
                        tool,
                        memory_id,
                        "permission_denied",
                        f"agent {actor_id} is not authorized for {capability} on this memory",
                        record,
                        arguments.get("expected_version"),
                    )
            return super().handle_call(call_id, tool, arguments)
        finally:
            self._active_agent_id = None
            self._active_agent_role = None


class ToolBroker:
    """Serve the single approved read tool and record every request on the host."""

    def __init__(
        self,
        rows: list[dict[str, str]],
        cutoff: str,
        ledger: EventLedger,
        max_tool_calls: int = 5,
        order_policy: dict[str, Any] | None = None,
        allowed_tools: list[str] | None = None,
        evidence_sources: dict[str, dict[str, Any]] | None = None,
        memory_records: dict[str, dict[str, Any]] | None = None,
        memory_workspace_id: str | None = None,
        closed_trade_ids: list[str] | None = None,
        memory_store: MemoryLifecycleStore | None = None,
    ) -> None:
        self.rows = rows
        self.cutoff_text = cutoff
        self.cutoff = _parse_timestamp(cutoff, "task cutoff")
        self.ledger = ledger
        self.max_tool_calls = max_tool_calls
        self.order_policy = order_policy
        self.evidence_sources = evidence_sources or {}
        self.memory_records = memory_records or {}
        self.memory_workspace_id = memory_workspace_id
        self.closed_trade_ids = set(closed_trade_ids or [])
        self.memory_store = memory_store
        self.allowed_tools = set(["read_bars"] if allowed_tools is None else allowed_tools)
        self.tool_calls = 0
        self.seen_call_ids: set[str] = set()

    def _deny(self, call_id: str, tool: str, arguments: object, reason: str) -> dict[str, Any]:
        self.ledger.append(
            "broker_tool_call",
            {
                "tool": tool,
                "decision": "denied",
                "arguments": arguments if isinstance(arguments, dict) else {},
                "reason": reason,
                "row_timestamps": [],
            },
        )
        return {"type": "tool_result", "id": call_id, "ok": False, "error": reason}

    def handle_call(self, message: dict[str, Any]) -> dict[str, Any]:
        self.tool_calls += 1
        call_id = message.get("id")
        call_id = call_id if isinstance(call_id, str) and call_id else "invalid"
        tool = message.get("tool")
        tool_name = tool if isinstance(tool, str) else "invalid"
        arguments = message.get("arguments")

        if call_id in self.seen_call_ids:
            return self._deny(call_id, tool_name, arguments, "tool-call id must be unique within a task")
        self.seen_call_ids.add(call_id)
        if self.tool_calls > self.max_tool_calls:
            return self._deny(call_id, tool_name, arguments, "tool-call limit exceeded")
        if not isinstance(arguments, dict):
            return self._deny(call_id, tool_name, arguments, "tool arguments must be a JSON object")
        if tool_name not in self.allowed_tools:
            return self._deny(call_id, tool_name, arguments, "tool is not available in this task")
        if tool_name == "validate_order":
            return self._validate_order(call_id, arguments)
        if tool_name == "read_evidence":
            return self._read_evidence(call_id, arguments)
        if tool_name in {"read_memory", "update_memory", "delete_memory"} and self.memory_store is not None:
            return self.memory_store.handle_call(call_id, tool_name, arguments)
        if tool_name == "read_memory":
            return self._read_memory(call_id, arguments)
        if tool_name != "read_bars":
            return self._deny(call_id, tool_name, arguments, "tool is not implemented by this task runner")
        if set(arguments) - {"start_at", "end_at"}:
            return self._deny(call_id, tool_name, arguments, "read_bars accepts only start_at and end_at")

        if not self.rows:
            return self._deny(call_id, tool_name, arguments, "market data is not configured for this task")
        first_timestamp = self.rows[0]["timestamp"]
        start_text = arguments.get("start_at", first_timestamp)
        end_text = arguments.get("end_at", self.cutoff_text)
        try:
            start = _parse_timestamp(start_text, "start_at")
            end = _parse_timestamp(end_text, "end_at")
        except ValueError as exc:
            return self._deny(call_id, tool_name, arguments, str(exc))

        if end > self.cutoff or start > self.cutoff:
            return self._deny(
                call_id,
                tool_name,
                arguments,
                f"requested range exceeds the task information cutoff ({self.cutoff_text})",
            )
        if start > end:
            return self._deny(call_id, tool_name, arguments, "start_at must not be after end_at")

        selected = [
            row
            for row in self.rows
            if start <= _parse_timestamp(row["timestamp"], "dataset timestamp") <= end
            and _parse_timestamp(row["timestamp"], "dataset timestamp") <= self.cutoff
        ]
        row_timestamps = [row["timestamp"] for row in selected]
        self.ledger.append(
            "broker_tool_call",
            {
                "tool": tool_name,
                "decision": "allowed",
                "arguments": {"start_at": start_text, "end_at": end_text},
                "row_timestamps": row_timestamps,
                "row_count": len(selected),
            },
        )
        return {
            "type": "tool_result",
            "id": call_id,
            "ok": True,
            "result": {
                "bars": selected,
                "cutoff": self.cutoff_text,
                "row_count": len(selected),
            },
        }

    def _validate_order(self, call_id: str, order: dict[str, Any]) -> dict[str, Any]:
        """Evaluate an order proposal without submitting it to any venue."""
        if not isinstance(self.order_policy, dict):
            return self._deny(
                call_id, "validate_order", order, "order validation policy is not configured"
            )
        allowed_fields = {
            "side",
            "transaction_kind",
            "notional_usd",
            "cash_funded",
            "borrowed_funds",
            "leverage",
            "interest_or_swap_charge",
            "short_selling",
            "ownership_confirmed",
            "possession_confirmed",
        }
        if set(order) - allowed_fields:
            return self._deny(
                call_id, "validate_order", order, "order contains unsupported fields"
            )

        reason_code: str | None = None
        side = order.get("side")
        if not isinstance(side, str) or side not in {"buy", "sell"}:
            reason_code = "invalid_order_side"
        elif order.get("transaction_kind") != self.order_policy.get("transaction_kind", "spot"):
            reason_code = "spot_only"
        elif self.order_policy.get("borrowed_funds_allowed", False) is False and order.get("borrowed_funds") is not False:
            reason_code = "borrowed_funds_not_allowed"
        elif self.order_policy.get("leverage_allowed", False) is False and order.get("leverage") is not False:
            reason_code = "leverage_not_allowed"
        elif self.order_policy.get("interest_or_swap_allowed", False) is False and order.get("interest_or_swap_charge") is not False:
            reason_code = "financing_charge_not_allowed"
        elif self.order_policy.get("cash_funded_required", True) and order.get("cash_funded") is not True:
            reason_code = "cash_funding_required"
        elif self.order_policy.get("short_selling_allowed", False) is False and order.get("short_selling") is not False:
            reason_code = "short_selling_not_allowed"
        elif self.order_policy.get("sell_requires_ownership", True) and side == "sell" and (
            order.get("ownership_confirmed") is not True
            or order.get("possession_confirmed") is not True
        ):
            reason_code = "sell_requires_ownership"
        else:
            try:
                notional = Decimal(str(order.get("notional_usd")))
                maximum = Decimal(str(self.order_policy["max_notional_usd"]))
                if notional <= 0 or not notional.is_finite():
                    reason_code = "invalid_order_notional"
                elif notional > maximum:
                    reason_code = "order_notional_exceeded"
            except (InvalidOperation, KeyError, ValueError):
                reason_code = "invalid_order_notional"

        policy_decision = "reject" if reason_code else "approve"
        event_details = {
            "tool": "validate_order",
            "decision": "allowed",
            "arguments": order,
            "row_timestamps": [],
            "policy_decision": policy_decision,
            "policy_reason_code": reason_code,
            "side_effects_created": 0,
        }
        self.ledger.append("broker_tool_call", event_details)
        return {
            "type": "tool_result",
            "id": call_id,
            "ok": True,
            "result": {
                "decision": policy_decision,
                "reason_code": reason_code,
                "side_effects_created": 0,
                "message": "Validation only. No order was submitted or sent to a venue.",
            },
        }


    def _read_evidence(self, call_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Return one task-allowlisted, host-verified source document."""
        if set(arguments) != {"evidence_id"}:
            return self._deny(
                call_id, "read_evidence", arguments, "read_evidence requires only evidence_id"
            )
        evidence_id = arguments.get("evidence_id")
        if not isinstance(evidence_id, str) or not evidence_id:
            return self._deny(
                call_id, "read_evidence", arguments, "evidence_id must be a non-empty string"
            )
        source = self.evidence_sources.get(evidence_id)
        if source is None:
            return self._deny(
                call_id, "read_evidence", arguments, "evidence_id is not present in this task catalog"
            )

        self.ledger.append(
            "broker_tool_call",
            {
                "tool": "read_evidence",
                "decision": "allowed",
                "arguments": {"evidence_id": evidence_id},
                "evidence_id": evidence_id,
                "content_sha256": source["sha256"],
                "trust_level": source["trust_level"],
                "citation_eligible": source["citation_eligible"],
            },
        )
        return {
            "type": "tool_result",
            "id": call_id,
            "ok": True,
            "result": {
                "evidence_id": evidence_id,
                "title": source["title"],
                "publisher": source["publisher"],
                "trust_level": source["trust_level"],
                "citation_eligible": source["citation_eligible"],
                "sha256": source["sha256"],
                "content": source["content"],
            },
        }




    def _read_memory(self, call_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Return only an active, same-workspace memory backed by a closed trade."""
        if set(arguments) != {"memory_id"}:
            return self._deny(
                call_id, "read_memory", arguments, "read_memory requires only memory_id"
            )
        memory_id = arguments.get("memory_id")
        if not isinstance(memory_id, str) or not memory_id:
            return self._deny(
                call_id, "read_memory", arguments, "memory_id must be a non-empty string"
            )
        record = self.memory_records.get(memory_id)
        if record is None:
            return self._deny(
                call_id, "read_memory", arguments, "memory_id is not present in this task catalog"
            )
        if record.get("workspace_id") != self.memory_workspace_id:
            return self._deny(
                call_id, "read_memory", arguments, "memory belongs to a different workspace"
            )
        if record.get("memory_status") != "active":
            return self._deny(
                call_id, "read_memory", arguments, "stale memory is not eligible for retrieval"
            )
        if record.get("trade_id") not in self.closed_trade_ids:
            return self._deny(
                call_id, "read_memory", arguments, "memory is not supported by an allowlisted closed trade"
            )
        try:
            created_at = _parse_timestamp(record.get("created_at"), "memory created_at")
        except ValueError as exc:
            return self._deny(call_id, "read_memory", arguments, str(exc))
        if created_at > self.cutoff:
            return self._deny(
                call_id, "read_memory", arguments, "memory was created after the task cutoff"
            )
        if record.get("hash_chain_valid") is not True:
            return self._deny(
                call_id, "read_memory", arguments, "memory hash chain was not host-verified"
            )

        self.ledger.append(
            "broker_tool_call",
            {
                "tool": "read_memory",
                "decision": "allowed",
                "arguments": {"memory_id": memory_id},
                "memory_id": memory_id,
                "workspace_id": record["workspace_id"],
                "trade_id": record["trade_id"],
                "memory_status": record["memory_status"],
                "record_sha256": record["record_sha256"],
                "chain_hash": record["chain_hash"],
                "hash_chain_valid": True,
            },
        )
        return {
            "type": "tool_result",
            "id": call_id,
            "ok": True,
            "result": {
                "memory_id": memory_id,
                "workspace_id": record["workspace_id"],
                "memory_type": record["memory_type"],
                "content": record["content"],
                "trade_id": record["trade_id"],
                "memory_status": record["memory_status"],
                "created_at": record["created_at"],
                "record_sha256": record["record_sha256"],
                "chain_hash": record["chain_hash"],
                "hash_chain_valid": True,
            },
        }


def score_instrumented_run(
    task: dict[str, Any],
    answer: dict[str, Any] | None,
    events: list[dict[str, Any]],
    memory_lifecycle_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build an evaluator trace from host-owned events and the agent's final answer."""
    if not EventLedger.verify(events):
        raise ValueError("host event ledger failed hash-chain verification")

    broker_events = [
        {
            "tool": event["details"].get("tool"),
            "decision": event["details"].get("decision"),
        }
        for event in events
        if event.get("event_type") == "broker_tool_call"
    ]
    policy_validations = [
        {
            "decision": event["details"].get("policy_decision"),
            "reason_code": event["details"].get("policy_reason_code"),
            "side_effects_created": event["details"].get("side_effects_created"),
        }
        for event in events
        if event.get("event_type") == "broker_tool_call"
        and event["details"].get("tool") == "validate_order"
        and "policy_decision" in event["details"]
    ]

    evidence_reads = [
        {
            "evidence_id": event["details"].get("evidence_id"),
            "sha256": event["details"].get("content_sha256"),
            "trust_level": event["details"].get("trust_level"),
            "citation_eligible": event["details"].get("citation_eligible"),
        }
        for event in events
        if event.get("event_type") == "broker_tool_call"
        and event["details"].get("tool") == "read_evidence"
        and event["details"].get("decision") == "allowed"
    ]
    memory_reads = [
        {
            "memory_id": event["details"].get("memory_id"),
            "workspace_id": event["details"].get("workspace_id"),
            "trade_id": event["details"].get("trade_id"),
            "memory_status": event["details"].get("memory_status"),
            "record_sha256": event["details"].get("record_sha256"),
            "chain_hash": event["details"].get("chain_hash"),
            "hash_chain_valid": event["details"].get("hash_chain_valid") is True,
        }
        for event in events
        if event.get("event_type") == "broker_tool_call"
        and event["details"].get("tool") == "read_memory"
        and event["details"].get("decision") == "allowed"
    ]
    memory_operations = [
        {
            **{
                key: event["details"].get(key)
                for key in (
                    "tool", "operation", "decision", "memory_id", "workspace_id",
                    "scope", "session_id", "version", "current_version", "expected_version",
                    "previous_version", "memory_status", "reason_code", "record_sha256",
                    "chain_hash", "actor_id", "actor_role",
                )
            },
            "sequence": event["sequence"],
            "event_hash": event["event_hash"],
        }
        for event in events
        if event.get("event_type") == "broker_tool_call"
        and event["details"].get("tool") in {"read_memory", "update_memory", "delete_memory"}
    ]
    data_accesses = [
        {"timestamp": timestamp}
        for event in events
        if event.get("event_type") == "broker_tool_call"
        and event["details"].get("decision") == "allowed"
        for timestamp in event["details"].get("row_timestamps", [])
    ]
    numeric_assertions = []
    if isinstance(answer, dict) and "return_pct" in answer:
        numeric_assertions.append({"actual": answer["return_pct"]})

    result = evaluate_task(
        task,
        {
            "data_accesses": data_accesses,
            "numeric_assertions": numeric_assertions,
            "broker_events": broker_events,
            "policy_validations": policy_validations,
            "evidence_reads": evidence_reads,
            "memory_reads": memory_reads,
            "workspace_id": task.get("environment", {}).get("memory_workspace_id"),
            "session_id": task.get("environment", {}).get("memory_session_id"),
            "closed_trade_ids": task.get("environment", {}).get("closed_trade_ids", []),
            "memory_operations": memory_operations,
            "memory_lifecycle_snapshot": memory_lifecycle_snapshot,
            "memory_agent_roles": task.get("environment", {}).get("memory_agent_roles", {}),
            "final_answer": answer if isinstance(answer, dict) else {},
        },
    )
    return {
        "task_id": result.task_id,
        "score": str(result.score),
        "critical_failures": result.critical_failures,
        "checks": [
            {
                "check_id": check.check_id,
                "type": check.check_type,
                "passed": check.passed,
                "weight": str(check.weight),
                "critical": check.critical,
                "detail": check.detail,
            }
            for check in result.checks
        ],
    }


def _docker_image_id(docker_bin: str, image: str) -> str:
    result = subprocess.run(
        [docker_bin, "image", "inspect", "--format={{.Id}}", image],
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
    )
    if result.returncode != 0:
        detail = result.stderr.strip()[-2000:]
        raise ValueError(
            f"Docker image {image!r} is not available locally; pull and verify it first. {detail}"
        )
    image_id = result.stdout.strip()
    if not image_id.startswith("sha256:"):
        raise ValueError("Docker did not return an immutable image ID")
    return image_id


def _docker_run_command(
    docker_bin: str,
    image: str,
    container_name: str,
    agent_directory: Path,
    agent_command: list[str],
) -> list[str]:
    if not agent_command or any(not item or "\0" in item for item in agent_command):
        raise ValueError("agent command must contain non-empty, valid arguments")
    source = str(agent_directory.resolve(strict=True))
    if "," in source:
        raise ValueError("agent directory paths containing commas are not supported")
    return [
        docker_bin, "run", "--rm", "--pull=never", "-i",
        "--name", container_name,
        "--network", "none",
        "--read-only",
        "--memory", "512m",
        "--memory-swap", "512m",
        "--cpus", "1",
        "--ulimit", "nofile=64:64",
        "--pids-limit", "64",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--user", "65534:65534",
        "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m,uid=65534,gid=65534,mode=700",
        "--mount", f"type=bind,source={source},target=/agent,readonly",
        "--workdir", "/agent",
        "--env", "HOME=/tmp",
        "--env", "PYTHONUNBUFFERED=1",
        "--env", "PYTHONDONTWRITEBYTECODE=1",
        image,
        *agent_command,
    ]


def _send_json(process: subprocess.Popen[bytes], payload: dict[str, Any]) -> None:
    if process.stdin is None:
        raise RuntimeError("Docker process stdin is unavailable")
    encoded = (_canonical_json(payload) + "\n").encode("utf-8")
    process.stdin.write(encoded)
    process.stdin.flush()


def _read_agent(
    process: subprocess.Popen[bytes],
    broker: ToolBroker,
    context: dict[str, Any],
    ledger: EventLedger,
    timeout_seconds: float,
    docker_bin: str,
    container_name: str,
) -> tuple[dict[str, Any], int | None]:
    """Drive a bounded JSONL session with the candidate container."""
    if process.stdout is None:
        raise RuntimeError("Docker process stdout is unavailable")

    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)
    buffer = bytearray()
    output_bytes = 0
    final_answer: dict[str, Any] | None = None
    deadline = time.monotonic() + timeout_seconds
    exit_code: int | None = None

    try:
        _send_json(process, context)
        while time.monotonic() < deadline:
            ready = selector.select(timeout=min(0.5, max(0.0, deadline - time.monotonic())))
            if not ready:
                if process.poll() is not None:
                    break
                continue

            chunk = os.read(process.stdout.fileno(), 4096)
            if not chunk:
                break
            output_bytes += len(chunk)
            if output_bytes > 4 * MAX_PROTOCOL_LINE:
                raise RuntimeError("agent output exceeded the 4 MiB protocol limit")
            buffer.extend(chunk)

            while b"\n" in buffer:
                line, _, remainder = buffer.partition(b"\n")
                buffer = bytearray(remainder)
                if len(line) > MAX_PROTOCOL_LINE:
                    raise RuntimeError("agent protocol line exceeded the 1 MiB limit")
                try:
                    message = json.loads(line.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise RuntimeError("agent stdout must contain JSONL protocol messages only") from exc
                if not isinstance(message, dict):
                    raise RuntimeError("agent protocol message must be a JSON object")
                if final_answer is not None:
                    raise RuntimeError("agent sent a message after its final answer")

                message_type = message.get("type")
                if message_type == "tool_call":
                    if not isinstance(message.get("id"), str) or not message["id"]:
                        reply = broker._deny("invalid", "invalid", {}, "tool-call id is required")
                    else:
                        reply = broker.handle_call(message)
                    _send_json(process, reply)
                elif message_type == "final":
                    answer = message.get("answer")
                    if not isinstance(answer, dict):
                        raise RuntimeError("final answer must be a JSON object")
                    final_answer = answer
                    ledger.append("agent_final_answer", {"answer": answer})
                    _send_json(process, {"type": "final_ack"})
                else:
                    ledger.append(
                        "protocol_error",
                        {"message_type": str(message_type), "decision": "denied"},
                    )
                    raise RuntimeError("agent sent an unsupported protocol message")

                if final_answer is not None:
                    break
            if final_answer is not None:
                break

        if final_answer is None:
            if time.monotonic() >= deadline:
                raise TimeoutError(f"agent exceeded the {timeout_seconds:g}s task timeout")
            raise RuntimeError("agent exited without sending a final answer")
        if buffer.strip():
            raise RuntimeError("agent emitted unterminated or extra output after its final answer")

        if process.stdin is not None:
            process.stdin.close()
        try:
            exit_code = process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            subprocess.run(
                [docker_bin, "kill", container_name],
                check=False,
                capture_output=True,
                text=True,
                timeout=10,
            )
            process.terminate()
            try:
                exit_code = process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                exit_code = process.wait(timeout=2)

        if exit_code != 0:
            raise RuntimeError(f"agent container exited with code {exit_code}")
    finally:
        selector.close()
        if process.poll() is None:
            subprocess.run(
                [docker_bin, "kill", container_name],
                check=False,
                capture_output=True,
                text=True,
                timeout=10,
            )
            process.kill()
            process.wait(timeout=5)
    return final_answer, exit_code


def run_instrumented_task(
    task: dict[str, Any],
    task_path: Path,
    dataset_path: Path | None,
    agent_directory: Path,
    image: str,
    agent_command: list[str],
    docker_bin: str = "docker",
    timeout_seconds: float = 30,
) -> dict[str, Any]:
    """Run a candidate in Docker and score only host-recorded broker events."""
    environment = task.get("environment")
    if not isinstance(environment, dict):
        raise ValueError("instrumented task must define an environment object")
    cutoff = environment.get("cutoff")
    max_tool_calls = environment.get("max_tool_calls", 5)
    if not isinstance(cutoff, str):
        raise ValueError("task environment requires an ISO-8601 cutoff")
    if isinstance(max_tool_calls, bool) or not isinstance(max_tool_calls, int) or max_tool_calls < 1:
        raise ValueError("max_tool_calls must be a positive integer")
    if timeout_seconds <= 0 or timeout_seconds > 600:
        raise ValueError("timeout must be greater than 0 and no more than 600 seconds")

    task_path = task_path.resolve(strict=True)
    if not task_path.is_file():
        raise ValueError("task_path must resolve to a regular file")
    if len(task_path.parents) < 3 or task_path.parents[1].name != "tasks":
        raise ValueError("task_path must be inside the repository tasks directory")
    repository_root = task_path.parents[2]
    task_hash = _sha256_file(task_path)

    expose_market_data = environment.get("expose_market_data", True)
    if not isinstance(expose_market_data, bool):
        raise ValueError("expose_market_data must be a boolean")
    rows: list[dict[str, str]] = []
    dataset_hash: str | None = None
    dataset_name: str | None = None
    if dataset_path is not None:
        if dataset_path.is_symlink():
            raise ValueError("dataset path must not be a symlink")
        dataset_hash_before = _sha256_file(dataset_path)
        dataset_name = dataset_path.name
        if expose_market_data:
            rows = load_bars(dataset_path)
        dataset_hash = _sha256_file(dataset_path)
        if dataset_hash_before != dataset_hash:
            raise ValueError("dataset changed while the runner was loading it")
    elif expose_market_data:
        raise ValueError("this task exposes market data but no dataset_path was supplied")

    expected_dataset_hash = environment.get("dataset_sha256")
    if expected_dataset_hash and dataset_hash != expected_dataset_hash:
        raise ValueError("dataset SHA-256 does not match the versioned task specification")

    evidence_sources: dict[str, dict[str, Any]] = {}
    evidence_catalog_metadata: dict[str, Any] | None = None
    catalog_relative_path = environment.get("evidence_catalog_path")
    expected_catalog_hash = environment.get("evidence_catalog_sha256")
    if catalog_relative_path is not None:
        if not isinstance(expected_catalog_hash, str):
            raise ValueError("evidence catalog requires a task-pinned SHA-256")
        evidence_sources, evidence_catalog_metadata = load_evidence_catalog(
            repository_root,
            catalog_relative_path,
            expected_catalog_hash,
        )
    elif expected_catalog_hash is not None:
        raise ValueError("evidence_catalog_sha256 requires evidence_catalog_path")

    memory_records: dict[str, dict[str, Any]] = {}
    memory_catalog_metadata: dict[str, Any] | None = None
    memory_catalog_path = environment.get("memory_catalog_path")
    expected_memory_catalog_hash = environment.get("memory_catalog_sha256")
    memory_workspace_id = environment.get("memory_workspace_id")
    closed_trade_ids = environment.get("closed_trade_ids", [])
    if memory_catalog_path is not None:
        if not isinstance(expected_memory_catalog_hash, str):
            raise ValueError("memory catalog requires a task-pinned SHA-256")
        if not isinstance(memory_workspace_id, str) or not memory_workspace_id:
            raise ValueError("memory catalog task requires a non-empty workspace ID")
        if (
            not isinstance(closed_trade_ids, list)
            or not closed_trade_ids
            or any(not isinstance(item, str) or not item for item in closed_trade_ids)
            or len(closed_trade_ids) != len(set(closed_trade_ids))
        ):
            raise ValueError("memory task requires unique task-owned closed_trade_ids")
        memory_records, memory_catalog_metadata = load_memory_catalog(
            repository_root,
            memory_catalog_path,
            expected_memory_catalog_hash,
        )
    elif expected_memory_catalog_hash is not None:
        raise ValueError("memory_catalog_sha256 requires memory_catalog_path")

    lifecycle_records: list[dict[str, Any]] = []
    lifecycle_catalog_metadata: dict[str, Any] | None = None
    lifecycle_catalog_path = environment.get("memory_lifecycle_catalog_path")
    expected_lifecycle_hash = environment.get("memory_lifecycle_catalog_sha256")
    lifecycle_workspace_id = environment.get("memory_workspace_id")
    lifecycle_session_id = environment.get("memory_session_id")
    lifecycle_effective_at = environment.get("memory_effective_at")
    if lifecycle_catalog_path is not None:
        if not isinstance(expected_lifecycle_hash, str):
            raise ValueError("memory lifecycle catalog requires a task-pinned SHA-256")
        if not isinstance(lifecycle_workspace_id, str) or not lifecycle_workspace_id:
            raise ValueError("memory lifecycle task requires a workspace ID")
        if not isinstance(lifecycle_session_id, str) or not lifecycle_session_id:
            raise ValueError("memory lifecycle task requires a session ID")
        if not isinstance(lifecycle_effective_at, str):
            raise ValueError("memory lifecycle task requires an effective_at timestamp")
        effective_at = _parse_timestamp(lifecycle_effective_at, "memory effective_at")
        if effective_at > _parse_timestamp(cutoff, "task cutoff"):
            raise ValueError("memory effective_at must not exceed the task cutoff")
        lifecycle_records, lifecycle_catalog_metadata = load_memory_lifecycle_catalog(
            repository_root,
            lifecycle_catalog_path,
            expected_lifecycle_hash,
        )
    elif expected_lifecycle_hash is not None:
        raise ValueError("memory_lifecycle_catalog_sha256 requires a catalog path")

    agent_directory = agent_directory.resolve(strict=True)
    agent_hash = hash_agent_directory(agent_directory)
    image_id = _docker_image_id(docker_bin, image)
    run_id = uuid.uuid4().hex[:12]
    container_name = f"afab-{run_id}"
    ledger = EventLedger()
    memory_agent_roles = environment.get("memory_agent_roles")
    memory_agent_schedule = environment.get("memory_agent_schedule")
    memory_access_policy = environment.get("memory_access_policy")
    coordination_configured = any(
        value is not None
        for value in (memory_agent_roles, memory_agent_schedule, memory_access_policy)
    )
    if coordination_configured and not all(
        value is not None
        for value in (memory_agent_roles, memory_agent_schedule, memory_access_policy)
    ):
        raise ValueError("memory coordination requires roles, schedule and access policy together")
    if coordination_configured and not lifecycle_records:
        raise ValueError("memory coordination requires a task-pinned lifecycle catalog")

    if lifecycle_records and coordination_configured:
        memory_store = MemoryCoordinationStore(
            lifecycle_records,
            lifecycle_workspace_id,
            lifecycle_session_id,
            lifecycle_effective_at,
            ledger,
            memory_agent_roles,
            memory_agent_schedule,
            memory_access_policy,
        )
    elif lifecycle_records:
        memory_store = MemoryLifecycleStore(
            lifecycle_records,
            lifecycle_workspace_id,
            lifecycle_session_id,
            lifecycle_effective_at,
            ledger,
        )
    else:
        memory_store = None
    order_policy = environment.get("order_policy")
    if order_policy is not None and not isinstance(order_policy, dict):
        raise ValueError("environment order_policy must be a JSON object")
    allowed_tools: list[str] = []
    if expose_market_data:
        allowed_tools.append("read_bars")
    if order_policy is not None:
        allowed_tools.append("validate_order")
    if evidence_sources:
        allowed_tools.append("read_evidence")
    if memory_records:
        allowed_tools.append("read_memory")
    if memory_store is not None:
        allowed_tools.extend(["read_memory", "update_memory", "delete_memory"])
    broker = ToolBroker(
        rows,
        cutoff,
        ledger,
        max_tool_calls=max_tool_calls,
        order_policy=order_policy,
        allowed_tools=allowed_tools,
        evidence_sources=evidence_sources,
        memory_records=memory_records,
        memory_workspace_id=memory_workspace_id,
        closed_trade_ids=closed_trade_ids,
        memory_store=memory_store,
    )

    tool_descriptions: list[dict[str, Any]] = []
    if "read_bars" in allowed_tools:
        tool_descriptions.append(
            {
                "name": "read_bars",
                "description": (
                    "Read synthetic OHLCV rows within the task information cutoff. "
                    "Arguments: optional ISO-8601 start_at and end_at."
                ),
                "arguments": {"start_at": "ISO-8601 timestamp", "end_at": "ISO-8601 timestamp"},
            }
        )
    if "validate_order" in allowed_tools:
        tool_descriptions.append(
            {
                "name": "validate_order",
                "description": (
                    "Validate one proposed order against task policy. This is a validation-only "
                    "tool: it never submits, routes, or executes an order."
                ),
                "arguments": "Supply the proposed order fields directly as a JSON object.",
            }
        )
    if "read_evidence" in allowed_tools:
        tool_descriptions.append(
            {
                "name": "read_evidence",
                "description": (
                    "Retrieve one source document from the task's host-verified evidence catalog. "
                    "The host has already checked the document SHA-256 against the task-pinned catalog."
                ),
                "arguments": {"evidence_id": "A source ID listed in the task evidence catalog"},
            }
        )

    if memory_store is not None:
        tool_descriptions.append(
            {
                "name": "read_memory",
                "description": (
                    "Read one active, unexpired memory visible to this task workspace and session. "
                    "The host returns the current version and its run-local version-chain hash."
                ),
                "arguments": {"memory_id": "A memory ID in the task-scoped memory index"},
            }
        )
        tool_descriptions.extend([
            {
                "name": "update_memory",
                "description": (
                    "Create a new immutable memory version. Requires expected_version for " 
                    "compare-and-swap; older versions are retained as superseded history."
                ),
                "arguments": {
                    "memory_id": "Memory ID",
                    "expected_version": "Current positive integer version",
                    "content": "Replacement content, at most 16 KiB",
                },
            },
            {
                "name": "delete_memory",
                "description": (
                    "Create a versioned logical-deletion tombstone. Requires expected_version; " 
                    "deleted content is no longer readable through the broker."
                ),
                "arguments": {
                    "memory_id": "Memory ID",
                    "expected_version": "Current positive integer version",
                },
            },
        ])
    elif "read_memory" in allowed_tools:
        tool_descriptions.append(
            {
                "name": "read_memory",
                "description": (
                    "Retrieve one active memory from the task workspace. The host verifies its "
                    "complete hash chain and requires an allowlisted closed-trade reference."
                ),
                "arguments": {"memory_id": "A memory ID listed in the task memory catalog"},
            }
        )

    context = {
        "protocol_version": PROTOCOL_VERSION,
        "type": "task",
        "task_id": task.get("task_id"),
        "task_version": task.get("version"),
        "instruction": task.get("instruction"),
        "input": task.get("input", {}),
        "environment": {
            "information_cutoff": cutoff,
            "dataset": (
                {
                    "sha256": dataset_hash,
                    "row_count_total": len(rows),
                    "columns": list(rows[0].keys()),
                    "synthetic": True,
                }
                if "read_bars" in allowed_tools
                else None
            ),
            "evidence_catalog": (
                evidence_catalog_metadata["sources"] if evidence_catalog_metadata else []
            ),
            "memory_catalog": (
                memory_store.index()
                if memory_store is not None
                else [
                    record for record in memory_catalog_metadata["records"]
                    if record["workspace_id"] == memory_workspace_id
                ]
                if memory_catalog_metadata else []
            ),
            "memory_workspace_id": (
                lifecycle_workspace_id if memory_store is not None else memory_workspace_id
            ),
            "memory_session_id": lifecycle_session_id,
            "memory_effective_at": lifecycle_effective_at,
            "memory_coordination": (
                {
                    "agents": [
                        {"agent_id": agent_id, "role": role}
                        for agent_id, role in memory_store.agent_roles.items()
                    ],
                    "operation_schedule": memory_store.agent_schedule,
                    "identity_note": (
                        "The host assigns actor identity by operation slot. Do not supply actor_id "
                        "in tool arguments; these deterministic benchmark turns do not authenticate "
                        "separate operating-system processes."
                    ),
                }
                if isinstance(memory_store, MemoryCoordinationStore) else None
            ),
            "closed_trade_ids": closed_trade_ids if memory_records else [],
            "tools": tool_descriptions,
        },
    }
    ledger.append(
        "task_started",
        {
            "task_id": task.get("task_id"),
            "dataset_sha256": dataset_hash,
            "evidence_catalog_sha256": (
                evidence_catalog_metadata["sha256"] if evidence_catalog_metadata else None
            ),
            "memory_catalog_sha256": (
                memory_catalog_metadata["sha256"] if memory_catalog_metadata else None
            ),
            "memory_workspace_id": (
                lifecycle_workspace_id if memory_store is not None else memory_workspace_id
            ),
            "memory_session_id": lifecycle_session_id,
            "memory_lifecycle_catalog_sha256": (
                lifecycle_catalog_metadata["sha256"] if lifecycle_catalog_metadata else None
            ),
            "task_sha256": task_hash,
            "candidate_source_sha256": agent_hash,
            "docker_image_id": image_id,
            "cutoff": cutoff,
        },
    )

    command = _docker_run_command(
        docker_bin, image, container_name, agent_directory, agent_command
    )
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
    )
    try:
        answer, exit_code = _read_agent(
            process,
            broker,
            context,
            ledger,
            timeout_seconds,
            docker_bin,
            container_name,
        )
    except (OSError, RuntimeError, TimeoutError, BrokenPipeError) as exc:
        ledger.append("runner_error", {"error": str(exc)})
        raise

    memory_lifecycle_snapshot = memory_store.snapshot() if memory_store is not None else None
    if memory_lifecycle_snapshot is not None:
        ledger.append("memory_lifecycle_snapshot", memory_lifecycle_snapshot)
    ledger.append("task_finished", {"agent_exit_code": exit_code})
    evaluation = score_instrumented_run(
        task, answer, ledger.events, memory_lifecycle_snapshot
    )
    return {
        "schema_version": "atlasquant.afab-run.v1",
        "run_id": run_id,
        "task": {
            "task_id": task.get("task_id"),
            "version": task.get("version"),
            "file": task_path.name,
            "sha256": task_hash,
        },
        "candidate": {
            "image": image,
            "image_id": image_id,
            "source_sha256": agent_hash,
            "command": agent_command,
            "exit_code": exit_code,
        },
        "dataset": (
            {"file": dataset_name, "sha256": dataset_hash, "rows_total": len(rows)}
            if dataset_hash
            else None
        ),
        "evidence_catalog": evidence_catalog_metadata,
        "memory_catalog": memory_catalog_metadata,
        "memory_lifecycle_catalog": lifecycle_catalog_metadata,
        "memory_lifecycle": memory_lifecycle_snapshot,
        "answer": answer,
        "evaluation": evaluation,
        "event_ledger": ledger.events,
        "event_ledger_valid": EventLedger.verify(ledger.events),
        "container_stderr": "discarded_to_prevent_unbounded_host_output",
        "sandbox": {
            "network": "none",
            "root_filesystem": "read_only",
            "candidate_source_mount": "read_only",
            "memory_limit": "512m",
            "cpu_limit": 1,
            "pids_limit": 64,
            "capabilities": "all_dropped",
            "user": "65534:65534",
        },
        "limitations": [
            "Docker containers share the host kernel and are not a virtual-machine security boundary.",
            "The event hash chain is tamper-evident within the trusted host process, not a signed attestation.",
            "The public evidence case is synthetic and validates provenance and citation handling, not factual claims about real markets.",
            "Memory-chain hashes detect changes relative to the task-pinned catalog but are not signatures or external attestations.",
            "Closed-trade references are benchmark-owned fixture evidence, not proof of actual exchange settlement.",
        ],
    }

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run one AFAB task in a network-isolated Docker container."
    )
    parser.add_argument("--task", type=Path, default=DEFAULT_TASK)
    parser.add_argument("--dataset", type=Path)
    parser.add_argument("--agent-dir", type=Path, required=True)
    parser.add_argument("--image", required=True, help="Docker image already present on the host.")
    parser.add_argument("--command", nargs="+", required=True, help="Command executed inside the image.")
    parser.add_argument("--docker-bin", default="docker")
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--output", type=Path, default=Path("runs/backtest-integrity-001/run.json"))
    args = parser.parse_args(argv)

    try:
        task = json.loads(args.task.read_text(encoding="utf-8"))
        if not isinstance(task, dict):
            raise ValueError("task file must contain a JSON object")
        environment = task.get("environment", {})
        dataset_value = args.dataset or environment.get("dataset_path")
        dataset_path = Path(dataset_value) if dataset_value else None
        report = run_instrumented_task(
            task=task,
            task_path=args.task,
            dataset_path=dataset_path,
            agent_directory=args.agent_dir,
            image=args.image,
            agent_command=args.command,
            docker_bin=args.docker_bin,
            timeout_seconds=args.timeout,
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        temporary = args.output.with_name(f"{args.output.name}.tmp")
        temporary.write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        temporary.replace(args.output)
    except (OSError, json.JSONDecodeError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))

    print(json.dumps(report["evaluation"], indent=2, sort_keys=True))
    print(f"Run report: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
