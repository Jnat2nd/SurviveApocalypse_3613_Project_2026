"""Configuration and validation for administrator listing verification."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

CHECKLIST_CONFIGURATION = json.loads(
    (Path(__file__).resolve().parents[1] / "verification_checklist.json").read_text(
        encoding="utf-8"
    )
)
CHECKLIST_SECTIONS: list[dict[str, Any]] = CHECKLIST_CONFIGURATION["sections"]
CHECKLIST_ITEMS = [
    item
    for section in CHECKLIST_SECTIONS
    for item in section["items"]
]
CHECKLIST_ITEMS_BY_KEY = {item["key"]: item for item in CHECKLIST_ITEMS}
CHECKLIST_KEYS = set(CHECKLIST_ITEMS_BY_KEY)

ACTION_OUTCOMES = {
    "approve": "approved",
    "verify": "approved",
    "request_changes": "changes_requested",
    "reject": "rejected",
}


def evaluate_checklist(
    statuses: dict[str, str] | None,
    hard_fail_items: list[str] | None = None,
    notes: dict[str, str] | None = None,
) -> dict[str, Any]:
    if statuses is None:
        return {
            "ok": False,
            "code": "checklist_required",
            "error": "Complete every verification checklist item before recording a decision.",
        }

    unknown_keys = set(statuses) - CHECKLIST_KEYS
    if unknown_keys:
        return {
            "ok": False,
            "code": "invalid_checklist",
            "error": "The verification checklist contains unknown items.",
        }
    if set(statuses) != CHECKLIST_KEYS:
        return {
            "ok": False,
            "code": "invalid_checklist",
            "error": "Select Pass, Fail, or N/A for every verification checklist item.",
        }
    checklist_notes = notes or {}
    if set(checklist_notes) - CHECKLIST_KEYS:
        return {
            "ok": False,
            "code": "invalid_checklist",
            "error": "Checklist notes contain unknown items.",
        }
    normalized_notes = {
        key: str(value).strip() for key, value in checklist_notes.items()
    }
    if any(len(value) > 1000 for value in normalized_notes.values()):
        return {
            "ok": False,
            "code": "invalid_checklist",
            "error": "Checklist notes must be 1000 characters or fewer.",
        }

    normalized_statuses = {
        key: str(value).strip().upper() for key, value in statuses.items()
    }
    invalid_statuses = {
        value for value in normalized_statuses.values()
        if value not in {"PASS", "FAIL", "N/A"}
    }
    if invalid_statuses:
        return {
            "ok": False,
            "code": "invalid_checklist",
            "error": "Checklist status must be Pass, Fail, or N/A.",
        }

    for key, value in normalized_statuses.items():
        if value == "N/A" and not CHECKLIST_ITEMS_BY_KEY[key]["allow_na"]:
            return {
                "ok": False,
                "code": "invalid_checklist",
                "error": f"{CHECKLIST_ITEMS_BY_KEY[key]['label']} cannot be marked N/A.",
            }

    hard_fail_keys = set(hard_fail_items or [])
    conditional_keys = {
        key
        for key, item in CHECKLIST_ITEMS_BY_KEY.items()
        if item.get("conditional_hard_fail")
    }
    if hard_fail_keys - conditional_keys:
        return {
            "ok": False,
            "code": "invalid_checklist",
            "error": "Hard-fail severity can only be set for conditional checklist items.",
        }
    if any(normalized_statuses[key] != "FAIL" for key in hard_fail_keys):
        return {
            "ok": False,
            "code": "invalid_checklist",
            "error": "A conditional hard-fail can only be selected for an item marked Fail.",
        }

    failed_keys = {
        key for key, value in normalized_statuses.items() if value == "FAIL"
    }
    hard_fail_keys.update(
        key
        for key in failed_keys
        if CHECKLIST_ITEMS_BY_KEY[key]["hard_fail"]
    )
    expected_outcome = (
        "rejected"
        if hard_fail_keys
        else "changes_requested"
        if failed_keys
        else "approved"
    )
    return {
        "ok": True,
        "statuses": normalized_statuses,
        "notes": normalized_notes,
        "failed_keys": sorted(failed_keys),
        "hard_fail_keys": sorted(hard_fail_keys),
        "outcome": expected_outcome,
    }
