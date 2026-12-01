import pytest
from fastapi.testclient import TestClient

from app.main import app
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


def test_non_student_receives_forbidden_page():
    client = _signed_in_client("landlord", "land-dev")

    response = client.get("/app/listings")

    assert response.status_code == 403
    assert "students only" in response.text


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
