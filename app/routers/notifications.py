from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, status
from fastapi.responses import FileResponse, HTMLResponse

from app.config import get_settings
from app.dependencies.auth import AdminDep, ApiAdminDep, NotificationUserDep
from app.schemas.notifications import (
    NotificationPreferencesBody,
    PushSubscriptionBody,
    SupportRequestBody,
)
from app.services import notifications

from . import api_router as root_api_router
from . import router, templates

api_router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("/app/notifications", response_class=HTMLResponse)
async def notification_preferences_view(
    request: Request,
    user: NotificationUserDep,
):
    return templates.TemplateResponse(
        request=request,
        name="notifications.html",
        context={"user": user},
    )


@router.get("/service-worker.js", include_in_schema=False)
async def service_worker():
    return FileResponse(
        "app/static/js/service-worker.js",
        media_type="application/javascript",
        headers={
            "Service-Worker-Allowed": "/",
            "Cache-Control": "no-cache",
        },
    )


@api_router.get("/public-key")
async def vapid_public_key(_user: NotificationUserDep):
    public_key = get_settings().vapid_public_key
    if not public_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Push notifications are not configured on this server.",
        )
    return {"public_key": public_key}


@api_router.get("/preferences")
async def get_notification_preferences(user: NotificationUserDep):
    return notifications.get_preferences(user.id)


@api_router.put("/preferences")
async def put_notification_preferences(
    body: NotificationPreferencesBody,
    user: NotificationUserDep,
):
    return notifications.update_preferences(user.id, body.model_dump())


@api_router.post("/subscriptions", status_code=status.HTTP_201_CREATED)
async def create_push_subscription(
    body: PushSubscriptionBody,
    user: NotificationUserDep,
):
    endpoint = str(body.endpoint)
    parsed_endpoint = urlsplit(endpoint)
    if parsed_endpoint.scheme != "https" and parsed_endpoint.hostname not in {
        "localhost",
        "127.0.0.1",
        "::1",
    }:
        raise HTTPException(status_code=422, detail="Push endpoints must use HTTPS.")
    notifications.save_subscription(
        user.id,
        endpoint,
        body.keys.p256dh,
        body.keys.auth,
    )
    return {"ok": True}


@api_router.delete("/subscriptions")
async def delete_push_subscription(
    body: PushSubscriptionBody,
    user: NotificationUserDep,
):
    removed = notifications.remove_subscription(user.id, str(body.endpoint))
    return {"ok": True, "removed": removed}


@api_router.get("")
async def notification_history(user: NotificationUserDep):
    return {"notifications": notifications.list_notifications(user.id)}


@api_router.post("/support-requests", status_code=status.HTTP_201_CREATED)
async def create_support_request(
    body: SupportRequestBody,
    user: NotificationUserDep,
    background_tasks: BackgroundTasks,
):
    if user.role == "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrators cannot submit support requests.",
        )
    if not body.message.strip():
        raise HTTPException(status_code=422, detail="A support message is required.")
    request_id = notifications.create_support_request(user.id, body.message)
    background_tasks.add_task(notifications.notify_support_request, request_id)
    return {"ok": True, "request_id": request_id}


@api_router.get("/admin/support-requests")
async def get_support_requests(_admin: ApiAdminDep):
    return {"support_requests": notifications.list_support_requests()}


@api_router.patch("/admin/support-requests/{request_id}/resolve")
async def resolve_support_request(request_id: int, _admin: ApiAdminDep):
    if not notifications.resolve_support_request(request_id):
        raise HTTPException(status_code=404, detail="Support request not found.")
    return {"ok": True}


@router.get("/admin/support", response_class=HTMLResponse)
async def admin_support_view(request: Request, _admin: AdminDep):
    return templates.TemplateResponse(
        request=request,
        name="admin_support.html",
        context={
            "user": _admin,
            "support_requests": notifications.list_support_requests(),
        },
    )


root_api_router.include_router(api_router)
