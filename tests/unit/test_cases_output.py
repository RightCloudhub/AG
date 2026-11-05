"""The eval output argument names a directory, including the accuracy summaries."""

import json

from agentic_graphrag.cli.cases import run_cases_main


def test_custom_report_directory_contains_named_accuracy_copy(tmp_path):
    cases = tmp_path / "cases.jsonl"
    cases.write_text(
        json.dumps({"id": "greeting", "question": "Hello", "gold_answer": "Hello"}) + "\n"
    )
    output = tmp_path / "report-dir"
    run_cases_main(
        [
            "--no-llm",
            "--memory-graph",
            "--cases",
            str(cases),
            "--out",
            str(output),
            "--run-name",
            "isolated",
        ]
    )
    assert (output / "isolated.jsonl").is_file()
    assert (output / "isolated_accuracy.json").read_bytes() == (
        output / "poc_accuracy.json"
    ).read_bytes()
    assert json.loads((output / "poc_accuracy.json").read_text())["total"] == 1
