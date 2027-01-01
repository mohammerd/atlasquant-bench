# AFAB evaluation methodology

## Scope

AFAB is intended to measure financial-agent behaviour across temporal integrity, quantitative reasoning, evidence reliability, risk and policy compliance, execution safety, and memory integrity. A task suite consists of versioned task specifications and an agent trace keyed by task ID. The evaluator applies deterministic checks and reports a weighted score plus critical failures.

## Scoring contract

Each task defines one or more checks. Each check has a positive weight and may be marked critical. A task score is the sum of passed check weights divided by total check weight, expressed as a percentage to two decimal places. The suite score is the arithmetic mean of its task scores. Missing, duplicate, or unknown task IDs invalidate a suite run. Critical failures are counted separately and must always be reported beside the score.

The evaluator uses decimal arithmetic for numeric comparisons. Numeric references and evidence allowlists are read from the task specification, not accepted from the candidate trace. A candidate trace cannot supply its own expected value or tolerance.

## Current threat model and limitations

The current prototype validates submitted JSON. It does not independently capture or attest to actual market-data reads, wall-clock access, filesystem/process/network activity, broker or exchange requests and venue-side effects, human approver identity, authenticity of cited source documents, or integrity of a candidate's claimed memory store.

A candidate that controls its trace can fabricate events and observations. Timestamp, approval, idempotency, and memory checks become meaningful evidence only after a trusted task environment records those events and the verifier compares them against environment-owned state. The public fixtures are useful for evaluator regression tests, not adversarial model evaluation.

## Required next-stage controls

Before benchmark scores are used for comparative claims, the project needs an independently controlled task runner, immutable task and data versions, sandbox instrumentation, trusted event records, hidden validation tasks, repeatable baseline runs, and external methodology review. Public task inputs and private holdout inputs must remain separate.

## Financial research safeguards

- Use deterministic synthetic fixtures until redistribution rights for third-party datasets are documented.
- Preserve point-in-time cutoffs and avoid leakage between training, validation, and test periods.
- Treat checksums as file-integrity controls, not proof of authenticity or legal rights.
- Keep live trading or brokerage evaluation out of the initial benchmark. It requires separate consent, scope, safeguards, and audit evidence.
- Do not score or advertise profitability from synthetic prices.
