import logging

from fastapi import File, Form, Request, UploadFile, status
from fastapi.responses import HTMLResponse, RedirectResponse

from app.dependencies.auth import AuthDep
from app.dependencies.session import SessionDep
from app.services import profiles
from app.utilities.flash import flash

from . import router, templates

logger = logging.getLogger(__name__)


def _profile_context(user) -> dict:
    label = profiles.display_label(user)
    return {
        "user": user,
        "profile_name": label,
        "profile_initials": profiles.initials(label),
        "profile_picture_url": profiles.avatar_url(user.profile_picture),
        "profile_role": user.role.replace("_", " ").title(),
        "profile_picture_max_mb": profiles.PROFILE_PICTURE_MAX_BYTES // (1024 * 1024),
    }


@router.get("/app/profile", response_class=HTMLResponse, name="profile_view")
async def profile_view(request: Request, user: AuthDep):
    return templates.TemplateResponse(
        request=request,
        name="profile.html",
        context=_profile_context(user),
    )


@router.post("/app/profile", name="profile_update_action")
async def profile_update_action(
    request: Request,
    user: AuthDep,
    db: SessionDep,
    display_name: str = Form(...),
    email: str = Form(...),
    username: str | None = Form(default=None),
    student_id: str | None = Form(default=None),
    profile_picture: UploadFile | None = File(default=None),
    avatar: UploadFile | None = File(default=None),
):
    upload = (
        profile_picture
        if profile_picture is not None and profile_picture.filename
        else avatar
    )
    picture_data = None
    if upload is not None and upload.filename:
        picture_data = await upload.read(profiles.PROFILE_PICTURE_MAX_BYTES + 1)

    for file in (profile_picture, avatar):
        if file is not None:
            await file.close()

    try:
        profiles.update_profile(
            db,
            user,
            display_name=display_name,
            email=email,
            username=username,
            student_id=student_id,
            picture_data=picture_data,
        )
    except profiles.ProfileError as exc:
        flash(request, str(exc), "danger")
    except Exception:
        logger.exception("Could not update profile for user %s", user.id)
        flash(request, "Could not save your profile. Please try again.", "danger")
    else:
        flash(request, "Profile updated.", "success")

    return RedirectResponse(
        url=request.url_for("profile_view"),
        status_code=status.HTTP_303_SEE_OTHER,
    )
