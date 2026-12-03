from pydantic import AnyHttpUrl, BaseModel, Field


class NotificationPreferencesBody(BaseModel):
    messages: bool
    listing_updates: bool
    admin_alerts: bool


class PushKeysBody(BaseModel):
    p256dh: str = Field(min_length=1)
    auth: str = Field(min_length=1)


class PushSubscriptionBody(BaseModel):
    endpoint: AnyHttpUrl
    keys: PushKeysBody


class SupportRequestBody(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
