"""Listing CRUD, browse filters, messaging, and lifecycle transitions."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlmodel import Session, select

from app.database import engine
from app.models.listing import Listing
from app.models.message import Message
from app.services.housing_auth import get_user, is_eligible_student
from app.services.lifecycle import (
    ACTIONS,
    apply_action,
    fields_for_status,
    messageable,
    normalize_status,
    visible_to_students,
)

ALLOWED_AREAS = {"st_augustine", "mount_hope"}
AREA_LABELS = {
    "st_augustine": "St. Augustine",
    "mount_hope": "Mount Hope",
}
AREA_OPTIONS = [
    {"value": value, "label": label} for value, label in AREA_LABELS.items()
]
STATUS_OPTIONS = [
    {"value": "", "label": "All"},
    {"value": "pending", "label": "Pending"},
    {"value": "approved", "label": "Approved"},
    {"value": "rejected", "label": "Rejected"},
    {"value": "active", "label": "Active"},
    {"value": "inactive", "label": "Inactive"},
]
SORT_OPTIONS = {"price_asc", "price_desc"}
BROWSE_VALIDATION_CODES = {"invalid_price_range", "invalid_area", "invalid_sort"}
AMENITY_LABELS = {
    "air_conditioning": "Air Conditioning",
    "backyard": "Backyard",
    "balcony": "Balcony",
    "bike-storage": "Bike Storage",
    "desk": "Desk",
    "dishwasher": "Dishwasher",
    "ensuite": "Ensuite",
    "furnished": "Furnished",
    "garden": "Garden",
    "gym": "Gym",
    "laundry": "Laundry",
    "parking": "Parking",
    "river-view": "River View",
    "security": "Security",
    "shared-kitchen": "Shared Kitchen",
    "storage": "Storage",
    "study_area": "Study Area",
    "utilities_included": "Utilities Included",
    "wifi": "WiFi",
}
AMENITY_OPTIONS = list(AMENITY_LABELS.keys())
ALLOWED_AMENITIES = set(AMENITY_OPTIONS)
SORT_ALIASES = {
    "asc": "price_asc",
    "ascending": "price_asc",
    "desc": "price_desc",
    "descending": "price_desc",
    "price": "price_asc",
    "price_asc": "price_asc",
    "price_desc": "price_desc",
}


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _clean_optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _parse_amenities(raw: Any) -> list[str]:
    if isinstance(raw, list):
        values = raw
    else:
        values = str(raw or "").split(",")
    tokens: list[str] = []
    seen: set[str] = set()
    for value in values:
        token = str(value).strip().lower().replace(" ", "_")
        if not token or token in seen:
            continue
        seen.add(token)
        tokens.append(token)
    return tokens


def normalize_listing_amenities(raw: Any) -> str:
    tokens = _parse_amenities(raw)
    invalid_amenities = [token for token in tokens if token not in ALLOWED_AMENITIES]
    if invalid_amenities:
        raise ValueError(f"amenities must be from {AMENITY_OPTIONS}")
    return ",".join(tokens)


def _normalize_amenities(raw: Any) -> str:
    return ",".join(_parse_amenities(raw))


def _normalize_sort(value: Any) -> str | None:
    text = _clean_optional_text(value)
    if text is None:
        return None
    normalized = text.lower().replace(":", "_").replace("-", "_").replace(" ", "_")
    if normalized in {"default", "none"}:
        return None
    return SORT_ALIASES.get(normalized, normalized)


def _price_error(
    name: str,
    error_type: str,
    message: str,
    value: Any,
) -> dict[str, Any]:
    return {
        "ok": False,
        "code": "invalid_price_range",
        "error": message,
        "field": name,
        "detail": [
            {
                "type": error_type,
                "loc": ["query", name],
                "msg": message,
                "input": value,
            }
        ],
    }


def _parse_price(value: Any, name: str) -> tuple[int | None, dict[str, Any] | None]:
    text = _clean_optional_text(value)
    if text is None:
        return None, None
    try:
        parsed = int(text)
    except (TypeError, ValueError):
        return None, _price_error(
            name,
            "int_parsing",
            f"{name} must be a non-negative integer",
            value,
        )
    if parsed < 0:
        return None, _price_error(
            name,
            "greater_than_equal",
            f"{name} must be non-negative",
            value,
        )
    return parsed, None


def submit_listing(
    landlord_id: int,
    *,
    title: str,
    area: str,
    price: int,
    amenities: Any = "",
    contact_phone: str,
    contact_email: str,
    description: str = "",
    property_type: str = "",
    address: str = "",
    security_deposit: int = 0,
    utilities_included: str = "no",
    photos: str = "",
) -> dict[str, Any]:
    user = get_user(landlord_id)
    if not user or user["role"] != "landlord":
        return {"ok": False, "error": "landlords only"}
    area = str(area or "").strip().lower()
    if area not in ALLOWED_AREAS:
        return {
            "ok": False,
            "code": "invalid_area",
            "error": f"area must be one of {sorted(ALLOWED_AREAS)}",
        }
    if price <= 0:
        return {"ok": False, "error": "price must be positive"}
    try:
        amenities = normalize_listing_amenities(amenities)
    except ValueError as exc:
        return {
            "ok": False,
            "code": "invalid_amenity",
            "error": str(exc),
        }

    with Session(engine) as session:
        initial_fields = fields_for_status("pending")
        listing = Listing(
            landlord_id=landlord_id,
            title=title,
            description=description,
            area=area,
            property_type=property_type,
            address=address,
            price=price,
            security_deposit=security_deposit,
            utilities_included=utilities_included,
            amenities=amenities,
            contact_phone=contact_phone,
            contact_email=contact_email,
            photos=photos,
            **initial_fields,
            created_at=_now(),
        )
        session.add(listing)
        session.commit()
        session.refresh(listing)
        return {"ok": True, "listing": listing.model_dump()}


def transition(actor_id: int, listing_id: int, action: str) -> dict[str, Any]:
    actor = get_user(actor_id)
    if not actor:
        return {"ok": False, "code": "forbidden", "error": "unknown user"}
    if action not in ACTIONS:
        return {"ok": False, "code": "invalid_action", "error": f"action must be one of {ACTIONS}"}

    with Session(engine) as session:
        listing = session.get(Listing, listing_id)
        if listing is None:
            return {"ok": False, "code": "not_found", "error": "listing not found"}
        row = listing.model_dump()

        if action in {"verify", "approve", "reject"}:
            if actor["role"] != "admin":
                return {"ok": False, "code": "forbidden", "error": "admin only"}
        elif action in {"activate", "deactivate", "resubmit", "submit"}:
            if actor["role"] != "admin" and actor["id"] != row.get("landlord_id"):
                return {"ok": False, "code": "forbidden", "error": "owner or admin only"}
        else:
            return {"ok": False, "code": "invalid_action", "error": f"action must be one of {ACTIONS}"}

        result = apply_action(row, action)
        if not result.get("ok"):
            if "code" not in result:
                result = {**result, "code": "invalid_transition"}
            return result

        updated = result["row"]
        listing.status = updated["status"]
        listing.flag_pending = updated["flag_pending"]
        listing.flag_verified = updated["flag_verified"]
        listing.flag_active = updated["flag_active"]
        listing.flag_rejected = updated["flag_rejected"]
        session.add(listing)
        session.commit()
        session.refresh(listing)
        return {"ok": True, "listing": listing.model_dump()}


def browse_for_students(
    student_id: int,
    *,
    area: str | None = None,
    min_price: int | str | None = None,
    max_price: int | str | None = None,
    amenity: str | None = None,
    sort: str | None = None,
) -> dict[str, Any]:
    student = get_user(student_id)
    if not is_eligible_student(student):
        error = (
            "eligible students only"
            if student and student.get("role") == "student"
            else "students only"
        )
        return {"ok": False, "error": error}

    area = _clean_optional_text(area)
    if area is not None:
        area = area.lower()
        if area not in ALLOWED_AREAS:
            return {
                "ok": False,
                "code": "invalid_area",
                "error": f"area must be one of {sorted(ALLOWED_AREAS)}",
            }

    sort = _normalize_sort(sort)
    if sort is not None and sort not in SORT_OPTIONS:
        return {
            "ok": False,
            "code": "invalid_sort",
            "error": f"sort must be one of {sorted(SORT_OPTIONS)}",
        }

    min_value, error = _parse_price(min_price, "min_price")
    if error:
        return error
    max_value, error = _parse_price(max_price, "max_price")
    if error:
        return error
    if min_value is not None and max_value is not None and min_value > max_value:
        return _price_error(
            "min_price",
            "value_error",
            "min_price must not exceed max_price",
            min_price,
        )

    if isinstance(amenity, list):
        required_amenities = set(_parse_amenities(amenity))
    else:
        amenity = _clean_optional_text(amenity)
        required_amenities = set(_parse_amenities(amenity or ""))

    with Session(engine) as session:
        rows = session.exec(select(Listing).order_by(Listing.id)).all()
        items = [r.model_dump() for r in rows]

    results = []
    for item in items:
        if not visible_to_students(item):
            continue
        if area and str(item["area"]).strip().lower() != area:
            continue
        if min_value is not None and int(item["price"]) < min_value:
            continue
        if max_value is not None and int(item["price"]) > max_value:
            continue
        available_amenities = set(_parse_amenities(item["amenities"]))
        if required_amenities and not required_amenities.issubset(
            available_amenities
        ):
            continue
        results.append(item)

    if sort == "price_asc":
        results.sort(key=lambda item: (int(item["price"]), int(item.get("id") or 0)))
    elif sort == "price_desc":
        results.sort(key=lambda item: (-int(item["price"]), int(item.get("id") or 0)))
    return {"ok": True, "listings": results}


def list_all(
    *,
    status: str | None = None,
    area: str | None = None,
) -> list[dict[str, Any]]:
    with Session(engine) as session:
        stmt = select(Listing).order_by(Listing.id)
        normalized_status = normalize_status(status) if status else None
        if normalized_status:
            if normalized_status == "approved":
                stmt = stmt.where(Listing.status.in_({"approved", "verified"}))
            else:
                stmt = stmt.where(Listing.status == normalized_status)
        normalized_area = _clean_optional_text(area)
        if normalized_area:
            stmt = stmt.where(Listing.area == normalized_area.lower())
        return [r.model_dump() for r in session.exec(stmt).all()]


def send_message(student_id: int, listing_id: int, body: str) -> dict[str, Any]:
    student = get_user(student_id)
    if not is_eligible_student(student):
        error = (
            "eligible students only"
            if student and student.get("role") == "student"
            else "students only"
        )
        return {"ok": False, "error": error}
    if not body.strip():
        return {"ok": False, "error": "body required"}
    with Session(engine) as session:
        listing = session.get(Listing, listing_id)
        if listing is None:
            return {"ok": False, "error": "listing not found"}
        if not messageable(listing.model_dump()):
            return {"ok": False, "error": "listing not available for messaging"}
        message = Message(
            listing_id=listing_id,
            student_id=student_id,
            body=body,
            created_at=_now(),
        )
        session.add(message)
        session.commit()
        session.refresh(message)
        return {"ok": True, "message_id": message.id}
