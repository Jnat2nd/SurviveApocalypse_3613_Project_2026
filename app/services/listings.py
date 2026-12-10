"""Listing CRUD, browse filters, messaging, and lifecycle transitions."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete
from sqlmodel import Session, select

from app.database import engine
from app.models.conversation import Conversation, ConversationMessage
from app.models.listing import Listing
from app.models.listing_status_history import ListingStatusHistory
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
from app.services.listing_review import ACTION_OUTCOMES, evaluate_checklist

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
    "wifi": "WiFi",
    "parking": "Parking",
    "laundry": "Laundry",
    "furnished": "Furnished",
    "air_conditioning": "Air Conditioning",
    "backyard": "Backyard",
    "balcony": "Balcony",
    "bike-storage": "Bike Storage",
    "desk": "Desk",
    "dishwasher": "Dishwasher",
    "ensuite": "Ensuite",
    "garden": "Garden",
    "gym": "Gym",
    "river-view": "River View",
    "security": "Security",
    "security_cameras": "Security Cameras",
    "stove": "Stove",
    "shared-kitchen": "Shared Kitchen",
    "shared_bathroom": "Shared Bathroom",
    "shared_bedroom": "Shared Bedroom",
    "storage": "Storage",
    "study_area": "Study Area",
    "water_included": "Water Included",
    "electricity_included": "Electricity Included",
    "utilities_included": "Utilities Included",
    "water": "Water",
    "electricity": "Electricity",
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
CANONICAL_AREAS = {"st_augustine", "mount_hope"}


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _record_status_history(
    session: Session,
    listing_id: int,
    actor_id: int,
    action: str,
    from_status: str | None,
    to_status: str,
    reason: str = "",
) -> None:
    session.add(
        ListingStatusHistory(
            listing_id=listing_id,
            actor_id=actor_id,
            action=action,
            from_status=from_status,
            to_status=to_status,
            reason=reason,
        )
    )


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
    amenities: str | list[str],
    contact_phone: str,
    contact_email: str,
    photos: str = "",
    description: str = "",
    property_type: str = "",
    address: str = "",
    security_deposit: int = 0,
) -> dict[str, Any]:
    user = get_user(landlord_id)
    if not user or user["role"] != "landlord":
        return {"ok": False, "error": "landlords only"}
    if area not in ALLOWED_AREAS:
        return {"ok": False, "code": "invalid_area", "error": "invalid area"}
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
    normalized_amenities = amenities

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
            amenities=normalized_amenities,
            contact_phone=contact_phone,
            contact_email=contact_email,
            photos=photos,
            **initial_fields,
            created_at=_now(),
        )
        session.add(listing)
        session.flush()
        if listing.id is None:
            raise RuntimeError("listing id was not assigned after insert")
        _record_status_history(
            session,
            listing.id,
            landlord_id,
            "submit",
            None,
            normalize_status(listing.status),
        )
        session.commit()
        session.refresh(listing)
        return {"ok": True, "listing": listing.model_dump()}


def list_for_landlord(landlord_id: int) -> dict[str, Any]:
    user = get_user(landlord_id)
    if not user or user["role"] != "landlord":
        return {"ok": False, "error": "landlords only"}
    with Session(engine) as session:
        rows = session.exec(
            select(Listing)
            .where(Listing.landlord_id == landlord_id)
            .order_by(Listing.id)
        ).all()
        return {"ok": True, "listings": [row.model_dump() for row in rows]}


def get_landlord_listing(landlord_id: int, listing_id: int) -> dict[str, Any]:
    user = get_user(landlord_id)
    if not user or user["role"] != "landlord":
        return {"ok": False, "code": "forbidden", "error": "landlords only"}
    with Session(engine) as session:
        listing = session.get(Listing, listing_id)
        if listing is None:
            return {"ok": False, "code": "not_found", "error": "listing not found"}
        if listing.landlord_id != landlord_id:
            return {"ok": False, "code": "forbidden", "error": "listing does not belong to this landlord"}
        return {"ok": True, "listing": listing.model_dump()}


def update_listing(
    landlord_id: int,
    listing_id: int,
    *,
    title: str,
    area: str,
    price: int,
    amenities: str | list[str],
    contact_phone: str,
    contact_email: str,
    description: str = "",
    property_type: str = "",
    address: str = "",
    security_deposit: int = 0,
    photos: str = "",
) -> dict[str, Any]:
    ownership = get_landlord_listing(landlord_id, listing_id)
    if not ownership.get("ok"):
        return ownership
    if area not in ALLOWED_AREAS:
        return {"ok": False, "code": "invalid_area", "error": "invalid area"}
    if price <= 0:
        return {"ok": False, "code": "invalid_price", "error": "price must be positive"}
    if security_deposit is None or security_deposit == "":
        return {"ok": False, "code": "missing_security_deposit", "error": "security deposit is required"}
    if security_deposit < 0:
        return {"ok": False, "code": "invalid_deposit", "error": "security deposit cannot be negative"}
    amenity_names = amenities if isinstance(amenities, list) else _parse_amenities(amenities)
    normalized = ",".join(
        dict.fromkeys(
            str(amenity).strip().lower()
            for amenity in amenity_names
            if str(amenity).strip().lower() in ALLOWED_AMENITIES
        )
    )
    if not normalized:
        return {"ok": False, "code": "amenities_required", "error": "at least one amenity is required"}

    with Session(engine) as session:
        listing = session.get(Listing, listing_id)
        if listing is None or listing.landlord_id != landlord_id:
            return {"ok": False, "code": "forbidden", "error": "listing does not belong to this landlord"}
        previous_status = normalize_status(listing.status)
        listing_changed = any(
            (
                listing.title != title,
                listing.description != description,
                listing.area != area,
                listing.property_type != property_type,
                listing.address != address,
                listing.price != price,
                listing.security_deposit != security_deposit,
                listing.amenities != normalized,
                listing.contact_phone != contact_phone,
                listing.contact_email != contact_email,
                listing.photos != photos,
            )
        )
        listing.title = title
        listing.description = description
        listing.area = area
        listing.property_type = property_type
        listing.address = address
        listing.price = price
        listing.security_deposit = security_deposit
        listing.amenities = normalized
        listing.contact_phone = contact_phone
        listing.contact_email = contact_email
        listing.photos = photos
        if listing_changed:
            action = "landlord_edit"
            if previous_status in {
                "approved",
                "active",
                "inactive",
                "changes_requested",
                "rejected",
            }:
                pending_fields = fields_for_status("pending_review")
                listing.status = pending_fields["status"]
                listing.flag_pending = pending_fields["flag_pending"]
                listing.flag_verified = pending_fields["flag_verified"]
                listing.flag_active = pending_fields["flag_active"]
                listing.flag_rejected = pending_fields["flag_rejected"]
                if previous_status in {"changes_requested", "rejected"}:
                    action = "resubmit"
            _record_status_history(
                session,
                listing_id,
                landlord_id,
                action,
                previous_status,
                normalize_status(listing.status),
            )
        session.add(listing)
        session.commit()
        session.refresh(listing)
        return {"ok": True, "listing": listing.model_dump()}


def delete_listing(landlord_id: int, listing_id: int) -> dict[str, Any]:
    ownership = get_landlord_listing(landlord_id, listing_id)
    if not ownership.get("ok"):
        return ownership
    with Session(engine) as session:
        listing = session.get(Listing, listing_id)
        if listing is None or listing.landlord_id != landlord_id:
            return {"ok": False, "code": "forbidden", "error": "listing does not belong to this landlord"}
        conversation_ids = session.exec(
            select(Conversation.id).where(Conversation.listing_id == listing_id)
        ).all()
        if conversation_ids:
            session.execute(
                delete(ConversationMessage).where(
                    ConversationMessage.conversation_id.in_(conversation_ids)
                )
            )
            session.execute(
                delete(Conversation).where(Conversation.id.in_(conversation_ids))
            )
        session.execute(
            delete(ReviewDecision).where(ReviewDecision.listing_id == listing_id)
        )
        session.execute(
            delete(ListingStatusHistory).where(
                ListingStatusHistory.listing_id == listing_id
            )
        )
        session.execute(delete(Message).where(Message.listing_id == listing_id))
        session.delete(listing)
        session.commit()
        return {"ok": True, "listing_id": listing_id}


def transition(
    actor_id: int,
    listing_id: int,
    action: str,
    reason: str = "",
    *,
    reviewed_fields: list[str] | None = None,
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
            if actor["role"] != "admin" and (
                actor["role"] != "landlord"
                or actor["id"] != row.get("landlord_id")
            ):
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

        review_checklist = None
        if action in ACTION_OUTCOMES:
            review_checklist = evaluate_checklist(reviewed_fields, action)
            if not review_checklist.get("ok"):
                return review_checklist

        updated = result["row"]
        previous_status = normalize_status(listing.status)
        next_status = normalize_status(updated["status"])
        listing.status = updated["status"]
        listing.flag_pending = updated["flag_pending"]
        listing.flag_verified = updated["flag_verified"]
        listing.flag_active = updated["flag_active"]
        listing.flag_rejected = updated["flag_rejected"]
        if action in {"verify", "approve"}:
            listing.last_verified_at = _now()
        session.add(listing)
        if previous_status != next_status:
            _record_status_history(
                session,
                listing_id,
                actor_id,
                action,
                previous_status,
                next_status,
                reason,
            )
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
                    checklist_json=json.dumps(
                        {
                            "reviewed_fields": review_checklist["reviewed_fields"],
                            "unchecked_fields": review_checklist["unchecked_fields"],
                            "all_fields_reviewed": review_checklist[
                                "all_fields_reviewed"
                            ],
                        },
                        sort_keys=True,
                    ),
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
    amenities: str,
    contact_phone: str,
    contact_email: str,
    photos: str | None = None,
    remove_photos: list[str] | None = None,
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
        previous_status = normalize_status(listing.status)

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

        if previous_status in {"changes_requested", "rejected"}:
            result = apply_action(listing.model_dump(), "resubmit")
            if not result.get("ok"):
                return result
            next_status = normalize_status(result["row"]["status"])
            history_action = "resubmit"
        else:
            next_status = "pending_review"
            history_action = "landlord_edit"
        next_fields = fields_for_status(next_status)
        listing.status = next_fields["status"]
        listing.flag_pending = next_fields["flag_pending"]
        listing.flag_verified = next_fields["flag_verified"]
        listing.flag_active = next_fields["flag_active"]
        listing.flag_rejected = next_fields["flag_rejected"]
        session.add(listing)
        _record_status_history(
            session,
            listing_id,
            landlord_id,
            history_action,
            previous_status,
            next_status,
        )
        session.commit()
        session.refresh(listing)
        return {"ok": True, "listing": listing.model_dump()}


def browse_for_students(
    user_id: int,
    *,
    area: str | None = None,
    min_price: int | str | None = None,
    max_price: int | None = None,
    amenity: str | None = None,
    sort: str | None = None,
) -> dict[str, Any]:
    user = get_user(user_id)
    if not user or user["role"] not in {"student", "landlord", "admin"}:
        return {"ok": False, "error": "students only"}
    if user["role"] == "student" and not user.get("student_id") and not user.get("provisional"):
        return {"ok": False, "code": "ineligible_student", "error": "eligible students only"}

    area_value = str(area).strip().lower() if area is not None else ""
    if area_value and area_value not in ALLOWED_AREAS:
        return {"ok": False, "code": "invalid_area", "error": f"area must be one of {sorted(ALLOWED_AREAS)}"}

    def parse_price(value: Any, name: str) -> int | None:
        if value is None or str(value).strip() == "":
            return None
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return -1
        if parsed < 0:
            return -1
        return parsed

    minimum = parse_price(min_price, "min")
    maximum = parse_price(max_price, "max")
    if minimum == -1 or maximum == -1:
        return {"ok": False, "code": "invalid_price_range", "error": "price filters must be valid whole numbers"}
    if minimum is not None and maximum is not None and minimum > maximum:
        return {"ok": False, "code": "invalid_price_range", "error": "minimum price cannot exceed maximum price"}

    sort_value = str(sort).strip().lower() if sort is not None else ""
    if sort_value and sort_value not in {"price_asc", "price_desc", "price", "desc"}:
        return {"ok": False, "code": "invalid_sort", "error": "invalid sort"}

    with Session(engine) as session:
        rows = session.exec(select(Listing).order_by(Listing.id)).all()
        items = [r.model_dump() for r in rows]

    results = []
    for item in items:
        if not visible_to_students(item):
            continue
        if area_value and str(item["area"]).strip().lower() != area_value:
            continue
        if minimum is not None and int(item["price"]) < minimum:
            continue
        if maximum is not None and int(item["price"]) > maximum:
            continue
        selected = _parse_amenities(amenity) if amenity else []
        available = set(_parse_amenities(item["amenities"]))
        if selected and not set(selected).issubset(available):
            continue
        results.append(item)
    if sort_value in {"price_asc", "price"}:
        results.sort(key=lambda item: int(item["price"]))
    elif sort_value in {"price_desc", "desc"}:
        results.sort(key=lambda item: int(item["price"]), reverse=True)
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
            elif normalized_status == "pending_review":
                stmt = stmt.where(Listing.status.in_({"pending_review", "pending"}))
            else:
                stmt = stmt.where(Listing.status == normalized_status)
        normalized_area = _clean_optional_text(area)
        if normalized_area:
            stmt = stmt.where(Listing.area == normalized_area.lower())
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


def status_history(actor_id: int, listing_id: int) -> dict[str, Any]:
    actor = get_user(actor_id)
    if not actor:
        return {"ok": False, "code": "forbidden", "error": "unknown user"}

    with Session(engine) as session:
        listing = session.get(Listing, listing_id)
        if listing is None:
            return {"ok": False, "code": "not_found", "error": "listing not found"}
        if actor["role"] != "admin" and (
            actor["role"] != "landlord" or actor["id"] != listing.landlord_id
        ):
            return {"ok": False, "code": "forbidden", "error": "owner or admin only"}

        entries = session.exec(
            select(ListingStatusHistory)
            .where(ListingStatusHistory.listing_id == listing_id)
            .order_by(ListingStatusHistory.timestamp, ListingStatusHistory.id)
        ).all()
        return {"ok": True, "history": [entry.model_dump() for entry in entries]}


def send_message(student_id: int, listing_id: int, body: str) -> dict[str, Any]:
    student = get_user(student_id)
    if not student or student["role"] != "student":
        return {"ok": False, "error": "students only"}
    if not is_eligible_student(student):
        return {"ok": False, "error": "eligible students only"}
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
