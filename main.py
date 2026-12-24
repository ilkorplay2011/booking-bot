import asyncio
from contextlib import suppress
import logging
import os

from dotenv import load_dotenv
from db import Service, get_service_by_id, get_services, init_db, save_booking
from handlers.admin import admin_router, format_price
from reminders import reminder_loop
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    WebAppInfo,
)

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID"))
WEBAPP_URL = (os.getenv("WEBAPP_URL") or "").strip()

logging.basicConfig(level=logging.INFO)

SERVICES = {
    "consult": "Консультация",
    "site": "Сайт под ключ",
    "bot": "Telegram-бот",
}


# 1. Состояния пошаговой формы (FSM)
class BookingForm(StatesGroup):
    name = State()
    service = State()
    time = State()
    confirm = State()


# 2. Клавиатуры
def start_kb() -> InlineKeyboardMarkup:
    if WEBAPP_URL:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="Открыть форму записи",
                        web_app=WebAppInfo(url=WEBAPP_URL),
                    )
                ],
                [
                    InlineKeyboardButton(
                        text="Записаться в чате",
                        callback_data="start_booking",
                    )
                ],
            ]
        )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Записаться", callback_data="start_booking")]
        ]
    )


def services_kb(services: list[Service]) -> InlineKeyboardMarkup:
    rows = []
    for service in services:
        label = (
            f"{service.name} — {format_price(service.price)}"
            if service.price and service.price > 0
            else service.name
        )
        rows.append(
            [InlineKeyboardButton(text=label, callback_data=f"srv:{service.id}")]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Подтвердить", callback_data="confirm:yes"),
                InlineKeyboardButton(text="Отмена", callback_data="confirm:no"),
            ]
        ]
    )


dp = Dispatcher(storage=MemoryStorage())
dp.include_router(admin_router)


# 3. Старт и начало записи
@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "Привет! Нажми кнопку ниже, чтобы оставить заявку:",
        reply_markup=start_kb(),
    )


@dp.callback_query(F.data == "start_booking")
async def begin_booking(callback: CallbackQuery, state: FSMContext):
    await state.set_state(BookingForm.name)
    await callback.message.answer("Как тебя зовут?")
    await callback.answer()


# 4. Шаг 1: Имя
@dp.message(BookingForm.name)
async def get_name(message: Message, state: FSMContext):
    await state.update_data(name=message.text.strip())
    services = await get_services(active_only=True)
    if not services:
        await state.clear()
        await message.answer(
            "Сейчас нет доступных услуг для записи. Попробуйте позже."
        )
        return
    await state.set_state(BookingForm.service)
    await message.answer("Выбери услугу:", reply_markup=services_kb(services))


# 5. Шаг 2: Услуга (через инлайн-кнопку)
@dp.callback_query(BookingForm.service, F.data.startswith("srv:"))
async def get_service(callback: CallbackQuery, state: FSMContext):
    raw_id = callback.data.split(":", 1)[1]
    service_title = None
    if raw_id.isdigit():
        service = await get_service_by_id(int(raw_id))
        if service and service.is_active:
            service_title = service.name
    if service_title is None:
        service_title = SERVICES.get(raw_id, "Не указана")
    await state.update_data(service=service_title)
    await state.set_state(BookingForm.time)
    await callback.message.answer("Напиши удобную дату и время (например: завтра в 18:00):")
    await callback.answer()


# 6. Шаг 3: Время и предпросмотр
@dp.message(BookingForm.time)
async def get_time(message: Message, state: FSMContext):
    await state.update_data(time=message.text.strip())
    data = await state.get_data()
    await state.set_state(BookingForm.confirm)
    await message.answer(
        f"Проверь заявку:\n\n"
        f"• Имя: {data['name']}\n"
        f"• Услуга: {data['service']}\n"
        f"• Время: {data['time']}",
        reply_markup=confirm_kb(),
    )


# 7. Шаг 4: Подтверждение или отмена
@dp.callback_query(BookingForm.confirm, F.data == "confirm:yes")
async def confirm_booking(callback: CallbackQuery, state: FSMContext, bot: Bot):
    data = await state.get_data()
    user = callback.from_user
    username = f"@{user.username}" if user.username else f"ID {user.id}"

    booking = await save_booking(
        user_id=user.id,
        username=username,
        name=data["name"],
        service=data["service"],
        booking_time=data["time"],
    )

    await bot.send_message(
        chat_id=ADMIN_ID,
        text=(
            f"Новая заявка #{booking.id}!\n\n"
            f"От: {username}\n"
            f"Имя: {data['name']}\n"
            f"Услуга: {data['service']}\n"
            f"Время: {data['time']}"
        ),
    )

    await callback.message.edit_text("Заявка отправлена! Скоро свяжусь с тобой.")
    await state.clear()
    await callback.answer()


@dp.callback_query(BookingForm.confirm, F.data == "confirm:no")
async def cancel_booking(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.edit_text("Заявка отменена. Нажми /start, чтобы начать заново.")
    await callback.answer()


async def main():
    await init_db()
    bot = Bot(token=BOT_TOKEN)
    reminder_task = asyncio.create_task(reminder_loop(bot))
    try:
        await dp.start_polling(bot)
    finally:
        reminder_task.cancel()
        with suppress(asyncio.CancelledError):
            await reminder_task
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
