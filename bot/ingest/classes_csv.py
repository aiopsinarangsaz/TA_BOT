"""Import classes from CSV/XLSX. Known headers are parsed directly; rows (or whole files) that cannot be read
reliably are sent to the language model, and every result is validated again before it is shown or saved."""
from __future__ import annotations

import csv
import hashlib
import io
import logging
import re
from datetime import date, time

import jdatetime
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Klass, User
from ..llm.router import LLMError, LLMRouter
from ..llm import tasks
from ..ui.fa import jdate_short, latin, local_now, normalize, parse_time, parse_weekdays

log = logging.getLogger("ingest")

HEADERS: dict[str, tuple[str, ...]] = {
    "code": ("کد کلاس", "کد", "کد دوره", "شناسه کلاس", "code", "class code", "class_code", "classcode"),
    "title": ("عنوان", "نام دوره", "دوره", "نام کلاس", "عنوان دوره", "title", "course", "course title"),
    "course_type": ("نوع دوره", "course type", "type"),
    "term": ("ترم", "term"),
    "time_slot": ("سانس", "slot"),
    "age_group": ("رده سنی", "سن", "گروه سنی", "age", "age group"),
    "category": ("دسته بندی", "دستهبندی", "نوع کلاس", "نوع ثبت نام", "category"),
    "delivery": ("نوع برگزاری", "برگزاری", "delivery", "mode"),
    "teacher": ("استاد", "مدرس", "نام استاد", "نام مدرس", "teacher", "instructor"),
    "mentor": ("منتور", "پشتیبان", "mentor"),
    "office": ("آفیس", "شعبه", "محل", "محل برگزاری", "office", "branch", "location"),
    "weekdays": ("روزها", "روز", "روزهای برگزاری", "روز برگزاری", "days", "weekdays"),
    "start": ("شروع", "تاریخ شروع", "start", "start date"),
    "end": ("پایان", "تاریخ پایان", "end", "end date"),
    "time": ("ساعت", "ساعت شروع", "ساعت کلاس", "time", "start time"),
    "duration": ("مدت", "مدت جلسه", "مدت هر جلسه", "duration", "minutes"),
    "sessions": ("تعداد جلسات", "جلسات", "تعداد جلسه", "sessions", "session count"),
    "capacity": ("ظرفیت", "capacity"),
    "enrolled": ("ثبت شده", "ثبتشده", "تعداد ثبت نام", "enrolled"),
    "remaining": ("باقیمانده", "باقی مانده", "remaining"),
    "status": ("وضعیت", "status"),
    "students": ("دانشجو", "دانشجویان", "نام دانشجو", "دانش آموز", "دانش آموزان", "students", "student"),
    "phone": ("تلفن", "موبایل", "شماره", "شماره تماس", "phone", "mobile"),
}
_HEADER_INDEX = {normalize(h).replace(" ", ""): key for key, alts in HEADERS.items() for h in alts}

CATEGORY = {"خصوصی": "private", "نیمه خصوصی": "semi", "نیمهخصوصی": "semi", "گروهی": "group",
            "private": "private", "semi": "semi", "semi-private": "semi", "group": "group"}
DELIVERY = {"حضوری": "in_person", "آنلاین": "online", "انلاین": "online", "ترکیبی": "hybrid",
            "in_person": "in_person", "online": "online", "hybrid": "hybrid"}
WD_NAMES = ["شنبه", "یکشنبه", "دوشنبه", "سه شنبه", "چهارشنبه", "پنجشنبه", "جمعه"]


def header_key(h: str) -> str | None:
    return _HEADER_INDEX.get(normalize(str(h or "")).replace(" ", ""))


def decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16", "cp1256"):
        try:
            t = data.decode(enc)
            if enc == "utf-16" and "\x00" in t:
                continue
            return t
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", errors="replace")


def read_table(data: bytes, filename: str) -> list[list[str]]:
    if filename.lower().endswith((".xlsx", ".xlsm")):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        ws = wb.active
        return [["" if v is None else str(v).strip() for v in row] for row in ws.iter_rows(values_only=True)]
    text = decode(data)
    sample = text[:5000]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|،")
        delim = dialect.delimiter
    except csv.Error:
        delim = max(",;\t|،", key=sample.count)
    return [[c.strip() for c in row] for row in csv.reader(io.StringIO(text), delimiter=delim)]


def find_header(rows: list[list[str]]) -> tuple[int, dict[int, str]]:
    best, best_map = -1, {}
    for i, row in enumerate(rows[:12]):
        m = {j: header_key(c) for j, c in enumerate(row) if header_key(c)}
        if len(m) > len(best_map):
            best, best_map = i, m
    if len(best_map) < 3:
        return -1, {}
    return best, best_map


def _int(v) -> int | None:
    m = re.search(r"\d+", latin(str(v or "")))
    return int(m.group(0)) if m else None


def parse_jalali(v: str) -> tuple[date | None, time | None]:
    s = latin(str(v or "")).strip()
    if not s:
        return None, None
    m = re.search(r"(1[34]\d{2})\s*[/\-.]\s*(\d{1,2})\s*[/\-.]\s*(\d{1,2})", s)
    d = None
    if m:
        try:
            d = jdatetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).togregorian()
        except ValueError:
            d = None
    else:
        m = re.search(r"(20\d{2})-(\d{1,2})-(\d{1,2})", s)
        if m:
            try:
                d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                d = None
    t = None
    mt = re.search(r"(\d{1,2}):(\d{2})", s[m.end():] if m else s)
    if mt and int(mt.group(1)) < 24 and int(mt.group(2)) < 60:
        t = time(int(mt.group(1)), int(mt.group(2)))
    return d, t


def _times_in(s: str) -> list[time]:
    out = []
    for h, mi in re.findall(r"(\d{1,2})[:٫.](\d{2})", latin(s or "")):
        if int(h) < 24 and int(mi) < 60:
            out.append(time(int(h), int(mi)))
    return out


def _minutes(a: time, b: time) -> int:
    return (b.hour * 60 + b.minute) - (a.hour * 60 + a.minute)


def auto_code(title: str, weekdays: list[int], start_time: str | None, teacher: str | None) -> str:
    h = hashlib.md5(f"{title}|{weekdays}|{start_time}|{teacher}".encode("utf-8")).hexdigest()[:6].upper()
    return f"AUTO-{h}"


def normalize_record(r: dict) -> tuple[dict, list[str]]:
    """Raw fields (from headers or from the model) -> class fields + list of problems."""
    problems: list[str] = []
    out: dict = {"raw": {k: v for k, v in r.items() if v not in (None, "")}}
    title = str(r.get("title") or "").strip()
    out["title"] = title
    out["course_type"] = str(r.get("course_type") or "").strip() or None
    out["term"] = str(_int(r.get("term")) or "").strip() or None
    out["age_group"] = str(r.get("age_group") or "").strip() or None
    out["office"] = str(r.get("office") or "").strip() or None
    cat = normalize(str(r.get("category") or "")).replace("‌", " ")
    out["category"] = CATEGORY.get(cat) or CATEGORY.get(cat.replace(" ", "")) or ("group" if not cat else None)
    if out["category"] is None:
        problems.append(f"دسته‌بندی نامشخص: «{r.get('category')}» (گروهی فرض شد)")
        out["category"] = "group"
    dl = normalize(str(r.get("delivery") or ""))
    out["delivery"] = DELIVERY.get(dl, "in_person")
    wd = r.get("weekdays")
    if isinstance(wd, list):
        wd = "، ".join(str(x) for x in wd)
    out["weekdays"] = parse_weekdays(str(wd or ""))
    sd, st = parse_jalali(r.get("start") or r.get("start_date") or "")
    ed, et = parse_jalali(r.get("end") or r.get("end_date") or "")
    slot_times = _times_in(str(r.get("time_slot") or "")) + _times_in(str(r.get("time") or r.get("start_time") or ""))
    t = parse_time(str(r.get("time") or r.get("start_time") or "")) if (r.get("time") or r.get("start_time")) else None
    start_time = t or st or (slot_times[0] if slot_times else None)
    out["start_time"] = start_time.strftime("%H:%M") if start_time else None
    duration = _int(r.get("duration") or r.get("duration_min"))
    if not duration and start_time:
        end_t = et if (et and st) else (slot_times[1] if len(slot_times) > 1 else None)
        if end_t and _minutes(start_time, end_t) > 0:
            duration = _minutes(start_time, end_t)
    out["duration_min"] = duration or 90
    if not duration:
        problems.append("مدت جلسه مشخص نبود؛ ۹۰ دقیقه فرض شد")
    out["start_date"] = sd
    out["end_date"] = ed
    out["planned_sessions"] = _int(r.get("sessions"))
    out["capacity"] = _int(r.get("capacity"))
    out["enrolled_count"] = _int(r.get("enrolled"))
    out["teacher"] = str(r.get("teacher") or "").strip() or None
    out["mentor"] = str(r.get("mentor") or "").strip() or None
    students = r.get("students") or []
    if isinstance(students, str):
        students = [{"name": x.strip(), "phone": None} for x in re.split(r"[،,;\n]| و ", students) if x.strip()]
        if r.get("phone") and len(students) == 1:
            students[0]["phone"] = latin(str(r.get("phone"))).strip()
    out["students"] = [x for x in students if isinstance(x, dict) and x.get("name")]
    code = str(r.get("code") or "").strip()
    if not code:
        code = auto_code(title, out["weekdays"], out["start_time"], out["teacher"])
        problems.append("کد کلاس نداشت؛ کد خودکار ساخته شد")
    out["code"] = code
    if not title:
        problems.append("عنوان ندارد")
    if not out["weekdays"]:
        problems.append("روزهای برگزاری مشخص نیست")
    if not out["start_time"]:
        problems.append("ساعت کلاس مشخص نیست")
    if not sd:
        problems.append("تاریخ شروع مشخص نیست")
    if not out["planned_sessions"] and not ed:
        problems.append("تعداد جلسات یا تاریخ پایان مشخص نیست")
    return out, problems


def is_complete(rec: dict) -> bool:
    return bool(rec["title"] and rec["weekdays"] and rec["start_time"] and rec["start_date"]
                and (rec["planned_sessions"] or rec["end_date"]))


def _from_llm(x: dict) -> dict:
    return {
        "code": x.get("code"), "title": x.get("title"), "course_type": x.get("course_type"), "term": x.get("term"),
        "category": {"private": "خصوصی", "semi": "نیمه خصوصی", "group": "گروهی"}.get(x.get("category"), x.get("category")),
        "delivery": x.get("delivery"), "teacher": x.get("teacher"), "mentor": x.get("mentor"),
        "weekdays": x.get("weekdays"), "time": x.get("start_time"), "duration": x.get("duration_min"),
        "start": x.get("start_date"), "end": x.get("end_date"), "sessions": x.get("sessions"),
        "capacity": x.get("capacity"), "enrolled": x.get("enrolled"), "age_group": x.get("age_group"),
        "office": x.get("office"), "students": x.get("students") or [],
    }


async def parse_file(data: bytes, filename: str, llm: LLMRouter | None) -> dict:
    """-> {"rows": [record], "problems": [str], "method": structured|llm|mixed, "llm_error": str|None}"""
    numbered = [(i, r) for i, r in enumerate(read_table(data, filename), start=1) if any(c.strip() for c in r)]
    rows = [r for _, r in numbered]
    line_no = [i for i, _ in numbered]  # row numbers as the admin sees them in the file
    hi, hmap = find_header(rows)
    records: list[dict] = []
    problems: list[str] = []
    to_llm: list[tuple[int, list[str]]] = []
    method = "structured"
    header_line = rows[hi] if hi >= 0 else []
    if hi >= 0:
        for n, row in zip(line_no[hi + 1:], rows[hi + 1:]):
            raw = {}
            for j, key in hmap.items():
                if j < len(row) and row[j].strip():
                    raw[key] = row[j].strip() if key not in raw else raw[key] + "، " + row[j].strip()
            if not raw:
                continue
            rec, probs = normalize_record(raw)
            rec["row_ref"] = str(n)
            if is_complete(rec):
                rec["problems"] = [p for p in probs if "فرض شد" in p or "کد خودکار" in p]
                records.append(rec)
            else:
                to_llm.append((n, row))
                rec["problems"] = probs
                rec["_fallback"] = True
                records.append(rec)
    else:
        to_llm = list(zip(line_no, rows))
    llm_error = None
    if to_llm and llm is not None and llm.enabled:
        method = "llm" if hi < 0 else "mixed"
        today = jdate_short(local_now().date())
        for i in range(0, len(to_llm), 30):
            chunk = to_llm[i:i + 30]
            text = ""
            if header_line:
                text += "Header: " + " | ".join(header_line) + "\n"
            text += "\n".join(f"row {n}: " + " | ".join(c for c in row) for n, row in chunk)
            try:
                found = await tasks.extract_classes(llm, text, today)
            except (LLMError, ValueError) as e:
                llm_error = str(e)
                log.warning("llm extraction failed: %s", e)
                break
            refs = {str(n) for n, _ in chunk}
            for x in found:
                rec, probs = normalize_record(_from_llm(x))
                rec["row_ref"] = str(x.get("row_ref") or "")
                rec["problems"] = probs
                rec["via_llm"] = True
                rec["confidence"] = x.get("confidence")
                for old in list(records):
                    if old.get("_fallback") and old.get("row_ref") in refs and (
                            old.get("row_ref") in rec["row_ref"] or old["code"] == rec["code"]):
                        records.remove(old)
                records.append(rec)
    elif to_llm and hi < 0:
        llm_error = "ساختار فایل شناخته نشد و مدل زبانی هم در دسترس نیست."
    for rec in records:
        rec.pop("_fallback", None)
        if rec.get("problems"):
            problems.append(f"ردیف {rec.get('row_ref') or '?'} ({rec.get('code')}): " + "؛ ".join(rec["problems"]))
    seen: dict[str, dict] = {}
    for rec in records:
        if rec["code"] in seen:
            problems.append(f"کد تکراری {rec['code']}: ردیف آخر جایگزین شد")
        seen[rec["code"]] = rec
    return {"rows": list(seen.values()), "problems": problems, "method": method, "llm_error": llm_error}


def jsonable(rec: dict) -> dict:
    out = dict(rec)
    for k in ("start_date", "end_date"):
        if isinstance(out.get(k), date):
            out[k] = out[k].isoformat()
    return out


def from_json(rec: dict) -> dict:
    out = dict(rec)
    for k in ("start_date", "end_date"):
        if isinstance(out.get(k), str) and out[k]:
            out[k] = date.fromisoformat(out[k])
    return out


CLASS_FIELDS = ("title", "course_type", "term", "category", "delivery", "age_group", "office", "weekdays",
                "start_time", "duration_min", "start_date", "end_date", "planned_sessions", "capacity",
                "enrolled_count")


async def diff_with_db(s: AsyncSession, rows: list[dict]) -> dict:
    new, changed, same = [], [], []
    for rec in rows:
        k = (await s.execute(select(Klass).where(Klass.code == rec["code"]))).scalar_one_or_none()
        if k is None:
            new.append(rec["code"])
            continue
        r = from_json(rec)
        diffs = [f for f in CLASS_FIELDS if r.get(f) is not None and getattr(k, f) != r.get(f)]
        (changed if diffs else same).append((rec["code"], diffs))
    return {"new": new, "changed": changed, "same": same}


async def match_user(s: AsyncSession, full_name: str | None) -> User | None:
    if not full_name:
        return None
    target = normalize(full_name).replace(" ", "")
    users = (await s.execute(select(User))).scalars().all()
    for u in users:
        if normalize(u.full_name).replace(" ", "") == target or (u.external_ref and normalize(u.external_ref).replace(" ", "") == target):
            return u
    return None
