"""Natural-language entry point: "tell the bot what you want" and it opens the right form, pre-filled.

The language model only picks an intent and copies the words for each slot. Every slot is then
resolved on the server against what this user is allowed to see (classes, students, staff), dates
and times are parsed by the bot, and the regular form opens with what was understood. The user
always sees the preview and confirms; nothing is written from a model answer alone.
"""
from __future__ import annotations

import difflib
import logging
import re
from datetime import date
from typing import Any

from sqlalchemy import select

from ..db.models import Enrollment, Klass, Session, Student, User
from ..llm import tasks
from ..llm.router import LLMError
from ..services import access, audience, classes
from ..services.catalog import ADMIN, DEPUTY, HEAD, MENTOR, TEACHER, roles_label
from ..ui.fa import (WEEKDAYS, esc, jdate, local_now, normalize, parse_date, parse_int, parse_time, to_local,
                     weekday_fa)
from . import screens

log = logging.getLogger("assistant")

# intent -> description for the model, slots, the action it needs, and what it opens
INTENTS: dict[str, dict[str, Any]] = {
    "verify_cancellation": {"desc": "check a cancellation that ALREADY happened: find out who really caused it (student or "
                                    "teacher), ask the mentor/teacher/head mentor privately to confirm, investigate "
                                    "(بررسی/تأیید/پیگیری کنسلی، صحت‌سنجی، کم‌کاری استاد، مقصر کی بود)",
                            "slots": ["class", "date", "person"], "screen": "cxcheck", "action": "incident.resolve"},
    "cancel_session": {"desc": "report a NEW cancellation: a session will not be held (لغو، کنسل، نمیاد، تشکیل نمیشه). "
                               "Not for checking a cancellation that is already recorded.",
                       "slots": ["class", "student", "date", "origin", "reason"], "flow": "cancel", "action": "session.cancel"},
    "student_absence": {"desc": "a student told the mentor he/she will be absent from a session (اطلاع غیبت)",
                        "slots": ["student", "class", "date", "reason"], "flow": "prenotify", "action": "attendance.prenotify"},
    "student_late": {"desc": "a student will come late to a session", "slots": ["student", "class", "date", "minutes"],
                     "flow": "prenotify", "action": "attendance.prenotify"},
    "announce_delay": {"desc": "the teacher (me) will be late to today's class", "slots": ["class", "minutes", "reason"],
                       "flow": "delay", "action": "session.late"},
    "start_class": {"desc": "the teacher says the class has started now", "slots": ["class"], "flow": "start",
                    "action": "session.report"},
    "report_attendance": {"desc": "class was held; record attendance (حضور و غیاب، برگزار شد)", "slots": ["class", "date"],
                          "flow": "held", "action": "session.report"},
    "teacher_late": {"desc": "record that a teacher arrived late (after the fact)", "slots": ["class", "date", "minutes"],
                     "flow": "tlate", "action": "session.late"},
    "reschedule": {"desc": "move a session to another day/time (جابجایی)",
                   "slots": ["class", "student", "date", "new_date", "new_time", "reason"], "flow": "resched",
                   "action": "session.reschedule"},
    "makeup": {"desc": "set the make-up session for a cancelled session (جبرانی)", "slots": ["class", "new_date", "new_time"],
               "flow": "makeup", "action": "session.makeup"},
    "extra_session": {"desc": "add an extra session to a class", "slots": ["class", "new_date", "new_time", "reason"],
                      "flow": "extra", "action": "session.report"},
    "holiday": {"desc": "the academy is closed on a day; cancel all sessions of that day", "slots": ["date", "reason"],
                "flow": "holiday", "action": "class.holiday"},
    "message": {"desc": "send a message to a teacher, mentor, head mentor or manager",
                "slots": ["recipient", "class", "student", "text"], "flow": "msg", "action": "message.send"},
    "ask_explanation": {"desc": "ask a staff member to explain something (درخواست توضیح)", "slots": ["person", "question"],
                        "flow": "askexp", "action": "explain.request"},
    "announce": {"desc": "post an announcement to a class group, the channel or staff groups", "slots": ["class", "text"],
                 "flow": "announce", "action": "announce.class"},
    "add_note": {"desc": "remember a lasting note about a student (persona note)", "slots": ["student", "text"],
                 "flow": "note", "action": "persona.note"},
    "new_class": {"desc": "define a new class", "slots": ["title"], "flow": "newclass", "action": "class.manage"},
    "enroll": {"desc": "register a student in a class", "slots": ["class", "student"], "flow": "enroll", "action": "enroll"},
    "change_teacher": {"desc": "replace the teacher of a class", "slots": ["class", "person"], "flow": "chteacher",
                       "action": "staff.teacher"},
    "change_mentor": {"desc": "replace the mentor of a student", "slots": ["student", "person"], "flow": "chmentor",
                      "action": "staff.mentor"},
    "new_user": {"desc": "add a staff member account (teacher/mentor/...)", "slots": ["name"], "flow": "newuser",
                 "action": "users.manage"},
    "import_classes": {"desc": "import the class list from a CSV/Excel file", "slots": [], "screen": "ad:imp",
                       "action": "class.import"},
    "show_class": {"desc": "show a class card / its sessions / status", "slots": ["class"], "screen": "class"},
    "show_student": {"desc": "show a student's file, history, attendance", "slots": ["student"], "screen": "student"},
    "show_person": {"desc": "show a staff member's profile and performance", "slots": ["person"], "screen": "person",
                    "action": "reports"},
    "show_today": {"desc": "today's schedule", "slots": [], "screen": "m:today"},
    "show_tasks": {"desc": "what is waiting for me / my to-do list", "slots": [], "screen": "m:tasks"},
    "my_students": {"desc": "list of my students (mentor)", "slots": [], "screen": "m:stu"},
    "report_cancellations": {"desc": "how many cancellations / who cancelled (report)", "slots": ["period"],
                             "screen": "rp:cx", "action": "reports"},
    "report_absences": {"desc": "report of student absences without notice", "slots": ["period"], "screen": "rp:ab",
                        "action": "reports"},
    "report_unreported": {"desc": "sessions that teachers did not report", "slots": ["period"], "screen": "rp:nr",
                          "action": "reports"},
    "report_overview": {"desc": "dashboard / overall report", "slots": ["period"], "screen": "rp:ov", "action": "reports"},
    "report_teachers": {"desc": "teachers' performance report", "slots": ["period"], "screen": "rp:tt", "action": "reports"},
    "report_incidents": {"desc": "open cases / disputes", "slots": [], "screen": "rp:in", "action": "reports"},
    "export_excel": {"desc": "excel export of reports", "slots": ["period"], "screen": "rp:x", "action": "reports"},
}

ORIGIN_WORDS = {"student": ("دانشجو", "شاگرد", "دانش آموز", "دانش‌آموز", "والد", "مادر", "پدر"),
                "teacher": ("مدرس", "استاد", "معلم"), "academy": ("آکادمی", "آموزشگاه", "مدیریت", "تعطیل")}
ROLE_WORDS = {TEACHER: ("مدرس", "استاد", "معلم"), HEAD: ("سرگروه", "منتور ارشد"), MENTOR: ("منتور",),
              DEPUTY: ("معاون",), ADMIN: ("مدیر",)}


def allowed_intents(me: User) -> dict[str, dict]:
    return {k: v for k, v in INTENTS.items() if not v.get("action") or access.can(me, v["action"])}


# ------------------------------------------------------------------ fuzzy matching
def _score(query: str, name: str) -> float:
    q, n = normalize(query), normalize(name)
    if not q or not n:
        return 0.0
    if q == n:
        return 1.0
    if q in n or n in q:
        return 0.9 if min(len(q), len(n)) >= 3 else 0.5
    qt, nt = set(q.split()), set(n.split())
    overlap = len(qt & nt) / max(1, len(qt))
    return max(overlap * 0.85, difflib.SequenceMatcher(None, q, n).ratio() * 0.8)


def best(query: str | None, items: list[tuple[str, Any]], threshold: float = 0.6) -> Any | None:
    """Return the single best match, or None if nothing is close or two are equally close."""
    if not query:
        return None
    scored = sorted(((_score(query, name), i, obj) for i, (name, obj) in enumerate(items)), key=lambda x: (-x[0], x[1]))
    if not scored or scored[0][0] < threshold:
        return None
    if len(scored) > 1 and scored[1][0] >= scored[0][0] - 0.02 and scored[1][2] is not scored[0][2]:
        return None
    return scored[0][2]


def mentioned(text: str, items: list[tuple[str, Any]]) -> Any | None:
    """Find an item whose name appears inside a longer sentence."""
    t = normalize(text)
    hits = [(len(normalize(name)), obj) for name, obj in items if len(normalize(name)) >= 3 and normalize(name) in t]
    if not hits:
        return None
    hits.sort(key=lambda x: -x[0])
    if len(hits) > 1 and hits[1][0] == hits[0][0] and hits[1][1] is not hits[0][1]:
        return None
    return hits[0][1]


# ------------------------------------------------------------------ context for the model
async def context_for(app, me: User) -> tuple[str, list[Klass], list[tuple[Student, Klass, Enrollment]]]:
    async with app.read() as s:
        ks = await access.visible_classes(s, me, include_finished=False)
        allowed = await access.visible_student_ids(s, me)
        q = (select(Enrollment, Student, Klass).join(Student, Student.id == Enrollment.student_id)
             .join(Klass, Klass.id == Enrollment.class_id).where(Enrollment.status == "active"))
        if me.has(MENTOR) and not me.has(HEAD) and not access.is_manager(me):
            q = q.where(Enrollment.mentor_id == me.id)
        rows = [(st, k, e) for e, st, k in (await s.execute(q)).all() if allowed is None or st.id in allowed]
    today = local_now().date()
    lines = [f"Today: {WEEKDAYS[weekday_fa(today)]} {jdate(today, with_year=True)}"]
    if ks:
        lines.append("Classes in scope: " + "; ".join(f"{k.title} ({k.code})" for k in ks[:40]))
    if rows:
        lines.append("Students in scope: " + ", ".join(sorted({st.full_name for st, _, _ in rows}))[:1500])
    return "\n".join(lines), ks, rows


# ------------------------------------------------------------------ rule-based fallback (no model configured)
FALLBACK = [
    ("cancel_session", ("کنسل", "لغو", "تشکیل نمی", "برگزار نمی", "تعطیل نمی")),
    ("student_absence", ("غیبت", "نمیاد", "نمی‌آید", "نمی آید", "نمیتونه بیاد", "غایب")),
    ("student_late", ("دیر میاد", "دیرتر میاد", "با تاخیر میاد", "با تأخیر میاد")),
    ("announce_delay", ("دیر میرسم", "دیرتر میرسم", "تاخیر دارم", "تأخیر دارم", "دیر می‌رسم")),
    ("reschedule", ("جابجا", "جابه‌جا", "جابه جا", "عوض کن", "تغییر ساعت", "تغییر زمان")),
    ("makeup", ("جبرانی",)),
    ("report_attendance", ("حضور و غیاب", "برگزار شد")),
    ("start_class", ("شروع شد", "شروع کردم")),
    ("message", ("پیام بده", "پیام بفرست", "بگو به", "خبر بده به")),
    ("report_cancellations", ("چند تا کنسلی", "گزارش لغو", "گزارش کنسلی")),
    ("report_overview", ("گزارش", "داشبورد", "آمار")),
    ("show_today", ("امروز چه", "برنامه امروز")),
    ("show_tasks", ("کارهای من", "منتظر من")),
]


CHECK_WORDS = ("تایید", "تأیید", "چک کن", "بررسی", "صحت", "پیگیری", "مقصر", "کم کاری", "کم‌کاری", "کی کنسل",
               "از طرف کی", "واقعا", "واقعاً")
CANCEL_WORDS = ("کنسل", "لغو", "تشکیل نشد", "برگزار نشد")


def fallback_intent(text: str, me: User) -> str:
    t = normalize(text)
    allowed = allowed_intents(me)
    if ("verify_cancellation" in allowed and any(normalize(w) in t for w in CANCEL_WORDS)
            and any(normalize(w) in t for w in CHECK_WORDS)):
        return "verify_cancellation"
    for intent, words in FALLBACK:
        if intent in allowed and any(normalize(w) in t for w in words):
            if intent == "student_absence" and me.has(TEACHER) and not me.has(MENTOR, HEAD, ADMIN, DEPUTY):
                return "cancel_session"
            return intent
    return "unknown"


# ------------------------------------------------------------------ slot resolution
async def resolve(app, me: User, intent: str, slots: dict, text: str, ks: list[Klass],
                  studs: list[tuple[Student, Klass, Enrollment]]) -> tuple[str | None, dict, list[str]]:
    """-> (flow id or screen key, prefill values, notes about what could not be matched)."""
    spec = INTENTS[intent]
    notes: list[str] = []
    v: dict[str, str] = {}
    class_items = [(f"{k.title}", k) for k in ks] + [(k.code, k) for k in ks]
    stud_items = [(st.full_name, (st, k, e)) for st, k, e in studs]

    k = best(slots.get("class"), class_items) if slots.get("class") else mentioned(text, class_items)
    st_hit = best(slots.get("student"), stud_items) if slots.get("student") else mentioned(text, stud_items)
    if slots.get("class") and k is None:
        notes.append(f"کلاس «{esc(slots['class'])}» را دقیق پیدا نکردم؛ از فهرست انتخاب کنید.")
    if slots.get("student") and st_hit is None:
        notes.append(f"دانشجو «{esc(slots['student'])}» را پیدا نکردم.")
    if st_hit and k is None:
        same = [x for x in studs if x[0].id == st_hit[0].id]
        if len(same) == 1:
            k = st_hit[1]
    if st_hit and k is not None and st_hit[1].id != k.id:
        other = next((x for x in studs if x[0].id == st_hit[0].id and x[1].id == k.id), None)
        st_hit = other
    if k is not None:
        v["class"] = str(k.id)
    if st_hit is not None:
        v["student"] = str(st_hit[0].id)
        if intent in ("student_absence", "student_late", "change_mentor"):
            v["enr"] = f"{st_hit[2].id}.{st_hit[1].category[0]}"

    day = parse_date(slots.get("date") or "") if slots.get("date") else None
    if day is None and intent in ("cancel_session", "student_absence", "student_late", "holiday", "report_attendance"):
        day = parse_date(text) if not slots else None
    if day is not None and k is not None:
        sess = await _session_on(app, k, day, intent)
        if sess is not None:
            v["session"] = str(sess.id)
        elif intent != "holiday":
            notes.append(f"برای {jdate(day)} جلسه‌ای از این کلاس پیدا نکردم؛ از فهرست انتخاب کنید.")
    if intent == "holiday" and day is not None:
        v["date"] = day.isoformat()

    nd = parse_date(slots.get("new_date") or "") if slots.get("new_date") else None
    nt = _time(slots.get("new_time") or slots.get("new_date"))
    if intent in ("reschedule", "makeup", "extra_session"):
        if nd:
            v["date"] = nd.isoformat()
        if nt:
            v["time"] = nt.strftime("%H:%M")
        if intent == "makeup" and nd:
            v["mode"] = "set"

    minutes = parse_int(slots.get("minutes") or "") if slots.get("minutes") else None
    if minutes and 0 < minutes < 300 and intent in ("announce_delay", "student_late", "teacher_late"):
        v["minutes"] = str(minutes)
    if intent == "student_absence":
        v["kind"] = "absent"
    elif intent == "student_late":
        v["kind"] = "late"

    if intent == "cancel_session":
        origin = slots.get("origin") or ""
        for key, words in ORIGIN_WORDS.items():
            if any(w in normalize(origin) for w in map(normalize, words)):
                v["origin"] = key
                break
        if "origin" not in v and me.has(TEACHER) and not me.has(MENTOR, HEAD, ADMIN, DEPUTY) and not st_hit:
            v["origin"] = "teacher"
        if "origin" not in v and st_hit:
            v["origin"] = "student"
    if slots.get("reason") and intent in ("cancel_session", "reschedule", "holiday", "extra_session"):
        v["reason"] = slots["reason"][:300]
    if slots.get("reason") and intent in ("student_absence", "student_late", "announce_delay"):
        v["note"] = slots["reason"][:300]

    if intent in ("message", "ask_explanation", "change_teacher", "change_mentor", "show_person"):
        who = slots.get("recipient") or slots.get("person")
        target = await _person(app, me, who, k, st_hit)
        if target is not None:
            key = {"change_teacher": "teacher", "change_mentor": "mentor"}.get(intent, "to")
            v[key] = str(target.id)
        elif who:
            notes.append(f"گیرنده «{esc(who)}» را پیدا نکردم؛ از فهرست انتخاب کنید.")
        if intent == "message" and slots.get("text"):
            v["text"] = slots["text"][:3000]
        if intent == "ask_explanation" and slots.get("question"):
            v["question"] = slots["question"][:1000]
    if intent == "announce":
        if k is not None:
            v["target"] = "class"
        if slots.get("text"):
            v["text"] = slots["text"][:3000]
    if intent == "add_note":
        if st_hit is None:
            return None, {}, notes + ["برای یادداشت، نام دانشجو را بنویسید."]
        v = {"kind": "student", "id": str(st_hit[0].id)}
        if slots.get("text"):
            v["text"] = slots["text"][:1000]
    if intent == "new_class" and slots.get("title"):
        v["title"] = slots["title"][:200]
    if intent == "new_user" and slots.get("name"):
        v["name"] = slots["name"][:200]
    if intent == "enroll":
        v.pop("student", None)
        if slots.get("student"):
            v["student"] = slots["student"][:200]
    if spec.get("screen"):
        return spec["screen"], v, notes
    return spec["flow"], v, notes


def _time(text: str | None):
    if not text:
        return None
    t = parse_time(text)
    if t is None and re.search(r"\d", text):
        t = parse_time("ساعت " + text)
    return t


async def _session_on(app, k: Klass, day: date, intent: str) -> Session | None:
    async with app.read() as s:
        ss = await classes.sessions_of(s, k.id)
    want = {"report_attendance": ("scheduled", "started", "held")}.get(intent, ("scheduled", "started"))
    hits = [x for x in ss if to_local(x.start_at).date() == day and x.status in want]
    return hits[0] if len(hits) == 1 else None


async def _person(app, me: User, who: str | None, k: Klass | None, st_hit) -> User | None:
    async with app.read() as s:
        if who:
            nw = normalize(who)
            for role, words in ROLE_WORDS.items():
                if any(normalize(w) == nw or nw.startswith(normalize(w)) and len(nw) <= len(normalize(w)) + 4 for w in words):
                    if role == TEACHER and k is not None:
                        return await audience.class_teacher(s, k.id)
                    if role == MENTOR and k is not None and st_hit is not None:
                        return await audience.student_mentor(s, k.id, st_hit[0].id)
                    if role == MENTOR and k is not None:
                        ms = await audience.class_mentors(s, k.id)
                        return ms[0] if len(ms) == 1 else None
                    if role == HEAD and k is not None:
                        hs = await audience.class_heads(s, k)
                        return hs[0] if len(hs) == 1 else None
                    if role in (ADMIN, DEPUTY):
                        us = await audience.users_with_role(s, role)
                        return us[0] if len(us) == 1 else None
            users = (await s.execute(select(User).where(User.active.is_(True)))).scalars().all()
            return best(who, [(u.full_name, u) for u in users if u.id != me.id])
        return None


# ------------------------------------------------------------------ entry point
async def understand(app, me: User, text: str) -> dict:
    """-> {"intent", "target" (flow id / screen key), "prefill", "notes", "reply", "help"}"""
    context, ks, studs = await context_for(app, me)
    intents = allowed_intents(me)
    reply = ""
    slots: dict = {}
    if app.llm_ready:
        try:
            out = await tasks.route_intent(app.llm, text, role_desc=f"{me.full_name} — {roles_label(me.roles)}",
                                           intents=intents, context=context)
            intent, slots, reply = out["intent"], out["slots"], out["reply"]
        except (LLMError, ValueError) as e:
            log.warning("route_intent failed: %s", e)
            intent = fallback_intent(text, me)
        if intent == "unknown":
            intent = fallback_intent(text, me)
    else:
        intent = fallback_intent(text, me)
    if intent == "help":
        answer = ""
        if app.llm_ready:
            try:
                answer = await tasks.answer_help(app.llm, slots.get("question") or text,
                                                 role_desc=roles_label(me.roles), menu_map=screens.MENU_MAP)
            except (LLMError, ValueError):
                answer = ""
        return {"intent": "help", "help": answer or screens.HELP}
    if intent not in intents:
        return {"intent": "unknown", "reply": reply}
    target, prefill, notes = await resolve(app, me, intent, slots, text, ks, studs)
    return {"intent": intent, "target": target, "prefill": prefill, "notes": notes, "reply": reply, "slots": slots}


def search_rows(text: str, ks: list[Klass], studs: list[tuple[Student, Klass, Enrollment]]) -> list[tuple[str, str]]:
    """Plain search over names, for short messages like «پایتون ۲» or a student's name."""
    t = normalize(text)
    if not t or len(t) < 2:
        return []
    out: list[tuple[str, str]] = []
    for k in ks:
        if t in normalize(k.title) or t == normalize(k.code) or _score(text, k.title) >= 0.75:
            out.append((f"📚 {k.title} ({k.code})", f"cl:{k.id}"))
    seen = set()
    for st, k, e in studs:
        if st.id in seen:
            continue
        if t in normalize(st.full_name) or _score(text, st.full_name) >= 0.75:
            seen.add(st.id)
            out.append((f"🎓 {st.full_name}", f"st:{st.id}"))
    return out[:12]


def looks_like_search(text: str) -> bool:
    words = re.findall(r"\S+", text)
    return 0 < len(words) <= 3 and not any(c in text for c in "؟?!")
