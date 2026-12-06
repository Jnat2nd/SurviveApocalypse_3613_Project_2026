from fastapi import Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.dependencies.auth import AdminDep
from app.dependencies.session import SessionDep
from app.repositories.user import UserRepository
from app.services import listings as listing_service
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
    status: str | None = None,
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
        decisions = listing_service.review_history(item["id"])
        for decision in decisions:
            if decision["admin_id"] not in landlord_cache:
                landlord_cache[decision["admin_id"]] = user_repo.get_by_id(
                    decision["admin_id"]
                )
            reviewer = landlord_cache[decision["admin_id"]]
            decision["admin_name"] = (
                reviewer.display_name or reviewer.username if reviewer else "Unknown"
            )
        rows.append(
            {
                **item,
                "ownership_documents": [
                    name
                    for name in item.get("ownership_documents", "").split(",")
                    if name
                ],
                "review_history": decisions,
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


@router.post("/admin/listings/{listing_id}/review")
async def admin_review_listing_action(
    request: Request,
    listing_id: int,
    user: AdminDep,
    decision: str = Form(...),
    reason: str = Form(""),
):
    result = listing_service.transition(
        user.id, listing_id, decision, reason=reason
    )
    if result.get("ok"):
        flash(request, f"Listing review saved: {result['listing']['status']}.", "success")
    else:
        flash(request, result.get("error", "Unable to save listing review."), "danger")
    return RedirectResponse(
        url=request.url_for("admin_listings_view"),
        status_code=303,
    )


@router.post("/admin/listings/{listing_id}/review")
async def admin_review_listing_action(
    request: Request,
    listing_id: int,
    user: AdminDep,
    decision: str = Form(...),
    reason: str = Form(""),
):
    result = listing_service.transition(
        user.id, listing_id, decision, reason=reason
    )
    if result.get("ok"):
        flash(request, f"Listing review saved: {result['listing']['status']}.", "success")
    else:
        flash(request, result.get("error", "Unable to save listing review."), "danger")
    return RedirectResponse(
        url=request.url_for("admin_listings_view"),
        status_code=303,
    )
