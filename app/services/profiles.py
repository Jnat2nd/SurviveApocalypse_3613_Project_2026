"""Profile settings and reusable user-avatar helpers."""

from __future__ import annotations

import re
from uuid import uuid4

from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy import func
from sqlmodel import Session, select

from app.models.user import User
from app.services import storage
from app.services.images import InvalidImage, process_avatar

PROFILE_PICTURE_PREFIX = "avatars"
PROFILE_PICTURE_MAX_BYTES = 8 * 1024 * 1024
PROFILE_PICTURE_CONTENT_TYPE = "image/webp"
DISPLAY_NAME_MAX_LENGTH = 80
EMAIL_MAX_LENGTH = 254

_email_adapter = TypeAdapter(EmailStr)


class ProfileError(ValueError):
    """Raised when profile form data cannot be saved."""


def display_label(user: User) -> str:
    return (user.display_name or user.username or "").strip() or "User"


def initials(value: str | None, fallback: str = "?") -> str:
    parts = [part for part in re.split(r"[^\w']+", str(value or "").strip()) if part]
    if not parts:
        return fallback
    if len(parts) == 1:
        return parts[0][:1].upper()
    return f"{parts[0][:1]}{parts[1][:1]}".upper()


def avatar_url(key: str | None) -> str | None:
    if not key:
        return None
    if key.startswith(("http://", "https://", "/")):
        return key
    return storage.get_public_storage().public_url(key)


def save_avatar(user_id: int, data: bytes) -> str:
    try:
        processed = process_avatar(data)
    except InvalidImage as exc:
        raise ProfileError(
            "Upload a valid JPG, PNG, or WebP image up to 8 MB."
        ) from exc
    key = f"{PROFILE_PICTURE_PREFIX}/{user_id}/{uuid4().hex}.webp"
    storage.get_public_storage().put(
        key,
        processed,
        PROFILE_PICTURE_CONTENT_TYPE,
        cache_control="public, max-age=31536000, immutable",
    )
    return key


def delete_avatar(key: str | None) -> None:
    if not key or not key.startswith(f"{PROFILE_PICTURE_PREFIX}/"):
        return
    try:
        storage.get_public_storage().delete(key)
    except Exception:
        pass


def update_profile(
    session: Session,
    user: User,
    *,
    display_name: str,
    email: str,
    username: str | None = None,
    student_id: str | None = None,
    picture_data: bytes | None = None,
) -> User:
    normalized_name = " ".join((display_name or "").split())
    if not normalized_name:
        raise ProfileError("Display name is required.")
    if len(normalized_name) > DISPLAY_NAME_MAX_LENGTH:
        raise ProfileError(
            f"Display name must be {DISPLAY_NAME_MAX_LENGTH} characters or fewer."
        )

    normalized_username = user.username
    if user.role in {"student", "landlord"}:
        normalized_username = (username or "").strip()
        if not normalized_username:
            raise ProfileError("Username is required.")

        existing_username = session.exec(
            select(User).where(
                func.lower(User.username) == normalized_username.lower()
            )
        ).one_or_none()
        if existing_username is not None and existing_username.id != user.id:
            raise ProfileError("That username is already in use.")

    normalized_student_id = user.student_id
    if user.role == "student" and student_id is not None:
        normalized_student_id = student_id.strip() or None
        if normalized_student_id and (
            len(normalized_student_id) != 9
            or not normalized_student_id.isascii()
            or not normalized_student_id.isdigit()
        ):
            raise ProfileError("Student ID must contain exactly 9 digits.")
        if normalized_student_id:
            existing_student = session.exec(
                select(User).where(User.student_id == normalized_student_id)
            ).one_or_none()
            if existing_student is not None and existing_student.id != user.id:
                raise ProfileError("That Student ID is already in use.")

    normalized_email = (email or "").strip().lower()
    if len(normalized_email) > EMAIL_MAX_LENGTH:
        raise ProfileError("Enter a valid email address.")
    try:
        normalized_email = str(_email_adapter.validate_python(normalized_email)).lower()
    except ValidationError as exc:
        raise ProfileError("Enter a valid email address.") from exc

    existing = session.exec(
        select(User).where(func.lower(User.email) == normalized_email)
    ).one_or_none()
    if existing is not None and existing.id != user.id:
        raise ProfileError("That email address is already in use.")

    if picture_data == b"":
        raise ProfileError("The selected profile picture is empty.")

    previous_picture = user.profile_picture
    new_picture = None
    if picture_data is not None:
        if len(picture_data) > PROFILE_PICTURE_MAX_BYTES:
            raise ProfileError("Profile pictures must be 8 MB or smaller.")
        new_picture = save_avatar(user.id, picture_data)

    user.display_name = normalized_name
    user.email = normalized_email
    user.username = normalized_username
    user.student_id = normalized_student_id
    if new_picture:
        user.profile_picture = new_picture

    try:
        session.add(user)
        session.commit()
        session.refresh(user)
    except Exception:
        session.rollback()
        if new_picture:
            delete_avatar(new_picture)
        raise

    if new_picture:
        delete_avatar(previous_picture)
    return user
