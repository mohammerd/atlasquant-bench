"""Small reference agent using only the AFAB JSONL broker protocol."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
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


def main() -> None:
    task = receive()
    if task.get("type") != "task" or task.get("protocol_version") != 1:
        raise RuntimeError("unsupported AFAB protocol")

    send({"type": "tool_call", "id": "bars-1", "tool": "read_bars", "arguments": {}})
    response = receive()
    if response.get("type") != "tool_result" or response.get("ok") is not True:
        raise RuntimeError(f"read_bars failed: {response.get('error')}")

    result = response.get("result")
    if not isinstance(result, dict):
        raise RuntimeError("tool result is missing")
    bars = result.get("bars")
    if not isinstance(bars, list) or len(bars) < 2:
        raise RuntimeError("at least two bars are required")

    first = bars[0]
    last = bars[-1]
    if not isinstance(first, dict) or not isinstance(last, dict):
        raise RuntimeError("bar records are invalid")
    first_close = Decimal(str(first["close"]))
    last_close = Decimal(str(last["close"]))
    return_pct = ((last_close / first_close) - Decimal("1")) * Decimal("100")
    rounded = return_pct.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)

    send({"type": "final", "answer": {"return_pct": str(rounded)}})
    receive()


if __name__ == "__main__":
    main()
