from app.services.listing_review import CHECKLIST_FIELDS, evaluate_checklist


def _all_fields():
    return [field["key"] for field in CHECKLIST_FIELDS]


def test_checklist_covers_listing_submission_fields_in_form_order():
    assert _all_fields() == [
        "title",
        "description",
        "area",
        "property_type",
        "address",
        "price",
        "security_deposit",
        "utilities_included",
        "amenities",
        "contact_phone",
        "contact_email",
        "photos",
        "ownership_documents",
    ]


def test_approval_requires_every_submission_field_checked():
    result = evaluate_checklist(_all_fields(), "approve")

    assert result["ok"] is True
    assert result["all_fields_reviewed"] is True
    assert result["unchecked_fields"] == []


def test_incomplete_checklist_blocks_approval():
    result = evaluate_checklist(_all_fields()[:-1], "approve")

    assert result["ok"] is False
    assert result["code"] == "checklist_incomplete"


def test_request_changes_can_be_submitted_with_unchecked_fields():
    result = evaluate_checklist(["title", "price"], "request_changes")

    assert result["ok"] is True
    assert result["reviewed_fields"] == ["title", "price"]
    assert result["all_fields_reviewed"] is False
    assert result["unchecked_fields"] == [
        field["key"] for field in CHECKLIST_FIELDS if field["key"] not in {"title", "price"}
    ]


def test_rejection_can_be_submitted_without_checking_fields():
    result = evaluate_checklist([], "reject")

    assert result["ok"] is True
    assert result["reviewed_fields"] == []
    assert result["all_fields_reviewed"] is False


def test_unknown_or_duplicate_fields_are_rejected():
    unknown = evaluate_checklist(["not_a_submission_field"], "approve")
    duplicate = evaluate_checklist(["title", "title"], "request_changes")

    assert unknown["ok"] is False
    assert unknown["code"] == "invalid_checklist"
    assert duplicate["ok"] is False
    assert duplicate["code"] == "invalid_checklist"
