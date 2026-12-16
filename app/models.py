from __future__ import annotations

from datetime import date, datetime
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy import Enum as SQLEnum
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.security import utcnow
from app.db.session import Base
from app.domain.enums import (
    AccountType,
    SubmissionStatus,
    SurfaceType,
    BookingStatus,
    ClubBookingStatus,
    GameStatus,
    GameType,
    Gender,
    GenderFilter,
    ParticipantStatus,
    PartnerStatus,
    PaymentMode,
    ShareStatus,
    SlotStatus,
)


def enum_type(enum_cls: type) -> SQLEnum:
    return SQLEnum(
        enum_cls,
        values_callable=lambda obj: [item.value for item in obj],
        native_enum=False,
    )


user_preferred_sports = Table(
    "user_preferred_sports",
    Base.metadata,
    Column(
        "user_id",
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "sport_id",
        String(64),
        ForeignKey("sports.id", ondelete="CASCADE"),
        primary_key=True,
    ),
)


venue_sports = Table(
    "venue_sports",
    Base.metadata,
    Column(
        "venue_id",
        String(64),
        ForeignKey("venues.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "sport_id",
        String(64),
        ForeignKey("sports.id", ondelete="CASCADE"),
        primary_key=True,
    ),
)


class City(Base):
    __tablename__ = "cities"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    timezone: Mapped[str] = mapped_column(String(80), default="Europe/Moscow")
    center_lat: Mapped[float] = mapped_column(Numeric(9, 6), nullable=False)
    center_lng: Mapped[float] = mapped_column(Numeric(9, 6), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    clubs: Mapped[list[Club]] = relationship(back_populates="city")
    users: Mapped[list[User]] = relationship(back_populates="city")


class Sport(Base):
    __tablename__ = "sports"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    icon: Mapped[str] = mapped_column(String(16), nullable=False)
    color: Mapped[str] = mapped_column(String(16), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)

    venues: Mapped[list[Venue]] = relationship(secondary=venue_sports, back_populates="sports")
    preferred_by_users: Mapped[list[User]] = relationship(
        secondary=user_preferred_sports,
        back_populates="preferred_sports",
    )


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    is_payment_admin: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    show_public_profile: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    terms_version: Mapped[str | None] = mapped_column(String(80))
    terms_accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consent_version: Mapped[str | None] = mapped_column(String(80))
    consent_accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    account_type: Mapped[AccountType] = mapped_column(
        enum_type(AccountType), default=AccountType.player, server_default="player", nullable=False,
    )
    phone: Mapped[str | None] = mapped_column(String(20), index=True)
    email: Mapped[str | None] = mapped_column(String(254), index=True)
    # Set once the owner proved control of the contact by a code or a call.
    # Code and call sign-in only accept a verified contact (see player_accounts).
    phone_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    login: Mapped[str | None] = mapped_column(String(64), unique=True, index=True)
    password_hash: Mapped[str | None] = mapped_column(String(256))
    club_login: Mapped[str | None] = mapped_column(String(64), unique=True, index=True)
    club_password_hash: Mapped[str | None] = mapped_column(String(256))
    moderator_login: Mapped[str | None] = mapped_column(String(64), unique=True, index=True)
    moderator_password_hash: Mapped[str | None] = mapped_column(String(256))
    club_name: Mapped[str | None] = mapped_column(String(160))
    name: Mapped[str | None] = mapped_column(String(80))
    last_name: Mapped[str | None] = mapped_column(String(80))
    middle_name: Mapped[str | None] = mapped_column(String(80))
    avatar_url: Mapped[str | None] = mapped_column(String(500))
    birth_date: Mapped[date | None] = mapped_column(Date)
    gender: Mapped[Gender | None] = mapped_column(enum_type(Gender))
    city_id: Mapped[str | None] = mapped_column(ForeignKey("cities.id", ondelete="SET NULL"))
    geo_lat: Mapped[float | None] = mapped_column(Numeric(9, 6))
    geo_lng: Mapped[float | None] = mapped_column(Numeric(9, 6))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
    )

    city: Mapped[City | None] = relationship(back_populates="users")
    preferred_sports: Mapped[list[Sport]] = relationship(
        secondary=user_preferred_sports,
        back_populates="preferred_by_users",
        lazy="selectin",
    )
    bookings: Mapped[list[Booking]] = relationship(back_populates="organizer")
    games: Mapped[list[Game]] = relationship(back_populates="organizer")

    __table_args__ = (
        UniqueConstraint("phone", "account_type", name="uq_users_phone_account_type"),
        UniqueConstraint("email", "account_type", name="uq_users_email_account_type"),
    )


class ClubLoginAttempt(Base):
    __tablename__ = "club_login_attempts"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    login: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    client_ip: Mapped[str | None] = mapped_column(String(45), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class RegistrationAttempt(Base):
    __tablename__ = "registration_attempts"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    client_ip: Mapped[str] = mapped_column(String(45), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
    )
    token_hash: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    user: Mapped[User] = relationship()


class PhoneCallChallenge(Base):
    # Separate from legacy code challenges, which cannot authorize this flow.
    __tablename__ = "phone_call_challenges"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    phone: Mapped[str] = mapped_column(String(20), index=True, nullable=False)
    account_type: Mapped[AccountType] = mapped_column(
        enum_type(AccountType), default=AccountType.player, server_default="player", nullable=False,
    )
    provider_check_id: Mapped[str] = mapped_column(String(80), nullable=False)
    # The signed-in account that asked to verify this phone; NULL for sign-in.
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EmailAuthChallenge(Base):
    __tablename__ = "email_auth_challenges"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(254), index=True, nullable=False)
    account_type: Mapped[AccountType] = mapped_column(
        enum_type(AccountType), default=AccountType.player, server_default="player", nullable=False,
    )
    client_ip: Mapped[str | None] = mapped_column(String(45), index=True)
    # The signed-in account that asked to verify this address; NULL for sign-in.
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    code_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    provider_email_id: Mapped[str | None] = mapped_column(String(80))
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Club(Base):
    __tablename__ = "clubs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), index=True,
    )
    city_id: Mapped[str] = mapped_column(ForeignKey("cities.id", ondelete="RESTRICT"), index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    address: Mapped[str] = mapped_column(String(240), nullable=False)
    geo_lat: Mapped[float] = mapped_column(Numeric(9, 6), nullable=False)
    geo_lng: Mapped[float] = mapped_column(Numeric(9, 6), nullable=False)
    photos: Mapped[list[str]] = mapped_column(JSONB, default=list)
    description: Mapped[str] = mapped_column(Text, default="")
    working_hours: Mapped[dict] = mapped_column(JSONB, default=dict)
    cancellation_policy: Mapped[str] = mapped_column(Text, default="")
    free_cancel_hours: Mapped[int] = mapped_column(Integer, default=24, server_default="24")
    confirmation_cutoff_minutes: Mapped[int] = mapped_column(Integer, default=60, server_default="60")
    partner_status: Mapped[PartnerStatus] = mapped_column(
        enum_type(PartnerStatus),
        default=PartnerStatus.active,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    city: Mapped[City] = relationship(back_populates="clubs")
    venues: Mapped[list[Venue]] = relationship(
        back_populates="club",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class Venue(Base):
    __tablename__ = "venues"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    club_id: Mapped[str] = mapped_column(ForeignKey("clubs.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    capacity_min: Mapped[int] = mapped_column(Integer, nullable=False)
    capacity_max: Mapped[int] = mapped_column(Integer, nullable=False)
    base_price_per_hour: Mapped[int] = mapped_column(Integer, nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    managed_schedule: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    cancellation_policy: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    rating: Mapped[float] = mapped_column(Numeric(3, 2), default=0)
    description: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    club: Mapped[Club] = relationship(back_populates="venues", lazy="selectin")
    sports: Mapped[list[Sport]] = relationship(secondary=venue_sports, back_populates="venues", lazy="selectin")
    time_slots: Mapped[list[TimeSlot]] = relationship(back_populates="venue")

    __table_args__ = (
        CheckConstraint("capacity_min >= 1", name="ck_venue_capacity_min"),
        CheckConstraint("capacity_max >= capacity_min", name="ck_venue_capacity_range"),
        CheckConstraint("base_price_per_hour > 0", name="ck_venue_price_positive"),
    )


class VenueAvailability(Base):
    __tablename__ = "venue_availability"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    venue_id: Mapped[str] = mapped_column(ForeignKey("venues.id", ondelete="CASCADE"), index=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        CheckConstraint("ends_at > starts_at", name="ck_venue_availability_window"),
        UniqueConstraint("venue_id", "starts_at", "ends_at", name="uq_venue_availability_window"),
    )


class TimeSlot(Base):
    __tablename__ = "time_slots"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    venue_id: Mapped[str] = mapped_column(ForeignKey("venues.id", ondelete="CASCADE"), index=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    price: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[SlotStatus] = mapped_column(enum_type(SlotStatus), default=SlotStatus.free, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    venue: Mapped[Venue] = relationship(back_populates="time_slots")
    locks: Mapped[list[SlotLock]] = relationship(back_populates="time_slot", cascade="all, delete-orphan")

    __table_args__ = (
        UniqueConstraint("venue_id", "starts_at", "ends_at", name="uq_time_slot_window"),
        CheckConstraint("ends_at > starts_at", name="ck_time_slot_window"),
        CheckConstraint("price > 0", name="ck_time_slot_price_positive"),
    )


class SlotLock(Base):
    __tablename__ = "slot_locks"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    time_slot_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("time_slots.id", ondelete="CASCADE"),
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    time_slot: Mapped[TimeSlot] = relationship(back_populates="locks")
    user: Mapped[User] = relationship()


class Booking(Base):
    __tablename__ = "bookings"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organizer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        index=True,
    )
    venue_id: Mapped[str] = mapped_column(ForeignKey("venues.id", ondelete="RESTRICT"), index=True)
    time_slot_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("time_slots.id", ondelete="RESTRICT"),
        index=True,
    )
    total_price: Mapped[int] = mapped_column(Integer, nullable=False)
    players_count: Mapped[int] = mapped_column(Integer, nullable=False)
    share_price: Mapped[int] = mapped_column(Integer, nullable=False)
    payment_mode: Mapped[PaymentMode] = mapped_column(
        enum_type(PaymentMode),
        default=PaymentMode.split,
        server_default=PaymentMode.split.value,
    )
    status: Mapped[BookingStatus] = mapped_column(
        enum_type(BookingStatus),
        default=BookingStatus.confirmed,
        index=True,
    )
    invite_token: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    free_cancel_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    club_status: Mapped[ClubBookingStatus | None] = mapped_column(enum_type(ClubBookingStatus))
    club_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    club_response_deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
    )

    organizer: Mapped[User] = relationship(back_populates="bookings", lazy="selectin")
    venue: Mapped[Venue] = relationship(lazy="selectin")
    time_slot: Mapped[TimeSlot] = relationship(lazy="selectin")
    shares: Mapped[list[BookingShare]] = relationship(
        back_populates="booking",
        cascade="all, delete-orphan",
        lazy="selectin",
    )
    game: Mapped[Game | None] = relationship(back_populates="booking", uselist=False, lazy="selectin")

    __table_args__ = (
        CheckConstraint("total_price > 0", name="ck_booking_total_price_positive"),
        CheckConstraint("players_count >= 1", name="ck_booking_players_positive"),
        CheckConstraint("share_price > 0", name="ck_booking_share_price_positive"),
    )


class BookingShare(Base):
    __tablename__ = "booking_shares"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    booking_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("bookings.id", ondelete="CASCADE"),
        index=True,
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=True,
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    code: Mapped[str] = mapped_column(String(8), nullable=False)
    payer_name: Mapped[str | None] = mapped_column(String(160))
    note: Mapped[str | None] = mapped_column(String(1000))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    refunded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    released_for_refund: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    refund_amount: Mapped[int | None] = mapped_column(Integer)
    expense_report_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[ShareStatus] = mapped_column(
        enum_type(ShareStatus),
        default=ShareStatus.open,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    booking: Mapped[Booking] = relationship(back_populates="shares")
    user: Mapped[User | None] = relationship(lazy="selectin")

    __table_args__ = (
        Index("uq_booking_active_share_user", "booking_id", "user_id", unique=True,
              postgresql_where=text("NOT released_for_refund")),
        UniqueConstraint("code", name="uq_booking_share_code"),
        CheckConstraint("amount > 0", name="ck_booking_share_amount_positive"),
        CheckConstraint("(status = 'open' AND user_id IS NULL) OR (status <> 'open' AND user_id IS NOT NULL)",
                        name="ck_share_owner"),
    )


class Game(Base):
    __tablename__ = "games"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organizer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        index=True,
    )
    sport_id: Mapped[str] = mapped_column(ForeignKey("sports.id", ondelete="RESTRICT"), index=True)
    booking_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("bookings.id", ondelete="CASCADE"),
        unique=True,
    )
    capacity: Mapped[int] = mapped_column(Integer, nullable=False)
    level: Mapped[str | None] = mapped_column(String(160))
    format: Mapped[str | None] = mapped_column(String(160))
    description: Mapped[str | None] = mapped_column(String(5000))
    type: Mapped[GameType] = mapped_column(enum_type(GameType), nullable=False)
    gender_filter: Mapped[GenderFilter] = mapped_column(enum_type(GenderFilter), default=GenderFilter.any)
    price_per_person: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[GameStatus] = mapped_column(enum_type(GameStatus), default=GameStatus.collecting, index=True)
    invite_token: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
    )

    organizer: Mapped[User] = relationship(back_populates="games", lazy="selectin")
    sport: Mapped[Sport] = relationship(lazy="selectin")
    booking: Mapped[Booking] = relationship(back_populates="game", lazy="selectin")
    participants: Mapped[list[GameParticipant]] = relationship(
        back_populates="game",
        cascade="all, delete-orphan",
        lazy="selectin",
    )

    __table_args__ = (
        CheckConstraint("capacity >= 2", name="ck_game_capacity_min"),
        CheckConstraint("price_per_person > 0", name="ck_game_price_positive"),
    )


class GameParticipant(Base):
    __tablename__ = "game_participants"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    game_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("games.id", ondelete="CASCADE"),
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
    )
    booking_share_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("booking_shares.id", ondelete="SET NULL"),
    )
    status: Mapped[ParticipantStatus] = mapped_column(
        enum_type(ParticipantStatus),
        default=ParticipantStatus.joined,
        index=True,
    )
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    game: Mapped[Game] = relationship(back_populates="participants")
    user: Mapped[User] = relationship(lazy="selectin")
    booking_share: Mapped[BookingShare | None] = relationship(lazy="selectin")

    __table_args__ = (UniqueConstraint("game_id", "user_id", name="uq_game_participant_user"),)


class SupportRequest(Base):
    __tablename__ = "support_requests"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
    )
    subject: Mapped[str] = mapped_column(String(160), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(40), default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    action: Mapped[str] = mapped_column(String(120), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(80), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(120), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    event_key: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    type: Mapped[str] = mapped_column(String(40), nullable=False)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    booking_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("bookings.id", ondelete="CASCADE"))
    game_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("games.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PaymentEmailEvent(Base):
    __tablename__ = "payment_email_events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    booking_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("bookings.id", ondelete="CASCADE"), index=True)
    share_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("booking_shares.id", ondelete="SET NULL"))
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ModeratorLoginAttempt(Base):
    __tablename__ = "moderator_login_attempts"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    login: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    client_ip: Mapped[str | None] = mapped_column(String(45), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class VenueSubmission(Base):
    """Public facilities are independent of clubs. Only approved rows are published."""
    __tablename__ = "venue_submissions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    submitted_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    city_id: Mapped[str] = mapped_column(ForeignKey("cities.id", ondelete="RESTRICT"), index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    address: Mapped[str] = mapped_column(String(240), nullable=False)
    geo_lat: Mapped[float] = mapped_column(Numeric(9, 6), nullable=False)
    geo_lng: Mapped[float] = mapped_column(Numeric(9, 6), nullable=False)
    sport_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    surface: Mapped[SurfaceType] = mapped_column(enum_type(SurfaceType), nullable=False)
    has_lighting: Mapped[bool] = mapped_column(Boolean, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[SubmissionStatus] = mapped_column(enum_type(SubmissionStatus), nullable=False,
                                                  default=SubmissionStatus.pending, index=True)
    reviewed_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

    __table_args__ = (
        CheckConstraint("geo_lat BETWEEN -90 AND 90 AND geo_lng BETWEEN -180 AND 180", name="ck_submission_coordinates"),
        CheckConstraint("(status = 'pending' AND reviewed_at IS NULL AND reviewed_by_id IS NULL) OR "
                        "(status IN ('approved', 'rejected') AND reviewed_at IS NOT NULL AND reviewed_by_id IS NOT NULL)",
                        name="ck_submission_review"),
    )
