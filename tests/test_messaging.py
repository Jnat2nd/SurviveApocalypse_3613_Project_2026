from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

from PIL import Image
from sqlalchemy import inspect, text
from sqlmodel import create_engine

import app.database as database_module
from app.services import messaging as messaging_service


def _active_listing(api):
    listing = api.submit("Messaging Home")
    admin = api.headers_for("admin")
    landlord = api.headers_for("landlord")
    assert api.transition(listing["id"], "verify", admin).status_code == 200
    assert api.transition(listing["id"], "activate", landlord).status_code == 200
    return listing


def test_student_and_landlord_exchange_listing_messages(api):
    listing = _active_listing(api)
    student_headers = api.headers_for("student")
    landlord_headers = api.headers_for("landlord")

    started = api.client.post(
        "/api/conversations",
        json={"listing_id": listing["id"], "body": "Is the room available?"},
        headers=student_headers,
    )
    assert started.status_code == 201
    conversation_id = started.json()["conversation_id"]
    message_id = started.json()["message_id"]

    inbox = api.client.get("/api/conversations", headers=landlord_headers)
    assert inbox.status_code == 200
    assert inbox.json()["conversations"][0]["unread_count"] == 1

    received = api.client.get(
        f"/api/conversations/{conversation_id}",
        headers=landlord_headers,
    )
    assert received.status_code == 200
    assert received.json()["conversation"]["listing_title"] == "Messaging Home"
    first_message = received.json()["conversation"]["messages"][0]
    assert first_message.get("id") == message_id, first_message
    assert first_message["read_at"] is not None

    reply = api.client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"body": "Yes, it is available."},
        headers=landlord_headers,
    )
    assert reply.status_code == 201
    student_view = api.client.get(
        f"/api/conversations/{conversation_id}",
        headers=student_headers,
    )
    assert student_view.status_code == 200
    student_login = api.login("student@example.com", "stud-dev")
    api.client.cookies.set("access_token", student_login.json()["access_token"])
    chat_page = api.client.get(f"/app/messages/{conversation_id}")
    assert chat_page.status_code == 200
    assert chat_page.text.count('id="chat-history"') == 1
    assert chat_page.text.count('id="chat-live-status"') == 1
    assert "messages-page" in chat_page.text
    assert "conversation-search" in chat_page.text
    assert "chat-composer" in chat_page.text
    assert "chat-emoji-picker" in chat_page.text
    assert 'data-emoji="😀"' in chat_page.text
    thread = student_view.json()["conversation"]
    assert f'<span class="conversation-name">{listing["title"]}</span>' in chat_page.text
    assert f"<h2>{listing['title']}</h2>" in chat_page.text
    assert (
        chat_page.text.index(f'<span class="conversation-name">{listing["title"]}</span>')
        < chat_page.text.index(
            f'{thread["other_user_label"]} · Landlord</span>'
        )
    )
    messages = student_view.json()["conversation"]["messages"]
    for message in messages:
        assert chat_page.text.count(f'data-message-id="{message["id"]}"') == 1
    assert [message["body"] for message in messages] == [
        "Is the room available?",
        "Yes, it is available.",
    ]

    assert messages[-1]["read_at"] is not None

    assert "Delete for me" in chat_page.text
    assert "Delete for everyone" in chat_page.text
    assert (
        f"/app/messages/{conversation_id}/messages/{messages[0]['id']}/delete"
        in chat_page.text
    )
    assert (
        f"/app/messages/{conversation_id}/messages/{messages[1]['id']}/delete"
        not in chat_page.text
    )
    assert messages[-1]["read_at"] is not None


def test_sender_can_delete_a_message_for_themselves_only(api):
    listing = _active_listing(api)
    started = api.client.post(
        "/api/conversations",
        json={"listing_id": listing["id"], "body": "Keep this for the recipient"},
        headers=api.headers_for("student"),
    )
    conversation_id = started.json()["conversation_id"]
    message_id = started.json()["message_id"]
    student_id = api.user_id("student@example.com", "stud-dev")
    landlord_id = api.user_id("landlord@example.com", "land-dev")

    unauthorized = messaging_service.delete_message(
        landlord_id, conversation_id, message_id, "everyone"
    )
    assert unauthorized["code"] == "not_found"

    deleted = messaging_service.delete_message(
        student_id, conversation_id, message_id, "me"
    )
    assert deleted == {"ok": True}
    assert messaging_service.get_conversation(student_id, conversation_id)["messages"] == []
    recipient_messages = messaging_service.get_conversation(
        landlord_id, conversation_id
    )["messages"]
    assert [message["body"] for message in recipient_messages] == [
        "Keep this for the recipient"
    ]
    assert messaging_service.list_conversations(student_id)[0]["last_message"] == ""
    assert messaging_service.list_conversations(landlord_id)[0]["last_message"] == (
        "Keep this for the recipient"
    )


def test_sender_can_delete_a_message_for_everyone_through_the_web_route(api):
    listing = _active_listing(api)
    started = api.client.post(
        "/api/conversations",
        json={"listing_id": listing["id"], "body": "Remove this for both users"},
        headers=api.headers_for("student"),
    )
    conversation_id = started.json()["conversation_id"]
    message_id = started.json()["message_id"]
    student_login = api.login("student@example.com", "stud-dev")
    api.client.cookies.set("access_token", student_login.json()["access_token"])

    deleted = api.client.post(
        f"/app/messages/{conversation_id}/messages/{message_id}/delete",
        data={"scope": "everyone"},
    )

    assert deleted.status_code == 200
    assert deleted.json() == {"ok": True}
    student_id = api.user_id("student@example.com", "stud-dev")
    landlord_id = api.user_id("landlord@example.com", "land-dev")
    assert messaging_service.get_conversation(student_id, conversation_id)["messages"] == []
    assert messaging_service.get_conversation(landlord_id, conversation_id)["messages"] == []


def test_delete_for_everyone_removes_message_attachment(api, tmp_path, monkeypatch):
    monkeypatch.setattr(messaging_service, "MESSAGES_UPLOAD_DIR", tmp_path)
    listing = _active_listing(api)
    started = api.client.post(
        "/api/conversations",
        json={"listing_id": listing["id"], "body": "Initial message"},
        headers=api.headers_for("student"),
    )
    conversation_id = started.json()["conversation_id"]
    student_id = api.user_id("student@example.com", "stud-dev")
    landlord_id = api.user_id("landlord@example.com", "land-dev")
    attachment_message = messaging_service.send_message(
        student_id,
        conversation_id,
        "",
        attachment=(
            "voice-note.webm",
            "audio/webm",
            b"\x1a\x45\xdf\xa3voice-note-audio",
        ),
    )
    attachment_path = next(path for path in tmp_path.rglob("*") if path.is_file())

    deleted = messaging_service.delete_message(
        student_id,
        conversation_id,
        attachment_message["message_id"],
        "everyone",
    )

    assert deleted == {"ok": True}
    assert not attachment_path.exists()
    assert messaging_service.get_attachment(
        landlord_id, attachment_message["message_id"]
    ) is None
    student_messages = messaging_service.get_conversation(
        student_id, conversation_id
    )["messages"]
    assert len(student_messages) == 1
    assert student_messages[0]["body"] == "Initial message"
    landlord_messages = messaging_service.get_conversation(
        landlord_id, conversation_id
    )["messages"]
    assert len(landlord_messages) == 1
    assert landlord_messages[0]["body"] == "Initial message"


def test_message_attachment_uses_private_storage_provider(api, monkeypatch):
    class FakePrivateStorage:
        def __init__(self):
            self.puts = []
            self.deleted = []

        def put(self, key, data, content_type, cache_control=None):
            self.puts.append((key, data, content_type))

        def delete(self, key):
            self.deleted.append(key)

        def presigned_url(
            self,
            key,
            *,
            expires=120,
            filename=None,
            content_type=None,
            inline=True,
            **kwargs,
        ):
            assert key.startswith("messages/")
            assert expires == 120
            assert filename == "floor-plan.pdf"
            assert content_type == "application/pdf"
            assert inline is True
            return f"https://private.example/{key}?expires={expires}"

        def local_path(self, key):
            return None

    fake_store = FakePrivateStorage()
    monkeypatch.setattr(
        messaging_service.storage,
        "get_private_storage",
        lambda: fake_store,
    )

    listing = _active_listing(api)
    started = api.client.post(
        "/api/conversations",
        json={"listing_id": listing["id"], "body": "Hello"},
        headers=api.headers_for("student"),
    )
    conversation_id = started.json()["conversation_id"]
    student_id = api.user_id("student@example.com", "stud-dev")
    sent = messaging_service.send_message(
        student_id,
        conversation_id,
        "",
        attachment=("floor-plan.pdf", "application/pdf", b"%PDF-fake"),
    )

    assert len(fake_store.puts) == 1
    key, data, content_type = fake_store.puts[0]
    assert key.startswith(f"messages/{conversation_id}/")
    assert data == b"%PDF-fake"
    assert content_type == "application/pdf"

    student_login = api.login("student@example.com", "stud-dev")
    api.client.cookies.set(
        "access_token",
        student_login.json()["access_token"],
    )
    download = api.client.get(
        f"/app/messages/attachments/{sent['message_id']}",
        follow_redirects=False,
    )
    assert download.status_code == 303
    assert download.headers["location"].startswith("https://private.example/messages/")

    deleted = messaging_service.delete_message(
        student_id,
        conversation_id,
        sent["message_id"],
        "everyone",
    )
    assert deleted == {"ok": True}
    assert fake_store.deleted == [key]


def test_live_thread_updates_are_rendered_for_participants_only(api):
    listing = _active_listing(api)
    started = api.client.post(
        "/api/conversations",
        json={"listing_id": listing["id"], "body": "A message for live updates"},
        headers=api.headers_for("student"),
    )
    assert started.status_code == 201
    conversation_id = started.json()["conversation_id"]
    message_id = started.json()["message_id"]

    landlord_login = api.login("landlord@example.com", "land-dev")
    api.client.cookies.set("access_token", landlord_login.json()["access_token"])
    updates = api.client.get(f"/app/messages/{conversation_id}/updates")

    assert updates.status_code == 200
    assert f'data-message-id="{message_id}"' in updates.text
    assert "A message for live updates" in updates.text

    outsider_login = api.login("landlord2@example.com", "land-dev")
    api.client.cookies.set("access_token", outsider_login.json()["access_token"])
    outsider_updates = api.client.get(f"/app/messages/{conversation_id}/updates")
    assert outsider_updates.status_code == 404


def test_conversation_access_is_limited_to_participants(api):
    listing = _active_listing(api)
    started = api.client.post(
        "/api/conversations",
        json={"listing_id": listing["id"], "body": "Hello"},
        headers=api.headers_for("student"),
    )
    conversation_id = started.json()["conversation_id"]

    outsider = api.client.get(
        f"/api/conversations/{conversation_id}",
        headers=api.headers_for("landlord2"),
    )
    assert outsider.status_code == 404

    outsider_reply = api.client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"body": "Not my conversation"},
        headers=api.headers_for("landlord2"),
    )
    assert outsider_reply.status_code == 404


def test_deleting_conversation_hides_it_only_for_deleting_participant(api):
    listing = _active_listing(api)
    student_headers = api.headers_for("student")
    landlord_headers = api.headers_for("landlord")
    started = api.client.post(
        "/api/conversations",
        json={"listing_id": listing["id"], "body": "Is it available?"},
        headers=student_headers,
    )
    conversation_id = started.json()["conversation_id"]

    deleted = api.client.delete(
        f"/api/conversations/{conversation_id}",
        headers=student_headers,
    )
    assert deleted.status_code == 200
    assert deleted.json() == {"ok": True}
    assert api.client.get(
        f"/api/conversations/{conversation_id}",
        headers=student_headers,
    ).status_code == 404
    assert api.client.get(
        f"/api/conversations/{conversation_id}",
        headers=landlord_headers,
    ).status_code == 200
    assert api.client.get(
        "/api/conversations",
        headers=student_headers,
    ).json()["conversations"] == []
    assert len(
        api.client.get(
            "/api/conversations",
            headers=landlord_headers,
        ).json()["conversations"]
    ) == 1

    reply = api.client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"body": "Yes, it is still available."},
        headers=landlord_headers,
    )
    assert reply.status_code == 201
    new_conversation_id = reply.json()["conversation_id"]
    assert new_conversation_id != conversation_id
    student_inbox = api.client.get(
        "/api/conversations",
        headers=student_headers,
    ).json()["conversations"]
    assert [item["id"] for item in student_inbox] == [new_conversation_id]

    new_thread = api.client.get(
        f"/api/conversations/{new_conversation_id}",
        headers=student_headers,
    ).json()["conversation"]
    assert [message["body"] for message in new_thread["messages"]] == [
        "Yes, it is still available."
    ]
    old_thread = api.client.get(
        f"/api/conversations/{conversation_id}",
        headers=landlord_headers,
    ).json()["conversation"]
    assert [message["body"] for message in old_thread["messages"]] == [
        "Is it available?"
    ]


def test_deleted_student_thread_is_not_resurrected_for_inactive_listing(api):
    listing = _active_listing(api)
    student_headers = api.headers_for("student")
    landlord_headers = api.headers_for("landlord")
    started = api.client.post(
        "/api/conversations",
        json={"listing_id": listing["id"], "body": "Is it available?"},
        headers=student_headers,
    )
    conversation_id = started.json()["conversation_id"]
    assert api.client.delete(
        f"/api/conversations/{conversation_id}",
        headers=student_headers,
    ).status_code == 200

    deactivated = api.transition(
        listing["id"], "deactivate", landlord_headers
    )
    assert deactivated.status_code == 200
    reply = api.client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"body": "The listing is now inactive."},
        headers=landlord_headers,
    )
    assert reply.status_code == 403
    assert api.client.get(
        "/api/conversations",
        headers=student_headers,
    ).json()["conversations"] == []


def test_student_can_start_fresh_thread_after_deleting_visible_listing_chat(api):
    listing = _active_listing(api)
    student_headers = api.headers_for("student")
    first = api.client.post(
        "/api/conversations",
        json={"listing_id": listing["id"], "body": "Hello"},
        headers=student_headers,
    )
    old_conversation_id = first.json()["conversation_id"]
    assert api.client.delete(
        f"/api/conversations/{old_conversation_id}",
        headers=student_headers,
    ).status_code == 200

    restarted = api.client.post(
        "/api/conversations",
        json={"listing_id": listing["id"], "body": "I have another question."},
        headers=student_headers,
    )
    assert restarted.status_code == 201
    assert restarted.json()["conversation_id"] != old_conversation_id
    assert [
        item["id"]
        for item in api.client.get(
            "/api/conversations",
            headers=student_headers,
        ).json()["conversations"]
    ] == [restarted.json()["conversation_id"]]


def test_messages_inbox_offers_participant_specific_delete(api):
    listing = _active_listing(api)
    started = api.client.post(
        "/api/conversations",
        json={"listing_id": listing["id"], "body": "Hello"},
        headers=api.headers_for("student"),
    )
    login = api.login("student@example.com", "stud-dev")
    api.client.cookies.set("access_token", login.json()["access_token"])

    inbox = api.client.get("/app/messages")
    assert inbox.status_code == 200
    assert "Delete conversation" in inbox.text
    response = api.client.post(
        f"/app/messages/{started.json()['conversation_id']}/delete",
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith("/app/messages")


def test_students_cannot_start_threads_about_non_visible_listings(api):
    listing = api.submit("Pending Messaging Home")
    response = api.client.post(
        "/api/conversations",
        json={"listing_id": listing["id"], "body": "Hello"},
        headers=api.headers_for("student"),
    )
    assert response.status_code == 403


def test_landlords_cannot_start_conversations_and_admin_can(api):
    landlord_response = api.client.post(
        "/api/conversations",
        json={
            "recipient_id": api.user_id("student@example.com", "stud-dev"),
            "body": "Hello",
        },
        headers=api.headers_for("landlord"),
    )
    assert landlord_response.status_code == 403

    student_id = api.user_id("student@example.com", "stud-dev")
    admin_response = api.client.post(
        "/api/conversations",
        json={"recipient_id": student_id, "body": "Can I help?"},
        headers=api.headers_for("admin"),
    )
    assert admin_response.status_code == 201
    conversation_id = admin_response.json()["conversation_id"]
    student_view = api.client.get(
        f"/api/conversations/{conversation_id}",
        headers=api.headers_for("student"),
    )
    assert student_view.status_code == 200


def test_student_listing_page_can_start_a_thread(api):
    listing = _active_listing(api)
    login = api.login("student@example.com", "stud-dev")
    api.client.cookies.set("access_token", login.json()["access_token"])

    detail = api.client.get(f"/app/listings/{listing['id']}")
    assert detail.status_code == 200
    assert "Message landlord" not in detail.text
    assert "listing-message" not in detail.text
    assert ">Message</button>" in detail.text
    assert f"/app/messages/listings/{listing['id']}/start" in detail.text

    chat_room = api.client.post(
        f"/app/messages/listings/{listing['id']}/start",
        follow_redirects=True,
    )
    assert chat_room.status_code == 200
    assert listing["title"] in chat_room.text
    assert "Write a message" in chat_room.text

    thread_page = api.client.post(
        "/app/messages/start",
        data={"listing_id": listing["id"], "body": "Could I view the room?"},
    )
    assert thread_page.status_code == 200
    assert "Could I view the room?" in thread_page.text
    assert "Messages" in thread_page.text


def test_listing_card_message_button_opens_listing_chat_room(api):
    listing = _active_listing(api)
    login = api.login("student@example.com", "stud-dev")
    api.client.cookies.set("access_token", login.json()["access_token"])

    listings_page = api.client.get("/app/listings")
    assert listings_page.status_code == 200
    assert "Message" in listings_page.text
    assert f"/app/messages/listings/{listing['id']}/start" in listings_page.text

    chat_room = api.client.post(
        f"/app/messages/listings/{listing['id']}/start",
        follow_redirects=True,
    )
    assert chat_room.status_code == 200
    assert listing["title"] in chat_room.text
    assert "Write a message" in chat_room.text
    assert "Say hello to" in chat_room.text

    reopened = api.client.post(
        f"/app/messages/listings/{listing['id']}/start",
        follow_redirects=True,
    )
    assert reopened.status_code == 200
    inbox = api.client.get("/api/conversations", headers=api.headers_for("student"))
    assert len(inbox.json()["conversations"]) == 1


def test_admin_inbox_can_start_a_private_thread(api):
    login = api.login("admin@example.com", "admin-dev")
    api.client.cookies.set("access_token", login.json()["access_token"])

    inbox = api.client.get("/app/messages")
    assert inbox.status_code == 200
    assert "Start a conversation" in inbox.text
    assert "Registered Student" in inbox.text
    assert "Search conversations" in inbox.text
    assert "Recent conversations" in inbox.text


def test_message_delivery_and_read_receipts_advance_by_recipient_activity(api):
    listing = _active_listing(api)
    started = api.client.post(
        "/api/conversations",
        json={"listing_id": listing["id"], "body": "Hello"},
        headers=api.headers_for("student"),
    )
    conversation_id = started.json()["conversation_id"]

    student_login = api.login("student@example.com", "stud-dev")
    api.client.cookies.set("access_token", student_login.json()["access_token"])
    sent_page = api.client.get(f"/app/messages/{conversation_id}")
    assert "✓ Sent" in sent_page.text

    landlord_inbox = api.client.get(
        "/api/conversations",
        headers=api.headers_for("landlord"),
    )
    assert landlord_inbox.status_code == 200
    api.client.cookies.set(
        "access_token",
        api.login("student@example.com", "stud-dev").json()["access_token"],
    )
    delivered_page = api.client.get(f"/app/messages/{conversation_id}")
    assert "✓✓ Delivered" in delivered_page.text

    landlord_login = api.login("landlord@example.com", "land-dev")
    api.client.cookies.set("access_token", landlord_login.json()["access_token"])
    read_page = api.client.get(f"/app/messages/{conversation_id}")
    assert read_page.status_code == 200

    api.client.cookies.set(
        "access_token",
        api.login("student@example.com", "stud-dev").json()["access_token"],
    )
    read_receipt_page = api.client.get(f"/app/messages/{conversation_id}")
    assert "✓✓ Read" in read_receipt_page.text


def test_image_video_and_document_attachments_are_private_and_rendered(
    api,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(messaging_service, "MESSAGES_UPLOAD_DIR", tmp_path)
    listing = _active_listing(api)
    started = api.client.post(
        "/api/conversations",
        json={"listing_id": listing["id"], "body": "Hello"},
        headers=api.headers_for("student"),
    )
    conversation_id = started.json()["conversation_id"]
    student_login = api.login("student@example.com", "stud-dev")
    api.client.cookies.set("access_token", student_login.json()["access_token"])

    image = BytesIO()
    Image.new("RGB", (2, 2), color="green").save(image, format="PNG")
    image_send = api.client.post(
        f"/app/messages/{conversation_id}/send",
        data={"body": "Here is a photo"},
        files={"attachment": ("room.png", image.getvalue(), "image/png")},
        follow_redirects=True,
    )
    assert image_send.status_code == 200
    assert '<img src="/app/messages/attachments/' in image_send.text
    assert 'alt="room.png"' in image_send.text

    video_send = api.client.post(
        f"/app/messages/{conversation_id}/send",
        data={"body": ""},
        files={
            "attachment": (
                "tour.mp4",
                b"\x00\x00\x00\x18ftypisomfake-video",
                "video/mp4",
            )
        },
        follow_redirects=True,
    )
    assert video_send.status_code == 200
    assert "<video controls" in video_send.text

    document = BytesIO()
    with ZipFile(document, "w", ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", "<document/>")
    document_send = api.client.post(
        f"/app/messages/{conversation_id}/send",
        data={"body": "Floor plan"},
        files={
            "attachment": (
                "floor-plan.docx",
                document.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        follow_redirects=True,
    )
    assert document_send.status_code == 200
    assert "floor-plan.docx" in document_send.text

    attachment_path = document_send.text.rsplit("/app/messages/attachments/", 1)[1]
    attachment_filename = attachment_path.split('"', 1)[0]
    attachment_url = f"/app/messages/attachments/{attachment_filename}"
    download = api.client.get(attachment_url)
    assert download.status_code == 200
    assert download.content == document.getvalue()

    api.client.cookies.set(
        "access_token",
        api.login("landlord2@example.com", "land-dev").json()["access_token"],
    )
    forbidden_download = api.client.get(attachment_url)
    assert forbidden_download.status_code == 404


def test_voice_note_recording_controls_and_audio_messages(api, tmp_path, monkeypatch):
    monkeypatch.setattr(messaging_service, "MESSAGES_UPLOAD_DIR", tmp_path)
    listing = _active_listing(api)
    started = api.client.post(
        "/api/conversations",
        json={"listing_id": listing["id"], "body": "Hello"},
        headers=api.headers_for("student"),
    )
    conversation_id = started.json()["conversation_id"]
    student_login = api.login("student@example.com", "stud-dev")
    api.client.cookies.set("access_token", student_login.json()["access_token"])

    chat_page = api.client.get(f"/app/messages/{conversation_id}")
    assert chat_page.status_code == 200
    assert 'id="voice-record-button"' in chat_page.text
    assert 'id="voice-stop-button"' in chat_page.text
    assert "getUserMedia" in chat_page.text
    assert "voice-note-preview" in chat_page.text

    voice_send = api.client.post(
        f"/app/messages/{conversation_id}/send",
        data={"body": ""},
        files={
            "attachment": (
                "voice-note.webm",
                b"\x1a\x45\xdf\xa3voice-note-audio",
                "audio/webm;codecs=opus",
            )
        },
        follow_redirects=True,
    )
    assert voice_send.status_code == 200
    assert "<audio controls" in voice_send.text
    assert "voice-note.webm" not in voice_send.text

    attachment_path = voice_send.text.rsplit("/app/messages/attachments/", 1)[1]
    attachment_filename = attachment_path.split('"', 1)[0]
    download = api.client.get(f"/app/messages/attachments/{attachment_filename}")
    assert download.status_code == 200
    assert download.headers["content-type"] == "audio/webm"
    assert download.headers["content-disposition"].startswith("inline;")
    assert download.content.startswith(b"\x1a\x45\xdf\xa3")


def test_invalid_attachment_is_rejected(api, tmp_path, monkeypatch):
    monkeypatch.setattr(messaging_service, "MESSAGES_UPLOAD_DIR", tmp_path)
    listing = _active_listing(api)
    started = api.client.post(
        "/api/conversations",
        json={"listing_id": listing["id"], "body": "Hello"},
        headers=api.headers_for("student"),
    )
    result = messaging_service.send_message(
        api.user_id("student@example.com", "stud-dev"),
        started.json()["conversation_id"],
        "",
        attachment=("fake.png", "image/png", b"not an image"),
    )
    assert result == {
        "ok": False,
        "code": "invalid_attachment",
        "error": "The uploaded file is not a valid supported file.",
    }
    assert list(tmp_path.iterdir()) == []

    oversized = messaging_service.send_message(
        api.user_id("student@example.com", "stud-dev"),
        started.json()["conversation_id"],
        "",
        attachment=(
            "large.png",
            "image/png",
            b"x" * (messaging_service.MAX_ATTACHMENT_BYTES + 1),
        ),
    )
    assert oversized == {
        "ok": False,
        "code": "invalid_attachment",
        "error": "Attachments must be 10 MB or smaller.",
    }
    assert list(tmp_path.iterdir()) == []


def test_existing_conversation_message_table_gets_new_columns(monkeypatch):
    legacy_engine = create_engine("sqlite://")
    try:
        with legacy_engine.begin() as connection:
            connection.execute(
                text(
                    "CREATE TABLE conversationmessage ("
                    "id INTEGER PRIMARY KEY, "
                    "conversation_id INTEGER NOT NULL, "
                    "sender_id INTEGER NOT NULL, "
                    "body VARCHAR NOT NULL, "
                    "created_at VARCHAR NOT NULL, "
                    "read_at VARCHAR)"
                )
            )
        monkeypatch.setattr(database_module, "engine", legacy_engine)

        database_module._add_missing_conversation_message_columns()

        columns = {
            column["name"]
            for column in inspect(legacy_engine).get_columns("conversationmessage")
        }
        assert {
            "delivered_at",
            "deleted_for_sender_at",
            "deleted_for_everyone_at",
            "attachment_path",
            "attachment_name",
            "attachment_content_type",
            "attachment_size",
        }.issubset(columns)
    finally:
        legacy_engine.dispose()


def test_existing_conversation_table_gets_participant_delete_columns(monkeypatch):
    legacy_engine = create_engine("sqlite://")
    try:
        with legacy_engine.begin() as connection:
            connection.execute(
                text(
                    "CREATE TABLE conversation ("
                    "id INTEGER PRIMARY KEY, "
                    "listing_id INTEGER, "
                    "participant_one_id INTEGER NOT NULL, "
                    "participant_two_id INTEGER NOT NULL, "
                    "created_at VARCHAR NOT NULL)"
                )
            )
        monkeypatch.setattr(database_module, "engine", legacy_engine)

        database_module._add_missing_conversation_columns()

        columns = {
            column["name"]
            for column in inspect(legacy_engine).get_columns("conversation")
        }
        assert {
            "participant_one_deleted_at",
            "participant_two_deleted_at",
        }.issubset(columns)
    finally:
        legacy_engine.dispose()
