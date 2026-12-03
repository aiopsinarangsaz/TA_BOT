"""Shared helpers for handlers: showing screens, opening flows with pre-filled answers."""
from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.types import CallbackQuery, Message

from ..db.models import Enrollment, Explanation, Incident, Klass, Session, Student, User
from ..services import access
from ..services.catalog import ORIGIN_LABEL
from ..ui.fa import esc
from . import options as O
from . import wizard
from .kb import Rows, kb_rows, not_command, show  # noqa: F401

log = logging.getLogger("tg")

# short keys used inside callback data (64 bytes max) -> flow value keys
SHORT = {"c": "class", "s": "session", "e": "enr", "k": "kind", "i": "id", "u": "to", "t": "target", "n": "inc",
         "x": "ex", "v": "vid", "r": "reply", "a": "val", "o": "origin", "m": "makeup", "ns": "noshow",
         "st": "student", "d": "text"}


def parse_prefill(spec: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in (spec or "").split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            out[SHORT.get(k.strip(), k.strip())] = v.strip()
    return out


async def present(target: CallbackQuery | Message, text: str, rows: Rows | None) -> None:
    """Show a screen: edit the menu message for callbacks, answer for messages.

    A button pressed inside a group opens the screen in the person's private chat, so cards meant
    for one person are never shown to a whole group.
    """
    markup = kb_rows(rows)
    if isinstance(target, CallbackQuery):
        if target.message is None or target.message.chat.type != "private":
            try:
                await target.bot.send_message(target.from_user.id, text, reply_markup=markup)
                await safe_answer(target, "در گفتگوی خصوصی با ربات برایتان باز شد ✅")
            except (TelegramForbiddenError, TelegramBadRequest):
                await safe_answer(target, "اول ربات را در گفتگوی خصوصی استارت کنید.", alert=True)
            return
        await show(target, text, markup)
        await safe_answer(target)
        return
    await target.answer(text, reply_markup=markup)


async def safe_answer(call: CallbackQuery, text: str | None = None, alert: bool = False) -> None:
    try:
        await call.answer(text, show_alert=alert)
    except TelegramBadRequest:
        pass


def private_state(state: FSMContext, bot: Bot, user_id: int) -> FSMContext:
    return FSMContext(storage=state.storage, key=StorageKey(bot_id=bot.id, chat_id=user_id, user_id=user_id))


async def expand(app, me: User, flow_id: str, raw: dict[str, str]) -> tuple[dict, dict]:
    """Validate pre-filled values against the user's scope and build readable labels for them."""
    v = {k: val for k, val in raw.items() if val not in (None, "")}
    labels: dict[str, str] = {}
    async with app.read() as s:
        if O.int_or_none(v.get("session")):
            sess = await s.get(Session, int(v["session"]))
            if sess is None or not await access.can_see_class(s, me, sess.class_id):
                v.pop("session", None)
            else:
                v.setdefault("class", str(sess.class_id))
                labels["session"] = esc(O.session_btn(sess))
        if O.int_or_none(v.get("class")):
            k = await s.get(Klass, int(v["class"]))
            if k is None or not await access.can_see_class(s, me, k.id):
                v.pop("class", None)
                v.pop("session", None)
            else:
                labels["class"] = esc(O.class_label(k))
        if O.int_or_none(v.get("enr")):
            e = await s.get(Enrollment, O.int_or_none(v["enr"]))
            allowed = await access.visible_student_ids(s, me)
            if e is None or (allowed is not None and e.student_id not in allowed):
                v.pop("enr", None)
            else:
                st = await s.get(Student, e.student_id)
                k = await s.get(Klass, e.class_id)
                v["enr"] = f"{e.id}.{k.category[0]}"
                labels["enr"] = esc(f"{st.full_name} — {k.title}")
                if O.int_or_none(v.get("session")):
                    sess = await s.get(Session, int(v["session"]))
                    if sess.class_id != e.class_id:
                        v.pop("session", None)
        if O.int_or_none(v.get("student")):
            st = await s.get(Student, int(v["student"]))
            allowed = await access.visible_student_ids(s, me)
            if st is None or (allowed is not None and st.id not in allowed):
                v.pop("student", None)
            else:
                labels["student"] = esc(st.full_name)
        if O.int_or_none(v.get("to")):
            u = await s.get(User, int(v["to"]))
            if u is None or not u.active:
                v.pop("to", None)
            else:
                labels["to"] = esc(O.user_label(u))
        if O.int_or_none(v.get("inc")):
            inc = await s.get(Incident, int(v["inc"]))
            if inc is None or (inc.class_id and not await access.can_see_class(s, me, inc.class_id)):
                v.pop("inc", None)
            else:
                labels["inc"] = f"#{inc.id}"
        if O.int_or_none(v.get("ex")):
            ex = await s.get(Explanation, int(v["ex"]))
            if ex is None or ex.target_id != me.id:
                v.pop("ex", None)
    if "text" in v and flow_id in ("announce", "msg"):
        from .flows_people import DRAFTS
        draft = DRAFTS.get(v["text"])
        if draft:
            v["text"] = draft
            labels["text"] = esc(draft[:80])
        else:
            v.pop("text")
    if v.get("origin"):
        labels["origin"] = ORIGIN_LABEL.get(v["origin"], v["origin"])
    if v.get("kind") in ("absent", "late") and flow_id == "prenotify":
        labels["kind"] = "❌ غیبت" if v["kind"] == "absent" else "⏰ تأخیر"
    if flow_id == "msg" and "to" in v:
        v.setdefault("class", "-")
        if O.int_or_none(v.get("class")) is None:
            v.pop("student", None)
    if flow_id == "announce" and v.get("target") == "class" and "class" not in v:
        v.pop("target", None)
    return v, labels


async def open_flow(app, me: User, bot: Bot, state: FSMContext, flow_id: str, raw: dict[str, str],
                    target: CallbackQuery | Message) -> None:
    if flow_id not in wizard.FLOWS:
        return
    v, labels = await expand(app, me, flow_id, raw)
    if isinstance(target, CallbackQuery) and target.message is not None and target.message.chat.type == "private":
        ctx = wizard.Ctx(app=app, me=me, bot=bot, chat_id=target.message.chat.id)
        await wizard.start(ctx, state, flow_id, v, labels, edit=target.message)
        await safe_answer(target)
        return
    if isinstance(target, CallbackQuery):
        ctx = wizard.Ctx(app=app, me=me, bot=bot, chat_id=target.from_user.id)
        try:
            await wizard.start(ctx, private_state(state, bot, target.from_user.id), flow_id, v, labels)
            await safe_answer(target, "فرم در گفتگوی خصوصی با ربات باز شد ✅")
        except (TelegramForbiddenError, TelegramBadRequest):
            await safe_answer(target, "اول ربات را در گفتگوی خصوصی استارت کنید.", alert=True)
        return
    ctx = wizard.Ctx(app=app, me=me, bot=bot, chat_id=target.chat.id)
    await wizard.start(ctx, state, flow_id, v, labels)
