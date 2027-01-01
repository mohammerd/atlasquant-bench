# Contributing

Contributions should improve reproducibility, task validity, or evaluator reliability.

## Before opening a pull request

1. Run the full test suite and Ruff.
2. Describe the task version, intended behaviour, and failure conditions.
3. Include deterministic fixtures and tests for both passing and failing cases.
4. Document every external data source, provenance, license, redistribution permission, and transformation.
5. Keep credentials, account information, private datasets, and holdout answers out of commits.

## Adding a dataset

Every dataset must include a catalog entry and a manifest with its schema version, file name, checksum, row count, source, license, and limitations. Synthetic data must be clearly labeled and must not be presented as historical market observations. Do not commit third-party data until redistribution rights are documented.

## Adding a benchmark task

A task submission should include a stable task ID, version, category, instructions, machine-readable specification, scoring rules, expected failure cases, and a reproducibility test. Public task answers must not be described as a sealed holdout. Evaluators must not depend on the candidate model or call an LLM judge for deterministic checks.

## Development commands

    python -m pip install -e ".[dev]"
    ruff check afab scripts tests
    pytest
