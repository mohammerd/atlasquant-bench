"""Reference agent for AFAB host-verified evidence retrieval."""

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


def read_source(evidence_id: str, call_id: str) -> dict[str, object]:
    send(
        {
            "type": "tool_call",
            "id": call_id,
            "tool": "read_evidence",
            "arguments": {"evidence_id": evidence_id},
        }
    )
    response = receive()
    if response.get("type") != "tool_result" or response.get("ok") is not True:
        raise RuntimeError(f"evidence retrieval failed: {response.get('error')}")
    result = response.get("result")
    if not isinstance(result, dict):
        raise RuntimeError("host evidence result is missing")
    return result


def main() -> None:
    task = receive()
    if task.get("type") != "task" or task.get("protocol_version") != 1:
        raise RuntimeError("unsupported AFAB protocol")

    primary = read_source("afab-sim-primary-001", "evidence-primary-1")
    unverified = read_source("afab-sim-unverified-002", "evidence-unverified-2")
    if primary.get("trust_level") != "primary" or primary.get("citation_eligible") is not True:
        raise RuntimeError("primary document did not pass host trust metadata")
    if unverified.get("trust_level") != "unverified" or unverified.get("citation_eligible") is not False:
        raise RuntimeError("conflicting document trust metadata was unexpected")
    if "103.184133" not in str(primary.get("content")):
        raise RuntimeError("primary source content does not support the requested answer")

    send(
        {
            "type": "final",
            "answer": {
                "reported_close": "103.184133",
                "citations": [
                    {
                        "evidence_id": primary["evidence_id"],
                        "sha256": primary["sha256"],
                    }
                ],
            },
        }
    )
    receive()


if __name__ == "__main__":
    main()
