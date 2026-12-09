import json
from typing import Any

from fastapi import BackgroundTasks, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.datastructures import FormData

from app.dependencies.auth import AdminDep
from app.dependencies.session import SessionDep
from app.models.listing import Listing
from app.repositories.user import UserRepository
from app.routers.user_home import listing_photo_url
from app.services import listing_review, notifications
from app.services import listings as listing_service
from app.services.lifecycle import normalize_status
from app.utilities.flash import flash

from . import router, templates


@router.get("/admin", response_class=HTMLResponse)
async def admin_home_view(
    request: Request,
    user: AdminDep,
    db:SessionDep
):
    return templates.TemplateResponse(
        request=request, 
        name="admin.html",
        context={
            "user": user
        }
    )


@router.get("/admin/listings", response_class=HTMLResponse)
async def admin_listings_view(
    request: Request,
    user: AdminDep,
    db: SessionDep,
    status: str = "pending_review",
    area: str | None = None,
):
    selected_status = status
    user_repo = UserRepository(db)
    landlord_cache = {}
    rows = []

    for item in listing_service.list_all(status=selected_status or None, area=area):
        landlord_id = item.get("landlord_id")
        if landlord_id not in landlord_cache:
            landlord_cache[landlord_id] = user_repo.get_by_id(landlord_id)
        landlord = landlord_cache[landlord_id]
        rows.append(
            {
                **item,
                "landlord": (
                    landlord.display_name or landlord.username if landlord else "Unknown"
                ),
                "landlord_username": landlord.username if landlord else "",
            }
        )

    return templates.TemplateResponse(
        request=request,
        name="admin_listings.html",
        context={
            "user": user,
            "listings": rows,
            "status": selected_status,
            "filters": {
                "status": status or "",
                "area": area or "",
            },
            "status_options": listing_service.STATUS_OPTIONS,
            "allowed_areas": listing_service.AREA_OPTIONS,
        },
    )


@router.get(
    "/admin/listings/{listing_id}",
    response_class=HTMLResponse,
    name="admin_listing_detail_view",
)
async def admin_listing_detail_view(
    listing_id: int,
    request: Request,
    user: AdminDep,
    db: SessionDep,
):
    listing = db.get(Listing, listing_id)
    if listing is None:
        raise HTTPException(status_code=404, detail="listing not found")

    user_repo = UserRepository(db)
    landlord = user_repo.get_by_id(listing.landlord_id)
    detail = listing.model_dump()
    detail["status"] = normalize_status(listing.status)
    detail["photos"] = [
        {"name": name, "url": listing_photo_url(request, name)}
        for name in listing.photos.split(",")
        if name
    ]
    detail["review_history"] = listing_service.review_history(listing_id)
    for decision in detail["review_history"]:
        checklist_record = json.loads(decision.get("checklist_json") or "{}")
        decision["reviewed_fields"] = checklist_record.get("reviewed_fields")
        decision["legacy_checklist"] = checklist_record.get("statuses")
        reviewer = user_repo.get_by_id(decision["admin_id"])
        decision["admin_name"] = (
            reviewer.display_name or reviewer.username if reviewer else "Unknown"
        )

    detail["reviewed_fields"] = []
    if detail["status"] == "approved":
        saved_approval = next(
            (
                decision
                for decision in reversed(detail["review_history"])
                if decision["decision"] == "approved"
                and decision["reviewed_fields"] is not None
            ),
            None,
        )
        if saved_approval:
            detail["reviewed_fields"] = saved_approval["reviewed_fields"]
        else:
            detail["reviewed_fields"] = _submission_fields_with_values(
                detail, listing_review.CHECKLIST_FIELDS
            )

    return templates.TemplateResponse(
        request=request,
        name="admin_listing_detail.html",
        context={
            "user": user,
            "listing": detail,
            "landlord": landlord,
            "checklist_fields": listing_review.CHECKLIST_FIELDS,
        },
    )


def _submission_fields_with_values(
    listing: dict[str, Any], checklist_fields: list[dict[str, str]]
) -> list[str]:
    def has_value(value: object) -> bool:
        if isinstance(value, str):
            return bool(value.strip())
        if isinstance(value, (list, tuple)):
            return bool(value)
        return value is not None

    return [
        field["key"]
        for field in checklist_fields
        if has_value(listing.get(field["key"]))
    ]


@router.post("/admin/listings/{listing_id}/review")
async def admin_review_listing_action(
    request: Request,
    listing_id: int,
    user: AdminDep,
    background_tasks: BackgroundTasks,
    decision: str = Form(...),
    reason: str = Form(""),
):
    form = await request.form()
    result = listing_service.transition(
        user.id,
        listing_id,
        decision,
        reason=reason,
        reviewed_fields=_read_reviewed_fields(form),
    )
    if result.get("ok"):
        background_tasks.add_task(
            notifications.notify_listing_update,
            listing_id,
            reason,
        )
        flash(request, f"Listing review saved: {result['listing']['status']}.", "success")
    else:
        flash(request, result.get("error", "Unable to save listing review."), "danger")
    return RedirectResponse(
        url=request.url_for("admin_listing_detail_view", listing_id=listing_id),
        status_code=303,
    )


def _read_reviewed_fields(form: FormData) -> list[str]:
    reviewed_fields = []
    for field in listing_review.CHECKLIST_FIELDS:
        field_name = f"reviewed_field_{field['key']}"
        reviewed_fields.extend([field["key"]] * len(form.getlist(field_name)))
    return reviewed_fields
