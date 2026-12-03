"""Session content: the teacher sends raw material, the bot writes a clean post for the class group.

class -> session -> kind -> send any number of messages (text, code, zip, PDF/Word/Excel, photo, voice)
-> process (analysis with the class history, compose, review) -> preview -> edit by instruction -> send.
"""
from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import timedelta

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from aiogram.utils.chat_action import ChatActionSender

from ...content import pipeline as pl
from ...content.files import ExtractError, Material, extract_message
from ...content.prompts import KIND_LABELS
from ...db.models import ContentPost, Klass, Session, User
from ...llm.router import LLMError
from ...services import access, audience, classes
from ...ui import cards
from ...ui.fa import esc, fa_num, utcnow
from .. import screens
from ..common import present, safe_answer
from ..kb import not_command
from ..kb import Rows, kb_rows, send_html
from ..options import class_label, session_btn

log = logging.getLogger("content")
router = Router(name="content")
KIND_ICONS = {"lesson": "📚", "assignment": "📝", "exam": "🧪", "grades": "🏆", "announcement": "📢", "resource": "📎"}
KIND_HELP = {
    "lesson": "سورس‌کدها/فایل‌های جلسه، یادداشت‌ها، عکس تخته یا ویس توضیحاتتان را بفرستید.",
    "assignment": "صورت تکلیف را به هر شکل (متن، ویس، فایل) بفرستید و مهلت، روش تحویل و معیار نمره را بگویید.",
    "exam": "زمان، مدت، محدوده‌ی مباحث، ساختار و قوانین آزمون را بفرستید.",
    "grades": "لیست نمرات را بفرستید (متن، CSV، Excel یا عکس). ⚠️ نمرات در گروه نمایش داده می‌شود.",
    "announcement": "متن اطلاعیه را بفرستید (متن یا ویس).",
    "resource": "فایل‌ها/لینک‌های کمکی را بفرستید و بگویید برای چیست.",
}


class CT(StatesGroup):
    collect = State()
    answer = State()
    edit = State()
    preview = State()


def collect_kb():
    return kb_rows([[("✅ پایان و پردازش", "cn:f")], [("✖️ انصراف", "cn:x")]])


async def _classes(app, me: User) -> list[Klass]:
    async with app.read() as s:
        return [k for k in await access.visible_classes(s, me, include_finished=False)
                if await access.can_act_on_class(s, me, k.id, "content.post")]


@router.callback_query(F.data.startswith("ct:"))
async def cb_start(call: CallbackQuery, state: FSMContext, app, me: User | None):
    if me is None or not access.can(me, "content.post"):
        await safe_answer(call, "این بخش برای مدرس‌هاست.", alert=True)
        return
    arg = call.data[3:]
    if arg == "new":
        ks = await _classes(app, me)
        if not ks:
            await present(call, "کلاسی برای ثبت محتوا به شما سپرده نشده.", [screens.BACK_HOME])
            return
        if len(ks) == 1:
            await present(call, *await session_pick(app, ks[0].id))
            return
        rows: Rows = [[(class_label(k)[:60], f"ct:c{k.id}")] for k in ks[:30]]
        rows.append(screens.BACK_HOME)
        await present(call, "📚 <b>ثبت محتوای جلسه</b>\nکدام کلاس؟", rows)
        return
    if arg.startswith("c"):
        kid = int(arg[1:])
        async with app.read() as s:
            ok = await access.can_act_on_class(s, me, kid, "content.post")
        if not ok:
            await safe_answer(call, "این کلاس برای شما نیست.", alert=True)
            return
        await present(call, *await session_pick(app, kid))
        return
    await choose_session(call, state, app, me, int(arg))


async def session_pick(app, kid: int):
    async with app.read() as s:
        k = await s.get(Klass, kid)
        ss = await classes.sessions_of(s, kid, include_cancelled=False)
    now = utcnow()
    past = [x for x in ss if x.start_at <= now + timedelta(hours=1)][-3:]
    upcoming = [x for x in ss if x.start_at > now + timedelta(hours=1)][:2]
    rows: Rows = [[(session_btn(x)[:60], f"ct:{x.id}")] for x in reversed(past)]
    rows += [[(("➡️ " + session_btn(x))[:60], f"ct:{x.id}")] for x in upcoming]
    rows.append([("⏭ بدون جلسه خاص", f"cn:s:{kid}")])
    rows.append(screens.BACK_HOME)
    return f"{cards.class_title(k)}\nاین محتوا مربوط به کدام جلسه است؟", rows


async def choose_session(call: CallbackQuery, state: FSMContext, app, me: User, sid: int) -> None:
    async with app.read() as s:
        sess = await s.get(Session, sid)
        if sess is None or not await access.can_act_on_class(s, me, sess.class_id, "content.post"):
            await safe_answer(call, "دسترسی ندارید.", alert=True)
            return
        lock_h = app.settings.content_lock_hours
        locked = bool(sess.locked_at) and (lock_h <= 0 or utcnow() - sess.locked_at < timedelta(hours=lock_h))
    if locked and not access.is_manager(me):
        await safe_answer(call, "🔒 برای این جلسه همین تازگی محتوا ارسال شده. برای ارسال دوباره با مدیر هماهنگ کنید.",
                          alert=True)
        return
    await state.set_state(None)
    await state.update_data(ct={"class": sess.class_id, "session": sid, "items": [], "rounds": 0, "attach": True})
    await kind_pick(call, app, sess.class_id)


async def kind_pick(call: CallbackQuery, app, kid: int) -> None:
    async with app.read() as s:
        k = await s.get(Klass, kid)
        groups = await audience.chats(s, "class", class_id=kid)
    warn = "" if groups else "\n\n⚠️ هنوز گروهی به این کلاس متصل نشده؛ برای ارسال، ربات را به گروه کلاس اضافه و متصل کنید."
    rows: Rows = [[(f"{KIND_ICONS[kk]} {v}", f"cn:k:{kk}")] for kk, v in KIND_LABELS.items()]
    rows.append(screens.BACK_HOME)
    await present(call, f"{cards.class_title(k)}\nنوع محتوا؟{warn}", rows)


@router.callback_query(F.data.startswith("cn:"))
async def cb_content(call: CallbackQuery, state: FSMContext, app, me: User | None, bot: Bot):
    if me is None or not access.can(me, "content.post"):
        await safe_answer(call)
        return
    p = call.data.split(":")
    op = p[1]
    data = (await state.get_data()).get("ct") or {}
    if op == "s":
        kid = int(p[2])
        async with app.read() as s:
            if not await access.can_act_on_class(s, me, kid, "content.post"):
                await safe_answer(call, "دسترسی ندارید.", alert=True)
                return
        await state.update_data(ct={"class": kid, "session": None, "items": [], "rounds": 0, "attach": True})
        await kind_pick(call, app, kid)
        return
    if op == "x":
        await state.clear()
        await present(call, "✖️ لغو شد.", [screens.BACK_HOME])
        return
    if not data:
        await present(call, "این فرم منقضی شده؛ از منو دوباره شروع کنید.", [screens.BACK_HOME])
        return
    if op == "k":
        if p[2] not in KIND_LABELS:
            await safe_answer(call)
            return
        data.update(kind=p[2], items=[], rounds=0)
        await state.update_data(ct=data)
        await state.set_state(CT.collect)
        header = f"{KIND_ICONS[p[2]]} <b>{KIND_LABELS[p[2]]}</b>"
        await safe_answer(call)
        await call.message.edit_text(f"{header}\n\n{KIND_HELP[p[2]]}\n\nهر تعداد پیام بفرستید؛ وقتی تمام شد «✅ پایان و پردازش» را بزنید.",
                                     reply_markup=collect_kb())
    elif op == "f":
        if not data.get("items"):
            await safe_answer(call, "هنوز چیزی نفرستاده‌اید.", alert=True)
            return
        await safe_answer(call)
        await generate(call.message, state, app, me, bot)
    elif op in ("q", "r"):
        await safe_answer(call)
        await generate(call.message, state, app, me, bot, force=True)
    elif op == "e":
        await safe_answer(call)
        await state.set_state(CT.edit)
        await call.message.answer("✏️ دستور ویرایش را بنویسید یا ویس بفرستید.\nمثلاً: «مرور را کوتاه‌تر کن»، "
                                  "«مهلت را پنجشنبه ساعت ۲۳ بگذار».", reply_markup=kb_rows([[("↩️ بازگشت به پیش‌نمایش", "cn:b")]]))
    elif op == "b":
        await safe_answer(call)
        await state.set_state(CT.preview)
        await show_preview(call.message, state, app, bot)
    elif op == "a":
        data["attach"] = not data.get("attach", True)
        await state.update_data(ct=data)
        await safe_answer(call, "ضمیمه فایل‌ها: " + ("بله" if data["attach"] else "خیر"))
        await call.message.edit_reply_markup(reply_markup=kb_rows(await preview_rows(app, data)))
    elif op == "send":
        await send(call, state, app, me, bot, data)
    else:
        await safe_answer(call)


@router.message(CT.collect, F.chat.type == "private", not_command)
async def on_collect(m: Message, state: FSMContext, app, bot: Bot):
    try:
        async with ChatActionSender.typing(bot=bot, chat_id=m.chat.id):
            mats = await extract_message(bot, m, app.llm if app.llm_ready else None)
    except ExtractError as e:
        await m.answer(f"⚠️ {esc(str(e))}", reply_markup=collect_kb())
        return
    if not mats:
        await m.answer("این نوع پیام پشتیبانی نمی‌شود.", reply_markup=collect_kb())
        return
    data = (await state.get_data()).get("ct") or {}
    data["items"] = data.get("items", []) + [x.to_dict() for x in mats]
    await state.update_data(ct=data)
    names = "، ".join(esc(x.name or x.label()) for x in mats[:5]) + (" …" if len(mats) > 5 else "")
    await m.answer(f"✅ دریافت شد: {names}\nمجموع مواد: <b>{fa_num(len(data['items']))}</b>", reply_markup=collect_kb())


@router.message(CT.answer, F.chat.type == "private", not_command)
async def on_answer(m: Message, state: FSMContext, app, me: User | None, bot: Bot):
    try:
        mats = await extract_message(bot, m, app.llm if app.llm_ready else None, as_answer=True)
    except ExtractError as e:
        await m.answer(f"⚠️ {esc(str(e))}")
        return
    if not mats:
        await m.answer("لطفاً پاسخ را متنی یا صوتی بفرستید.")
        return
    data = (await state.get_data()).get("ct") or {}
    data["items"] = data.get("items", []) + [x.to_dict() for x in mats]
    data["rounds"] = data.get("rounds", 0) + 1
    await state.update_data(ct=data)
    await generate(m, state, app, me, bot)


@router.message(CT.edit, F.chat.type == "private", not_command)
async def on_edit(m: Message, state: FSMContext, app, me: User | None, bot: Bot):
    data = (await state.get_data()).get("ct") or {}
    if not app.llm_ready:
        await m.answer("ویرایش هوشمند به مدل زبانی نیاز دارد که تنظیم نشده.")
        return
    try:
        async with ChatActionSender.typing(bot=bot, chat_id=m.chat.id):
            mats = await extract_message(bot, m, app.llm, as_answer=True)
            instruction = "\n".join(x.text for x in mats if x.text).strip()
            if not instruction:
                await m.answer("دستور را متنی یا صوتی بفرستید.")
                return
            ctx = await make_ctx(app, me, data)
            html = await pl.Pipeline(app.llm, app.settings.max_input_chars).revise(data["draft"]["html"], instruction, ctx)
    except ExtractError as e:
        await m.answer(f"⚠️ {esc(str(e))}")
        return
    except LLMError as e:
        await m.answer(f"❌ ویرایش ناموفق بود: {esc(str(e)[:200])}")
        return
    data["draft"]["html"] = html
    await state.update_data(ct=data)
    await state.set_state(CT.preview)
    await show_preview(m, state, app, bot)


@router.message(CT.preview, F.chat.type == "private", not_command)
async def on_preview_msg(m: Message):
    await m.answer("برای تغییر از «✏️ ویرایش با دستور» استفاده کنید، یا «✅ ارسال» / «✖️ انصراف».")


async def make_ctx(app, me: User, data: dict) -> pl.GenContext:
    async with app.read() as s:
        k = await s.get(Klass, data["class"])
        sess = await s.get(Session, data["session"]) if data.get("session") else None
        teacher = await s.get(User, sess.teacher_id) if sess and sess.teacher_id else await audience.class_teacher(s, k.id)
        info = await pl.class_info(s, k)
        hist = await pl.history(s, k.id)
    return pl.GenContext(klass=info, teacher=teacher.full_name if teacher else me.full_name, kind=data["kind"],
                         materials=[Material.from_dict(x) for x in data["items"]], session=pl.session_info(sess),
                         history=hist)


def plain_draft(data: dict) -> dict:
    """Without a language model: the teacher's own text, escaped, as the post."""
    texts = [Material.from_dict(x) for x in data["items"]]
    body = "\n\n".join(esc(x.text) for x in texts if x.kind in ("text", "answer", "audio") and x.text)
    head = f"{KIND_ICONS[data['kind']]} <b>{KIND_LABELS[data['kind']]}</b>"
    return asdict(pl.Draft(html=f"{head}\n\n{body}".strip(), title=KIND_LABELS[data["kind"]], session=0))


async def generate(msg: Message, state: FSMContext, app, me: User, bot: Bot, force: bool = False) -> None:
    data = (await state.get_data()).get("ct") or {}
    if not app.llm_ready:
        data["draft"] = plain_draft(data)
        await state.update_data(ct=data)
        await state.set_state(CT.preview)
        await msg.answer("ℹ️ مدل زبانی تنظیم نشده؛ پست با متن خودتان و فایل‌های پیوست ساخته شد.")
        await show_preview(msg, state, app, bot)
        return
    status = await msg.answer("⏳ در حال تحلیل و نگارش… (ممکن است تا یک دقیقه طول بکشد)")
    try:
        async with ChatActionSender.typing(bot=bot, chat_id=msg.chat.id):
            ctx = await make_ctx(app, me, data)
            draft = await pl.Pipeline(app.llm, app.settings.max_input_chars).run(ctx, force=force, rounds=data.get("rounds", 0))
    except LLMError as e:
        await status.edit_text(f"❌ خطای مدل زبانی: {esc(str(e)[:200])}",
                               reply_markup=kb_rows([[("🔄 تلاش دوباره", "cn:r")], [("✖️ انصراف", "cn:x")]]))
        return
    except Exception:  # noqa: BLE001
        log.exception("generation failed")
        await status.edit_text("❌ خطای غیرمنتظره.", reply_markup=kb_rows([[("🔄 تلاش دوباره", "cn:r")], [("✖️ انصراف", "cn:x")]]))
        return
    try:
        await status.delete()
    except TelegramAPIError:
        pass
    if draft.questions:
        await state.set_state(CT.answer)
        qs = "\n".join(f"{fa_num(i)}. {esc(q)}" for i, q in enumerate(draft.questions, 1))
        await msg.answer(f"❓ چند نکته لازم است:\n\n{qs}\n\nپاسخ را متنی یا ویس بفرستید (یا ادامه بدهید).",
                         reply_markup=kb_rows([[("⏭ ادامه بدون پاسخ", "cn:q")], [("✖️ انصراف", "cn:x")]]))
        return
    data["draft"] = asdict(draft)
    await state.update_data(ct=data)
    await state.set_state(CT.preview)
    await show_preview(msg, state, app, bot)


async def preview_rows(app, data: dict) -> Rows:
    async with app.read() as s:
        targets = await audience.chats(s, "class", class_id=data["class"])
    mats = [Material.from_dict(x) for x in data["items"]]
    rows: Rows = []
    if targets:
        rows.append([(f"✅ ارسال به {fa_num(len(targets))} گروه", "cn:send")])
    if app.llm_ready:
        rows.append([("✏️ ویرایش با دستور", "cn:e"), ("🔄 بازنویسی", "cn:r")])
    if any(x.attachable for x in mats):
        rows.append([(f"📎 ضمیمه فایل‌ها/تصاویر: {'بله ✅' if data.get('attach', True) else 'خیر ❌'}", "cn:a")])
    rows.append([("✖️ انصراف", "cn:x")])
    return rows


async def show_preview(msg: Message, state: FSMContext, app, bot: Bot) -> None:
    data = (await state.get_data()).get("ct") or {}
    d = data["draft"]
    await msg.answer("👀 <b>پیش‌نمایش پست</b>:")
    await send_html(bot, msg.chat.id, d["html"])
    async with app.read() as s:
        targets = await audience.chats(s, "class", class_id=data["class"])
    info = ("🎯 مقصد: " + "، ".join(esc(c.title) for c in targets)) if targets else \
        "⚠️ هنوز گروهی به این کلاس متصل نیست؛ ربات را به گروه کلاس اضافه کنید و /link بزنید."
    warn = "\n🔒 توجه: نمرات برای همه‌ی اعضای گروه قابل مشاهده است." if data["kind"] == "grades" else ""
    await msg.answer(f"شماره/عنوان: <b>{fa_num(d.get('session') or '–')}</b> — {esc(d.get('title') or '')}\n{info}{warn}",
                     reply_markup=kb_rows(await preview_rows(app, data)))


async def send(call: CallbackQuery, state: FSMContext, app, me: User, bot: Bot, data: dict) -> None:
    if "draft" not in data:
        await safe_answer(call, "فرم منقضی شده.", alert=True)
        return
    async with app.read() as s:
        if not await access.can_act_on_class(s, me, data["class"], "content.post"):
            await safe_answer(call, "دسترسی ندارید.", alert=True)
            return
        targets = await audience.chats(s, "class", class_id=data["class"])
    if not targets:
        await safe_answer(call, "هیچ گروهی متصل نیست.", alert=True)
        return
    await safe_answer(call, "در حال ارسال…")
    d = data["draft"]
    mats = [Material.from_dict(x) for x in data["items"]]
    msg_ids = sorted({x.msg_id for x in mats if x.attachable})
    ok_titles, results = [], []
    for c in targets:
        try:
            await send_html(bot, c.tg_chat_id, d["html"])
            if data.get("attach", True):
                for mid in msg_ids:
                    await bot.copy_message(c.tg_chat_id, call.message.chat.id, mid)
            ok_titles.append(c.title)
            results.append(f"✅ {esc(c.title)}")
        except TelegramAPIError as e:
            results.append(f"❌ {esc(c.title)}: {esc(str(e)[:120])}")
    if ok_titles:
        files, total = {}, 0
        if data["kind"] == "lesson":
            for x in mats:
                if x.is_code and total < 200_000:
                    files[x.name] = x.text[:60_000]
                    total += len(files[x.name])
        a = d.get("analysis") or {}
        async with app.unit(me.id) as u:
            k = await u.s.get(Klass, data["class"])
            sess = await u.s.get(Session, data["session"]) if data.get("session") else None
            post = ContentPost(class_id=k.id, session_id=sess.id if sess else None, kind=data["kind"],
                               number=d.get("session"), title=(d.get("title") or "")[:300], summary=a.get("summary"),
                               html=d["html"], topics_new=[t.get("topic", "") for t in a.get("new_topics", []) or []
                                                           if isinstance(t, dict)],
                               topics_review=[str(t) for t in a.get("review_topics", []) or []][:30], files=files,
                               sent_to=ok_titles, author_id=me.id)
            u.s.add(post)
            if sess:
                sess.content_count = (sess.content_count or 0) + 1
                sess.locked = True
                sess.locked_at = utcnow()
            await u.s.flush()
            ev = await u.emit("content.posted", f"{KIND_LABELS[data['kind']]}: {post.title} ({k.code})",
                              class_id=k.id, session_id=sess.id if sess else None,
                              payload={"post": post.id, "kind": data["kind"], "groups": ok_titles})
            teacher = await audience.class_teacher(u.s, k.id)
            if teacher and teacher.id != me.id:
                await u.to_user(ev, teacher, f"📣 <b>محتوای جدید در کلاس شما ارسال شد</b>\n{cards.class_title(k)}\n"
                                             f"👤 ارسال‌کننده: {cards.name(me, with_role=True)}\n📝 {esc(post.title)}",
                                [[("📚 کلاس", f"cl:{k.id}")]], "teacher")
    await state.clear()
    await call.message.answer("📤 <b>نتیجه ارسال</b>\n" + "\n".join(results), reply_markup=kb_rows([screens.BACK_HOME]))
