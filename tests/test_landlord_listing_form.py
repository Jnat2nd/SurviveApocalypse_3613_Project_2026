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

VALID_FORM = {
    "title": "Garden Studio",
    "description": "A bright studio with a private garden.",
    "area": "st_augustine",
    "property_type": "studio",
    "address": "12 Oak Street",
    "price": "1850",
    "security_deposit": "500",
    "utilities_included": "yes",
    "amenities": ["wifi", "laundry", "furnished"],
    "contact_phone": "1 (555) 555-0199",
    "contact_email": "landlord2@example.com",
}

GENERATED_NAME_PATTERN = re.compile(r"^[0-9a-f]{32}\.(jpg|jpeg|png|webp)$")


@pytest.fixture
def isolated_upload_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(landlord_listing, "UPLOAD_DIR", tmp_path)
    document_dir = tmp_path / "ownership_documents"
    monkeypatch.setattr(landlord_listing, "OWNERSHIP_DOCUMENT_DIR", document_dir)
    return tmp_path


def _image_bytes(image_format):
    image = Image.new("RGB", (1, 1), color="blue")
    output = BytesIO()
    image.save(output, format=image_format)
    return output.getvalue()


def _upload(filename, content=b"image-bytes", content_type="image/jpeg"):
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


def test_uploads_use_existing_static_image_directory():
    assert landlord_listing.UPLOAD_DIR == Path("app/static/img")


def test_unauthenticated_visitor_is_redirected_to_login(client):
    response = client.get("/landlord/listings/new", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].endswith("/login")


def test_student_and_admin_are_redirected_to_dashboards(client):
    _sign_in(client, "student", "stud-dev")
    student_response = client.get("/landlord/listings/new", follow_redirects=False)
    assert student_response.status_code == 303
    assert student_response.headers["location"].endswith("/app")

    client.cookies.clear()
    _sign_in(client, "admin", "admin-dev")
    admin_response = client.get("/landlord/listings/new", follow_redirects=False)
    assert admin_response.status_code == 303
    assert admin_response.headers["location"].endswith("/admin")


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
    assert 'name="amenities" value="water_included"' in response.text
    assert 'name="amenities" value="security"' in response.text
    assert 'name="amenities" value="electricity_included"' in response.text
    assert 'name="amenities" value="shared_bathroom"' in response.text
    assert 'name="amenities" value="shared_bedroom"' in response.text
    assert 'name="utilities_included"' in response.text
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
    assert 'class="input-group-text" aria-hidden="true">+</span>' in response.text
    assert 'pattern="^(?:[0-9\\s.\\-()]){7,20}$"' in response.text
    assert 'placeholder="1 (555) 555-0199"' in response.text
    assert "Submit Listing" in response.text
    assert 'id="selected-photos"' in response.text
    assert 'id="selected-documents"' in response.text


@pytest.mark.parametrize(
    "amenity", ["security_cameras", "water_included", "electricity_included"]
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
    front_bytes = _image_bytes("JPEG")
    back_bytes = _image_bytes("PNG")
    files = [
        _upload("front.jpg", front_bytes, "image/jpeg"),
        _upload("back.png", back_bytes, "image/png"),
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
    assert created.utilities_included == "yes"
    assert created.amenities == "wifi,laundry,furnished"
    assert created.contact_phone == "+15555550199"
    assert created.contact_email == "landlord2@example.com"
    assert created.status == "pending_review"

    saved_names = created.photos.split(",")
    assert len(saved_names) == 2
    assert saved_names[0] != saved_names[1]
    for name, expected_bytes, expected_suffix in zip(
        saved_names,
        [front_bytes, back_bytes],
        [".jpg", ".png"],
    ):
        assert GENERATED_NAME_PATTERN.fullmatch(name)
        assert name.endswith(expected_suffix)
        path = isolated_upload_dir / name
        assert path.exists()
        assert path.read_bytes() == expected_bytes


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
            utilities_included="no",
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
    assert saved_names[1].endswith(".png")
    assert (isolated_upload_dir / saved_names[1]).read_bytes() == _image_bytes("PNG")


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
    assert re.fullmatch(r"[0-9a-f]{32}\.pdf", filename)
    private_path = (
        landlord_listing.OWNERSHIP_DOCUMENT_DIR / filename
    )
    assert private_path.read_bytes() == document
    assert private_path.parent != landlord_listing.UPLOAD_DIR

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

    monkeypatch.setattr(accommodation, "submit_listing", fake_submit)

    response = client.post(
        "/landlord/listings/new",
        data={**VALID_FORM, "contact_phone": "1 (555). 555-0199"},
        files=[_upload("unit.jpeg", _image_bytes("JPEG"), "image/jpeg")],
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert captured["body"].title == "Garden Studio"
    assert captured["body"].amenities == "wifi,laundry,furnished"
    assert captured["body"].contact_phone == "+15555550199"
    assert GENERATED_NAME_PATTERN.fullmatch(captured["body"].photos)
    assert captured["body"].photos.endswith(".jpeg")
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
    assert list(isolated_upload_dir.iterdir()) == []


def test_images_larger_than_5mb_are_rejected(client, isolated_upload_dir):
    _sign_in(client)

    response = client.post(
        "/landlord/listings/new",
        data=VALID_FORM,
        files=[_upload("large.jpg", b"x" * (5 * 1024 * 1024 + 1), "image/jpeg")],
    )

    assert response.status_code == 422
    assert "larger than 5MB" in response.text
    assert list(isolated_upload_dir.iterdir()) == []


@pytest.mark.parametrize(
    ("filename", "content", "content_type"),
    [
        ("not-an-image.jpg", b"not an image", "image/jpeg"),
        ("wrong-extension.png", _image_bytes("JPEG"), "image/png"),
        ("wrong-content-type.jpg", _image_bytes("JPEG"), "image/png"),
    ],
)
def test_images_with_invalid_content_or_mismatched_type_are_rejected(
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
    assert (
        "is not a valid image" in response.text
        or "contents do not match its file type" in response.text
    )
    assert list(isolated_upload_dir.iterdir()) == []


def test_backend_validation_errors_remove_uploaded_files(monkeypatch, client, isolated_upload_dir):
    _sign_in(client)

    def failing_submit(body, current_user, *, ownership_documents=""):
        raise HTTPException(status_code=400, detail="price must be positive")

    monkeypatch.setattr(accommodation, "submit_listing", failing_submit)

    response = client.post(
        "/landlord/listings/new",
        data=VALID_FORM,
        files=[_upload("front.jpg", _image_bytes("JPEG"), "image/jpeg")],
    )

    assert response.status_code == 400
    assert "price must be positive" in response.text
    assert list(isolated_upload_dir.iterdir()) == []


def test_required_field_errors_are_rendered_under_fields(client):
    _sign_in(client)

    response = client.post("/landlord/listings/new", data={})

    assert response.status_code == 422
    assert "Title is required." in response.text
    assert "Description is required." in response.text
    assert "Area or location is required." in response.text
    assert "Monthly rent is required." in response.text
    assert "Contact phone is required." in response.text
    assert "Contact email is required." in response.text
    assert 'data-field-error="title"' in response.text


def test_invalid_price_and_email_are_rejected(client):
    _sign_in(client)
    payload = {**VALID_FORM, "price": "-5", "contact_email": "not-an-email"}

    response = client.post("/landlord/listings/new", data=payload)

    assert response.status_code == 422
    assert "Monthly rent must be positive." in response.text
    assert "Enter a valid email address." in response.text


def test_malformed_email_with_consecutive_dots_is_rejected(client):
    _sign_in(client)

    response = client.post(
        "/landlord/listings/new",
        data={**VALID_FORM, "contact_email": "first..last@example.com"},
    )

    assert response.status_code == 422
    assert "Enter a valid email address." in response.text


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("property_type", "spaceship", "Select a valid property type."),
        (
            "utilities_included",
            "sometimes",
            "Select yes or no for utilities included.",
        ),
    ],
)
def test_manipulated_select_values_are_rejected(client, field, value, error):
    _sign_in(client)

    response = client.post(
        "/landlord/listings/new",
        data={**VALID_FORM, field: value},
    )

    assert response.status_code == 422
    assert error in response.text


def test_manipulated_amenity_is_reported_instead_of_silently_dropped(client):
    _sign_in(client)

    response = client.post(
        "/landlord/listings/new",
        data={**VALID_FORM, "amenities": ["wifi", "pool"]},
    )

    assert response.status_code == 422
    assert "Select only amenities listed in the form." in response.text


@pytest.mark.parametrize(
    ("contact_phone", "error"),
    [
        ("1 (555) 01ab", "digits and common separators"),
        ("01234567", "valid international phone number"),
        ("123456", "digits and common separators"),
    ],
)
def test_invalid_phone_numbers_are_rejected(client, contact_phone, error):
    _sign_in(client)

    response = client.post(
        "/landlord/listings/new",
        data={**VALID_FORM, "contact_phone": contact_phone},
    )

    assert response.status_code == 422
    assert error in response.text


def test_success_message_is_shown_after_redirect(client):
    _sign_in(client)

    response = client.post("/landlord/listings/new", data=VALID_FORM, follow_redirects=True)

    assert response.status_code == 200
    assert "Listing submitted successfully" in response.text
    assert "Garden Studio" in response.text
