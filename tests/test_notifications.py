from types import SimpleNamespace

import httpx

from app.services import notifications as notifications_service


def test_notification_preferences_are_private_and_persist(api):
    student_headers = api.headers_for("student")

    preferences = api.client.get(
        "/api/notifications/preferences",
        headers=student_headers,
    )
    assert preferences.status_code == 200
    assert preferences.json() == {
        "messages": True,
        "listing_updates": True,
        "admin_alerts": True,
    }

    updated = api.client.put(
        "/api/notifications/preferences",
        json={
            "messages": False,
            "listing_updates": True,
            "admin_alerts": False,
        },
        headers=student_headers,
    )
    assert updated.status_code == 200
    assert updated.json()["messages"] is False
    assert api.client.get(
        "/api/notifications/preferences",
        headers=student_headers,
    ).json()["messages"] is False
    assert api.client.get("/api/notifications/preferences").status_code == 401


def test_listing_and_message_events_create_role_specific_notifications(api):
    listing = api.submit("Push-enabled listing")
    admin_headers = api.headers_for("admin")
    landlord_headers = api.headers_for("landlord")
    student_headers = api.headers_for("student")

    admin_notifications = api.client.get(
        "/api/notifications",
        headers=admin_headers,
    ).json()["notifications"]
    assert any(item["category"] == "admin_alerts" for item in admin_notifications)

    assert api.transition(listing["id"], "verify", admin_headers).status_code == 200
    landlord_notifications = api.client.get(
        "/api/notifications",
        headers=landlord_headers,
    ).json()["notifications"]
    assert any(
        item["category"] == "listing_updates"
        for item in landlord_notifications
    )

    assert api.transition(listing["id"], "activate", landlord_headers).status_code == 200
    started = api.client.post(
        "/api/conversations",
        json={"listing_id": listing["id"], "body": "Is this available?"},
        headers=student_headers,
    )
    assert started.status_code == 201
    landlord_notifications = api.client.get(
        "/api/notifications",
        headers=landlord_headers,
    ).json()["notifications"]
    assert any(item["category"] == "messages" for item in landlord_notifications)


def test_admin_feedback_and_landlord_resubmission_create_notifications(
    api, monkeypatch
):
    monkeypatch.setattr(notifications_service, "_deliver", lambda _notification_id: None)
    review_notifications = []
    notify_listing_update = notifications_service.notify_listing_update

    def capture_review_notification(listing_id, reason=""):
        review_notifications.append((listing_id, reason))
        notify_listing_update(listing_id, reason)

    monkeypatch.setattr(
        notifications_service,
        "notify_listing_update",
        capture_review_notification,
    )
    listing = api.submit("Review notification flow")

    admin_login = api.client.post(
        "/login",
        data={"username": "admin", "password": "admin-dev"},
        follow_redirects=False,
    )
    assert admin_login.status_code == 303
    requested = api.client.post(
        f"/admin/listings/{listing['id']}/review",
        data=api.review_form_data(
            "request_changes",
            reason="Please update the ownership document.",
        ),
        follow_redirects=False,
    )
    assert requested.status_code == 303
    assert api.status(listing["id"]) == "changes_requested"
    assert review_notifications == [
        (listing["id"], "Please update the ownership document.")
    ]

    api.client.cookies.clear()
    landlord_notifications = api.client.get(
        "/api/notifications",
        headers=api.headers_for("landlord"),
    ).json()["notifications"]
    feedback = next(
        item
        for item in landlord_notifications
        if item["title"] == "Listing review update"
    )
    assert feedback["category"] == "listing_updates"
    assert "Please update the ownership document." in feedback["body"]

    api.client.cookies.clear()
    landlord_login = api.client.post(
        "/login",
        data={"username": "landlord", "password": "land-dev"},
        follow_redirects=False,
    )
    assert landlord_login.status_code == 303
    resubmitted = api.client.post(
        f"/landlord/listings/{listing['id']}/status",
        data={"action": "resubmit"},
        follow_redirects=False,
    )
    assert resubmitted.status_code == 303

    api.client.cookies.clear()
    admin_notifications = api.client.get(
        "/api/notifications",
        headers=api.headers_for("admin"),
    ).json()["notifications"]
    assert sum(
        item["title"] == "Listing needs review" for item in admin_notifications
    ) >= 2


def test_api_changes_requested_notification_includes_admin_reason(api, monkeypatch):
    monkeypatch.setattr(notifications_service, "_deliver", lambda _notification_id: None)
    listing = api.submit("API review feedback")

    response = api.transition(
        listing["id"],
        "request_changes",
        api.headers_for("admin"),
        reason="Please clarify the listed utilities.",
    )
    assert response.status_code == 200

    landlord_notifications = api.client.get(
        "/api/notifications",
        headers=api.headers_for("landlord"),
    ).json()["notifications"]
    feedback = next(
        item
        for item in landlord_notifications
        if item["title"] == "Listing review update"
    )
    assert "Please clarify the listed utilities." in feedback["body"]


def test_disabled_category_suppresses_its_notification(api):
    admin_headers = api.headers_for("admin")
    response = api.client.put(
        "/api/notifications/preferences",
        json={
            "messages": True,
            "listing_updates": True,
            "admin_alerts": False,
        },
        headers=admin_headers,
    )
    assert response.status_code == 200

    api.submit("No admin alert listing")
    notifications = api.client.get(
        "/api/notifications",
        headers=admin_headers,
    ).json()["notifications"]
    assert notifications == []


def test_support_requests_are_available_to_admins_only(api):
    created = api.client.post(
        "/api/notifications/support-requests",
        json={"message": "I need help with my account."},
        headers=api.headers_for("student"),
    )
    assert created.status_code == 201
    request_id = created.json()["request_id"]

    assert api.client.get(
        "/api/notifications/admin/support-requests",
        headers=api.headers_for("student"),
    ).status_code == 403
    requests = api.client.get(
        "/api/notifications/admin/support-requests",
        headers=api.headers_for("admin"),
    )
    assert requests.status_code == 200
    assert requests.json()["support_requests"][0]["message"] == (
        "I need help with my account."
    )
    admin_notifications = api.client.get(
        "/api/notifications",
        headers=api.headers_for("admin"),
    ).json()["notifications"]
    assert any(item["title"] == "Support request" for item in admin_notifications)
    assert api.client.patch(
        f"/api/notifications/admin/support-requests/{request_id}/resolve",
        headers=api.headers_for("admin"),
    ).json() == {"ok": True}


def _configured_settings():
    return SimpleNamespace(
        onesignal_app_id="app-id",
        onesignal_rest_api_key="rest-key",
        app_base_url="https://example.test",
    )


def _open_listing(api):
    listing = api.submit("Push transport test")
    admin_headers = api.headers_for("admin")
    landlord_headers = api.headers_for("landlord")
    assert api.transition(listing["id"], "verify", admin_headers).status_code == 200
    assert api.transition(listing["id"], "activate", landlord_headers).status_code == 200
    return listing


def test_push_transport_failure_does_not_break_chat_message(api, monkeypatch):
    listing = _open_listing(api)

    def fail_delivery(*_args, **_kwargs):
        raise httpx.ConnectError("onesignal unavailable")

    monkeypatch.setattr(notifications_service, "get_settings", _configured_settings)
    monkeypatch.setattr(notifications_service.httpx, "post", fail_delivery)

    response = api.client.post(
        "/api/conversations",
        json={"listing_id": listing["id"], "body": "Is it available?"},
        headers=api.headers_for("student"),
    )
    assert response.status_code == 201


def test_message_is_delivered_through_onesignal_by_external_id(api, monkeypatch):
    listing = _open_listing(api)
    calls = []

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        return httpx.Response(
            200,
            json={"id": "onesignal-notification-id"},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(notifications_service, "get_settings", _configured_settings)
    monkeypatch.setattr(notifications_service.httpx, "post", fake_post)

    response = api.client.post(
        "/api/conversations",
        json={"listing_id": listing["id"], "body": "Is it available?"},
        headers=api.headers_for("student"),
    )
    assert response.status_code == 201

    assert len(calls) == 1
    url, kwargs = calls[0]
    assert url.startswith("https://api.onesignal.com/notifications")
    assert kwargs["headers"]["Authorization"] == "Key rest-key"
    payload = kwargs["json"]
    assert payload["app_id"] == "app-id"
    assert payload["target_channel"] == "push"
    recipient_id = int(payload["include_aliases"]["external_id"][0])
    assert recipient_id == api.user_id("landlord@example.com", "land-dev")
    assert payload["url"].startswith("https://example.test/app/messages/")
    sent = notifications_service.list_notifications(recipient_id)
    assert sent[0]["sent_at"] is not None


def test_delivery_is_skipped_when_onesignal_is_not_configured(api, monkeypatch):
    listing = _open_listing(api)

    def unexpected_post(*_args, **_kwargs):
        raise AssertionError("OneSignal must not be called without credentials")

    monkeypatch.setattr(
        notifications_service,
        "get_settings",
        lambda: SimpleNamespace(
            onesignal_app_id="", onesignal_rest_api_key="", app_base_url=""
        ),
    )
    monkeypatch.setattr(notifications_service.httpx, "post", unexpected_post)

    response = api.client.post(
        "/api/conversations",
        json={"listing_id": listing["id"], "body": "Is it available?"},
        headers=api.headers_for("student"),
    )
    assert response.status_code == 201


def test_authenticated_pages_load_the_onesignal_sdk(api, monkeypatch):
    from app.routers import template_env

    monkeypatch.setitem(template_env.globals, "onesignal_app_id", lambda: "app-id")
    login = api.login("student@example.com", "stud-dev")
    assert login.status_code == 200
    user_id = login.json()["user"]["id"]
    api.client.cookies.set("access_token", login.json()["access_token"])

    page = api.client.get("/app/notifications")
    assert page.status_code == 200
    assert "OneSignalSDK.page.js" in page.text
    assert f'OneSignal.login("{user_id}")' in page.text


def test_notification_troubleshooting_page_is_linked_and_contains_steps(api):
    login = api.login("student@example.com", "stud-dev")
    api.client.cookies.set("access_token", login.json()["access_token"])

    preferences = api.client.get("/app/notifications")
    assert preferences.status_code == 200
    assert 'href="http://testserver/app/notifications/troubleshooting"' in preferences.text

    page = api.client.get("/app/notifications/troubleshooting")
    assert page.status_code == 200
    for instruction in (
        "Use Google services for push messaging",
        "turn Shields off for this site",
        "Chrome, Edge, and Firefox",
        "Change the setting to <strong>Allow</strong>",
        "Pause on this site",
        "Windows:",
        "macOS:",
    ):
        assert instruction in page.text


def test_onesignal_sdk_is_not_loaded_without_an_app_id(api, monkeypatch):
    from app.routers import template_env

    monkeypatch.setitem(template_env.globals, "onesignal_app_id", lambda: "")
    login = api.login("student@example.com", "stud-dev")
    api.client.cookies.set("access_token", login.json()["access_token"])
    page = api.client.get("/app/notifications")
    assert page.status_code == 200
    assert "OneSignalSDK.page.js" not in page.text


def test_service_worker_is_served_with_root_scope(client):
    response = client.get("/service-worker.js")
    assert response.status_code == 200
    assert response.headers["service-worker-allowed"] == "/"


