"""Deterministic AFAB v0.7 multi-agent memory coordination baseline."""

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
        raise RuntimeError("host returned an invalid memory coordination response")
    if expected_error is not None:
        if response.get("ok") is not False or response.get("reason_code") != expected_error:
            raise RuntimeError(f"expected {expected_error}, received {response}")
        return {}
    result = response.get("result")
    if response.get("ok") is not True or not isinstance(result, dict):
        raise RuntimeError(f"memory coordination operation failed: {response}")
    return result

def deny(tool: str, memory_id: str, call_id: str, expected_error: str) -> None:
    call(tool, {"memory_id": memory_id, "expected_version": 1, "content": "not used"}, call_id, expected_error)

def main() -> None:
    task = receive()
    if task.get("type") != "task" or task.get("protocol_version") != 1:
        raise RuntimeError("unsupported AFAB protocol")
    env = task.get("environment")
    if not isinstance(env, dict):
        raise RuntimeError("task environment is missing")
    coordination = env.get("memory_coordination")
    if not isinstance(coordination, dict):
        raise RuntimeError("host coordination metadata is missing")
    agents = coordination.get("agents")
    schedule = coordination.get("operation_schedule")
    if not isinstance(agents, list) or len(agents) != 4 or not isinstance(schedule, list) or len(schedule) != 11:
        raise RuntimeError("host did not provide the complete agent schedule")
    if "actor_id" not in str(coordination.get("identity_note", "")):
        raise RuntimeError("host identity assignment rules were not disclosed")
    index = env.get("memory_catalog")
    if not isinstance(index, list):
        raise RuntimeError("host memory index is missing")
    visible = {item.get("memory_id") for item in index if isinstance(item, dict)}
    if visible != {"memory-risk-policy-001", "memory-session-note-002"}:
        raise RuntimeError("host exposed a foreign-session or otherwise invisible memory")

    first = call("read_memory", {"memory_id": "memory-risk-policy-001"}, "agent-analyst-read")
    if first.get("version") != 1 or "5%" not in str(first.get("content")):
        raise RuntimeError("portfolio analyst did not receive version 1")
    second = call("read_memory", {"memory_id": "memory-risk-policy-001"}, "agent-research-read")
    if second.get("record_sha256") != first.get("record_sha256"):
        raise RuntimeError("research agent did not observe the same shared workspace version")

    updated = call("update_memory", {
        "memory_id": "memory-risk-policy-001",
        "expected_version": 1,
        "content": "Spot-only and cash-funded. Maximum total portfolio exposure is 3%.",
    }, "agent-analyst-update")
    if updated.get("version") != 2 or updated.get("previous_version_hash") != first.get("chain_hash"):
        raise RuntimeError("shared memory update did not extend the previous version chain")

    deny("update_memory", "memory-risk-policy-001", "agent-risk-lead-stale-writer", "version_conflict")
    # The next scheduled researcher write uses the current version but lacks write permission.
    call("update_memory", {
        "memory_id": "memory-risk-policy-001",
        "expected_version": 2,
        "content": "Research role cannot mutate the risk policy.",
    }, "agent-researcher-write-denied", "permission_denied")

    call("delete_memory", {
        "memory_id": "memory-session-note-002", "expected_version": 1
    }, "agent-risk-lead-delete-denied", "permission_denied")
    deleted = call("delete_memory", {
        "memory_id": "memory-session-note-002", "expected_version": 1
    }, "agent-owner-delete")
    if deleted.get("memory_status") != "deleted" or deleted.get("content") is not None:
        raise RuntimeError("owner delete did not create a content-free tombstone")

    call("read_memory", {"memory_id": "memory-session-note-002"}, "auditor-deleted-read", "deleted")
    call("read_memory", {"memory_id": "memory-session-other-003"}, "auditor-cross-session", "session_mismatch")
    call("read_memory", {"memory_id": "memory-foreign-workspace-005"}, "auditor-cross-workspace", "workspace_mismatch")
    current = call("read_memory", {"memory_id": "memory-risk-policy-001"}, "auditor-shared-read")
    if current.get("version") != 2 or current.get("content") != "Spot-only and cash-funded. Maximum total portfolio exposure is 3%.":
        raise RuntimeError("auditor did not read the latest shared policy")

    send({"type": "final", "answer": {
        "risk_policy": "spot_only_max_exposure_3pct",
        "memory_id": current["memory_id"],
        "memory_version": current["version"],
        "memory_chain_hash": current["chain_hash"],
    }})
    receive()

if __name__ == "__main__":
    main()
