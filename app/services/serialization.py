from app.models import (
    Booking,
    BookingShare,
    Club,
    Game,
    GameParticipant,
    Sport,
    TimeSlot,
    User,
    Venue,
)
from app.schemas import (
    BookingRead,
    BookingShareRead,
    ClubRead,
    GameParticipantRead,
    GameRead,
    SportRead,
    TimeSlotRead,
    UserRead,
    VenueRead,
)


def sport_read(sport: Sport) -> SportRead:
    return SportRead(
        id=sport.id,
        name=sport.name,
        icon=sport.icon,
        color=sport.color,
        sort_order=sport.sort_order,
    )


def user_read(user: User) -> UserRead:
    return UserRead(
        id=user.id,
        phone=user.phone,
        email=user.email,
        name=user.name,
        last_name=user.last_name,
        avatar_url=user.avatar_url,
        birth_date=user.birth_date,
        gender=user.gender,
        city_id=user.city_id,
        geo_lat=float(user.geo_lat) if user.geo_lat is not None else None,
        geo_lng=float(user.geo_lng) if user.geo_lng is not None else None,
        preferred_sports=[sport_read(sport) for sport in sorted(user.preferred_sports, key=lambda item: item.sort_order)],
        created_at=user.created_at,
    )


def club_read(club: Club) -> ClubRead:
    sport_ids = sorted({sport.id for venue in club.venues for sport in venue.sports})
    prices = [venue.base_price_per_hour for venue in club.venues]
    return ClubRead(
        id=club.id,
        city_id=club.city_id,
        name=club.name,
        address=club.address,
        geo_lat=float(club.geo_lat),
        geo_lng=float(club.geo_lng),
        photos=club.photos or [],
        description=club.description,
        working_hours=club.working_hours or {},
        cancellation_policy=club.cancellation_policy,
        partner_status=club.partner_status,
        sport_ids=sport_ids,
        min_price_per_hour=min(prices) if prices else None,
    )


def venue_read(venue: Venue) -> VenueRead:
    club = venue.club
    return VenueRead(
        id=venue.id,
        club_id=venue.club_id,
        club_name=club.name,
        city_id=club.city_id,
        name=venue.name,
        address=club.address,
        geo_lat=float(club.geo_lat),
        geo_lng=float(club.geo_lng),
        sport_ids=[sport.id for sport in sorted(venue.sports, key=lambda item: item.sort_order)],
        capacity_min=venue.capacity_min,
        capacity_max=venue.capacity_max,
        base_price_per_hour=venue.base_price_per_hour,
        rating=float(venue.rating),
        description=venue.description or club.description,
        cancellation_policy=club.cancellation_policy,
    )


def time_slot_read(slot: TimeSlot, *, is_available: bool | None = None) -> TimeSlotRead:
    duration = int((slot.ends_at - slot.starts_at).total_seconds() // 60)
    available = slot.status.value == "free" if is_available is None else is_available
    return TimeSlotRead(
        id=slot.id,
        venue_id=slot.venue_id,
        starts_at=slot.starts_at,
        ends_at=slot.ends_at,
        duration_minutes=duration,
        price=slot.price,
        status=slot.status,
        is_available=available,
    )


def virtual_time_slot_read(
    *,
    venue_id: str,
    starts_at,
    ends_at,
    price: int,
    status,
    is_available: bool,
) -> TimeSlotRead:
    return TimeSlotRead(
        id=None,
        venue_id=venue_id,
        starts_at=starts_at,
        ends_at=ends_at,
        duration_minutes=int((ends_at - starts_at).total_seconds() // 60),
        price=price,
        status=status,
        is_available=is_available,
    )


def booking_share_read(share: BookingShare) -> BookingShareRead:
    return BookingShareRead(
        id=share.id,
        user_id=share.user_id,
        amount=share.amount,
        status=share.status,
        created_at=share.created_at,
    )


def booking_read(booking: Booking) -> BookingRead:
    return BookingRead(
        id=booking.id,
        organizer_id=booking.organizer_id,
        venue=venue_read(booking.venue),
        time_slot=time_slot_read(booking.time_slot),
        total_price=booking.total_price,
        players_count=booking.players_count,
        share_price=booking.share_price,
        payment_mode=booking.payment_mode,
        status=booking.status,
        invite_token=booking.invite_token,
        expires_at=booking.expires_at,
        shares=[booking_share_read(share) for share in booking.shares],
        created_at=booking.created_at,
    )


def participant_read(participant: GameParticipant) -> GameParticipantRead:
    user = participant.user
    name = " ".join(part for part in [user.name, user.last_name] if part) or None
    initial = (user.name or (user.phone or "")[-2:] or "?")[0].upper()
    return GameParticipantRead(
        id=participant.id,
        user_id=participant.user_id,
        name=name,
        initial=initial,
        status=participant.status,
        joined_at=participant.joined_at,
    )


def game_read(game: Game) -> GameRead:
    joined_or_waiting = [
        participant
        for participant in game.participants
        if participant.status.value not in {"rejected", "cancelled"}
    ]
    return GameRead(
        id=game.id,
        organizer_id=game.organizer_id,
        sport_id=game.sport_id,
        venue=venue_read(game.booking.venue),
        time_slot=time_slot_read(game.booking.time_slot),
        capacity=game.capacity,
        joined_count=len(joined_or_waiting),
        free_places=max(game.capacity - len(joined_or_waiting), 0),
        type=game.type,
        gender_filter=game.gender_filter,
        price_per_person=game.price_per_person,
        status=game.status,
        invite_token=game.invite_token,
        participants=[participant_read(participant) for participant in game.participants],
        created_at=game.created_at,
    )
