from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from aiohttp import ClientSession, web
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand, BotCommandScopeChat

from bot.config import Settings
from bot.db import Database
from bot.handlers import admin, catalog, common, tools
from bot.handlers.helpers import notify_due_alerts
from bot.services.feeds import sync_all_feeds
from bot.services.io_import import import_json_data
from bot.services.postback import create_postback_app
from bot.services.storage import collect_due_alerts

logger = logging.getLogger(__name__)


async def seed_if_empty(db: Database, seed_path: str) -> int:
    row = await db.fetchone("SELECT COUNT(*) AS cnt FROM providers")
    if row and row["cnt"] > 0:
        return 0
    path = Path(seed_path)
    if not path.exists():
        logger.info("Seed file %s not found — starting with empty catalog", seed_path)
        return 0
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        report = await import_json_data(db, payload, preserve_refs=True)
        logger.info(
            "Seed imported: %s providers created, %s tariffs created, %s errors",
            report.providers_created,
            report.tariffs_created,
            len(report.errors),
        )
        return report.providers_created
    except Exception:
        logger.exception("Failed to import seed catalog")
        return 0


async def setup_commands(bot: Bot, admin_ids: set[int]) -> None:
    base = [
        BotCommand(command="start", description="Меню и каталог VPN"),
        BotCommand(command="ref", description="Моя реферальная ссылка"),
        BotCommand(command="help", description="Как устроен бот и оплата"),
    ]
    try:
        await bot.set_my_commands(base)
        admin_cmds = base + [BotCommand(command="admin", description="Админ-панель"), BotCommand(command="cancel", description="Отмена ввода")]
        for uid in admin_ids:
            try:
                await bot.set_my_commands(admin_cmds, scope=BotCommandScopeChat(chat_id=uid))
            except Exception:
                logger.debug("Cannot set personal commands for admin %s yet", uid)
    except Exception:
        logger.warning("Could not set bot commands", exc_info=True)


async def feed_sync_worker(bot: Bot, db: Database, settings: Settings, session: ClientSession) -> None:
    interval = settings.feed_sync_interval_minutes
    if interval <= 0:
        return
    while True:
        try:
            report = await sync_all_feeds(db, session)
            alerts = await collect_due_alerts(db, report.changed_tariff_ids)
            sent = await notify_due_alerts(bot, alerts)
            if report.providers_updated or report.tariffs_updated or report.errors or sent:
                logger.info(
                    "Feed sync done: providers=%s, tariffs=%s, alerts_sent=%s, errors=%s",
                    report.providers_updated,
                    report.tariffs_updated,
                    sent,
                    len(report.errors),
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Feed sync iteration failed")
        try:
            await asyncio.sleep(interval * 60)
        except asyncio.CancelledError:
            raise


async def run_bot(settings: Settings) -> None:
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if not settings.bot_token or "replace_me" in settings.bot_token:
        raise RuntimeError("Укажи BOT_TOKEN в файле .env (получи токен у @BotFather)")
    if not settings.admin_id_set:
        logger.warning("ADMIN_IDS пуст — админ-панель будет недоступна никому!")

    db = Database(settings.database_path)
    await db.connect()
    await seed_if_empty(db, settings.seed_path)

    bot = Bot(token=settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp["db"] = db
    dp["settings"] = settings
    dp["admin_ids"] = settings.admin_id_set

    me = await bot.get_me()
    dp["bot_username"] = me.username or ""

    # Порядок важен: admin (с IsAdmin) раньше common, чтобы /cancel и /admin работали у админов внутри FSM
    dp.include_router(admin.router)
    dp.include_router(common.router)
    dp.include_router(catalog.router)
    dp.include_router(tools.router)

    await setup_commands(bot, settings.admin_id_set)

    postback_runner: web.AppRunner | None = None
    if settings.enable_postback:
        if len(settings.postback_secret) < 16:
            logger.error("ENABLE_POSTBACK=true, но POSTBACK_SECRET короче 16 символов — сервер постбэков НЕ запущен")
        else:
            postback_app = create_postback_app(db, settings.postback_secret)
            postback_runner = web.AppRunner(postback_app)
            await postback_runner.setup()
            site = web.TCPSite(postback_runner, settings.postback_host, settings.postback_port)
            await site.start()
            logger.info("Postback server listening on %s:%s", settings.postback_host, settings.postback_port)

    http_session = ClientSession()
    sync_task: asyncio.Task | None = None
    if settings.feed_sync_interval_minutes > 0:
        sync_task = asyncio.create_task(feed_sync_worker(bot, db, settings, http_session), name="feed_sync")

    logger.info("Bot @%s started polling", me.username)
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        if sync_task is not None:
            sync_task.cancel()
            try:
                await sync_task
            except asyncio.CancelledError:
                pass
        await http_session.close()
        if postback_runner is not None:
            await postback_runner.cleanup()
        await db.close()
        await bot.session.close()
