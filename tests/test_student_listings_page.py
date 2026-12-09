import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.main import app
from app.models.listing import Listing
from app.routers import user_home
from app.seed import seed


@pytest.fixture(scope="module", autouse=True)
def seed_database():
    seed(reset=True)


def _signed_in_client(username="student", password="stud-dev"):
    client = TestClient(app)
    response = client.post(
        "/login",
        data={"username": username, "password": password},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "access_token" in client.cookies
    return client


def test_student_listings_link_points_to_ssr_page():
    client = _signed_in_client()

    response = client.get("/app")

    assert response.status_code == 200
    assert 'href="/app/listings"' in response.text
    assert "/api/student/listings" not in response.text


def test_authenticated_user_can_access_listings_page():
    client = _signed_in_client()

    response = client.get("/app/listings")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "Student listings" in response.text


def test_listings_page_renders_listing_fields():
    client = _signed_in_client()

    response = client.get("/app/listings")

    assert "Verified Active Flat" in response.text
    assert '<p class="text-uppercase small fw-semibold text-body-secondary mb-1">St. Augustine</p>' in response.text
    assert "3500" not in response.text
    assert "wifi,parking" not in response.text
    assert "St. Augustine" in response.text
    assert "TT$ 3,500 / month" in response.text
    assert "WiFi" in response.text
    assert "Parking" in response.text
    assert "Showing " in response.text
    assert "listing" in response.text
    assert "555-0100" in response.text
    assert "landlord@example.com" in response.text
    assert "Pending Unit" not in response.text


def test_listing_card_links_to_student_listing_details():
    client = _signed_in_client()

    response = client.get("/app/listings")

    assert response.status_code == 200
    assert "/app/listings/" in response.text
    assert "View Details" in response.text


def test_student_listing_detail_shows_full_listing_and_gallery(client, engine):
    with Session(engine) as session:
        listing = session.exec(
            select(Listing).where(Listing.title == "Verified Active Flat")
        ).one()
        listing.description = "A bright home near campus."
        listing.property_type = "apartment"
        listing.address = "7 College Road"
        session.add(listing)
        session.commit()
        listing_id = listing.id

    login_response = client.post(
        "/login",
        data={"username": "student", "password": "stud-dev"},
        follow_redirects=False,
    )
    assert login_response.status_code == 303

    response = client.get(f"/app/listings/{listing_id}")

    assert response.status_code == 200
    assert "Verified Active Flat" in response.text
    assert "St. Augustine" in response.text
    assert "TT$ 3,500 / month" in response.text
    assert "A bright home near campus." in response.text
    assert "Apartment" in response.text
    assert "7 College Road" in response.text
    assert "WiFi" in response.text
    assert "Parking" in response.text
    assert "landlord@example.com" in response.text
    assert "555-0100" in response.text
    assert "listing-gallery--large" in response.text
    for photo in (
        "verified-active-flat-01.webp",
        "verified-active-flat-02.webp",
        "verified-active-flat-03.webp",
    ):
        assert f"/static/img/listings/seeded/{photo}" in response.text


def test_student_cannot_open_non_active_listing_details(client, engine):
    with Session(engine) as session:
        listing = session.exec(
            select(Listing).where(Listing.title == "Pending Unit")
        ).one()
        listing_id = listing.id
    client.post(
        "/login",
        data={"username": "student", "password": "stud-dev"},
        follow_redirects=False,
    )

    response = client.get(f"/app/listings/{listing_id}")

    assert response.status_code == 404


def test_listing_cards_show_photo_carousel_or_house_fallback(tmp_path, monkeypatch):
    client = _signed_in_client()
    (tmp_path / "front.jpg").write_bytes(b"front-image")
    (tmp_path / "back.png").write_bytes(b"back-image")
    monkeypatch.setattr(user_home, "LISTING_IMAGE_DIR", tmp_path)
    monkeypatch.setattr(
        user_home.listing_service,
        "browse_for_students",
        lambda *_args, **_kwargs: {
            "ok": True,
            "listings": [
                {
                    "id": 901,
                    "title": "Photo Property",
                    "area": "st_augustine",
                    "price": 1800,
                    "amenities": "wifi",
                    "photos": "front.jpg,back.png",
                    "contact_email": "owner@example.com",
                    "contact_phone": "555-0100",
                },
                {
                    "id": 902,
                    "title": "No Photo Property",
                    "area": "mount_hope",
                    "price": 1500,
                    "amenities": "",
                    "photos": "missing.jpg",
                    "contact_email": "another-owner@example.com",
                    "contact_phone": "555-0101",
                },
            ],
        },
    )

    response = client.get("/app/listings")

    assert response.status_code == 200
    assert response.text.count('data-listing-gallery aria-label="Photo Property photos"') == 1
    assert 'src="http://testserver/static/img/front.jpg"' in response.text
    assert 'src="http://testserver/static/img/back.png"' in response.text
    assert "Next photo of Photo Property" in response.text
    assert 'role="img" aria-label="No photos available for No Photo Property"' in response.text
    assert "<svg viewBox=\"0 0 96 80\"" in response.text


def test_ineligible_student_cannot_view_listing_details(monkeypatch):
    client = _signed_in_client()
    monkeypatch.setattr(
        "app.services.listings.get_user",
        lambda _user_id: {
            "role": "student",
            "student_id": None,
            "provisional": 0,
        },
    )

    response = client.get("/app/listings")

    assert response.status_code == 403
    assert "eligible students only" in response.text
    assert "Verified Active Flat" not in response.text


def test_listings_page_renders_filter_form():
    client = _signed_in_client()

    response = client.get("/app/listings")

    assert response.status_code == 200
    assert 'data-bs-toggle="modal"' in response.text
    assert 'data-bs-target="#listingFiltersModal"' in response.text
    assert 'id="listingFiltersModal"' in response.text
    assert 'modal-dialog-scrollable' in response.text
    assert 'id="listingFiltersModalLabel">Filters</h2>' in response.text
    assert 'document.body.appendChild(listingFiltersModal)' in response.text
    assert 'name="area"' in response.text
    assert 'value="st_augustine"' in response.text
    assert 'value="mount_hope"' in response.text
    assert 'name="max_price"' in response.text
    assert "Maximum price" in response.text
    assert 'name="amenity" type="checkbox" value="wifi"' in response.text
    assert 'name="amenity" type="checkbox" value="air_conditioning"' in response.text
    assert 'name="amenity" type="checkbox" value="desk"' in response.text
    assert 'name="amenity" type="checkbox" value="dishwasher"' in response.text
    assert 'name="amenity" type="checkbox" value="backyard"' in response.text
    assert 'name="sort"' in response.text
    assert 'value="price_asc"' in response.text
    assert "Price ascending" in response.text
    assert 'value="price_desc"' in response.text
    assert "Price descending" in response.text
    assert 'value="security_cameras"' in response.text
    assert "Security Cameras" in response.text
    assert 'value="water"' in response.text
    assert 'value="security_cameras"' in response.text
    assert 'value="electricity"' in response.text
    assert 'value="stove"' in response.text
    assert 'value="shared_bathroom"' in response.text
    assert 'value="shared_bedroom"' in response.text


def test_listings_page_search_matches_listing_text_case_insensitively():
    client = _signed_in_client()

    response = client.get("/app/listings", params={"q": "verified ACTIVE"})

    assert response.status_code == 200
    assert 'id="listing-search"' in response.text
    assert 'value="verified ACTIVE"' in response.text
    assert "Verified Active Flat" in response.text
    assert "Campus View Room" not in response.text
    assert "Showing 1 listing" in response.text


def test_listing_search_preserves_other_filters_in_modal():
    client = _signed_in_client()

    response = client.get(
        "/app/listings",
        params={"q": "Campus", "area": "st_augustine", "max_price": "2000"},
    )

    assert response.status_code == 200
    assert "Campus View Room" in response.text
    assert "Verified Active Flat" not in response.text
    assert '<input type="hidden" name="q" value="Campus">' in response.text


def test_listings_page_ignores_empty_filter_values():
    client = _signed_in_client()

    response = client.get(
        "/app/listings",
        params={"area": "", "max_price": "", "amenity": "", "sort": ""},
    )

    assert response.status_code == 200
    assert "Verified Active Flat" in response.text
    assert "Showing " in response.text
    assert "listing" in response.text


def test_listings_page_applies_checkbox_amenity_filter():
    client = _signed_in_client()

    response = client.get("/app/listings", params=[("amenity", "wifi"), ("amenity", "parking")])

    assert response.status_code == 200
    assert "Verified Active Flat" in response.text
    assert 'name="amenity" type="checkbox" value="wifi" checked' in response.text
    assert 'name="amenity" type="checkbox" value="parking" checked' in response.text


def test_listings_page_rejects_area_outside_allowed_set():
    client = _signed_in_client()

    response = client.get("/app/listings", params={"area": "unknown_area"})

    assert response.status_code == 422
    assert "area must be one of" in response.text
    assert "Verified Active Flat" not in response.text


def test_listings_page_sorts_by_price():
    client = _signed_in_client()

    ascending = client.get("/app/listings", params={"sort": "price_asc"})
    descending = client.get("/app/listings", params={"sort": "price_desc"})

    assert ascending.status_code == 200
    assert descending.status_code == 200
    assert ascending.text.index("Campus View Room") < ascending.text.index(
        "Verified Active Flat"
    )
    assert descending.text.index("Summit Hill Apartment") < descending.text.index(
        "Verified Active Flat"
    )


def test_listings_page_applies_min_price_filter():
    client = _signed_in_client()

    response = client.get("/app/listings", params={"min_price": 3500})

    assert response.status_code == 200
    assert "Verified Active Flat" in response.text
    assert "Campus View Room" not in response.text


def test_listings_page_rejects_negative_min_price():
    client = _signed_in_client()

    response = client.get("/app/listings", params={"min_price": -1})

    assert response.status_code == 422


def test_listings_page_rejects_negative_max_price():
    client = _signed_in_client()

    response = client.get("/app/listings", params={"max_price": -1})

    assert response.status_code == 422


@pytest.mark.parametrize(
    ("username", "password"),
    [("landlord", "land-dev"), ("admin", "admin-dev")],
)
def test_admin_and_landlord_can_view_student_listings(username, password):
    client = _signed_in_client(username, password)
    response = client.get("/app/listings")

    assert response.status_code == 200
    assert "Showing " in response.text
    assert "View Details" in response.text
    assert ">Message</button>" not in response.text


@pytest.mark.parametrize(
    ("username", "password"),
    [("landlord", "land-dev"), ("admin", "admin-dev")],
)
def test_admin_and_landlord_can_view_listing_details_without_message_action(
    username, password
):
    client = _signed_in_client(username, password)

    response = client.get("/app/listings/1")

    assert response.status_code == 200
    assert "Verified Active Flat" in response.text
    assert ">Message</button>" not in response.text


def test_landlord_listings_page_shows_existing_listings():
    client = _signed_in_client("landlord", "land-dev")

    response = client.get("/landlord/listings")

    assert response.status_code == 200
    assert "Landlord listings" in response.text
    assert "Verified Active Flat" in response.text


def test_unauthenticated_request_is_denied():
    response = TestClient(app).get("/app/listings", follow_redirects=False)

    assert response.status_code == 401
    assert response.headers["content-type"].startswith("text/html")
    assert "Sign in required" in response.text


def test_student_api_still_requires_bearer_authentication():
    client = TestClient(app)

    unauthenticated = client.get("/api/student/listings")
    assert unauthenticated.status_code == 401
    assert unauthenticated.json() == {"detail": "Could not validate credentials"}

    browser_client = _signed_in_client()
    cookie_only = browser_client.get("/api/student/listings")
    assert cookie_only.status_code == 401
    assert cookie_only.json() == {"detail": "Could not validate credentials"}

    login = client.post(
        "/api/auth/login",
        json={"email": "student@example.com", "password": "stud-dev"},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]

    bearer = client.get(
        "/api/student/listings",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert bearer.status_code == 200
    assert isinstance(bearer.json()["listings"], list)
