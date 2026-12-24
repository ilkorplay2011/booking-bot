import asyncio
import logging
import os
import re
from datetime import datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from dotenv import load_dotenv

from db import get_confirmed_bookings_for_reminder, mark_reminder_sent

load_dotenv()

logger = logging.getLogger(__name__)

_ISO_RE = re.compile(
    r"^(?P<year>\d{4})-(?P<month>\d{1,2})-(?P<day>\d{1,2})"
    r"(?:[Tt,\s]+|(?:\s+в\s+))"
    r"(?P<hour>\d{1,2}):(?P<minute>\d{2})$"
)
_DMY_RE = re.compile(
    r"^(?P<day>\d{1,2})[./](?P<month>\d{1,2})[./](?P<year>\d{4})"
    r"(?:[,\s]+|(?:\s+в\s+))"
    r"(?P<hour>\d{1,2}):(?P<minute>\d{2})$"
)
_DM_RE = re.compile(
    r"^(?P<day>\d{1,2})[./](?P<month>\d{1,2})"
    r"(?:[,\s]+|(?:\s+в\s+))"
    r"(?P<hour>\d{1,2}):(?P<minute>\d{2})$"
)
_UTC_OFFSET_RE = re.compile(
    r"^(?:UTC|GMT)?(?P<sign>[+-])(?P<hours>\d{1,2})(?::?(?P<minutes>\d{2}))?$",
    re.IGNORECASE,
)


def get_timezone(default: str = "UTC") -> tzinfo:
    tz_name = (os.getenv("TIMEZONE") or default).strip()
    if not tz_name or tz_name.upper() == "UTC":
        return timezone.utc

    offset_match = _UTC_OFFSET_RE.match(tz_name)
    if offset_match:
        sign = 1 if offset_match.group("sign") == "+" else -1
        hours = int(offset_match.group("hours"))
        minutes = int(offset_match.group("minutes") or 0)
        if hours <= 23 and minutes <= 59:
            return timezone(timedelta(hours=sign * hours, minutes=sign * minutes))

    try:
        return ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        logger.warning(
            "Invalid or unavailable TIMEZONE=%r (%s), falling back to UTC",
            tz_name,
            exc,
        )
        return timezone.utc


def get_reminder_hours_before(default: float = 24.0) -> float:
    raw = os.getenv("REMINDER_HOURS_BEFORE")
    if not raw:
        return default
    try:
        value = float(raw.strip().replace(",", "."))
        if value > 0:
            return value
    except ValueError:
        pass
    logger.warning(
        "Invalid REMINDER_HOURS_BEFORE=%r, falling back to %s", raw, default
    )
    return default


def parse_booking_datetime(
    raw: str, tz: tzinfo | None = None, now: datetime | None = None
) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None

    tz = tz or get_timezone()
    text_value = re.sub(r"\s+", " ", raw.strip())

    match = _ISO_RE.match(text_value) or _DMY_RE.match(text_value)
    if match:
        try:
            return datetime(
                year=int(match.group("year")),
                month=int(match.group("month")),
                day=int(match.group("day")),
                hour=int(match.group("hour")),
                minute=int(match.group("minute")),
                tzinfo=tz,
            )
        except ValueError:
            return None

    match = _DM_RE.match(text_value)
    if match:
        ref_now = now.astimezone(tz) if now else datetime.now(tz)
        day = int(match.group("day"))
        month = int(match.group("month"))
        hour = int(match.group("hour"))
        minute = int(match.group("minute"))
        try:
            candidate = datetime(
                year=ref_now.year,
                month=month,
                day=day,
                hour=hour,
                minute=minute,
                tzinfo=tz,
            )
        except ValueError:
            return None

        # Handle year rollover (e.g. booking for early January created in late December)
        if candidate < ref_now - timedelta(days=180):
            try:
                candidate = candidate.replace(year=ref_now.year + 1)
            except ValueError:
                return None
        return candidate

    return None


def is_within_reminder_window(
    booking_dt: datetime, now: datetime, hours_before: float
) -> bool:
    delta = booking_dt - now
    return timedelta(0) <= delta <= timedelta(hours=hours_before)


async def process_reminders(
    bot: Bot,
    hours_before: float | None = None,
    tz: tzinfo | None = None,
    now: datetime | None = None,
) -> int:
    tz = tz or get_timezone()
    hours = hours_before if hours_before is not None else get_reminder_hours_before()
    current_time = now.astimezone(tz) if now else datetime.now(tz)

    bookings = await get_confirmed_bookings_for_reminder()
    sent_count = 0

    for booking in bookings:
        booking_dt = parse_booking_datetime(
            booking.booking_time, tz=tz, now=current_time
        )
        if booking_dt is None:
            continue

        if not is_within_reminder_window(booking_dt, current_time, hours):
            continue

        reminder_text = (
            "Напоминаем о вашей предстоящей записи!\n\n"
            f"• Услуга: {booking.service}\n"
            f"• Дата и время: {booking.booking_time}\n\n"
            "Ждём вас!"
        )

        try:
            await bot.send_message(chat_id=booking.user_id, text=reminder_text)
        except TelegramForbiddenError as exc:
            logger.warning(
                "User %s blocked the bot; marking reminder sent for booking #%s: %s",
                booking.user_id,
                booking.id,
                exc,
            )
            await mark_reminder_sent(booking.id)
        except TelegramBadRequest as exc:
            err = str(exc).lower()
            if "chat not found" in err or "user is deactivated" in err:
                logger.warning(
                    "User %s unreachable; marking reminder sent for booking #%s: %s",
                    booking.user_id,
                    booking.id,
                    exc,
                )
                await mark_reminder_sent(booking.id)
            else:
                logger.warning(
                    "BadRequest sending reminder for booking #%s: %s",
                    booking.id,
                    exc,
                )
        except Exception as exc:
            logger.warning(
                "Failed to send reminder for booking #%s to user %s: %s",
                booking.id,
                booking.user_id,
                exc,
            )
        else:
            await mark_reminder_sent(booking.id)
            sent_count += 1

    return sent_count


async def reminder_loop(
    bot: Bot, interval_seconds: int = 60, hours_before: float | None = None
) -> None:
    resolved_hours = (
        hours_before if hours_before is not None else get_reminder_hours_before()
    )
    logger.info(
        "Reminder loop started (interval=%ss, hours_before=%s, timezone=%s)",
        interval_seconds,
        resolved_hours,
        os.getenv("TIMEZONE", "UTC"),
    )
    while True:
        try:
            await process_reminders(bot, hours_before=resolved_hours)
        except asyncio.CancelledError:
            logger.info("Reminder loop stopped")
            raise
        except Exception as exc:
            logger.exception("Unexpected error in reminder loop: %s", exc)
        await asyncio.sleep(interval_seconds)
