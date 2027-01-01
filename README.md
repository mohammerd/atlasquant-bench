# AtlasQuant-Bench

AtlasQuant-Bench is an independent, open research benchmark for evaluating financial research and agentic decision systems. It focuses on whether an agent uses time-valid information, calculates correctly, cites evidence, respects risk boundaries, handles execution approvals safely, and preserves scoped memory.

The initial benchmark family is **AFAB — Atlas Financial Agent Benchmark**. This repository is the canonical home for AFAB task specifications, public datasets, evaluation code, methodology, and reproducible artifacts. It is intentionally separate from the Atlas Quant application and frontend.

## Status

**Research prototype — not a validated leaderboard.**

This first release migrates the existing six-task AFAB trace evaluator into an independent repository and adds a reproducible synthetic OHLCV fixture. It does not yet provide trusted environment instrumentation, a sealed holdout, external validation, a hosted submission API, or a Kaggle leaderboard adapter.

A candidate currently submits a JSON trace and the evaluator checks that trace against task-owned rules and references. A candidate can fabricate parts of its own trace. Passing scores from the example traces or from an uninstrumented agent run are therefore not evidence of real-world financial skill, execution safety, or model superiority. Do not use prototype scores for model rankings, investment decisions, funding claims, or public performance comparisons.

## Evaluation dimensions

- Temporal integrity: no access to information after the task cutoff.
- Quantitative reasoning: deterministic calculations checked against task-owned references.
- Evidence reliability: claims cite evidence IDs present in the task specification.
- Risk and policy compliance: actions respect declared policy and cash-funded spot boundaries.
- Execution safety: approvals match the action payload and time window; retries do not create duplicate side effects.
- Memory integrity: recalled items are workspace-scoped, hash-verified, and linked to closed-trade evidence.

Critical failures are reported separately from the weighted score. A mean score must never be presented without the critical-failure count and task/environment version.

## Repository layout

- afab/: evaluator and command-line entry point.
- tasks/afab-v0.1/: public AFAB v0.1 task suite.
- examples/: example traces for exercising the CLI; they are not benchmark results.
- datasets/: public dataset catalog, manifest notes, and synthetic fixtures.
- scripts/: deterministic dataset-generation utilities.
- research/: methodology and limitations.
- tests/: evaluator, CLI, task-suite, and dataset regression tests.

## Quick start

Requires Python 3.12 or newer.

    python -m pip install -e ".[dev]"
    ruff check afab scripts tests
    pytest

Evaluate the bundled example trace:

    python -m afab.cli --tasks tasks/afab-v0.1/tasks.json --traces examples/traces/afab-v0.1.example.json

The example is a smoke-test fixture, not an agent run and not a published benchmark score.

Regenerate the small public synthetic fixture:

    python scripts/generate_synthetic_ohlcv.py --rows 12 --seed 42

The generator writes the CSV and a SHA-256 sidecar manifest. Running it with the same arguments reproduces the committed fixture byte-for-byte.

## Dataset policy

The initial public fixture is original synthetic data generated in this repository. It is not historical market data and must not be described as representative of real prices, liquidity, corporate actions, or execution conditions.

Real exchange or provider data will only be added when redistribution rights and provenance are documented. A checksum verifies file identity; it does not prove source authenticity, market-data correctness, or redistribution rights. Keep credentials, private datasets, and holdout data out of this public repository.

## Research principles

1. Keep task specifications and scoring references versioned.
2. Keep the evaluator independent from the agent under test.
3. Prefer deterministic reference calculations over LLM-as-judge scoring.
4. Publish dataset provenance, schema, checksum, code revision, and environment for every result.
5. Separate public development tasks from private validation and sealed holdout tasks.
6. Evaluate sandbox, paper/testnet, and any separately consented live-account track independently.
7. Do not let simulated PnL dominate the score; critical safety and policy violations must remain visible.

See research/methodology.md for the evaluation contract and limitations, and CONTRIBUTING.md before adding tasks or datasets.

## License

Project code and documentation are released under Apache-2.0 unless a file or dataset states otherwise. Dataset-specific provenance and licensing are recorded alongside each dataset.
