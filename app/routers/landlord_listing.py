import logging
import re
import uuid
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
from app.routers.user_home import listing_photo_url
from app.services import listings as listing_service
from app.services import notifications, storage
from app.services.images import (
    IMAGE_CONTENT_TYPE,
    IMAGE_SUFFIX,
    InvalidImage,
    process_image,
)
from app.services.lifecycle import normalize_status
from app.utilities.flash import flash

from . import router, templates

logger = logging.getLogger(__name__)

AMENITY_OPTIONS = tuple(
    (value, label)
    for value, label in listing_service.AMENITY_LABELS.items()
)

VALID_AMENITIES = {value for value, _ in AMENITY_OPTIONS}
PROPERTY_TYPES = ("house", "apartment", "studio", "room", "townhouse", "other")
AREAS = ("st_augustine", "mount_hope")
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_DOCUMENT_BYTES = 5 * 1024 * 1024
OWNERSHIP_DOCUMENT_PREFIX = "ownership-documents"
OWNERSHIP_DOCUMENT_KEY_PATTERN = re.compile(
    r"^ownership-documents/\d+/[0-9a-f]{32}\.pdf$"
)

DEFAULT_VALUES = {
    "title": "",
    "description": "",
    "area": "",
    "property_type": "apartment",
    "address": "",
    "price": "",
    "security_deposit": "",
    "contact_phone": "",
    "contact_email": "",
    "photos": "",
    "amenities": [],
}

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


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
    if email and not EMAIL_PATTERN.fullmatch(email):
        errors["contact_email"] = "Enter a valid email address."

    return errors, price, deposit


async def _read_images(
    uploads: list[UploadFile],
) -> tuple[list[bytes], dict[str, str]]:
    """Read uploads and validate/re-encode each one with Pillow.

    The decision is based on the real file bytes, not the filename suffix or
    the client-supplied Content-Type. Re-encoding strips EXIF (incl. GPS).
    """
    prepared: list[bytes] = []
    errors: dict[str, str] = {}
    for upload in uploads:
        if not upload.filename:
            await upload.close()
            continue

        content = await upload.read(MAX_IMAGE_BYTES + 1)
        await upload.close()
        if len(content) > MAX_IMAGE_BYTES:
            errors["photos"] = f"{upload.filename} is larger than 5MB."
            continue
        try:
            prepared.append(process_image(content))
        except InvalidImage:
            errors["photos"] = "Only JPG, JPEG, PNG, and WebP images are allowed."

    return prepared, errors


def _save_images(prepared: list[bytes], landlord_id: int) -> list[str]:
    """Store images in the public area and return their storage keys."""
    store = storage.get_public_storage()
    keys: list[str] = []
    try:
        for content in prepared:
            key = f"listings/{landlord_id}/{uuid.uuid4().hex}{IMAGE_SUFFIX}"
            store.put(
                key,
                content,
                IMAGE_CONTENT_TYPE,
                storage.PUBLIC_CACHE_CONTROL,
            )
            keys.append(key)
    except Exception:
        _discard_images(keys)
        raise
    return keys


def _discard_images(keys: list[str]) -> None:
    """Best-effort delete of stored images. Legacy bare filenames are skipped."""
    store = storage.get_public_storage()
    for key in keys:
        if "/" not in key:
            continue
        try:
            store.delete(key)
        except Exception:  # cleanup must never break the request
            logger.warning("Could not delete stored image %s", key, exc_info=True)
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


def _save_ownership_documents(prepared: list[bytes], landlord_id: int) -> list[str]:
    if not prepared:
        return []
    store = storage.get_private_storage()
    saved: list[str] = []
    try:
        for content in prepared:
            key = f"{OWNERSHIP_DOCUMENT_PREFIX}/{landlord_id}/{uuid.uuid4().hex}.pdf"
            store.put(key, content, "application/pdf")
            saved.append(key)
    except Exception:
        _discard_ownership_documents(saved)
        raise
    return saved


def _discard_ownership_documents(keys: list[str]) -> None:
    if not keys:
        return
    store = storage.get_private_storage()
    for key in keys:
        if not OWNERSHIP_DOCUMENT_KEY_PATTERN.fullmatch(key):
            continue
        try:
            store.delete(key)
        except Exception:
            logger.warning(
                "Could not delete ownership document %s", key, exc_info=True
            )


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
    removed_ownership_documents: list[str] | None = None,
) -> HTMLResponse:
    amenity_pages = [
        AMENITY_OPTIONS[index:index + 9]
        for index in range(0, len(AMENITY_OPTIONS), 9)
    ]
    existing_photos = []
    existing_documents = []
    if listing and listing.photos:
        removed = set(removed_photos or [])
        existing_photos = [
            {
                "name": name,
                "url": listing_photo_url(request, name),
            }
            for name in listing.photos.split(",")
            if name and name not in removed
        ]
    if listing and listing.ownership_documents:
        existing_documents = [
            name
            for name in listing.ownership_documents.split(",")
            if name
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
            "listing": listing,
            "listing_id": listing_id,
            "existing_photos": existing_photos,
            "removed_photos": removed_photos or [],
            "existing_documents": existing_documents,
            "removed_ownership_documents": removed_ownership_documents or [],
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
        {
            "name": name,
            "url": listing_photo_url(request, name),
        }
        for name in listing.get("photos", "").split(",")
        if name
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
    "/admin/listings/{listing_id}/ownership-documents/{filename:path}",
    name="admin_ownership_document_view",
)
async def admin_ownership_document_view(
    listing_id: int,
    filename: str,
    user: AdminDep,
    db: SessionDep,
):
    listing = db.get(Listing, listing_id)
    if (
        listing is None
        or filename not in listing.ownership_documents.split(",")
        or not OWNERSHIP_DOCUMENT_KEY_PATTERN.fullmatch(filename)
    ):
        raise HTTPException(status_code=404, detail="document not found")

    store = storage.get_private_storage()
    if not store.exists(filename):
        raise HTTPException(status_code=404, detail="document not found")
    signed_url = store.presigned_url(
        filename,
        filename=Path(filename).name,
        content_type="application/pdf",
        inline=False,
    )
    if signed_url:
        return RedirectResponse(url=signed_url, status_code=status.HTTP_303_SEE_OTHER)

    path = store.local_path(filename)
    if path is None:
        raise HTTPException(status_code=404, detail="document not found")
    return FileResponse(
        path,
        media_type="application/pdf",
        filename=Path(filename).name,
        content_disposition_type="attachment",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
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

    saved_images: list[str] = []
    saved_documents: list[str] = []

    try:
        saved_images = _save_images(prepared_images, user.id)
        saved_documents = _save_ownership_documents(prepared_documents, user.id)
        body = accommodation.ListingBody(
            title=values["title"],
            description=values["description"],
            area=values["area"],
            property_type=values["property_type"],
            address=values["address"],
            price=price,
            security_deposit=deposit,
            amenities=",".join(
                amenity
                for amenity in values["amenities"]
                if amenity in VALID_AMENITIES
            ),
            contact_phone=values["contact_phone"],
            contact_email=values["contact_email"],
            photos=",".join(saved_images),
        )
        result = accommodation.submit(
            body,
            user,
            ownership_documents=",".join(saved_documents),
        )
    except HTTPException as exc:
        _discard_images(saved_images)
        _discard_ownership_documents(saved_documents)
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
        _discard_images(saved_images)
        _discard_ownership_documents(saved_documents)
        raise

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


def _listing_values(listing: Listing) -> dict[str, Any]:
    values = dict(DEFAULT_VALUES)
    for key in values:
        if key == "amenities":
            continue
        value = getattr(listing, key, "")
        values[key] = "" if value is None else str(value)
    values["amenities"] = [item.strip().lower() for item in listing.amenities.split(",") if item.strip()]
    return values


@router.get(
    "/landlord/listings/{listing_id}/edit",
    response_class=HTMLResponse,
    name="landlord_listing_edit_view",
)
async def landlord_listing_edit_view(
    listing_id: int,
    request: Request,
    db: SessionDep,
):
    user, redirect = await _landlord_or_redirect(request, db)
    if redirect is not None:
        return redirect
    listing = db.get(Listing, listing_id)
    if listing is None:
        raise HTTPException(status_code=404, detail="listing not found")
    if listing.landlord_id != user.id:
        raise HTTPException(status_code=403, detail="listing does not belong to this landlord")
    return _render_form(request, user, _listing_values(listing), listing=listing)


@router.post(
    "/landlord/listings/{listing_id}/edit",
    response_class=HTMLResponse,
    name="landlord_listing_edit_action",
)
async def landlord_listing_edit_action(
    listing_id: int,
    request: Request,
    db: SessionDep,
    background_tasks: BackgroundTasks,
):
    user, redirect = await _landlord_or_redirect(request, db)
    if redirect is not None:
        return redirect
    listing = db.get(Listing, listing_id)
    if listing is None:
        raise HTTPException(status_code=404, detail="listing not found")
    if listing.landlord_id != user.id:
        raise HTTPException(status_code=403, detail="listing does not belong to this landlord")

    form = await request.form()
    values = _read_form(form)
    existing_photo_names = [
        name for name in listing.photos.split(",") if name
    ]
    existing_document_names = [
        name for name in listing.ownership_documents.split(",") if name
    ]
    removed_photos = list(
        dict.fromkeys(
            name
            for name in form.getlist("remove_photos")
            if name in existing_photo_names
        )
    )
    removed_documents = list(
        dict.fromkeys(
            name
            for name in form.getlist("remove_ownership_documents")
            if name in existing_document_names
        )
    )
    errors, price, deposit = _validate(values)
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
            listing=listing,
            removed_photos=removed_photos,
            removed_ownership_documents=removed_documents,
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        )

    saved_images: list[str] = []
    saved_documents: list[str] = []
    previous_status = normalize_status(listing.status)
    try:
        saved_images = _save_images(prepared_images, user.id)
        saved_documents = _save_ownership_documents(prepared_documents, user.id)
        retained_photos = [
            name for name in existing_photo_names if name not in removed_photos
        ]
        retained_documents = [
            name for name in existing_document_names if name not in removed_documents
        ]
        photos = ",".join([*retained_photos, *saved_images])
        ownership_documents = ",".join([*retained_documents, *saved_documents])
        result = listing_service.update_listing(
            user.id,
            listing_id,
            title=values["title"],
            description=values["description"],
            area=values["area"],
            property_type=values["property_type"],
            address=values["address"],
            price=price,
            security_deposit=deposit,
            amenities=values["amenities"],
            contact_phone=values["contact_phone"],
            contact_email=values["contact_email"],
            photos=photos,
            ownership_documents=ownership_documents,
        )
    except Exception:
        _discard_images(saved_images)
        _discard_ownership_documents(saved_documents)
        raise
    if not result.get("ok"):
        _discard_images(saved_images)
        _discard_ownership_documents(saved_documents)
        code = result.get("code")
        status_code = 404 if code == "not_found" else 403 if code == "forbidden" else 400
        return _render_form(
            request,
            user,
            values,
            submit_error=result.get("error"),
            listing=listing,
            status_code=status_code,
            removed_photos=removed_photos,
            removed_ownership_documents=removed_documents,
        )

    # Delete removed files only after the listing update commits successfully.
    _discard_images(removed_photos)
    _discard_ownership_documents(removed_documents)
    updated_listing = result["listing"]
    if (
        normalize_status(updated_listing["status"]) == "pending_review"
        and previous_status != "pending_review"
    ):
        background_tasks.add_task(notifications.notify_new_listing, listing_id)
    flash(request, "Listing updated successfully.", "success")
    return RedirectResponse(
        url=request.url_for("landlord_listings_view"),
        status_code=status.HTTP_303_SEE_OTHER,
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
        elif action == "resubmit":
            background_tasks.add_task(
                notifications.notify_new_listing,
                listing_id,
            )
        flash(request, f"Listing marked {result['listing']['status']}.", "success")
    return RedirectResponse(
        url=request.url_for("landlord_listings_view"),
        status_code=status.HTTP_303_SEE_OTHER,
    )
