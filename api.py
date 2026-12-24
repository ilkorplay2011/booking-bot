from contextlib import asynccontextmanager
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

from aiogram import Bot
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from db import get_service_by_id, get_services, init_db, save_booking

load_dotenv()

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
WEBAPP_DIR = BASE_DIR / "webapp"


def is_dev_mode() -> bool:
    return os.getenv("WEBAPP_DEV_MODE", "false").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def verify_telegram_init_data(init_data: str, bot_token: str) -> dict[str, Any]:
    if not init_data or not bot_token:
        raise ValueError("Missing initData or bot token")

    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = pairs.pop("hash", None)
    if not received_hash:
        raise ValueError("Missing hash in initData")

    data_check_string = "\n".join(
        f"{key}={value}" for key, value in sorted(pairs.items())
    )
    secret_key = hmac.new(
        b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256
    ).digest()
    expected_hash = hmac.new(
        secret_key, data_check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(expected_hash, received_hash):
        raise ValueError("Invalid initData signature")

    parsed: dict[str, Any] = dict(pairs)
    if "user" in pairs and pairs["user"]:
        try:
            parsed["user"] = json.loads(pairs["user"])
        except json.JSONDecodeError as exc:
            raise ValueError("Invalid user JSON in initData") from exc

    return parsed


class ServiceOut(BaseModel):
    id: int
    name: str
    price: float


class BookingCreateRequest(BaseModel):
    service_id: int | None = None
    service: str | None = Field(default=None, max_length=100)
    booking_time: str = Field(..., min_length=1, max_length=100)
    name: str = Field(..., min_length=1, max_length=100)
    phone: str | None = Field(default=None, max_length=30)
    user_id: int | None = None
    username: str | None = Field(default=None, max_length=100)
    initData: str | None = None


class BookingOut(BaseModel):
    id: int
    service: str
    booking_time: str
    name: str
    phone: str | None = None
    status: str


async def _notify_admin(
    booking_id: int,
    username: str,
    name: str,
    service: str,
    booking_time: str,
    phone: str | None,
) -> None:
    bot_token = (os.getenv("BOT_TOKEN") or "").strip()
    raw_admin_id = (os.getenv("ADMIN_ID") or "").strip()
    if not bot_token or not raw_admin_id:
        return
    try:
        admin_id = int(raw_admin_id)
    except ValueError:
        return

    lines = [
        f"Новая заявка #{booking_id} (Mini App)!",
        "",
        f"От: {username}",
        f"Имя: {name}",
        f"Услуга: {service}",
        f"Время: {booking_time}",
    ]
    if phone:
        lines.append(f"Телефон: {phone}")

    bot = Bot(token=bot_token)
    try:
        await bot.send_message(chat_id=admin_id, text="\n".join(lines))
    except Exception as exc:
        logger.warning(
            "Failed to notify admin %s about Mini App booking #%s: %s",
            admin_id,
            booking_id,
            exc,
        )
    finally:
        await bot.session.close()


@asynccontextmanager
async def lifespan(_: FastAPI):
    await init_db()
    yield


app = FastAPI(title="Booking Bot Mini App", lifespan=lifespan)

if WEBAPP_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(WEBAPP_DIR)), name="static")


@app.get("/", include_in_schema=False)
async def serve_index() -> FileResponse:
    index_path = WEBAPP_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Mini App frontend not found")
    return FileResponse(index_path)


@app.get("/api/services", response_model=list[ServiceOut])
async def api_get_services() -> list[ServiceOut]:
    services = await get_services(active_only=True)
    return [
        ServiceOut(id=s.id, name=s.name, price=float(s.price)) for s in services
    ]


@app.post(
    "/api/bookings",
    response_model=BookingOut,
    status_code=status.HTTP_201_CREATED,
)
async def api_create_booking(payload: BookingCreateRequest) -> BookingOut:
    bot_token = (os.getenv("BOT_TOKEN") or "").strip()
    dev_mode = is_dev_mode()

    tg_user: dict[str, Any] | None = None
    if payload.initData:
        try:
            verified = verify_telegram_init_data(payload.initData, bot_token)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"Ошибка проверки Telegram initData: {exc}",
            ) from exc
        raw_user = verified.get("user")
        if isinstance(raw_user, dict):
            tg_user = raw_user
    elif not dev_mode:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Откройте форму через Telegram (отсутствует initData).",
        )

    service_name: str | None = None
    if payload.service_id is not None:
        service_obj = await get_service_by_id(payload.service_id)
        if service_obj is None or not service_obj.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Выбранная услуга недоступна.",
            )
        service_name = service_obj.name
    elif payload.service and payload.service.strip():
        service_name = payload.service.strip()
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Необходимо выбрать услугу.",
        )

    name = payload.name.strip()
    booking_time = payload.booking_time.strip()
    phone = payload.phone.strip() if payload.phone and payload.phone.strip() else None

    if not name or not booking_time:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Имя и дата/время обязательны для заполнения.",
        )

    if tg_user is not None:
        user_id = int(tg_user.get("id", 0))
        tg_username = tg_user.get("username")
        username = f"@{tg_username}" if tg_username else f"ID {user_id}"
    else:
        user_id = int(payload.user_id) if payload.user_id is not None else 0
        raw_username = (payload.username or "").strip()
        if raw_username:
            username = (
                raw_username if raw_username.startswith("@") else f"@{raw_username}"
            )
        elif user_id:
            username = f"ID {user_id}"
        else:
            username = "web_guest"

    booking = await save_booking(
        user_id=user_id,
        username=username,
        name=name,
        service=service_name,
        booking_time=booking_time,
        phone=phone,
    )

    await _notify_admin(
        booking_id=booking.id,
        username=username,
        name=booking.name,
        service=booking.service,
        booking_time=booking.booking_time,
        phone=booking.phone,
    )

    return BookingOut(
        id=booking.id,
        service=booking.service,
        booking_time=booking.booking_time,
        name=booking.name,
        phone=booking.phone,
        status=booking.status,
    )
