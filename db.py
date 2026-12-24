import os
from datetime import datetime

from dotenv import load_dotenv
from sqlalchemy import BigInteger, DateTime, String, func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")

STATUS_NEW = "new"
STATUS_CONFIRMED = "confirmed"
STATUS_CANCELLED = "cancelled"
VALID_STATUSES = {STATUS_NEW, STATUS_CONFIRMED, STATUS_CANCELLED}

engine = create_async_engine(DATABASE_URL, echo=False)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class Booking(Base):
    __tablename__ = "bookings"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    username: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    service: Mapped[str] = mapped_column(String(100), nullable=False)
    booking_time: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=STATUS_NEW, server_default=STATUS_NEW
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


async def save_booking(
    user_id: int, username: str, name: str, service: str, booking_time: str
) -> Booking:
    async with SessionLocal() as session:
        booking = Booking(
            user_id=user_id,
            username=username,
            name=name,
            service=service,
            booking_time=booking_time,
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
