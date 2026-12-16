from datetime import date, datetime, timedelta
from uuid import UUID
from typing import Literal

from app.services.sms_ru import CallStatus
from app.core.security import normalize_club_login, normalize_email, normalize_phone

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_serializer, model_validator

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
    GamePayment,
    ShareStatus,
    SlotStatus,
)


class APIModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class TokenPair(APIModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_at: datetime


class DevAuthIn(APIModel):
    account_type: AccountType = AccountType.player


class PhoneCallStartIn(APIModel):
    account_type: AccountType = AccountType.player
    phone: str
    consent_accepted: bool


class PhoneCallStartOut(APIModel):
    challenge_id: UUID
    expires_at: datetime
    call_phone: str
    call_phone_pretty: str


class PhoneCallStatusIn(APIModel):
    challenge_id: UUID


class PhoneCallStatusOut(APIModel):
    status: CallStatus
    tokens: TokenPair | None = None


class EmailStartIn(APIModel):
    account_type: AccountType = AccountType.player
    email: str = Field(max_length=254)
    consent_accepted: bool

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        normalize_email(value)
        # Preserve the delivery address; canonicalization is for identity/limits.
        return value.strip().lower()


class EmailStartOut(APIModel):
    challenge_id: UUID
    expires_at: datetime
    resend_available_at: datetime


class EmailVerifyIn(APIModel):
    challenge_id: UUID
    code: str = Field(min_length=6, max_length=6, pattern=r"^[0-9]{6}$")


class RefreshTokenIn(APIModel):
    refresh_token: str


class SportRead(APIModel):
    id: str
    name: str
    icon: str
    color: str
    sort_order: int


class UserRead(APIModel):
    id: UUID
    account_type: AccountType = AccountType.player
    is_payment_admin: bool = False
    show_public_profile: bool = False
    phone: str | None = None
    email: str | None = None
    phone_verified: bool = False
    email_verified: bool = False
    login: str | None = None
    club_name: str | None = None
    name: str | None = None
    last_name: str | None = None
    middle_name: str | None = None
    avatar_url: str | None = None
    birth_date: date | None = None
    gender: Gender | None = None
    city_id: str | None = None
    geo_lat: float | None = None
    geo_lng: float | None = None
    preferred_sports: list[SportRead] = []
    created_at: datetime


class UserUpdateIn(APIModel):
    name: str | None = Field(default=None, max_length=80)
    last_name: str | None = Field(default=None, max_length=80)
    middle_name: str | None = Field(default=None, max_length=80)
    avatar_url: str | None = Field(default=None, max_length=500)
    birth_date: date | None = None
    gender: Gender | None = None
    city_id: str | None = None
    geo_lat: float | None = None
    geo_lng: float | None = None
    preferred_sport_ids: list[str] | None = None
    show_public_profile: bool | None = None

    @field_validator("name", "last_name", "middle_name", mode="before")
    @classmethod
    def normalize_name(cls, value: str | None) -> str | None:
        if isinstance(value, str):
            return " ".join(value.split()) or None
        return value

    @field_validator("preferred_sport_ids")
    @classmethod
    def validate_sports_count(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return value
        unique = list(dict.fromkeys(value))
        if len(unique) > 6:
            raise ValueError("select at most 6 sports")
        return unique


class ClubRead(APIModel):
    id: str
    city_id: str
    name: str
    address: str
    geo_lat: float
    geo_lng: float
    photos: list[str]
    description: str
    working_hours: dict
    cancellation_policy: str
    free_cancel_hours: Literal[2, 24, 48] = 24
    confirmation_cutoff_minutes: int = 60
    partner_status: PartnerStatus
    sport_ids: list[str]
    min_price_per_hour: int | None = None


class VenueRead(APIModel):
    id: str
    club_id: str | None
    free_cancel_hours: Literal[2, 24, 48] = 24
    club_name: str
    city_id: str
    name: str
    address: str
    geo_lat: float
    geo_lng: float
    sport_ids: list[str]
    capacity_min: int
    capacity_max: int
    base_price_per_hour: int
    rating: float
    description: str
    cancellation_policy: str
    managed_schedule: bool = False
    venue_kind: Literal["club", "public"] = "club"
    surface: SurfaceType | None = None
    has_lighting: bool | None = None


class TimeSlotRead(APIModel):
    id: UUID | None = None
    venue_id: str
    starts_at: datetime
    ends_at: datetime
    duration_minutes: int
    price: int
    status: SlotStatus
    is_available: bool


class SlotLockIn(APIModel):
    starts_at: datetime
    duration_minutes: int = Field(ge=60, le=240)

    @field_validator("duration_minutes")
    @classmethod
    def validate_duration(cls, value: int) -> int:
        if value not in range(60, 241, 30):
            raise ValueError("duration must be 60 to 240 minutes in 30 minute increments")
        return value


class SlotLockRead(APIModel):
    id: UUID
    time_slot: TimeSlotRead
    expires_at: datetime


class BookingShareRead(APIModel):
    id: UUID
    user_id: UUID | None = None
    name: str | None = None
    initial: str | None = None
    code: str | None = None
    amount: int
    status: ShareStatus
    is_paid: bool
    claimed_at: datetime | None = None
    confirmed_at: datetime | None = None
    refunded_at: datetime | None = None
    refund_amount: int | None = None
    expense_report_until: datetime | None = None
    payer_name: str | None = None
    note: str | None = None
    created_at: datetime


class InviteTokenRead(APIModel):
    invite_token: str | None = None

    @model_serializer(mode="wrap")
    def serialize_invite_token(self, handler):
        data = handler(self)
        if self.invite_token is None:
            data.pop("invite_token", None)
        return data


class BookingRead(InviteTokenRead):
    id: UUID
    organizer_id: UUID
    venue: VenueRead
    time_slot: TimeSlotRead
    total_price: int
    players_count: int
    share_price: int
    payment_mode: PaymentMode
    status: BookingStatus
    expires_at: datetime | None = None
    deadline_at: datetime
    free_cancel_until: datetime | None = None
    club_status: ClubBookingStatus | None = None
    club_confirmed_at: datetime | None = None
    club_response_deadline_at: datetime | None = None
    game_id: UUID | None = None
    my_share_id: UUID | None = None
    shares: list[BookingShareRead]
    my_refunds: list[BookingShareRead] = []
    created_at: datetime


class BookingCreateIn(SlotLockIn):
    venue_id: str
    players: int = Field(ge=1, le=30)
    payment_mode: PaymentMode = PaymentMode.split


class BookingJoinShareIn(APIModel):
    invite_token: str | None = None


class GameParticipantRead(APIModel):
    id: UUID
    user_id: UUID
    name: str | None = None
    initial: str | None = None
    rating: float = 0
    status: ParticipantStatus
    joined_at: datetime


class GameRead(InviteTokenRead):
    id: UUID
    organizer_id: UUID
    payment: GamePayment
    booking_id: UUID
    deadline_at: datetime
    my_share: BookingShareRead | None = None
    level: str | None = None
    format: str | None = None
    description: str | None = None
    sport_id: str
    venue: VenueRead
    time_slot: TimeSlotRead
    capacity: int
    joined_count: int
    free_places: int
    type: GameType
    gender_filter: GenderFilter
    price_per_person: int
    status: GameStatus
    participants: list[GameParticipantRead]
    created_at: datetime


class GameCreateIn(SlotLockIn):
    sport_id: str
    venue_id: str
    capacity: int = Field(ge=2, le=30)
    type: GameType
    gender_filter: GenderFilter = GenderFilter.any
    payment: GamePayment = GamePayment.shares
    level: str | None = Field(default=None, max_length=160)
    format: str | None = Field(default=None, max_length=160)
    description: str | None = Field(default=None, max_length=5000)


class GameJoinIn(APIModel):
    invite_token: str | None = None


class ShareClaimIn(APIModel):
    payer_name: str | None = Field(default=None, max_length=160)


class ShareNoteIn(APIModel):
    note: str | None = Field(default=None, max_length=1000)


class NotificationRead(APIModel):
    id: UUID
    type: str
    title: str
    body: str
    created_at: datetime
    read_at: datetime | None = None
    game_id: UUID | None = None
    booking_id: UUID | None = None


class SupportRequestIn(APIModel):
    subject: str = Field(min_length=2, max_length=160)
    message: str = Field(min_length=5, max_length=4000)


class SupportRequestOut(APIModel):
    id: UUID
    status: str
    created_at: datetime


class ClubCreateIn(APIModel):
    name: str = Field(min_length=2, max_length=160)
    address: str = Field(min_length=3, max_length=240)
    city_id: str = "moscow"
    geo_lat: float = Field(ge=-90, le=90)
    geo_lng: float = Field(ge=-180, le=180)
    description: str = Field(default="", max_length=5000)
    cancellation_policy: str = Field(default="", max_length=3000)
    free_cancel_hours: Literal[2, 24, 48] = 24
    confirmation_cutoff_minutes: int = Field(default=60, ge=0, le=10080)

    @field_validator("name", "address")
    @classmethod
    def strip_required(cls, value: str) -> str:
        value = " ".join(value.split())
        if len(value) < 2:
            raise ValueError("value is too short")
        return value


class ClubUpdateIn(APIModel):
    name: str | None = Field(default=None, min_length=2, max_length=160)
    address: str | None = Field(default=None, min_length=3, max_length=240)
    geo_lat: float | None = Field(default=None, ge=-90, le=90)
    geo_lng: float | None = Field(default=None, ge=-180, le=180)
    description: str | None = Field(default=None, max_length=5000)
    cancellation_policy: str | None = Field(default=None, max_length=3000)
    free_cancel_hours: Literal[2, 24, 48] | None = None
    confirmation_cutoff_minutes: int | None = Field(default=None, ge=0, le=10080)

    @field_validator("name", "address")
    @classmethod
    def strip_required(cls, value: str | None) -> str | None:
        return ClubCreateIn.strip_required(value) if value is not None else None


class ClubBookingDecisionIn(APIModel):
    status: Literal[ClubBookingStatus.confirmed, ClubBookingStatus.rejected]


class ClubRefundExpenseIn(APIModel):
    expenses: int = Field(ge=0)


class ClubRefundExpenseRead(APIModel):
    booking_id: UUID
    share_id: UUID
    venue_name: str
    starts_at: datetime
    amount: int
    expense_report_until: datetime


class ClubVenueCreateIn(APIModel):
    name: str = Field(min_length=2, max_length=160)
    sport_ids: list[str] = Field(min_length=1, max_length=6)
    base_price_per_hour: int = Field(gt=0, le=1000000)
    capacity_min: int = Field(ge=1, le=30)
    capacity_max: int = Field(ge=1, le=30)
    description: str = Field(default="", max_length=5000)
    cancellation_policy: str = Field(default="", max_length=3000)

    @field_validator("name")
    @classmethod
    def strip_name(cls, value: str) -> str:
        return ClubCreateIn.strip_required(value)

    @model_validator(mode="after")
    def validate_capacity(self):
        if self.capacity_max < self.capacity_min:
            raise ValueError("maximum capacity must not be below minimum")
        return self


class ClubVenueUpdateIn(APIModel):
    name: str | None = Field(default=None, min_length=2, max_length=160)
    sport_ids: list[str] | None = Field(default=None, min_length=1, max_length=6)
    base_price_per_hour: int | None = Field(default=None, gt=0, le=1000000)
    capacity_min: int | None = Field(default=None, ge=1, le=30)
    capacity_max: int | None = Field(default=None, ge=1, le=30)
    description: str | None = Field(default=None, max_length=5000)
    cancellation_policy: str | None = Field(default=None, max_length=3000)

    @field_validator("name")
    @classmethod
    def strip_name(cls, value: str | None) -> str | None:
        return ClubCreateIn.strip_required(value) if value is not None else None


class VenueAvailabilityIn(APIModel):
    starts_at: datetime
    ends_at: datetime

    @model_validator(mode="after")
    def validate_window(self):
        if self.starts_at.tzinfo is None or self.ends_at.tzinfo is None:
            raise ValueError("timezone is required")
        if self.ends_at <= self.starts_at:
            raise ValueError("end must be after start")
        if self.ends_at - self.starts_at > timedelta(days=7):
            raise ValueError("publish at most seven days per interval")
        for value in [self.starts_at, self.ends_at]:
            if value.minute not in {0, 30} or value.second or value.microsecond:
                raise ValueError("use 30 minute boundaries")
        return self


class VenueAvailabilityRead(APIModel):
    id: UUID
    starts_at: datetime
    ends_at: datetime


class ClubLoginIn(APIModel):
    login: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=1, max_length=1024)

    @field_validator("login")
    @classmethod
    def normalize_login(cls, value: str) -> str:
        from app.core.security import normalize_club_login
        return normalize_club_login(value)


class RegisterIn(APIModel):
    model_config = ConfigDict(extra="forbid")

    login: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=8, max_length=1024)
    phone: str = Field(max_length=40)
    email: str = Field(max_length=254)
    name: str = Field(min_length=1, max_length=80)
    last_name: str = Field(min_length=1, max_length=80)
    middle_name: str | None = Field(default=None, max_length=80)
    consent_accepted: bool
    terms_accepted: bool = False


    @field_validator("login")
    @classmethod
    def validate_login(cls, value: str) -> str:
        value = normalize_club_login(value)
        if value in {"admin", "moderator", "club"}:
            raise ValueError("login is reserved")
        return value

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        return normalize_phone(value)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return normalize_email(value)

    @field_validator("name", "last_name", "middle_name", mode="before")
    @classmethod
    def normalize_name(cls, value):
        if isinstance(value, str):
            return " ".join(value.split()) or None
        return value


class ClubAccountUpdateIn(APIModel):
    club_name: str = Field(min_length=2, max_length=160)

    @field_validator("club_name")
    @classmethod
    def normalize_club_name(cls, value: str) -> str:
        value = " ".join(value.split())
        if len(value) < 2:
            raise ValueError("club name must contain at least two characters")
        return value


class VenueSubmissionIn(APIModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=2, max_length=160)
    address: str = Field(min_length=3, max_length=240)
    city_id: str = Field(default="moscow", min_length=1, max_length=64)
    geo_lat: float = Field(ge=-90, le=90, allow_inf_nan=False)
    geo_lng: float = Field(ge=-180, le=180, allow_inf_nan=False)
    sport_ids: list[str] = Field(min_length=1, max_length=6)
    surface: SurfaceType
    has_lighting: bool
    description: str = Field(default="", max_length=5000)
    is_public: Literal[True]

    @field_validator("sport_ids")
    @classmethod
    def unique_sports(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))


class VenueSubmissionRead(APIModel):
    id: UUID
    submitted_by_id: UUID
    name: str
    address: str
    city_id: str
    geo_lat: float
    geo_lng: float
    sport_ids: list[str]
    surface: SurfaceType
    has_lighting: bool
    description: str
    status: SubmissionStatus
    created_at: datetime
    reviewed_at: datetime | None
