import csv
import io
import logging
import math
import os
from datetime import datetime
from decimal import Decimal, InvalidOperation

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import BaseFilter, Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BufferedInputFile,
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
    Service,
    VALID_STATUSES,
    create_service,
    get_all_bookings,
    get_booking_by_id,
    get_booking_stats,
    get_bookings,
    get_service_by_id,
    get_services,
    toggle_service_active,
    update_booking_status,
    update_service,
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


class AdminServiceForm(StatesGroup):
    add_name = State()
    add_price = State()
    edit_name = State()
    edit_price = State()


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


def format_price(price: Decimal | int | float) -> str:
    value = Decimal(str(price))
    if value == value.to_integral_value():
        return f"{int(value)} ₽"
    return f"{value.quantize(Decimal('0.01'))} ₽"


def parse_price(raw: str) -> Decimal | None:
    cleaned = raw.strip().replace(" ", "").replace(",", ".")
    if not cleaned:
        return None
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None
    if not value.is_finite() or value < 0:
        return None
    if value > Decimal("99999999.99"):
        return None
    return value.quantize(Decimal("0.01"))


def build_bookings_csv(bookings: list[Booking]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "ID",
            "Услуга",
            "Дата/время",
            "Имя",
            "Username",
            "Телефон",
            "Статус",
            "Дата создания",
        ]
    )
    for booking in bookings:
        created_str = (
            booking.created_at.strftime("%Y-%m-%d %H:%M")
            if booking.created_at
            else ""
        )
        phone = getattr(booking, "phone", None) or ""
        status_label = STATUS_LABELS.get(booking.status, booking.status)
        writer.writerow(
            [
                booking.id,
                booking.service,
                booking.booking_time,
                booking.name,
                booking.username,
                phone,
                status_label,
                created_str,
            ]
        )
    return buffer.getvalue().encode("utf-8-sig")


async def _clear_admin_fsm(state: FSMContext) -> None:
    current = await state.get_state()
    if current and current.startswith("AdminServiceForm:"):
        await state.clear()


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
            [
                InlineKeyboardButton(
                    text="🛠 Услуги",
                    callback_data="adm:services",
                ),
                InlineKeyboardButton(
                    text="📥 Экспорт CSV",
                    callback_data="adm:export",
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


def admin_services_kb(services: list[Service]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for service in services:
        icon = "✅" if service.is_active else "🚫"
        label = f"{icon} {service.name} ({format_price(service.price)})"
        if len(label) > 60:
            label = label[:57] + "..."
        rows.append(
            [
                InlineKeyboardButton(
                    text=label,
                    callback_data=f"adm:srv:view:{service.id}",
                )
            ]
        )

    rows.append(
        [InlineKeyboardButton(text="➕ Добавить услугу", callback_data="adm:srv:add")]
    )
    rows.append(
        [InlineKeyboardButton(text="« К сводке", callback_data="adm:home")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_service_card_kb(service: Service) -> InlineKeyboardMarkup:
    toggle_text = "🚫 Скрыть" if service.is_active else "♻️ Активировать"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✏️ Изменить название",
                    callback_data=f"adm:srv:edit_name:{service.id}",
                ),
                InlineKeyboardButton(
                    text="💰 Изменить цену",
                    callback_data=f"adm:srv:edit_price:{service.id}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=toggle_text,
                    callback_data=f"adm:srv:toggle:{service.id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="« К услугам",
                    callback_data="adm:services",
                )
            ],
        ]
    )


def admin_cancel_fsm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Отмена", callback_data="adm:srv:cancel")]
        ]
    )


def format_summary_text(stats: dict[str, int]) -> str:
    return (
        "Админ-панель заявок\n\n"
        f"• Всего: {stats['all']}\n"
        f"• Новых: {stats[STATUS_NEW]}\n"
        f"• Подтверждённых: {stats[STATUS_CONFIRMED]}\n"
        f"• Отменённых: {stats[STATUS_CANCELLED]}\n\n"
        "Выберите раздел или фильтр:"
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


def format_services_text(services: list[Service]) -> str:
    if not services:
        return "Управление услугами\n\nСписок услуг пуст."
    active_count = sum(1 for s in services if s.is_active)
    return (
        "Управление услугами\n\n"
        f"• Всего: {len(services)} (активных: {active_count})\n\n"
        "Выберите услугу для редактирования или добавьте новую:"
    )


def format_service_card(service: Service) -> str:
    status_text = "✅ Активна" if service.is_active else "🚫 Скрыта"
    return (
        f"Услуга #{service.id}\n\n"
        f"• Название: {service.name}\n"
        f"• Цена: {format_price(service.price)}\n"
        f"• Статус: {status_text}"
    )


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
async def cmd_admin(message: Message, state: FSMContext) -> None:
    await _clear_admin_fsm(state)
    stats = await get_booking_stats()
    await message.answer(
        format_summary_text(stats),
        reply_markup=admin_home_kb(stats),
    )


@admin_router.callback_query(F.data == "adm:home", is_admin)
async def cb_admin_home(callback: CallbackQuery, state: FSMContext) -> None:
    await _clear_admin_fsm(state)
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


@admin_router.callback_query(F.data == "adm:export", is_admin)
async def cb_admin_export(callback: CallbackQuery) -> None:
    bookings = await get_all_bookings()
    csv_bytes = build_bookings_csv(bookings)
    filename = f"bookings_{datetime.now().strftime('%Y-%m-%d')}.csv"
    document = BufferedInputFile(csv_bytes, filename=filename)
    if callback.message:
        await callback.message.answer_document(
            document=document,
            caption=f"Экспорт заявок ({len(bookings)} шт.)",
        )
    await callback.answer("CSV сформирован")


@admin_router.callback_query(F.data == "adm:services", is_admin)
async def cb_admin_services(callback: CallbackQuery, state: FSMContext) -> None:
    await _clear_admin_fsm(state)
    services = await get_services(active_only=False)
    if callback.message:
        await _safe_edit_text(
            callback.message,
            format_services_text(services),
            admin_services_kb(services),
        )
    await callback.answer()


@admin_router.callback_query(F.data == "adm:srv:cancel", is_admin)
async def cb_admin_service_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await _clear_admin_fsm(state)
    services = await get_services(active_only=False)
    if callback.message:
        await _safe_edit_text(
            callback.message,
            format_services_text(services),
            admin_services_kb(services),
        )
    await callback.answer("Действие отменено")


@admin_router.callback_query(F.data == "adm:srv:add", is_admin)
async def cb_admin_service_add(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminServiceForm.add_name)
    if callback.message:
        await _safe_edit_text(
            callback.message,
            "Добавление услуги\n\nВведите название новой услуги:",
            admin_cancel_fsm_kb(),
        )
    await callback.answer()


@admin_router.message(AdminServiceForm.add_name, is_admin)
async def msg_admin_add_name(message: Message, state: FSMContext) -> None:
    name = (message.text or "").strip()
    if not name:
        await message.answer(
            "Название не может быть пустым. Введите название услуги:",
            reply_markup=admin_cancel_fsm_kb(),
        )
        return
    if len(name) > 100:
        await message.answer(
            "Название слишком длинное (максимум 100 символов). Попробуйте снова:",
            reply_markup=admin_cancel_fsm_kb(),
        )
        return

    await state.update_data(name=name)
    await state.set_state(AdminServiceForm.add_price)
    await message.answer(
        f"Услуга: {name}\n\nВведите цену (число, например 1500 или 0):",
        reply_markup=admin_cancel_fsm_kb(),
    )


@admin_router.message(AdminServiceForm.add_price, is_admin)
async def msg_admin_add_price(message: Message, state: FSMContext) -> None:
    price = parse_price(message.text or "")
    if price is None:
        await message.answer(
            "Некорректная цена. Введите неотрицательное число (например 1500 или 2500.50):",
            reply_markup=admin_cancel_fsm_kb(),
        )
        return

    data = await state.get_data()
    name = data.get("name", "").strip()
    await state.clear()

    service = await create_service(name=name, price=price)
    await message.answer(
        f"Услуга добавлена!\n\n{format_service_card(service)}",
        reply_markup=admin_service_card_kb(service),
    )


@admin_router.callback_query(F.data.startswith("adm:srv:view:"), is_admin)
async def cb_admin_service_view(callback: CallbackQuery) -> None:
    parts = callback.data.split(":")
    if len(parts) != 4:
        await callback.answer("Некорректный запрос.", show_alert=True)
        return
    try:
        service_id = int(parts[3])
    except ValueError:
        await callback.answer("Некорректный ID услуги.", show_alert=True)
        return

    service = await get_service_by_id(service_id)
    if service is None:
        await callback.answer("Услуга не найдена.", show_alert=True)
        return

    if callback.message:
        await _safe_edit_text(
            callback.message,
            format_service_card(service),
            admin_service_card_kb(service),
        )
    await callback.answer()


@admin_router.callback_query(F.data.startswith("adm:srv:toggle:"), is_admin)
async def cb_admin_service_toggle(callback: CallbackQuery) -> None:
    parts = callback.data.split(":")
    if len(parts) != 4:
        await callback.answer("Некорректный запрос.", show_alert=True)
        return
    try:
        service_id = int(parts[3])
    except ValueError:
        await callback.answer("Некорректный ID услуги.", show_alert=True)
        return

    service = await toggle_service_active(service_id)
    if service is None:
        await callback.answer("Услуга не найдена.", show_alert=True)
        return

    if callback.message:
        await _safe_edit_text(
            callback.message,
            format_service_card(service),
            admin_service_card_kb(service),
        )
    await callback.answer(
        "Услуга активирована" if service.is_active else "Услуга скрыта"
    )


@admin_router.callback_query(F.data.startswith("adm:srv:edit_name:"), is_admin)
async def cb_admin_service_edit_name(
    callback: CallbackQuery, state: FSMContext
) -> None:
    parts = callback.data.split(":")
    if len(parts) != 4:
        await callback.answer("Некорректный запрос.", show_alert=True)
        return
    try:
        service_id = int(parts[3])
    except ValueError:
        await callback.answer("Некорректный ID услуги.", show_alert=True)
        return

    service = await get_service_by_id(service_id)
    if service is None:
        await callback.answer("Услуга не найдена.", show_alert=True)
        return

    await state.set_state(AdminServiceForm.edit_name)
    await state.update_data(service_id=service_id)
    if callback.message:
        await _safe_edit_text(
            callback.message,
            f"Текущее название: {service.name}\n\nВведите новое название услуги:",
            admin_cancel_fsm_kb(),
        )
    await callback.answer()


@admin_router.message(AdminServiceForm.edit_name, is_admin)
async def msg_admin_edit_name(message: Message, state: FSMContext) -> None:
    name = (message.text or "").strip()
    if not name or len(name) > 100:
        await message.answer(
            "Введите корректное название (от 1 до 100 символов):",
            reply_markup=admin_cancel_fsm_kb(),
        )
        return

    data = await state.get_data()
    service_id = data.get("service_id")
    await state.clear()

    service = await update_service(service_id, name=name)
    if service is None:
        await message.answer("Услуга не найдена.")
        return

    await message.answer(
        f"Название обновлено!\n\n{format_service_card(service)}",
        reply_markup=admin_service_card_kb(service),
    )


@admin_router.callback_query(F.data.startswith("adm:srv:edit_price:"), is_admin)
async def cb_admin_service_edit_price(
    callback: CallbackQuery, state: FSMContext
) -> None:
    parts = callback.data.split(":")
    if len(parts) != 4:
        await callback.answer("Некорректный запрос.", show_alert=True)
        return
    try:
        service_id = int(parts[3])
    except ValueError:
        await callback.answer("Некорректный ID услуги.", show_alert=True)
        return

    service = await get_service_by_id(service_id)
    if service is None:
        await callback.answer("Услуга не найдена.", show_alert=True)
        return

    await state.set_state(AdminServiceForm.edit_price)
    await state.update_data(service_id=service_id)
    if callback.message:
        await _safe_edit_text(
            callback.message,
            (
                f"Услуга: {service.name}\n"
                f"Текущая цена: {format_price(service.price)}\n\n"
                "Введите новую цену (число, например 2000):"
            ),
            admin_cancel_fsm_kb(),
        )
    await callback.answer()


@admin_router.message(AdminServiceForm.edit_price, is_admin)
async def msg_admin_edit_price(message: Message, state: FSMContext) -> None:
    price = parse_price(message.text or "")
    if price is None:
        await message.answer(
            "Некорректная цена. Введите неотрицательное число (например 2000 или 2500.50):",
            reply_markup=admin_cancel_fsm_kb(),
        )
        return

    data = await state.get_data()
    service_id = data.get("service_id")
    await state.clear()

    service = await update_service(service_id, price=price)
    if service is None:
        await message.answer("Услуга не найдена.")
        return

    await message.answer(
        f"Цена обновлена!\n\n{format_service_card(service)}",
        reply_markup=admin_service_card_kb(service),
    )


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
