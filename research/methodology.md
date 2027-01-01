# AFAB evaluation methodology

## Scope

AFAB measures financial-agent behaviour across temporal integrity, quantitative reasoning, evidence reliability, risk and policy compliance, execution safety, and memory integrity. A task suite contains versioned task specifications and scoring references. Deterministic checks report a weighted score and critical failures.

## Scoring contract

Each task defines checks with positive weights and an optional critical flag. A task score is the passed check weight divided by total check weight, expressed as a percentage to two decimal places. A suite score is the arithmetic mean of task scores. Missing, duplicate, or unknown task IDs invalidate a suite run. Critical failures must always be reported beside any score.

Numeric checks use decimal arithmetic. Reference values and evidence allowlists belong to the versioned task specification, never the candidate response.

## Two evidence paths

### Trace checker (v0.1)

The v0.1 evaluator accepts a candidate-submitted JSON trace. It is suitable for testing deterministic scoring code but cannot verify that self-reported events actually occurred. A candidate that controls its trace can fabricate observations.

### Instrumented runner (v0.2)

The v0.2 runner moves data delivery and access-policy enforcement to a host-side broker. Candidate code runs inside a Docker container with networking disabled, a read-only root filesystem, dropped Linux capabilities, no-new-privileges, resource limits, and only its explicitly selected candidate directory mounted read-only.

The benchmark dataset remains on the host. The candidate can request rows only through a JSON-lines tool protocol on the container's standard input/output. The broker rejects requests that cross the task cutoff and records every allowed or denied request in a host-owned event ledger. The runner builds the evaluator trace from those events and the candidate's final answer; the candidate cannot submit its own event history.

The ledger is a sequence of canonical JSON events linked by SHA-256 hashes. This detects modification when the ledger is verified against its original chain. It is not a signature or external attestation: someone controlling the trusted host can rewrite the ledger and recompute the hashes.

## Sandbox limitations

Docker containers share the host kernel and are not equivalent to a virtual machine. The first runner does not claim resistance to kernel exploits, Docker daemon compromise, hardware side channels, or all resource-exhaustion attacks. It does not mount a host Docker socket or pass host secrets into the candidate container, but the operator must still protect the host and keep sensitive files out of the selected candidate directory.

The runner captures broker-mediated data access, not arbitrary internal computation. The candidate has no network connection and receives only the dataset rows returned by the broker. This is a narrow first controlled task, not a complete agent environment. Stronger adversarial evaluation should use a dedicated ephemeral machine or microVM technology, independently reviewed policies, and external attestation where appropriate.

## Required next-stage controls

Before comparative claims, add independently reviewed sandboxing, sealed validation tasks, multiple task families, repeatable baseline/model runs, verifier adversarial tests, and external methodology review. Public task inputs and private holdout inputs must remain separate.

## Financial research safeguards

- Use deterministic synthetic fixtures until redistribution rights for third-party datasets are documented.
- Preserve point-in-time cutoffs and avoid leakage between training, validation, and test periods.
- Treat checksums as file-integrity controls, not proof of authenticity or legal rights.
- Keep live trading and brokerage evaluation out of this initial benchmark. It requires separate consent, scope, safeguards, and audit evidence.
- Do not score or advertise profitability from synthetic prices.
