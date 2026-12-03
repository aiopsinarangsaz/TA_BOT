"""Groups and channels: linking a chat to its purpose, and gathering reports written inside groups.

What the bot does with a group message depends on who wrote it:
- a staff member with an account: the request goes to the assistant and the answer opens in their
  private chat (nothing about it is shown to the group);
- anyone else (a student, a parent): the message is recorded as an event on the class and passed to
  the student's mentor (or the class mentors and head mentor) with buttons to act on it.
"""
from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, ChatMemberUpdated, Message
from sqlalchemy import select

from ...db.models import Chat, Klass, Team, User
from ...llm import tasks
from ...llm.router import LLMError
from ...services import access, audience, classes, prefs
from ...services.catalog import CHAT_PURPOSE_ICON, CHAT_PURPOSE_LABEL, HEAD, TEACHER
from ...ui import cards
from ...ui.fa import esc, normalize, utcnow
from .. import screens
from ..common import present, private_state, safe_answer
from ..kb import Rows, kb_rows

log = logging.getLogger("groups")
router = Router(name="groups")
GROUP = F.chat.type.in_({"group", "supergroup"})
LISTEN_WORDS = ("نمیام", "نمی‌آیم", "نمی آیم", "نمیاد", "نمی‌آید", "غیبت", "غایب", "دیر", "تاخیر", "تأخیر", "کنسل",
                "لغو", "مریض", "بیمار", "نمیتونم", "نمی‌تونم", "نمی‌توانم", "جابجا", "جابه‌جا")


# ------------------------------------------------------------------ who may link a chat, and to what
async def purposes_for(s, me: User) -> list[str]:
    if access.can(me, "chats.manage"):
        return ["class", "teachers", "mentor_team", "announcements", "management"]
    out = []
    if me.has(TEACHER, HEAD):
        out.append("class")
    if me.has(HEAD) and await access.head_team_ids(s, me):
        out.append("mentor_team")
    return out


async def chat_screen(app, me: User, chat_id: int):
    async with app.read() as s:
        c = await s.get(Chat, chat_id)
        if c is None:
            return "این گروه پیدا نشد.", [screens.BACK_HOME]
        allowed = await purposes_for(s, me)
        k = await s.get(Klass, c.class_id) if c.class_id else None
        t = await s.get(Team, c.team_id) if c.team_id else None
    if not allowed:
        return "⛔️ اجازه تنظیم گروه‌ها را ندارید.", [screens.BACK_HOME]
    status = {"linked": "✅ متصل", "pending": "⏳ منتظر تعیین کاربرد", "removed": "✂️ ربات از گروه خارج شده"}[c.status]
    lines = [f"🔗 <b>{esc(c.title)}</b> ({'کانال' if c.type == 'channel' else 'گروه'})", f"وضعیت: {status}"]
    if c.status == "linked":
        lines.append(f"کاربرد: {CHAT_PURPOSE_ICON.get(c.purpose, '')} {CHAT_PURPOSE_LABEL.get(c.purpose, c.purpose)}"
                     + (f" · {esc(k.title)}" if k else "") + (f" · {esc(t.name)}" if t else ""))
    lines.append("\nاین گروه برای چیست؟")
    rows: Rows = [[(f"{CHAT_PURPOSE_ICON.get(p, '')} {CHAT_PURPOSE_LABEL.get(p, p)}", f"gx:{c.id}:{p}")] for p in allowed]
    if c.status == "linked":
        rows.append([("✂️ قطع اتصال", f"gx:{c.id}:unlink")])
    rows.append(screens.BACK_HOME)
    return "\n".join(lines), rows


@router.callback_query(F.data.startswith("gp:"))
async def cb_chat(call: CallbackQuery, app, me: User | None):
    if me is None:
        await safe_answer(call)
        return
    await present(call, *await chat_screen(app, me, int(call.data.split(":")[1])))


@router.callback_query(F.data.startswith("gx:"))
async def cb_purpose(call: CallbackQuery, app, me: User | None):
    if me is None:
        await safe_answer(call)
        return
    _, cid, purpose = call.data.split(":")
    async with app.read() as s:
        allowed = await purposes_for(s, me)
    if purpose == "unlink":
        if not allowed:
            await safe_answer(call, "دسترسی ندارید.", alert=True)
            return
        await set_link(app, me, int(cid), None)
        await present(call, "✂️ اتصال این گروه قطع شد؛ دیگر پیامی به آن ارسال نمی‌شود.", [screens.BACK_HOME])
        return
    if purpose not in allowed:
        await safe_answer(call, "اجازه این نوع اتصال را ندارید.", alert=True)
        return
    if purpose == "class":
        await present(call, *await class_pick(app, me, int(cid), 0))
    elif purpose == "mentor_team":
        async with app.read() as s:
            q = select(Team).order_by(Team.name)
            if not access.can(me, "chats.manage"):
                q = q.where(Team.id.in_(await access.head_team_ids(s, me) or {-1}))
            teams = (await s.execute(q)).scalars().all()
        rows = [[(f"🤝 {t.name}", f"gt:{cid}:{t.id}")] for t in teams] or [[("ابتدا یک تیم بسازید", "f:newteam")]]
        rows.append(screens.BACK_HOME)
        await present(call, "این گروه، گروه کدام تیم منتورهاست؟", rows)
    else:
        await set_link(app, me, int(cid), purpose)
        await present(call, f"✅ گروه به‌عنوان «{CHAT_PURPOSE_LABEL[purpose]}» متصل شد.", [[("🔗 گروه‌ها", "ad:chats")], screens.BACK_HOME])


async def class_pick(app, me: User, cid: int, page: int):
    async with app.read() as s:
        ks = [k for k in await access.visible_classes(s, me, include_finished=False)
              if access.can(me, "chats.manage") or await access.can_act_on_class(s, me, k.id, "announce.class")]
        linked = {c.class_id for c in (await s.execute(select(Chat).where(Chat.status == "linked",
                                                                         Chat.purpose == "class"))).scalars()}
        chat = await s.get(Chat, cid)
    title = normalize(chat.title if chat else "")
    ks.sort(key=lambda k: (k.id in linked, -(normalize(k.code) in title or normalize(k.title) in title), k.title))
    per = 10
    rows: Rows = [[((("🔗 " if k.id in linked else "") + f"{k.title} ({k.code})")[:60], f"gc:{cid}:{k.id}")]
                  for k in ks[page * per:(page + 1) * per]]
    nav = []
    if page > 0:
        nav.append(("▶️ قبلی", f"gk:{cid}:{page - 1}"))
    if (page + 1) * per < len(ks):
        nav.append(("بعدی ◀️", f"gk:{cid}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append(screens.BACK_HOME)
    return "این گروه، گروه کدام کلاس است؟ (🔗 = کلاسی که گروه دارد)", rows


@router.callback_query(F.data.startswith("gk:"))
async def cb_class_page(call: CallbackQuery, app, me: User | None):
    if me is None:
        await safe_answer(call)
        return
    _, cid, page = call.data.split(":")
    await present(call, *await class_pick(app, me, int(cid), int(page)))


@router.callback_query(F.data.startswith("gc:"))
async def cb_class_link(call: CallbackQuery, app, me: User | None):
    if me is None:
        await safe_answer(call)
        return
    _, cid, kid = call.data.split(":")
    async with app.read() as s:
        ok = access.can(me, "chats.manage") or await access.can_act_on_class(s, me, int(kid), "announce.class")
    if not ok:
        await safe_answer(call, "این کلاس در حوزه شما نیست.", alert=True)
        return
    await set_link(app, me, int(cid), "class", class_id=int(kid))
    await present(call, "✅ گروه به کلاس متصل شد. از این به بعد اطلاعیه‌های این کلاس (لغو، جابجایی، جبرانی، تأخیر، "
                        "شروع و پایان دوره) در این گروه هم ارسال می‌شود.", [[("📚 کارت کلاس", f"cl:{kid}")], screens.BACK_HOME])


@router.callback_query(F.data.startswith("gt:"))
async def cb_team_link(call: CallbackQuery, app, me: User | None):
    if me is None:
        await safe_answer(call)
        return
    _, cid, tid = call.data.split(":")
    async with app.read() as s:
        ok = access.can(me, "chats.manage") or int(tid) in await access.head_team_ids(s, me)
    if not ok:
        await safe_answer(call, "این تیم در حوزه شما نیست.", alert=True)
        return
    await set_link(app, me, int(cid), "mentor_team", team_id=int(tid))
    await present(call, "✅ گروه به تیم منتورها متصل شد.", [screens.BACK_HOME])


async def set_link(app, me: User, chat_id: int, purpose: str | None, class_id: int | None = None,
                   team_id: int | None = None) -> None:
    async with app.unit(me.id, "manage") as u:
        c = await u.s.get(Chat, chat_id)
        if purpose is None:
            c.status = "pending"
            c.purpose = "unknown"
            c.class_id = c.team_id = None
            await u.emit("chat.unlinked", f"اتصال «{c.title}» قطع شد", payload={"chat": c.id})
            return
        c.purpose = purpose
        c.class_id = class_id
        c.team_id = team_id
        c.status = "linked"
        c.linked_at = utcnow()
        ev = await u.emit("chat.linked", f"«{c.title}» به‌عنوان {CHAT_PURPOSE_LABEL.get(purpose, purpose)} متصل شد",
                          class_id=class_id, payload={"chat": c.id, "purpose": purpose, "team": team_id})
        hello = {"class": "👋 سلام! از این به بعد اطلاعیه‌های کلاس (زمان جلسات، لغو، جبرانی، تأخیر) را اینجا می‌گذارم.",
                 "teachers": "👋 سلام! اطلاعیه‌های مربوط به اساتید اینجا ارسال می‌شود.",
                 "mentor_team": "👋 سلام! هماهنگی‌ها و اطلاعیه‌های تیم منتورها اینجا ارسال می‌شود.",
                 "announcements": "📢 کانال رسمی اطلاع‌رسانی متصل شد.",
                 "management": "🧭 گروه مدیریت متصل شد؛ پرونده‌ها، مغایرت‌ها و گزارش روزانه اینجا می‌آید."}[purpose]
        if purpose == "class" and class_id:
            k = await u.s.get(Klass, class_id)
            teacher = await audience.class_teacher(u.s, k.id)
            prog = await classes.progress(u.s, k)
            hello += "\n\n" + cards.public_class_card(k, teacher, prog.get("total"))
        await u.to_chat(ev, c, hello)


# ------------------------------------------------------------------ bot added / removed
@router.my_chat_member()
async def on_my_member(upd: ChatMemberUpdated, app, me: User | None, bot: Bot):
    chat = upd.chat
    if chat.type == "private":
        return
    new = upd.new_chat_member.status
    async with app.unit(me.id if me else None, "group") as u:
        c = (await u.s.execute(select(Chat).where(Chat.tg_chat_id == chat.id))).scalar_one_or_none()
        if new in ("left", "kicked"):
            if c is not None and c.status != "removed":
                c.status = "removed"
                ev = await u.emit("chat.unlinked", f"ربات از «{c.title}» خارج شد", class_id=c.class_id,
                                  payload={"chat": c.id, "by": upd.from_user.id})
                await u.to_users(ev, await audience.managers(u.s),
                                 f"✂️ ربات از «{esc(c.title)}» حذف شد ({CHAT_PURPOSE_LABEL.get(c.purpose, '')}). "
                                 "اطلاعیه‌های این گروه دیگر ارسال نمی‌شود.", None, "managers")
            return
        if new not in ("member", "administrator"):
            return
        if c is None:
            c = Chat(tg_chat_id=chat.id, title=chat.title or "", type=chat.type, added_by=me.id if me else None)
            u.s.add(c)
            await u.s.flush()
        else:
            c.title = chat.title or c.title
            if c.status == "removed":
                c.status = "pending" if c.purpose == "unknown" else "linked"
        cid = c.id
        known = me is not None and bool(await purposes_for(u.s, me))
        if not known:
            ev = await u.emit("group.report", f"ربات به «{c.title}» اضافه شد توسط کاربر ناشناس",
                              payload={"chat": c.id, "tg_user": upd.from_user.id, "name": upd.from_user.full_name})
            await u.to_users(ev, await audience.managers(u.s),
                             f"➕ ربات به «{esc(c.title)}» اضافه شد (توسط {esc(upd.from_user.full_name)} که حساب کادر ندارد).\n"
                             "اگر این گروه مربوط به آکادمی است، کاربردش را تعیین کنید.", [[("🔗 تنظیم گروه", f"gp:{c.id}")]],
                             "managers")
    if me is not None and known:
        text, rows = await chat_screen(app, me, cid)
        try:
            await bot.send_message(me.tg_id, "➕ ربات به یک گروه/کانال اضافه شد.\n" + text, reply_markup=kb_rows(rows))
        except (TelegramForbiddenError, TelegramBadRequest):
            pass


@router.message(Command("link"), GROUP)
async def cmd_link(m: Message, app, me: User | None, bot: Bot):
    if me is None:
        await m.reply("فقط کادر آکادمی می‌تواند گروه را متصل کند.")
        return
    async with app.unit(me.id, "group") as u:
        c = (await u.s.execute(select(Chat).where(Chat.tg_chat_id == m.chat.id))).scalar_one_or_none()
        if c is None:
            c = Chat(tg_chat_id=m.chat.id, title=m.chat.title or "", type=m.chat.type, added_by=me.id)
            u.s.add(c)
            await u.s.flush()
        cid = c.id
    text, rows = await chat_screen(app, me, cid)
    try:
        await bot.send_message(me.tg_id, text, reply_markup=kb_rows(rows))
        await m.reply("✅ تنظیمات این گروه را در گفتگوی خصوصی برایتان فرستادم.")
    except (TelegramForbiddenError, TelegramBadRequest):
        await m.reply("اول ربات را در گفتگوی خصوصی استارت کنید، بعد دوباره /link بزنید.")


# ------------------------------------------------------------------ messages inside groups
def _addressed(m: Message, bot_username: str) -> bool:
    text = m.text or m.caption or ""
    if bot_username and f"@{bot_username.lower()}" in text.lower():
        return True
    if m.reply_to_message and m.reply_to_message.from_user and m.reply_to_message.from_user.is_bot \
            and m.reply_to_message.from_user.username and m.reply_to_message.from_user.username.lower() == bot_username.lower():
        return True
    return False


def _strip(text: str, bot_username: str) -> str:
    t = text or ""
    if bot_username:
        t = t.replace(f"@{bot_username}", "").replace(f"@{bot_username.lower()}", "")
    if t.startswith("/report"):
        t = t.split(None, 1)[1] if len(t.split(None, 1)) > 1 else ""
    return t.strip()


@router.message(GROUP, F.text | F.caption)
async def on_group_message(m: Message, state: FSMContext, app, me: User | None, bot: Bot):
    if m.from_user is None or m.from_user.is_bot:
        return
    text = m.text or m.caption or ""
    explicit = text.startswith("/report") or _addressed(m, app.bot_username)
    async with app.read() as s:
        c = (await s.execute(select(Chat).where(Chat.tg_chat_id == m.chat.id, Chat.status == "linked"))).scalar_one_or_none()
        listen = bool(await prefs.get(s, "group_listen"))
    if c is None:
        if explicit:
            await m.reply("این گروه هنوز به ربات متصل نشده. یکی از کادر آکادمی /link بزند.")
        return
    body = _strip(text, app.bot_username)
    if me is not None:
        if not explicit or not body:
            return
        # staff: handle privately, as if they had written to the bot directly
        from .assistant_h import handle
        try:
            dm = await bot.send_message(me.tg_id, f"📡 از گروه «{esc(c.title)}»:\n<i>{esc(body[:500])}</i>")
        except (TelegramForbiddenError, TelegramBadRequest):
            await m.reply("برای این کار اول ربات را در گفتگوی خصوصی استارت کنید.")
            return
        await handle(app, me, bot, private_state(state, bot, me.tg_id), dm, body)
        await m.reply("✅ در گفتگوی خصوصی ادامه می‌دهیم.")
        return
    if c.purpose != "class" or not c.class_id:
        if explicit:
            await m.reply("این گروه برای گزارش دانشجوها نیست.")
        return
    if not explicit:
        if not listen or not any(normalize(w) in normalize(body) for w in LISTEN_WORDS):
            return
    if not body:
        return
    await outsider_report(app, bot, m, c, body, explicit)


async def outsider_report(app, bot: Bot, m: Message, c: Chat, body: str, explicit: bool) -> None:
    """A student or parent wrote in the class group: record it and pass it to the right mentor."""
    sender = m.from_user.full_name
    async with app.read() as s:
        k = await s.get(Klass, c.class_id)
        rows = await audience.active_enrollments(s, k.id)
    names = [st.full_name for _, st in rows]
    info = {"kind": "other", "student": None, "summary": "", "minutes": None, "when_text": None, "needs_staff": True}
    if app.llm_ready:
        try:
            info = await tasks.classify_group_message(app.llm, body, sender=sender, class_title=k.title, students=names)
        except (LLMError, ValueError) as e:
            log.warning("group classify failed: %s", e)
    if not explicit and not info.get("needs_staff"):
        return
    # match the student: model answer, else the Telegram name against the class list
    st_row = next(((e, st) for e, st in rows if info.get("student") and st.full_name == info["student"]), None)
    if st_row is None:
        sn = normalize(sender)
        cand = [(e, st) for e, st in rows if normalize(st.full_name) in sn or sn in normalize(st.full_name)
                or (sn.split() and sn.split()[0] in normalize(st.full_name).split())]
        st_row = cand[0] if len(cand) == 1 else None
    if st_row is None and len(rows) == 1:
        st_row = rows[0]
    async with app.unit(None, "group") as u:
        e, st = st_row if st_row else (None, None)
        kind_fa = {"absence": "اطلاع غیبت", "late": "اطلاع تأخیر", "cancel_request": "درخواست لغو",
                   "reschedule_request": "درخواست جابجایی", "question": "سؤال", "complaint": "شکایت/نارضایتی",
                   "other": "پیام"}[info["kind"]]
        ev = await u.emit("group.report", f"{kind_fa} در گروه {k.code} از {sender}" + (f" (دانشجو: {st.full_name})" if st else ""),
                          class_id=k.id, student_id=st.id if st else None,
                          payload={"chat": c.id, "tg_user": m.from_user.id, "tg_name": sender, "text": body[:1000],
                                   "kind": info["kind"], "summary": info.get("summary"), "minutes": info.get("minutes"),
                                   "when": info.get("when_text"), "message_id": m.message_id})
        text = (f"📡 <b>{kind_fa} در گروه کلاس</b>\n{cards.class_title(k)}\n👤 فرستنده: {esc(sender)}"
                + (f" · 🎓 {cards.name(st)}" if st else " · (دانشجو شناسایی نشد)") + f"\n\n«{esc(body[:800])}»")
        if info.get("summary"):
            text += f"\n\n🤖 {esc(info['summary'])}"
        buttons: Rows = []
        if e is not None and info["kind"] in ("absence", "late"):
            kk = "absent" if info["kind"] == "absence" else "late"
            buttons.append([("📨 ثبت اطلاع " + ("غیبت" if kk == "absent" else "تأخیر"), f"f:prenotify:e={e.id}.{k.category[0]},k={kk}")])
        if info["kind"] == "cancel_request":
            buttons.append([("❌ ثبت لغو جلسه", f"f:cancel:c={k.id}")])
        if info["kind"] == "reschedule_request":
            buttons.append([("🔀 جابجایی جلسه", f"f:resched:c={k.id}")])
        buttons.append([("📚 کلاس", f"cl:{k.id}")] + ([("🎓 دانشجو", f"st:{st.id}")] if st else []))
        targets: list[User] = []
        if st is not None:
            mentor = await audience.student_mentor(u.s, k.id, st.id)
            if mentor:
                targets.append(mentor)
        if not targets:
            targets = await audience.class_mentors(u.s, k.id)
        if not targets:
            targets = await audience.class_heads(u.s, k)
        await u.to_users(ev, targets, text, buttons, "mentor")
        if info["kind"] in ("cancel_request", "complaint"):
            await u.to_users(ev, await audience.class_heads(u.s, k), text, buttons, "head")
        if not targets:
            await u.to_chats(ev, await audience.chats(u.s, "management"), text, buttons)
        n_targets = len(targets)
    if explicit:
        await m.reply("✅ پیام شما به " + ("منتور" if n_targets else "مسئولان آکادمی") + " رسید. ممنون 🙏")

