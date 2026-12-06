from datetime import datetime, timezone

from sqlalchemy import event
from sqlmodel import Field, SQLModel


class ListingStatusHistory(SQLModel, table=True):
    __tablename__ = "listing_status_history"

    id: int | None = Field(default=None, primary_key=True)
    listing_id: int = Field(foreign_key="listing.id", index=True)
    actor_id: int = Field(foreign_key="user.id", index=True)
    action: str
    from_status: str | None = None
    to_status: str
    reason: str = ""
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc), index=True
    )


@event.listens_for(ListingStatusHistory, "before_update")
def _prevent_status_history_update(mapper, connection, target) -> None:
    raise ValueError("listing status history is append-only")


@event.listens_for(ListingStatusHistory, "before_delete")
def _prevent_status_history_delete(mapper, connection, target) -> None:
    raise ValueError("listing status history is append-only")
