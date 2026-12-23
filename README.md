# Telegram Booking Bot

Асинхронный Telegram-бот для приёма и сохранения заявок на услуги (на `aiogram 3` + `SQLAlchemy 2.0`).

## Возможности
- Пошаговое оформление заявки через FSM (имя, услуга, удобное время)
- Выбор услуги и подтверждение заявки через inline-кнопки
- Сохранение заявок в базу данных (`SQLite` для локальной разработки или `PostgreSQL` в Docker)
- Мгновенное уведомление администратора о новой заявке с её номером из БД

## Стек
- Python 3.12+
- `aiogram 3`
- `SQLAlchemy 2.0` (async) + `aiosqlite` / `asyncpg`
- `PostgreSQL 16`
- `Docker` & `Docker Compose`

## Быстрый старт (локально)

1. Клонируйте репозиторий и перейдите в папку проекта:
   ```bash
   git clone [https://github.com/USERNAME/booking-bot.git](https://github.com/USERNAME/booking-bot.git)
   cd booking-bot
   ```
2. Создайте виртуальное окружение и перейдите в него:
   ```bash
   python -m venv .venv
   # Windows:
   .venv\Scripts\activate
   # Linux/macOS:
   source .venv/bin/activate
   ```
3. Установите зависимости:
   ```bash
   pip install -r requirements.txt aiosqlite
   ```
4. Скопируйте `.env.example` в `.env` и заполните `BOT_TOKEN` и `ADMIN_ID`.
5. Запустите бота:
   ```bash
   python main.py
   ```

## Запуск в Docker (PostgreSQL)

Раскомментируйте настройки PostgreSQL в `.env` и выполните:

```bash
docker compose up --build
```
