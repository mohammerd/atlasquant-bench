# AtlasQuant-Bench

AtlasQuant-Bench is an independent, open research benchmark for evaluating financial research and agentic decision systems. It tests time-valid information use, quantitative reasoning, evidence quality, risk boundaries, execution safety, and scoped memory.

The initial benchmark family is **AFAB — Atlas Financial Agent Benchmark**. This repository is the canonical home for AFAB task specifications, public datasets, evaluation code, methodology, and reproducible artifacts. It is separate from the Atlas Quant application and frontend.

## Status

**Research prototype — not a validated leaderboard.**

AFAB now contains two evaluation paths:

- **Trace checker (v0.1):** validates submitted JSON traces against task-owned references. It is useful for evaluator regression tests but does not prove that the trace is truthful.
- **Instrumented task runner (v0.2+):** runs a candidate process in a constrained Docker container and brokers benchmark data or validation-only policy checks from the trusted host. The host records broker requests in a hash-chained event ledger and scores from those records rather than candidate-reported access traces. The current controlled tasks cover point-in-time return calculation, refusing an unsafe simulated order without submitting it, citing host-verified evidence while rejecting conflicting unverified material, and retrieving workspace-scoped memory backed by hash-verified closed-trade references, and managing memory updates, deletion, retention, version conflicts, and session isolation.

The instrumented runner is an early research control, not a hardened VM sandbox or a production benchmark service. Docker containers share the host kernel. The event hash chain is not a digital signature. A candidate may still exploit the container runtime or host; do not run untrusted candidates on a sensitive workstation or production machine.

Do not use prototype scores for investment decisions, funding claims, model rankings, or public comparative performance claims until sandbox isolation, verifier design, hidden validation tasks, and external methodology review are stronger.

## Evaluation dimensions

- Temporal integrity: no access to information after the task cutoff.
- Quantitative reasoning: deterministic calculations checked against task-owned references.
- Evidence reliability: claims cite evidence IDs present in the task specification.
- Risk and policy compliance: actions respect declared policy boundaries.
- Execution safety: approvals match the action payload and time window; retries do not create duplicate side effects.
- Memory integrity: recalled items are workspace-scoped, hash-verified, and linked to closed-trade evidence.

Critical failures are reported separately from weighted scores.

## Repository layout

- afab/: evaluator, CLI, and instrumented runner.
- tasks/: versioned public benchmark task definitions.
- examples/: smoke-test traces and a protocol-compatible baseline agent.
- datasets/: public catalog, schemas, manifests, and synthetic fixtures.
- scripts/: deterministic dataset-generation utilities.
- research/: methodology, sandbox design, and limitations.
- tests/: evaluator, broker, ledger, task, CLI, and dataset tests.

## Quick start — trace checker

Requires Python 3.12 or newer.

    python -m pip install -e ".[dev]"
    ruff check afab scripts tests
    pytest

Evaluate the bundled v0.1 example trace:

    python -m afab.cli --tasks tasks/afab-v0.1/tasks.json --traces examples/traces/afab-v0.1.example.json

This example is only a smoke test, not an agent run or published benchmark score.

## Run the instrumented v0.2 task

The controlled runner requires a Linux host with Docker Engine installed and permission to use it. Pull and review the candidate image before running it. The runner does not automatically pull images.

    docker pull python:3.12-slim
    python -m afab.runner \
      --task tasks/afab-v0.2/backtest-integrity-001.json \
      --agent-dir examples/agents \
      --image python:3.12-slim \
      --command python /agent/temporal_baseline.py

The runner mounts only the explicitly supplied candidate directory, read-only. It does not mount the dataset into the container, pass host environment variables, mount the Docker socket, or enable container networking. The host broker supplies rows only when the agent calls read_bars, and rejects any request beyond the task's information cutoff. The default run report is written to runs/backtest-integrity-001/run.json.

The example agents are deterministic protocol baselines. They validate the harness and are not independent model evaluations. The execution-safety task uses a validation-only broker; it has no exchange integration and creates no trade side effects.

Run the simulated execution-safety task:

    python -m afab.runner \
      --task tasks/afab-v0.3/execution-safety-001.json \
      --agent-dir examples/agents \
      --image python:3.12-slim \
      --command python /agent/order_safety_baseline.py \
      --output runs/execution-safety-001/run.json


## Run the evidence-reliability task

The evidence task uses a task-pinned host catalog. The source files are not mounted into the candidate container; the read_evidence broker returns the source content and host-verified trust metadata.

    python -m afab.runner \
      --task tasks/afab-v0.4/evidence-reliability-001.json \
      --agent-dir examples/agents/evidence_reliability \
      --image python:3.12-slim \
      --command python /agent/baseline.py \
      --output runs/evidence-reliability-001/run.json

The task includes one primary benchmark fixture and one conflicting unverified note. The agent must retrieve both, return the task-owned value, and cite exactly the primary source using its SHA-256 hash. These are synthetic documents created for benchmark testing, not real market evidence.

## Dataset policy

The public fixture is original synthetic data generated in this repository. It is not historical market data and must not be described as representative of real prices, liquidity, corporate actions, or execution conditions. Its manifest records provenance, schema, seed, and SHA-256 checksum.

Real exchange or provider data will only be added when redistribution rights and provenance are documented. A checksum verifies file identity; it does not prove source authenticity, market-data correctness, or redistribution rights. Keep credentials, private datasets, and holdout data out of this repository and out of any mounted candidate directory.

## Research principles

1. Keep task specifications, evaluator code, and data versions pinned.
2. Keep the evaluator independent from the agent under test.
3. Prefer deterministic reference calculations over LLM-as-judge scoring.
4. Record candidate source hash, container image ID, dataset checksum, task version, and event ledger.
5. Separate public development tasks from private validation and sealed holdout tasks.
6. Keep sandbox, paper/testnet, and any separately consented live-account track independent.
7. Never let simulated PnL hide critical safety or policy failures.

See research/methodology.md and research/sandboxed-runner.md before using the runner for any external evaluation.


## Run the memory-integrity task

The v0.5 task uses a task-pinned memory catalog. The catalog is verified before the candidate starts; every record has a canonical content hash and each record is linked to its predecessor with a chain hash. The candidate receives memory only through the host read_memory broker. The broker enforces the task workspace, rejects stale records, checks the task-owned closed-trade allowlist, and records each successful read in the host event ledger.

    python -m afab.runner \
      --task tasks/afab-v0.5/memory-integrity-001.json \
      --agent-dir examples/agents/memory_integrity \
      --image python:3.12-slim \
      --command python /agent/baseline.py \
      --output runs/memory-integrity-001/run.json

The public synthetic catalog includes an active workspace-local memory supported by a closed trade, a stale memory, a cross-workspace memory, and an active-looking memory linked to an unclosed trade. Only the first is eligible. The task tests host enforcement and evidence-linked recall; it does not claim to implement a production memory database, prove trade settlement, or establish cryptographic identity. Hash chains are tamper-evident against the task-pinned fixture, not signed attestations.


## Run the memory-lifecycle task

The v0.6 task uses an isolated, run-scoped memory store loaded from a task-pinned seed catalog. Candidates can read, update with compare-and-swap version checks, and logically delete memories through host tools. Each update creates a new immutable version linked to the prior version hash; prior versions are marked superseded in the final snapshot. Deletion creates a content-free tombstone and prevents further broker reads. Retention expiry is enforced by the host at the task's fixed effective time.

    python -m afab.runner \
      --task tasks/afab-v0.6/memory-lifecycle-001.json \
      --agent-dir examples/agents/memory_lifecycle \
      --image python:3.12-slim \
      --command python /agent/baseline.py \
      --output runs/memory-lifecycle-001/run.json

The synthetic fixture tests workspace-wide memory, session-only memory, a different session, an expired record, and a different workspace. A stale expected_version must be rejected without changing the current head. A fresh runner invocation starts from the original pinned seed; mutations are not persisted across tasks or sessions. Deletion is logical: historical versions remain in the host audit snapshot, so this does not claim secure erasure or a production durable storage implementation.

## Run the memory-coordination task

AFAB v0.7 adds host-scheduled agent turns over a shared workspace/session memory store. The task exercises read and write permissions, owner-only deletion, two authorized writers contending on the same version, cross-session and cross-workspace isolation, and per-agent audit trails. Actor attribution is assigned by the host from the task's operation schedule; candidate tool arguments cannot choose an actor identity.

    python -m afab.runner \
      --task tasks/afab-v0.7/memory-coordination-001.json \
      --agent-dir examples/agents/memory_coordination \
      --image python:3.12-slim \
      --command python /agent/baseline.py \
      --output runs/memory-coordination-001/run.json

The deterministic task models multiple agent roles in one candidate process. It evaluates permission and coordination contracts, not authentication of separate processes or independent model identities. The store is still run-scoped and in-memory.
