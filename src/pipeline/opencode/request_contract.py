"""Validate host-supplied assignment scope before starting native inference."""

from __future__ import annotations

import re


HOST_ARTIFACTS = ("tasks.md", "code_manifest.json")
ARTIFACT_OWNERSHIP = (
    "The host owns tasks.md, code_manifest.json and stage indexes. "
    "Agents must not write them, and reviewers must not require them in the source workspace. "
    "Review task and AC coverage using the supplied trusted task ledger instead. "
    "The pipeline exports implementation-result.json; the external host creates its delivery artifacts. "
)


def validate_ac_ids(value: object) -> list[str]:
    if not isinstance(value, list) or len(value) > 1000 or any(
        not isinstance(item, str) or re.fullmatch(r"AC-\d+", item) is None for item in value
    ):
        raise ValueError("approvedAcIds must be a list of at most 1000 AC-number strings")
    if len(value) != len(set(value)):
        raise ValueError("approvedAcIds must not contain duplicates")
    return list(value)


def approved_ac_ids(request: str, explicit: object = None) -> list[str]:
    if explicit is not None:
        return sorted(validate_ac_ids(explicit))
    # Prefer actual criterion declarations over incidental prose references.
    declared = re.findall(r"(?:^|(?<=[.!?])\s+)\s*(?:[-*]\s+)?(?:\*\*)?(AC-\d+)(?:\*\*)?(?=\s|:)", request, re.MULTILINE)
    return sorted(set(declared or re.findall(r"\bAC-\d+\b", request)))


def validate_request(request: str) -> None:
    # Catch direct artifact-write commands, including the standalone shop prompt,
    # without treating prohibitions or historical mentions as write requests.
    for sentence in re.split(r"[.!?](?=\s|$)|[;\n]", request):
        if re.match(r"\s*(?:please\s+)?(?:write|create|generate|produce)\b", sentence, re.IGNORECASE):
            if any(re.search(r"(?<![\w])" + re.escape(name) + r"\b", sentence) for name in HOST_ARTIFACTS):
                raise ValueError(
                    "Assignment requests agent writes to host-owned tasks.md/code_manifest.json. "
                    "Remove those write instructions; use the trusted task ledger and implementation-result.json "
                    "for the external host's artifact export."
                )
