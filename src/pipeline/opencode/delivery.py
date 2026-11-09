"""Export native evidence into the unchanged host implementation-result schema."""

from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path
import re

from pipeline.opencode.records import digest, write_json
from pipeline.project_context import summarize_project_changes
from pipeline.task_validation import normalize_relative_path


def write_native_implementation_result(config, run_dir, manifest):
    root = Path(run_dir)
    try:
        report = json.loads((root / "execution" / "report.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        if manifest.get("validation_status") == "passed":
            raise ValueError("A validated native run requires its normalized execution report")
        report = {"schema_version": 1, "executor": "opencode_agent", "tasks": [], "passed": False}
    if report.get("schema_version") != 1 or report.get("executor") != "opencode_agent" or not isinstance(report.get("tasks"), list):
        raise ValueError("Native execution report is malformed")
    published = manifest.get("published_files", {})
    if not isinstance(published, dict):
        raise ValueError("Native published source snapshot is malformed")
    verified = (report.get("passed") is True
                and manifest.get("status") == "validation_passed_external_testing_pending"
                and digest(published) == report.get("source_digest"))
    if manifest.get("status") == "validation_passed_external_testing_pending" and not verified:
        raise ValueError("Native completion does not match the published source evidence")
    baseline = config["pipeline"].get("_existing_project_baseline", {})
    changes = summarize_project_changes(baseline, published)
    changed_paths = set(changes["added"] + changes["modified"])
    coverage = defaultdict(lambda: {"tasks": [], "files": []})
    tasks = []
    for index, item in enumerate(report["tasks"], 1):
        task_id = item["id"]
        if task_id != f"T-{index:03d}":
            raise ValueError("Native task ids were renumbered or corrupted")
        files = [normalize_relative_path(path) for path in item["files"] if path in published and path in changed_paths]
        status = "done" if verified and item.get("verified") is True and item["status"] == "completed" else "todo"
        tasks.append({"id": task_id, "work_item_id": item["work_item_id"], "title": item["title"],
                      "status": status, "commits": [], "files": files})
        if status != "done":
            continue
        for reference in item["requirement_refs"]:
            if re.fullmatch(r"AC-\d+", reference) is None:
                continue
            claim = coverage[reference]
            if task_id not in claim["tasks"]:
                claim["tasks"].append(task_id)
            claim["files"].extend(path for path in files if path not in claim["files"])
    result = {"schema_version": 1, "run_id": manifest["run_id"], "mode": "existing_project",
              "project_path": config["pipeline"]["_existing_project_path"], "delivery_mode": "working_tree",
              "tasks": tasks, "ac_coverage": [{"ac_id": key, **value} for key, value in coverage.items()],
              "lint": "not_run", "unit_tests": None,
              "validation_status": manifest.get("validation_status", "not_completed"),
              "external_testing_status": "pending", "published_files": published}
    destination = root / "implementation-result.json"
    write_json(destination, result)
    return str(destination)
