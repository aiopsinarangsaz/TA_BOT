"""Content pipeline: analyse (with the class history) -> compose a Telegram post -> review; and revise on request.

The post is Telegram HTML; it is passed through the HTML sanitizer before it is shown or sent, so only
the allowed tags reach Telegram.
"""
from __future__ import annotations

import asyncio
import difflib
import json
import logging
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import ContentPost, Klass, Session
from ..llm.router import LLMRouter
from ..services.catalog import CATEGORY_LABEL, DELIVERY_LABEL
from ..ui import htmlfmt
from ..ui.fa import jdate, jdt, local_now
from . import prompts
from .files import Material
from .prompts import KIND_LABELS

log = logging.getLogger("pipeline")


@dataclass
class GenContext:
    klass: dict
    teacher: str
    kind: str
    materials: list[Material]
    session: dict | None = None
    history: list[dict] = field(default_factory=list)


@dataclass
class Draft:
    html: str = ""
    analysis: dict = field(default_factory=dict)
    questions: list[str] = field(default_factory=list)
    session: int = 1
    title: str = ""


def fmt_materials(mats: list[Material], limit: int) -> str:
    if not mats:
        return "(چیزی ارسال نشده)"
    budget, remaining, caps = limit, len(mats), {}
    for i in sorted(range(len(mats)), key=lambda i: len(mats[i].text)):
        cap = max(500, budget // remaining)
        caps[i] = min(len(mats[i].text), cap)
        budget -= caps[i]
        remaining -= 1
    parts = []
    for i, m in enumerate(mats):
        t = m.text if len(m.text) <= caps[i] else m.text[: caps[i]] + "\n…[ادامه به‌دلیل حجم بریده شد]"
        parts.append(f"--- [{m.label()}] ---\n{t}")
    return "\n\n".join(parts)


def _best_prev(name: str, text: str, prev: dict[str, str]) -> str | None:
    if name in prev:
        return name
    a, best, br = text.splitlines()[:2000], None, 0.0
    for pn, pt in prev.items():
        r = difflib.SequenceMatcher(None, a, pt.splitlines()[:2000], autojunk=False).ratio()
        if r > br:
            best, br = pn, r
    return best if br >= 0.35 else None


def previous_block(lessons: list[dict], new_files: dict[str, str], kind: str) -> str:
    done = [x for x in lessons if x.get("kind") == "lesson"]
    if not done:
        return "هیچ جلسه‌ی قبلی ثبت نشده؛ این اولین جلسه است." if kind == "lesson" else "هنوز جلسه‌ای ثبت نشده."
    out = ["سرفصل‌های جلسات قبل:"]
    for x in done[-15:]:
        out.append(f"- جلسه {x.get('session')} ({x.get('date_fa', '')}) «{x.get('title', '')}»: " + "، ".join(x.get("topics_new", [])))
    last = done[-1]
    if kind in ("assignment", "exam", "grades"):
        out.append("\nخلاصه‌ی آخرین جلسات:")
        for x in done[-3:]:
            out.append(f"- جلسه {x.get('session')}: {x.get('summary', '')}")
    prev_files: dict[str, str] = last.get("files", {})
    if kind == "lesson" and prev_files:
        out.append(f"\nفایل‌های جلسه‌ی قبل (جلسه {last.get('session')}): " + "، ".join(prev_files))
        used = set()
        for name, text in new_files.items():
            pn = _best_prev(name, text, prev_files)
            if pn:
                used.add(pn)
                diff = "\n".join(difflib.unified_diff(prev_files[pn].splitlines(), text.splitlines(),
                                                      f"قبلی:{pn}", f"جدید:{name}", n=2, lineterm=""))
                out.append(f"\n### تفاوت «{name}» نسبت به «{pn}» (جلسه‌ی قبل)\n{diff[:9000] or '(بدون تغییر)'}")
            else:
                out.append(f"\n«{name}» فایل کاملاً جدید است و معادلی در جلسه‌ی قبل ندارد.")
        for pn, pt in prev_files.items():
            if pn not in used and len(new_files) <= 1:
                out.append(f"\n### محتوای قبلی «{pn}» (برای مقایسه)\n{pt[:5000]}")
    return "\n".join(out)


async def class_info(s: AsyncSession, k: Klass) -> dict:
    return {"code": k.code, "title": k.title, "course_type": k.course_type or "-", "term": k.term or "-",
            "category": CATEGORY_LABEL.get(k.category, k.category), "delivery": DELIVERY_LABEL.get(k.delivery or "", "-"),
            "age_group": k.age_group or "-", "notes": k.notes or ""}


async def history(s: AsyncSession, class_id: int) -> list[dict]:
    posts = (await s.execute(select(ContentPost).where(ContentPost.class_id == class_id)
                             .order_by(ContentPost.created_at))).scalars().all()
    return [{"kind": p.kind, "session": p.number, "title": p.title, "summary": p.summary or "",
             "date_fa": jdate(p.created_at, with_weekday=False), "topics_new": p.topics_new or [], "files": p.files or {}}
            for p in posts]


def session_info(sess: Session | None) -> dict | None:
    if sess is None:
        return None
    return {"id": sess.id, "seq": sess.seq, "when": jdt(sess.start_at), "minutes": sess.duration_min}


class Pipeline:
    def __init__(self, llm: LLMRouter, max_input_chars: int):
        self.llm = llm
        self.lim = max_input_chars

    def _class_block(self, ctx: GenContext) -> str:
        i = ctx.klass
        block = (f"# اطلاعات کلاس\nکد: {i['code']}\nعنوان: {i['title']}\nنوع دوره: {i['course_type']} | ترم: {i['term']} | "
                 f"دسته: {i['category']} | نحوه‌ی برگزاری: {i['delivery']} | گروه سنی: {i['age_group']}\n"
                 f"توضیح: {i.get('notes') or '-'}\nاستاد: {ctx.teacher}\n"
                 f"تاریخ امروز: {jdate(local_now().date(), with_year=True)}\n"
                 f"نوع محتوای انتخاب‌شده توسط استاد: {KIND_LABELS[ctx.kind]} ({ctx.kind})")
        if ctx.session:
            block += f"\nجلسه‌ی هدف: جلسه {ctx.session.get('seq') or '-'} — {ctx.session['when']} ({ctx.session['minutes']} دقیقه)"
        return block

    def _default_session(self, ctx: GenContext) -> int:
        if ctx.session and ctx.session.get("seq"):
            return int(ctx.session["seq"])
        return sum(1 for x in ctx.history if x.get("kind") == "lesson") + 1

    async def run(self, ctx: GenContext, *, force: bool = False, rounds: int = 0) -> Draft:
        new_files = {m.name: m.text for m in ctx.materials if m.is_code}
        prev = await asyncio.to_thread(previous_block, ctx.history, new_files, ctx.kind)
        default_session = self._default_session(ctx)
        no_ask = "\nدستور: دیگر پرسشی نپرس؛ موارد نامشخص را «به‌زودی اعلام می‌شود» بنویس." if (force or rounds >= 2) else ""
        user = (f"{self._class_block(ctx)}\nشماره‌ی جلسه‌ی پیش‌فرض اگر استاد صریحاً ذکر نکرد: {default_session}{no_ask}\n\n"
                f"# تاریخچه‌ی جلسات قبل\n{prev}\n\n# مواد ارسالی استاد\n{fmt_materials(ctx.materials, self.lim)}")
        analysis = await self.llm.chat_json(
            [{"role": "system", "content": prompts.SYSTEM_BASE + "\n\n" + prompts.ANALYZE_PROMPT},
             {"role": "user", "content": user}], role="strong", effort="medium", temperature=0.2, max_tokens=9000)
        analysis["kind"] = ctx.kind
        try:
            session = int(analysis.get("session_number") or default_session)
        except (TypeError, ValueError):
            session = default_session
        if ctx.kind != "lesson" and not ctx.session:
            session = max(default_session - 1, 0)
        title = str(analysis.get("title") or KIND_LABELS[ctx.kind])[:280]
        missing = [x.get("question") for x in analysis.get("missing_critical", []) or []
                   if isinstance(x, dict) and x.get("question")]
        if missing and not force and rounds < 2:
            return Draft(analysis=analysis, questions=[str(q)[:300] for q in missing[:3]], session=session, title=title)
        public = {k: v for k, v in analysis.items() if k != "self_dialogue"}
        user2 = (f"{self._class_block(ctx)}\nشماره‌ی جلسه: {session}\n\n# تحلیل ساخت‌یافته\n"
                 f"{json.dumps(public, ensure_ascii=False)}\n\n# مواد اصلی استاد\n{fmt_materials(ctx.materials, int(self.lim * 0.7))}")
        draft = await self.llm.chat(
            [{"role": "system", "content": prompts.SYSTEM_BASE + "\n\n" + prompts.COMPOSE_PROMPT},
             {"role": "user", "content": user2}], role="strong", effort="medium", temperature=0.5, max_tokens=9000)
        html = htmlfmt.clean(draft)
        try:
            user3 = (f"نوع محتوا: {ctx.kind}\n# تحلیل\n{json.dumps(public, ensure_ascii=False)}\n\n"
                     f"# مواد اصلی\n{fmt_materials(ctx.materials, int(self.lim * 0.4))}\n\n# پیش‌نویس پست\n{html}")
            review = await self.llm.chat_json(
                [{"role": "system", "content": prompts.SYSTEM_BASE + "\n\n" + prompts.CRITIC_PROMPT},
                 {"role": "user", "content": user3}], role="strong", effort="medium", temperature=0.1, max_tokens=10000)
            fixed = review.get("final_html")
            if not review.get("approved", True) and isinstance(fixed, str) and len(fixed) > 80:
                log.info("critic issues: %s", review.get("issues"))
                html = htmlfmt.clean(fixed)
        except Exception as e:  # noqa: BLE001
            log.warning("critic step skipped: %r", e)
        return Draft(html=html, analysis=analysis, session=session, title=title)

    async def revise(self, html: str, instruction: str, ctx: GenContext) -> str:
        user = (f"{self._class_block(ctx)}\n\n# دستور ویرایش استاد\n{instruction}\n\n"
                f"# مواد اصلی (برای صحت‌سنجی)\n{fmt_materials(ctx.materials, int(self.lim * 0.3))}\n\n"
                f"# پست فعلی\n{html}")
        out = await self.llm.chat(
            [{"role": "system", "content": prompts.SYSTEM_BASE + "\n\n" + prompts.REVISE_PROMPT},
             {"role": "user", "content": user}], role="strong", effort="low", temperature=0.3, max_tokens=9000)
        return htmlfmt.clean(out)
