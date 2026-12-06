from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from typing import Any

from fastapi import APIRouter, HTTPException, Depends, Request, Query, status
from fastapi.responses import HTMLResponse, RedirectResponse
from app.dependencies.session import SessionDep
from app.dependencies.auth import AuthDep, IsUserLoggedIn, get_current_user, is_admin
from app.services import listings as listing_service
from . import router, templates

from app.utilities.pagination import Pagination

LISTING_IMAGE_DIR = Path("app/static/img")
LISTING_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
LISTINGS_PAGE_SIZE = 10
LISTING_IMAGE_DIR = Path("app/static/img")
LISTING_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
AREA_OPTIONS = listing_service.AREA_OPTIONS
AREA_LABELS = listing_service.AREA_LABELS
AMENITY_OPTIONS = [
    {"value": value, "label": label}
    for value, label in listing_service.AMENITY_LABELS.items()
]
AMENITY_LABELS = dict(listing_service.AMENITY_LABELS)


def _prepare_student_listing(request: Request, item: dict[str, Any]) -> dict[str, Any]:
    listing = dict(item)
    image_names = [
        name.strip()
        for name in str(listing.get("photos") or "").split(",")
        if name.strip()
    ]
    available_image_names = [
        name for name in image_names
        if (
            Path(name).name == name
            and Path(name).suffix.lower() in LISTING_IMAGE_SUFFIXES
            and (LISTING_IMAGE_DIR / name).is_file()
        )
    ]
    listing["images"] = [
        {
            "url": str(request.url_for("static", path=f"img/{name}")),
            "alt": f"{listing['title']} photo {index + 1}",
        }
        for index, name in enumerate(available_image_names)
    ]
    listing["area_display"] = {
        "st_augustine": "St. Augustine",
        "mount_hope": "Mount Hope",
    }.get(listing["area"], listing["area"].replace("_", " ").title())
    listing["price_display"] = f"TT$ {int(listing['price']):,} / month"
    listing["amenity_labels"] = [
        listing_service.AMENITY_LABELS.get(value, value.replace("_", " ").replace("-", " ").title())
        for value in listing_service._parse_amenities(listing.get("amenities", ""))
    ]
    return listing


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


@router.get("/app/listings", response_class=HTMLResponse, name="student_listings_view")
async def student_listings_view(
    request: Request,
    user: AuthDep,
    area: str | None = None,
    min_price: str | None = None,
    max_price: str | None = None,
    amenity: list[str] | None = Query(default=None),
    sort: str | None = None,
    q: str | None = None,
    page: int = Query(default=1, ge=1),
):
    if user.role != "student":
        return templates.TemplateResponse(
            request=request,
            name="listings.html",
            context={"user": user, "listings": [], "error": "students only", "filters": {}, "allowed_areas": [], "sort_options": [], "amenity_options": [], "result_count": 0},
            status_code=status.HTTP_403_FORBIDDEN,
        )

    try:
        max_price_value = int(max_price) if max_price not in (None, "") else None
        min_price_value = int(min_price) if min_price not in (None, "") else None
    except ValueError:
        return templates.TemplateResponse(
            request=request,
            name="listings.html",
            context={"user": user, "listings": [], "error": "Price filters must be whole numbers.", "filters": {}, "allowed_areas": [], "sort_options": [], "amenity_options": [], "result_count": 0},
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
    if (max_price_value is not None and max_price_value < 0) or (min_price_value is not None and min_price_value < 0):
        return templates.TemplateResponse(
            request=request,
            name="listings.html",
            context={"user": user, "listings": [], "error": "Price filters cannot be negative.", "filters": {}, "allowed_areas": [], "sort_options": [], "amenity_options": [], "result_count": 0},
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        )

    amenity_value = ",".join(amenity) if amenity else None
    result = listing_service.browse_for_students(
        user.id,
        area=area,
        min_price=min_price_value,
        max_price=max_price_value,
        amenity=amenity_value,
        sort=sort,
    )
    listings = result.get("listings", []) if result.get("ok") else []
    search_query = (q or "").strip()
    if search_query:
        search_terms = search_query.casefold().split()

        def matches_search(item: dict[str, Any]) -> bool:
            searchable = " ".join(
                str(item.get(field) or "")
                for field in (
                    "title",
                    "description",
                    "area",
                    "property_type",
                    "address",
                    "amenities",
                )
            ).casefold()
            return all(term in searchable for term in search_terms)

        listings = [item for item in listings if matches_search(item)]
    if min_price_value is not None:
        listings = [item for item in listings if int(item["price"]) >= min_price_value]
    if sort == "price_asc":
        listings.sort(key=lambda item: int(item["price"]))
    elif sort == "price_desc":
        listings.sort(key=lambda item: int(item["price"]), reverse=True)
    elif listings:
        listings.sort(key=lambda item: int(item["id"]), reverse=True)

    area_options = [
        {"value": "st_augustine", "label": "St. Augustine"},
        {"value": "mount_hope", "label": "Mount Hope"},
    ]
    amenity_options = [{"value": value, "label": label} for value, label in listing_service.AMENITY_LABELS.items()]
    listings = [_prepare_student_listing(request, item) for item in listings]
    filters = {
        "area": area or "",
        "min_price": min_price or "",
        "max_price": max_price or "",
        "amenities": amenity or [],
        "sort": sort or "",
        "q": search_query,
    }
    pagination = None
    if result.get("ok"):
        total_pages = Pagination(len(listings), 1, LISTINGS_PAGE_SIZE).total_pages
        current_page = min(page, total_pages)
        pagination = Pagination(len(listings), current_page, LISTINGS_PAGE_SIZE)
        start = (current_page - 1) * LISTINGS_PAGE_SIZE
        listings = listings[start : start + LISTINGS_PAGE_SIZE]
    return templates.TemplateResponse(
        request=request,
        name="listings.html",
        context={
            "user": user,
            "listings": listings,
            "error": None if result.get("ok") else result.get("error"),
            "filters": filters,
            "allowed_areas": area_options,
            "sort_options": [
                {"value": "price_asc", "label": "Price ascending"},
                {"value": "price_desc", "label": "Price descending"},
            ],
            "amenity_options": amenity_options,
            "result_count": len(listings),
            "pagination": pagination,
            "page_url": lambda num: _listings_page_url(num, filters),
        },
        status_code=(
            status.HTTP_422_UNPROCESSABLE_ENTITY
            if not result.get("ok") and result.get("code") in {
                "invalid_area",
                "invalid_sort",
                "invalid_price_range",
            }
            else status.HTTP_403_FORBIDDEN
            if not result.get("ok")
            else status.HTTP_200_OK
        ),
    )


@router.get(
    "/app/listings/{listing_id}",
    response_class=HTMLResponse,
    name="student_listing_detail_view",
)
async def student_listing_detail_view(
    listing_id: int,
    request: Request,
    user: AuthDep,
):
    if user.role != "student":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="students only")

    result = listing_service.browse_for_students(user.id)
    if not result.get("ok"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=result.get("error", "eligible students only"),
        )

    listing = next(
        (item for item in result["listings"] if item.get("id") == listing_id),
        None,
    )
    if listing is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="listing not found")

    return templates.TemplateResponse(
        request=request,
        name="student_listing_detail.html",
        context={
            "user": user,
            "listing": _prepare_student_listing(request, listing),
        },
    )