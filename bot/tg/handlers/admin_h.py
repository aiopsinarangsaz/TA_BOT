"""Management panel: class import (CSV/Excel), classes, staff and teams, groups, settings, system status."""
from __future__ import annotations

import io
import logging

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy import func, select

from ...db.models import Chat, ImportBatch, Klass, Notification, Team, User
from ...ingest import classes_csv
from ...services import access, importer, prefs, users
from ...services.catalog import (ADMIN, CATEGORY_LABEL, CHAT_PURPOSE_ICON, CHAT_PURPOSE_LABEL, ROLE_ICON, ROLE_LABEL, ROLES,
                                 roles_label)
from ...ui import cards
from ...ui.fa import esc, fa_num, jdate, jdt, utcnow
from .. import screens
from ..common import present, safe_answer
from ..kb import not_command
from ..kb import Rows, kb_rows

log = logging.getLogger("admin")
router = Router(name="admin")
MAX_IMPORT = 5 * 1024 * 1024


class Imp(StatesGroup):
    wait_file = State()


def invite_link(app, code: str | None) -> str:
    if not code:
        return "—"
    if app.bot_username:
        return f"https://t.me/{app.bot_username}?start=inv_{code}"
    return f"/start inv_{code}"


@router.callback_query(F.data.startswith("ad:"))
async def cb_admin(call: CallbackQuery, state: FSMContext, app, me: User | None, bot: Bot):
    if me is None:
        await safe_answer(call, "ابتدا /start بزنید.", alert=True)
        return
    p = call.data.split(":")
    what = p[1]
    need = {"cls": "class.manage", "imp": "class.import", "imps": "class.import", "ia": "class.import",
            "id": "class.import", "ip": "class.import", "people": "users.manage", "ul": "users.manage",
            "inv": "users.manage", "roles": "users.manage", "rt": "users.manage", "team": "users.manage",
            "ts": "users.manage", "act": "users.manage", "teams": "users.manage", "chats": "chats.manage",
            "set": "settings", "pt": "settings", "pc": "settings"}.get(what, "settings")
    if not access.can(me, need):
        await safe_answer(call, "دسترسی ندارید.", alert=True)
        return
    if what == "cls":
        await present(call, *classes_menu())
    elif what == "imp":
        await state.set_state(Imp.wait_file)
        await present(call, IMPORT_HELP, [[("✖️ انصراف", "m:home")]])
    elif what == "imps":
        await present(call, *await imports_screen(app))
    elif what == "ip":
        await present(call, *await import_preview(app, int(p[2]), full=True))
    elif what == "ia":
        await apply_import(call, app, me, int(p[2]), notify=p[3] == "n")
    elif what == "id":
        async with app.sessionmaker() as s:
            b = await s.get(ImportBatch, int(p[2]))
            if b and b.status == "preview":
                b.status = "discarded"
                await s.commit()
        await present(call, "🗑 پیش‌نمایش کنار گذاشته شد؛ چیزی ثبت نشد.", [[("⬅️ مدیریت کلاس‌ها", "ad:cls")], screens.BACK_HOME])
    elif what == "people":
        await present(call, *await people_menu(app))
    elif what == "ul":
        await present(call, *await users_list(app, p[2], int(p[3]) if len(p) > 3 else 0))
    elif what == "inv":
        await new_invite(call, app, me, int(p[2]))
    elif what == "roles":
        await present(call, *await roles_screen(app, me, int(p[2])))
    elif what == "rt":
        await toggle_role(call, app, me, int(p[2]), p[3])
    elif what == "team":
        await present(call, *await team_pick(app, int(p[2])))
    elif what == "ts":
        async with app.unit(me.id, "manage") as u:
            user = await u.s.get(User, int(p[2]))
            team = await u.s.get(Team, int(p[3])) if p[3] != "0" else None
            await users.set_team(u, user, team)
        await present(call, *await screens.user_screen(app, me, int(p[2])))
    elif what == "act":
        async with app.unit(me.id, "manage") as u:
            user = await u.s.get(User, int(p[2]))
            if user.id == me.id:
                await safe_answer(call, "نمی‌توانید حساب خودتان را غیرفعال کنید.", alert=True)
                return
            await users.set_active(u, user, not user.active)
        await present(call, *await screens.user_screen(app, me, int(p[2])))
    elif what == "teams":
        await present(call, *await teams_screen(app))
    elif what == "chats":
        await present(call, *await chats_screen(app))
    elif what == "set":
        await present(call, *await settings_screen(app))
    elif what == "pt":
        async with app.unit(me.id, "manage") as u:
            cur = await prefs.get(u.s, p[2])
            await prefs.put(u.s, p[2], not bool(cur))
            await u.emit("settings.changed", f"تنظیم «{prefs.LABELS.get(p[2], p[2])}»: {'روشن' if not cur else 'خاموش'}",
                         payload={"key": p[2], "value": not bool(cur)})
        await present(call, *await settings_screen(app))
    elif what == "pc":
        async with app.unit(me.id, "manage") as u:
            await prefs.put(u.s, p[2], p[3])
            await u.emit("settings.changed", f"تنظیم «{prefs.LABELS.get(p[2], p[2])}»: {p[3]}",
                         payload={"key": p[2], "value": p[3]})
        await present(call, *await settings_screen(app))
    else:
        await safe_answer(call)


# ------------------------------------------------------------------ classes
def classes_menu():
    rows: Rows = [[("📥 ورود کلاس‌ها از CSV/اکسل", "ad:imp")],
                  [("🆕 کلاس جدید", "f:newclass"), ("✏️ ویرایش کلاس", "f:editclass")],
                  [("🔄 تغییر مدرس", "f:chteacher"), ("🤝 منتور کلاس", "f:classmentor")],
                  [("🧾 ثبت‌نام دانشجو", "f:enroll"), ("🔄 تغییر منتور دانشجو", "f:chmentor")],
                  [("🏖 تعطیلی", "f:holiday"), ("🗂 ورودهای قبلی", "ad:imps")],
                  screens.BACK_HOME]
    return ("🏫 <b>مدیریت کلاس‌ها</b>\nفایل کلاس‌ها را می‌توانید به هر شکلی بفرستید؛ اگر ستون‌ها مرتب نبود، "
            "ربات با مدل زبانی اطلاعات هر کلاس را استخراج می‌کند و قبل از ثبت، پیش‌نمایش می‌دهد."), rows


IMPORT_HELP = ("📥 <b>ورود کلاس‌ها از فایل</b>\n\nفایل CSV یا Excel (xlsx) را همین‌جا بفرستید.\n"
               "ستون‌های رایج شناخته می‌شوند: کد کلاس، عنوان/دوره، ترم، نوع (خصوصی/نیمه‌خصوصی/گروهی)، "
               "حضوری/آنلاین، روزها، ساعت، مدت، تاریخ شروع (شمسی)، تعداد جلسات، مدرس، منتور، دانشجو.\n"
               "اگر فایل نامرتب بود، ربات ردیف‌ها را با مدل زبانی می‌خواند. قبل از ثبت، همه‌چیز را می‌بینید.")


@router.message(Imp.wait_file, F.document)
async def on_import_file(m: Message, state: FSMContext, app, me: User | None, bot: Bot):
    if me is None or not access.can(me, "class.import"):
        return
    doc = m.document
    name = doc.file_name or "classes.csv"
    if not name.lower().endswith((".csv", ".xlsx", ".tsv", ".txt")):
        await m.answer("⚠️ فقط CSV یا Excel (xlsx) پشتیبانی می‌شود.")
        return
    if (doc.file_size or 0) > MAX_IMPORT:
        await m.answer("⚠️ فایل بیشتر از ۵ مگابایت است.")
        return
    wait = await m.answer("⏳ در حال خواندن فایل…")
    f = await bot.get_file(doc.file_id)
    buf = io.BytesIO()
    await bot.download_file(f.file_path, buf)
    try:
        parsed = await classes_csv.parse_file(buf.getvalue(), name, app.llm if app.llm_ready else None)
    except Exception as e:  # noqa: BLE001
        log.exception("import parse failed")
        await wait.edit_text(f"❌ خواندن فایل ممکن نشد: {esc(type(e).__name__)}")
        return
    await state.clear()
    if not parsed["rows"]:
        msg = "⚠️ هیچ کلاسی در فایل پیدا نشد."
        if parsed.get("llm_error"):
            msg += f"\n{esc(parsed['llm_error'])}"
        await wait.edit_text(msg)
        return
    async with app.sessionmaker() as s:
        b = ImportBatch(filename=name, method=parsed["method"], rows=[classes_csv.jsonable(r) for r in parsed["rows"]],
                        problems=parsed["problems"], created_by=me.id,
                        stats={"llm_error": parsed.get("llm_error")} if parsed.get("llm_error") else {})
        s.add(b)
        await s.commit()
        bid = b.id
    text, rows = await import_preview(app, bid)
    await wait.edit_text(text, reply_markup=kb_rows(rows))


@router.message(Imp.wait_file, not_command)
async def on_import_other(m: Message):
    await m.answer("لطفاً فایل CSV یا Excel را بفرستید، یا /cancel بزنید.")


async def import_preview(app, bid: int, full: bool = False):
    async with app.read() as s:
        b = await s.get(ImportBatch, bid)
        diff = await classes_csv.diff_with_db(s, b.rows)
    method = {"structured": "ستون‌های استاندارد", "llm": "استخراج با مدل زبانی", "mixed": "ستون‌ها + مدل زبانی"}[b.method]
    lines = [f"📥 <b>پیش‌نمایش ورود</b> «{esc(b.filename)}»", f"روش خواندن: {method}",
             f"🆕 کلاس جدید: {fa_num(len(diff['new']))} · ✏️ تغییر: {fa_num(len(diff['changed']))} · "
             f"= بدون تغییر: {fa_num(len(diff['same']))}", cards.LINE]
    limit = 40 if full else 12
    for r in b.rows[:limit]:
        days = cards.weekdays_text(r.get("weekdays"))
        staff = []
        if r.get("teacher"):
            staff.append(f"👨‍🏫 {esc(r['teacher'])}")
        if r.get("mentor"):
            staff.append(f"🤝 {esc(r['mentor'])}")
        st_n = len(r.get("students") or [])
        flag = "🆕" if r["code"] in diff["new"] else "✏️" if any(c == r["code"] for c, _ in diff["changed"]) else "="
        conf = f" · اطمینان {fa_num(round(r['confidence'] * 100))}٪" if isinstance(r.get("confidence"), (int, float)) else ""
        if not r.get("title"):
            conf += " · ⛔ بدون عنوان، ثبت نمی‌شود"
        elif not classes_csv.is_complete(classes_csv.from_json(r)):
            conf += " · ⚠️ ناقص: جلسه‌ای ساخته نمی‌شود تا با «ویرایش کلاس» کامل شود"
        lines.append(f"{flag} <b>{esc(r.get('title') or '?')}</b> ({esc(r['code'])}) · {CATEGORY_LABEL.get(r.get('category'), '؟')}"
                     f" · {days} {fa_num(r.get('start_time') or '')} · {fa_num(r.get('planned_sessions') or '؟')} جلسه"
                     + (f" · شروع {jdate(classes_csv.from_json(r)['start_date'], with_weekday=False)}" if r.get("start_date") else "")
                     + (f"\n   {' · '.join(staff)}" if staff else "") + (f" · 🎓 {fa_num(st_n)}" if st_n else "") + conf)
    if len(b.rows) > limit:
        lines.append(f"… و {fa_num(len(b.rows) - limit)} کلاس دیگر")
    if diff["changed"]:
        lines.append(cards.LINE)
        lines.append("<b>تغییرات</b>: " + "؛ ".join(f"{esc(c)}: {', '.join(d)}" for c, d in diff["changed"][:8]))
    if b.problems:
        lines.append(cards.LINE)
        lines.append(f"⚠️ <b>نکات ({fa_num(len(b.problems))})</b>")
        lines += [f"• {esc(p)}" for p in b.problems[:(20 if full else 6)]]
    if (b.stats or {}).get("llm_error"):
        lines.append(f"⚠️ مدل زبانی: {esc(b.stats['llm_error'])[:200]}")
    rows: Rows = []
    if b.status == "preview":
        rows.append([("✅ ثبت + اطلاع‌رسانی به کادر و گروه‌ها", f"ad:ia:{bid}:n")])
        rows.append([("✅ ثبت بی‌صدا (بدون اعلان)", f"ad:ia:{bid}:q")])
        if not full and (len(b.rows) > limit or len(b.problems) > 6):
            rows.append([("🔍 جزئیات بیشتر", f"ad:ip:{bid}")])
        rows.append([("🗑 کنار گذاشتن", f"ad:id:{bid}")])
    else:
        lines.append(f"\nوضعیت: {'ثبت شده' if b.status == 'applied' else 'کنار گذاشته شده'}")
    rows.append([("⬅️ مدیریت کلاس‌ها", "ad:cls")])
    return "\n".join(lines)[:4000], rows


async def apply_import(call: CallbackQuery, app, me: User, bid: int, notify: bool) -> None:
    async with app.read() as s:
        b = await s.get(ImportBatch, bid)
        if b is None or b.status != "preview":
            await safe_answer(call, "این ورود قبلاً ثبت یا کنار گذاشته شده است.", alert=True)
            return
    await safe_answer(call, "⏳ در حال ثبت…")
    async with app.unit(me.id, "import") as u:
        b = await u.s.get(ImportBatch, bid)
        stats = await importer.apply(u, b, notify)
    lines = ["✅ <b>ورود انجام شد</b>", f"🆕 کلاس جدید: {fa_num(stats['created'])} · ✏️ به‌روزرسانی: {fa_num(stats['updated'])}"
             f" · = بدون تغییر: {fa_num(stats['unchanged'])}", f"🎓 ثبت‌نام تازه: {fa_num(stats['students'])}"]
    if stats["skipped"]:
        lines.append(f"⛔ ردیف بدون عنوان (ثبت نشد): {fa_num(stats['skipped'])}")
    if stats["new_users"]:
        lines.append(cards.LINE)
        lines.append("👤 <b>حساب‌های تازه</b> (لینک دعوت را برای هر نفر بفرستید):")
        for x in stats["new_users"]:
            lines.append(f"• {esc(x['name'])} ({roles_label(x['roles'])}): {invite_link(app, x['invite'])}")
    if not notify:
        lines.append("\n<i>اعلانی ارسال نشد.</i>")
    await present(call, "\n".join(lines)[:4000], [[("📚 کلاس‌ها", "m:cls"), ("⬅️ مدیریت کلاس‌ها", "ad:cls")]])


async def imports_screen(app):
    async with app.read() as s:
        bs = (await s.execute(select(ImportBatch).order_by(ImportBatch.id.desc()).limit(10))).scalars().all()
    lines = ["🗂 <b>ورودهای اخیر</b>"]
    rows: Rows = []
    for b in bs:
        st = {"preview": "⏳ پیش‌نمایش", "applied": "✅ ثبت‌شده", "discarded": "🗑 کنار گذاشته"}[b.status]
        lines.append(f"• {jdt(b.created_at, with_weekday=False)} · {esc(b.filename)} · {fa_num(len(b.rows))} ردیف · {st}")
        rows.append([(f"{b.filename} ({st})"[:60], f"ad:ip:{b.id}")])
    if not bs:
        lines.append("هنوز فایلی وارد نشده.")
    rows.append([("⬅️ مدیریت کلاس‌ها", "ad:cls")])
    return "\n".join(lines), rows


# ------------------------------------------------------------------ people
async def people_menu(app):
    async with app.read() as s:
        all_users = (await s.execute(select(User))).scalars().all()
    counts = {r: sum(1 for u in all_users if r in (u.roles or []) and u.active) for r in ROLES}
    unlinked = sum(1 for u in all_users if u.active and not u.tg_id)
    lines = ["👤 <b>کادر و تیم‌ها</b>"]
    lines.append(" · ".join(f"{ROLE_ICON.get(r, '')} {ROLE_LABEL[r]} {fa_num(counts[r])}" for r in ROLES))
    if unlinked:
        lines.append(f"🔗 {fa_num(unlinked)} نفر هنوز وارد ربات نشده‌اند (لینک دعوت را برایشان بفرستید).")
    rows: Rows = [[("➕ افزودن عضو و لینک دعوت", "f:newuser")]]
    rows += [[(f"{ROLE_ICON.get(r, '')} {ROLE_LABEL[r]}", f"ad:ul:{r}:0") for r in ROLES[i:i + 3]] for i in range(0, len(ROLES), 3)]
    rows.append([("🔗 وارد‌نشده‌ها", "ad:ul:unlinked:0"), ("⛔️ غیرفعال‌ها", "ad:ul:inactive:0")])
    rows.append([("🤝 تیم‌ها", "ad:teams"), ("➕ تیم جدید", "f:newteam")])
    rows.append(screens.BACK_HOME)
    return "\n".join(lines), rows


async def users_list(app, role: str, page: int):
    async with app.read() as s:
        q = select(User).order_by(User.full_name)
        all_users = (await s.execute(q)).scalars().all()
    if role == "unlinked":
        us = [u for u in all_users if u.active and not u.tg_id]
        title = "🔗 وارد‌نشده‌ها"
    elif role == "inactive":
        us = [u for u in all_users if not u.active]
        title = "⛔️ غیرفعال‌ها"
    else:
        us = [u for u in all_users if role in (u.roles or []) and u.active]
        title = f"{ROLE_ICON.get(role, '')} {ROLE_LABEL.get(role, role)}"
    per = 12
    chunk = us[page * per:(page + 1) * per]
    rows: Rows = [[(f"{'🟢' if u.tg_id else '⚪️'} {u.full_name}"[:60], f"us:{u.id}")] for u in chunk]
    nav = []
    if page > 0:
        nav.append(("▶️ قبلی", f"ad:ul:{role}:{page - 1}"))
    if (page + 1) * per < len(us):
        nav.append(("بعدی ◀️", f"ad:ul:{role}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([("⬅️ کادر", "ad:people"), *screens.BACK_HOME])
    return f"{title} ({fa_num(len(us))})\n🟢 وارد ربات شده · ⚪️ هنوز وارد نشده", rows


async def new_invite(call: CallbackQuery, app, me: User, uid: int) -> None:
    async with app.unit(me.id, "manage") as u:
        user = await u.s.get(User, uid)
        code = users.new_invite(user)
        await u.emit("user.updated", f"لینک دعوت جدید برای {user.full_name}", subject_user_id=user.id,
                     payload={"invite": True})
        name = user.full_name
        linked = bool(user.tg_id)
    note = "\n⚠️ این فرد الان به تلگرام وصل است؛ با این لینک، حساب به تلگرام جدید منتقل می‌شود." if linked else ""
    await present(call, f"🔗 لینک دعوت <b>{esc(name)}</b> (۱۴ روز اعتبار):\n<code>{invite_link(app, code)}</code>{note}\n\n"
                        "این لینک را فقط برای خود او بفرستید.", [[("👤 حساب", f"us:{uid}")], screens.BACK_HOME])


async def roles_screen(app, me: User, uid: int):
    async with app.read() as s:
        user = await s.get(User, uid)
    rows: Rows = []
    for r in ROLES:
        if r == ADMIN and not me.has(ADMIN):
            continue
        on = r in (user.roles or [])
        rows.append([(f"{'✅' if on else '⬜️'} {ROLE_ICON.get(r, '')} {ROLE_LABEL[r]}", f"ad:rt:{uid}:{r}")])
    rows.append([("⬅️ حساب", f"us:{uid}")])
    return f"🎭 نقش‌های <b>{esc(user.full_name)}</b>\nروی هر نقش بزنید تا اضافه/حذف شود.", rows


async def toggle_role(call: CallbackQuery, app, me: User, uid: int, role: str) -> None:
    if role not in ROLES or (role == ADMIN and not me.has(ADMIN)):
        await safe_answer(call, "مجاز نیست.", alert=True)
        return
    async with app.unit(me.id, "manage") as u:
        user = await u.s.get(User, uid)
        roles = list(user.roles or [])
        if role in roles:
            if user.id == me.id and role == ADMIN:
                await safe_answer(call, "نقش مدیر خودتان را نمی‌توانید بردارید.", alert=True)
                return
            roles.remove(role)
        else:
            roles.append(role)
        await users.set_roles(u, user, roles)
    await present(call, *await roles_screen(app, me, uid))


async def team_pick(app, uid: int):
    async with app.read() as s:
        user = await s.get(User, uid)
        teams = (await s.execute(select(Team).order_by(Team.name))).scalars().all()
    rows: Rows = [[(("✅ " if user.team_id == t.id else "") + f"🤝 {t.name}", f"ad:ts:{uid}:{t.id}")] for t in teams]
    rows.append([("بدون تیم", f"ad:ts:{uid}:0"), ("➕ تیم جدید", "f:newteam")])
    rows.append([("⬅️ حساب", f"us:{uid}")])
    return f"🤝 تیم <b>{esc(user.full_name)}</b>:", rows


async def teams_screen(app):
    async with app.read() as s:
        teams = (await s.execute(select(Team).order_by(Team.name))).scalars().all()
        lines = ["🤝 <b>تیم‌های منتورها</b>"]
        for t in teams:
            head = await s.get(User, t.head_id) if t.head_id else None
            n = (await s.execute(select(func.count(User.id)).where(User.team_id == t.id, User.active.is_(True)))).scalar()
            groups = (await s.execute(select(func.count(Chat.id)).where(Chat.team_id == t.id, Chat.status == "linked"))).scalar()
            lines.append(f"• <b>{esc(t.name)}</b> · سرگروه: {cards.name(head)} · اعضا {fa_num(n)} · گروه {fa_num(groups)}")
    if not teams:
        lines.append("هنوز تیمی ساخته نشده.")
    return "\n".join(lines), [[("➕ تیم جدید", "f:newteam")], [("⬅️ کادر", "ad:people"), *screens.BACK_HOME]]


# ------------------------------------------------------------------ groups and channels
async def chats_screen(app):
    async with app.read() as s:
        chats = (await s.execute(select(Chat).where(Chat.status != "removed").order_by(Chat.purpose, Chat.title))).scalars().all()
        lines = ["🔗 <b>گروه‌ها و کانال‌ها</b>",
                 "دکمه «➕ ساخت یا افزودن گروه» یا «📢 … کانال» را بزنید: تلگرام می‌گذارد گروه/کانال تازه بسازید یا "
                 "یکی را انتخاب کنید و ربات خودش با دسترسی لازم اضافه می‌شود. بعد ربات در پیوی می‌پرسد این گروه برای "
                 "چیست (یا داخل گروه /link بزنید).", cards.LINE]
        rows: Rows = []
        for c in chats:
            extra = ""
            if c.class_id:
                k = await s.get(Klass, c.class_id)
                extra = f" · {esc(k.title)}" if k else ""
            elif c.team_id:
                t = await s.get(Team, c.team_id)
                extra = f" · {esc(t.name)}" if t else ""
            st = "✅" if c.status == "linked" else "⏳"
            lines.append(f"{st} {CHAT_PURPOSE_ICON.get(c.purpose, '')} {esc(c.title)} — {CHAT_PURPOSE_LABEL.get(c.purpose, c.purpose)}{extra}")
            rows.append([(f"{st} {c.title}"[:60], f"gp:{c.id}")])
        failed = (await s.execute(select(func.count(Notification.id)).where(Notification.status == "failed",
                                                                            Notification.target_kind == "chat"))).scalar()
    if not chats:
        lines.append("هنوز گروهی اضافه نشده.")
    if failed:
        lines.append(f"\n⚠️ {fa_num(failed)} پیام به گروه‌ها ناموفق بوده (معمولاً ربات از گروه حذف شده یا اجازه ارسال ندارد).")
    rows = rows[:30]
    if app.bot_username:
        rights = "post_messages+edit_messages+delete_messages+pin_messages+invite_users"
        rows.append([("➕ ساخت یا افزودن گروه", f"url:https://t.me/{app.bot_username}?startgroup=link&admin=invite_users+pin_messages")])
        rows.append([("📢 ساخت یا افزودن کانال", f"url:https://t.me/{app.bot_username}?startchannel=link&admin={rights}")])
    rows.append(screens.BACK_HOME)
    return "\n".join(lines), rows


# ------------------------------------------------------------------ settings and status
async def settings_screen(app):
    async with app.read() as s:
        vals = await prefs.all_values(s)
        pending = (await s.execute(select(func.count(Notification.id)).where(Notification.status == "pending"))).scalar()
        failed = (await s.execute(select(func.count(Notification.id)).where(Notification.status == "failed"))).scalar()
        no_acc = (await s.execute(select(func.count(Notification.id)).where(Notification.status == "no_account"))).scalar()
        n_users = (await s.execute(select(func.count(User.id)).where(User.active.is_(True)))).scalar()
        n_linked = (await s.execute(select(func.count(User.id)).where(User.tg_id.is_not(None)))).scalar()
        n_classes = (await s.execute(select(func.count(Klass.id)).where(Klass.status.in_(("planned", "active"))))).scalar()
    st = app.settings
    llm = "❌ تنظیم نشده"
    if app.llm_ready:
        llm = ("✅ " + "، ".join(sorted({f"{p.name}:{p.model}" for p in st.providers}))[:300]).strip() or "✅ وصل"
    lines = ["⚙️ <b>تنظیمات</b>", cards.LINE]
    rows: Rows = []
    for key, label in prefs.LABELS.items():
        v = vals[key]
        if key in prefs.CHOICES:
            cur = dict(prefs.CHOICES[key]).get(v, v)
            lines.append(f"{label}: <b>{cur}</b>")
            rows.append([((("• " if v == val else "") + lbl)[:30], f"ad:pc:{key}:{val}") for val, lbl in prefs.CHOICES[key]])
        else:
            lines.append(f"{label}: <b>{'روشن' if v else 'خاموش'}</b>")
            rows.append([(f"{'🟢' if v else '⚪️'} {label}"[:60], f"ad:pt:{key}")])
    lines += [cards.LINE, "🩺 <b>وضعیت سیستم</b>",
              f"🧠 مدل زبانی: {esc(llm)}",
              f"⏰ زمان‌بند: {'فعال' if st.scheduler_enabled else 'خاموش'} · منطقه زمانی {esc(st.timezone)}",
              f"📨 صف اعلان: در انتظار {fa_num(pending)} · ناموفق {fa_num(failed)} · بدون حساب تلگرام {fa_num(no_acc)}",
              f"👤 کادر فعال: {fa_num(n_users)} (وصل به تلگرام: {fa_num(n_linked)}) · 📚 کلاس فعال: {fa_num(n_classes)}",
              f"🗄 پایگاه داده: {'SQLite' if st.database_url.startswith('sqlite') else 'سرور'}",
              f"🕒 {jdt(utcnow())}"]
    rows.append(screens.BACK_HOME)
    return "\n".join(lines), rows
