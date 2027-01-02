# Contributing

Contributions should improve reproducibility, task validity, or evaluator reliability.

## Before opening a pull request

1. Run the full test suite and Ruff.
2. Describe the task version, intended behaviour, and failure conditions.
3. Include deterministic fixtures and tests for passing and failing cases.
4. Document every external data source, provenance, license, redistribution permission, and transformation.
5. Keep credentials, account information, private datasets, and holdout answers out of commits and candidate mount directories.

## Adding a dataset

Every dataset must include a catalog entry and a manifest with its schema version, file name, checksum, row count, source, license, and limitations. Synthetic data must be clearly labeled and must not be presented as historical market observations. Do not commit third-party data until redistribution rights are documented.

## Adding an instrumented task

A task should include a stable ID, version, category, instructions, task-owned scoring references, environment policy, explicit tool allowlist, resource limits, and deterministic regression tests. Data should be exposed through host-owned brokers rather than mounted into a candidate container. Record allowed and denied tool requests independently of candidate-submitted output.

Do not describe public examples as sealed holdouts. Do not run untrusted candidates on a production machine or a workstation containing sensitive files. Docker is not a VM boundary.

## Development commands

    python -m pip install -e ".[dev]"
    ruff check afab scripts tests
    pytest
