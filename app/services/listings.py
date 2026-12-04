"""Listing CRUD, browse filters, messaging, and lifecycle transitions."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlmodel import Session, select

from app.database import engine
from app.models.listing import Listing
from app.models.message import Message
from app.models.review_decision import ReviewDecision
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
    "security_cameras": "Security Cameras",
    "shared-kitchen": "Shared Kitchen",
    "storage": "Storage",
    "study_area": "Study Area",
    "water_included": "Water Included",
    "electricity_included": "Electricity Included",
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
    ownership_documents: str = "",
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
            ownership_documents=ownership_documents,
            **initial_fields,
            created_at=_now(),
        )
        session.add(listing)
        session.commit()
        session.refresh(listing)
        return {"ok": True, "listing": listing.model_dump()}


def transition(
    actor_id: int,
    listing_id: int,
    action: str,
    reason: str = "",
) -> dict[str, Any]:
    actor = get_user(actor_id)
    if not actor:
        return {"ok": False, "code": "forbidden", "error": "unknown user"}
    if action not in ACTIONS:
        return {"ok": False, "code": "invalid_action", "error": f"action must be one of {ACTIONS}"}
    reason = str(reason or "").strip()

    with Session(engine) as session:
        listing = session.get(Listing, listing_id)
        if listing is None:
            return {"ok": False, "code": "not_found", "error": "listing not found"}
        row = listing.model_dump()

        if action in {"verify", "approve", "request_changes", "reject"}:
            if actor["role"] != "admin":
                return {"ok": False, "code": "forbidden", "error": "admin only"}
        elif action in {"activate", "deactivate", "resubmit", "submit"}:
            if actor["role"] != "admin" and actor["id"] != row.get("landlord_id"):
                return {"ok": False, "code": "forbidden", "error": "owner or admin only"}
        else:
            return {"ok": False, "code": "invalid_action", "error": f"action must be one of {ACTIONS}"}

        if action in {"request_changes", "reject"} and not reason:
            return {
                "ok": False,
                "code": "reason_required",
                "error": "a reason is required for this decision",
            }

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
        if action in {"verify", "approve", "request_changes", "reject"}:
            decision = {
                "verify": "approved",
                "approve": "approved",
                "request_changes": "changes_requested",
                "reject": "rejected",
            }[action]
            session.add(
                ReviewDecision(
                    listing_id=listing.id,
                    admin_id=actor_id,
                    decision=decision,
                    reason=reason,
                )
            )
        session.commit()
        session.refresh(listing)
        return {"ok": True, "listing": listing.model_dump()}


def revise_and_resubmit(
    landlord_id: int,
    listing_id: int,
    *,
    title: str,
    description: str,
    area: str,
    property_type: str,
    address: str,
    price: int,
    security_deposit: int,
    utilities_included: str,
    amenities: str,
    contact_phone: str,
    contact_email: str,
    photos: str | None = None,
    ownership_documents: str | None = None,
    remove_photos: list[str] | None = None,
    remove_ownership_documents: list[str] | None = None,
) -> dict[str, Any]:
    landlord = get_user(landlord_id)
    if not landlord or landlord["role"] != "landlord":
        return {"ok": False, "code": "forbidden", "error": "landlords only"}

    with Session(engine) as session:
        listing = session.get(Listing, listing_id)
        if listing is None:
            return {"ok": False, "code": "not_found", "error": "listing not found"}
        if listing.landlord_id != landlord_id:
            return {"ok": False, "code": "forbidden", "error": "owner only"}
        if normalize_status(listing.status) not in {
            "changes_requested",
            "rejected",
        }:
            return {
                "ok": False,
                "code": "invalid_transition",
                "error": "only listings with requested changes or rejection can be revised",
            }

        area = str(area or "").strip().lower()
        if area not in ALLOWED_AREAS:
            return {
                "ok": False,
                "code": "invalid_area",
                "error": f"area must be one of {sorted(ALLOWED_AREAS)}",
            }
        if price <= 0:
            return {
                "ok": False,
                "code": "invalid_price",
                "error": "price must be positive",
            }
        try:
            amenities = normalize_listing_amenities(amenities)
        except ValueError as exc:
            return {"ok": False, "code": "invalid_amenity", "error": str(exc)}

        listing.title = title
        listing.description = description
        listing.area = area
        listing.property_type = property_type
        listing.address = address
        listing.price = price
        listing.security_deposit = security_deposit
        listing.utilities_included = utilities_included
        listing.amenities = amenities
        listing.contact_phone = contact_phone
        listing.contact_email = contact_email
        if photos is not None or remove_photos:
            existing_photos = [
                name
                for name in listing.photos.split(",")
                if name and name not in (remove_photos or [])
            ]
            new_photos = [name for name in (photos or "").split(",") if name]
            listing.photos = ",".join(dict.fromkeys([*existing_photos, *new_photos]))
        if ownership_documents is not None or remove_ownership_documents:
            existing_documents = [
                name
                for name in listing.ownership_documents.split(",")
                if name and name not in (remove_ownership_documents or [])
            ]
            new_documents = [
                name for name in (ownership_documents or "").split(",") if name
            ]
            listing.ownership_documents = ",".join(
                dict.fromkeys([*existing_documents, *new_documents])
            )

        result = apply_action(listing.model_dump(), "resubmit")
        if not result.get("ok"):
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


def list_all(*, status: str | None = None) -> list[dict[str, Any]]:
    with Session(engine) as session:
        stmt = select(Listing).order_by(Listing.id)
        normalized_status = normalize_status(status) if status else None
        if normalized_status:
            if normalized_status == "approved":
                stmt = stmt.where(Listing.status.in_({"approved", "verified"}))
            elif normalized_status == "pending_review":
                stmt = stmt.where(Listing.status.in_({"pending_review", "pending"}))
            else:
                stmt = stmt.where(Listing.status == normalized_status)
        items = [r.model_dump() for r in session.exec(stmt).all()]
        for item in items:
            item["status"] = normalize_status(item["status"])
        return items


def review_history(listing_id: int) -> list[dict[str, Any]]:
    with Session(engine) as session:
        decisions = session.exec(
            select(ReviewDecision)
            .where(ReviewDecision.listing_id == listing_id)
            .order_by(ReviewDecision.timestamp, ReviewDecision.id)
        ).all()
        return [decision.model_dump() for decision in decisions]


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
