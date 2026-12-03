"""A fake Telegram Bot API for end-to-end tests: records every call and answers like Telegram would.

Updates are fed through the real dispatcher, so handlers, filters, middleware, FSM and the outbox run
exactly as in production; only the network is replaced.
"""
from __future__ import annotations

import json
import time
from typing import Any

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.types import InlineKeyboardMarkup, Update

BOT_ID = 4242
BOT_USERNAME = "academy_test_bot"


class FakeSession(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[str, Any]] = []
        self.files: dict[str, bytes] = {}
        self.messages: dict[tuple[int, int], dict] = {}
        self.order: list[tuple[int, int]] = []
        self.alerts: list[str] = []
        self.documents: list[dict] = []
        self.copies: list[tuple[int, int]] = []
        self._mid = 1000

    async def close(self) -> None:
        pass

    async def stream_content(self, url: str, headers=None, timeout: int = 30, chunk_size: int = 65536,
                             raise_for_status: bool = True):
        yield self.files[url.rsplit("/", 1)[-1]]

    def _chat(self, chat_id: int) -> dict:
        if chat_id > 0:
            return {"id": chat_id, "type": "private", "first_name": "U"}
        return {"id": chat_id, "type": "supergroup", "title": f"G{chat_id}"}

    def _message(self, chat_id: int, text: str | None = None, extra: dict | None = None) -> dict:
        self._mid += 1
        m = {"message_id": self._mid, "date": int(time.time()), "chat": self._chat(chat_id),
             "from": {"id": BOT_ID, "is_bot": True, "first_name": "Bot", "username": BOT_USERNAME}}
        if text is not None:
            m["text"] = text
        m.update(extra or {})
        return m

    @staticmethod
    def _buttons(markup) -> list[list[str]]:
        if isinstance(markup, InlineKeyboardMarkup):
            return [[(b.callback_data or b.url or "") for b in row] for row in markup.inline_keyboard]
        return []

    def _record(self, chat_id: int, mid: int, text: str, markup) -> None:
        key = (chat_id, mid)
        if key in self.messages:
            self.order.remove(key)  # an edited message is what the person looks at now
        self.order.append(key)
        self.messages[key] = {"chat_id": chat_id, "message_id": mid, "text": text, "buttons": self._buttons(markup)}

    async def make_request(self, bot: Bot, method, timeout: int | None = None):
        name = type(method).__name__
        self.calls.append((name, method))
        result: Any = True
        if name == "SendMessage":
            result = self._message(int(method.chat_id), method.text)
            self._record(int(method.chat_id), result["message_id"], method.text, method.reply_markup)
        elif name == "EditMessageText":
            key = (int(method.chat_id), int(method.message_id))
            self._record(key[0], key[1], method.text, method.reply_markup)
            result = self._message(key[0], method.text)
            result["message_id"] = key[1]
        elif name == "EditMessageReplyMarkup":
            key = (int(method.chat_id), int(method.message_id))
            if key in self.messages:
                self.messages[key]["buttons"] = self._buttons(method.reply_markup)
        elif name == "AnswerCallbackQuery":
            if method.text:
                self.alerts.append(method.text)
        elif name == "GetMe":
            result = {"id": BOT_ID, "is_bot": True, "first_name": "Bot", "username": BOT_USERNAME}
        elif name == "CopyMessage":
            self.copies.append((int(method.chat_id), int(method.message_id)))
            self._mid += 1
            result = {"message_id": self._mid}
        elif name == "SendDocument":
            self.documents.append({"chat_id": int(method.chat_id), "caption": method.caption,
                                   "filename": getattr(method.document, "filename", None)})
            result = self._message(int(method.chat_id), None,
                                   {"document": {"file_id": "d1", "file_unique_id": "d1", "file_name": "r.xlsx"}})
        elif name == "GetFile":
            result = {"file_id": method.file_id, "file_unique_id": method.file_id, "file_path": f"docs/{method.file_id}"}
        content = json.dumps({"ok": True, "result": result}, ensure_ascii=False)
        return self.check_response(bot=bot, method=method, status_code=200, content=content).result


class Harness:
    def __init__(self, app, dp) -> None:
        self.app = app
        self.session = FakeSession()
        self.bot = Bot(f"{BOT_ID}:TEST-TOKEN", session=self.session, default=DefaultBotProperties(parse_mode="HTML"))
        app.bot = self.bot
        app.bot_username = BOT_USERNAME
        self.dp = dp
        self._uid = 1

    # ------------------------------------------------------------------ feeding updates
    async def _feed(self, payload: dict) -> None:
        self._uid += 1
        payload["update_id"] = self._uid
        await self.dp.feed_update(self.bot, Update.model_validate(payload, context={"bot": self.bot}))

    def _user(self, tg_id: int, name: str) -> dict:
        return {"id": tg_id, "is_bot": False, "first_name": name}

    def _msg(self, tg_id: int, chat_id: int | None, name: str, **fields) -> dict:
        chat_id = chat_id or tg_id
        self.session._mid += 1
        return {"message_id": self.session._mid, "date": int(time.time()), "chat": self.session._chat(chat_id),
                "from": self._user(tg_id, name), **fields}

    async def send(self, tg_id: int, text: str, chat_id: int | None = None, name: str = "User", **fields) -> None:
        msg = self._msg(tg_id, chat_id, name, text=text, **fields)
        if text.startswith("/"):
            cmd = text.split()[0]
            msg["entities"] = [{"type": "bot_command", "offset": 0, "length": len(cmd)}]
        await self._feed({"message": msg})

    async def send_document(self, tg_id: int, filename: str, data: bytes, chat_id: int | None = None) -> None:
        fid = f"f{self.session._mid + 1}"
        self.session.files[fid] = data
        await self._feed({"message": self._msg(tg_id, chat_id, "User", document={
            "file_id": fid, "file_unique_id": fid, "file_name": filename, "file_size": len(data)})})

    async def send_contact(self, tg_id: int, phone: str) -> None:
        await self._feed({"message": self._msg(tg_id, None, "User", contact={
            "phone_number": phone, "first_name": "User", "user_id": tg_id})})

    async def press(self, tg_id: int, data: str, chat_id: int | None = None) -> None:
        """Press a button that is visible in the chat (fails if no such button was shown)."""
        chat_id = chat_id or tg_id
        for key in reversed(self.session.order):
            m = self.session.messages[key]
            if key[0] == chat_id and any(data in row for row in m["buttons"]):
                message = {"message_id": key[1], "date": int(time.time()), "chat": self.session._chat(chat_id),
                           "from": {"id": BOT_ID, "is_bot": True, "first_name": "Bot", "username": BOT_USERNAME},
                           "text": m["text"]}
                await self._feed({"callback_query": {"id": str(self._uid), "from": self._user(tg_id, "User"),
                                                     "chat_instance": "ci", "message": message, "data": data}})
                return
        raise AssertionError(f"button {data!r} not shown in chat {chat_id}; buttons: {self.buttons(chat_id)}")

    async def bot_added(self, by_tg: int, chat_id: int, title: str, status: str = "member") -> None:
        await self._feed({"my_chat_member": {
            "chat": {"id": chat_id, "type": "supergroup", "title": title}, "from": self._user(by_tg, "User"),
            "date": int(time.time()),
            "old_chat_member": {"status": "left", "user": {"id": BOT_ID, "is_bot": True, "first_name": "Bot"}},
            "new_chat_member": ({"status": status, "user": {"id": BOT_ID, "is_bot": True, "first_name": "Bot"}}
                                if status != "administrator" else
                                {"status": "administrator", "user": {"id": BOT_ID, "is_bot": True, "first_name": "Bot"},
                                 "can_be_edited": False, "can_manage_chat": True, "can_change_info": False,
                                 "can_delete_messages": False, "can_invite_users": False, "can_restrict_members": False,
                                 "can_pin_messages": False, "can_promote_members": False, "can_manage_video_chats": False,
                                 "is_anonymous": False, "can_post_stories": False, "can_edit_stories": False,
                                 "can_delete_stories": False})}})

    # ------------------------------------------------------------------ reading what the bot did
    def texts(self, chat_id: int) -> list[str]:
        return [self.session.messages[k]["text"] for k in self.session.order if k[0] == chat_id]

    def last(self, chat_id: int) -> str:
        t = self.texts(chat_id)
        return t[-1] if t else ""

    def buttons(self, chat_id: int) -> list[str]:
        for key in reversed(self.session.order):
            if key[0] == chat_id and self.session.messages[key]["buttons"]:
                return [d for row in self.session.messages[key]["buttons"] for d in row]
        return []

    def all_text(self, chat_id: int) -> str:
        return "\n---\n".join(self.texts(chat_id))

    async def flush(self) -> int:
        return await self.app.outbox.flush()


def fresh_dispatcher(app):
    """Routers are module-level singletons; detach them so each test can build its own dispatcher."""
    from bot.runner import build_dispatcher
    from bot.tg import wizard
    from bot.tg.handlers import admin_h, assistant_h, content_h, demo_h, groups_h, main_h, reports_h
    for r in (wizard.router, admin_h.router, assistant_h.router, content_h.router, demo_h.router, groups_h.router,
              main_h.router, reports_h.router):
        r._parent_router = None
    return build_dispatcher(app)
