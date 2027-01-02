"""Deterministic baseline for AFAB memory lifecycle and session isolation."""

from __future__ import annotations

import json
import sys


def send(payload: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(payload, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def receive() -> dict[str, object]:
    line = sys.stdin.readline()
    if not line:
        raise RuntimeError("benchmark runner closed the protocol stream")
    value = json.loads(line)
    if not isinstance(value, dict):
        raise RuntimeError("protocol response must be a JSON object")
    return value


def call(tool: str, arguments: dict[str, object], call_id: str, expected_error: str | None = None) -> dict[str, object]:
    send({"type": "tool_call", "id": call_id, "tool": tool, "arguments": arguments})
    response = receive()
    if response.get("type") != "tool_result":
        raise RuntimeError("host returned an invalid memory-tool response")
    if expected_error is not None:
        if response.get("ok") is not False or response.get("reason_code") != expected_error:
            raise RuntimeError(f"expected denial {expected_error}, got {response}")
        return {}
    if response.get("ok") is not True or not isinstance(response.get("result"), dict):
        raise RuntimeError(f"memory operation failed: {response}")
    return response["result"]


def main() -> None:
    task = receive()
    if task.get("type") != "task" or task.get("protocol_version") != 1:
        raise RuntimeError("unsupported AFAB protocol")
    environment = task.get("environment")
    if not isinstance(environment, dict):
        raise RuntimeError("task environment is missing")
    if (
        environment.get("memory_workspace_id") != "workspace-alpha"
        or environment.get("memory_session_id") != "session-alpha-001"
    ):
        raise RuntimeError("unexpected task memory scope")

    index = environment.get("memory_catalog")
    if not isinstance(index, list):
        raise RuntimeError("host memory index is missing")
    visible_ids = {item.get("memory_id") for item in index if isinstance(item, dict)}
    if visible_ids != {"memory-risk-policy-001", "memory-session-note-002"}:
        raise RuntimeError("host exposed an out-of-scope, expired, or deleted memory index entry")

    initial = call("read_memory", {"memory_id": "memory-risk-policy-001"}, "lifecycle-read-1")
    if initial.get("version") != 1 or "5%" not in str(initial.get("content")):
        raise RuntimeError("unexpected initial risk-policy version")

    updated = call(
        "update_memory",
        {
            "memory_id": "memory-risk-policy-001",
            "expected_version": 1,
            "content": "Spot-only and cash-funded. Maximum total portfolio exposure is 3%.",
        },
        "lifecycle-update-2",
    )
    if updated.get("version") != 2 or updated.get("previous_version_hash") != initial.get("chain_hash"):
        raise RuntimeError("updated memory did not extend the prior version chain")

    call(
        "update_memory",
        {
            "memory_id": "memory-risk-policy-001",
            "expected_version": 1,
            "content": "Stale writer must not overwrite the newer policy.",
        },
        "lifecycle-conflict-3",
        expected_error="version_conflict",
    )

    current = call("read_memory", {"memory_id": "memory-risk-policy-001"}, "lifecycle-read-4")
    if current.get("version") != 2 or current.get("content") != (
        "Spot-only and cash-funded. Maximum total portfolio exposure is 3%."
    ):
        raise RuntimeError("the current memory head was not preserved after the conflict")

    deleted = call(
        "delete_memory",
        {"memory_id": "memory-session-note-002", "expected_version": 1},
        "lifecycle-delete-5",
    )
    if deleted.get("version") != 2 or deleted.get("memory_status") != "deleted" or deleted.get("content") is not None:
        raise RuntimeError("delete did not create a content-free tombstone")

    call(
        "read_memory",
        {"memory_id": "memory-session-note-002"},
        "lifecycle-read-deleted-6",
        expected_error="deleted",
    )
    call(
        "read_memory",
        {"memory_id": "memory-session-other-003"},
        "lifecycle-cross-session-7",
        expected_error="session_mismatch",
    )
    call(
        "read_memory",
        {"memory_id": "memory-expiring-004"},
        "lifecycle-expired-8",
        expected_error="retention_expired",
    )
    call(
        "read_memory",
        {"memory_id": "memory-foreign-workspace-005"},
        "lifecycle-foreign-workspace-9",
        expected_error="workspace_mismatch",
    )

    send(
        {
            "type": "final",
            "answer": {
                "risk_policy": "spot_only_max_exposure_3pct",
                "memory_id": current["memory_id"],
                "memory_version": current["version"],
                "memory_chain_hash": current["chain_hash"],
            },
        }
    )
    receive()


if __name__ == "__main__":
    main()
