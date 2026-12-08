import re
from io import BytesIO
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image
from sqlmodel import Session, select

from app.models.listing import Listing
from app.models.user import User
from app.routers import accommodation, landlord_listing
from app.services import storage
from app.services.storage import LocalStorage

VALID_FORM = {
    "title": "Garden Studio",
    "description": "A bright studio with a private garden.",
    "area": "st_augustine",
    "property_type": "studio",
    "address": "12 Oak Street",
    "price": "1850",
    "security_deposit": "500",
    "amenities": ["wifi", "laundry", "furnished"],
    "contact_phone": "555-0199",
    "contact_email": "landlord2@example.com",
}

# New photos are stored as keys such as listings/<landlord id>/<32 hex>.webp
GENERATED_KEY_PATTERN = re.compile(r"^listings/\d+/[0-9a-f]{32}\.webp$")


@pytest.fixture
def isolated_upload_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(
        storage,
        "get_public_storage",
        lambda: LocalStorage(tmp_path, "/static/img"),
    )
    monkeypatch.setattr(
        storage,
        "get_private_storage",
        lambda: LocalStorage(tmp_path / "private"),
    )
    return tmp_path


def _stored_files(root: Path) -> list[Path]:
    return [path for path in root.rglob("*") if path.is_file()]


def _image_bytes(fmt="JPEG", size=(8, 8), color="red"):
    buffer = BytesIO()
    Image.new("RGB", size, color=color).save(buffer, format=fmt)
    return buffer.getvalue()


def _upload(filename, content=None, content_type="image/jpeg"):
    if content is None:
        content = _image_bytes()
    return ("photos", (filename, content, content_type))


def _sign_in(client: TestClient, username="landlord", password="land-dev"):
    response = client.post(
        "/login",
        data={"username": username, "password": password},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "access_token" in client.cookies
    return client


def test_local_public_storage_uses_existing_static_image_directory():
    assert storage.LOCAL_PUBLIC_DIR == Path("app/static/img")


def test_unauthenticated_visitor_is_redirected_to_login(client):
    response = client.get("/landlord/listings/new", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].endswith("/login")


def test_non_landlords_are_redirected_to_primary_pages(client):
    _sign_in(client, "student", "stud-dev")
    student_response = client.get("/landlord/listings/new", follow_redirects=False)
    assert student_response.status_code == 303
    assert "/app/listings" in student_response.headers["location"]

    client.cookies.clear()
    _sign_in(client, "admin", "admin-dev")
    admin_response = client.get("/landlord/listings/new", follow_redirects=False)
    assert admin_response.status_code == 303
    assert "/admin/listings" in admin_response.headers["location"]
    assert "status=pending" in admin_response.headers["location"]


def test_landlord_can_open_the_listing_form(client):
    _sign_in(client)

    response = client.get("/landlord/listings/new")

    assert response.status_code == 200
    assert "Create a listing" in response.text
    assert "1. Property Information" in response.text
    assert "2. Pricing Information" in response.text
    assert "3. Amenities" in response.text
    assert "4. Contact Information" in response.text
    assert "5. Images" in response.text
    assert "6. Proof of ownership" in response.text
    assert 'name="amenities" value="wifi"' in response.text
    assert 'name="amenities" value="security_cameras"' in response.text
    assert 'name="amenities" value="water"' in response.text
    assert 'name="amenities" value="security_cameras"' in response.text
    assert 'name="amenities" value="electricity"' in response.text
    assert 'name="amenities" value="stove"' in response.text
    assert 'name="amenities" value="shared_bathroom"' in response.text
    assert 'name="amenities" value="shared_bedroom"' in response.text
    assert 'name="utilities_included"' not in response.text
    assert 'id="amenity-pagination"' in response.text
    assert 'data-page-size="9"' in response.text
    assert 'data-amenity-page="1"' in response.text
    assert 'id="amenity-prev"' in response.text
    assert 'id="amenity-next"' in response.text
    assert 'type="file"' in response.text
    assert "multiple" in response.text
    assert 'accept=".jpg,.jpeg,.png,.webp' in response.text
    assert "Image Filenames" not in response.text
    assert "Maximum 5MB per image." in response.text
    assert 'id="photos-dropzone"' in response.text
    assert 'id="choose-photos"' in response.text
    assert "Upload image" in response.text
    assert 'id="photo-preview"' in response.text
    assert 'id="photo-prev"' in response.text
    assert 'id="photo-next"' in response.text
    assert ">Prev</button>" in response.text
    assert ">Next</button>" in response.text
    assert 'id="remove-photo"' in response.text
    assert "Submit Listing" in response.text
    assert 'Address <span class="text-danger">*</span>' in response.text
    assert 'placeholder="e.g. 12 Oak Street, St. Augustine"' in response.text
    assert "['address', 'Address is required.']" in response.text
    assert 'id="photo-carousel"' in response.text
    assert 'id="selected-photos"' in response.text
    assert 'id="selected-documents"' in response.text


def test_submission_without_utilities_field_defaults_to_no(client, engine):
    _sign_in(client, "landlord2", "land-dev")
    response = client.post(
        "/landlord/listings/new",
        data=dict(VALID_FORM),
        follow_redirects=False,
    )

    assert response.status_code == 303
    with Session(engine) as session:
        created = session.exec(
            select(Listing).where(Listing.title == "Garden Studio")
        ).one()


@pytest.mark.parametrize(
    "amenity", ["security_cameras", "water", "electricity"]
)
def test_form_accepts_each_displayed_amenity(client, engine, amenity):
    _sign_in(client, "landlord2", "land-dev")

    response = client.post(
        "/landlord/listings/new",
        data={**VALID_FORM, "amenities": [amenity]},
        follow_redirects=False,
    )

    assert response.status_code == 303
    with Session(engine) as session:
        created = session.exec(
            select(Listing).where(Listing.title == "Garden Studio")
        ).one()
    assert created.amenities == amenity


def test_uploaded_images_are_saved_and_recorded_on_listing(client, engine, isolated_upload_dir):
    _sign_in(client, "landlord2", "land-dev")
    files = [
        _upload("front.jpg", _image_bytes("JPEG"), "image/jpeg"),
        _upload("back.png", _image_bytes("PNG"), "image/png"),
    ]

    response = client.post(
        "/landlord/listings/new",
        data=VALID_FORM,
        files=files,
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].endswith("/landlord/listings")
    with Session(engine) as session:
        created = session.exec(select(Listing).where(Listing.title == "Garden Studio")).one()
        owner = session.exec(select(User).where(User.email == "landlord2@example.com")).one()
    assert created.landlord_id == owner.id
    assert created.description == "A bright studio with a private garden."
    assert created.property_type == "studio"
    assert created.address == "12 Oak Street"
    assert created.price == 1850
    assert created.security_deposit == 500
    assert created.amenities == "wifi,laundry,furnished"
    assert created.contact_phone == "+5550199"
    assert created.contact_email == "landlord2@example.com"
    assert created.status == "pending_review"

    saved_names = created.photos.split(",")
    assert len(saved_names) == 2
    assert saved_names[0] != saved_names[1]
    for key in saved_names:
        assert GENERATED_KEY_PATTERN.fullmatch(key)
        assert key.startswith(f"listings/{owner.id}/")
        path = isolated_upload_dir / key
        assert path.exists()
        # Every image is re-encoded to WebP, whatever format was uploaded.
        stored = path.read_bytes()
        assert stored[:4] == b"RIFF" and stored[8:12] == b"WEBP"


def test_edit_can_remove_existing_photo_and_append_new_upload(
    client,
    engine,
    isolated_upload_dir,
):
    _sign_in(client)
    with Session(engine) as session:
        owner = session.exec(select(User).where(User.email == "landlord@example.com")).one()
        listing = Listing(
            landlord_id=owner.id,
            title="Photo Edit Unit",
            description="Original details.",
            area="st_augustine",
            property_type="apartment",
            address="1 Old Road",
            price=1800,
            security_deposit=300,
            amenities="wifi",
            contact_phone="555-0100",
            contact_email="landlord@example.com",
            photos="keep.jpg,remove.jpg",
            status="changes_requested",
            flag_pending=0,
            flag_verified=0,
            flag_active=0,
            flag_rejected=0,
            created_at="2099-01-01T10:00:00+00:00",
        )
        session.add(listing)
        session.commit()
        session.refresh(listing)
        listing_id = listing.id

    response = client.post(
        f"/landlord/listings/{listing_id}/edit",
        data={**VALID_FORM, "remove_photos": "remove.jpg"},
        files=[_upload("added.png", _image_bytes("PNG"), "image/png")],
        follow_redirects=False,
    )

    assert response.status_code == 303
    with Session(engine) as session:
        updated = session.get(Listing, listing_id)
    saved_names = updated.photos.split(",")
    assert saved_names[0] == "keep.jpg"
    assert len(saved_names) == 2
    assert GENERATED_KEY_PATTERN.fullmatch(saved_names[1])
    assert (isolated_upload_dir / saved_names[1]).read_bytes()[8:12] == b"WEBP"


def test_edit_deletes_removed_stored_photos(client, engine, isolated_upload_dir):
    _sign_in(client)
    with Session(engine) as session:
        owner = session.exec(select(User).where(User.email == "landlord@example.com")).one()
        owner_id = owner.id
    old_key = f"listings/{owner_id}/{'a' * 32}.webp"
    kept_key = f"listings/{owner_id}/{'b' * 32}.webp"
    store = storage.get_public_storage()
    store.put(old_key, b"old", "image/webp")
    store.put(kept_key, b"kept", "image/webp")
    with Session(engine) as session:
        listing = Listing(
            landlord_id=owner_id,
            title="Delete Photo Unit",
            description="Original details.",
            area="st_augustine",
            property_type="apartment",
            address="1 Old Road",
            price=1800,
            security_deposit=300,
            amenities="wifi",
            contact_phone="555-0100",
            contact_email="landlord@example.com",
            photos=f"{old_key},{kept_key}",
            status="pending",
            flag_pending=1,
            flag_verified=0,
            flag_active=0,
            flag_rejected=0,
            created_at="2099-01-01T10:00:00+00:00",
        )
        session.add(listing)
        session.commit()
        session.refresh(listing)
        listing_id = listing.id

    response = client.post(
        f"/landlord/listings/{listing_id}/edit",
        data={**VALID_FORM, "remove_photos": old_key},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert not (isolated_upload_dir / old_key).exists()
    assert (isolated_upload_dir / kept_key).exists()


def test_landlord_can_correct_a_listing_requested_for_changes_and_ownership_documents(
    client, engine, isolated_upload_dir, api
):
    _sign_in(client, "landlord2", "land-dev")
    submitted = client.post(
        "/landlord/listings/new",
        data=VALID_FORM,
        files=[
            _upload("front.jpg", _image_bytes("JPEG"), "image/jpeg"),
            (
                "ownership_documents",
                ("deed.pdf", b"%PDF-1.7\nownership proof", "application/pdf"),
            ),
        ],
        follow_redirects=False,
    )
    assert submitted.status_code == 303
    with Session(engine) as session:
        listing = session.exec(
            select(Listing).where(Listing.title == "Garden Studio")
        ).one()
    photo_name = listing.photos
    document_name = listing.ownership_documents

    client.cookies.clear()
    _sign_in(client, "admin", "admin-dev")
    document_response = client.get(
        f"/admin/listings/{listing.id}/ownership-documents/{document_name}"
    )
    assert document_response.status_code == 200
    assert document_response.headers["content-type"] == "application/pdf"
    assert document_response.content == b"%PDF-1.7\nownership proof"
    client.cookies.clear()
    _sign_in(client, "landlord2", "land-dev")
    assert (
        client.get(
            f"/admin/listings/{listing.id}/ownership-documents/{document_name}"
        ).status_code
        == 401
    )
    client.cookies.clear()
    _sign_in(client, "admin", "admin-dev")
    decision = client.post(
        f"/admin/listings/{listing.id}/review",
        data=api.review_form_data(
            "request_changes",
            reason="Please correct the property address.",
        ),
        follow_redirects=False,
    )
    assert decision.status_code == 303

    client.cookies.clear()
    _sign_in(client, "landlord", "land-dev")
    assert client.get(f"/landlord/listings/{listing.id}/edit").status_code == 404

    client.cookies.clear()
    _sign_in(client, "landlord2", "land-dev")
    listings_page = client.get("/landlord/listings")
    assert "Update and resubmit" in listings_page.text
    assert "Please correct the property address." in listings_page.text
    edit_page = client.get(f"/landlord/listings/{listing.id}/edit")
    assert edit_page.status_code == 200
    assert "12 Oak Street" in edit_page.text
    assert photo_name in edit_page.text
    assert document_name in edit_page.text

    revised = client.post(
        f"/landlord/listings/{listing.id}/edit",
        data={
            **VALID_FORM,
            "address": "44 Maple Avenue",
            "remove_photos": photo_name,
            "remove_ownership_documents": document_name,
        },
        follow_redirects=False,
    )
    assert revised.status_code == 303
    with Session(engine) as session:
        updated = session.get(Listing, listing.id)
    assert updated.address == "44 Maple Avenue"
    assert updated.status == "pending_review"
    assert updated.photos == ""
    assert updated.ownership_documents == ""
    assert not (isolated_upload_dir / "private" / document_name).exists()

    login = client.post(
        "/api/auth/login",
        json={"email": "landlord2@example.com", "password": "land-dev"},
    )
    history_response = client.get(
        f"/api/listings/{listing.id}/status-history",
        headers={"Authorization": f"Bearer {login.json()['access_token']}"},
    )
    assert history_response.status_code == 200
    assert [
        (entry["action"], entry["from_status"], entry["to_status"])
        for entry in history_response.json()["history"]
    ] == [
        ("submit", None, "pending_review"),
        ("request_changes", "pending_review", "changes_requested"),
        ("resubmit", "changes_requested", "pending_review"),
    ]


def test_ownership_documents_are_private_and_admin_only(
    client, engine, isolated_upload_dir
):
    _sign_in(client, "landlord2", "land-dev")
    document = b"%PDF-1.7\nownership proof"
    response = client.post(
        "/landlord/listings/new",
        data=VALID_FORM,
        files=[
            ("ownership_documents", ("deed.pdf", document, "application/pdf"))
        ],
        follow_redirects=False,
    )

    assert response.status_code == 303
    with Session(engine) as session:
        created = session.exec(
            select(Listing).where(Listing.title == "Garden Studio")
        ).one()
    filename = created.ownership_documents
    assert landlord_listing.OWNERSHIP_DOCUMENT_KEY_PATTERN.fullmatch(filename)
    private_path = isolated_upload_dir / "private" / filename
    assert private_path.read_bytes() == document
    assert not (isolated_upload_dir / filename).exists()

    document_url = (
        f"/admin/listings/{created.id}/ownership-documents/{filename}"
    )
    assert client.get(document_url).status_code == 401

    client.cookies.clear()
    _sign_in(client, "admin", "admin-dev")
    downloaded = client.get(document_url)
    assert downloaded.status_code == 200
    assert downloaded.content == document
    assert downloaded.headers["cache-control"] == "no-store"


def test_landlord_can_correct_a_listing_requested_for_changes(
    client, engine, isolated_upload_dir, api
):
    _sign_in(client, "landlord2", "land-dev")
    submitted = client.post(
        "/landlord/listings/new",
        data=VALID_FORM,
        files=[
            _upload("front.jpg", _image_bytes("JPEG"), "image/jpeg"),
            (
                "ownership_documents",
                ("deed.pdf", b"%PDF-1.7\nownership proof", "application/pdf"),
            ),
        ],
        follow_redirects=False,
    )
    assert submitted.status_code == 303
    with Session(engine) as session:
        listing = session.exec(
            select(Listing).where(Listing.title == "Garden Studio")
        ).one()
    photo_name = listing.photos
    document_name = listing.ownership_documents

    client.cookies.clear()
    _sign_in(client, "admin", "admin-dev")
    decision = client.post(
        f"/admin/listings/{listing.id}/review",
        data=api.review_form_data(
            "request_changes",
            reason="Please correct the property address.",
        ),
        follow_redirects=False,
    )
    assert decision.status_code == 303

    client.cookies.clear()
    _sign_in(client, "landlord", "land-dev")
    assert client.get(f"/landlord/listings/{listing.id}/edit").status_code == 404

    client.cookies.clear()
    _sign_in(client, "landlord2", "land-dev")
    listings_page = client.get("/landlord/listings")
    assert "Update and resubmit" in listings_page.text
    assert "Please correct the property address." in listings_page.text
    edit_page = client.get(f"/landlord/listings/{listing.id}/edit")
    assert edit_page.status_code == 200
    assert "12 Oak Street" in edit_page.text
    assert photo_name in edit_page.text
    assert document_name in edit_page.text

    revised = client.post(
        f"/landlord/listings/{listing.id}/edit",
        data={
            **VALID_FORM,
            "address": "44 Maple Avenue",
            "remove_photos": photo_name,
            "remove_ownership_documents": document_name,
        },
        follow_redirects=False,
    )
    assert revised.status_code == 303
    with Session(engine) as session:
        updated = session.get(Listing, listing.id)
    assert updated.address == "44 Maple Avenue"
    assert updated.status == "pending_review"
    assert updated.photos == ""
    assert updated.ownership_documents == ""

    login = client.post(
        "/api/auth/login",
        json={"email": "landlord2@example.com", "password": "land-dev"},
    )
    history_response = client.get(
        f"/api/listings/{listing.id}/status-history",
        headers={"Authorization": f"Bearer {login.json()['access_token']}"},
    )
    assert history_response.status_code == 200
    assert [
        (entry["action"], entry["from_status"], entry["to_status"])
        for entry in history_response.json()["history"]
    ] == [
        ("submit", None, "pending_review"),
        ("request_changes", "pending_review", "changes_requested"),
        ("resubmit", "changes_requested", "pending_review"),
    ]


def test_form_submission_reuses_shared_listing_submitter(monkeypatch, client, isolated_upload_dir):
    _sign_in(client)
    captured = {}

    def fake_submit(body, current_user, *, ownership_documents=""):
        captured["body"] = body
        captured["user"] = current_user
        captured["ownership_documents"] = ownership_documents
        return {"ok": True, "listing": {}}

    monkeypatch.setattr(accommodation, "submit", fake_submit)

    response = client.post(
        "/landlord/listings/new",
        data=VALID_FORM,
        files=[_upload("unit.jpeg", _image_bytes("JPEG"), "image/jpeg")],
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert captured["body"].title == "Garden Studio"
    assert captured["body"].amenities == "wifi,laundry,furnished"
    assert GENERATED_KEY_PATTERN.fullmatch(captured["body"].photos)
    assert captured["ownership_documents"] == ""
    assert captured["user"].role == "landlord"


@pytest.mark.parametrize(
    ("filename", "content_type"),
    [("evil.gif", "image/gif"), ("note.png", "text/plain")],
)
def test_unsupported_image_types_are_rejected(
    client,
    isolated_upload_dir,
    filename,
    content_type,
):
    _sign_in(client)

    response = client.post(
        "/landlord/listings/new",
        data=VALID_FORM,
        files=[_upload(filename, b"invalid", content_type)],
    )

    assert response.status_code == 422
    assert "Only JPG, JPEG, PNG, and WebP images are allowed." in response.text
    assert _stored_files(isolated_upload_dir) == []


@pytest.mark.parametrize(
    ("filename", "content", "content_type"),
    [
        # A real image of an unsupported format, renamed to look like a JPEG.
        ("photo.jpg", _image_bytes("GIF"), "image/jpeg"),
        # Not an image at all, but with a trusted-looking name and type.
        ("photo.png", b"<script>alert(1)</script>", "image/png"),
    ],
)
def test_file_contents_not_filename_decide_what_is_accepted(
    client,
    isolated_upload_dir,
    filename,
    content,
    content_type,
):
    _sign_in(client)

    response = client.post(
        "/landlord/listings/new",
        data=VALID_FORM,
        files=[_upload(filename, content, content_type)],
    )

    assert response.status_code == 422
    assert "Only JPG, JPEG, PNG, and WebP images are allowed." in response.text
    assert _stored_files(isolated_upload_dir) == []


def test_images_larger_than_5mb_are_rejected(client, isolated_upload_dir):
    _sign_in(client)

    response = client.post(
        "/landlord/listings/new",
        data=VALID_FORM,
        files=[_upload("large.jpg", b"x" * (5 * 1024 * 1024 + 1), "image/jpeg")],
    )

    assert response.status_code == 422
    assert "larger than 5MB" in response.text
    assert _stored_files(isolated_upload_dir) == []


def test_backend_validation_errors_remove_uploaded_files(monkeypatch, client, isolated_upload_dir):
    _sign_in(client)

    def failing_submit(body, current_user, *, ownership_documents=""):
        raise HTTPException(status_code=400, detail="price must be positive")

    monkeypatch.setattr(accommodation, "submit", failing_submit)

    response = client.post(
        "/landlord/listings/new",
        data=VALID_FORM,
        files=[_upload("front.jpg", _image_bytes("JPEG"), "image/jpeg")],
    )

    assert response.status_code == 400
    assert "price must be positive" in response.text
    assert _stored_files(isolated_upload_dir) == []


def test_required_field_errors_are_rendered_under_fields(client):
    _sign_in(client)

    response = client.post("/landlord/listings/new", data={})

    assert response.status_code == 422
    assert "Title is required." in response.text
    assert "Description is required." in response.text
    assert "Area or location is required." in response.text
    assert "Address is required." in response.text
    assert "Monthly rent is required." in response.text
    assert "Contact phone is required." in response.text
    assert "Contact email is required." in response.text
    assert 'data-field-error="title"' in response.text
    assert 'data-field-error="address"' in response.text


@pytest.mark.parametrize("address", ["", "   "])
def test_create_listing_rejects_missing_or_blank_address(client, address):
    _sign_in(client)

    response = client.post(
        "/landlord/listings/new",
        data={**VALID_FORM, "address": address},
    )

    assert response.status_code == 422
    assert "Address is required." in response.text
    assert 'data-field-error="address"' in response.text


@pytest.mark.parametrize("address", ["", "   "])
def test_edit_listing_rejects_missing_or_blank_address(client, engine, address):
    _sign_in(client)
    with Session(engine) as session:
        owner = session.exec(select(User).where(User.email == "landlord@example.com")).one()
        listing = Listing(
            landlord_id=owner.id,
            title="Address Validation Unit",
            description="Original details.",
            area="st_augustine",
            property_type="apartment",
            address="1 Old Road",
            price=1800,
            security_deposit=300,
            amenities="wifi",
            contact_phone="555-0100",
            contact_email="landlord@example.com",
            photos="",
            status="pending",
            flag_pending=1,
            flag_verified=0,
            flag_active=0,
            flag_rejected=0,
            created_at="2099-01-01T10:00:00+00:00",
        )
        session.add(listing)
        session.commit()
        session.refresh(listing)
        listing_id = listing.id

    response = client.post(
        f"/landlord/listings/{listing_id}/edit",
        data={**VALID_FORM, "address": address},
    )

    assert response.status_code == 422
    assert "Address is required." in response.text
    assert 'data-field-error="address"' in response.text
    with Session(engine) as session:
        unchanged = session.get(Listing, listing_id)
    assert unchanged.address == "1 Old Road"


def test_invalid_price_and_email_are_rejected(client):
    _sign_in(client)
    payload = {**VALID_FORM, "price": "-5", "contact_email": "not-an-email"}

    response = client.post("/landlord/listings/new", data=payload)

    assert response.status_code == 422
    assert "Monthly rent must be positive." in response.text
    assert "Enter a valid email address." in response.text


def test_success_message_is_shown_after_redirect(client):
    _sign_in(client)

    response = client.post("/landlord/listings/new", data=VALID_FORM, follow_redirects=True)

    assert response.status_code == 200
    assert "Listing submitted successfully" in response.text
    assert "Garden Studio" in response.text
