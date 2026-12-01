"""Regression cases from standalone shop runs, with no model calls."""

import pytest

from pipeline.opencode.request_contract import approved_ac_ids, validate_ac_ids, validate_request


def test_explicit_scope_excludes_incidental_ac_mentions():
    request = "Historical references to AC-23 are not applicable.\nAC-1 Shop works.\nAC-2 Cart persists."
    assert approved_ac_ids(request, ["AC-1", "AC-2"]) == ["AC-1", "AC-2"]
    assert approved_ac_ids(request, []) == []


def test_plain_text_declarations_exclude_historical_reference():
    request = "Historical references to AC-1..AC-23 are not applicable.\nAC-1 Cart persists.\nAC-2 Stock enforced."
    assert approved_ac_ids(request) == ["AC-1", "AC-2"]
    assert approved_ac_ids("AC-001: Total is two. AC-002: Currency is THB.") == ["AC-001", "AC-002"]


@pytest.mark.parametrize("value", [None, "AC-1", [None], [1], ["AC-1", "AC-1"], ["AC-1 through AC-12"], ["AC-1"] * 1001])
def test_reject_invalid_explicit_scope(value):
    with pytest.raises(ValueError, match="approvedAcIds"):
        validate_ac_ids(value)


@pytest.mark.parametrize("command", [
    "Write tasks.md with implementation state; write code_manifest.json with coverage.",
    "Use the task ledger. Create `tasks.md` and code_manifest.json.",
    "Please generate code_manifest.json.",
])
def test_reject_artifact_write_conflict_before_inference(command):
    with pytest.raises(ValueError, match="host-owned"):
        validate_request(command)


def test_artifact_prohibitions_and_mentions_are_allowed():
    validate_request("Do not write tasks.md or code_manifest.json. The host owns tasks.md. Write README.md.")
