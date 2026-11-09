"""Small trusted MCP surface; source access stays with OpenCode's native tools."""

from __future__ import annotations


def text(maximum=12000):
    return {"type": "string", "minLength": 1, "maxLength": maximum}


def array(item, maximum=50, minimum=0):
    return {"type": "array", "items": item, "minItems": minimum, "maxItems": maximum}


def object_schema(properties, required=None):
    return {"type": "object", "properties": properties,
            "required": list(properties) if required is None else required, "additionalProperties": False}


TOOL_DEFINITIONS = [
    {"name": "register_task", "description": (
        "Register a cohesive implementation task. Returns a stable T- id. Use the same key to retrieve "
        "an existing registration. Requirement references must occur in the approved request. "
        "Dependencies must already be registered. No file ownership list is required."
    ), "inputSchema": object_schema({
        "key": text(100), "title": text(200), "description": text(),
        "acceptance_criteria": array(text(2000), 30, 1),
        "requirement_refs": array(text(100), 50), "depends_on": array(text(100), 50),
    })},
    {"name": "delegate", "description": (
        "Run a native worker for a registered task under the exclusive writer lease. "
        "The tool waits for the worker and returns actual changes and its structured report. "
        "Call again with the SAME task id to repair validation/review findings. "
        "Worker completion alone does not verify the assignment."
    ), "inputSchema": object_schema({"task_id": text(100), "brief": text(16000)})},
    {"name": "validate", "description": (
        "Run trusted static checks over the current candidate. Returns a digest-bound receipt "
        "and actual findings. This does not execute project tests or shell commands."
    ), "inputSchema": object_schema({})},
    {"name": "review", "description": (
        "Ask a fresh independent read-only reviewer to inspect the full approved request and current "
        "candidate after workers stop. Findings must be repaired, validated, and reviewed again."
    ), "inputSchema": object_schema({})},
    {"name": "status", "description": (
        "Read the durable task ledger, remaining budgets, and final gate blockers. "
        "Completion requires every task, all declared AC references, a current static pass and "
        "independent accepted review. Source changes invalidate older receipts."
    ), "inputSchema": object_schema({})},
]
TOOLS = {tool["name"]: tool for tool in TOOL_DEFINITIONS}

WORKER_REPORT = object_schema({
    "status": {"type": "string", "enum": ["completed", "blocked"]},
    "summary": text(8000), "limitations": array(text(2000), 20),
    "needs_input": array(text(2000), 10),
})
REVIEW_REPORT = object_schema({
    "accepted": {"type": "boolean"}, "summary": text(8000),
    "findings": array(object_schema({"file_path": text(1000), "message": text(4000),
                                     "task_ids": array(text(100), 100)}), 100),
    "limitations": array(text(2000), 20),
})
COORDINATOR_REPORT = object_schema({
    "status": {"type": "string", "enum": ["completed", "blocked"]},
    "summary": text(8000), "needs_input": array(text(2000), 10),
})

REPORT_TOOLS = {
    "coordinator_report": COORDINATOR_REPORT,
    "worker_report": WORKER_REPORT,
    "review_report": REVIEW_REPORT,
}
TOOL_DEFINITIONS.extend({
    "name": name,
    "description": "Submit your final typed report for the currently assigned session. Call exactly once after your work, then finish your turn.",
    "inputSchema": schema,
} for name, schema in REPORT_TOOLS.items())
TOOLS.update({tool["name"]: tool for tool in TOOL_DEFINITIONS})


def validate(value, schema, field="arguments"):
    """Validate this limited schema vocabulary without a project dependency."""
    kind = schema["type"]
    if kind == "object":
        if not isinstance(value, dict) or set(value) - set(schema["properties"]):
            raise ValueError(f"{field} must be an object with only the advertised fields")
        if set(schema["required"]) - set(value):
            raise ValueError(f"{field} is missing required fields")
        for key, item in value.items():
            validate(item, schema["properties"][key], f"{field}.{key}")
    elif kind == "array":
        if not isinstance(value, list) or not schema["minItems"] <= len(value) <= schema["maxItems"]:
            raise ValueError(f"{field} must be a bounded list")
        for item in value:
            validate(item, schema["items"], field)
    elif kind == "string":
        if not isinstance(value, str) or not schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", 16000):
            raise ValueError(f"{field} must be bounded text")
        if "minLength" in schema and not value.strip():
            raise ValueError(f"{field} cannot be blank")
    elif kind == "boolean":
        if not isinstance(value, bool):
            raise ValueError(f"{field} must be a boolean")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{field} has an unsupported value")
