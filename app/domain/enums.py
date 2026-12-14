from enum import Enum


class AccountType(str, Enum):
    player = "player"
    club = "club"
    moderator = "moderator"


class Gender(str, Enum):
    male = "male"
    female = "female"
    other = "other"


class PartnerStatus(str, Enum):
    draft = "draft"
    active = "active"
    suspended = "suspended"


class SlotStatus(str, Enum):
    free = "free"
    booked = "booked"
    blocked = "blocked"


class BookingStatus(str, Enum):
    collecting_shares = "collecting_shares"
    awaiting_confirmation = "awaiting_confirmation"
    confirmed = "confirmed"
    cancelled = "cancelled"
    expired = "expired"


class ClubBookingStatus(str, Enum):
    pending = "pending"
    confirmed = "confirmed"
    rejected = "rejected"


class ShareStatus(str, Enum):
    open = "open"
    unpaid = "unpaid"
    pending_confirmation = "pending_confirmation"
    paid = "paid"
    not_found = "not_found"
    refund_due = "refund_due"
    refunded = "refunded"


class PaymentMode(str, Enum):
    full = "full"
    split = "split"


class GamePayment(str, Enum):
    shares = "shares"
    organizer = "organizer"
    free = "free"


class GameType(str, Enum):
    open = "open"
    approval = "approval"
    closed = "closed"


class GenderFilter(str, Enum):
    any = "any"
    men = "men"
    women = "women"


class GameStatus(str, Enum):
    collecting = "collecting"
    confirmed = "confirmed"
    cancelled = "cancelled"
    finished = "finished"


class ParticipantStatus(str, Enum):
    pending = "pending"
    joined = "joined"
    rejected = "rejected"
    cancelled = "cancelled"


class SubmissionStatus(str, Enum):
    pending = "pending"
    approved = "approved"
    rejected = "rejected"


class SurfaceType(str, Enum):
    asphalt = "asphalt"
    rubber = "rubber"
    artificial_grass = "artificial_grass"
    grass = "grass"
    sand = "sand"
    other = "other"
