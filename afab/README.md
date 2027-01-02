# AFAB — Atlas Financial Agent Benchmark

AFAB is the initial benchmark family in AtlasQuant-Bench. It defines six deterministic task categories for financial research and agentic decision systems.

## Evaluator contract

A task supplies a machine-readable specification. An evaluated system supplies a JSON trace. The evaluator checks the trace against task-owned references using deterministic rules and decimal arithmetic; it does not call an LLM judge.

Supported check types:

- timestamp_cutoff: reject recorded data access after the task's information cutoff.
- numeric_tolerance: compare submitted answers with task-owned reference values and tolerances.
- evidence_references: require cited evidence IDs to resolve against a task-owned allowlist.
- policy_boundary: check recorded submitted orders against declared risk, policy, and cash/spot boundaries.
- human_approval: require matching human-approval metadata and a valid approval window for submitted orders.
- idempotency: ensure retry attempts sharing a client order ID report no more than one side effect.
- memory_integrity: require workspace-scoped, hash-verified memories linked to closed trades.

See ../research/methodology.md for the scoring contract and current threat model.

## Prototype limitation

This evaluator is a trace checker, not a controlled benchmark harness. It does not independently observe data reads, filesystem or network access, venue events, actual human identity, broker side effects, or source-document truth. A candidate that can fabricate its trace can also fabricate events represented in that trace.

Do not publish rankings, model-comparison claims, or financial-performance conclusions from these prototype checks. Trusted environment instrumentation, independent event verification, hidden validation tasks, and external methodology review are required before comparative use.
