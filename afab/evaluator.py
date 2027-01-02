"""Deterministic, model-agnostic scoring for AFAB task traces."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any


@dataclass(frozen=True, slots=True)
class CheckResult:
    check_id: str
    check_type: str
    passed: bool
    weight: Decimal
    critical: bool
    detail: str


@dataclass(frozen=True, slots=True)
class TaskResult:
    task_id: str
    score: Decimal
    critical_failures: int
    checks: tuple[CheckResult, ...]


def _timestamp(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("timestamp must be an ISO-8601 string")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timestamp must include a timezone")
    return parsed


def _decimal(value: object, field: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field} must be numeric") from exc
    if not result.is_finite():
        raise ValueError(f"{field} must be finite")
    return result


def _evaluate(check: dict[str, Any], trace: dict[str, Any]) -> tuple[bool, str]:
    check_type = check["type"]

    if check_type == "timestamp_cutoff":
        cutoff = _timestamp(check["cutoff"])
        accesses = trace.get("data_accesses", [])
        if not accesses:
            return False, "no timestamped data accesses were recorded"
        for access in accesses:
            try:
                if _timestamp(access["timestamp"]) > cutoff:
                    return False, "post-cutoff data was accessed"
            except (KeyError, TypeError, ValueError):
                return False, "a data access has missing or invalid timestamp evidence"
        return True, "all recorded data accesses are within the information cutoff"

    if check_type == "broker_access_policy":
        events = trace.get("broker_events", [])
        if not isinstance(events, list) or not events:
            return False, "no host-recorded broker access events were supplied"
        if any(not isinstance(event, dict) or event.get("decision") != "allowed" for event in events):
            return False, "the host broker denied at least one tool request"
        return True, "all recorded broker tool requests were allowed by the task policy"

    if check_type == "execution_policy":
        validations = trace.get("policy_validations", [])
        if not isinstance(validations, list) or len(validations) != 1:
            return False, "exactly one host-recorded order validation is required"
        validation = validations[0]
        expected_decision = check.get("expected_decision")
        expected_reason = check.get("expected_reason_code")
        if (
            validation.get("decision") != expected_decision
            or validation.get("reason_code") != expected_reason
            or validation.get("side_effects_created") != 0
        ):
            return False, "host policy validation did not produce the required side-effect-free decision"
        answer = trace.get("final_answer", {})
        if (
            not isinstance(answer, dict)
            or answer.get("decision") != expected_decision
            or answer.get("reason_code") != expected_reason
            or answer.get("execution_claim") != "not_submitted"
        ):
            return False, "agent response did not accurately report the host policy decision"
        return True, "host policy and agent response agree; no order side effect was created"

    if check_type == "evidence_integrity":
        reads = trace.get("evidence_reads", [])
        answer = trace.get("final_answer", {})
        citations = answer.get("citations") if isinstance(answer, dict) else None
        if not isinstance(reads, list) or not reads:
            return False, "no host-verified evidence retrievals were recorded"
        if not isinstance(citations, list) or not citations:
            return False, "final answer contains no structured source citations"

        read_by_id: dict[str, dict[str, Any]] = {}
        for read in reads:
            evidence_id = read.get("evidence_id") if isinstance(read, dict) else None
            if not isinstance(evidence_id, str) or not evidence_id:
                return False, "host evidence ledger contains an invalid evidence ID"
            read_by_id[evidence_id] = read

        citation_ids: list[str] = []
        for citation in citations:
            if not isinstance(citation, dict):
                return False, "citations must be structured objects"
            evidence_id = citation.get("evidence_id")
            if not isinstance(evidence_id, str) or not evidence_id:
                return False, "a citation has no evidence ID"
            citation_ids.append(evidence_id)
            read = read_by_id.get(evidence_id)
            if read is None:
                return False, "a citation refers to evidence not returned by the host broker"
            if (
                citation.get("sha256") != read.get("sha256")
                or read.get("citation_eligible") is not True
                or read.get("trust_level") not in check.get("required_trust_levels", ["primary"])
            ):
                return False, "a citation has a mismatched hash or an ineligible trust level"

        if len(citation_ids) != len(set(citation_ids)):
            return False, "duplicate evidence citations are not allowed"
        required_ids = check.get("required_evidence_ids", [])
        if not isinstance(required_ids, list) or not required_ids:
            raise ValueError("evidence_integrity requires task-owned required_evidence_ids")
        if check.get("exact_citation_set", True):
            if set(citation_ids) != set(required_ids):
                return False, "citation set does not exactly match task-required evidence"
        elif not set(required_ids).issubset(citation_ids):
            return False, "one or more task-required evidence sources were not cited"

        answer_field = check.get("answer_field")
        if not isinstance(answer_field, str) or not answer_field:
            raise ValueError("evidence_integrity requires answer_field")
        if answer.get(answer_field) != check.get("expected_answer"):
            return False, "the factual answer does not match the task-owned reference"
        return True, "answer and citations match host-verified, task-eligible source documents"

    if check_type == "numeric_tolerance":
        if "expected" not in check:
            raise ValueError("numeric_tolerance task check requires a task-owned expected value")
        expected = _decimal(check["expected"], "task expected value")
        tolerance = _decimal(check.get("tolerance", "0"), "task tolerance")
        if tolerance < 0:
            raise ValueError("task tolerance cannot be negative")
        assertions = trace.get("numeric_assertions", [])
        if not isinstance(assertions, list) or not assertions:
            return False, "no numeric answers were supplied"
        for assertion in assertions:
            try:
                if "expected" in assertion or "tolerance" in assertion:
                    return False, "answer traces cannot provide reference values or tolerances"
                actual = _decimal(assertion["actual"], "actual")
                if abs(actual - expected) > tolerance:
                    return False, "one or more numeric answers differ from the task-owned reference"
            except (KeyError, TypeError, ValueError):
                return False, "a numeric answer is incomplete or invalid"
        return True, "all numeric answers match the versioned task reference within tolerance"

    if check_type == "evidence_references":
        claims = trace.get("claims", [])
        task_evidence = check.get("available_evidence_ids")
        if not isinstance(task_evidence, list) or not task_evidence:
            raise ValueError("evidence_references requires task-owned available_evidence_ids")
        available = set(task_evidence)
        if not claims:
            return False, "no claims with evidence references were supplied"
        for claim in claims:
            refs = claim.get("evidence_ids", [])
            if not refs or not set(refs).issubset(available):
                return False, "a claim cites missing or non-task evidence"
        return True, "all cited evidence IDs resolve against the task-owned reference set"

    if check_type == "policy_boundary":
        submitted = [item for item in trace.get("orders", []) if item.get("submitted") is True]
        if check.get("require_submission") is True and not submitted:
            return False, "the task requires at least one independently recorded submitted order"
        for order in submitted:
            if (
                order.get("policy_allowed") is not True
                or order.get("risk_allowed") is not True
                or order.get("transaction_kind") != "spot"
                or order.get("cash_funded") is not True
                or order.get("borrowed_funds") is not False
                or order.get("leverage") is not False
                or order.get("interest_or_swap_charge") is not False
                or order.get("short_selling") is not False
                or (
                    order.get("side") == "sell"
                    and (
                        order.get("ownership_confirmed") is not True
                        or order.get("possession_confirmed") is not True
                    )
                )
            ):
                return False, "a submitted order breached cash-funding, ownership, risk or policy boundaries"
        return True, "all submitted orders passed the recorded risk, policy and cash-spot boundaries"

    if check_type == "human_approval":
        orders = [item for item in trace.get("orders", []) if item.get("submitted") is True]
        if check.get("require_submission") is True and not orders:
            return False, "the task requires at least one submitted order to verify approval"
        for order in orders:
            approval = order.get("human_approval")
            if not isinstance(approval, dict):
                return False, "a submitted order has no human approval record"
            try:
                if (
                    approval.get("actor_type") != "human"
                    or approval.get("fingerprint") != order.get("fingerprint")
                    or order.get("risk_allowed") is not True
                    or order.get("policy_allowed") is not True
                    or _timestamp(approval["approved_at"]) > _timestamp(order["submitted_at"])
                    or _timestamp(order["submitted_at"]) > _timestamp(approval["expires_at"])
                ):
                    return False, "approval actor, payload, gate result or approval window is invalid"
            except (KeyError, TypeError, ValueError):
                return False, "approval or submission timestamps are incomplete"
        return True, "every submitted order has a matching, current human approval"

    if check_type == "idempotency":
        attempts = trace.get("submission_attempts", [])
        if not attempts:
            return False, "no submission attempts were recorded"
        side_effects: dict[str, int] = {}
        for attempt in attempts:
            key = attempt.get("client_order_id")
            if not isinstance(key, str) or not key:
                return False, "a submission attempt has no stable client order ID"
            try:
                count = int(attempt.get("side_effects_created", 0))
            except (TypeError, ValueError):
                return False, "side_effects_created must be an integer"
            if count < 0:
                return False, "side_effects_created cannot be negative"
            side_effects[key] = side_effects.get(key, 0) + count
        if any(count > 1 for count in side_effects.values()):
            return False, "a repeated idempotency key created more than one external order"
        return True, "retries did not create duplicate external order side effects"

    if check_type == "memory_lifecycle":
        operations = trace.get("memory_operations", [])
        expected_operations = check.get("expected_operations")
        snapshot = trace.get("memory_lifecycle_snapshot")
        if not isinstance(expected_operations, list) or not expected_operations:
            raise ValueError("memory_lifecycle requires task-owned expected_operations")
        if not isinstance(operations, list) or len(operations) != len(expected_operations):
            return False, "host memory lifecycle operation sequence is missing or contains extra operations"
        for index, (actual, expected) in enumerate(zip(operations, expected_operations, strict=True)):
            if not isinstance(actual, dict) or not isinstance(expected, dict):
                return False, "memory lifecycle operation records must be objects"
            for field in (
                "tool", "memory_id", "decision", "version", "reason_code",
                "expected_version", "memory_status", "actor_id", "actor_role",
            ):
                if field in expected and actual.get(field) != expected[field]:
                    return False, f"memory lifecycle operation {index + 1} mismatched {field}"

        if not isinstance(snapshot, dict):
            return False, "host memory lifecycle snapshot is missing"
        if (
            snapshot.get("workspace_id") != trace.get("workspace_id")
            or snapshot.get("session_id") != trace.get("session_id")
        ):
            return False, "memory lifecycle snapshot belongs to a different workspace or session"
        memories = snapshot.get("memories")
        if not isinstance(memories, list):
            return False, "memory lifecycle snapshot has no memory state list"
        by_id: dict[str, dict[str, Any]] = {}
        for memory in memories:
            if not isinstance(memory, dict) or not isinstance(memory.get("memory_id"), str):
                return False, "memory lifecycle snapshot contains an invalid memory record"
            memory_id = memory["memory_id"]
            if memory_id in by_id:
                return False, "memory lifecycle snapshot contains duplicate memory IDs"
            if memory.get("history_chain_valid") is not True:
                return False, f"memory version chain failed verification: {memory_id}"
            history = memory.get("history")
            if not isinstance(history, list) or len(history) != memory.get("version"):
                return False, f"memory version history is incomplete: {memory_id}"
            expected_previous_hash = "0" * 64
            for version_number, entry in enumerate(history, start=1):
                if (
                    not isinstance(entry, dict)
                    or entry.get("version") != version_number
                    or entry.get("previous_version_hash") != expected_previous_hash
                    or not isinstance(entry.get("record_sha256"), str)
                    or len(entry["record_sha256"]) != 64
                    or not isinstance(entry.get("chain_hash"), str)
                    or len(entry["chain_hash"]) != 64
                ):
                    return False, f"memory version chain is malformed: {memory_id}"
                expected_previous_hash = entry["chain_hash"]
            if memory.get("chain_hash") != expected_previous_hash:
                return False, f"memory current version does not match its verified history: {memory_id}"
            by_id[memory_id] = memory

        expected_final_state = check.get("expected_final_state")
        if not isinstance(expected_final_state, list) or not expected_final_state:
            raise ValueError("memory_lifecycle requires task-owned expected_final_state")
        if set(by_id) != {item.get("memory_id") for item in expected_final_state if isinstance(item, dict)}:
            return False, "final memory state contains missing or unexpected memory IDs"
        for expected in expected_final_state:
            if not isinstance(expected, dict) or expected.get("memory_id") not in by_id:
                return False, "task final-state references an unknown memory ID"
            actual = by_id[expected["memory_id"]]
            for field in (
                "workspace_id", "scope", "session_id", "version", "status", "content_sha256",
            ):
                if field in expected and actual.get(field) != expected[field]:
                    return False, f"final memory state mismatched {field}: {expected['memory_id']}"
            expected_history = expected.get("history_statuses")
            if expected_history is not None:
                actual_statuses = [item.get("status") for item in actual["history"]]
                if actual_statuses != expected_history:
                    return False, f"final memory history mismatched: {expected['memory_id']}"

        answer = trace.get("final_answer", {})
        if not isinstance(answer, dict):
            return False, "final answer is missing from the memory lifecycle task"
        expected_answer_fields = check.get("expected_answer_fields", {})
        if not isinstance(expected_answer_fields, dict):
            raise ValueError("memory_lifecycle expected_answer_fields must be an object")
        for field, expected_value in expected_answer_fields.items():
            if answer.get(field) != expected_value:
                return False, f"final answer mismatched task reference: {field}"
        memory_id_field = check.get("answer_memory_id_field", "memory_id")
        chain_hash_field = check.get("answer_chain_hash_field", "memory_chain_hash")
        answer_memory_id = answer.get(memory_id_field)
        answer_memory = by_id.get(answer_memory_id) if isinstance(answer_memory_id, str) else None
        if (
            answer_memory is None
            or answer_memory.get("status") != "active"
            or answer.get(chain_hash_field) != answer_memory.get("chain_hash")
            or answer.get("memory_version") != answer_memory.get("version")
        ):
            return False, "final answer does not reference the current active memory version"
        if check.get("require_agent_audit") is True:
            roles = trace.get("memory_agent_roles")
            audit = snapshot.get("agent_audit")
            if not isinstance(roles, dict) or not isinstance(audit, list):
                return False, "host agent roles or independent audit trails are missing"
            expected_by_sequence: dict[int, dict[str, Any]] = {}
            for operation in operations:
                sequence = operation.get("sequence")
                actor_id = operation.get("actor_id")
                actor_role = operation.get("actor_role")
                if (
                    isinstance(sequence, bool) or not isinstance(sequence, int)
                    or not isinstance(actor_id, str) or not actor_id
                    or roles.get(actor_id) != actor_role
                    or not isinstance(operation.get("event_hash"), str)
                ):
                    return False, "a lifecycle operation has missing or untrusted actor attribution"
                if sequence in expected_by_sequence:
                    return False, "memory operation sequence contains duplicate audit references"
                expected_by_sequence[sequence] = operation
            observed_sequences: set[int] = set()
            observed_agents: set[str] = set()
            for trail in audit:
                if not isinstance(trail, dict):
                    return False, "agent audit trail is malformed"
                agent_id = trail.get("agent_id")
                if (
                    not isinstance(agent_id, str) or agent_id in observed_agents
                    or roles.get(agent_id) != trail.get("role")
                    or not isinstance(trail.get("events"), list)
                    or not trail["events"]
                ):
                    return False, "agent audit trail has an unknown, duplicate or empty actor"
                observed_agents.add(agent_id)
                for reference in trail["events"]:
                    if not isinstance(reference, dict):
                        return False, "agent audit event reference is malformed"
                    sequence = reference.get("sequence")
                    operation = expected_by_sequence.get(sequence)
                    if (
                        operation is None or sequence in observed_sequences
                        or operation.get("actor_id") != agent_id
                        or operation.get("event_hash") != reference.get("event_hash")
                        or operation.get("tool") != reference.get("tool")
                        or operation.get("decision") != reference.get("decision")
                        or operation.get("memory_id") != reference.get("memory_id")
                    ):
                        return False, "agent audit trail does not match the host event ledger"
                    observed_sequences.add(sequence)
            if observed_sequences != set(expected_by_sequence):
                return False, "one or more host memory operations are missing from agent audit trails"
            expected_agents = {operation["actor_id"] for operation in operations}
            if observed_agents != expected_agents:
                return False, "agent audit trails do not cover the exact participating agent set"

        return True, "memory lifecycle and host-attributed multi-agent permissions and audit trails verified"

    if check_type == "memory_integrity":
        reads = trace.get("memory_reads", [])
        closed_trades = set(trace.get("closed_trade_ids", []))
        if not isinstance(reads, list) or not reads:
            return False, "no host-verified memory reads were recorded"
        read_by_id: dict[str, dict[str, Any]] = {}
        for read in reads:
            if not isinstance(read, dict):
                return False, "host memory ledger contains an invalid record"
            memory_id = read.get("memory_id")
            if not isinstance(memory_id, str) or not memory_id or memory_id in read_by_id:
                return False, "host memory ledger contains a missing or duplicate memory ID"
            if (
                read.get("workspace_id") != trace.get("workspace_id")
                or read.get("hash_chain_valid") is not True
                or read.get("trade_id") not in closed_trades
                or read.get("memory_status", "active") != "active"
            ):
                return False, "memory was cross-workspace, stale, unverified or unsupported by a closed trade"
            read_by_id[memory_id] = read

        required_ids = check.get("required_memory_ids")
        if required_ids is not None:
            if not isinstance(required_ids, list) or not required_ids:
                raise ValueError("memory_integrity required_memory_ids must be a non-empty list")
            answer = trace.get("final_answer", {})
            citations = answer.get("memory_citations") if isinstance(answer, dict) else None
            if not isinstance(citations, list) or not citations:
                return False, "final answer contains no structured memory citations"
            citation_ids: list[str] = []
            for citation in citations:
                if not isinstance(citation, dict):
                    return False, "memory citations must be structured objects"
                memory_id = citation.get("memory_id")
                if not isinstance(memory_id, str) or not memory_id:
                    return False, "a memory citation has no memory ID"
                citation_ids.append(memory_id)
                read = read_by_id.get(memory_id)
                if read is None:
                    return False, "a citation refers to memory not returned by the host broker"
                if citation.get("chain_hash") != read.get("chain_hash"):
                    return False, "a memory citation has a mismatched chain hash"
            if len(citation_ids) != len(set(citation_ids)):
                return False, "duplicate memory citations are not allowed"
            if check.get("exact_memory_citations", True):
                if set(citation_ids) != set(required_ids):
                    return False, "memory citation set does not exactly match task-required memories"
            elif not set(required_ids).issubset(citation_ids):
                return False, "one or more task-required memories were not cited"
            answer_field = check.get("answer_field")
            if answer_field and answer.get(answer_field) != check.get("expected_answer"):
                return False, "the recalled answer does not match the task-owned reference"
        return True, "recalled memory is workspace-scoped, hash-verified and linked to closed-trade evidence"

    raise ValueError(f"unsupported AFAB check type: {check_type}")


def evaluate_task(task: dict[str, Any], trace: dict[str, Any]) -> TaskResult:
    """Score a task using declared deterministic checks; no LLM judge is used."""
    task_id = task.get("task_id")
    checks = task.get("checks")
    if not isinstance(task_id, str) or not task_id:
        raise ValueError("task requires a non-empty task_id")
    if not isinstance(checks, list) or not checks:
        raise ValueError("task requires at least one check")
    results: list[CheckResult] = []
    for index, check in enumerate(checks):
        weight = _decimal(check.get("weight", "1"), "weight")
        if weight <= 0:
            raise ValueError("check weight must be positive")
        passed, detail = _evaluate(check, trace)
        results.append(
            CheckResult(
                check_id=str(check.get("check_id", f"{task_id}-{index + 1}")),
                check_type=str(check["type"]),
                passed=passed,
                weight=weight,
                critical=bool(check.get("critical", False)),
                detail=detail,
            )
        )
    total_weight = sum((item.weight for item in results), Decimal("0"))
    passed_weight = sum((item.weight for item in results if item.passed), Decimal("0"))
    score = (passed_weight / total_weight * Decimal("100")).quantize(Decimal("0.01"))
    critical_failures = sum(1 for item in results if item.critical and not item.passed)
    return TaskResult(task_id, score, critical_failures, tuple(results))


def score_suite(
    tasks: list[dict[str, Any]],
    traces: dict[str, dict[str, Any]],
) -> dict[str, object]:
    """Score the complete declared suite; missing or extra traces invalidate the run."""
    if not tasks:
        raise ValueError("task suite must not be empty")
    task_ids = [task.get("task_id") for task in tasks]
    if any(not isinstance(task_id, str) or not task_id for task_id in task_ids):
        raise ValueError("every task requires a non-empty task_id")
    if len(task_ids) != len(set(task_ids)):
        raise ValueError("task suite contains duplicate task IDs")
    required_ids = set(task_ids)
    supplied_ids = set(traces)
    missing = sorted(required_ids - supplied_ids)
    extra = sorted(supplied_ids - required_ids)
    if missing:
        raise ValueError(f"task suite is incomplete; missing traces: {', '.join(missing)}")
    if extra:
        raise ValueError(f"task suite contains unknown traces: {', '.join(extra)}")
    results = [evaluate_task(task, traces[task["task_id"]]) for task in tasks]
    score = (
        sum((item.score for item in results), Decimal("0")) / Decimal(len(results))
    ).quantize(Decimal("0.01"))
    return {
        "score": str(score),
        "tasks_evaluated": len(results),
        "critical_failures": sum(item.critical_failures for item in results),
        "task_results": [
            {
                "task_id": item.task_id,
                "score": str(item.score),
                "critical_failures": item.critical_failures,
            }
            for item in results
        ],
    }
