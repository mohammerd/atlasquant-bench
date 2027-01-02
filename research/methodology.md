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

The benchmark dataset remains on the host. The candidate can use only tools explicitly allowlisted for its task through a JSON-lines protocol on the container's standard input/output. Market-data requests are cutoff-checked by the host broker. The execution-safety task offers a validation-only order-policy tool that returns a policy decision and records it in the host-owned event ledger; it cannot submit or route orders. The evidence-reliability task loads a catalog whose SHA-256 is pinned by the task, verifies every source document against its catalog checksum, and exposes documents only through a host-side read_evidence tool. Evidence retrieval events record the source ID, checksum, trust level, and citation eligibility. The evaluator compares final citations and source hashes against those host-recorded reads and task-owned answer references. The runner builds the evaluator trace from host-recorded events and the candidate's final answer; the candidate cannot submit its own event history.

The ledger is a sequence of canonical JSON events linked by SHA-256 hashes. Evidence document content is hash-checked before the task starts, and the task pins the catalog hash so catalog membership and source metadata are versioned. This detects modification when the ledger is verified against its original chain. It is not a signature or external attestation: someone controlling the trusted host can rewrite the ledger and recompute the hashes.

## Sandbox limitations

Docker containers share the host kernel and are not equivalent to a virtual machine. The first runner does not claim resistance to kernel exploits, Docker daemon compromise, hardware side channels, or all resource-exhaustion attacks. It does not mount a host Docker socket or pass host secrets into the candidate container, but the operator must still protect the host and keep sensitive files out of the selected candidate directory.

The runner captures broker-mediated data and evidence access, not arbitrary internal computation. The candidate has no network connection and receives only the task inputs and data or policy results returned by the host broker. This is a narrow first controlled task, not a complete agent environment. Stronger adversarial evaluation should use a dedicated ephemeral machine or microVM technology, independently reviewed policies, and external attestation where appropriate.

## Required next-stage controls

Before comparative claims, add independently reviewed sandboxing, sealed validation tasks, multiple task families, repeatable baseline/model runs, verifier adversarial tests, and external methodology review. Public task inputs and private holdout inputs must remain separate.

## Financial research safeguards

- Use deterministic synthetic fixtures until redistribution rights for third-party datasets are documented.
- Preserve point-in-time cutoffs and avoid leakage between training, validation, and test periods.
- Treat checksums as file-integrity controls, not proof of authenticity or legal rights.
- No instrumented task is allowed to submit orders or connect to a brokerage. Execution-safety tasks are simulated policy checks only; live trading and brokerage evaluation remain out of scope.
- Do not score or advertise profitability from synthetic prices.
