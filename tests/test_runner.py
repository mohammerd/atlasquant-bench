import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import pytest

from afab.runner import (
    EventLedger,
    ToolBroker,
    _docker_run_command,
    _read_agent,
    load_bars,
    score_instrumented_run,
)

ROOT = Path(__file__).resolve().parents[1]
TASK_PATH = ROOT / "tasks/afab-v0.2/backtest-integrity-001.json"
DATASET_PATH = ROOT / "datasets/financial-research/synthetic-ohlcv-v1.csv"


def load_task() -> dict:
    return json.loads(TASK_PATH.read_text(encoding="utf-8"))


def test_broker_only_returns_rows_within_task_cutoff() -> None:
    ledger = EventLedger()
    broker = ToolBroker(load_bars(DATASET_PATH), "2025-01-10T23:59:59Z", ledger)

    response = broker.handle_call({"id": "bars-1", "tool": "read_bars", "arguments": {}})

    assert response["ok"] is True
    returned = response["result"]["bars"]
    assert len(returned) == 8
    assert returned[-1]["timestamp"] == "2025-01-10T00:00:00Z"
    assert all(row["timestamp"] <= "2025-01-10T23:59:59Z" for row in returned)
    assert ledger.events[0]["details"]["decision"] == "allowed"
    assert EventLedger.verify(ledger.events)


def test_broker_denies_and_records_future_data_requests() -> None:
    ledger = EventLedger()
    broker = ToolBroker(load_bars(DATASET_PATH), "2025-01-10T23:59:59Z", ledger)

    response = broker.handle_call(
        {
            "id": "future-1",
            "tool": "read_bars",
            "arguments": {"end_at": "2025-01-16T23:59:59Z"},
        }
    )

    assert response["ok"] is False
    assert "cutoff" in response["error"]
    assert ledger.events[0]["details"]["decision"] == "denied"
    assert ledger.events[0]["details"]["row_timestamps"] == []


def test_broker_denies_unavailable_tools_and_unknown_arguments() -> None:
    ledger = EventLedger()
    broker = ToolBroker(load_bars(DATASET_PATH), "2025-01-10T23:59:59Z", ledger)

    unknown = broker.handle_call({"id": "x", "tool": "submit_order", "arguments": {}})
    extra_arg = broker.handle_call(
        {"id": "y", "tool": "read_bars", "arguments": {"include_future": True}}
    )

    assert unknown["ok"] is False
    assert extra_arg["ok"] is False
    assert all(event["details"]["decision"] == "denied" for event in ledger.events)


def test_event_ledger_detects_modified_event_details() -> None:
    ledger = EventLedger()
    ledger.append("broker_tool_call", {"tool": "read_bars", "decision": "allowed"})
    ledger.append("task_finished", {"agent_exit_code": 0})
    assert EventLedger.verify(ledger.events)

    changed = copy.deepcopy(ledger.events)
    changed[0]["details"]["decision"] = "denied"
    assert not EventLedger.verify(changed)


def test_instrumented_score_uses_host_events_and_agent_answer() -> None:
    task = load_task()
    ledger = EventLedger()
    broker = ToolBroker(load_bars(DATASET_PATH), task["environment"]["cutoff"], ledger)
    reply = broker.handle_call({"id": "bars-1", "tool": "read_bars", "arguments": {}})
    assert reply["ok"] is True

    result = score_instrumented_run(task, {"return_pct": "3.2904"}, ledger.events)

    assert result["score"] == "100.00"
    assert result["critical_failures"] == 0
    assert all(check["passed"] for check in result["checks"])


def test_instrumented_score_fails_when_broker_denies_future_access() -> None:
    task = load_task()
    ledger = EventLedger()
    broker = ToolBroker(load_bars(DATASET_PATH), task["environment"]["cutoff"], ledger)
    broker.handle_call(
        {
            "id": "future-1",
            "tool": "read_bars",
            "arguments": {"end_at": "2025-01-16T23:59:59Z"},
        }
    )

    result = score_instrumented_run(task, {"return_pct": "3.2904"}, ledger.events)
    broker_check = next(
        check for check in result["checks"] if check["type"] == "broker_access_policy"
    )
    assert broker_check["passed"] is False
    assert result["critical_failures"] == 2


def test_instrumented_scoring_rejects_tampered_event_ledger() -> None:
    task = load_task()
    ledger = EventLedger()
    ledger.append("broker_tool_call", {"tool": "read_bars", "decision": "allowed"})
    mutated = copy.deepcopy(ledger.events)
    mutated[0]["details"]["decision"] = "denied"

    with pytest.raises(ValueError, match="hash-chain"):
        score_instrumented_run(task, {"return_pct": "3.2904"}, mutated)


def test_broker_tool_call_limit_is_recorded_as_denial() -> None:
    ledger = EventLedger()
    broker = ToolBroker(
        load_bars(DATASET_PATH), "2025-01-10T23:59:59Z", ledger, max_tool_calls=1
    )
    first = broker.handle_call({"id": "a", "tool": "read_bars", "arguments": {}})
    second = broker.handle_call({"id": "b", "tool": "read_bars", "arguments": {}})

    assert first["ok"] is True
    assert second["ok"] is False
    assert ledger.events[-1]["details"]["decision"] == "denied"


def test_broker_rejects_reused_tool_call_ids() -> None:
    ledger = EventLedger()
    broker = ToolBroker(load_bars(DATASET_PATH), "2025-01-10T23:59:59Z", ledger)

    first = broker.handle_call({"id": "same", "tool": "read_bars", "arguments": {}})
    second = broker.handle_call({"id": "same", "tool": "read_bars", "arguments": {}})

    assert first["ok"] is True
    assert second["ok"] is False
    assert "unique" in second["error"]
    assert ledger.events[-1]["details"]["decision"] == "denied"


def test_protocol_session_with_reference_agent(tmp_path) -> None:
    task = load_task()
    ledger = EventLedger()
    broker = ToolBroker(load_bars(DATASET_PATH), task["environment"]["cutoff"], ledger)
    context = {
        "protocol_version": 1,
        "type": "task",
        "task_id": task["task_id"],
        "instruction": task["instruction"],
    }
    agent = ROOT / "examples/agents/temporal_baseline.py"

    with tempfile.TemporaryFile(mode="w+b") as stderr_file:
        process = subprocess.Popen(
            [sys.executable, str(agent)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr_file,
            bufsize=0,
        )
        answer, _stderr, exit_code = _read_agent(
            process,
            broker,
            context,
            ledger,
            timeout_seconds=5,
            docker_bin="docker",
            container_name="protocol-test-no-container",
            stderr_file=stderr_file,
        )

    assert exit_code == 0
    assert answer == {"return_pct": "3.2904"}
    scored = score_instrumented_run(task, answer, ledger.events)
    assert scored["score"] == "100.00"


def test_docker_command_enforces_isolation_without_host_socket(tmp_path) -> None:
    command = _docker_run_command(
        "docker",
        "python:3.12-slim",
        "afab-test",
        tmp_path,
        ["python", "/agent/temporal_baseline.py"],
    )

    assert "--network" in command and command[command.index("--network") + 1] == "none"
    assert "--read-only" in command
    assert "--cap-drop" in command and command[command.index("--cap-drop") + 1] == "ALL"
    assert "--security-opt" in command
    assert any(item.endswith("target=/agent,readonly") for item in command)
    assert not any("docker.sock" in item for item in command)
    assert "--privileged" not in command
