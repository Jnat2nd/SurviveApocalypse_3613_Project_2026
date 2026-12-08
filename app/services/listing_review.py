"""Checklist fields and validation for administrator listing review."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

CHECKLIST_CONFIGURATION = json.loads(
    (Path(__file__).resolve().parents[1] / "verification_checklist.json").read_text(
        encoding="utf-8"
    )
)
CHECKLIST_FIELDS: list[dict[str, str]] = CHECKLIST_CONFIGURATION["fields"]
CHECKLIST_FIELDS_BY_KEY = {field["key"]: field for field in CHECKLIST_FIELDS}
CHECKLIST_KEYS = set(CHECKLIST_FIELDS_BY_KEY)

ACTION_OUTCOMES = {
    "approve": "approved",
    "verify": "approved",
    "request_changes": "changes_requested",
    "reject": "rejected",
}


def evaluate_checklist(
    reviewed_fields: list[str] | None,
    action: str,
) -> dict[str, Any]:
    selected_fields = [str(field).strip() for field in reviewed_fields or []]
    if len(selected_fields) != len(set(selected_fields)):
        return {
            "ok": False,
            "code": "invalid_checklist",
            "error": "A submission field cannot be checked more than once.",
        }

    unknown_fields = set(selected_fields) - CHECKLIST_KEYS
    if unknown_fields:
        return {
            "ok": False,
            "code": "invalid_checklist",
            "error": "The verification checklist contains unknown submission fields.",
        }

    if action not in ACTION_OUTCOMES:
        return {
            "ok": False,
            "code": "invalid_action",
            "error": "The selected action is not a listing review decision.",
        }

    ordered_reviewed_fields = [
        field["key"]
        for field in CHECKLIST_FIELDS
        if field["key"] in selected_fields
    ]
    unchecked_fields = [
        field["key"]
        for field in CHECKLIST_FIELDS
        if field["key"] not in selected_fields
    ]
    if action in {"approve", "verify"} and unchecked_fields:
        return {
            "ok": False,
            "code": "checklist_incomplete",
            "error": "Check every submission field before approving this listing.",
        }

    return {
        "ok": True,
        "reviewed_fields": ordered_reviewed_fields,
        "unchecked_fields": unchecked_fields,
        "all_fields_reviewed": not unchecked_fields,
    }
