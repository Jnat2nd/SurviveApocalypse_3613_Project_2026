"""Participant-scoped conversations and messages."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from PIL import Image, UnidentifiedImageError
from sqlmodel import Session, or_, select

from app.database import engine
from app.models.conversation import Conversation, ConversationMessage
from app.models.listing import Listing
from app.models.user import User
from app.services import profiles, storage
from app.services.housing_auth import is_eligible_student
from app.services.lifecycle import messageable

MESSAGES_UPLOAD_DIR = Path("app/uploads/messages")
MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
ATTACHMENT_TYPES: dict[str, dict[str, str]] = {
    ".jpg": {"image/jpeg": "image"},
    ".jpeg": {"image/jpeg": "image"},
    ".png": {"image/png": "image"},
    ".webp": {"image/webp": "image"},
    ".mp4": {"video/mp4": "video"},
    ".webm": {"video/webm": "video", "audio/webm": "audio"},
    ".ogg": {"audio/ogg": "audio"},
    ".m4a": {"audio/mp4": "audio"},
    ".pdf": {"application/pdf": "document"},
    ".docx": {
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "document"
    },
}


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _user_label(user: User) -> str:
    return user.display_name or user.username


def _is_deleted_for(conversation: Conversation, user_id: int) -> bool:
    if user_id == conversation.participant_one_id:
        return conversation.participant_one_deleted_at is not None
    if user_id == conversation.participant_two_id:
        return conversation.participant_two_deleted_at is not None
    return True


def _message_visible_to(message: ConversationMessage, user_id: int) -> bool:
    return (
        message.deleted_for_everyone_at is None
        and not (
            message.sender_id == user_id
            and message.deleted_for_sender_at is not None
        )
    )

def _set_deleted_for(conversation: Conversation, user_id: int) -> bool:
    if user_id == conversation.participant_one_id:
        conversation.participant_one_deleted_at = _now()
    elif user_id == conversation.participant_two_id:
        conversation.participant_two_deleted_at = _now()
    else:
        return False
    return True


def _new_conversation(
    session: Session,
    participant_one_id: int,
    participant_two_id: int,
    listing_id: int | None,
) -> Conversation:
    conversation = Conversation(
        listing_id=listing_id,
        participant_one_id=min(participant_one_id, participant_two_id),
        participant_two_id=max(participant_one_id, participant_two_id),
        created_at=_now(),
    )
    session.add(conversation)
    session.flush()
    return conversation


def _safe_filename(filename: str) -> str:
    filename = Path(filename.replace("\\", "/")).name
    filename = re.sub(r"[\x00-\x1f\x7f]", "", filename).strip()
    return filename[:255] or "attachment"


def _valid_attachment_content(suffix: str, content: bytes) -> bool:
    if suffix in {".jpg", ".jpeg"}:
        expected_format = "JPEG"
    elif suffix == ".png":
        expected_format = "PNG"
    elif suffix == ".webp":
        expected_format = "WEBP"
    else:
        expected_format = None
    if expected_format is not None:
        try:
            with Image.open(BytesIO(content)) as image:
                if image.format != expected_format or image.width * image.height > 50_000_000:
                    return False
                image.verify()
            return True
        except (UnidentifiedImageError, OSError, ValueError):
            return False
    if suffix == ".mp4":
        return len(content) >= 12 and content[4:8] == b"ftyp"
    if suffix == ".webm":
        return content.startswith(b"\x1a\x45\xdf\xa3")
    if suffix == ".ogg":
        return content.startswith(b"OggS")
    if suffix == ".m4a":
        return len(content) >= 12 and content[4:8] == b"ftyp"
    if suffix == ".pdf":
        return content.startswith(b"%PDF-")
    if suffix == ".docx":
        try:
            with ZipFile(BytesIO(content)) as archive:
                files = set(archive.namelist())
            return {
                "[Content_Types].xml",
                "word/document.xml",
            }.issubset(files)
        except BadZipFile:
            return False
    return False


def _attachment_data(
    message: ConversationMessage,
    sender: User | None = None,
) -> dict[str, Any]:
    data = message.model_dump(exclude={"attachment_path"})
    data["attachment_url"] = (
        f"/app/messages/attachments/{message.id}"
        if message.attachment_path
        else None
    )
    if sender is not None:
        label = _user_label(sender)
        data["sender_label"] = label
        data["sender_initials"] = profiles.initials(label)
        data["sender_avatar_url"] = profiles.avatar_url(sender.profile_picture)
    return data


def _private_storage():
    store = storage.get_private_storage()
    if (
        isinstance(store, storage.LocalStorage)
        and MESSAGES_UPLOAD_DIR != storage.LOCAL_PRIVATE_DIR
    ):
        return storage.LocalStorage(MESSAGES_UPLOAD_DIR)
    return store


def _valid_attachment_key(key: str) -> bool:
    return (
        bool(key)
        and "\\" not in key
        and not key.startswith("/")
        and ".." not in key.split("/")
    )


def _store_attachment(
    filename: str,
    content_type: str,
    content: bytes,
    conversation_id: int,
) -> tuple[str, str, str] | dict[str, Any]:
    safe_name = _safe_filename(filename)
    suffix = Path(safe_name).suffix.lower()
    allowed_types = ATTACHMENT_TYPES.get(suffix)
    if allowed_types is None:
        return {
            "ok": False,
            "code": "invalid_attachment",
            "error": "Unsupported attachment type.",
        }
    normalized_type = content_type.split(";", 1)[0].strip().lower()
    if normalized_type == "application/octet-stream":
        if len(allowed_types) != 1:
            return {
                "ok": False,
                "code": "invalid_attachment",
                "error": "Attachment content type does not match its file type.",
            }
        normalized_type = next(iter(allowed_types))
    if normalized_type not in allowed_types:
        return {
            "ok": False,
            "code": "invalid_attachment",
            "error": "Attachment content type does not match its file type.",
        }
    if not content:
        return {
            "ok": False,
            "code": "invalid_attachment",
            "error": "Attachment is empty.",
        }
    if len(content) > MAX_ATTACHMENT_BYTES:
        return {
            "ok": False,
            "code": "invalid_attachment",
            "error": "Attachments must be 10 MB or smaller.",
        }
    if not _valid_attachment_content(suffix, content):
        return {
            "ok": False,
            "code": "invalid_attachment",
            "error": "The uploaded file is not a valid supported file.",
        }

    private_store = _private_storage()
    key = f"messages/{conversation_id}/{uuid4().hex}{suffix}"
    private_store.put(key, content, normalized_type)
    return key, safe_name, normalized_type


def _listing_conversation(
    session: Session,
    student_id: int,
    listing_id: int,
) -> tuple[Conversation | None, dict[str, Any] | None]:
    student = session.get(User, student_id)
    if student is None:
        return None, {"ok": False, "code": "not_found", "error": "user not found"}
    if student.role != "student":
        return None, {
            "ok": False,
            "code": "forbidden",
            "error": "students only",
        }
    if not is_eligible_student(
        {
            "role": student.role,
            "student_id": student.student_id,
            "provisional": student.provisional,
        }
    ):
        return None, {
            "ok": False,
            "code": "forbidden",
            "error": "eligible students only",
        }

    listing = session.get(Listing, listing_id)
    if listing is None or not messageable(listing.model_dump()):
        return None, {
            "ok": False,
            "code": "forbidden",
            "error": "listing not available for messaging",
        }

    participant_one_id, participant_two_id = sorted(
        (student_id, listing.landlord_id)
    )
    statement = (
        select(Conversation)
        .where(
            Conversation.participant_one_id == participant_one_id,
            Conversation.participant_two_id == participant_two_id,
            Conversation.listing_id == listing.id,
        )
        .order_by(Conversation.id.desc())
    )
    conversations = session.exec(statement).all()
    conversation = next(
        (
            item
            for item in conversations
            if not _is_deleted_for(item, student_id)
            and not _is_deleted_for(item, listing.landlord_id)
        ),
        None,
    )
    if conversation is None:
        conversation = _new_conversation(
            session,
            participant_one_id,
            participant_two_id,
            listing.id,
        )
    return conversation, None


def open_listing_conversation(
    student_id: int, listing_id: int
) -> dict[str, Any]:
    with Session(engine) as session:
        conversation, error = _listing_conversation(session, student_id, listing_id)
        if error is not None:
            return error
        session.commit()
        return {"ok": True, "conversation_id": conversation.id}


def start_conversation(
    sender_id: int,
    *,
    body: str,
    recipient_id: int | None = None,
    listing_id: int | None = None,
) -> dict[str, Any]:
    if not body.strip():
        return {"ok": False, "code": "invalid_body", "error": "body required"}
    if len(body) > 5000:
        return {
            "ok": False,
            "code": "invalid_body",
            "error": "message cannot exceed 5000 characters",
        }

    with Session(engine) as session:
        sender = session.get(User, sender_id)
        if sender is None:
            return {"ok": False, "code": "not_found", "error": "user not found"}

        listing = None
        conversation = None
        if sender.role == "student":
            if listing_id is None:
                return {
                    "ok": False,
                    "code": "forbidden",
                    "error": "students must start conversations from a visible listing",
                }
            conversation, error = _listing_conversation(
                session, sender_id, listing_id
            )
            if error is not None:
                return error
            listing = session.get(Listing, listing_id)
            recipient_id = listing.landlord_id
        elif sender.role == "admin":
            if listing_id is not None:
                return {
                    "ok": False,
                    "code": "invalid_listing",
                    "error": "admin conversations do not use listing context",
                }
            if recipient_id is None:
                return {
                    "ok": False,
                    "code": "invalid_recipient",
                    "error": "recipient_id is required",
                }
        else:
            return {
                "ok": False,
                "code": "forbidden",
                "error": "only students and admins can start conversations",
            }

        if recipient_id is None or recipient_id == sender_id:
            return {
                "ok": False,
                "code": "invalid_recipient",
                "error": "a different recipient is required",
            }
        recipient = session.get(User, recipient_id)
        if recipient is None:
            return {
                "ok": False,
                "code": "not_found",
                "error": "recipient not found",
            }
        if sender.role == "student" and recipient.role != "landlord":
            return {
                "ok": False,
                "code": "forbidden",
                "error": "students can only message the listing landlord",
            }

        participant_one_id, participant_two_id = sorted((sender_id, recipient_id))
        if conversation is None:
            existing_statement = select(Conversation).where(
                Conversation.participant_one_id == participant_one_id,
                Conversation.participant_two_id == participant_two_id,
                Conversation.listing_id == (listing.id if listing else None),
            ).order_by(Conversation.id.desc())
            existing_conversations = session.exec(existing_statement).all()
            conversation = next(
                (
                    item
                    for item in existing_conversations
                    if not _is_deleted_for(item, sender_id)
                    and not _is_deleted_for(item, recipient_id)
                ),
                None,
            )
        if conversation is None:
            conversation = _new_conversation(
                session,
                participant_one_id,
                participant_two_id,
                listing.id if listing else None,
            )

        message = ConversationMessage(
            conversation_id=conversation.id,
            sender_id=sender_id,
            body=body,
            created_at=_now(),
        )
        session.add(message)
        session.commit()
        session.refresh(conversation)
        session.refresh(message)
        return {
            "ok": True,
            "conversation_id": conversation.id,
            "message_id": message.id,
        }


def list_conversations(user_id: int) -> list[dict[str, Any]]:
    with Session(engine) as session:
        conversations = session.exec(
            select(Conversation)
            .where(
                or_(
                    Conversation.participant_one_id == user_id,
                    Conversation.participant_two_id == user_id,
                )
            )
            .order_by(Conversation.created_at.desc(), Conversation.id.desc())
        ).all()
        result = []
        changed = False
        for conversation in conversations:
            if _is_deleted_for(conversation, user_id):
                continue
            other_id = (
                conversation.participant_two_id
                if conversation.participant_one_id == user_id
                else conversation.participant_one_id
            )
            other = session.get(User, other_id)
            if other is None:
                continue
            messages = session.exec(
                select(ConversationMessage)
                .where(ConversationMessage.conversation_id == conversation.id)
                .order_by(ConversationMessage.created_at.desc(), ConversationMessage.id.desc())
            ).all()
            messages = [
                message for message in messages
                if _message_visible_to(message, user_id)
            ]

            delivered_at = _now()
            for message in messages:
                if message.sender_id != user_id and message.delivered_at is None:
                    message.delivered_at = delivered_at
                    session.add(message)
                    changed = True
            last_message = messages[0] if messages else None
            unread_count = sum(
                1
                for message in messages
                if message.sender_id != user_id and message.read_at is None
            )
            listing = (
                session.get(Listing, conversation.listing_id)
                if conversation.listing_id is not None
                else None
            )
            result.append(
                {
                    "id": conversation.id,
                    "listing_id": conversation.listing_id,
                    "listing_title": listing.title if listing else None,
                    "other_user_id": other.id,
                    "other_user_label": _user_label(other),
                    "other_user_role": other.role,
                    "other_user_initials": profiles.initials(_user_label(other)),
                    "other_user_avatar_url": profiles.avatar_url(
                        other.profile_picture
                    ),
                    "other_user_profile_picture": other.profile_picture,
                    "created_at": conversation.created_at,
                    "last_message": last_message.body if last_message else "",
                    "last_message_attachment": bool(
                        last_message and last_message.attachment_path
                    ),
                    "last_message_at": last_message.created_at if last_message else "",
                    "unread_count": unread_count,
                }
            )
        if changed:
            session.commit()
        return result


def get_conversation(user_id: int, conversation_id: int) -> dict[str, Any] | None:
    with Session(engine) as session:
        conversation = session.get(Conversation, conversation_id)
        if conversation is None or user_id not in {
            conversation.participant_one_id,
            conversation.participant_two_id,
        } or _is_deleted_for(conversation, user_id):
            return None

        other_id = (
            conversation.participant_two_id
            if conversation.participant_one_id == user_id
            else conversation.participant_one_id
        )
        other = session.get(User, other_id)
        if other is None:
            return None

        messages = session.exec(
            select(ConversationMessage)
            .where(ConversationMessage.conversation_id == conversation.id)
            .order_by(ConversationMessage.created_at, ConversationMessage.id)
        ).all()
        messages = [
            message for message in messages
            if _message_visible_to(message, user_id)
        ]
        read_at = _now()
        changed = False
        for message in messages:
            if message.sender_id != user_id:
                if message.delivered_at is None:
                    message.delivered_at = read_at
                    changed = True
                if message.read_at is None:
                    message.read_at = read_at
                    changed = True
        if changed:
            session.commit()
            for message in messages:
                session.refresh(message)

        listing = (
            session.get(Listing, conversation.listing_id)
            if conversation.listing_id is not None
            else None
        )
        viewer = session.get(User, user_id)
        message_rows = []
        for message in messages:
            sender = viewer if message.sender_id == user_id else other
            message_rows.append(_attachment_data(message, sender))
        return {
            "id": conversation.id,
            "listing_id": conversation.listing_id,
            "listing_title": listing.title if listing else None,
            "other_user_id": other.id,
            "other_user_label": _user_label(other),
            "other_user_role": other.role,
            "other_user_initials": profiles.initials(_user_label(other)),
            "other_user_avatar_url": profiles.avatar_url(other.profile_picture),
            "other_user_profile_picture": other.profile_picture,
            "created_at": conversation.created_at,
            "messages": message_rows,
        }


def list_admin_contacts(admin_id: int) -> list[dict[str, Any]]:
    with Session(engine) as session:
        users = session.exec(
            select(User).where(User.id != admin_id).order_by(User.username)
        ).all()
        return [
            {
                "id": user.id,
                "label": _user_label(user),
                "username": user.username,
                "role": user.role,
            }
            for user in users
        ]


def send_message(
    user_id: int,
    conversation_id: int,
    body: str,
    *,
    attachment: tuple[str, str, bytes] | None = None,
) -> dict[str, Any]:
    if not body.strip() and attachment is None:
        return {
            "ok": False,
            "code": "invalid_body",
            "error": "write a message or attach a file",
        }
    if len(body) > 5000:
        return {
            "ok": False,
            "code": "invalid_body",
            "error": "message cannot exceed 5000 characters",
        }
    with Session(engine) as session:
        conversation = session.get(Conversation, conversation_id)
        if conversation is None or user_id not in {
            conversation.participant_one_id,
            conversation.participant_two_id,
        } or _is_deleted_for(conversation, user_id):
            return {
                "ok": False,
                "code": "not_found",
                "error": "conversation not found",
            }
        recipient_id = (
            conversation.participant_two_id
            if conversation.participant_one_id == user_id
            else conversation.participant_one_id
        )
        if _is_deleted_for(conversation, recipient_id):
            if conversation.listing_id is not None:
                listing = session.get(Listing, conversation.listing_id)
                if (
                    listing is None
                    or recipient_id != listing.landlord_id
                    and not messageable(listing.model_dump())
                ):
                    return {
                        "ok": False,
                        "code": "forbidden",
                        "error": "listing not available for a new conversation",
                    }
            conversation = _new_conversation(
                session,
                conversation.participant_one_id,
                conversation.participant_two_id,
                conversation.listing_id,
            )
        stored_attachment = None
        if attachment is not None:
            stored_attachment = _store_attachment(*attachment, conversation.id)
            if isinstance(stored_attachment, dict):
                return stored_attachment
        message = ConversationMessage(
            conversation_id=conversation.id,
            sender_id=user_id,
            body=body,
            created_at=_now(),
            attachment_path=stored_attachment[0] if stored_attachment else None,
            attachment_name=stored_attachment[1] if stored_attachment else None,
            attachment_content_type=stored_attachment[2] if stored_attachment else None,
            attachment_size=len(attachment[2]) if attachment is not None else None,
        )
        session.add(message)
        try:
            session.commit()
        except Exception:
            if stored_attachment is not None:
                try:
                    _private_storage().delete(stored_attachment[0])
                except Exception:
                    pass
            raise
        session.refresh(message)
        return {
            "ok": True,
            "conversation_id": conversation.id,
            "message_id": message.id,
        }


def delete_conversation(user_id: int, conversation_id: int) -> bool:
    with Session(engine) as session:
        conversation = session.get(Conversation, conversation_id)
        if conversation is None or not _set_deleted_for(conversation, user_id):
            return False
        session.add(conversation)
        session.commit()
        return True


def delete_message(
    user_id: int,
    conversation_id: int,
    message_id: int,
    scope: str,
) -> dict[str, Any]:
    if scope not in {"me", "everyone"}:
        return {
            "ok": False,
            "code": "invalid_scope",
            "error": "scope must be 'me' or 'everyone'",
        }

    attachment_path = None
    with Session(engine) as session:
        message = session.get(ConversationMessage, message_id)
        conversation = session.get(Conversation, conversation_id)
        if (
            message is None
            or conversation is None
            or message.conversation_id != conversation_id
            or user_id not in {
                conversation.participant_one_id,
                conversation.participant_two_id,
            }
            or _is_deleted_for(conversation, user_id)
            or message.sender_id != user_id
            or not _message_visible_to(message, user_id)
        ):
            return {
                "ok": False,
                "code": "not_found",
                "error": "message not found",
            }

        if scope == "me":
            message.deleted_for_sender_at = _now()
        else:
            attachment_path = message.attachment_path
            message.deleted_for_everyone_at = _now()
            message.body = ""
            message.attachment_path = None
            message.attachment_name = None
            message.attachment_content_type = None
            message.attachment_size = None
        session.add(message)
        session.commit()

    if attachment_path is not None:
        if _valid_attachment_key(attachment_path):
            try:
                _private_storage().delete(attachment_path)
            except Exception:
                pass
    return {"ok": True}


def get_attachment(
    user_id: int,
    message_id: int,
) -> dict[str, Any] | None:
    with Session(engine) as session:
        message = session.get(ConversationMessage, message_id)

        if message is None or message.attachment_path is None:
            return None

        conversation = session.get(
            Conversation,
            message.conversation_id,
        )

        if (
            conversation is None
            or user_id
            not in {
                conversation.participant_one_id,
                conversation.participant_two_id,
            }
            or _is_deleted_for(conversation, user_id)
            or not _message_visible_to(message, user_id)
        ):
            return None

        stored_key = message.attachment_path
        if not _valid_attachment_key(stored_key):
            return None

        store = _private_storage()
        presigned_url = store.presigned_url(
            stored_key,
            expires=120,
            filename=message.attachment_name,
            content_type=message.attachment_content_type,
            inline=True,
        )
        if presigned_url:
            return {"url": presigned_url}

        path = store.local_path(stored_key)
        if path is None:
            return None

        return {
            "path": path,
            "filename": message.attachment_name,
            "content_type": message.attachment_content_type,
        }
