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
from app.domain.enums import GamePayment, PaymentMode, ParticipantStatus, ShareStatus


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
        account_type=user.account_type,
        is_payment_admin=user.is_payment_admin,
        show_public_profile=user.show_public_profile,
        club_name=user.club_name,
        phone=user.phone,
        email=user.email,
        phone_verified=user.phone_verified_at is not None,
        email_verified=user.email_verified_at is not None,
        login=user.login,
        name=user.name,
        last_name=user.last_name,
        middle_name=user.middle_name,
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
    active_venues = [venue for venue in club.venues if venue.deleted_at is None]
    sport_ids = sorted({sport.id for venue in active_venues for sport in venue.sports})
    prices = [venue.base_price_per_hour for venue in active_venues]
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
        free_cancel_hours=club.free_cancel_hours,
        confirmation_cutoff_minutes=club.confirmation_cutoff_minutes,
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
        cancellation_policy=venue.cancellation_policy or club.cancellation_policy,
        managed_schedule=venue.managed_schedule,
        free_cancel_hours=club.free_cancel_hours,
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


def booking_share_read(share: BookingShare, booking: Booking, viewer: User | None = None) -> BookingShareRead:
    visible = viewer is not None and (viewer.is_payment_admin or viewer.id in {share.user_id, booking.organizer_id})
    name = public_name(share.user, viewer)
    return BookingShareRead(
        id=share.id,
        user_id=share.user_id,
        name=name,
        initial=name[0].upper() if name else None,
        code=share.code if visible else None,
        amount=share.amount,
        status=share.status,
        is_paid=share.status == ShareStatus.paid,
        claimed_at=share.claimed_at,
        confirmed_at=share.confirmed_at,
        refunded_at=share.refunded_at,
        refund_amount=share.refund_amount if visible else None,
        expense_report_until=share.expense_report_until if visible else None,
        payer_name=share.payer_name if visible else None,
        note=share.note if visible else None,
        created_at=share.created_at,
    )


def booking_read(booking: Booking, viewer: User | None = None) -> BookingRead:
    shares = sorted((share for share in booking.shares if not share.released_for_refund), key=lambda s: s.position)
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
        invite_token=booking.invite_token if viewer and viewer.id == booking.organizer_id else None,
        expires_at=booking.expires_at,
        deadline_at=booking.deadline_at,
        free_cancel_until=booking.free_cancel_until,
        club_status=booking.club_status,
        club_confirmed_at=booking.club_confirmed_at,
        club_response_deadline_at=booking.club_response_deadline_at,
        game_id=booking.game.id if booking.game else None,
        my_share_id=next((s.id for s in shares if viewer and s.user_id == viewer.id), None),
        shares=[booking_share_read(share, booking, viewer) for share in shares],
        my_refunds=[booking_share_read(share, booking, viewer) for share in booking.shares
                    if share.released_for_refund and viewer and share.user_id == viewer.id],
        created_at=booking.created_at,
    )


def public_name(user: User | None, viewer: User | None) -> str | None:
    if user is None or viewer is None or not (user.show_public_profile or viewer.id == user.id):
        return None
    return " ".join(part for part in [user.name, user.last_name] if part) or None


def participant_read(participant: GameParticipant, viewer: User | None) -> GameParticipantRead:
    name = public_name(participant.user, viewer)
    return GameParticipantRead(
        id=participant.id,
        user_id=participant.user_id,
        name=name,
        initial=name[0].upper() if name else None,
        status=participant.status,
        joined_at=participant.joined_at,
    )


def game_read(game: Game, viewer: User | None = None) -> GameRead:
    joined_or_waiting = [
        participant
        for participant in game.participants
        if participant.status == ParticipantStatus.joined
    ]
    open_share = min((share for share in game.booking.shares if share.status == ShareStatus.open),
                     key=lambda share: share.position, default=None)
    player_price = open_share.amount if open_share else game.price_per_person
    return GameRead(
        id=game.id,
        organizer_id=game.organizer_id,
        payment=GamePayment.shares if game.booking.payment_mode == PaymentMode.split else GamePayment.organizer,
        booking_id=game.booking_id,
        deadline_at=game.booking.deadline_at,
        my_share=next((booking_share_read(s, game.booking, viewer) for s in game.booking.shares
                       if not s.released_for_refund and viewer and s.user_id == viewer.id), None),
        level=game.level,
        format=game.format,
        description=game.description,
        sport_id=game.sport_id,
        venue=venue_read(game.booking.venue),
        time_slot=time_slot_read(game.booking.time_slot),
        capacity=game.capacity,
        joined_count=len(joined_or_waiting),
        free_places=max(game.capacity - len(joined_or_waiting), 0),
        type=game.type,
        gender_filter=game.gender_filter,
        price_per_person=player_price if game.booking.payment_mode == PaymentMode.split else 0,
        status=game.status,
        invite_token=game.invite_token if viewer and viewer.id == game.organizer_id else None,
        participants=[participant_read(participant, viewer) for participant in game.participants
                      if participant.status in {ParticipantStatus.joined, ParticipantStatus.pending}],
        created_at=game.created_at,
    )


def public_venue_read(submission) -> VenueRead:
    return VenueRead(
        id=f"public-{submission.id.hex}", club_id=None, club_name="", venue_kind="public",
        city_id=submission.city_id, name=submission.name, address=submission.address,
        geo_lat=float(submission.geo_lat), geo_lng=float(submission.geo_lng),
        sport_ids=submission.sport_ids, capacity_min=1, capacity_max=30,
        base_price_per_hour=0, rating=0, description=submission.description,
        cancellation_policy="", surface=submission.surface, has_lighting=submission.has_lighting,
    )
