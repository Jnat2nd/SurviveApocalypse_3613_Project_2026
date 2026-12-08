import json

from fastapi import BackgroundTasks, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.datastructures import FormData

from app.dependencies.auth import AdminDep
from app.dependencies.session import SessionDep
from app.models.listing import Listing
from app.repositories.user import UserRepository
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
            "checklist_sections": listing_review.CHECKLIST_SECTIONS,
            "checklist_items_by_key": listing_review.CHECKLIST_ITEMS_BY_KEY,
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
    detail["ownership_documents"] = [
        name for name in listing.ownership_documents.split(",") if name
    ]
    detail["review_history"] = listing_service.review_history(listing_id)
    for decision in detail["review_history"]:
        checklist_record = json.loads(decision.get("checklist_json") or "{}")
        decision["checklist"] = checklist_record.get("statuses", {})
        decision["checklist_notes"] = checklist_record.get("notes", {})
        reviewer = user_repo.get_by_id(decision["admin_id"])
        decision["admin_name"] = (
            reviewer.display_name or reviewer.username if reviewer else "Unknown"
        )

    return templates.TemplateResponse(
        request=request,
        name="admin_listing_detail.html",
        context={
            "user": user,
            "listing": detail,
            "landlord": landlord,
            "checklist_sections": listing_review.CHECKLIST_SECTIONS,
            "checklist_items_by_key": listing_review.CHECKLIST_ITEMS_BY_KEY,
        },
    )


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
        checklist=_read_checklist(form),
        hard_fail_items=_read_conditional_hard_fails(form),
        checklist_notes=_read_checklist_notes(form),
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


def _read_checklist(form: FormData) -> dict[str, str] | None:
    statuses = {}
    for section in listing_review.CHECKLIST_SECTIONS:
        for item in section["items"]:
            selected = form.getlist(f"checklist_status_{item['key']}")
            if len(selected) != 1:
                return None
            statuses[item["key"]] = str(selected[0])
    return statuses


def _read_conditional_hard_fails(form: FormData) -> list[str]:
    return [str(value) for value in form.getlist("checklist_hard_fail")]


def _read_checklist_notes(form: FormData) -> dict[str, str]:
    notes = {}
    for section in listing_review.CHECKLIST_SECTIONS:
        for item in section["items"]:
            value = str(form.get(f"checklist_note_{item['key']}", "")).strip()
            if value:
                notes[item["key"]] = value
    return notes
