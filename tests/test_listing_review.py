from app.services.listing_review import CHECKLIST_KEYS, evaluate_checklist


def _passing_checklist():
    return {key: "PASS" for key in CHECKLIST_KEYS}


def test_all_passing_checklist_approves():
    result = evaluate_checklist(_passing_checklist())

    assert result["ok"] is True
    assert result["outcome"] == "approved"


def test_fixable_failure_requests_changes():
    statuses = _passing_checklist()
    statuses["price_terms"] = "FAIL"

    result = evaluate_checklist(statuses)

    assert result["ok"] is True
    assert result["outcome"] == "changes_requested"
    assert result["failed_keys"] == ["price_terms"]


def test_hard_fail_and_conditional_hard_fail_reject():
    statuses = _passing_checklist()
    statuses["owner_verified"] = "FAIL"
    assert evaluate_checklist(statuses)["outcome"] == "rejected"

    statuses = _passing_checklist()
    statuses["structure_sound"] = "FAIL"
    result = evaluate_checklist(
        statuses,
        hard_fail_items=["structure_sound"],
    )
    assert result["outcome"] == "rejected"


def test_not_applicable_is_allowed_only_for_configured_items():
    statuses = _passing_checklist()
    statuses["completion_cert"] = "N/A"
    assert evaluate_checklist(statuses)["outcome"] == "approved"

    statuses["owner_verified"] = "N/A"
    result = evaluate_checklist(statuses)
    assert result["ok"] is False
    assert result["code"] == "invalid_checklist"


def test_every_checklist_key_is_required():
    statuses = _passing_checklist()
    statuses.pop("owner_verified")

    result = evaluate_checklist(statuses)

    assert result["ok"] is False
    assert result["code"] == "invalid_checklist"
