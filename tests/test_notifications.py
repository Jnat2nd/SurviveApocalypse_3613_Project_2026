from types import SimpleNamespace

import requests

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


def test_push_subscriptions_are_owned_by_the_authenticated_user(api):
    subscription = {
        "endpoint": "https://push.example.test/subscription/one",
        "keys": {"p256dh": "public-key", "auth": "auth-secret"},
    }
    student_headers = api.headers_for("student")
    response = api.client.post(
        "/api/notifications/subscriptions",
        json=subscription,
        headers=student_headers,
    )
    assert response.status_code == 201

    other_user = api.client.request(
        "DELETE",
        "/api/notifications/subscriptions",
        json=subscription,
        headers=api.headers_for("landlord"),
    )
    assert other_user.status_code == 200
    assert other_user.json()["removed"] is False

    removed = api.client.request(
        "DELETE",
        "/api/notifications/subscriptions",
        json=subscription,
        headers=student_headers,
    )
    assert removed.status_code == 200
    assert removed.json()["removed"] is True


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


def test_push_transport_failure_does_not_break_chat_message(api, monkeypatch):
    listing = api.submit("Push transport test")
    admin_headers = api.headers_for("admin")
    landlord_headers = api.headers_for("landlord")
    student_headers = api.headers_for("student")
    assert api.transition(listing["id"], "verify", admin_headers).status_code == 200
    assert api.transition(listing["id"], "activate", landlord_headers).status_code == 200

    subscription = {
        "endpoint": "https://push.example.test/subscription/failure",
        "keys": {"p256dh": "public-key", "auth": "auth-secret"},
    }
    assert api.client.post(
        "/api/notifications/subscriptions",
        json=subscription,
        headers=landlord_headers,
    ).status_code == 201

    def fail_delivery(**_kwargs):
        raise requests.ConnectionError("push endpoint unavailable")

    monkeypatch.setattr(
        notifications_service,
        "get_settings",
        lambda: SimpleNamespace(
            vapid_public_key="public",
            vapid_private_key="private",
            vapid_subject="mailto:admin@example.com",
        ),
    )
    monkeypatch.setattr(notifications_service, "webpush", fail_delivery)

    response = api.client.post(
        "/api/conversations",
        json={"listing_id": listing["id"], "body": "Is it available?"},
        headers=student_headers,
    )
    assert response.status_code == 201


def test_service_worker_is_served_with_root_scope(client):
    response = client.get("/service-worker.js")
    assert response.status_code == 200
    assert response.headers["service-worker-allowed"] == "/"


