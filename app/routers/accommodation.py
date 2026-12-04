"""Student-accommodation scenario JSON API (OpenAPI /docs)."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator

from app.dependencies.auth import ApiAdminDep, ApiUserDep
from app.services import housing_auth as auth
from app.services import listings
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


class TransitionBody(BaseModel):
    action: str = Field(
        description="verify | approve | request_changes | reject | activate | deactivate | resubmit"
    )
    reason: str = ""


class MessageBody(BaseModel):
    listing_id: int
    body: str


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


@router.post("/landlord/listings")
def submit(body: ListingBody, current_user: ApiUserDep) -> dict[str, Any]:
    return submit_listing(body, current_user)


@router.post("/listings/{listing_id}/transition")
def transition(
    listing_id: int,
    body: TransitionBody,
    current_user: ApiUserDep,
) -> dict[str, Any]:
    result = listings.transition(
        current_user.id, listing_id, body.action, reason=body.reason
    )
    if not result.get("ok"):
        code = result.get("code")
        status_code = 400
        if code == "forbidden":
            status_code = 403
        elif code == "not_found":
            status_code = 404
        elif code == "reason_required":
            status_code = 422
        raise HTTPException(status_code=status_code, detail=result.get("error"))
    return result


@router.get("/student/listings")
def browse(
    current_user: ApiUserDep,
    area: str | None = None,
    min_price: str | None = None,
    max_price: str | None = None,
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
