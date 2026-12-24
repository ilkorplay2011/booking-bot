import logging
import math
import os

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import BaseFilter, Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    TelegramObject,
)
from dotenv import load_dotenv

from db import (
    Booking,
    STATUS_CANCELLED,
    STATUS_CONFIRMED,
    STATUS_NEW,
    VALID_STATUSES,
    get_booking_by_id,
    get_booking_stats,
    get_bookings,
    update_booking_status,
)

load_dotenv()

logger = logging.getLogger(__name__)

PER_PAGE = 5

STATUS_LABELS = {
    STATUS_NEW: "Новая",
    STATUS_CONFIRMED: "Подтверждена",
    STATUS_CANCELLED: "Отменена",
}

STATUS_ICONS = {
    STATUS_NEW: "🆕",
    STATUS_CONFIRMED: "✅",
    STATUS_CANCELLED: "❌",
}

FILTER_LABELS = {
    "all": "Все",
    STATUS_NEW: "Новые",
    STATUS_CONFIRMED: "Подтверждённые",
    STATUS_CANCELLED: "Отменённые",
}

VALID_FILTERS = set(FILTER_LABELS.keys())


def _get_admin_id() -> int | None:
    raw = os.getenv("ADMIN_ID")
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


class IsAdminFilter(BaseFilter):
    async def __call__(self, event: TelegramObject) -> bool:
        admin_id = _get_admin_id()
        user = getattr(event, "from_user", None)
        return admin_id is not None and user is not None and user.id == admin_id


admin_router = Router(name="admin")
is_admin = IsAdminFilter()


def admin_home_kb(stats: dict[str, int]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"Все ({stats['all']})",
                    callback_data="adm:list:all:1",
                ),
                InlineKeyboardButton(
                    text=f"Новые ({stats[STATUS_NEW]})",
                    callback_data=f"adm:list:{STATUS_NEW}:1",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"Подтверждённые ({stats[STATUS_CONFIRMED]})",
                    callback_data=f"adm:list:{STATUS_CONFIRMED}:1",
                ),
                InlineKeyboardButton(
                    text=f"Отменённые ({stats[STATUS_CANCELLED]})",
                    callback_data=f"adm:list:{STATUS_CANCELLED}:1",
                ),
            ],
        ]
    )


def admin_list_kb(
    bookings: list[Booking], status_filter: str, page: int, total_pages: int
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []

    for booking in bookings:
        icon = STATUS_ICONS.get(booking.status, "•")
        label = f"#{booking.id} {icon} {booking.name} — {booking.service}"
        if len(label) > 60:
            label = label[:57] + "..."
        rows.append(
            [
                InlineKeyboardButton(
                    text=label,
                    callback_data=f"adm:view:{booking.id}:{status_filter}:{page}",
                )
            ]
        )

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(
                    text="⬅️ Назад",
                    callback_data=f"adm:list:{status_filter}:{page - 1}",
                )
            )
        nav_row.append(
            InlineKeyboardButton(
                text=f"{page}/{total_pages}",
                callback_data="adm:noop",
            )
        )
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(
                    text="Вперёд ➡️",
                    callback_data=f"adm:list:{status_filter}:{page + 1}",
                )
            )
        rows.append(nav_row)

    rows.append(
        [InlineKeyboardButton(text="« К сводке", callback_data="adm:home")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_card_kb(
    booking_id: int, status_filter: str, page: int
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Подтвердить",
                    callback_data=(
                        f"adm:set:{booking_id}:{STATUS_CONFIRMED}:{status_filter}:{page}"
                    ),
                ),
                InlineKeyboardButton(
                    text="❌ Отменить",
                    callback_data=(
                        f"adm:set:{booking_id}:{STATUS_CANCELLED}:{status_filter}:{page}"
                    ),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="« Назад к списку",
                    callback_data=f"adm:list:{status_filter}:{page}",
                )
            ],
        ]
    )


def format_summary_text(stats: dict[str, int]) -> str:
    return (
        "Админ-панель заявок\n\n"
        f"• Всего: {stats['all']}\n"
        f"• Новых: {stats[STATUS_NEW]}\n"
        f"• Подтверждённых: {stats[STATUS_CONFIRMED]}\n"
        f"• Отменённых: {stats[STATUS_CANCELLED]}\n\n"
        "Выберите фильтр:"
    )


def format_list_text(
    status_filter: str, page: int, total_pages: int, total: int
) -> str:
    title = FILTER_LABELS.get(status_filter, "Все")
    if total == 0:
        return f"Заявки: {title}\n\nЗаявок с таким статусом пока нет."
    return (
        f"Заявки: {title}\n"
        f"Страница {page} из {total_pages} (всего: {total})\n\n"
        "Нажмите на заявку, чтобы открыть карточку:"
    )


def format_booking_card(booking: Booking) -> str:
    status_icon = STATUS_ICONS.get(booking.status, "•")
    status_text = STATUS_LABELS.get(booking.status, booking.status)
    created_str = (
        booking.created_at.strftime("%Y-%m-%d %H:%M")
        if booking.created_at
        else "—"
    )

    lines = [
        f"Заявка #{booking.id}",
        "",
        f"• Статус: {status_icon} {status_text}",
        f"• Услуга: {booking.service}",
        f"• Дата и время: {booking.booking_time}",
        f"• Имя: {booking.name}",
        f"• Telegram: {booking.username} (ID: {booking.user_id})",
    ]

    phone = getattr(booking, "phone", None)
    if phone:
        lines.append(f"• Телефон: {phone}")

    lines.append(f"• Создана: {created_str}")
    return "\n".join(lines)


async def _safe_edit_text(
    message: Message, text: str, reply_markup: InlineKeyboardMarkup
) -> None:
    try:
        await message.edit_text(text, reply_markup=reply_markup)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise


async def _notify_user_status(bot: Bot, booking: Booking, new_status: str) -> None:
    if not booking.user_id:
        return

    if new_status == STATUS_CONFIRMED:
        text = (
            f"Ваша заявка #{booking.id} ({booking.service}, {booking.booking_time}) "
            "подтверждена!"
        )
    elif new_status == STATUS_CANCELLED:
        text = (
            f"Ваша заявка #{booking.id} ({booking.service}, {booking.booking_time}) "
            "отменена."
        )
    else:
        return

    try:
        await bot.send_message(chat_id=booking.user_id, text=text)
    except Exception as exc:
        logger.warning(
            "Failed to notify user %s about booking #%s: %s",
            booking.user_id,
            booking.id,
            exc,
        )


@admin_router.message(Command("admin"), is_admin)
async def cmd_admin(message: Message) -> None:
    stats = await get_booking_stats()
    await message.answer(
        format_summary_text(stats),
        reply_markup=admin_home_kb(stats),
    )


@admin_router.callback_query(F.data == "adm:home", is_admin)
async def cb_admin_home(callback: CallbackQuery) -> None:
    stats = await get_booking_stats()
    if callback.message:
        await _safe_edit_text(
            callback.message,
            format_summary_text(stats),
            admin_home_kb(stats),
        )
    await callback.answer()


@admin_router.callback_query(F.data == "adm:noop", is_admin)
async def cb_admin_noop(callback: CallbackQuery) -> None:
    await callback.answer()


@admin_router.callback_query(F.data.startswith("adm:list:"), is_admin)
async def cb_admin_list(callback: CallbackQuery) -> None:
    parts = callback.data.split(":")
    if len(parts) != 4:
        await callback.answer("Некорректный запрос.", show_alert=True)
        return

    _, _, status_filter, raw_page = parts
    if status_filter not in VALID_FILTERS:
        status_filter = "all"

    try:
        page = max(1, int(raw_page))
    except ValueError:
        page = 1

    bookings, total = await get_bookings(
        status=status_filter, page=page, per_page=PER_PAGE
    )
    total_pages = max(1, math.ceil(total / PER_PAGE))
    if page > total_pages:
        page = total_pages
        bookings, total = await get_bookings(
            status=status_filter, page=page, per_page=PER_PAGE
        )

    if callback.message:
        await _safe_edit_text(
            callback.message,
            format_list_text(status_filter, page, total_pages, total),
            admin_list_kb(bookings, status_filter, page, total_pages),
        )
    await callback.answer()


@admin_router.callback_query(F.data.startswith("adm:view:"), is_admin)
async def cb_admin_view(callback: CallbackQuery) -> None:
    parts = callback.data.split(":")
    if len(parts) != 5:
        await callback.answer("Некорректный запрос.", show_alert=True)
        return

    _, _, raw_id, status_filter, raw_page = parts
    try:
        booking_id = int(raw_id)
        page = max(1, int(raw_page))
    except ValueError:
        await callback.answer("Некорректный ID заявки.", show_alert=True)
        return

    if status_filter not in VALID_FILTERS:
        status_filter = "all"

    booking = await get_booking_by_id(booking_id)
    if booking is None:
        await callback.answer("Заявка не найдена.", show_alert=True)
        return

    if callback.message:
        await _safe_edit_text(
            callback.message,
            format_booking_card(booking),
            admin_card_kb(booking.id, status_filter, page),
        )
    await callback.answer()


@admin_router.callback_query(F.data.startswith("adm:set:"), is_admin)
async def cb_admin_set_status(callback: CallbackQuery, bot: Bot) -> None:
    parts = callback.data.split(":")
    if len(parts) != 6:
        await callback.answer("Некорректный запрос.", show_alert=True)
        return

    _, _, raw_id, new_status, status_filter, raw_page = parts
    if new_status not in VALID_STATUSES:
        await callback.answer("Недопустимый статус.", show_alert=True)
        return

    try:
        booking_id = int(raw_id)
        page = max(1, int(raw_page))
    except ValueError:
        await callback.answer("Некорректный ID заявки.", show_alert=True)
        return

    if status_filter not in VALID_FILTERS:
        status_filter = "all"

    existing = await get_booking_by_id(booking_id)
    if existing is None:
        await callback.answer("Заявка не найдена.", show_alert=True)
        return

    if existing.status == new_status:
        await callback.answer("Этот статус уже установлен.")
        return

    updated = await update_booking_status(booking_id, new_status)
    if updated is None:
        await callback.answer("Заявка не найдена.", show_alert=True)
        return

    await _notify_user_status(bot, updated, new_status)

    if callback.message:
        await _safe_edit_text(
            callback.message,
            format_booking_card(updated),
            admin_card_kb(updated.id, status_filter, page),
        )

    status_label = STATUS_LABELS.get(new_status, new_status)
    await callback.answer(f"Статус обновлён: {status_label}")


@admin_router.message(Command("admin"))
async def cmd_admin_denied(message: Message) -> None:
    await message.answer("Доступ запрещён.")


@admin_router.callback_query(F.data.startswith("adm:"))
async def cb_admin_denied(callback: CallbackQuery) -> None:
    await callback.answer("Доступ запрещён.", show_alert=True)
