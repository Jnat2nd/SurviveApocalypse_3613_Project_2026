import logging
import re
import threading
import time
from contextlib import contextmanager

from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError, OperationalError, ProgrammingError
from sqlmodel import Session, SQLModel, create_engine

from app.config import get_settings
from app.services import storage

logger = logging.getLogger(__name__)

_schema_lock = threading.Lock()


def sqlalchemy_uri(uri: str) -> str:
    """Accept Render's postgres:// URLs in the sync SQLAlchemy engine."""
    if uri.startswith("postgres://"):
        return "postgresql+psycopg2://" + uri[len("postgres://") :]
    if uri.startswith("postgresql://"):
        return "postgresql+psycopg2://" + uri[len("postgresql://") :]
    return uri


engine = create_engine(
    sqlalchemy_uri(get_settings().database_uri),
    echo=False,
    pool_size=get_settings().db_pool_size,
    max_overflow=get_settings().db_additional_overflow,
    pool_timeout=get_settings().db_pool_timeout,
    pool_recycle=get_settings().db_pool_recycle,
)


_USER_COLUMN_DEFINITIONS = {
    "profile_picture": "VARCHAR",
}

_LISTING_COLUMN_DEFINITIONS = {
    "description": "VARCHAR NOT NULL DEFAULT ''",
    "property_type": "VARCHAR NOT NULL DEFAULT ''",
    "address": "VARCHAR NOT NULL DEFAULT ''",
    "security_deposit": "INTEGER NOT NULL DEFAULT 0",
    "last_verified_at": "VARCHAR",
}

_OWNERSHIP_DOCUMENT_KEY_PATTERN = re.compile(
    r"^ownership-documents/\d+/[0-9a-f]{32}\.pdf$"
)

_REVIEW_DECISION_COLUMN_DEFINITIONS = {
    "checklist_json": "TEXT NOT NULL DEFAULT '{}'",
}

_CONVERSATION_MESSAGE_COLUMN_DEFINITIONS = {
    "delivered_at": "VARCHAR",
    "deleted_for_sender_at": "VARCHAR",
    "deleted_for_everyone_at": "VARCHAR",
    "attachment_path": "VARCHAR",
    "attachment_name": "VARCHAR",
    "attachment_content_type": "VARCHAR",
    "attachment_size": "INTEGER",
}

_CONVERSATION_COLUMN_DEFINITIONS = {
    "participant_one_deleted_at": "VARCHAR",
    "participant_two_deleted_at": "VARCHAR",
}



def _add_missing_user_columns() -> None:
    from app.models.user import User

    table_name = User.__tablename__
    if table_name not in inspect(engine).get_table_names():
        return
    existing = {column["name"] for column in inspect(engine).get_columns(table_name)}
    for name, definition in _USER_COLUMN_DEFINITIONS.items():
        if name in existing:
            continue
        with engine.begin() as connection:
            connection.execute(
                text(f'ALTER TABLE "{table_name}" ADD COLUMN "{name}" {definition}')
            )


def _add_missing_listing_columns() -> None:
    existing = {column["name"] for column in inspect(engine).get_columns("listing")}
    for name, definition in _LISTING_COLUMN_DEFINITIONS.items():
        if name in existing:
            continue
        with engine.begin() as connection:
            connection.execute(text(f"ALTER TABLE listing ADD COLUMN {name} {definition}"))


def _remove_obsolete_listing_columns() -> None:
    table_name = "listing"
    if table_name not in inspect(engine).get_table_names():
        return
    existing = {column["name"] for column in inspect(engine).get_columns(table_name)}
    if "ownership_documents" in existing:
        with engine.connect() as connection:
            document_rows = connection.execute(
                text(
                    "SELECT ownership_documents FROM listing "
                    "WHERE ownership_documents IS NOT NULL "
                    "AND ownership_documents != ''"
                )
            ).scalars()
            document_keys = {
                key.strip()
                for value in document_rows
                for key in value.split(",")
                if key.strip()
            }

        invalid_keys = [
            key
            for key in document_keys
            if not _OWNERSHIP_DOCUMENT_KEY_PATTERN.fullmatch(key)
        ]
        if invalid_keys:
            raise RuntimeError(
                "Cannot safely remove ownership document files with unexpected "
                "storage keys."
            )

        if document_keys:
            private_storage = storage.get_private_storage()
            for key in document_keys:
                private_storage.delete(key)

    obsolete_columns = {"utilities_included", "ownership_documents"} & existing
    for column in obsolete_columns:
        with engine.begin() as connection:
            connection.execute(
                text(f'ALTER TABLE "{table_name}" DROP COLUMN "{column}"')
            )


def _add_missing_review_decision_columns() -> None:
    from app.models.review_decision import ReviewDecision

    table_name = ReviewDecision.__tablename__
    if table_name not in inspect(engine).get_table_names():
        return
    existing = {
        column["name"] for column in inspect(engine).get_columns(table_name)
    }
    for name, definition in _REVIEW_DECISION_COLUMN_DEFINITIONS.items():
        if name in existing:
            continue
        with engine.begin() as connection:
            connection.execute(
                text(f'ALTER TABLE "{table_name}" ADD COLUMN "{name}" {definition}')
            )


def _add_missing_conversation_message_columns() -> None:
    from app.models.conversation import ConversationMessage

    table_name = ConversationMessage.__tablename__
    if table_name not in inspect(engine).get_table_names():
        return
    existing = {
        column["name"]
        for column in inspect(engine).get_columns(table_name)
    }
    for name, definition in _CONVERSATION_MESSAGE_COLUMN_DEFINITIONS.items():
        if name in existing:
            continue
        with engine.begin() as connection:
            connection.execute(
                text(f'ALTER TABLE "{table_name}" ADD COLUMN "{name}" {definition}')
            )


def _add_missing_conversation_columns() -> None:
    from app.models.conversation import Conversation

    table_name = Conversation.__tablename__
    if table_name not in inspect(engine).get_table_names():
        return
    existing = {
        column["name"] for column in inspect(engine).get_columns(table_name)
    }
    for name, definition in _CONVERSATION_COLUMN_DEFINITIONS.items():
        if name in existing:
            continue
        with engine.begin() as connection:
            connection.execute(
                text(f'ALTER TABLE "{table_name}" ADD COLUMN "{name}" {definition}')
            )


def create_db_and_tables() -> None:
    # Ensure model modules are imported so tables are registered on metadata.
    import app.models  # noqa: F401

    SQLModel.metadata.create_all(engine)
    _add_missing_user_columns()
    _add_missing_listing_columns()
    _remove_obsolete_listing_columns()
    _add_missing_review_decision_columns()
    _add_missing_conversation_columns()
    _add_missing_conversation_message_columns()


def drop_all() -> None:
    SQLModel.metadata.drop_all(bind=engine)


def is_db_not_ready_error(exc: BaseException) -> bool:
    """True when Postgres is unreachable or the schema/tables are missing."""
    if isinstance(exc, OperationalError):
        return True
    if isinstance(exc, ProgrammingError):
        return True
    if isinstance(exc, DBAPIError) and getattr(exc, "connection_invalidated", False):
        return True

    text = str(exc).lower()
    markers = (
        "does not exist",
        "undefinedtable",
        "undefined table",
        "no such table",
        "relation ",
        "could not connect",
        "connection refused",
        "connection timed out",
        "server closed the connection",
        "the database system is starting up",
        "remaining connection slots",
        "too many connections",
        "ssl connection has been closed",
    )
    return any(m in text for m in markers)


def ensure_db_and_tables(
    *,
    retries: int = 8,
    delay_seconds: float = 2.0,
) -> None:
    """Create tables, retrying while the prod DB is still coming up."""
    last: BaseException | None = None
    for attempt in range(1, retries + 1):
        try:
            with _schema_lock:
                create_db_and_tables()
            if attempt > 1:
                logger.info("Database schema ready after %s attempt(s)", attempt)
            return
        except Exception as exc:  # noqa: BLE001 — first-boot resilience
            last = exc
            if not is_db_not_ready_error(exc) or attempt >= retries:
                raise
            logger.warning(
                "Database not ready (attempt %s/%s): %s",
                attempt,
                retries,
                exc,
            )
            time.sleep(delay_seconds * attempt)
    if last is not None:
        raise last


def recover_if_uninitialized(exc: BaseException) -> bool:
    """If *exc* looks like a missing schema, create tables and return True."""
    if not is_db_not_ready_error(exc):
        return False
    logger.warning("Uninitialized database detected; creating tables: %s", exc)
    ensure_db_and_tables()
    return True


def _session_generator():
    with Session(engine) as session:
        try:
            yield session
        except Exception as e:
            logger.error(f"Database session error: {e}")
            raise
        finally:
            session.close()


def get_session():
    yield from _session_generator()


@contextmanager
def get_cli_session():
    yield from _session_generator()
