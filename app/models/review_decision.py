from datetime import datetime, timezone

from sqlalchemy import Column, Text, event
from sqlmodel import Field, SQLModel


class ReviewDecision(SQLModel, table=True):
    __tablename__ = "review_decision"

    id: int | None = Field(default=None, primary_key=True)
    listing_id: int = Field(foreign_key="listing.id", index=True)
    admin_id: int = Field(foreign_key="user.id", index=True)
    decision: str
    reason: str = ""
    checklist_json: str = Field(
        default="{}",
        sa_column=Column(Text, nullable=False, default="{}", server_default="{}"),
    )
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc), index=True
    )


@event.listens_for(ReviewDecision, "before_update")
def _prevent_review_decision_update(mapper, connection, target) -> None:
    raise ValueError("review decisions are append-only")


@event.listens_for(ReviewDecision, "before_delete")
def _prevent_review_decision_delete(mapper, connection, target) -> None:
    raise ValueError("review decisions are append-only")
