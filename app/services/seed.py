from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.domain.enums import PartnerStatus, SlotStatus
from app.models import City, Club, Sport, TimeSlot, Venue


SPORTS = [
    ("football", "футбол", "⚽", "#00C853", 10),
    ("hockey", "хоккей", "🏒", "#40C4FF", 20),
    ("basketball", "баскетбол", "🏀", "#FF9100", 30),
    ("volleyball", "волейбол", "🏐", "#FFD740", 40),
    ("tennis", "теннис", "🎾", "#64DD17", 50),
    ("padel", "падел", "🎾", "#2979FF", 60),
]


CLUBS = [
    {
        "id": "luzhniki",
        "name": "футбольный центр лужники",
        "address": "ул. Лужники, 24",
        "geo_lat": 55.715765,
        "geo_lng": 37.553895,
        "description": "крытые поля, душевые и прокат инвентаря",
        "sports": ["football", "basketball"],
        "price": 1600,
        "capacity_min": 2,
        "capacity_max": 10,
        "rating": 4.8,
    },
    {
        "id": "taganka",
        "name": "академия спорта",
        "address": "ул. Таганская, 12",
        "geo_lat": 55.739377,
        "geo_lng": 37.653527,
        "description": "корты с вечерними слотами и кафе",
        "sports": ["tennis", "padel", "volleyball"],
        "price": 1400,
        "capacity_min": 2,
        "capacity_max": 6,
        "rating": 4.7,
    },
    {
        "id": "north",
        "name": "арена север",
        "address": "Дмитровское ш., 71",
        "geo_lat": 55.858931,
        "geo_lng": 37.546251,
        "description": "ледовая площадка и мини-футбол",
        "sports": ["hockey", "football"],
        "price": 2200,
        "capacity_min": 2,
        "capacity_max": 12,
        "rating": 4.6,
    },
    {
        "id": "river",
        "name": "центр у реки",
        "address": "Пресненская наб., 10",
        "geo_lat": 55.748738,
        "geo_lng": 37.539763,
        "description": "панорамные корты и быстрый вход",
        "sports": ["padel", "tennis"],
        "price": 1800,
        "capacity_min": 2,
        "capacity_max": 4,
        "rating": 4.9,
    },
]


async def seed_database(session: AsyncSession) -> None:
    existing_city = await session.get(City, "moscow")
    if existing_city is None:
        session.add(
            City(
                id="moscow",
                name="Москва",
                timezone="Europe/Moscow",
                center_lat=55.755864,
                center_lng=37.617698,
            )
        )

    for sport_id, name, icon, color, sort_order in SPORTS:
        sport = await session.get(Sport, sport_id)
        if sport is None:
            session.add(
                Sport(
                    id=sport_id,
                    name=name,
                    icon=icon,
                    color=color,
                    sort_order=sort_order,
                )
            )
    await session.flush()

    if not settings.demo_catalog_enabled:
        await session.commit()
        return

    for item in CLUBS:
        club = await session.get(Club, item["id"])
        if club is None:
            club = Club(
                id=item["id"],
                city_id="moscow",
                name=item["name"],
                address=item["address"],
                geo_lat=item["geo_lat"],
                geo_lng=item["geo_lng"],
                photos=[],
                description=item["description"],
                working_hours={"daily": "08:00-23:00"},
                cancellation_policy="Бесплатная отмена за 24 часа до начала слота.",
                partner_status=PartnerStatus.active,
            )
            session.add(club)
        venue = await session.get(Venue, item["id"])
        if venue is None:
            venue = Venue(
                id=item["id"],
                club_id=item["id"],
                name=item["name"],
                capacity_min=item["capacity_min"],
                capacity_max=item["capacity_max"],
                base_price_per_hour=item["price"],
                rating=item["rating"],
                description=item["description"],
            )
            session.add(venue)
        sports = list(await session.scalars(select(Sport).where(Sport.id.in_(item["sports"]))))
        venue.sports = sports

    await session.flush()
    await seed_demo_slot_blocks(session)
    await session.commit()


async def seed_demo_slot_blocks(session: AsyncSession) -> None:
    blocked_hours = {10, 13, 18, 22}
    now = datetime.now(timezone.utc)
    base_day = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
    venue_ids = [item["id"] for item in CLUBS]
    for venue_id in venue_ids:
        for offset in range(14):
            day = base_day + timedelta(days=offset)
            for hour in blocked_hours:
                starts_at = day + timedelta(hours=hour)
                ends_at = starts_at + timedelta(hours=1)
                existing = await session.scalar(
                    select(TimeSlot).where(
                        TimeSlot.venue_id == venue_id,
                        TimeSlot.starts_at == starts_at,
                        TimeSlot.ends_at == ends_at,
                    )
                )
                if existing is None:
                    session.add(
                        TimeSlot(
                            venue_id=venue_id,
                            starts_at=starts_at,
                            ends_at=ends_at,
                            price=1000,
                            status=SlotStatus.blocked,
                        )
                    )
