"""Command-line interface for scoring a versioned AFAB task suite."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from afab.evaluator import score_suite


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read JSON file {path}: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score an AFAB task suite against agent traces.")
    parser.add_argument("--tasks", required=True, type=Path, help="Task-suite JSON file.")
    parser.add_argument("--traces", required=True, type=Path, help="JSON object keyed by task_id.")
    args = parser.parse_args(argv)

    try:
        task_document = _read_json(args.tasks)
        trace_document = _read_json(args.traces)
        tasks = task_document.get("tasks") if isinstance(task_document, dict) else task_document
        if not isinstance(tasks, list):
            raise ValueError("task file must be a list or an object containing a tasks list")
        if not isinstance(trace_document, dict):
            raise ValueError("trace file must be a JSON object keyed by task_id")
        result = score_suite(tasks, trace_document)
    except ValueError as exc:
        parser.error(str(exc))

    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
