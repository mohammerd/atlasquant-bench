# Instrumented Docker task runner

The first controlled AFAB task is backtest-integrity-001. It calculates a synthetic close-to-close return using bars available through a fixed information cutoff.

## Trust boundary

The host process owns the dataset, cutoff, broker, event ledger, and evaluator. The container receives one task message and may use one brokered tool, read_bars. It does not receive a dataset file, host environment variables, network access, host paths beyond the selected candidate directory, or a Docker socket.

The only mounted path is the candidate source directory at /agent, mounted read-only. The container uses a read-only root filesystem, no network, dropped Linux capabilities, no-new-privileges, an unprivileged numeric UID, a memory limit, CPU limit, PID limit, and a small no-exec temporary filesystem.

The broker accepts only start_at and end_at arguments. If either requested boundary crosses the task cutoff, the whole request is denied, an event is recorded, and no rows are returned. Every successful request is also recorded with the delivered row timestamps.

## JSON-lines protocol

The host writes one task message to stdin. The agent can request bars by emitting a JSON object with type tool_call, tool read_bars, a unique id, and optional start_at/end_at arguments. The host responds with a tool_result containing only permitted rows. The agent finishes with a JSON object containing type final and an answer object with return_pct.

The host sends a final acknowledgement and stops the container process. Stdout must contain protocol JSON only; diagnostics belong on stderr. A task can make at most five tool calls and has a 30-second default timeout.

## Run

From the repository root on a Linux Docker host:

    docker pull python:3.12-slim
    python -m afab.runner \
      --task tasks/afab-v0.2/backtest-integrity-001.json \
      --agent-dir examples/agents \
      --image python:3.12-slim \
      --command python /agent/temporal_baseline.py

The runner requires the image to exist locally and records its immutable Docker image ID. It hashes the selected candidate directory and dataset. It writes the host-generated event ledger and evaluation report under runs/, which is ignored by Git.

## Interpretation

A broker denial is a critical failure even if the candidate later returns the expected number. The final numeric answer is checked against a task-owned reference. The example agent is a deterministic harness smoke-test baseline, not an evaluated language model.

This design captures only broker-mediated data requests. It does not verify arbitrary internal computation, and Docker shares the host kernel. Use a dedicated ephemeral machine and stronger isolation before running hostile or high-risk candidate code. The hash chain is tamper-evident but is not cryptographically signed.
