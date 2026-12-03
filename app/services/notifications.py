"""Persist notification events and deliver them to subscribed browsers."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import requests
from pywebpush import WebPushException, webpush
from sqlmodel import Session, select

from app.config import get_settings
from app.database import engine
from app.models.conversation import Conversation
from app.models.listing import Listing
from app.models.notification import (
    Notification,
    NotificationPreference,
    PushSubscription,
    SupportRequest,
)
from app.models.user import User

logger = logging.getLogger(__name__)

_PREFERENCE_FIELDS = {
    "messages": "messages",
    "listing_updates": "listing_updates",
    "admin_alerts": "admin_alerts",
}


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def get_preferences(user_id: int) -> dict[str, bool]:
    with Session(engine) as session:
        preference = session.exec(
            select(NotificationPreference).where(
                NotificationPreference.user_id == user_id
            )
        ).first()
        if preference is None:
            return {field: True for field in _PREFERENCE_FIELDS}
        return {
            field: bool(getattr(preference, field))
            for field in _PREFERENCE_FIELDS
        }


def update_preferences(user_id: int, values: dict[str, bool]) -> dict[str, bool]:
    with Session(engine) as session:
        preference = session.exec(
            select(NotificationPreference).where(
                NotificationPreference.user_id == user_id
            )
        ).first()
        if preference is None:
            preference = NotificationPreference(user_id=user_id)
        for field in _PREFERENCE_FIELDS:
            setattr(preference, field, values[field])
        session.add(preference)
        session.commit()
        session.refresh(preference)
        return {
            field: bool(getattr(preference, field))
            for field in _PREFERENCE_FIELDS
        }


def save_subscription(
    user_id: int,
    endpoint: str,
    p256dh: str,
    auth: str,
) -> None:
    with Session(engine) as session:
        subscription = session.exec(
            select(PushSubscription).where(PushSubscription.endpoint == endpoint)
        ).first()
        if subscription is None:
            subscription = PushSubscription(
                user_id=user_id,
                endpoint=endpoint,
                p256dh=p256dh,
                auth=auth,
                created_at=_now(),
            )
        else:
            subscription.user_id = user_id
            subscription.p256dh = p256dh
            subscription.auth = auth
            subscription.created_at = _now()
        session.add(subscription)
        session.commit()


def remove_subscription(user_id: int, endpoint: str) -> bool:
    with Session(engine) as session:
        subscription = session.exec(
            select(PushSubscription).where(
                PushSubscription.user_id == user_id,
                PushSubscription.endpoint == endpoint,
            )
        ).first()
        if subscription is None:
            return False
        session.delete(subscription)
        session.commit()
        return True


def list_notifications(user_id: int) -> list[dict[str, object]]:
    with Session(engine) as session:
        rows = session.exec(
            select(Notification)
            .where(Notification.user_id == user_id)
            .order_by(Notification.created_at.desc(), Notification.id.desc())
            .limit(50)
        ).all()
        return [row.model_dump() for row in rows]


def create_support_request(user_id: int, message: str) -> int:
    with Session(engine) as session:
        request = SupportRequest(
            user_id=user_id,
            message=message.strip(),
            created_at=_now(),
        )
        session.add(request)
        session.commit()
        session.refresh(request)
        return request.id


def list_support_requests() -> list[dict[str, object]]:
    with Session(engine) as session:
        requests = session.exec(
            select(SupportRequest).order_by(
                SupportRequest.created_at.desc(), SupportRequest.id.desc()
            )
        ).all()
        result = []
        for request in requests:
            user = session.get(User, request.user_id)
            result.append(
                {
                    **request.model_dump(),
                    "username": user.username if user else "Unknown user",
                }
            )
        return result


def resolve_support_request(request_id: int) -> bool:
    with Session(engine) as session:
        request = session.get(SupportRequest, request_id)
        if request is None:
            return False
        request.status = "resolved"
        request.resolved_at = _now()
        session.add(request)
        session.commit()
        return True


def _deliver(notification_id: int) -> None:
    settings = get_settings()
    with Session(engine) as session:
        notification = session.get(Notification, notification_id)
        if notification is None:
            return
        subscriptions = session.exec(
            select(PushSubscription).where(
                PushSubscription.user_id == notification.user_id
            )
        ).all()
        if not subscriptions:
            return
        if not settings.vapid_public_key or not settings.vapid_private_key:
            logger.warning(
                "Push notification %s was recorded but VAPID keys are not configured",
                notification_id,
            )
            return
        payload = json.dumps(
            {
                "title": notification.title,
                "body": notification.body,
                "url": notification.url,
            }
        )
        delivered = False
        for subscription in subscriptions:
            try:
                webpush(
                    subscription_info={
                        "endpoint": subscription.endpoint,
                        "keys": {
                            "p256dh": subscription.p256dh,
                            "auth": subscription.auth,
                        },
                    },
                    data=payload,
                    vapid_private_key=settings.vapid_private_key,
                    vapid_claims={"sub": settings.vapid_subject},
                    timeout=5,
                )
                delivered = True
            except (WebPushException, requests.RequestException) as exc:
                response = getattr(exc, "response", None)
                status_code = response.status_code if response is not None else None
                logger.error(
                    "Push delivery failed for notification %s (HTTP %s): %s",
                    notification_id,
                    status_code or "unknown",
                    exc,
                )
                if status_code in {404, 410}:
                    session.delete(subscription)
        if delivered:
            notification.sent_at = _now()
            session.add(notification)
        session.commit()


def _notify_user(
    user_id: int,
    category: str,
    title: str,
    body: str,
    url: str,
) -> None:
    preference_field = _PREFERENCE_FIELDS[category]
    with Session(engine) as session:
        user = session.get(User, user_id)
        if user is None:
            return
        preference = session.exec(
            select(NotificationPreference).where(
                NotificationPreference.user_id == user_id
            )
        ).first()
        if preference is not None and not getattr(preference, preference_field):
            return
        notification = Notification(
            user_id=user_id,
            category=category,
            title=title,
            body=body,
            url=url,
            created_at=_now(),
        )
        session.add(notification)
        session.commit()
        session.refresh(notification)
        notification_id = notification.id
    _deliver(notification_id)


def notify_new_message(conversation_id: int, sender_id: int) -> None:
    with Session(engine) as session:
        conversation = session.get(Conversation, conversation_id)
        sender = session.get(User, sender_id)
        if conversation is None or sender is None:
            return
        recipient_id = (
            conversation.participant_two_id
            if conversation.participant_one_id == sender_id
            else conversation.participant_one_id
        )
        if recipient_id == sender_id:
            return
        sender_name = sender.display_name or sender.username
    _notify_user(
        recipient_id,
        "messages",
        "New message",
        f"{sender_name} sent you a message.",
        f"/app/messages/{conversation_id}",
    )


def notify_new_listing(listing_id: int) -> None:
    with Session(engine) as session:
        listing = session.get(Listing, listing_id)
        if listing is None:
            return
        admins = session.exec(select(User).where(User.role == "admin")).all()
        admin_ids = [admin.id for admin in admins]
        title = listing.title
    for admin_id in admin_ids:
        _notify_user(
            admin_id,
            "admin_alerts",
            "Listing needs review",
            f"{title} was submitted for review.",
            "/admin/listings",
        )


def notify_listing_update(listing_id: int) -> None:
    with Session(engine) as session:
        listing = session.get(Listing, listing_id)
        if listing is None:
            return
        landlord_id = listing.landlord_id
        title = listing.title
        status = listing.status
    _notify_user(
        landlord_id,
        "listing_updates",
        "Listing review update",
        f"{title} is now {status}.",
        "/landlord/listings",
    )


def notify_support_request(request_id: int) -> None:
    with Session(engine) as session:
        request = session.get(SupportRequest, request_id)
        if request is None or request.status != "open":
            return
        user = session.get(User, request.user_id)
        if user is None or user.role == "admin":
            return
        username = user.display_name or user.username
        message = request.message
        admins = session.exec(select(User).where(User.role == "admin")).all()
        admin_ids = [admin.id for admin in admins]
    for admin_id in admin_ids:
        _notify_user(
            admin_id,
            "admin_alerts",
            "Support request",
            f"{username}: {message[:180]}",
            "/admin/support",
        )
