from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi import Request, status, Form, HTTPException
from pydantic import EmailStr, TypeAdapter, ValidationError
from app.dependencies import SessionDep
from app.schemas.auth import SignupRequest
from app.services.auth_service import AuthService
from app.repositories.user import UserRepository
from app.utilities.flash import flash
from . import router, templates

STUDENT_EMAIL_DOMAIN = "@my.uwi.edu"
REGISTERABLE_ROLES = {"student", "landlord"}
_email_adapter = TypeAdapter(EmailStr)


def _registration_error(request: Request, message: str) -> RedirectResponse:
    flash(request, message, "danger")
    return RedirectResponse(
        url=request.url_for("register_view"),
        status_code=status.HTTP_303_SEE_OTHER,
    )

# View route (loads the page)
@router.get("/register", response_class=HTMLResponse)
async def register_view(request: Request):
    return templates.TemplateResponse(
        request=request, 
        name="register.html",
    )

# Action route (performs an action)
@router.post('/register', response_class=HTMLResponse, status_code=status.HTTP_201_CREATED)
def signup_user(request:Request, db:SessionDep, 
    username: str = Form(),
    email: str = Form(),
    password: str = Form(),
    role: str = Form(default=""),
):
    selected_role = (role or "").strip().lower()
    if selected_role not in REGISTERABLE_ROLES:
        return _registration_error(
            request, "Please choose Student or Landlord to register."
        )

    normalized_username = (username or "").strip()
    normalized_email = (email or "").strip().lower()
    if not normalized_username:
        return _registration_error(request, "Username is required.")
    if not password:
        return _registration_error(request, "Password is required.")

    try:
        validated_email = str(_email_adapter.validate_python(normalized_email)).lower()
    except ValidationError:
        return _registration_error(request, "Enter a valid email address.")

    if selected_role == "student" and not validated_email.endswith(STUDENT_EMAIL_DOMAIN):
        return _registration_error(
            request,
            "Students must register with a UWI email ending in @my.uwi.edu.",
        )

    user_repo = UserRepository(db)
    auth_service = AuthService(user_repo)
    try:
        auth_service.register_user(
            normalized_username,
            validated_email,
            password,
            role=selected_role,
        )
        flash(request, "Registration completed! Sign in now!")
        return RedirectResponse(url=request.url_for("login_view"), status_code=status.HTTP_303_SEE_OTHER)
    except Exception as e:
        flash(request, "Username or email already exists", "danger")
        return RedirectResponse(url=request.url_for("register_view"), status_code=status.HTTP_303_SEE_OTHER)
