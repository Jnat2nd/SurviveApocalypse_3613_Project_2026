from urllib.parse import urlencode

from fastapi import Query, Request, status
from fastapi.responses import HTMLResponse

from app.dependencies.auth import AuthDep
from app.dependencies.session import SessionDep
from app.services import listings as listing_service
from app.utilities.pagination import Pagination

from . import router, templates

LISTINGS_PAGE_SIZE = 10
AREA_OPTIONS = listing_service.AREA_OPTIONS
AREA_LABELS = listing_service.AREA_LABELS
AMENITY_OPTIONS = [
    {"value": value, "label": label}
    for value, label in listing_service.AMENITY_LABELS.items()
]
AMENITY_LABELS = dict(listing_service.AMENITY_LABELS)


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


def _listings_page_url(page: int, filters: dict) -> str:
    params: list[tuple[str, str]] = [("page", str(page))]
    if filters.get("area"):
        params.append(("area", str(filters["area"])))
    if filters.get("min_price") not in (None, ""):
        params.append(("min_price", str(filters["min_price"])))
    if filters.get("max_price") not in (None, ""):
        params.append(("max_price", str(filters["max_price"])))
    for amenity in filters.get("amenities") or []:
        params.append(("amenity", str(amenity)))
    if filters.get("sort"):
        params.append(("sort", str(filters["sort"])))
    return "?" + urlencode(params)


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
    page: int = Query(default=1, ge=1),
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

    all_listings = result.get("listings", [])
    total_count = len(all_listings)
    pagination = None
    page_listings = all_listings
    if result.get("ok"):
        total_pages = Pagination(total_count, 1, LISTINGS_PAGE_SIZE).total_pages
        current_page = min(page, total_pages)
        pagination = Pagination(total_count, current_page, LISTINGS_PAGE_SIZE)
        start = (current_page - 1) * LISTINGS_PAGE_SIZE
        page_listings = all_listings[start : start + LISTINGS_PAGE_SIZE]

    listings = [
        {
            **listing,
            "area_display": _format_area(listing.get("area")),
            "price_display": _format_price(listing.get("price")),
            "amenity_labels": _format_amenities(listing.get("amenities")),
        }
        for listing in page_listings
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
            "pagination": pagination,
            "page_url": lambda num: _listings_page_url(num, filters),
        },
        status_code=response_status,
    )


@router.get("/landlord/listings", response_class=HTMLResponse)
async def landlord_listings_view(
    request: Request,
    user: AuthDep,
    status: str | None = None,
    area: str | None = None,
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
        for item in listing_service.list_all(status=status, area=area)
        if item.get("landlord_id") == user.id
    ]
    return templates.TemplateResponse(
        request=request,
        name="landlord_listings.html",
        context={
            "user": user,
            "listings": rows,
            "error": None,
            "filters": {
                "status": status or "",
                "area": area or "",
            },
            "status_options": listing_service.STATUS_OPTIONS,
            "allowed_areas": AREA_OPTIONS,
        },
    )
