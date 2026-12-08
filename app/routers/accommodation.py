"""Student-accommodation scenario JSON API (OpenAPI /docs)."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel, Field, field_validator

from app.dependencies.auth import ApiAdminDep, ApiUserDep
from app.services import housing_auth as auth
from app.services import listings, messaging, notifications
from app.services.listings import normalize_listing_amenities
from app.utilities.phone import normalize_phone
from app.utilities.security import create_access_token

router = APIRouter(tags=["student-accommodation"])


class LoginBody(BaseModel):
    email: str
    password: str


class ListingBody(BaseModel):
    title: str
    description: str = ""
    area: str
    property_type: Literal[
        "house", "apartment", "studio", "room", "townhouse", "other"
    ] = "apartment"
    address: str = ""
    price: int
    security_deposit: int = 0
    utilities_included: Literal["yes", "no"] = "no"
    amenities: str | list[str] = ""

    contact_phone: str
    contact_email: str
    photos: str = ""

    @field_validator("contact_phone")
    @classmethod
    def normalize_contact_phone(cls, value: str) -> str:
        return normalize_phone(value)

    @field_validator("amenities")
    @classmethod
    def validate_amenities(cls, value: str | list[str]) -> str:
        return normalize_listing_amenities(value)


class ListingUpdateBody(BaseModel):
    title: str | None = None
    description: str | None = None
    area: str | None = None
    property_type: str | None = None
    address: str | None = None
    price: int | None = None
    security_deposit: int | None = None
    utilities_included: str | None = None
    amenities: str | list[str] | None = None
    contact_phone: str | None = None
    contact_email: str | None = None
    photos: str | None = None


class TransitionBody(BaseModel):
    action: str = Field(
        description="verify | approve | request_changes | reject | activate | deactivate | resubmit"
    )
    reason: str = ""
    checklist: dict[str, str] | None = None
    hard_fail_items: list[str] = Field(default_factory=list)
    checklist_notes: dict[str, str] = Field(default_factory=dict)


class MessageBody(BaseModel):
    listing_id: int
    body: str


class ConversationStartBody(BaseModel):
    body: str = Field(min_length=1, max_length=5000)
    recipient_id: int | None = None
    listing_id: int | None = None


class ConversationMessageBody(BaseModel):
    body: str = Field(min_length=1, max_length=5000)


@router.post("/auth/login")
def login(body: LoginBody) -> dict[str, Any]:
    user = auth.login(body.email, body.password)
    if not user:
        raise HTTPException(status_code=401, detail="invalid credentials")
    access_token = create_access_token(
        data={"sub": str(user["id"]), "role": user.get("role", "")}
    )
    return {"user": user, "access_token": access_token, "token_type": "bearer"}


def submit_listing(
    body: ListingBody,
    current_user: ApiUserDep,
    *,
    ownership_documents: str = "",
) -> dict[str, Any]:
    result = listings.submit_listing(
        current_user.id,
        title=body.title,
        description=body.description,
        area=body.area,
        property_type=body.property_type,
        address=body.address,
        price=body.price,
        security_deposit=body.security_deposit,
        utilities_included=body.utilities_included,
        amenities=body.amenities,
        contact_phone=body.contact_phone,
        contact_email=body.contact_email,
        photos=body.photos,
        ownership_documents=ownership_documents,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


def submit(body: ListingBody, current_user: ApiUserDep) -> dict[str, Any]:
    return submit_listing(body, current_user)


@router.post("/landlord/listings")
def submit_listing_api(
    body: ListingBody,
    current_user: ApiUserDep,
    background_tasks: BackgroundTasks,
) -> dict[str, Any]:
    result = submit(body, current_user)
    if result.get("ok"):
        background_tasks.add_task(
            notifications.notify_new_listing,
            result["listing"]["id"],
        )
    return result


@router.get("/landlord/listings")
def landlord_list(current_user: ApiUserDep) -> dict[str, Any]:
    result = listings.list_for_landlord(current_user.id)
    if not result.get("ok"):
        raise HTTPException(status_code=403, detail=result.get("error"))
    return result


@router.get("/landlord/listings/{listing_id}")
def landlord_detail(listing_id: int, current_user: ApiUserDep) -> dict[str, Any]:
    result = listings.get_landlord_listing(current_user.id, listing_id)
    if not result.get("ok"):
        code = result.get("code")
        raise HTTPException(
            status_code=404 if code == "not_found" else 403,
            detail=result.get("error"),
        )
    return result


@router.put("/landlord/listings/{listing_id}")
@router.patch("/landlord/listings/{listing_id}")
def landlord_update(
    listing_id: int,
    body: ListingUpdateBody,
    current_user: ApiUserDep,
) -> dict[str, Any]:
    current = listings.get_landlord_listing(current_user.id, listing_id)
    if not current.get("ok"):
        code = current.get("code")
        raise HTTPException(
            status_code=404 if code == "not_found" else 403,
            detail=current.get("error"),
        )
    existing = current["listing"]
    result = listings.update_listing(
        current_user.id,
        listing_id,
        title=body.title if body.title is not None else existing["title"],
        description=body.description if body.description is not None else existing.get("description", ""),
        area=body.area if body.area is not None else existing["area"],
        property_type=body.property_type if body.property_type is not None else existing.get("property_type", ""),
        address=body.address if body.address is not None else existing.get("address", ""),
        price=body.price if body.price is not None else existing["price"],
        security_deposit=body.security_deposit if body.security_deposit is not None else existing.get("security_deposit", 0),
        utilities_included=body.utilities_included if body.utilities_included is not None else existing.get("utilities_included", "no"),
        amenities=body.amenities if body.amenities is not None else existing.get("amenities", ""),
        contact_phone=body.contact_phone if body.contact_phone is not None else existing["contact_phone"],
        contact_email=body.contact_email if body.contact_email is not None else existing["contact_email"],
        photos=body.photos if body.photos is not None else existing.get("photos", ""),
    )
    if not result.get("ok"):
        code = result.get("code")
        status_code = 404 if code == "not_found" else 403 if code == "forbidden" else 400
        raise HTTPException(status_code=status_code, detail=result.get("error"))
    return result


@router.delete("/landlord/listings/{listing_id}")
def landlord_delete(listing_id: int, current_user: ApiUserDep) -> dict[str, Any]:
    result = listings.delete_listing(current_user.id, listing_id)
    if not result.get("ok"):
        code = result.get("code")
        raise HTTPException(
            status_code=404 if code == "not_found" else 403,
            detail=result.get("error"),
        )
    return result


@router.post("/listings/{listing_id}/transition")
def transition(
    listing_id: int,
    body: TransitionBody,
    current_user: ApiUserDep,
    background_tasks: BackgroundTasks,
) -> dict[str, Any]:
    result = listings.transition(
        current_user.id,
        listing_id,
        body.action,
        reason=body.reason,
        checklist=body.checklist,
        hard_fail_items=body.hard_fail_items,
        checklist_notes=body.checklist_notes,
    )
    if not result.get("ok"):
        code = result.get("code")
        status_code = 400
        if code == "forbidden":
            status_code = 403
        elif code == "not_found":
            status_code = 404
        elif code == "reason_required" or code in {
            "checklist_required",
            "invalid_checklist",
            "checklist_outcome_mismatch",
        }:
            status_code = 422
        raise HTTPException(status_code=status_code, detail=result.get("error"))
    if body.action in {"verify", "approve", "request_changes", "reject"}:
        background_tasks.add_task(
            notifications.notify_listing_update,
            listing_id,
            body.reason,
        )
    elif body.action == "resubmit":
        background_tasks.add_task(notifications.notify_new_listing, listing_id)
    return result


@router.get("/listings/{listing_id}/status-history")
def listing_status_history(
    listing_id: int,
    current_user: ApiUserDep,
) -> dict[str, Any]:
    result = listings.status_history(current_user.id, listing_id)
    if not result.get("ok"):
        code = result.get("code")
        raise HTTPException(
            status_code=404 if code == "not_found" else 403,
            detail=result.get("error"),
        )
    return result


@router.get("/student/listings")
def browse(
    current_user: ApiUserDep,
    area: str | None = None,
    min_price: int | str | None = None,
    max_price: int | None = None,
    amenity: str | None = None,
    sort: str | None = None,
) -> dict[str, Any]:
    result = listings.browse_for_students(
        current_user.id,
        area=area,
        min_price=min_price,
        max_price=max_price,
        amenity=amenity,
        sort=sort,
    )
    if not result.get("ok"):
        status_code = (
            422
            if result.get("code") in listings.BROWSE_VALIDATION_CODES
            else 403
        )
        raise HTTPException(
            status_code=status_code,
            detail=result.get("detail", result.get("error")),
        )
    return result


@router.get("/admin/listings")
def admin_list(
    _admin: ApiAdminDep,
    status: str | None = None,
) -> dict[str, Any]:
    return {"listings": listings.list_all(status=status)}


@router.post("/student/messages")
def message(body: MessageBody, current_user: ApiUserDep) -> dict[str, Any]:
    result = listings.send_message(current_user.id, body.listing_id, body.body)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@router.get("/conversations")
def conversations(current_user: ApiUserDep) -> dict[str, Any]:
    return {"conversations": messaging.list_conversations(current_user.id)}


@router.post("/conversations", status_code=201)
def start_conversation(
    body: ConversationStartBody,
    current_user: ApiUserDep,
    background_tasks: BackgroundTasks,
) -> dict[str, Any]:
    result = messaging.start_conversation(
        current_user.id,
        recipient_id=body.recipient_id,
        listing_id=body.listing_id,
        body=body.body,
    )
    if not result.get("ok"):
        code = result.get("code")
        status_code = (
            403
            if code == "forbidden"
            else 404
            if code == "not_found"
            else 400
        )
        raise HTTPException(status_code=status_code, detail=result.get("error"))
    background_tasks.add_task(
        notifications.notify_new_message,
        result["conversation_id"],
        current_user.id,
    )
    return result


@router.get("/conversations/{conversation_id}")
def conversation(
    conversation_id: int,
    current_user: ApiUserDep,
) -> dict[str, Any]:
    result = messaging.get_conversation(current_user.id, conversation_id)
    if result is None:
        raise HTTPException(status_code=404, detail="conversation not found")
    return {"conversation": result}


@router.delete("/conversations/{conversation_id}")
def delete_conversation(
    conversation_id: int,
    current_user: ApiUserDep,
) -> dict[str, bool]:
    if not messaging.delete_conversation(current_user.id, conversation_id):
        raise HTTPException(status_code=404, detail="conversation not found")
    return {"ok": True}


@router.post("/conversations/{conversation_id}/messages", status_code=201)
def send_conversation_message(
    conversation_id: int,
    body: ConversationMessageBody,
    current_user: ApiUserDep,
    background_tasks: BackgroundTasks,
) -> dict[str, Any]:
    result = messaging.send_message(current_user.id, conversation_id, body.body)
    if not result.get("ok"):
        code = result.get("code")
        status_code = (
            403
            if code == "forbidden"
            else 404
            if code == "not_found"
            else 400
        )
        raise HTTPException(status_code=status_code, detail=result.get("error"))
    background_tasks.add_task(
        notifications.notify_new_message,
        result["conversation_id"],
        current_user.id,
    )
    return result
