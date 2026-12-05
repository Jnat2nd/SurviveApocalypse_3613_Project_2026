from sqlmodel import Field, SQLModel


class Conversation(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    listing_id: int | None = Field(default=None, foreign_key="listing.id", index=True)
    participant_one_id: int = Field(foreign_key="user.id", index=True)
    participant_two_id: int = Field(foreign_key="user.id", index=True)
    created_at: str
    participant_one_deleted_at: str | None = None
    participant_two_deleted_at: str | None = None


class ConversationMessage(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    conversation_id: int = Field(foreign_key="conversation.id", index=True)
    sender_id: int = Field(foreign_key="user.id", index=True)
    body: str
    created_at: str
    delivered_at: str | None = None
    read_at: str | None = None
    deleted_for_sender_at: str | None = None
    deleted_for_everyone_at: str | None = None
    attachment_path: str | None = None
    attachment_name: str | None = None
    attachment_content_type: str | None = None
    attachment_size: int | None = None
