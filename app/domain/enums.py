from enum import Enum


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
    confirmed = "confirmed"
    cancelled = "cancelled"
    expired = "expired"


class ShareStatus(str, Enum):
    joined = "joined"
    cancelled = "cancelled"


class PaymentMode(str, Enum):
    full = "full"
    split = "split"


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
    pending_approval = "pending_approval"
    joined = "joined"
    rejected = "rejected"
    cancelled = "cancelled"
