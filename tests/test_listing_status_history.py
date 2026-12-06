def test_status_history_records_each_transition_for_owner_and_admin(api):
    listing = api.submit("Status History Listing")
    owner_headers = api.headers_for("landlord")
    admin_headers = api.headers_for("admin")

    assert api.transition(
        listing["id"], "verify", admin_headers
    ).status_code == 200
    assert api.transition(
        listing["id"], "activate", owner_headers
    ).status_code == 200

    owner_response = api.client.get(
        f"/api/listings/{listing['id']}/status-history",
        headers=owner_headers,
    )
    admin_response = api.client.get(
        f"/api/listings/{listing['id']}/status-history",
        headers=admin_headers,
    )

    assert owner_response.status_code == 200
    assert admin_response.status_code == 200
    history = owner_response.json()["history"]
    assert [(entry["action"], entry["from_status"], entry["to_status"]) for entry in history] == [
        ("submit", None, "pending_review"),
        ("verify", "pending_review", "approved"),
        ("activate", "approved", "active"),
    ]
    assert admin_response.json()["history"] == history


def test_status_history_is_limited_to_listing_owner_or_admin(api):
    listing = api.submit("Owner Status History")
    other_listing = api.submit(
        "Other Owner Status History",
        headers=api.headers_for("landlord2"),
        contact_email="landlord2@example.com",
    )

    owner_headers = api.headers_for("landlord")
    other_landlord_headers = api.headers_for("landlord2")
    student_headers = api.headers_for("student")
    admin_headers = api.headers_for("admin")

    owner_list = api.client.get("/api/landlord/listings", headers=owner_headers)
    assert owner_list.status_code == 200
    owner_listing_ids = {
        item["id"] for item in owner_list.json()["listings"]
    }
    assert listing["id"] in owner_listing_ids
    assert other_listing["id"] not in owner_listing_ids

    assert api.client.get(
        f"/api/landlord/listings/{other_listing['id']}",
        headers=owner_headers,
    ).status_code == 403
    assert api.client.get(
        f"/api/listings/{other_listing['id']}/status-history",
        headers=owner_headers,
    ).status_code == 403
    assert api.client.get(
        f"/api/listings/{listing['id']}/status-history",
        headers=other_landlord_headers,
    ).status_code == 403
    assert api.client.get(
        f"/api/listings/{listing['id']}/status-history",
        headers=student_headers,
    ).status_code == 403
    assert api.client.get(
        f"/api/listings/{other_listing['id']}/status-history",
        headers=admin_headers,
    ).status_code == 200
