from datetime import date, datetime
from uuid import UUID

from app.services.sms_ru import CallStatus
from app.core.security import normalize_email

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domain.enums import (
    BookingStatus,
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


class APIModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class TokenPair(APIModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_at: datetime


class PhoneCallStartIn(APIModel):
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
    phone: str | None = None
    email: str | None = None
    name: str | None = None
    last_name: str | None = None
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
    avatar_url: str | None = Field(default=None, max_length=500)
    birth_date: date | None = None
    gender: Gender | None = None
    city_id: str | None = None
    geo_lat: float | None = None
    geo_lng: float | None = None
    preferred_sport_ids: list[str] | None = None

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
    partner_status: PartnerStatus
    sport_ids: list[str]
    min_price_per_hour: int | None = None


class VenueRead(APIModel):
    id: str
    club_id: str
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
    duration_minutes: int = Field(ge=60, le=120)

    @field_validator("duration_minutes")
    @classmethod
    def validate_duration(cls, value: int) -> int:
        if value not in {60, 90, 120}:
            raise ValueError("duration must be 60, 90 or 120 minutes")
        return value


class SlotLockRead(APIModel):
    id: UUID
    time_slot: TimeSlotRead
    expires_at: datetime


class BookingShareRead(APIModel):
    id: UUID
    user_id: UUID
    amount: int
    status: ShareStatus
    created_at: datetime


class BookingRead(APIModel):
    id: UUID
    organizer_id: UUID
    venue: VenueRead
    time_slot: TimeSlotRead
    total_price: int
    players_count: int
    share_price: int
    payment_mode: PaymentMode
    status: BookingStatus
    invite_token: str
    expires_at: datetime | None = None
    shares: list[BookingShareRead]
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
    initial: str
    status: ParticipantStatus
    joined_at: datetime


class GameRead(APIModel):
    id: UUID
    organizer_id: UUID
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
    invite_token: str
    participants: list[GameParticipantRead]
    created_at: datetime


class GameCreateIn(SlotLockIn):
    sport_id: str
    venue_id: str
    capacity: int = Field(ge=2, le=30)
    type: GameType
    gender_filter: GenderFilter = GenderFilter.any


class GameJoinIn(APIModel):
    invite_token: str | None = None


class SupportRequestIn(APIModel):
    subject: str = Field(min_length=2, max_length=160)
    message: str = Field(min_length=5, max_length=4000)


class SupportRequestOut(APIModel):
    id: UUID
    status: str
    created_at: datetime
