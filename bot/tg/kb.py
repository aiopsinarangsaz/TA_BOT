"""Inline keyboards and safe message sending."""
from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from ..ui import htmlfmt

log = logging.getLogger("tg")

Rows = list[list[tuple[str, str]]]


def button(text: str, data: str) -> InlineKeyboardButton:
    if data.startswith("url:"):
        return InlineKeyboardButton(text=text, url=data[4:])
    return InlineKeyboardButton(text=text, callback_data=data[:64])


def kb(*rows: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[button(t, d) for t, d in row] for row in rows if row])


def kb_rows(rows: Rows | list | None) -> InlineKeyboardMarkup | None:
    if not rows:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[button(str(t), str(d)) for t, d in row] for row in rows if row])


def chunk(items: list[tuple[str, str]], per_row: int = 2) -> Rows:
    return [items[i:i + per_row] for i in range(0, len(items), per_row)]


async def send_html(bot: Bot, chat_id: int, html: str, reply_markup=None) -> list[Message]:
    parts = htmlfmt.split_html(htmlfmt.sanitize(html)) or ["…"]
    sent = []
    for i, c in enumerate(parts):
        mk = reply_markup if i == len(parts) - 1 else None
        try:
            sent.append(await bot.send_message(chat_id, c, reply_markup=mk))
        except TelegramBadRequest as e:
            if "parse" in str(e).lower() or "entit" in str(e).lower():
                sent.append(await bot.send_message(chat_id, htmlfmt.strip_tags(c)[:4096], parse_mode=None,
                                                   reply_markup=mk))
            else:
                raise
    return sent


async def show(call: CallbackQuery, text: str, markup=None) -> None:
    """Edit the menu message in place (falls back to a new message)."""
    text = text if len(text) < 4000 else text[:3990] + "…"
    try:
        await call.message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest as e:
        if "message is not modified" in str(e):
            return
        await call.message.answer(text, reply_markup=markup)


def not_command(m) -> bool:
    """Filter for form steps: a /command typed in the middle of a form goes to its own handler instead."""
    return not (getattr(m, "text", None) or "").startswith("/")
