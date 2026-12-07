from pydantic import BaseModel, Field


class NotificationPreferencesBody(BaseModel):
    messages: bool
    listing_updates: bool
    admin_alerts: bool


class SupportRequestBody(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
