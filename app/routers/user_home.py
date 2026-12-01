from fastapi import Query, Request, status
from fastapi.responses import HTMLResponse

from app.dependencies.auth import AuthDep
from app.dependencies.session import SessionDep
from app.services import listings as listing_service

from . import router, templates
AREA_OPTIONS = [
    {"value": "st_augustine", "label": "St. Augustine"},
    {"value": "mount_hope", "label": "Mount Hope"},
]
AREA_LABELS = {option["value"]: option["label"] for option in AREA_OPTIONS}
AMENITY_OPTIONS = [
    {"value": "wifi", "label": "WiFi"},
    {"value": "parking", "label": "Parking"},
    {"value": "laundry", "label": "Laundry"},
    {"value": "furnished", "label": "Furnished"},
    {"value": "air_conditioning", "label": "Air Conditioning"},
    {"value": "utilities_included", "label": "Utilities Included"},
    {"value": "security", "label": "Security"},
    {"value": "study_area", "label": "Study Area"},
]
AMENITY_LABELS = {option["value"]: option["label"] for option in AMENITY_OPTIONS}


def _format_area(value: str | None) -> str:
    key = str(value or "").strip().lower()
    if key in AREA_LABELS:
        return AREA_LABELS[key]
    return key.replace("_", " ").title() if key else ""


def _format_price(value: int | str | None) -> str:
    try:
        amount = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        amount = 0
    return f"TT$ {amount:,} / month"


def _format_amenities(value: str | None) -> list[str]:
    tokens = [token.strip().lower() for token in str(value or "").split(",") if token.strip()]
    labels: list[str] = []
    for token in tokens:
        labels.append(AMENITY_LABELS.get(token, token.replace("-", " ").replace("_", " ").title()))
    return labels
SORT_OPTIONS = [
    {"value": "price_asc", "label": "Price ascending"},
    {"value": "price_desc", "label": "Price descending"},
]


@router.get("/app", response_class=HTMLResponse)
async def user_home_view(
    request: Request,
    user: AuthDep,
    db:SessionDep
):
    return templates.TemplateResponse(
        request=request, 
        name="app.html",
        context={
            "user": user
        }
    )


@router.get("/app/listings", response_class=HTMLResponse)
async def student_listings_view(
    request: Request,
    user: AuthDep,
    area: str | None = None,
    min_price: str | None = None,
    max_price: str | None = None,
    amenity: list[str] | None = Query(default=None),
    sort: str | None = None,
):
    result = listing_service.browse_for_students(
        user.id,
        area=area,
        min_price=min_price,
        max_price=max_price,
        amenity=amenity,
        sort=sort,
    )
    selected_amenities = [str(value).strip().lower() for value in (amenity or []) if str(value).strip()]
    filters = {
        "area": area or "",
        "min_price": min_price or "",
        "max_price": max_price or "",
        "amenities": selected_amenities,
        "sort": sort or "",
    }
    if result.get("ok"):
        response_status = status.HTTP_200_OK
    elif result.get("code") in listing_service.BROWSE_VALIDATION_CODES:
        response_status = status.HTTP_422_UNPROCESSABLE_ENTITY
    else:
        response_status = status.HTTP_403_FORBIDDEN
    listings = [
        {
            **listing,
            "area_display": _format_area(listing.get("area")),
            "price_display": _format_price(listing.get("price")),
            "amenity_labels": _format_amenities(listing.get("amenities")),
        }
        for listing in result.get("listings", [])
    ]
    return templates.TemplateResponse(
        request=request,
        name="listings.html",
        context={
            "user": user,
            "listings": listings,
            "error": None if result.get("ok") else result.get("error"),
            "filters": filters,
            "allowed_areas": AREA_OPTIONS,
            "sort_options": SORT_OPTIONS,
            "amenity_options": AMENITY_OPTIONS,
            "result_count": len(listings),
        },
        status_code=response_status,
    )


@router.get("/landlord/listings", response_class=HTMLResponse)
async def landlord_listings_view(
    request: Request,
    user: AuthDep,
):
    if user.role != "landlord":
        return templates.TemplateResponse(
            request=request,
            name="landlord_listings.html",
            context={
                "user": user,
                "listings": [],
                "error": "landlords only",
            },
            status_code=status.HTTP_403_FORBIDDEN,
        )

    rows = [
        item
        for item in listing_service.list_all()
        if item.get("landlord_id") == user.id
    ]
    return templates.TemplateResponse(
        request=request,
        name="landlord_listings.html",
        context={
            "user": user,
            "listings": rows,
            "error": None,
        },
    )
