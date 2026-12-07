from fastapi import BackgroundTasks, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from app.dependencies.auth import AuthDep
from app.services import messaging, notifications, storage
from app.utilities.flash import flash

from . import router, templates


@router.get("/app/messages", response_class=HTMLResponse, name="messages_inbox_view")
async def messages_inbox_view(request: Request, user: AuthDep):
    return templates.TemplateResponse(
        request=request,
        name="messages.html",
        context={
            "user": user,
            "conversations": messaging.list_conversations(user.id),
            "conversation": None,
            "admin_contacts": (
                messaging.list_admin_contacts(user.id)
                if user.role == "admin"
                else []
            ),
        },
    )


@router.get(
    "/app/messages/{conversation_id}",
    response_class=HTMLResponse,
    name="message_thread_view",
)
async def message_thread_view(
    conversation_id: int,
    request: Request,
    user: AuthDep,
):
    conversation = messaging.get_conversation(user.id, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="conversation not found")
    return templates.TemplateResponse(
        request=request,
        name="messages.html",
        context={
            "user": user,
            "conversations": messaging.list_conversations(user.id),
            "conversation": conversation,
            "admin_contacts": (
                messaging.list_admin_contacts(user.id)
                if user.role == "admin"
                else []
            ),
        },
    )


@router.get(
    "/app/messages/{conversation_id}/updates",
    response_class=HTMLResponse,
    name="message_thread_updates",
)
async def message_thread_updates(
    conversation_id: int,
    request: Request,
    user: AuthDep,
):
    conversation = messaging.get_conversation(user.id, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="conversation not found")
    return templates.TemplateResponse(
        request=request,
        name="_chat_history.html",
        context={"user": user, "conversation": conversation},
    )


@router.post(
    "/app/messages/{conversation_id}/messages/{message_id}/delete",
    name="delete_message_action",
)
async def delete_message_action(
    conversation_id: int,
    message_id: int,
    user: AuthDep,
    scope: str = Form(...),
):
    result = messaging.delete_message(
        user.id,
        conversation_id,
        message_id,
        scope,
    )
    if not result.get("ok"):
        status_code = 422 if result.get("code") == "invalid_scope" else 404
        raise HTTPException(status_code=status_code, detail=result.get("error"))
    return {"ok": True}


@router.post(
    "/app/messages/{conversation_id}/delete",
    name="delete_conversation_action",
)
async def delete_conversation_action(
    conversation_id: int,
    request: Request,
    user: AuthDep,
):
    if not messaging.delete_conversation(user.id, conversation_id):
        raise HTTPException(status_code=404, detail="conversation not found")
    flash(request, "Conversation deleted from your inbox.", "success")
    return RedirectResponse(
        url=request.url_for("messages_inbox_view"),
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post("/app/messages/start", name="start_message_action")
async def start_message_action(
    request: Request,
    user: AuthDep,
    background_tasks: BackgroundTasks,
    body: str = Form(...),
    recipient_id: int | None = Form(default=None),
    listing_id: int | None = Form(default=None),
):
    result = messaging.start_conversation(
        user.id,
        body=body,
        recipient_id=recipient_id,
        listing_id=listing_id,
    )
    if not result.get("ok"):
        flash(request, result.get("error", "Could not start conversation."), "danger")
        return RedirectResponse(
            url="/app/messages",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    background_tasks.add_task(
        notifications.notify_new_message,
        result["conversation_id"],
        user.id,
    )
    flash(request, "Message sent.", "success")
    return RedirectResponse(
        url=request.url_for(
            "message_thread_view",
            conversation_id=result["conversation_id"],
        ),
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post(
    "/app/messages/listings/{listing_id}/start",
    name="start_listing_conversation_action",
)
async def start_listing_conversation_action(
    listing_id: int,
    request: Request,
    user: AuthDep,
):
    result = messaging.open_listing_conversation(user.id, listing_id)
    if not result.get("ok"):
        raise HTTPException(
            status_code=403,
            detail=result.get("error", "listing not available for messaging"),
        )
    return RedirectResponse(
        url=request.url_for(
            "message_thread_view",
            conversation_id=result["conversation_id"],
        ),
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post(
    "/app/messages/{conversation_id}/send",
    name="send_message_action",
)
async def send_message_action(
    conversation_id: int,
    request: Request,
    user: AuthDep,
    background_tasks: BackgroundTasks,
    body: str = Form(default=""),
    attachment: UploadFile | None = None,
):
    attachment_data = None
    if attachment is not None and attachment.filename:
        content = await attachment.read(messaging.MAX_ATTACHMENT_BYTES + 1)
        attachment_data = (
            attachment.filename,
            attachment.content_type or "application/octet-stream",
            content,
        )
    if attachment is not None:
        await attachment.close()
    result = messaging.send_message(
        user.id,
        conversation_id,
        body,
        attachment=attachment_data,
    )
    if not result.get("ok"):
        if result.get("code") == "not_found":
            raise HTTPException(status_code=404, detail="conversation not found")
        flash(request, result.get("error", "Could not send message."), "danger")
    else:
        flash(request, "Message sent.", "success")
        background_tasks.add_task(
            notifications.notify_new_message,
            result["conversation_id"],
            user.id,
        )
    return RedirectResponse(
        url=request.url_for(
            "message_thread_view",
            conversation_id=result.get("conversation_id", conversation_id),
        ),
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.get(
    "/app/messages/attachments/{message_id}",
    name="message_attachment_view",
)
async def message_attachment_view(message_id: int, user: AuthDep):
    attachment = messaging.get_attachment(user.id, message_id)
    if attachment is None:
        raise HTTPException(status_code=404, detail="attachment not found")
    inline = attachment["content_type"].startswith(("image/", "video/", "audio/"))
    store = storage.get_private_storage()
    # B2: the caller was authorised above, so hand them a short-lived presigned URL.
    url = store.presigned_url(
        attachment["key"],
        expires=120,
        filename=attachment["filename"],
        content_type=attachment["content_type"],
        inline=inline,
    )
    if url is not None:
        return RedirectResponse(
            url=url,
            status_code=status.HTTP_307_TEMPORARY_REDIRECT,
            headers={"Cache-Control": "private, no-store"},
        )
    # Local disk (development / tests): stream the file directly.
    path = store.local_path(attachment["key"])
    if path is None:
        raise HTTPException(status_code=404, detail="attachment not found")
    return FileResponse(
        path=path,
        media_type=attachment["content_type"],
        filename=attachment["filename"],
        content_disposition_type="inline" if inline else "attachment",
    )
