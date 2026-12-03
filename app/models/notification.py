from sqlmodel import Field, SQLModel


class PushSubscription(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    endpoint: str = Field(unique=True, index=True, max_length=2048)
    p256dh: str
    auth: str
    created_at: str


class NotificationPreference(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", unique=True, index=True)
    messages: bool = True
    listing_updates: bool = True
    admin_alerts: bool = True


class Notification(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    category: str
    title: str
    body: str
    url: str
    created_at: str
    sent_at: str | None = None


class SupportRequest(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    message: str
    status: str = "open"
    created_at: str
    resolved_at: str | None = None
