import json

from afab.cli import main


def test_cli_scores_a_complete_suite(tmp_path, capsys) -> None:
    tasks_path = tmp_path / "tasks.json"
    traces_path = tmp_path / "traces.json"
    tasks_path.write_text(
        json.dumps(
            {
                "tasks": [
                    {
                        "task_id": "demo",
                        "checks": [
                            {"type": "evidence_references", "available_evidence_ids": ["ref:1"]}
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    traces_path.write_text(
        json.dumps({"demo": {"claims": [{"evidence_ids": ["ref:1"]}]}}),
        encoding="utf-8",
    )

    assert main(["--tasks", str(tasks_path), "--traces", str(traces_path)]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["score"] == "100.00"
    assert output["critical_failures"] == 0
