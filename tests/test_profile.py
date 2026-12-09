import pytest
from sqlmodel import Session, select

from app.models.user import User


@pytest.mark.parametrize(
    ("current_username", "new_username", "email", "password"),
    [
        ("student", "student.updated", "student@example.com", "stud-dev"),
        ("landlord", "landlord.updated", "landlord@example.com", "land-dev"),
    ],
)
def test_student_and_landlord_can_view_and_update_username(
    client, engine, current_username, new_username, email, password
):
    login = client.post(
        "/login",
        data={"username": current_username, "password": password},
        follow_redirects=False,
    )
    assert login.status_code == 303

    profile = client.get("/app/profile")
    assert profile.status_code == 200
    assert f"@{current_username}" in profile.text
    assert f'value="{current_username}"' in profile.text
    if current_username == "student":
        assert 'id="profile-student-id"' in profile.text
        assert 'value="202012345"' in profile.text
    else:
        assert 'id="profile-student-id"' not in profile.text

    data = {
        "username": new_username,
        "display_name": "Updated Demo User",
        "email": email,
    }
    if current_username == "landlord":
        data["student_id"] = "123456789"
    updated = client.post(
        "/app/profile",
        data=data,
        files={"profile_picture": ("", b"")},
        follow_redirects=False,
    )
    assert updated.status_code == 303

    profile = client.get("/app/profile")
    assert profile.status_code == 200
    assert f"@{new_username}" in profile.text
    with Session(engine) as session:
        user = session.exec(select(User).where(User.email == email)).one()
        assert user.username == new_username
        if current_username == "landlord":
            assert user.student_id is None

    relogin = client.post(
        "/login",
        data={"username": new_username, "password": password},
        follow_redirects=False,
    )
    assert relogin.status_code == 303


def test_profile_rejects_username_used_by_another_account(client, engine):
    login = client.post(
        "/login",
        data={"username": "student", "password": "stud-dev"},
        follow_redirects=False,
    )
    assert login.status_code == 303

    response = client.post(
        "/app/profile",
        data={
            "username": "landlord",
            "display_name": "Registered Student",
            "email": "student@example.com",
        },
        files={"profile_picture": ("", b"")},
        follow_redirects=False,
    )
    assert response.status_code == 303
    profile = client.get("/app/profile")
    assert "That username is already in use." in profile.text
    with Session(engine) as session:
        user = session.exec(
            select(User).where(User.email == "student@example.com")
        ).one()
        assert user.username == "student"


def test_student_can_edit_student_id_and_sign_in_with_it(client, engine):
    login = client.post(
        "/login",
        data={"username": "student", "password": "stud-dev"},
        follow_redirects=False,
    )
    assert login.status_code == 303

    updated = client.post(
        "/app/profile",
        data={
            "username": "student",
            "student_id": "987654321",
            "display_name": "Registered Student",
            "email": "student@example.com",
        },
        files={"profile_picture": ("", b"")},
        follow_redirects=False,
    )
    assert updated.status_code == 303
    with Session(engine) as session:
        user = session.exec(
            select(User).where(User.email == "student@example.com")
        ).one()
        assert user.student_id == "987654321"

    student_id_login = client.post(
        "/login",
        data={"username": "987654321", "password": "stud-dev"},
        follow_redirects=False,
    )
    assert student_id_login.status_code == 303
    assert student_id_login.headers["location"].endswith("/app/listings")


@pytest.mark.parametrize(
    "student_id", ["12345678", "1234567890", "12345abcd", "１２３４５６７８９"]
)
def test_student_profile_rejects_invalid_student_id(client, student_id):
    login = client.post(
        "/login",
        data={"username": "student", "password": "stud-dev"},
        follow_redirects=False,
    )
    assert login.status_code == 303

    response = client.post(
        "/app/profile",
        data={
            "username": "student",
            "student_id": student_id,
            "display_name": "Registered Student",
            "email": "student@example.com",
        },
        files={"profile_picture": ("", b"")},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "Student ID must contain exactly 9 digits." in client.get(
        "/app/profile"
    ).text


def test_student_profile_rejects_duplicate_student_id(client, engine):
    login = client.post(
        "/login",
        data={"username": "student", "password": "stud-dev"},
        follow_redirects=False,
    )
    assert login.status_code == 303

    response = client.post(
        "/app/profile",
        data={
            "username": "student",
            "student_id": "202100101",
            "display_name": "Registered Student",
            "email": "student@example.com",
        },
        files={"profile_picture": ("", b"")},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "That Student ID is already in use." in client.get("/app/profile").text
    with Session(engine) as session:
        user = session.exec(
            select(User).where(User.email == "student@example.com")
        ).one()
        assert user.student_id == "202012345"


def test_admin_profile_does_not_offer_username_editing(client):
    login = client.post(
        "/login",
        data={"username": "admin", "password": "admin-dev"},
        follow_redirects=False,
    )
    assert login.status_code == 303

    profile = client.get("/app/profile")
    assert profile.status_code == 200
    assert 'id="profile-username"' not in profile.text
    assert 'id="profile-student-id"' not in profile.text
