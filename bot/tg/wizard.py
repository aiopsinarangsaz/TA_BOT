"""Step-by-step forms ("flows") with one consistent look.

Every task in the bot (cancel a session, report attendance, send a message, ...) is a Flow: a list of
steps, a preview and a commit. The engine shows one question at a time with buttons, lets the user type
to search or answer, go back, skip optional steps and cancel. Flows can start pre-filled (from a
button on a card or from the natural-language assistant) and then only ask what is still missing.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Awaitable, Callable

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from ..db.models import User
from ..services.sessions import DomainError
from ..ui.fa import (WEEKDAYS, esc, fa_num, jdate, local_now, normalize, parse_date, parse_int, parse_time,
                     weekday_fa)
from .kb import Rows, kb, kb_rows, not_command

log = logging.getLogger("wizard")
router = Router(name="wizard")
router.message.filter(F.chat.type == "private")

PAGE = 8
LINE = "┄┄┄┄┄┄┄┄┄┄┄┄"


class WZ(StatesGroup):
    active = State()


@dataclass
class Ctx:
    app: Any
    me: User
    bot: Bot
    chat_id: int


Options = Callable[[Ctx, dict], Awaitable[list[tuple[str, str]]]]


@dataclass
class Step:
    key: str
    kind: str  # pick | multi | text | date | time | number | attendance
    prompt: str | Callable[[Ctx, dict], Awaitable[str]]
    label: str = ""
    options: Options | None = None
    optional: bool = False
    when: Callable[[dict], bool] | None = None
    quick: list[tuple[str, str]] | None = None
    auto_single: bool = True
    per_row: int = 1
    min_len: int = 0
    future_only: bool = False
    validate: Callable[[Ctx, dict, str], Awaitable[tuple[bool, Any, str]]] | None = None


@dataclass
class Flow:
    id: str
    title: str
    steps: list[Step]
    preview: Callable[[Ctx, dict], Awaitable[str]]
    commit: Callable[[Ctx, dict], Awaitable[tuple[str, Rows | None]]]
    allowed: Callable[[User], bool] = lambda u: True
    confirm: Any = field(default_factory=lambda: [("✅ ثبت نهایی", "ok")])
    prepare: Callable[[Ctx, dict], Awaitable[None]] | None = None
    intro: str = ""


FLOWS: dict[str, Flow] = {}


def register(flow: Flow) -> Flow:
    FLOWS[flow.id] = flow
    return flow


# ------------------------------------------------------------------ state helpers
async def _data(state: FSMContext) -> dict:
    return (await state.get_data()).get("wz") or {}


async def _save(state: FSMContext, wz: dict) -> None:
    await state.update_data(wz=wz)


def _visible_steps(flow: Flow, v: dict) -> list[Step]:
    return [s for s in flow.steps if s.when is None or s.when(v)]


def _current(flow: Flow, v: dict) -> Step | None:
    for s in _visible_steps(flow, v):
        if s.key not in v:
            return s
    return None


def _summary(flow: Flow, wz: dict) -> str:
    v, labels = wz["v"], wz.get("l", {})
    lines = []
    for s in _visible_steps(flow, v):
        if s.key in v and s.label and v[s.key] not in (None, "", "-"):
            lines.append(f"▫️ {s.label}: <b>{labels.get(s.key) or esc(v[s.key])}</b>")
    return "\n".join(lines)


async def _prompt(step: Step, ctx: Ctx, v: dict) -> str:
    return await step.prompt(ctx, v) if callable(step.prompt) else step.prompt


def _date_options() -> list[tuple[str, str]]:
    today = local_now().date()
    out = []
    for i in range(0, 10):
        d = today + timedelta(days=i)
        tag = "امروز" if i == 0 else "فردا" if i == 1 else WEEKDAYS[weekday_fa(d)]
        out.append((f"{tag} {jdate(d, with_weekday=False)}", d.isoformat()))
    return out


TIME_QUICK = [(fa_num(t), t) for t in ("09:00", "10:00", "14:00", "15:00", "16:00", "16:30", "17:00", "18:00",
                                         "18:30", "19:00")]


# ------------------------------------------------------------------ public API
async def start(ctx: Ctx, state: FSMContext, flow_id: str, prefill: dict | None = None,
                labels: dict | None = None, edit: Message | None = None) -> None:
    flow = FLOWS[flow_id]
    if not flow.allowed(ctx.me):
        await ctx.bot.send_message(ctx.chat_id, "⛔️ این کار در دسترسی شما نیست.")
        return
    v = {k: val for k, val in (prefill or {}).items() if val is not None}
    wz = {"flow": flow_id, "v": v, "l": dict(labels or {}), "hist": [s.key for s in flow.steps if s.key in v],
          "page": 0, "msg": edit.message_id if edit else None}
    await state.set_state(WZ.active)
    await _save(state, wz)
    await render(ctx, state, edit=edit)


async def render(ctx: Ctx, state: FSMContext, edit: Message | None = None, note: str = "") -> None:
    wz = await _data(state)
    flow = FLOWS[wz["flow"]]
    v = wz["v"]
    # auto-select single options / validate prefilled picks
    for _ in range(len(flow.steps) + 1):
        step = _current(flow, v)
        if step is not None and step.kind == "attendance":
            if not await step.options(ctx, v):
                v[step.key] = {}
                wz.setdefault("l", {})[step.key] = "دانشجویی ثبت نشده"
                wz["hist"].append(step.key)
                wz.setdefault("auto", []).append(step.key)
                continue
            break
        if step is None or step.kind not in ("pick",) or not step.auto_single or step.optional:
            break
        opts = await step.options(ctx, v)
        if len(opts) == 1:
            v[step.key] = opts[0][1]
            wz.setdefault("l", {})[step.key] = esc(opts[0][0])
            wz["hist"].append(step.key)
            wz.setdefault("auto", []).append(step.key)
            continue
        break
    await _save(state, wz)
    step = _current(flow, v)
    if step is None:
        await _show_preview(ctx, state, wz, flow, edit, note)
        return
    vis = _visible_steps(flow, v)
    idx = next(i for i, s in enumerate(vis) if s.key == step.key) + 1
    head = f"<b>{flow.title}</b>\n<i>مرحله {fa_num(idx)} از {fa_num(len(vis))}</i>"
    parts = [head]
    if flow.intro and idx == 1:
        parts.append(flow.intro)
    summ = _summary(flow, wz)
    if summ:
        parts.append(summ)
    parts.append(LINE)
    if note:
        parts.append(note)
    parts.append(await _prompt(step, ctx, v))
    rows: Rows = []
    if step.kind in ("pick", "multi"):
        opts = await step.options(ctx, v)
        flt = wz.get("filter")
        if flt:
            nf = normalize(flt)
            opts = [o for o in opts if nf in normalize(o[0])]
        if not opts:
            parts.append("\n<i>موردی پیدا نشد.</i>" if flt else "\n<i>گزینه‌ای برای انتخاب وجود ندارد.</i>")
        page = wz.get("page", 0)
        chunk = opts[page * PAGE:(page + 1) * PAGE]
        chosen = set(v.get(step.key + "__sel", [])) if step.kind == "multi" else set()
        btns = [((("✅ " if val in chosen else "") + lbl)[:60], f"wz:p:{val}") for lbl, val in chunk]
        for i in range(0, len(btns), step.per_row):
            rows.append(btns[i:i + step.per_row])
        nav = []
        if page > 0:
            nav.append(("◀️ قبلی‌ها", f"wz:pg:{page - 1}"))
        if (page + 1) * PAGE < len(opts):
            nav.append(("بعدی‌ها ▶️", f"wz:pg:{page + 1}"))
        if nav:
            rows.append(nav)
        if step.kind == "multi":
            rows.append([("✔️ تأیید انتخاب‌ها", "wz:md")])
        if len(opts) > PAGE or flt:
            parts.append("🔎 <i>برای جستجو، بخشی از نام را تایپ کنید.</i>")
        if flt:
            rows.append([("✖️ پاک کردن جستجو", "wz:cf")])
    elif step.kind == "date":
        opts = _date_options()
        if not step.future_only:
            pass
        for i in range(0, len(opts), 2):
            rows.append([(lbl, f"wz:p:{val}") for lbl, val in opts[i:i + 2]])
        parts.append("<i>یا تاریخ را بنویسید؛ مثل «۱۲ آذر» یا «۱۴۰۵/۰۹/۱۲» یا «شنبه بعد».</i>")
    elif step.kind == "time":
        q = step.quick or TIME_QUICK
        for i in range(0, len(q), 4):
            rows.append([(lbl, f"wz:p:{val}") for lbl, val in q[i:i + 4]])
        parts.append("<i>یا ساعت را بنویسید؛ مثل «۱۷:۳۰».</i>")
    elif step.kind in ("number", "text") and step.quick:
        for i in range(0, len(step.quick), 3 if step.kind == "number" else 1):
            per = 3 if step.kind == "number" else 1
            rows.append([(lbl[:60], f"wz:p:{val}") for lbl, val in step.quick[i:i + per]])
    elif step.kind == "attendance":
        att: dict = v.get("__att", {})
        opts = await step.options(ctx, v)
        page = wz.get("page", 0)
        for lbl, val in opts[page * 10:(page + 1) * 10]:
            st = att.get(val, "present")
            icon = {"present": "✅", "absent": "❌", "late": "⏰", "excused": "🟡"}[st]
            rows.append([(f"{icon} {lbl}"[:60], f"wz:a:{val}")])
        nav = []
        if page > 0:
            nav.append(("▶️ قبلی", f"wz:pg:{page - 1}"))
        if (page + 1) * 10 < len(opts):
            nav.append(("بعدی ◀️", f"wz:pg:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([("✔️ ثبت حضور و غیاب", "wz:ad")])
        parts.append("<i>روی نام هر دانشجو بزنید تا وضعیتش عوض شود: ✅ حاضر ← ❌ غایب ← ⏰ با تأخیر ← 🟡 غیبت با اطلاع</i>")
    ctl = []
    if any(k not in wz.get("auto", []) for k in wz["hist"]):
        ctl.append(("⬅️ مرحله قبل", "wz:bk"))
    if step.optional:
        ctl.append(("⏭ رد شدن", "wz:sk"))
    ctl.append(("✖️ انصراف", "wz:x"))
    rows.append(ctl)
    await _out(ctx, state, wz, "\n".join(parts), kb_rows(rows), edit)


async def _out(ctx: Ctx, state: FSMContext, wz: dict, text: str, markup, edit: Message | None) -> None:
    from aiogram.exceptions import TelegramBadRequest
    if edit is not None:
        try:
            await edit.edit_text(text, reply_markup=markup)
            wz["msg"] = edit.message_id
            await _save(state, wz)
            return
        except TelegramBadRequest as e:
            if "not modified" in str(e):
                return
    m = await ctx.bot.send_message(ctx.chat_id, text, reply_markup=markup)
    wz["msg"] = m.message_id
    await _save(state, wz)


async def _show_preview(ctx: Ctx, state: FSMContext, wz: dict, flow: Flow, edit: Message | None, note: str) -> None:
    if flow.prepare and not wz.get("prepared"):
        try:
            await flow.prepare(ctx, wz["v"])
        except Exception:  # noqa: BLE001
            log.exception("prepare failed for %s", flow.id)
        wz["prepared"] = True
        await _save(state, wz)
    try:
        body = await flow.preview(ctx, wz["v"])
    except DomainError as e:
        body = f"⚠️ {esc(str(e))}"
    text = f"<b>{flow.title}</b>\n<i>بازبینی نهایی: همه‌چیز درست است؟</i>\n{LINE}\n" + (note + "\n" if note else "") + body
    confirm = flow.confirm(wz["v"]) if callable(flow.confirm) else flow.confirm
    rows: Rows = [[(lbl, f"wz:ok:{val}")] for lbl, val in confirm]
    rows.append([("⬅️ اصلاح", "wz:bk"), ("✖️ انصراف", "wz:x")])
    await _out(ctx, state, wz, text, kb_rows(rows), edit)


async def _commit(ctx: Ctx, state: FSMContext, call: CallbackQuery, choice: str) -> None:
    wz = await _data(state)
    flow = FLOWS[wz["flow"]]
    v = dict(wz["v"])
    v["_confirm"] = choice
    await state.clear()
    try:
        text, rows = await flow.commit(ctx, v)
    except DomainError as e:
        text, rows = f"⚠️ {esc(str(e))}", None
    except Exception:  # noqa: BLE001
        log.exception("commit failed for %s", flow.id)
        text, rows = "❌ خطای غیرمنتظره رخ داد و چیزی ثبت نشد. دوباره تلاش کنید.", None
    rows = list(rows or [])
    rows.append([("🏠 منوی اصلی", "m:home")])
    from .kb import show
    await show(call, text, kb_rows(rows))


# ------------------------------------------------------------------ handlers
def _ctx(app, me: User, bot: Bot, chat_id: int) -> Ctx:
    return Ctx(app=app, me=me, bot=bot, chat_id=chat_id)


@router.callback_query(WZ.active, F.data.startswith("wz:"))
async def on_cb(call: CallbackQuery, state: FSMContext, app, me: User | None, bot: Bot):
    if me is None:
        await call.answer("ابتدا وارد شوید: /start", show_alert=True)
        return
    ctx = _ctx(app, me, bot, call.message.chat.id)
    wz = await _data(state)
    if not wz or wz.get("msg") not in (None, call.message.message_id):
        await call.answer("این فرم قدیمی است؛ از فرم آخر استفاده کنید.", show_alert=True)
        return
    flow = FLOWS[wz["flow"]]
    parts = call.data.split(":", 2)
    op = parts[1]
    arg = parts[2] if len(parts) > 2 else ""
    v = wz["v"]
    step = _current(flow, v)
    await call.answer()
    if op == "x":
        await state.clear()
        from .kb import show
        await show(call, "✖️ لغو شد. چیزی ثبت نشد.", kb([("🏠 منوی اصلی", "m:home")]))
        return
    if op == "ok":
        await _commit(ctx, state, call, arg or "ok")
        return
    if op == "bk":
        wz["page"] = 0
        wz.pop("filter", None)
        wz["prepared"] = False
        auto = wz.setdefault("auto", [])
        while wz["hist"]:
            last = wz["hist"].pop()
            v.pop(last, None)
            v.pop(last + "__sel", None)
            wz.get("l", {}).pop(last, None)
            if last in auto:
                auto.remove(last)
                continue  # a single-option step would be re-selected at once; go one further back
            break
        await _save(state, wz)
        await render(ctx, state, edit=call.message)
        return
    if step is None:
        await render(ctx, state, edit=call.message)
        return
    if op == "pg":
        wz["page"] = int(arg)
        await _save(state, wz)
        await render(ctx, state, edit=call.message)
        return
    if op == "cf":
        wz.pop("filter", None)
        wz["page"] = 0
        await _save(state, wz)
        await render(ctx, state, edit=call.message)
        return
    if op == "sk" and step.optional:
        await _set(state, wz, step, "-", "—")
        await render(ctx, state, edit=call.message)
        return
    if op == "a" and step.kind == "attendance":
        att = v.setdefault("__att", {})
        cycle = ["present", "absent", "late", "excused"]
        att[arg] = cycle[(cycle.index(att.get(arg, "present")) + 1) % len(cycle)]
        await _save(state, wz)
        await render(ctx, state, edit=call.message)
        return
    if op == "ad" and step.kind == "attendance":
        att = v.get("__att", {})
        absent = sum(1 for x in att.values() if x in ("absent", "excused"))
        late = sum(1 for x in att.values() if x == "late")
        label = f"غایب: {fa_num(absent)} · تأخیر: {fa_num(late)}" if (absent or late) else "همه حاضر"
        await _set(state, wz, step, att or {}, label)
        await render(ctx, state, edit=call.message)
        return
    if op == "md" and step.kind == "multi":
        sel = v.get(step.key + "__sel", [])
        if not sel and not step.optional:
            await call.answer("حداقل یک مورد را انتخاب کنید.", show_alert=True)
            return
        opts = dict((val, lbl) for lbl, val in await step.options(ctx, v))
        await _set(state, wz, step, sel, "، ".join(esc(opts.get(x, x)) for x in sel))
        await render(ctx, state, edit=call.message)
        return
    if op == "p":
        if step.kind == "multi":
            sel = v.setdefault(step.key + "__sel", [])
            if arg in sel:
                sel.remove(arg)
            else:
                sel.append(arg)
            await _save(state, wz)
            await render(ctx, state, edit=call.message)
            return
        label = arg
        if step.kind == "pick":
            opts = await step.options(ctx, v)
            match = [lbl for lbl, val in opts if val == arg]
            if not match:
                await render(ctx, state, edit=call.message, note="⚠️ این گزینه دیگر معتبر نیست.")
                return
            label = esc(match[0])
        elif step.kind == "date":
            label = jdate(date.fromisoformat(arg))
        elif step.kind == "time":
            label = fa_num(arg)
        elif step.kind in ("number", "text") and step.quick:
            label = esc(next((lbl for lbl, val in step.quick if val == arg), arg))
        value: Any = int(arg) if step.kind == "number" else arg
        await _set(state, wz, step, value, label)
        await render(ctx, state, edit=call.message)


async def _set(state: FSMContext, wz: dict, step: Step, value: Any, label: str) -> None:
    wz["v"][step.key] = value
    wz.setdefault("l", {})[step.key] = label
    wz["hist"].append(step.key)
    wz["page"] = 0
    wz.pop("filter", None)
    wz["prepared"] = False
    await _save(state, wz)


@router.message(WZ.active, F.text | F.voice, not_command)
async def on_text(m: Message, state: FSMContext, app, me: User | None, bot: Bot):
    if me is None:
        return
    ctx = _ctx(app, me, bot, m.chat.id)
    wz = await _data(state)
    if not wz:
        await state.clear()
        return
    flow = FLOWS[wz["flow"]]
    v = wz["v"]
    step = _current(flow, v)
    text = (m.text or "").strip()
    if m.voice and app.llm_ready and app.llm.has("audio"):
        try:
            f = await bot.get_file(m.voice.file_id)
            import io
            buf = io.BytesIO()
            await bot.download_file(f.file_path, buf)
            text = await app.llm.transcribe(buf.getvalue(), "voice.ogg")
        except Exception:  # noqa: BLE001
            text = ""
    if text.startswith("/"):
        return
    if step is None:
        await m.answer("برای ثبت، دکمه «✅ ثبت نهایی» را بزنید یا «⬅️ اصلاح».")
        return
    note = ""
    if step.kind in ("pick", "multi"):
        opts = await step.options(ctx, v)
        nf = normalize(text)
        found = [o for o in opts if nf and nf in normalize(o[0])]
        if len(found) == 1 and step.kind == "pick":
            await _set(state, wz, step, found[0][1], esc(found[0][0]))
        else:
            wz["filter"] = text
            wz["page"] = 0
            await _save(state, wz)
            if not found:
                note = f"🔎 برای «{esc(text)}» چیزی پیدا نشد."
    elif step.kind == "date":
        d = parse_date(text)
        if d is None:
            note = "⚠️ تاریخ را متوجه نشدم. مثلاً بنویسید «۱۲ آذر» یا «پنجشنبه»."
        else:
            await _set(state, wz, step, d.isoformat(), jdate(d))
    elif step.kind == "time":
        t = parse_time(text if any(c in text for c in ":ساعت") else f"ساعت {text}")
        if t is None:
            note = "⚠️ ساعت را متوجه نشدم. مثلاً «۱۷:۳۰»."
        else:
            hhmm = t.strftime("%H:%M")
            await _set(state, wz, step, hhmm, fa_num(hhmm))
    elif step.kind == "number":
        n = parse_int(text)
        if n is None or n < 0:
            note = "⚠️ یک عدد بنویسید."
        else:
            await _set(state, wz, step, n, fa_num(n))
    elif step.kind == "text":
        if step.validate:
            ok, value, label = await step.validate(ctx, v, text)
            if not ok:
                note = f"⚠️ {label}"
            else:
                await _set(state, wz, step, value, label)
        elif len(text) < step.min_len:
            note = f"⚠️ کمی کامل‌تر بنویسید (حداقل {fa_num(step.min_len)} حرف)."
        else:
            short = esc(text if len(text) < 80 else text[:77] + "…")
            await _set(state, wz, step, text, short)
    elif step.kind == "attendance":
        note = "از دکمه‌ها برای حضور و غیاب استفاده کنید."
    await render(ctx, state, note=note)


@router.callback_query(F.data.startswith("wz:"))
async def stale(call: CallbackQuery):
    await call.answer("این فرم بسته شده است. از منو دوباره شروع کنید.", show_alert=True)
