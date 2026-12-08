from fastapi import Request, status
from fastapi.responses import HTMLResponse, RedirectResponse

from app.dependencies.auth import IsUserLoggedIn, get_current_user, is_admin
from app.dependencies.session import SessionDep

from . import router, templates


@router.get("/", response_class=HTMLResponse, name="index_view")
async def index_view(
    request: Request,
    user_logged_in: IsUserLoggedIn,
    db: SessionDep,
):
    app_home = request.url_for("login_view")
    if user_logged_in:
        user = await get_current_user(request, db)
        if await is_admin(user):
            app_home = str(request.url_for("admin_listings_view")) + "?status=pending"
        elif user.role == "landlord":
            app_home = request.url_for("landlord_listings_view")
        else:
            app_home = request.url_for("student_listings_view")
        return RedirectResponse(
            url=app_home,
            status_code=status.HTTP_303_SEE_OTHER,
        )

    return templates.TemplateResponse(
        request=request,
        name="landing.html",
        context={
            "user_logged_in": user_logged_in,
            "app_home": app_home,
        },
    )
