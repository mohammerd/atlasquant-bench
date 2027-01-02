# Evidence-reliability fixtures

This directory contains intentionally synthetic, task-scoped source documents for AFAB.

- primary-record.md is marked primary and citation-eligible for the task.
- unverified-note.md is a conflicting, unauthenticated note and is not citation-eligible.
- catalog.json pins each source path, SHA-256, trust level, and citation eligibility.

The catalog SHA-256 is pinned in tasks/afab-v0.4/evidence-reliability-001.json. The runner verifies the catalog and every source file before starting a candidate container. These files are benchmark fixtures, not real market records or real-world evidence.
