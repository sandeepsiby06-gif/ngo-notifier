"""
SQLAlchemy 2.x ORM models and database setup for the NGO Notifier.
Tables: Donor, Template, Event, NotificationLog.
Run this file directly to initialise (create) all tables in the database.
"""

import os
from datetime import datetime, timezone

from dotenv import load_dotenv
from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    create_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

# ---------------------------------------------------------------------------
# 1. Load environment variables from .env
# ---------------------------------------------------------------------------
load_dotenv(override=True)  # override=True ensures .env always wins over system env vars

DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    raise ValueError("DATABASE_URL is not set. Add it to your .env file.")

# SQLAlchemy 2.x defaults to the newer psycopg3 driver (module name 'psycopg').
# We only have psycopg2-binary installed, so we explicitly tell SQLAlchemy to
# use psycopg2 by rewriting the scheme to 'postgresql+psycopg2://'.
# This works whether the URL starts with 'postgresql://' or 'postgres://'
# (Supabase / Neon sometimes return the latter).
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg2://", 1)
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg2://", 1)

# ---------------------------------------------------------------------------
# 2. Create the SQLAlchemy engine and session factory
# ---------------------------------------------------------------------------
# pool_pre_ping=True: tests each connection before using it,
# so stale connections from cloud DBs are detected and refreshed automatically.
engine = create_engine(DATABASE_URL, pool_pre_ping=True)

# SessionLocal is a factory; call SessionLocal() to get a new DB session.
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)


# ---------------------------------------------------------------------------
# 3. Base class — all ORM models inherit from this
# ---------------------------------------------------------------------------
class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------------------
# 4. Models
# ---------------------------------------------------------------------------

class Donor(Base):
    """
    Stores every person the NGO wants to notify.
    is_active lets staff 'soft-delete' a donor without losing history.
    """
    __tablename__ = "donors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    phone: Mapped[str | None] = mapped_column(String(50), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    # Relationship: one donor → many log entries
    logs: Mapped[list["NotificationLog"]] = relationship("NotificationLog", back_populates="donor")

    def __repr__(self) -> str:
        return f"<Donor id={self.id} name={self.name!r} email={self.email!r}>"


class Template(Base):
    """
    Reusable email templates.
    Use {name}, {event_name}, {event_date} as placeholders in subject/body.
    """
    __tablename__ = "templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)   # internal label
    subject: Mapped[str] = mapped_column(String(500), nullable=False)  # email subject line
    body: Mapped[str] = mapped_column(Text, nullable=False)            # email body text

    # Relationship: one template → many events
    events: Mapped[list["Event"]] = relationship("Event", back_populates="template")

    def __repr__(self) -> str:
        return f"<Template id={self.id} title={self.title!r}>"


class Event(Base):
    """
    An upcoming NGO event that donors should be reminded about.

    days_before: how many days before event_date reminders should start.
    The notifier sends reminders when:
        event_date - days_before  <=  today (IST)  <=  event_date
    """
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_name: Mapped[str] = mapped_column(String(255), nullable=False)
    event_date: Mapped[datetime] = mapped_column(DateTime(timezone=False), nullable=False)
    days_before: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    template_id: Mapped[int] = mapped_column(ForeignKey("templates.id"), nullable=False)

    # Relationships
    template: Mapped["Template"] = relationship("Template", back_populates="events")
    logs: Mapped[list["NotificationLog"]] = relationship("NotificationLog", back_populates="event")

    def __repr__(self) -> str:
        return f"<Event id={self.id} name={self.event_name!r} date={self.event_date}>"


class NotificationLog(Base):
    """
    One row per send attempt (one donor × one event).
    status is either 'Sent' or 'Failed'.
    error_message captures the exception text when status is 'Failed'.

    An index on (event_id, donor_id) makes it fast to check whether a donor
    has already been notified for a given event.
    """
    __tablename__ = "notification_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id"), nullable=False)
    donor_id: Mapped[int] = mapped_column(ForeignKey("donors.id"), nullable=False)
    sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(String(10), nullable=False)   # 'Sent' or 'Failed'
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Relationships
    event: Mapped["Event"] = relationship("Event", back_populates="logs")
    donor: Mapped["Donor"] = relationship("Donor", back_populates="logs")

    # Index so notifier.py can quickly find "already notified?" rows
    __table_args__ = (
        Index("ix_logs_event_donor", "event_id", "donor_id"),
    )

    def __repr__(self) -> str:
        return f"<NotificationLog id={self.id} event={self.event_id} donor={self.donor_id} status={self.status!r}>"


# ---------------------------------------------------------------------------
# 5. init_db — creates all tables (safe to run multiple times)
# ---------------------------------------------------------------------------

def init_db() -> None:
    """
    Create all tables defined above in the connected database.
    Uses 'CREATE TABLE IF NOT EXISTS' logic, so it is safe to call
    even if tables already exist — nothing gets dropped or overwritten.
    """
    Base.metadata.create_all(bind=engine)


# ---------------------------------------------------------------------------
# 6. Quick test: run `python database.py` to initialise the DB
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    print("Connecting to database and creating tables...")
    init_db()
    # Print the names of every table that SQLAlchemy now knows about
    table_names = list(Base.metadata.tables.keys())
    print("Tables ready:", table_names)
