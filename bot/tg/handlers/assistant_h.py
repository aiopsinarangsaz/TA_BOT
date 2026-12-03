"""Free text and voice in the private chat: search by name, or understand the request and open the right form."""
from __future__ import annotations

import io
import logging

from aiogram import Bot, F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from aiogram.utils.chat_action import ChatActionSender

from ...db.models import User
from ...llm.router import LLMError
from ...services import access
from ...ui.fa import esc, normalize
from .. import assistant, screens
from ..common import open_flow, present, safe_answer
from ..flows_people import DRAFTS, keep_draft
from .main_h import NOT_MEMBER, contact_kb
from . import reports_h

log = logging.getLogger("assistant")
router = Router(name="assistant")
router.message.filter(F.chat.type == "private")


def period_of(text: str | None) -> str:
    t = normalize(text or "")
    if "امروز" in t:
        return "today"
    if "دیروز" in t:
        return "yesterday"
    if "ماه" in t:
        return "month" if ("این ماه" in t or "جاری" in t) else "30d"
    if "کل" in t or "همه" in t or "از اول" in t:
        return "all"
    return "7d"


async def transcribe(app, bot: Bot, m: Message) -> str:
    if not (app.llm_ready and app.llm.has("audio")):
        return ""
    media = m.voice or m.audio
    f = await bot.get_file(media.file_id)
    buf = io.BytesIO()
    await bot.download_file(f.file_path, buf)
    try:
        return await app.llm.transcribe(buf.getvalue(), "voice.ogg")
    except LLMError as e:
        log.warning("transcription failed: %s", e)
        return ""


@router.message(StateFilter(None), F.voice | F.audio)
async def on_voice(m: Message, state: FSMContext, app, me: User | None, bot: Bot):
    if me is None:
        await m.answer(NOT_MEMBER, reply_markup=contact_kb())
        return
    async with ChatActionSender.typing(bot=bot, chat_id=m.chat.id):
        text = await transcribe(app, bot, m)
    if not text:
        await m.answer("🎙 تبدیل ویس به متن الان در دسترس نیست؛ لطفاً بنویسید.")
        return
    await m.answer(f"🎙 <i>{esc(text[:500])}</i>")
    await handle(app, me, bot, state, m, text)


@router.message(StateFilter(None), F.text)
async def on_text(m: Message, state: FSMContext, app, me: User | None, bot: Bot):
    if me is None:
        await m.answer(NOT_MEMBER, reply_markup=contact_kb())
        return
    text = m.text.strip()
    if text.startswith("/"):
        await m.answer("این دستور را نمی‌شناسم. /menu را بزنید.")
        return
    if assistant.looks_like_search(text):
        _, ks, studs = await assistant.context_for(app, me)
        hits = assistant.search_rows(text, ks, studs)
        if hits:
            rows = [[h] for h in hits]
            rows.append([("💬 نه، منظورم یک درخواست بود", f"as:{keep_draft(text)}")])
            rows.append(screens.BACK_HOME)
            await present(m, f"🔎 نتیجه جستجوی «{esc(text)}»:", rows)
            return
    await handle(app, me, bot, state, m, text)


@router.callback_query(F.data.startswith("as:"))
async def cb_assist(call: CallbackQuery, state: FSMContext, app, me: User | None, bot: Bot):
    if me is None:
        await safe_answer(call)
        return
    text = DRAFTS.get(call.data[3:])
    if not text:
        await safe_answer(call, "این پیام قدیمی است؛ دوباره بنویسید.", alert=True)
        return
    await safe_answer(call)
    await handle(app, me, bot, state, call.message, text)


async def handle(app, me: User, bot: Bot, state: FSMContext, m: Message, text: str) -> None:
    async with ChatActionSender.typing(bot=bot, chat_id=m.chat.id):
        r = await assistant.understand(app, me, text)
    intent = r["intent"]
    if intent == "help":
        await m.answer(r["help"], reply_markup=None)
        return
    if intent == "unknown":
        hint = ("متوجه نشدم دقیقاً چه کاری می‌خواهید. 🙏\nمثلاً بنویسید: «جلسه فردای کلاس پایتون ۲ کنسل است، دانشجو مریض است» "
                "یا «به مدرس علی رضایی بگو جلسه شنبه را یک ساعت عقب بیندازد».")
        if not app.llm_ready:
            hint += "\n\n<i>(مدل زبانی تنظیم نشده؛ فعلاً فقط درخواست‌های ساده شناخته می‌شوند.)</i>"
        await present(m, hint, [screens.BACK_HOME])
        return
    async with app.unit(me.id, "assistant") as u:
        await u.emit("assistant.request", text[:300], payload={"intent": intent, "prefill": r.get("prefill"),
                                                               "llm": app.llm_ready})
    head = f"🤖 {esc(r['reply'])}" if r.get("reply") else "🤖 باشه."
    if r.get("notes"):
        head += "\n" + "\n".join(f"• {n}" for n in r["notes"])
    target, prefill = r["target"], r["prefill"]
    if target is None:
        await present(m, head, [screens.BACK_HOME])
        return
    if ":" in target or target in ("class", "student", "person", "cxcheck"):
        await m.answer(head)
        await show_target(app, me, state, m, target, prefill, r.get("slots") or {})
        return
    await m.answer(head + "\n<i>فرم را با اطلاعاتی که فهمیدم باز کردم؛ قبل از ثبت همه‌چیز را می‌بینید.</i>")
    await open_flow(app, me, bot, state, target, prefill, m)


async def show_target(app, me: User, state: FSMContext, m: Message, target: str, v: dict, slots: dict) -> None:
    if target == "class":
        scr = await screens.class_screen(app, me, int(v["class"])) if v.get("class") else await screens.classes_screen(app, me)
    elif target == "student":
        scr = (await screens.student_screen(app, me, int(v["student"])) if v.get("student")
               else ("دانشجو را پیدا نکردم؛ نام کامل‌تر بنویسید.", [screens.BACK_HOME]))
    elif target == "person":
        scr = (await screens.user_screen(app, me, int(v["to"])) if v.get("to")
               else ("این شخص را پیدا نکردم.", [screens.BACK_HOME]))
    elif target == "cxcheck":
        scr = await screens.cancellations_to_check(app, me, int(v["class"]) if v.get("class") else None)
    elif target == "m:today":
        scr = await screens.today_screen(app, me)
    elif target == "m:tasks":
        scr = await screens.tasks_screen(app, me)
    elif target == "m:stu":
        scr = await screens.my_students_screen(app, me)
    elif target == "ad:imp":
        from .admin_h import IMPORT_HELP, Imp
        await state.set_state(Imp.wait_file)
        scr = (IMPORT_HELP, [[("✖️ انصراف", "m:home")]])
    elif target.startswith("rp:") and access.can(me, "reports"):
        key = period_of(slots.get("period"))
        async with app.read() as s:
            ids = await access.visible_class_ids(s, me)
        what = target[3:]
        if what == "cx":
            scr = await reports_h.cancellations_screen(app, ids, key, "origin")
        elif what == "ab":
            scr = await reports_h.absences_screen(app, ids, key, True)
        elif what == "nr":
            scr = await reports_h.unreported_screen(app, ids, key)
        elif what == "tt":
            scr = await reports_h.teachers_screen(app, ids, key)
        elif what == "in":
            scr = await reports_h.incidents_screen(app, ids, "open")
        elif what == "x":
            scr = ("📥 خروجی اکسل:", [[("📥 ساخت فایل", f"rp:x:{key}")], screens.BACK_HOME])
        else:
            scr = await reports_h.overview_screen(app, me, ids, key)
    else:
        scr = ("⛔️ این بخش در دسترسی شما نیست.", [screens.BACK_HOME])
    await present(m, *scr)
