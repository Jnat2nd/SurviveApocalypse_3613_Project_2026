"""Integration tests: API contracts, authentication, persistence, and seeding."""

import json

import jwt
import pytest
from sqlalchemy import inspect, text
from sqlmodel import Session, create_engine, select

import app.database as database_module
from app.config import get_settings
from app.models.listing import Listing
from app.models.listing_status_history import ListingStatusHistory
from app.models.message import Message
from app.models.review_decision import ReviewDecision
from app.models.user import User
from app.repositories.user import UserRepository
from app.schemas.user import RegularUserCreate, UserUpdate
from app.seed import seed
from app.services.lifecycle import visible_to_students
from app.services import listing_review
from app.services.auth_service import AuthService
from app.services.user_service import UserService
from app.utilities.security import verify_password


def _detail(response):
    return response.json()["detail"]


class TestHealthAndPublicApi:
    def test_health_returns_scenario_metadata(self, client):
        response = client.get("/health")

        assert response.status_code == 200
        assert response.json() == {
            "ok": True,
            "status": "ok",
            "scenario": "student-accommodation",
            "version": "0.2.0",
        }

    @pytest.mark.parametrize("path", ["/", "/login", "/register", "/docs"])
    def test_public_pages_render(self, client, path):
        assert client.get(path).status_code == 200

    def test_openapi_documents_scenario_routes(self, client):
        response = client.get("/openapi.json")

        assert response.status_code == 200
        paths = response.json()["paths"]
        assert "/api/auth/login" in paths
        assert "/api/student/listings" in paths
        assert "/api/admin/listings" in paths
        assert "/api/landlord/listings" in paths
        assert "/api/listings/{listing_id}/transition" in paths
        assert "/api/student/messages" in paths
        assert "ownership_documents" not in {
            parameter["name"]
            for parameter in paths["/api/landlord/listings"]["post"].get(
                "parameters", []
            )
        }

    def test_config_panel_is_disabled_by_default(self, client):
        assert client.get("/config/login").status_code == 404
        assert client.get("/config").status_code == 404


class TestAuthenticationEndpoints:
    def test_login_admin_returns_public_user(self, client):
        response = client.post(
            "/api/auth/login",
            json={"email": "admin@example.com", "password": "admin-dev"},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["user"]["role"] == "admin"
        assert "password" not in body["user"]
        assert body["token_type"] == "bearer"

    def test_login_returns_verifiable_bearer_token(self, client):
        response = client.post(
            "/api/auth/login",
            json={"email": "student@example.com", "password": "stud-dev"},
        )

        assert response.status_code == 200
        body = response.json()
        settings = get_settings()
        payload = jwt.decode(
            body["access_token"],
            settings.secret_key,
            algorithms=[settings.jwt_algorithm],
        )
        assert payload["sub"] == str(body["user"]["id"])
        assert payload["role"] == body["user"]["role"]
        assert "exp" in payload

    def test_login_rejects_bad_credentials_with_401_json(self, client):
        response = client.post(
            "/api/auth/login",
            json={"email": "student@example.com", "password": "wrong"},
        )

        assert response.status_code == 401
        assert response.json() == {"detail": "invalid credentials"}

    def test_login_rejects_unknown_email(self, client):
        response = client.post(
            "/api/auth/login",
            json={"email": "nobody@example.com", "password": "stud-dev"},
        )

        assert response.status_code == 401
        assert response.json() == {"detail": "invalid credentials"}

    def test_login_requires_email_and_password(self, client):
        response = client.post("/api/auth/login", json={"email": "student@example.com"})

        assert response.status_code == 422
        assert any(error["loc"] == ["body", "password"] for error in response.json()["detail"])

    @pytest.mark.parametrize(
        ("username", "password", "expected_home"),
        [
            ("admin", "admin-dev", "/admin/listings?status=pending"),
            ("student", "stud-dev", "/app/listings"),
            ("incoming", "stud-dev", "/app/listings"),
            ("landlord", "land-dev", "/landlord/listings"),
            ("landlord2", "land-dev", "/landlord/listings"),
        ],
    )
    def test_html_login_redirects_to_role_primary_page(
        self, client, username, password, expected_home
    ):
        response = client.post(
            "/login",
            data={"username": username, "password": password},
            follow_redirects=False,
        )

        assert response.status_code == 303
        assert expected_home in response.headers["location"]
        assert "access_token" in response.cookies

    @pytest.mark.parametrize(
        ("username", "password", "expected_home"),
        [
            ("admin", "admin-dev", "/admin/listings?status=pending"),
            ("student", "stud-dev", "/app/listings"),
            ("incoming", "stud-dev", "/app/listings"),
            ("landlord", "land-dev", "/landlord/listings"),
            ("landlord2", "land-dev", "/landlord/listings"),
        ],
    )
    def test_home_navigation_points_to_role_primary_page(
        self, client, username, password, expected_home
    ):
        client.post(
            "/login",
            data={"username": username, "password": password},
            follow_redirects=False,
        )

        response = client.get(expected_home)

        assert response.status_code == 200
        assert expected_home in response.text
        assert ">Home</a>" in response.text
        if expected_home == "/landlord/listings":
            assert ">My listings</a>" not in response.text

    def test_api_without_credentials_returns_401_json_with_bearer_challenge(self, client):
        response = client.get("/api/student/listings")

        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"
        assert response.json() == {"detail": "Could not validate credentials"}

    def test_api_with_invalid_bearer_token_returns_401_json(self, client):
        response = client.get(
            "/api/student/listings", headers={"Authorization": "Bearer invalid-token"}
        )

        assert response.status_code == 401
        assert response.json()["detail"] == "Could not validate credentials"

    def test_bearer_token_authenticates_protected_api_routes(self, api):
        assert (
            api.client.get(
                "/api/student/listings", headers=api.headers_for("student")
            ).status_code
            == 200
        )
        assert (
            api.client.get("/api/users", headers=api.headers_for("admin")).status_code
        ) == 200
        assert (
            api.client.get(
                "/api/admin/listings", headers=api.headers_for("admin")
            ).status_code
        ) == 200

        submitted = api.client.post(
            "/api/landlord/listings",
            json={
                "title": "Bearer Auth Unit",
                "area": "st_augustine",
                "price": 1200,
                "amenities": "wifi",
                "contact_phone": "+1 (555) 555-0123",
                "contact_email": "landlord@example.com",
            },
            headers=api.headers_for("landlord"),
        )
        assert submitted.status_code == 200
        assert submitted.json()["listing"]["landlord_id"] is not None

    @pytest.mark.parametrize("role", ["student", "landlord"])
    def test_non_admin_bearer_token_cannot_use_admin_routes(self, api, role):
        headers = api.headers_for(role)

        for path in ("/api/users", "/api/admin/listings"):
            response = api.client.get(path, headers=headers)
            assert response.status_code == 403
            assert _detail(response) == "admin only"

    @pytest.mark.parametrize("role", ["student", "landlord"])
    @pytest.mark.parametrize("decision", ["approve", "request_changes", "reject"])
    def test_non_admin_bearer_token_cannot_review_listings(
        self, api, role, decision
    ):
        listing = api.submit("Admin-only review")

        response = api.transition(
            listing["id"],
            decision,
            api.headers_for(role),
            reason="This decision must be admin-only.",
        )

        assert response.status_code == 403
        assert _detail(response) == "admin only"
        assert api.status(listing["id"]) == "pending_review"

    def test_non_admin_browser_cannot_submit_review_action(self, api):
        listing = api.submit("Browser admin-only review")
        login = api.client.post(
            "/login",
            data={"username": "student", "password": "stud-dev"},
            follow_redirects=False,
        )
        assert login.status_code == 303

        response = api.client.post(
            f"/admin/listings/{listing['id']}/review",
            data={"decision": "request_changes", "reason": "Not authorized."},
            follow_redirects=False,
        )

        assert response.status_code == 401
        assert api.status(listing["id"]) == "pending_review"

    def test_non_api_401_still_renders_sign_in_page(self, client):
        response = client.get("/app")

        assert response.status_code == 401
        assert "Sign in required" in response.text
        assert "Return to sign in" in response.text

    @pytest.mark.skipif(
        get_settings().env.lower() not in {"dev", "development"},
        reason="legacy X-User-Id fallback is development-only",
    )
    def test_legacy_header_still_authenticates_end_to_end_in_development(self, api):
        user_id = api.user_id("student@example.com", "stud-dev")

        response = api.client.get(
            "/api/student/listings", headers={"X-User-Id": str(user_id)}
        )

        assert response.status_code == 200
        assert "listings" in response.json()

    def test_legacy_header_is_rejected_in_production(self, api, monkeypatch):
        from types import SimpleNamespace

        settings = get_settings()
        monkeypatch.setattr(
            "app.dependencies.auth.get_settings",
            lambda: SimpleNamespace(
                secret_key=settings.secret_key,
                jwt_algorithm=settings.jwt_algorithm,
                env="production",
            ),
        )
        user_id = api.user_id("student@example.com", "stud-dev")

        response = api.client.get(
            "/api/student/listings", headers={"X-User-Id": str(user_id)}
        )

        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"


class TestRegistrationRules:
    @staticmethod
    def _register(client, username, email, password, role, *, follow_redirects=False):
        return client.post(
            "/register",
            data={
                "username": username,
                "email": email,
                "password": password,
                "role": role,
            },
            follow_redirects=follow_redirects,
        )

    @staticmethod
    def _user_by_username(engine, username):
        with Session(engine) as session:
            return session.exec(
                select(User).where(User.username == username)
            ).one_or_none()

    def test_student_registration_assigns_student_role(self, client, engine):
        response = self._register(
            client, "johndoe", "john.doe@my.uwi.edu", "secret", "student"
        )

        assert response.status_code == 303
        user = self._user_by_username(engine, "johndoe")
        assert user is not None
        assert user.email == "john.doe@my.uwi.edu"
        assert user.role == "student"

    @pytest.mark.parametrize(
        "email",
        ["john@gmail.com", "john@uwi.edu", "john@my.uwi.edu.evil.com"],
    )
    def test_student_registration_rejects_non_uwi_email(self, client, engine, email):
        response = self._register(
            client, "johndoe", email, "secret", "student", follow_redirects=True
        )

        assert response.status_code == 200
        assert "Students must register with a UWI email ending in @my.uwi.edu." in response.text
        assert self._user_by_username(engine, "johndoe") is None

    @pytest.mark.parametrize(
        "email", ["landlord@gmail.com", "owner@yahoo.com", "property@company.com"]
    )
    def test_landlord_registration_accepts_any_valid_email(self, client, engine, email):
        response = self._register(
            client, "landlorduser", email, "secret", "landlord"
        )

        assert response.status_code == 303
        user = self._user_by_username(engine, "landlorduser")
        assert user is not None
        assert user.email == email
        assert user.role == "landlord"

    @pytest.mark.parametrize("role", ["", "admin"])
    def test_registration_rejects_admin_or_missing_role(self, client, engine, role):
        response = self._register(
            client, "someone", "someone@my.uwi.edu", "secret", role, follow_redirects=True
        )

        assert response.status_code == 200
        assert "Please choose Student or Landlord to register." in response.text
        assert self._user_by_username(engine, "someone") is None

    @pytest.mark.parametrize(
        ("role", "email", "expected_home"),
        [
            ("student", "jane.doe@my.uwi.edu", "/app/listings"),
            ("landlord", "jane@example.com", "/landlord/listings"),
        ],
    )
    def test_registered_users_can_log_in_with_email(
        self, client, role, email, expected_home
    ):
        self._register(client, "janedoe", email, "secret", role)

        response = client.post(
            "/login",
            data={"username": email, "password": "secret"},
            follow_redirects=False,
        )

        assert response.status_code == 303
        assert expected_home in response.headers["location"]
        assert "access_token" in response.cookies


class TestListingEndpoints:
    def test_student_browse_returns_only_visible_listings(self, api):
        response = api.client.get(
            "/api/student/listings", headers=api.headers_for("student")
        )

        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is True
        titles = [listing["title"] for listing in body["listings"]]
        assert "Verified Active Flat" in titles
        assert "Pending Unit" not in titles
        assert all(
            listing["status"] in {"active", "approved"}
            for listing in body["listings"]
        )

    def test_admin_list_returns_all_listings_without_ok_key(self, api):
        response = api.client.get(
            "/api/admin/listings", headers=api.headers_for("admin")
        )

        assert response.status_code == 200
        body = response.json()
        assert "ok" not in body
        assert {item["status"] for item in body["listings"]} >= {
            "active",
            "pending_review",
        }

    def test_users_endpoint_excludes_password_and_role(self, api):
        response = api.client.get("/api/users", headers=api.headers_for("admin"))

        assert response.status_code == 200
        users = response.json()
        assert {
            "admin@example.com",
            "student@example.com",
            "incoming@example.com",
            "landlord@example.com",
            "landlord2@example.com",
        } <= {user["email"] for user in users}
        assert all(set(user) == {"id", "username", "email"} for user in users)

    def test_student_cannot_message_pending_listing(self, api):
        pending = api.admin_listing("Pending Unit")

        response = api.client.post(
            "/api/student/messages",
            json={"listing_id": pending["id"], "body": "Is this still available?"},
            headers=api.headers_for("student"),
        )

        assert response.status_code == 400
        assert "not available for messaging" in _detail(response)

    def test_admin_review_queue_can_record_a_decision(self, api):
        listing = api.submit("Admin Queue Listing")
        login = api.client.post(
            "/login",
            data={"username": "admin", "password": "admin-dev"},
            follow_redirects=False,
        )
        assert login.status_code == 303

        page = api.client.get("/admin/listings")
        assert page.status_code == 200
        assert "Admin Queue Listing" in page.text
        assert "Approve and publish" not in page.text

        detail = api.client.get(f"/admin/listings/{listing['id']}")
        assert detail.status_code == 200
        assert "Approve and publish" in detail.text

        response = api.client.post(
            f"/admin/listings/{listing['id']}/review",
            data=api.review_form_data(
                "request_changes",
                reason="Please verify the address.",
            ),
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["location"].endswith(
            f"/admin/listings/{listing['id']}"
        )
        assert api.status(listing["id"]) == "changes_requested"

    def test_admin_review_page_renders_every_checklist_item_and_requires_selection(
        self, api
    ):
        listing = api.submit("Checklist Required Listing")
        login = api.client.post(
            "/login",
            data={"username": "admin", "password": "admin-dev"},
            follow_redirects=False,
        )
        assert login.status_code == 303

        page = api.client.get("/admin/listings")
        assert page.status_code == 200
        assert "Verification checklist" not in page.text
        detail = api.client.get(f"/admin/listings/{listing['id']}")
        assert detail.status_code == 200
        assert "Preview of submission" in detail.text
        assert "List of submission fields" in detail.text
        assert "Proof of ownership" not in detail.text
        assert "ownership_documents" not in detail.text
        for field in listing_review.CHECKLIST_FIELDS:
            assert f'data-checklist-field="{field["key"]}"' in detail.text
            assert f'name="reviewed_field_{field["key"]}"' in detail.text

        incomplete = api.client.post(
            f"/admin/listings/{listing['id']}/review",
            data={"decision": "approve", "reason": ""},
            follow_redirects=False,
        )
        assert incomplete.status_code == 303
        assert api.status(listing["id"]) == "pending_review"

    def test_approved_seeded_listing_checks_fields_with_submission_values(self, api):
        listing = api.admin_listing("Garden Flat", "approved")
        login = api.client.post(
            "/login",
            data={"username": "admin", "password": "admin-dev"},
            follow_redirects=False,
        )
        assert login.status_code == 303

        detail = api.client.get(f"/admin/listings/{listing['id']}")
        assert detail.status_code == 200
        expected_checked = {
            "title",
            "description",
            "area",
            "address",
            "price",
            "security_deposit",
            "amenities",
            "contact_phone",
            "contact_email",
            "photos",
        }
        for field in listing_review.CHECKLIST_FIELDS:
            input_markup = next(
                line
                for line in detail.text.splitlines()
                if f'name="reviewed_field_{field["key"]}"' in line
            )
            assert (" checked" in input_markup) == (
                field["key"] in expected_checked
            )

    def test_approval_requires_all_fields_but_other_decisions_can_be_partial(
        self, api, persistence_session
    ):
        listing = api.submit("Checklist Outcome Listing")
        reviewed_fields = [
            field["key"] for field in listing_review.CHECKLIST_FIELDS[:-1]
        ]

        missing_checklist = api.client.post(
            f"/api/listings/{listing['id']}/transition",
            json={"action": "approve"},
            headers=api.headers_for("admin"),
        )
        assert missing_checklist.status_code == 422

        mismatch = api.transition(
            listing["id"],
            "approve",
            api.headers_for("admin"),
            reviewed_fields=reviewed_fields,
        )
        assert mismatch.status_code == 422
        assert api.status(listing["id"]) == "pending_review"

        requested = api.transition(
            listing["id"],
            "request_changes",
            api.headers_for("admin"),
            reason="Please clarify the rent and utility terms.",
            reviewed_fields=reviewed_fields,
        )
        assert requested.status_code == 200
        decision = persistence_session.exec(
            select(ReviewDecision).where(
                ReviewDecision.listing_id == listing["id"]
            )
        ).one()
        checklist_record = json.loads(decision.checklist_json)
        assert checklist_record["reviewed_fields"] == reviewed_fields
        assert checklist_record["unchecked_fields"] == [
            listing_review.CHECKLIST_FIELDS[-1]["key"]
        ]
        assert checklist_record["all_fields_reviewed"] is False

    def test_rejection_can_record_incomplete_field_review(self, api, persistence_session):
        listing = api.submit("Partial Review Rejection")
        rejected = api.transition(
            listing["id"],
            "reject",
            api.headers_for("admin"),
            reason="The submitted contact information is invalid.",
            reviewed_fields=["contact_email"],
        )
        assert rejected.status_code == 200
        assert api.status(listing["id"]) == "rejected"
        decision = persistence_session.exec(
            select(ReviewDecision).where(ReviewDecision.listing_id == listing["id"])
        ).one()
        checklist_record = json.loads(decision.checklist_json)
        assert checklist_record["reviewed_fields"] == ["contact_email"]
        assert checklist_record["all_fields_reviewed"] is False

    def test_approved_listing_can_only_be_sent_back_for_changes(self, api):
        listing = api.submit("Approved Review Actions")
        approved = api.transition(
            listing["id"], "approve", api.headers_for("admin")
        )
        assert approved.status_code == 200

        login = api.client.post(
            "/login",
            data={"username": "admin", "password": "admin-dev"},
            follow_redirects=False,
        )
        assert login.status_code == 303

        page = api.client.get(
            "/admin/listings", params={"status": "approved"}
        )
        assert page.status_code == 200
        assert 'name="decision"' not in page.text

        detail = api.client.get(f"/admin/listings/{listing['id']}")
        assert detail.status_code == 200
        assert 'name="decision" value="request_changes"' in detail.text
        assert 'name="decision" value="approve"' not in detail.text
        assert 'name="decision" value="reject"' not in detail.text
        assert all(
            " checked" in next(
                line
                for line in detail.text.splitlines()
                if f'name="reviewed_field_{field["key"]}"' in line
            )
            for field in listing_review.CHECKLIST_FIELDS
        )

        rejected = api.transition(
            listing["id"],
            "reject",
            api.headers_for("admin"),
            reason="Use request changes instead.",
        )
        assert rejected.status_code == 400
        assert api.status(listing["id"]) == "approved"

        requested = api.client.post(
            f"/admin/listings/{listing['id']}/review",
            data=api.review_form_data(
                "request_changes",
                reason="Please verify the updated address.",
            ),
            follow_redirects=False,
        )
        assert requested.status_code == 303
        assert api.status(listing["id"]) == "changes_requested"

    def test_api_listing_submission_normalizes_phone(self, api):
        listing = api.submit(
            "Normalized API Phone",
            contact_phone="1 (555). 555-0199",
        )

        assert listing["contact_phone"] == "+15555550199"

    def test_api_listing_submission_rejects_invalid_phone(self, api):
        response = api.client.post(
            "/api/landlord/listings",
            json={
                "title": "Invalid API Phone",
                "area": "st_augustine",
                "price": 1200,
                "amenities": "wifi",
                "contact_phone": "012-3456",
                "contact_email": "landlord@example.com",
            },
            headers=api.headers_for("landlord"),
        )

        assert response.status_code == 422
        assert any(
            error["loc"][-1] == "contact_phone"
            for error in response.json()["detail"]
        )

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("property_type", "spaceship"),
            ("amenities", "wifi,pool"),
        ],
    )
    def test_api_rejects_manipulated_listing_choices(self, api, field, value):
        response = api.client.post(
            "/api/landlord/listings",
            json={
                "title": "Invalid Choice",
                "area": "st_augustine",
                "price": 1200,
                "amenities": "wifi",
                "property_type": "apartment",
                "contact_phone": "1 (555) 555-0123",
                "contact_email": "landlord@example.com",
                field: value,
            },
            headers=api.headers_for("landlord"),
        )

        assert response.status_code == 422

    @pytest.mark.parametrize(
        ("case", "expected_code", "expected_detail"),
        [
            ("forbidden", 403, "admin only"),
            ("not_found", 404, "listing not found"),
            ("invalid_action", 400, "action must be one of"),
            ("invalid_transition", 400, "invalid transition"),
        ],
    )
    def test_transition_error_status_mapping(self, api, case, expected_code, expected_detail):
        listing = api.submit(f"Error Map {case}")

        if case == "forbidden":
            response = api.transition(listing["id"], "verify", api.headers_for("landlord"))
        elif case == "not_found":
            response = api.transition(999999, "verify", api.headers_for("admin"))
        elif case == "invalid_action":
            response = api.transition(listing["id"], "destroy", api.headers_for("landlord"))
        else:
            response = api.transition(listing["id"], "activate", api.headers_for("landlord"))

        assert response.status_code == expected_code
        assert expected_detail in _detail(response)
        assert api.status(listing["id"]) == "pending_review"

    @pytest.mark.parametrize(
        ("method", "path", "kwargs"),
        [
            (
                "post",
                "/api/landlord/listings",
                {"json": {"title": "Bad", "area": "x", "price": "many", "contact_phone": "1", "contact_email": "x@y.z"}},
            ),
            ("post", "/api/listings/not-an-int/transition", {"json": {"action": "verify"}}),
            ("post", "/api/listings/1/transition", {"json": {}}),
            ("post", "/api/student/messages", {"json": {"body": "hello"}}),
            ("get", "/api/student/listings", {"params": {"max_price": "expensive"}}),
        ],
    )
    def test_request_validation_returns_422(self, client, api, method, path, kwargs):
        if path.startswith("/api/listings"):
            headers = api.headers_for("admin")
        elif path in {"/api/student/listings", "/api/student/messages"}:
            headers = api.headers_for("student")
        elif path == "/api/landlord/listings":
            headers = api.headers_for("landlord")
        else:
            headers = {}

        response = getattr(client, method)(path, headers=headers, **kwargs)

        assert response.status_code == 422
        assert isinstance(response.json()["detail"], list)


class TestPersistenceThroughApi:
    def test_submitted_listing_is_stored_as_pending_review(self, api, persistence_session):
        listing = api.submit("Persisted Pending Unit")

        stored = persistence_session.get(Listing, listing["id"])

        assert stored is not None
        assert stored.status == "pending_review"
        assert (stored.flag_pending, stored.flag_verified, stored.flag_active, stored.flag_rejected) == (1, 0, 0, 0)
        assert stored.title == "Persisted Pending Unit"

    def test_amenity_changes_reset_approved_listing_for_review(
        self, api, persistence_session
    ):
        listing = api.submit("Amenity Reverification")
        approved = api.transition(
            listing["id"], "approve", api.headers_for("admin")
        )
        assert approved.status_code == 200

        updated = api.client.patch(
            f"/api/landlord/listings/{listing['id']}",
            json={"amenities": "parking"},
            headers=api.headers_for("landlord"),
        )

        assert updated.status_code == 200
        assert updated.json()["listing"]["status"] == "pending_review"
        assert "Amenity Reverification" not in {
            item["title"] for item in api.browse("student")
        }
        history = persistence_session.exec(
            select(ListingStatusHistory).where(
                ListingStatusHistory.listing_id == listing["id"]
            )
        ).all()
        assert any(
            record.action == "landlord_edit"
            and record.from_status == "approved"
            and record.to_status == "pending_review"
            for record in history
        )

    def test_landlord_listing_detail_and_edit_requeue_published_listing(
        self, api, persistence_session
    ):
        listing = api.submit("Landlord Detail Listing")
        approved = api.transition(
            listing["id"], "approve", api.headers_for("admin")
        )
        assert approved.status_code == 200
        other_listing = api.submit(
            "Another Landlord Listing",
            headers=api.headers_for("landlord2"),
            contact_email="landlord2@example.com",
        )

        login = api.client.post(
            "/login",
            data={"username": "landlord", "password": "land-dev"},
            follow_redirects=False,
        )
        assert login.status_code == 303

        queue = api.client.get("/landlord/listings")
        assert queue.status_code == 200
        assert f"/landlord/listings/{listing['id']}" in queue.text

        detail = api.client.get(f"/landlord/listings/{listing['id']}")
        assert detail.status_code == 200
        assert "Landlord Detail Listing" in detail.text
        assert "Verification checklist" not in detail.text
        assert "Edit listing" in detail.text
        assert api.client.get(f"/admin/listings/{listing['id']}").status_code == 401
        assert (
            api.client.get(f"/landlord/listings/{other_listing['id']}").status_code
            == 404
        )

        edit_page = api.client.get(f"/landlord/listings/{listing['id']}/edit")
        assert edit_page.status_code == 200
        updated = api.client.post(
            f"/landlord/listings/{listing['id']}/edit",
            data={
                "title": "Landlord Detail Listing Updated",
                "description": "Updated description.",
                "area": "st_augustine",
                "property_type": "studio",
                "address": "12 Oak Street",
                "price": "2100",
                "security_deposit": "300",
                "utilities_included": "no",
                "amenities": ["wifi"],
                "contact_phone": "+15555550200",
                "contact_email": "landlord@example.com",
            },
            follow_redirects=False,
        )

        assert updated.status_code == 303
        stored = persistence_session.get(Listing, listing["id"])
        assert stored.status == "pending_review"
        assert stored.title == "Landlord Detail Listing Updated"
        assert any(
            record.action == "landlord_edit"
            and record.from_status == "approved"
            and record.to_status == "pending_review"
            for record in persistence_session.exec(
                select(ListingStatusHistory).where(
                    ListingStatusHistory.listing_id == listing["id"]
                )
            ).all()
        )

    @pytest.mark.parametrize(
        "initial_status",
        [
            "pending_review",
            "active",
            "inactive",
            "changes_requested",
            "rejected",
        ],
    )
    def test_landlord_can_edit_listings_at_all_other_statuses(
        self, api, persistence_session, initial_status
    ):
        listing = api.submit(f"Editable {initial_status}")
        admin_headers = api.headers_for("admin")
        landlord_headers = api.headers_for("landlord")
        if initial_status in {"active", "inactive", "changes_requested"}:
            assert api.transition(
                listing["id"], "approve", admin_headers
            ).status_code == 200
        if initial_status in {"active", "inactive"}:
            assert api.transition(
                listing["id"], "activate", landlord_headers
            ).status_code == 200
        if initial_status == "inactive":
            assert api.transition(
                listing["id"], "deactivate", landlord_headers
            ).status_code == 200
        if initial_status == "changes_requested":
            assert api.transition(
                listing["id"],
                "request_changes",
                admin_headers,
                reason="Please clarify the listing.",
            ).status_code == 200
        if initial_status == "rejected":
            # The normal checklist helper marks the owner verification hard-fail.
            assert api.transition(
                listing["id"],
                "reject",
                admin_headers,
                reason="Ownership could not be verified.",
            ).status_code == 200

        login = api.client.post(
            "/login",
            data={"username": "landlord", "password": "land-dev"},
            follow_redirects=False,
        )
        assert login.status_code == 303
        edit_page = api.client.get(f"/landlord/listings/{listing['id']}/edit")
        assert edit_page.status_code == 200

        response = api.client.post(
            f"/landlord/listings/{listing['id']}/edit",
            data={
                "title": f"Edited {initial_status}",
                "description": "Revised property information.",
                "area": "st_augustine",
                "property_type": "studio",
                "address": "12 Oak Street",
                "price": "2100",
                "security_deposit": "300",
                "utilities_included": "no",
                "amenities": ["wifi"],
                "contact_phone": "+15555550200",
                "contact_email": "landlord@example.com",
            },
            follow_redirects=False,
        )

        assert response.status_code == 303
        stored = persistence_session.get(Listing, listing["id"])
        assert stored.status == "pending_review"
        assert stored.flag_pending == 1
        assert stored.flag_verified == stored.flag_active == stored.flag_rejected == 0
        history_action = (
            "resubmit"
            if initial_status in {"changes_requested", "rejected"}
            else "landlord_edit"
        )
        assert any(
            record.action == history_action
            and record.to_status == "pending_review"
            for record in persistence_session.exec(
                select(ListingStatusHistory).where(
                    ListingStatusHistory.listing_id == listing["id"]
                )
            ).all()
        )

    def test_approval_publishes_immediately_and_is_audited(
        self, api, persistence_session
    ):
        listing = api.submit("Immediate Approval")
        admin_id = api.user_id("admin@example.com", "admin-dev")

        approved = api.transition(
            listing["id"], "approve", api.headers_for("admin")
        )
        assert approved.status_code == 200
        assert approved.json()["listing"]["status"] == "approved"
        assert "Immediate Approval" in {
            item["title"] for item in api.browse("student")
        }

        decision = persistence_session.exec(
            select(ReviewDecision).where(ReviewDecision.listing_id == listing["id"])
        ).one()
        stored_listing = persistence_session.get(Listing, listing["id"])
        assert decision.admin_id == admin_id
        assert decision.decision == "approved"
        assert decision.reason == ""
        assert json.loads(decision.checklist_json) == {
            "reviewed_fields": [
                field["key"] for field in listing_review.CHECKLIST_FIELDS
            ],
            "unchecked_fields": [],
            "all_fields_reviewed": True,
        }
        assert decision.timestamp is not None
        assert stored_listing.last_verified_at is not None
        student_login = api.client.post(
            "/login",
            data={"username": "student", "password": "stud-dev"},
            follow_redirects=False,
        )
        assert student_login.status_code == 303
        student_page = api.client.get("/app/listings")
        assert "Immediate Approval" in student_page.text
        assert "Last verified" in student_page.text
        with pytest.raises(ValueError, match="append-only"):
            persistence_session.delete(decision)
            persistence_session.commit()
        persistence_session.rollback()
        assert len(
            persistence_session.exec(
                select(ReviewDecision).where(
                    ReviewDecision.listing_id == listing["id"]
                )
            ).all()
        ) == 1

    def test_changes_requested_hides_listing_and_records_reason(
        self, api, persistence_session
    ):
        listing = api.submit("Needs Changes")
        admin = api.headers_for("admin")

        missing_reason = api.transition(listing["id"], "request_changes", admin)
        assert missing_reason.status_code == 422
        assert api.status(listing["id"]) == "pending_review"

        response = api.transition(
            listing["id"],
            "request_changes",
            admin,
            reason="Please provide the missing listing details.",
        )
        assert response.status_code == 200
        assert response.json()["listing"]["status"] == "changes_requested"
        assert "Needs Changes" not in {
            item["title"] for item in api.browse("student")
        }
        decision = persistence_session.exec(
            select(ReviewDecision).where(ReviewDecision.listing_id == listing["id"])
        ).one()
        assert decision.decision == "changes_requested"
        assert decision.reason == "Please provide the missing listing details."

        assert api.transition(
            listing["id"], "resubmit", api.headers_for("landlord")
        ).status_code == 200
        assert api.status(listing["id"]) == "pending_review"
        assert api.transition(
            listing["id"], "approve", admin
        ).status_code == 200
        assert len(
            persistence_session.exec(
                select(ReviewDecision).where(
                    ReviewDecision.listing_id == listing["id"]
                )
            ).all()
        ) == 2

    def test_rejection_requires_and_records_a_reason(self, api, persistence_session):
        listing = api.submit("Rejected With Reason")
        admin = api.headers_for("admin")

        assert api.transition(listing["id"], "reject", admin).status_code == 422
        response = api.transition(
            listing["id"],
            "reject",
            admin,
            reason="Ownership could not be verified.",
        )

        assert response.status_code == 200
        assert api.status(listing["id"]) == "rejected"
        decision = persistence_session.exec(
            select(ReviewDecision).where(ReviewDecision.listing_id == listing["id"])
        ).one()
        assert decision.decision == "rejected"
        assert decision.reason == "Ownership could not be verified."

    def test_transition_updates_persisted_status_and_flags(self, api, persistence_session):
        listing = api.submit("Persisted Transition Unit")
        assert api.transition(listing["id"], "verify", api.headers_for("admin")).status_code == 200
        assert api.transition(listing["id"], "activate", api.headers_for("admin")).status_code == 200

        stored = persistence_session.get(Listing, listing["id"])

        assert stored.status == "active"
        assert (stored.flag_pending, stored.flag_verified, stored.flag_active, stored.flag_rejected) == (0, 0, 1, 0)

    def test_message_endpoint_persists_message(self, api, persistence_session):
        active = next(
            item for item in api.browse("student") if item["title"] == "Verified Active Flat"
        )

        response = api.client.post(
            "/api/student/messages",
            json={"listing_id": active["id"], "body": "Please contact me"},
            headers=api.headers_for("student"),
        )

        assert response.status_code == 200
        message_id = response.json()["message_id"]
        stored = persistence_session.get(Message, message_id)
        assert stored is not None
        assert stored.listing_id == active["id"]
        assert stored.student_id == api.user_id("student@example.com", "stud-dev")
        assert stored.body == "Please contact me"

    def test_legacy_verified_status_row_is_visible_to_admin_filter(self, api, persistence_session):
        listing = api.submit("Legacy Status Row")
        stored = persistence_session.get(Listing, listing["id"])
        stored.status = "verified"
        persistence_session.add(stored)
        persistence_session.commit()

        response = api.client.get(
            "/api/admin/listings",
            params={"status": "approved"},
            headers=api.headers_for("admin"),
        )

        assert response.status_code == 200
        assert any(item["id"] == listing["id"] for item in response.json()["listings"])


class TestDatabaseServices:
    def test_existing_listing_table_migration_does_not_add_ownership_documents(
        self, monkeypatch
    ):
        legacy_engine = create_engine("sqlite://")
        with legacy_engine.begin() as connection:
            connection.execute(text("CREATE TABLE listing (id INTEGER PRIMARY KEY)"))
        monkeypatch.setattr(database_module, "engine", legacy_engine)

        database_module._add_missing_listing_columns()

        columns = {
            column["name"] for column in inspect(legacy_engine).get_columns("listing")
        }
        assert "ownership_documents" not in columns
        assert "last_verified_at" in columns

    def test_obsolete_ownership_documents_column_deletes_files_before_dropping(
        self, monkeypatch
    ):
        legacy_engine = create_engine("sqlite://")
        key = "ownership-documents/12/0123456789abcdef0123456789abcdef.pdf"
        with legacy_engine.begin() as connection:
            connection.execute(
                text(
                    "CREATE TABLE listing "
                    "(id INTEGER PRIMARY KEY, ownership_documents VARCHAR)"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO listing (id, ownership_documents) "
                    "VALUES (1, :key)"
                ),
                {"key": key},
            )

        deleted_keys = []

        class FakePrivateStorage:
            def delete(self, stored_key):
                deleted_keys.append(stored_key)

        monkeypatch.setattr(database_module, "engine", legacy_engine)
        monkeypatch.setattr(
            database_module.storage,
            "get_private_storage",
            lambda: FakePrivateStorage(),
        )

        database_module._remove_obsolete_listing_columns()

        columns = {
            column["name"] for column in inspect(legacy_engine).get_columns("listing")
        }
        assert "ownership_documents" not in columns
        assert deleted_keys == [key]

    def test_existing_review_decision_table_is_migrated_for_checklist_json(
        self, monkeypatch
    ):
        legacy_engine = create_engine("sqlite://")
        with legacy_engine.begin() as connection:
            connection.execute(
                text("CREATE TABLE review_decision (id INTEGER PRIMARY KEY)")
            )
        monkeypatch.setattr(database_module, "engine", legacy_engine)

        database_module._add_missing_review_decision_columns()

        columns = {
            column["name"]
            for column in inspect(legacy_engine).get_columns("review_decision")
        }
        assert "checklist_json" in columns

    def test_save_password(self, test_session):
        repository = UserRepository(test_session)
        service = AuthService(repository)

        created = service.register_user("alice", "alice@example.com", "secret")
        saved = repository.get_by_username("alice")

        assert saved is not None
        assert created.id == saved.id
        assert saved.username == "alice"
        assert saved.email == "alice@example.com"
        assert saved.role == "regular_user"
        assert saved.password != "secret"
        assert verify_password("secret", saved.password)

    def test_login_service_returns_token_for_registered_user(self, test_session):
        repository = UserRepository(test_session)
        service = AuthService(repository)
        service.register_user("alice", "alice@example.com", "secret")

        token = service.authenticate_user("alice", "secret")
        settings = get_settings()
        payload = jwt.decode(
            token, settings.secret_key, algorithms=[settings.jwt_algorithm]
        )

        assert payload["sub"] == str(repository.get_by_username("alice").id)
        assert payload["role"] == "regular_user"

    def test_register_user_is_visible_through_user_service(self, test_session):
        repository = UserRepository(test_session)
        AuthService(repository).register_user("alice", "alice@example.com", "secret")

        users = UserService(repository).get_all_users()

        assert len(users) == 1
        assert users[0].username == "alice"
        assert users[0].email == "alice@example.com"

    def test_user_repository_crud_and_search(self, test_session):
        repository = UserRepository(test_session)
        user = repository.create(
            RegularUserCreate(username="bob", email="bob@example.com", password="hashed", role="student")
        )

        assert repository.get_by_id(user.id).username == "bob"
        found, pagination = repository.search_users("bob")
        assert [item.id for item in found] == [user.id]
        assert pagination.total_count == 1

        updated = repository.update_user(
            user.id, UserUpdate(username="bobby", email="bobby@example.com")
        )
        assert updated.username == "bobby"
        assert updated.email == "bobby@example.com"

        repository.delete_user(user.id)
        assert repository.get_by_id(user.id) is None

    @pytest.mark.parametrize(
        ("method", "identifier"), [("update_user", 999), ("delete_user", 999)]
    )
    def test_user_repository_rejects_unknown_ids(self, test_session, method, identifier):
        repository = UserRepository(test_session)
        expected = "Invalid user id given" if method == "update_user" else "User doesn't exist"

        with pytest.raises(Exception, match=expected):
            if method == "update_user":
                repository.update_user(
                    identifier, UserUpdate(username="x", email="x@example.com")
                )
            else:
                repository.delete_user(identifier)

    def test_seed_is_idempotent_and_resettable(self, seeded_session):
        user_count = len(seeded_session.exec(select(User)).all())
        listing_count = len(seeded_session.exec(select(Listing)).all())

        seed(reset=False)
        seeded_session.expire_all()

        assert len(seeded_session.exec(select(User)).all()) == user_count
        assert len(seeded_session.exec(select(Listing)).all()) == listing_count

        seed(reset=True)
        seeded_session.expire_all()

        assert len(seeded_session.exec(select(User)).all()) == user_count
        assert len(seeded_session.exec(select(Listing)).all()) == listing_count

    def test_seeded_students_and_landlords_have_unique_profile_pictures(
        self, seeded_session
    ):
        users = seeded_session.exec(select(User)).all()
        seeded_people = [
            user for user in users if user.role in {"student", "landlord"}
        ]
        pictures = [user.profile_picture for user in seeded_people]

        assert len(seeded_people) == 35
        assert all(
            picture and picture.startswith("avatars/seeded/")
            for picture in pictures
        )
        assert len(set(pictures)) == 35
        admin = next(user for user in users if user.role == "admin")
        assert admin.profile_picture is None

    def test_seed_backfills_missing_profile_pictures_without_overwriting_custom_ones(
        self, seeded_session
    ):
        student = seeded_session.exec(
            select(User).where(User.username == "student")
        ).one()
        landlord = seeded_session.exec(
            select(User).where(User.username == "landlord")
        ).one()
        student.profile_picture = None
        landlord.profile_picture = "avatars/custom.webp"
        seeded_session.add(student)
        seeded_session.add(landlord)
        seeded_session.commit()

        seed(reset=False)
        seeded_session.expire_all()

        assert student.profile_picture == "avatars/seeded/student.webp"
        assert landlord.profile_picture == "avatars/custom.webp"

    def test_visible_seeded_listings_have_accommodation_photos(self, seeded_session):
        listings = seeded_session.exec(select(Listing)).all()
        visible_seeded_listings = [
            listing
            for listing in listings
            if visible_to_students({"status": listing.status})
        ]
        pending_seeded_listings = [
            listing
            for listing in listings
            if listing.status in {"pending", "pending_review"}
        ]
        pending_listings_with_photos = [
            listing for listing in pending_seeded_listings if listing.photos
        ]
        seeded_photo_listings = [
            *visible_seeded_listings,
            *pending_listings_with_photos,
        ]
        seeded_photo_keys = [
            photo
            for listing in seeded_photo_listings
            for photo in listing.photos.split(",")
        ]

        assert visible_seeded_listings
        assert all(
            len(listing.photos.split(",")) == 3
            and all(
                photo.startswith("listings/seeded/")
                for photo in listing.photos.split(",")
            )
            for listing in visible_seeded_listings
        )
        assert {
            listing.title for listing in pending_listings_with_photos
        } == {
            "Mount Hope Studio",
            "Riverside Basement Suite",
            "Westfield Attic Room",
        }
        assert all(
            len(listing.photos.split(",")) == 3
            and all(
                photo.startswith("listings/seeded/")
                for photo in listing.photos.split(",")
            )
            for listing in pending_listings_with_photos
        )
        assert len(seeded_photo_keys) == len(set(seeded_photo_keys))
        pending_titles_with_photos = {
            listing.title for listing in pending_listings_with_photos
        }
        assert all(
            "listings/seeded/" not in listing.photos
            for listing in listings
            if not visible_to_students({"status": listing.status})
            and listing.title not in pending_titles_with_photos
        )

    def test_seeded_active_approved_and_inactive_listings_have_unique_fake_addresses(
        self, seeded_session
    ):
        addressable_listings = seeded_session.exec(
            select(Listing).where(
                Listing.status.in_({"active", "approved", "inactive"})
            )
        ).all()
        addresses = [listing.address for listing in addressable_listings]

        assert len(addressable_listings) == 20
        assert all(address.strip() for address in addresses)
        assert len(addresses) == len(set(addresses))
        assert all(
            any(marker in address for marker in ("Example", "Sample", "Demo", "Placeholder"))
            for address in addresses
        )

    def test_seed_backfills_missing_addresses_without_overwriting_custom_ones(
        self, seeded_session
    ):
        missing_address = seeded_session.exec(
            select(Listing).where(Listing.title == "Verified Active Flat")
        ).one()
        custom_address = seeded_session.exec(
            select(Listing).where(Listing.title == "Garden Flat")
        ).one()
        missing_address.address = ""
        custom_address.address = "44 Custom Road, St. Augustine"
        seeded_session.add(missing_address)
        seeded_session.add(custom_address)
        seeded_session.commit()

        seed(reset=False)
        seeded_session.expire_all()

        assert missing_address.address == "101 Example Palm Way, St. Augustine"
        assert custom_address.address == "44 Custom Road, St. Augustine"

    def test_seeded_active_approved_and_inactive_listings_have_unique_descriptions(
        self, seeded_session
    ):
        addressable_listings = seeded_session.exec(
            select(Listing).where(
                Listing.status.in_({"active", "approved", "inactive"})
            )
        ).all()
        descriptions = [listing.description for listing in addressable_listings]

        assert len(addressable_listings) == 20
        assert all(description.strip() for description in descriptions)
        assert len(descriptions) == len(set(descriptions))

    def test_seed_backfills_missing_descriptions_without_overwriting_custom_ones(
        self, seeded_session
    ):
        missing_description = seeded_session.exec(
            select(Listing).where(Listing.title == "Verified Active Flat")
        ).one()
        custom_description = seeded_session.exec(
            select(Listing).where(Listing.title == "Garden Flat")
        ).one()
        missing_description.description = ""
        custom_description.description = "Custom listing description."
        seeded_session.add(missing_description)
        seeded_session.add(custom_description)
        seeded_session.commit()

        seed(reset=False)
        seeded_session.expire_all()

        assert missing_description.description.startswith("A student-friendly")
        assert custom_description.description == "Custom listing description."

    def test_half_of_pending_seeded_listings_have_unique_addresses_and_descriptions(
        self, seeded_session
    ):
        pending_listings = seeded_session.exec(
            select(Listing).where(
                Listing.status.in_({"pending", "pending_review"})
            )
        ).all()
        pending_with_details = [
            listing
            for listing in pending_listings
            if listing.address or listing.description
        ]
        expected_titles = {
            "Mount Hope Studio",
            "Riverside Basement Suite",
            "Westfield Attic Room",
        }

        assert len(pending_listings) == 6
        assert {listing.title for listing in pending_with_details} == expected_titles
        assert all(
            listing.address.strip() and listing.description.strip()
            for listing in pending_with_details
        )
        assert len({listing.address for listing in pending_with_details}) == 3
        assert len({listing.description for listing in pending_with_details}) == 3
        assert all(
            not listing.address and not listing.description
            for listing in pending_listings
            if listing.title not in expected_titles
        )

        selected_listing = next(
            listing
            for listing in pending_listings
            if listing.title == "Mount Hope Studio"
        )
        selected_listing.address = ""
        selected_listing.description = ""
        seeded_session.add(selected_listing)
        seeded_session.commit()
        seed(reset=False)
        seeded_session.expire_all()

        assert selected_listing.address == "121 Example Tamarind Place, Mount Hope"
        assert selected_listing.description.startswith("A Mount Hope studio")

    def test_seed_backfills_photos_for_selected_pending_listings(
        self, seeded_session
    ):
        listing = seeded_session.exec(
            select(Listing).where(Listing.title == "Mount Hope Studio")
        ).one()
        listing.photos = ""
        seeded_session.add(listing)
        seeded_session.commit()

        seed(reset=False)
        seeded_session.expire_all()

        assert listing.photos.split(",") == [
            "listings/seeded/mount-hope-studio-01.webp",
            "listings/seeded/mount-hope-studio-02.webp",
            "listings/seeded/mount-hope-studio-03.webp",
        ]

    def test_seed_backfills_visible_listing_photos_and_preserves_custom_ones(
        self, seeded_session
    ):
        listing = seeded_session.exec(
            select(Listing).where(Listing.title == "Verified Active Flat")
        ).one()
        listing.photos = "listings/12/custom.webp"
        seeded_session.add(listing)
        seeded_session.commit()

        seed(reset=False)
        seeded_session.expire_all()

        expected_photos = [
            "listings/12/custom.webp",
            "listings/seeded/verified-active-flat-01.webp",
            "listings/seeded/verified-active-flat-02.webp",
            "listings/seeded/verified-active-flat-03.webp",
        ]
        assert listing.photos.split(",") == expected_photos

        seed(reset=False)
        seeded_session.expire_all()
        assert listing.photos.split(",") == expected_photos
