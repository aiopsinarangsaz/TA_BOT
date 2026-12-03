"""Builds the dispatcher and runs the bot (polling), the outbox worker and the scheduler."""
from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, BotCommandScopeAllPrivateChats

from .app import App
from .config import Settings
from .scheduler import Scheduler
from .tg import flows_ops, flows_people, wizard  # noqa: F401  (registers the flows)
from .tg.handlers import admin_h, assistant_h, content_h, demo_h, groups_h, main_h, reports_h
from .tg.middleware import Inject

log = logging.getLogger("runner")

COMMANDS = [("menu", "منوی اصلی"), ("today", "برنامه امروز"), ("tasks", "کارهای منتظر من"),
            ("help", "راهنما"), ("cancel", "لغو فرم جاری")]
DEMO_COMMANDS = [("demo", "حالت آزمایشی: جای چه کسی باشم")]


def build_dispatcher(app: App) -> Dispatcher:
    dp = Dispatcher(storage=MemoryStorage())
    dp.update.outer_middleware(Inject(app))
    # order matters: groups first, then the open form, then menus; the free-text assistant is last
    dp.include_router(groups_h.router)
    dp.include_router(wizard.router)
    dp.include_router(content_h.router)
    dp.include_router(admin_h.router)
    dp.include_router(demo_h.router)
    dp.include_router(main_h.router)
    dp.include_router(reports_h.router)
    dp.include_router(assistant_h.router)
    return dp


def build_bot(settings: Settings) -> Bot:
    session = None
    if settings.telegram_proxy or settings.telegram_api_base:
        session = AiohttpSession(proxy=settings.telegram_proxy) if settings.telegram_proxy else AiohttpSession()
        if settings.telegram_api_base:
            session.api = TelegramAPIServer.from_base(settings.telegram_api_base)
    return Bot(settings.bot_token, session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML,
                                                                                  link_preview_is_disabled=True))


async def run(settings: Settings) -> None:
    app = App(settings)
    await app.init()
    bot = build_bot(settings)
    app.bot = bot
    try:
        me = await bot.get_me()
    except Exception:
        log.error("could not reach Telegram (check BOT_TOKEN, TELEGRAM_PROXY, TELEGRAM_API_BASE)")
        await bot.session.close()
        await app.close()
        raise
    app.bot_username = me.username or ""
    log.info("bot @%s started; llm=%s; demo=%s; admins=%d; data=%s", app.bot_username, app.llm_ready,
             app.settings.demo_mode, len(app.settings.admin_ids), app.settings.data_dir)
    try:
        cmds = COMMANDS + (DEMO_COMMANDS if settings.demo_mode else [])
        await bot.set_my_commands([BotCommand(command=c, description=d) for c, d in cmds],
                                  scope=BotCommandScopeAllPrivateChats())
    except Exception:  # noqa: BLE001
        log.warning("could not set bot commands")
    dp = build_dispatcher(app)
    stop = asyncio.Event()
    outbox_task = asyncio.create_task(app.outbox.run(stop))
    scheduler = Scheduler(app)
    if settings.scheduler_enabled:
        scheduler.start()
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types(), handle_signals=True)
    finally:
        stop.set()
        await scheduler.stop()
        await outbox_task
        await bot.session.close()
        await app.close()
