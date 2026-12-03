"""Language-model tasks. Each returns validated plain data; the bot renders it (the model writes no HTML here)."""
from __future__ import annotations

import json
import logging
from typing import Any

from .router import LLMRouter

log = logging.getLogger("llm.tasks")

ACADEMY = ("You work inside the staff Telegram bot of a Persian educational academy (programming/AI classes for "
           "children, teens and adults). Staff roles: admin (مدیر), deputy (معاون), head mentor (سرگروه منتورها), "
           "mentor (منتور: follows up students), teacher (مدرس). Classes are private (خصوصی), semi-private "
           "(نیمه‌خصوصی) or group (گروهی). Always answer in Persian unless a field says otherwise. "
           "Never invent facts, dates, numbers or names that are not in the input.")


def _s(v: Any, limit: int = 2000) -> str:
    return str(v).strip()[:limit] if v is not None else ""


# ------------------------------------------------------------------ CSV / messy class data
CLASS_SCHEMA = """{"classes": [{
 "code": "class code or null", "title": "course title", "course_type": "e.g. پایتون / هوش مصنوعی / null",
 "term": "term number or null", "category": "private|semi|group|null", "delivery": "in_person|online|hybrid|null",
 "teacher": "teacher full name or null", "mentor": "mentor full name or null",
 "weekdays": ["شنبه", "دوشنبه"], "start_time": "HH:MM 24h or null", "duration_min": 90,
 "start_date": "YYYY/MM/DD Jalali or null", "end_date": "YYYY/MM/DD Jalali or null",
 "sessions": "planned number of sessions or null", "capacity": null, "enrolled": null,
 "age_group": null, "office": null,
 "students": [{"name": "...", "phone": null, "mentor": null}],
 "notes": "anything important that did not fit", "row_ref": "row number(s) or id from the input",
 "confidence": 0.0
}]}"""


async def extract_classes(llm: LLMRouter, chunk: str, today_jalali: str) -> list[dict]:
    sys = (ACADEMY + "\nYou convert messy class lists (CSV rows, pasted tables, free text, mixed Persian/English) into "
           "structured records. One record per class (a class = one course section with its own weekly time). "
           "Rules: copy names exactly as written; Persian weekday names only (شنبه..جمعه); times as 24h HH:MM "
           "(عصر/بعدازظهر means PM); Jalali dates as YYYY/MM/DD (if the year is missing use the year of today); "
           "category: خصوصی→private, نیمه خصوصی→semi, گروهی→group; delivery: حضوری→in_person, آنلاین→online, "
           "ترکیبی→hybrid. If a value is not present, use null — do not guess. If a row is not a class (header, "
           "total, empty), skip it. confidence is 0..1 for how sure you are the record is right.\n"
           f"Today (Jalali): {today_jalali}\nReturn ONLY JSON with this shape:\n{CLASS_SCHEMA}")
    out = await llm.chat_json([{"role": "system", "content": sys}, {"role": "user", "content": chunk}],
                              role="strong", temperature=0.1, max_tokens=8000)
    items = out.get("classes")
    return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []


# ------------------------------------------------------------------ staff message rewrite
MSG_SCHEMA = """{
 "clean_text": "the message rewritten: clear, polite, complete, in Persian, addressed to the recipient",
 "summary": "one line summary",
 "category": "absence_notice|late_notice|cancel_request|reschedule_request|academic|behavior|technical|admin|feedback|other",
 "urgency": "low|normal|high",
 "student_name": "student name mentioned or null",
 "session_date_text": "date/day mentioned for a session, as written, or null",
 "actions": [{"type": "prenotify_absence|prenotify_late|cancel_session|reschedule_session|none",
              "label": "short Persian label of the follow-up action", "minutes": null,
              "date_text": null, "new_time_text": null}],
 "persona_notes": ["short durable facts about the student worth remembering (learning style, interests, needs)"],
 "class_announcement": "a short student-facing announcement text if the message implies the class group must be told something, else null"
}"""


async def rewrite_message(llm: LLMRouter, raw: str, *, sender_role: str, recipient_role: str, context: str,
                          persona: str = "") -> dict:
    sys = (ACADEMY + "\nA staff member wrote a quick, informal message to a colleague. Rewrite it so the recipient "
           "understands it at once: polite, structured, keep every fact, remove nothing important, add nothing that "
           "was not said. Keep it short. Then extract the structured data. Do not add greetings longer than one "
           f"short phrase.\nSender role: {sender_role}. Recipient role: {recipient_role}.\n"
           f"Context known by the bot:\n{context}\n"
           + (f"What the bot knows about the student (persona):\n{persona}\n" if persona else "")
           + f"Return ONLY JSON:\n{MSG_SCHEMA}")
    out = await llm.chat_json([{"role": "system", "content": sys}, {"role": "user", "content": raw[:6000]}],
                              role="fast", temperature=0.2, max_tokens=2500)
    return {
        "clean_text": _s(out.get("clean_text"), 3500) or None,
        "summary": _s(out.get("summary"), 300),
        "category": out.get("category") if isinstance(out.get("category"), str) else "other",
        "urgency": out.get("urgency") if out.get("urgency") in ("low", "normal", "high") else "normal",
        "student_name": _s(out.get("student_name"), 120) or None,
        "session_date_text": _s(out.get("session_date_text"), 120) or None,
        "actions": [a for a in (out.get("actions") or []) if isinstance(a, dict) and a.get("type") not in (None, "none")][:3],
        "persona_notes": [_s(x, 300) for x in (out.get("persona_notes") or []) if isinstance(x, str)][:5],
        "class_announcement": _s(out.get("class_announcement"), 1500) or None,
    }


# ------------------------------------------------------------------ natural language -> action
async def route_intent(llm: LLMRouter, text: str, *, role_desc: str, intents: dict[str, dict], context: str) -> dict:
    catalog = "\n".join(f"- {k}: {v['desc']} | slots: {', '.join(v.get('slots', [])) or '-'}" for k, v in intents.items())
    sys = (ACADEMY + "\nThe user typed (or said) what they want to do. Pick exactly ONE intent from the catalog and "
           "fill the slots with text copied from the message (do not translate names; keep dates as written, e.g. "
           "'پنجشنبه' or '۱۲ آذر' or 'فردا ساعت ۵'). If nothing fits, use 'unknown'. If the user asks how to do "
           "something, use 'help'. Put in 'reply' one short Persian sentence that says what you understood. If a "
           "required detail is missing, still choose the intent; the bot will ask for it.\n"
           f"User: {role_desc}\nCatalog:\n{catalog}\n- help: how-to question about the bot | slots: question\n"
           f"- unknown: none of the above\nContext:\n{context}\n"
           'Return ONLY JSON: {"intent": "...", "slots": {"slot": "value"}, "reply": "...", "confidence": 0.0}')
    out = await llm.chat_json([{"role": "system", "content": sys}, {"role": "user", "content": text[:2000]}],
                              role="fast", temperature=0, max_tokens=800, effort="low")
    intent = out.get("intent") if isinstance(out.get("intent"), str) else "unknown"
    slots = out.get("slots") if isinstance(out.get("slots"), dict) else {}
    return {"intent": intent, "slots": {k: _s(v, 300) for k, v in slots.items() if v not in (None, "", [])},
            "reply": _s(out.get("reply"), 300), "confidence": out.get("confidence")}


async def answer_help(llm: LLMRouter, question: str, *, role_desc: str, menu_map: str) -> str:
    sys = (ACADEMY + "\nAnswer a how-to question about using this bot in 2-5 short Persian lines. Use only the menu "
           f"map below; name the exact buttons in «». User: {role_desc}\nMenu map:\n{menu_map}\n"
           'Return ONLY JSON: {"answer": "..."}')
    out = await llm.chat_json([{"role": "system", "content": sys}, {"role": "user", "content": question[:1500]}],
                              role="fast", temperature=0.2, max_tokens=700, effort="low")
    return _s(out.get("answer"), 1500)


# ------------------------------------------------------------------ persona analysis / handover / explanations
async def analyze(llm: LLMRouter, kind_label: str, name: str, facts: dict) -> dict:
    sys = (ACADEMY + f"\nYou analyse a {kind_label} for the academy's managers. The numbers were measured by the system "
           "and are correct; do not recompute or invent other numbers. Be concrete, fair and short. Mention the data "
           "behind each point. Return ONLY JSON: "
           '{"summary": "2-3 sentences", "strengths": ["..."], "risks": ["..."], "recommendations": ["..."]}')
    user = f"{kind_label}: {name}\nData:\n{json.dumps(facts, ensure_ascii=False, default=str)[:12000]}"
    out = await llm.chat_json([{"role": "system", "content": sys}, {"role": "user", "content": user}],
                              role="strong", temperature=0.3, max_tokens=2500)
    return {
        "summary": _s(out.get("summary"), 800),
        "strengths": [_s(x, 250) for x in (out.get("strengths") or []) if isinstance(x, str)][:5],
        "risks": [_s(x, 250) for x in (out.get("risks") or []) if isinstance(x, str)][:5],
        "recommendations": [_s(x, 250) for x in (out.get("recommendations") or []) if isinstance(x, str)][:5],
    }


async def handover(llm: LLMRouter, what: str, facts: dict) -> list[str]:
    sys = (ACADEMY + f"\nWrite a short handover brief for the staff member who takes over {what}. 3-6 bullet lines, "
           "only facts from the data (progress, recent issues, students who need attention, agreements). "
           'Return ONLY JSON: {"lines": ["..."]}')
    out = await llm.chat_json([{"role": "system", "content": sys},
                               {"role": "user", "content": json.dumps(facts, ensure_ascii=False, default=str)[:10000]}],
                              role="fast", temperature=0.2, max_tokens=1200)
    return [_s(x, 300) for x in (out.get("lines") or []) if isinstance(x, str)][:6]


async def polish_announcement(llm: LLMRouter, text: str, audience: str) -> str:
    sys = (ACADEMY + f"\nPolish this announcement for: {audience}. Keep every fact, date and name; fix tone and "
           "clarity; short; may start with one fitting emoji. No markdown. Return ONLY JSON: {\"text\": \"...\"}")
    out = await llm.chat_json([{"role": "system", "content": sys}, {"role": "user", "content": text[:4000]}],
                              role="fast", temperature=0.3, max_tokens=1500)
    return _s(out.get("text"), 3500)


async def clean_explanation(llm: LLMRouter, question: str, answer: str) -> str:
    sys = (ACADEMY + "\nA staff member answered a request for explanation. Rewrite the answer as a clear, neutral, "
           "complete statement for the managers (keep all facts, add nothing). Return ONLY JSON: {\"text\": \"...\"}")
    out = await llm.chat_json([{"role": "system", "content": sys},
                               {"role": "user", "content": f"Question: {question[:1500]}\nAnswer: {answer[:3000]}"}],
                              role="fast", temperature=0.2, max_tokens=1200)
    return _s(out.get("text"), 3000)


# ------------------------------------------------------------------ messages seen in class groups
GROUP_KINDS = ("absence", "late", "cancel_request", "reschedule_request", "question", "complaint", "other")


async def classify_group_message(llm: LLMRouter, text: str, *, sender: str, class_title: str,
                                 students: list[str]) -> dict:
    sys = (ACADEMY + "\nA message was written in a class Telegram group by someone who is not staff (usually a student "
           "or a parent). Decide what it is and whether staff should act. Match the student only from the list "
           "(exact spelling from the list, or null). Return ONLY JSON: "
           '{"kind": "absence|late|cancel_request|reschedule_request|question|complaint|other", '
           '"student": "name from the list or null", "minutes": null, "when_text": "day/date as written or null", '
           '"summary": "one short Persian line for the mentor", "needs_staff": true}')
    user = (f"Class: {class_title}\nSender (Telegram name): {sender}\nStudents: {', '.join(students[:40]) or '-'}\n"
            f"Message: {text[:1500]}")
    out = await llm.chat_json([{"role": "system", "content": sys}, {"role": "user", "content": user}],
                              role="fast", temperature=0, max_tokens=500, effort="low")
    kind = out.get("kind") if out.get("kind") in GROUP_KINDS else "other"
    student = out.get("student") if isinstance(out.get("student"), str) and out.get("student") in students else None
    minutes = out.get("minutes") if isinstance(out.get("minutes"), int) and 0 < out.get("minutes") < 300 else None
    return {"kind": kind, "student": student, "minutes": minutes, "when_text": _s(out.get("when_text"), 100) or None,
            "summary": _s(out.get("summary"), 300), "needs_staff": bool(out.get("needs_staff", True))}
