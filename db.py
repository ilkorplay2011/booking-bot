import os
from datetime import datetime
from decimal import Decimal

from dotenv import load_dotenv
from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Numeric,
    String,
    false,
    func,
    select,
    text,
    true,
)
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")

STATUS_NEW = "new"
STATUS_CONFIRMED = "confirmed"
STATUS_CANCELLED = "cancelled"
VALID_STATUSES = {STATUS_NEW, STATUS_CONFIRMED, STATUS_CANCELLED}

DEFAULT_SERVICES: list[tuple[str, Decimal]] = [
    ("Консультация", Decimal("0")),
    ("Сайт под ключ", Decimal("0")),
    ("Telegram-бот", Decimal("0")),
]

engine = create_async_engine(DATABASE_URL, echo=False)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class Service(Base):
    __tablename__ = "services"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    price: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), nullable=False, default=Decimal("0"), server_default="0"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Booking(Base):
    __tablename__ = "bookings"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    username: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    service: Mapped[str] = mapped_column(String(100), nullable=False)
    booking_time: Mapped[str] = mapped_column(String(100), nullable=False)
    phone: Mapped[str | None] = mapped_column(String(30), nullable=True, default=None)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=STATUS_NEW, server_default=STATUS_NEW
    )
    reminder_sent: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        dialect = conn.dialect.name
        if dialect == "postgresql":
            await conn.execute(
                text(
                    "ALTER TABLE bookings "
                    "ADD COLUMN IF NOT EXISTS status VARCHAR(20) NOT NULL DEFAULT 'new'"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE bookings "
                    "ADD COLUMN IF NOT EXISTS reminder_sent BOOLEAN NOT NULL DEFAULT FALSE"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE bookings "
                    "ADD COLUMN IF NOT EXISTS phone VARCHAR(30)"
                )
            )
        elif dialect == "sqlite":
            result = await conn.execute(text("PRAGMA table_info(bookings)"))
            columns = {row[1] for row in result.fetchall()}
            if "status" not in columns:
                await conn.execute(
                    text(
                        "ALTER TABLE bookings "
                        "ADD COLUMN status VARCHAR(20) NOT NULL DEFAULT 'new'"
                    )
                )
            if "reminder_sent" not in columns:
                await conn.execute(
                    text(
                        "ALTER TABLE bookings "
                        "ADD COLUMN reminder_sent BOOLEAN NOT NULL DEFAULT 0"
                    )
                )
            if "phone" not in columns:
                await conn.execute(
                    text("ALTER TABLE bookings ADD COLUMN phone VARCHAR(30)")
                )

    async with SessionLocal() as session:
        existing_count = (
            await session.execute(select(func.count(Service.id)))
        ).scalar_one()
        if existing_count == 0:
            session.add_all(
                [
                    Service(name=name, price=price, is_active=True)
                    for name, price in DEFAULT_SERVICES
                ]
            )
            await session.commit()


async def save_booking(
    user_id: int,
    username: str,
    name: str,
    service: str,
    booking_time: str,
    phone: str | None = None,
) -> Booking:
    async with SessionLocal() as session:
        booking = Booking(
            user_id=user_id,
            username=username,
            name=name,
            service=service,
            booking_time=booking_time,
            phone=phone.strip() if phone and phone.strip() else None,
            status=STATUS_NEW,
        )
        session.add(booking)
        await session.commit()
        await session.refresh(booking)
        return booking


async def get_bookings(
    status: str = "all", page: int = 1, per_page: int = 5
) -> tuple[list[Booking], int]:
    page = max(1, page)
    per_page = max(1, per_page)

    stmt = select(Booking)
    count_stmt = select(func.count(Booking.id))

    if status != "all" and status in VALID_STATUSES:
        stmt = stmt.where(Booking.status == status)
        count_stmt = count_stmt.where(Booking.status == status)

    stmt = (
        stmt.order_by(Booking.created_at.desc(), Booking.id.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
    )

    async with SessionLocal() as session:
        total = (await session.execute(count_stmt)).scalar_one()
        result = await session.execute(stmt)
        bookings = list(result.scalars().all())
        return bookings, total


async def get_booking_by_id(booking_id: int) -> Booking | None:
    async with SessionLocal() as session:
        return await session.get(Booking, booking_id)


async def update_booking_status(
    booking_id: int, new_status: str
) -> Booking | None:
    if new_status not in VALID_STATUSES:
        raise ValueError(f"Unsupported booking status: {new_status}")

    async with SessionLocal() as session:
        booking = await session.get(Booking, booking_id)
        if booking is None:
            return None
        booking.status = new_status
        await session.commit()
        await session.refresh(booking)
        return booking


async def get_booking_stats() -> dict[str, int]:
    stmt = select(Booking.status, func.count(Booking.id)).group_by(Booking.status)
    async with SessionLocal() as session:
        rows = (await session.execute(stmt)).all()

    counts = {
        STATUS_NEW: 0,
        STATUS_CONFIRMED: 0,
        STATUS_CANCELLED: 0,
    }
    total = 0
    for status_value, count in rows:
        total += count
        if status_value in counts:
            counts[status_value] = count
    counts["all"] = total
    return counts


async def get_all_bookings() -> list[Booking]:
    stmt = select(Booking).order_by(Booking.created_at.desc(), Booking.id.desc())
    async with SessionLocal() as session:
        result = await session.execute(stmt)
        return list(result.scalars().all())


async def get_confirmed_bookings_for_reminder() -> list[Booking]:
    stmt = (
        select(Booking)
        .where(
            Booking.status == STATUS_CONFIRMED,
            Booking.reminder_sent.is_(False),
        )
        .order_by(Booking.id.asc())
    )
    async with SessionLocal() as session:
        result = await session.execute(stmt)
        return list(result.scalars().all())


async def mark_reminder_sent(booking_id: int) -> bool:
    async with SessionLocal() as session:
        booking = await session.get(Booking, booking_id)
        if booking is None:
            return False
        booking.reminder_sent = True
        await session.commit()
        return True


async def get_services(active_only: bool = True) -> list[Service]:
    stmt = select(Service).order_by(Service.id.asc())
    if active_only:
        stmt = stmt.where(Service.is_active.is_(True))
    async with SessionLocal() as session:
        result = await session.execute(stmt)
        return list(result.scalars().all())


async def get_service_by_id(service_id: int) -> Service | None:
    async with SessionLocal() as session:
        return await session.get(Service, service_id)


async def create_service(name: str, price: Decimal | int | float) -> Service:
    async with SessionLocal() as session:
        service = Service(
            name=name.strip(),
            price=Decimal(str(price)),
            is_active=True,
        )
        session.add(service)
        await session.commit()
        await session.refresh(service)
        return service


async def update_service(
    service_id: int,
    *,
    name: str | None = None,
    price: Decimal | int | float | None = None,
    is_active: bool | None = None,
) -> Service | None:
    async with SessionLocal() as session:
        service = await session.get(Service, service_id)
        if service is None:
            return None
        if name is not None:
            service.name = name.strip()
        if price is not None:
            service.price = Decimal(str(price))
        if is_active is not None:
            service.is_active = is_active
        await session.commit()
        await session.refresh(service)
        return service


async def toggle_service_active(service_id: int) -> Service | None:
    async with SessionLocal() as session:
        service = await session.get(Service, service_id)
        if service is None:
            return None
        service.is_active = not service.is_active
        await session.commit()
        await session.refresh(service)
        return service
