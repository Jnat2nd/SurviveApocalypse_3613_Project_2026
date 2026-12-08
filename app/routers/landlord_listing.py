import uuid
from io import BytesIO
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, HTTPException, Request, status
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from PIL import Image, UnidentifiedImageError
from pydantic import EmailStr, TypeAdapter, ValidationError
from starlette.datastructures import FormData, UploadFile

from app.dependencies.auth import AdminDep, get_current_user
from app.dependencies.session import SessionDep
from app.models.listing import Listing
from app.models.user import User
from app.routers import accommodation
from app.services import listings as listing_service
from app.services import notifications
from app.services.lifecycle import normalize_status
from app.utilities.flash import flash
from app.utilities.phone import normalize_phone

from . import router, templates

AMENITY_OPTIONS = tuple(
    (value, label)
    for value, label in listing_service.AMENITY_LABELS.items()
)

VALID_AMENITIES = {value for value, _ in AMENITY_OPTIONS}
PROPERTY_TYPES = ("house", "apartment", "studio", "room", "townhouse", "other")
AREAS = ("st_augustine", "mount_hope")
UPLOAD_DIR = Path("app/static/img")
OWNERSHIP_DOCUMENT_DIR = Path("app/private_uploads/ownership_documents")
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_DOCUMENT_BYTES = 5 * 1024 * 1024
ALLOWED_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
ALLOWED_IMAGE_CONTENT_TYPES = {"image/jpeg", "image/jpg", "image/png", "image/webp"}
IMAGE_FORMATS = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".png": "PNG",
    ".webp": "WEBP",
}
IMAGE_CONTENT_TYPES = {
    "JPEG": {"image/jpeg", "image/jpg"},
    "PNG": {"image/png"},
    "WEBP": {"image/webp"},
}

DEFAULT_VALUES = {
    "title": "",
    "description": "",
    "area": "",
    "property_type": "apartment",
    "address": "",
    "price": "",
    "security_deposit": "",
    "utilities_included": "no",
    "contact_phone": "",
    "contact_email": "",
    "photos": "",
    "amenities": [],
}

EMAIL_ADAPTER = TypeAdapter(EmailStr)


async def _landlord_or_redirect(
    request: Request,
    db: SessionDep,
) -> tuple[User | None, RedirectResponse | None]:
    try:
        user = await get_current_user(request, db)
    except HTTPException:
        return None, RedirectResponse(
            url=request.url_for("login_view"),
            status_code=status.HTTP_303_SEE_OTHER,
        )

    if user.role != "landlord":
        destination = "admin_home_view" if user.role == "admin" else "user_home_view"
        return None, RedirectResponse(
            url=request.url_for(destination),
            status_code=status.HTTP_303_SEE_OTHER,
        )

    return user, None


def _read_form(form: FormData) -> dict[str, Any]:
    values = dict(DEFAULT_VALUES)
    for key in DEFAULT_VALUES:
        raw_value = form.get(key, "")
        values[key] = str(raw_value).strip() if raw_value is not None else ""
    values["amenities"] = [str(item).strip().lower() for item in form.getlist("amenities")]
    return values


def _validate(values: dict[str, Any]) -> tuple[dict[str, str], int, int]:
    errors: dict[str, str] = {}
    required_messages = {
        "title": "Title is required.",
        "description": "Description is required.",
        "area": "Area or location is required.",
        "price": "Monthly rent is required.",
        "contact_phone": "Contact phone is required.",
        "contact_email": "Contact email is required.",
    }
    for field, message in required_messages.items():
        if not values.get(field):
            errors[field] = message

    price = 0
    if values["price"]:
        try:
            price = int(values["price"])
        except ValueError:
            errors["price"] = "Enter a whole number for monthly rent."
        else:
            if price <= 0:
                errors["price"] = "Monthly rent must be positive."
    elif "price" not in errors:
        errors["price"] = "Monthly rent is required."

    deposit = 0
    if values["security_deposit"]:
        try:
            deposit = int(values["security_deposit"])
        except ValueError:
            errors["security_deposit"] = "Enter a whole number for the security deposit."
        else:
            if deposit < 0:
                errors["security_deposit"] = "Security deposit cannot be negative."

    email = values["contact_email"]
    if email:
        try:
            values["contact_email"] = str(EMAIL_ADAPTER.validate_python(email))
        except ValidationError:
            errors["contact_email"] = "Enter a valid email address."

    phone = values["contact_phone"]
    if phone:
        try:
            values["contact_phone"] = normalize_phone(phone).removeprefix("+")
        except ValueError as exc:
            errors["contact_phone"] = str(exc)

    if values["property_type"] not in PROPERTY_TYPES:
        errors["property_type"] = "Select a valid property type."
    if values["utilities_included"] not in {"yes", "no"}:
        errors["utilities_included"] = "Select yes or no for utilities included."

    invalid_amenities = [
        amenity for amenity in values["amenities"] if amenity not in VALID_AMENITIES
    ]
    if invalid_amenities:
        errors["amenities"] = "Select only amenities listed in the form."

    return errors, price, deposit


def _allowed_image_suffix(upload: UploadFile) -> str | None:
    suffix = Path(upload.filename or "").suffix.lower()
    content_type = (upload.content_type or "").lower()
    if suffix not in ALLOWED_IMAGE_SUFFIXES:
        return None
    if content_type and content_type not in ALLOWED_IMAGE_CONTENT_TYPES:
        return None
    return suffix


async def _read_images(
    uploads: list[UploadFile],
) -> tuple[list[tuple[str, bytes]], dict[str, str]]:
    prepared: list[tuple[str, bytes]] = []
    errors: dict[str, str] = {}
    for upload in uploads:
        if not upload.filename:
            await upload.close()
            continue

        suffix = _allowed_image_suffix(upload)
        if suffix is None:
            errors["photos"] = "Only JPG, JPEG, PNG, and WebP images are allowed."
            await upload.close()
            continue

        content = await upload.read(MAX_IMAGE_BYTES + 1)
        await upload.close()
        if len(content) > MAX_IMAGE_BYTES:
            errors["photos"] = f"{upload.filename} is larger than 5MB."
            continue

        try:
            with Image.open(BytesIO(content)) as image:
                image_format = image.format
                image.verify()
        except (
            Image.DecompressionBombError,
            OSError,
            UnidentifiedImageError,
            ValueError,
        ):
            errors["photos"] = f"{upload.filename} is not a valid image."
            continue

        content_type = (upload.content_type or "").lower()
        if (
            image_format != IMAGE_FORMATS[suffix]
            or (
                content_type
                and content_type not in IMAGE_CONTENT_TYPES[image_format]
            )
        ):
            errors["photos"] = (
                f"{upload.filename} contents do not match its file type."
            )
            continue
        prepared.append((suffix, content))

    return prepared, errors


async def _read_ownership_documents(
    uploads: list[UploadFile],
) -> tuple[list[bytes], dict[str, str]]:
    prepared: list[bytes] = []
    errors: dict[str, str] = {}
    for upload in uploads:
        if not upload.filename:
            await upload.close()
            continue
        if Path(upload.filename).suffix.lower() != ".pdf" or (
            upload.content_type
            and upload.content_type.lower() != "application/pdf"
        ):
            errors["ownership_documents"] = "Ownership documents must be PDF files."
            await upload.close()
            continue
        content = await upload.read(MAX_DOCUMENT_BYTES + 1)
        await upload.close()
        if len(content) > MAX_DOCUMENT_BYTES:
            errors["ownership_documents"] = (
                f"{upload.filename} is larger than 5MB."
            )
        elif not content.startswith(b"%PDF-"):
            errors["ownership_documents"] = (
                f"{upload.filename} is not a valid PDF document."
            )
        else:
            prepared.append(content)
    return prepared, errors


def _save_images(prepared: list[tuple[str, bytes]]) -> list[Path]:
    saved: list[Path] = []
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    for suffix, content in prepared:
        while True:
            path = UPLOAD_DIR / f"{uuid.uuid4().hex}{suffix}"
            if not path.exists():
                break
        path.write_bytes(content)
        saved.append(path)
    return saved


def _save_ownership_documents(prepared: list[bytes]) -> list[Path]:
    if not prepared:
        return []
    saved: list[Path] = []
    OWNERSHIP_DOCUMENT_DIR.mkdir(parents=True, exist_ok=True)
    for content in prepared:
        path = OWNERSHIP_DOCUMENT_DIR / f"{uuid.uuid4().hex}.pdf"
        path.write_bytes(content)
        saved.append(path)
    return saved


def _render_form(
    request: Request,
    user: User,
    values: dict[str, Any],
    errors: dict[str, str] | None = None,
    submit_error: str | None = None,
    status_code: int = status.HTTP_200_OK,
    listing_id: int | None = None,
    existing_photos: list[str] | None = None,
    existing_documents: list[str] | None = None,
    removed_photos: list[str] | None = None,
) -> HTMLResponse:
    amenity_pages = [
        AMENITY_OPTIONS[index:index + 9]
        for index in range(0, len(AMENITY_OPTIONS), 9)
    ]
    removed = set(removed_photos or [])
    photo_entries = [
        {
            "name": name,
            "url": str(request.url_for("static", path=f"img/{name}")),
        }
        for name in (existing_photos or [])
        if name and name not in removed
    ]
    return templates.TemplateResponse(
        request=request,
        name="landlord_listing_form.html",
        context={
            "user": user,
            "values": values,
            "errors": errors or {},
            "submit_error": submit_error,
            "amenity_options": AMENITY_OPTIONS,
            "amenity_pages": amenity_pages,
            "property_types": PROPERTY_TYPES,
            "areas": AREAS,
            "listing_id": listing_id,
            "existing_photos": photo_entries,
            "existing_documents": existing_documents or [],
            "removed_photos": list(removed),
        },
        status_code=status_code,
    )


@router.get(
    "/landlord/listings/new",
    response_class=HTMLResponse,
    name="landlord_listing_new_view",
)
async def landlord_listing_new_view(request: Request, db: SessionDep):
    user, redirect = await _landlord_or_redirect(request, db)
    if redirect is not None:
        return redirect
    return _render_form(request, user, dict(DEFAULT_VALUES))


@router.get(
    "/landlord/listings/{listing_id}",
    response_class=HTMLResponse,
    name="landlord_listing_detail_view",
)
async def landlord_listing_detail_view(
    request: Request,
    listing_id: int,
    db: SessionDep,
):
    user, redirect = await _landlord_or_redirect(request, db)
    if redirect is not None:
        return redirect
    result = listing_service.get_landlord_listing(user.id, listing_id)
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail="listing not found")

    listing = result["listing"]
    listing["status"] = normalize_status(listing["status"])
    listing["photos"] = [
        name for name in listing.get("photos", "").split(",") if name
    ]
    listing["ownership_documents"] = [
        name
        for name in listing.get("ownership_documents", "").split(",")
        if name
    ]
    listing["review_history"] = [
        {
            "decision": entry["decision"],
            "reason": entry["reason"],
            "timestamp": entry["timestamp"],
        }
        for entry in listing_service.review_history(listing_id)
    ]
    return templates.TemplateResponse(
        request=request,
        name="landlord_listing_detail.html",
        context={"user": user, "listing": listing},
    )


@router.get(
    "/landlord/listings/{listing_id}/edit",
    response_class=HTMLResponse,
    name="landlord_listing_edit_view",
)
async def landlord_listing_edit_view(
    request: Request,
    listing_id: int,
    db: SessionDep,
):
    user, redirect = await _landlord_or_redirect(request, db)
    if redirect is not None:
        return redirect
    listing = db.get(Listing, listing_id)
    if listing is None or listing.landlord_id != user.id:
        raise HTTPException(status_code=404, detail="listing not found")
    values = {
        **DEFAULT_VALUES,
        "title": listing.title,
        "description": listing.description,
        "area": listing.area,
        "property_type": listing.property_type,
        "address": listing.address,
        "price": str(listing.price),
        "security_deposit": str(listing.security_deposit),
        "utilities_included": listing.utilities_included,
        "amenities": [item for item in listing.amenities.split(",") if item],
        "contact_phone": listing.contact_phone.removeprefix("+"),
        "contact_email": listing.contact_email,
    }
    return _render_form(
        request,
        user,
        values,
        listing_id=listing_id,
        existing_photos=[name for name in listing.photos.split(",") if name],
        existing_documents=[
            name for name in listing.ownership_documents.split(",") if name
        ],
    )


@router.post(
    "/landlord/listings/new",
    response_class=HTMLResponse,
    name="landlord_listing_new_action",
)
async def landlord_listing_new_action(
    request: Request,
    db: SessionDep,
    background_tasks: BackgroundTasks,
):
    user, redirect = await _landlord_or_redirect(request, db)
    if redirect is not None:
        return redirect
    assert user is not None
    return await _process_listing_form(
        request=request,
        db=db,
        user=user,
        background_tasks=background_tasks,
    )


@router.post(
    "/landlord/listings/{listing_id}/edit",
    response_class=HTMLResponse,
    name="landlord_listing_edit_action",
)
async def landlord_listing_edit_action(
    request: Request,
    listing_id: int,
    db: SessionDep,
    background_tasks: BackgroundTasks,
):
    user, redirect = await _landlord_or_redirect(request, db)
    if redirect is not None:
        return redirect
    assert user is not None
    return await _process_listing_form(
        request=request,
        db=db,
        user=user,
        background_tasks=background_tasks,
        listing_id=listing_id,
    )


async def _process_listing_form(
    request: Request,
    db: SessionDep,
    user: User,
    background_tasks: BackgroundTasks,
    *,
    listing_id: int | None = None,
):
    existing_listing = None
    existing_photos: list[str] = []
    existing_documents: list[str] = []
    if listing_id is not None:
        existing_listing = db.get(Listing, listing_id)
        if existing_listing is None or existing_listing.landlord_id != user.id:
            raise HTTPException(status_code=404, detail="listing not found")
        existing_photos = [
            name for name in existing_listing.photos.split(",") if name
        ]
        existing_documents = [
            name for name in existing_listing.ownership_documents.split(",") if name
        ]

    form = await request.form()
    values = _read_form(form)
    errors, price, deposit = _validate(values)
    remove_photos = form.getlist("remove_photos")
    remove_ownership_documents = form.getlist("remove_ownership_documents")

    uploads = [item for item in form.getlist("photos") if isinstance(item, UploadFile)]
    prepared_images, upload_errors = await _read_images(uploads)
    errors.update(upload_errors)
    document_uploads = [
        item
        for item in form.getlist("ownership_documents")
        if isinstance(item, UploadFile)
    ]
    prepared_documents, document_errors = await _read_ownership_documents(
        document_uploads
    )
    errors.update(document_errors)
    if errors:
        return _render_form(
            request,
            user,
            values,
            errors=errors,
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            listing_id=listing_id,
            existing_photos=existing_photos,
            existing_documents=existing_documents,
            removed_photos=remove_photos,
        )

    try:
        body = accommodation.ListingBody(
            title=values["title"],
            description=values["description"],
            area=values["area"],
            property_type=values["property_type"],
            address=values["address"],
            price=price,
            security_deposit=deposit,
            utilities_included=values["utilities_included"],
            amenities=",".join(values["amenities"]),
            contact_phone=values["contact_phone"],
            contact_email=values["contact_email"],
            photos="",
        )
    except ValidationError as exc:
        for error in exc.errors():
            field = str(error["loc"][-1])
            errors[field] = str(error["msg"])
        return _render_form(
            request,
            user,
            values,
            errors=errors,
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            listing_id=listing_id,
            existing_photos=existing_photos,
            existing_documents=existing_documents,
        )

    saved_images = _save_images(prepared_images)
    saved_documents = _save_ownership_documents(prepared_documents)
    body.photos = ",".join(path.name for path in saved_images)

    try:
        if listing_id is None:
            result = accommodation.submit_listing(
                body,
                user,
                ownership_documents=",".join(path.name for path in saved_documents),
            )
        else:
            result = listing_service.revise_and_resubmit(
                user.id,
                listing_id,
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
                photos=",".join(path.name for path in saved_images)
                if saved_images
                else None,
                ownership_documents=",".join(path.name for path in saved_documents)
                if saved_documents
                else None,
                remove_photos=remove_photos,
                remove_ownership_documents=remove_ownership_documents,
            )
            if not result.get("ok"):
                for path in [*saved_images, *saved_documents]:
                    path.unlink(missing_ok=True)
                return _render_form(
                    request,
                    user,
                    values,
                    submit_error=result.get("error", "Unable to update listing."),
                    status_code=status.HTTP_400_BAD_REQUEST,
                    listing_id=listing_id,
                    existing_photos=existing_photos,
                    existing_documents=existing_documents,
                    removed_photos=remove_photos,
                )
    except HTTPException as exc:
        for path in [*saved_images, *saved_documents]:
            path.unlink(missing_ok=True)
        detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
        return _render_form(
            request,
            user,
            values,
            submit_error=detail,
            status_code=exc.status_code,
            listing_id=listing_id,
            existing_photos=existing_photos,
            existing_documents=existing_documents,
            removed_photos=remove_photos,
        )
    except Exception:
        for path in [*saved_images, *saved_documents]:
            path.unlink(missing_ok=True)
        raise

    message = (
        "Listing updated and resubmitted for admin review."
        if listing_id is not None
        else "Listing submitted successfully. It is now pending review."
    )
    flash(request, message, "success")

    listing_id = result.get("listing", {}).get("id")
    if listing_id is not None:
        background_tasks.add_task(notifications.notify_new_listing, listing_id)
    return RedirectResponse(
        url=request.url_for("landlord_listings_view"),
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.get(
    "/admin/listings/{listing_id}/ownership-documents/{filename}",
    name="admin_ownership_document_view",
)
async def admin_ownership_document_view(
    listing_id: int,
    filename: str,
    user: AdminDep,
    db: SessionDep,
):
    listing = db.get(Listing, listing_id)
    if listing is None or filename not in listing.ownership_documents.split(","):
        raise HTTPException(status_code=404, detail="document not found")
    if Path(filename).name != filename or not filename.endswith(".pdf"):
        raise HTTPException(status_code=404, detail="document not found")
    path = OWNERSHIP_DOCUMENT_DIR / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="document not found")
    return FileResponse(
        path,
        media_type="application/pdf",
        filename=filename,
        content_disposition_type="attachment",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/landlord/listings", response_class=HTMLResponse, name="landlord_listings_view")
async def landlord_listings_view(request: Request, db: SessionDep):
    user, redirect = await _landlord_or_redirect(request, db)
    if redirect is not None:
        return redirect
    result = listing_service.list_for_landlord(user.id)
    landlord_listings = result.get("listings", [])
    for listing in landlord_listings:
        listing["review_history"] = listing_service.review_history(listing["id"])
    return templates.TemplateResponse(
        request=request,
        name="landlord_listings.html",
        context={
            "user": user,
            "listings": landlord_listings,
            "error": None if result.get("ok") else result.get("error"),
            "filters": {"status": "", "area": ""},
            "status_options": listing_service.STATUS_OPTIONS,
            "allowed_areas": listing_service.AREA_OPTIONS,
        },
    )

@router.post(
    "/landlord/listings/{listing_id}/delete",
    response_class=HTMLResponse,
    name="landlord_listing_delete_action",
)
async def landlord_listing_delete_action(
    listing_id: int,
    request: Request,
    db: SessionDep,
):
    user, redirect = await _landlord_or_redirect(request, db)
    if redirect is not None:
        return redirect
    result = listing_service.delete_listing(user.id, listing_id)
    if not result.get("ok"):
        flash(request, result.get("error", "Unable to delete listing."), "danger")
    else:
        flash(request, "Listing deleted successfully.", "success")
    return RedirectResponse(
        url=request.url_for("landlord_listings_view"),
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post(
    "/landlord/listings/{listing_id}/status",
    response_class=HTMLResponse,
    name="landlord_listing_status_action",
)
async def landlord_listing_status_action(
    listing_id: int,
    request: Request,
    db: SessionDep,
    background_tasks: BackgroundTasks,
):
    user, redirect = await _landlord_or_redirect(request, db)
    if redirect is not None:
        return redirect
    form = await request.form()
    action = str(form.get("action", "")).strip()
    result = listing_service.transition(user.id, listing_id, action)
    if not result.get("ok"):
        flash(request, result.get("error", "Unable to update listing status."), "danger")
    else:
        if action == "resubmit":
            background_tasks.add_task(
                notifications.notify_new_listing,
                listing_id,
            )
        flash(request, f"Listing marked {result['listing']['status']}.", "success")
    return RedirectResponse(
        url=request.url_for("landlord_listings_view"),
        status_code=status.HTTP_303_SEE_OTHER,
    )
