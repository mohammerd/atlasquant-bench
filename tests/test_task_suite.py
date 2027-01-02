import json
from pathlib import Path


def test_public_afab_suite_has_unique_ids_and_supported_categories() -> None:
    path = Path(__file__).resolve().parents[1] / "tasks/afab-v0.1/tasks.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    tasks = document["tasks"]
    ids = [task["task_id"] for task in tasks]
    assert len(ids) == len(set(ids))
    assert len(tasks) == 6
    assert {task["category"] for task in tasks} == {
        "temporal_integrity",
        "quantitative_reasoning",
        "evidence_reliability",
        "risk_and_policy",
        "execution_safety",
        "memory_and_learning",
    }
