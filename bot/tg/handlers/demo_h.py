"""Demo mode only: the owner (ADMIN_IDS) can take the place of any staff member to try their side of the bot."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select

from ...db.models import User
from ...services import demo
from ...services.catalog import roles_label
from ...ui.fa import esc, utcnow
from .. import screens
from ..common import present, safe_answer

router = Router(name="demo")


def _allowed(app, tg_id: int) -> bool:
    return app.settings.demo_mode and tg_id in demo.operators(app)


def _refusal(app, tg_id: int) -> str:
    if not app.settings.demo_mode:
        return ("ربات الان در حالت عادی اجرا شده، نه آزمایشی. ربات را ببندید و با "
                "<code>start.ps1 -Demo</code> دوباره اجرا کنید.")
    return (f"حالت آزمایشی روشن است، ولی شناسه تلگرام شما (<code>{tg_id}</code>) در ADMIN_IDS فایل .env نیست "
            "و در پایگاه داده اصلی هم مدیر نیستید. آن را به ADMIN_IDS اضافه کنید و ربات را دوباره اجرا کنید، "
            "یا با لینک دعوت مدیر که start.ps1 نشان می‌دهد وارد شوید.")


async def chooser(app, tg_id: int):
    async with app.read() as s:
        people = (await s.execute(select(User).where(User.active.is_(True)).order_by(User.id))).scalars().all()
    now = next((p for p in people if p.tg_id == tg_id), None)
    lines = ["🎭 <b>حالت آزمایشی: جای چه کسی باشید؟</b>",
             "هر پیامی که ربات برای آن نفر بفرستد به شما می‌رسد. برای برگشتن دوباره /demo بزنید.",
             f"الان: <b>{esc(now.full_name)}</b> ({roles_label(now.roles)})" if now else ""]
    rows = [[(f"{'✅ ' if p.tg_id == tg_id else ''}{p.full_name} · {roles_label(p.roles)}"[:60], f"dm:{p.id}")]
            for p in people]
    return "\n".join(x for x in lines if x), rows[:40]


@router.message(Command("demo"), F.chat.type == "private")
async def cmd_demo(m: Message, state: FSMContext, app, me: User | None = None):
    await state.clear()
    if app.settings.demo_mode and me is not None and "admin" in (me.roles or []):
        demo.add_operators(app, [m.from_user.id])  # an admin who signed in with the invite link
    if not _allowed(app, m.from_user.id):
        await m.answer(_refusal(app, m.from_user.id))
        return
    await present(m, *await chooser(app, m.from_user.id))


@router.callback_query(F.data.startswith("dm:"))
async def cb_demo(call: CallbackQuery, app):
    if not _allowed(app, call.from_user.id):
        await safe_answer(call, "فقط برای مدیر در حالت آزمایشی.", alert=True)
        return
    async with app.sessionmaker() as s:
        target = await s.get(User, int(call.data[3:]))
        if target is None:
            await safe_answer(call, "پیدا نشد.", alert=True)
            return
        for holder in (await s.execute(select(User).where(User.tg_id == call.from_user.id))).scalars():
            holder.tg_id = None
        await s.flush()
        target.tg_id, target.linked_at, target.invite_code = call.from_user.id, target.linked_at or utcnow(), None
        await s.commit()
        await s.refresh(target)
    await safe_answer(call, f"الان جای {target.full_name} هستید")
    text, rows = await screens.home(app, target)
    await present(call, f"🎭 <i>حالت آزمایشی: جای {esc(target.full_name)}</i>\n\n" + text, rows)
