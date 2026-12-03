"""Persian text helpers: digits, Jalali dates, weekday names, and parsing dates/times from free text."""
from __future__ import annotations

import html as _html
import re
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import jdatetime

WEEKDAYS = ["شنبه", "یکشنبه", "دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه"]
MONTHS = ["", "فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور", "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"]

_FA_DIGITS = "۰۱۲۳۴۵۶۷۸۹"
_AR_DIGITS = "٠١٢٣٤٥٦٧٨٩"
_TO_LATIN = {ord(c): str(i) for i, c in enumerate(_FA_DIGITS)} | {ord(c): str(i) for i, c in enumerate(_AR_DIGITS)}
_TO_FA = {ord(str(i)): c for i, c in enumerate(_FA_DIGITS)}

TZ_NAME = "Asia/Tehran"


def set_timezone(name: str) -> None:
    global TZ_NAME
    TZ_NAME = name


def tz() -> ZoneInfo:
    return ZoneInfo(TZ_NAME)


def esc(t: object) -> str:
    return _html.escape("" if t is None else str(t), quote=False)


def fa_num(v: object) -> str:
    return str(v).translate(_TO_FA)


def latin(s: str) -> str:
    return (s or "").translate(_TO_LATIN)


def normalize(s: str) -> str:
    """Normalise Persian text for matching: digits, Arabic letters, ZWNJ, spaces."""
    s = latin(s or "")
    s = s.replace("ي", "ی").replace("ك", "ک").replace("ة", "ه").replace("ۀ", "ه")
    s = s.replace("‌", " ").replace("‍", "").replace("﻿", "").replace("ـ", "")
    s = re.sub(r"\s+", " ", s)
    return s.strip().lower()


# ---------------------------------------------------------------- time conversion
def utcnow() -> datetime:
    """Naive UTC now (the database stores naive UTC)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_local(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(tz())


def to_utc_naive(dt: datetime) -> datetime:
    """Local (aware or naive-local) -> naive UTC."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz())
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def local_now() -> datetime:
    return datetime.now(tz())


def local_combine(d: date, t: time) -> datetime:
    """Local date + local time -> naive UTC."""
    return to_utc_naive(datetime.combine(d, t).replace(tzinfo=tz()))


def weekday_fa(d: date) -> int:
    """0 = Saturday ... 6 = Friday."""
    return (d.weekday() + 2) % 7


# ---------------------------------------------------------------- formatting
def jdate(d: date | datetime | None, with_weekday: bool = True, with_year: bool = False) -> str:
    if d is None:
        return "—"
    if isinstance(d, datetime):
        d = to_local(d).date()
    j = jdatetime.date.fromgregorian(date=d)
    s = f"{fa_num(j.day)} {MONTHS[j.month]}"
    if with_year:
        s += f" {fa_num(j.year)}"
    if with_weekday:
        s = f"{WEEKDAYS[weekday_fa(d)]} {s}"
    return s


def jdate_short(d: date | datetime | None) -> str:
    if d is None:
        return "—"
    if isinstance(d, datetime):
        d = to_local(d).date()
    j = jdatetime.date.fromgregorian(date=d)
    return fa_num(f"{j.year}/{j.month:02d}/{j.day:02d}")


def hm(dt: datetime | None) -> str:
    if dt is None:
        return "—"
    return fa_num(to_local(dt).strftime("%H:%M"))


def jdt(dt: datetime | None, with_weekday: bool = True) -> str:
    if dt is None:
        return "—"
    return f"{jdate(dt, with_weekday)} ساعت {hm(dt)}"


def ago(dt: datetime | None) -> str:
    if dt is None:
        return "—"
    secs = (utcnow() - dt).total_seconds()
    if secs < 60:
        return "همین الان"
    if secs < 3600:
        return f"{fa_num(int(secs // 60))} دقیقه پیش"
    if secs < 86400:
        return f"{fa_num(int(secs // 3600))} ساعت پیش"
    return f"{fa_num(int(secs // 86400))} روز پیش"


def minutes_fa(m: int | None) -> str:
    if not m:
        return "۰ دقیقه"
    h, mm = divmod(int(m), 60)
    if h and mm:
        return f"{fa_num(h)} ساعت و {fa_num(mm)} دقیقه"
    if h:
        return f"{fa_num(h)} ساعت"
    return f"{fa_num(mm)} دقیقه"


def pct(x: float | None) -> str:
    if x is None:
        return "—"
    return fa_num(f"{round(x * 100)}٪")


# ---------------------------------------------------------------- parsing
_WD_PATTERNS = [
    ("پنج شنبه", 5), ("پنجشنبه", 5), ("سه شنبه", 3), ("سهشنبه", 3), ("چهارشنبه", 4), ("چهار شنبه", 4),
    ("یکشنبه", 1), ("یک شنبه", 1), ("دوشنبه", 2), ("دو شنبه", 2), ("جمعه", 6), ("شنبه", 0),
]
_MONTH_NORM = {normalize(m): i for i, m in enumerate(MONTHS) if m}
_MONTH_NORM.update({"اردیبهشت": 2, "امرداد": 5})


def parse_weekdays(text: str) -> list[int]:
    """'شنبه، دوشنبه و چهارشنبه' -> [0, 2, 4] (order kept, unique)."""
    s = normalize(text)
    found: list[tuple[int, int]] = []
    taken = [False] * len(s)
    for pat, idx in _WD_PATTERNS:
        for m in re.finditer(re.escape(pat), s):
            if any(taken[m.start():m.end()]):
                continue
            for k in range(m.start(), m.end()):
                taken[k] = True
            found.append((m.start(), idx))
    out: list[int] = []
    for _, idx in sorted(found):
        if idx not in out:
            out.append(idx)
    return out


def parse_time(text: str) -> time | None:
    s = normalize(text)
    m = re.search(r"(\d{1,2})\s*[:٫.]\s*(\d{2})", s)
    hour = minute = None
    if m:
        hour, minute = int(m.group(1)), int(m.group(2))
    else:
        m = (re.search(r"ساعت\s*(\d{1,2})(?:\s*و\s*(\d{1,2}|نیم|ربع))?", s)
             or re.search(r"(?<!\d)(\d{1,2})(?:\s*و\s*(نیم|ربع))?\s*(?=صبح|ظهر|عصر|بعد ?از ?ظهر|شب)", s)
             or re.fullmatch(r"(\d{1,2})()", s))  # a bare hour, e.g. a «ساعت» cell holding «16»
        if m:
            hour = int(m.group(1))
            extra = m.group(2)
            minute = 30 if extra == "نیم" else 15 if extra == "ربع" else int(extra) if extra else 0
    if hour is None:
        return None
    if any(w in s for w in ("عصر", "بعدازظهر", "بعد از ظهر", "شب")) and hour < 12:
        hour += 12
    elif 1 <= hour < 8 and "صبح" not in s:
        hour += 12  # classes do not start before 8 in the morning; "ساعت ۵" means 17:00
    if hour > 23 or minute > 59:
        return None
    return time(hour, minute)


def parse_date(text: str, today: date | None = None, prefer_future: bool = True) -> date | None:
    s = normalize(text)
    today = today or local_now().date()
    if "پس فردا" in s or "پسفردا" in s:
        return today + timedelta(days=2)
    if "فردا" in s:
        return today + timedelta(days=1)
    if "دیروز" in s:
        return today - timedelta(days=1)
    if "امروز" in s or "الان" in s:
        return today
    # ISO gregorian
    m = re.search(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b", s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    # Jalali y/m/d
    m = re.search(r"\b(1[34]\d{2})\s*[/\-.]\s*(\d{1,2})\s*[/\-.]\s*(\d{1,2})\b", s)
    if m:
        try:
            return jdatetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).togregorian()
        except ValueError:
            return None
    # "12 آذر" / "12 آذر 1405"
    for name, mi in _MONTH_NORM.items():
        m = re.search(r"(\d{1,2})\s*(?:ام|م)?\s*" + re.escape(name) + r"(?:\s*(?:ماه)?\s*(1[34]\d{2}))?", s)
        if m:
            jt = jdatetime.date.fromgregorian(date=today)
            year = int(m.group(2)) if m.group(2) else jt.year
            try:
                d = jdatetime.date(year, mi, int(m.group(1))).togregorian()
            except ValueError:
                return None
            if not m.group(2) and prefer_future and d < today - timedelta(days=60):
                d = jdatetime.date(year + 1, mi, int(m.group(1))).togregorian()
            return d
    # m/d (Jalali, current year)
    m = re.search(r"\b(\d{1,2})\s*/\s*(\d{1,2})\b", s)
    if m:
        jt = jdatetime.date.fromgregorian(date=today)
        try:
            return jdatetime.date(jt.year, int(m.group(1)), int(m.group(2))).togregorian()
        except ValueError:
            return None
    wds = parse_weekdays(s)
    if wds:
        target = wds[0]
        cur = weekday_fa(today)
        delta = (target - cur) % 7
        if any(w in s for w in ("گذشته", "قبل", "پیش")) and not prefer_future:
            delta = delta - 7 if delta else -7
        elif any(w in s for w in ("گذشته", "قبل")):
            delta = delta - 7 if delta else -7
        elif any(w in s for w in ("آینده", "بعد", "دیگه", "دیگر")) and delta == 0:
            delta = 7
        elif any(w in s for w in ("هفته بعد", "هفته آینده", "هفته دیگه", "هفته دیگر")):
            delta += 7
        return today + timedelta(days=delta)
    return None


def parse_datetime(text: str, today: date | None = None) -> datetime | None:
    """Free Persian text -> naive UTC datetime (needs both a date and a time)."""
    d = parse_date(text, today)
    t = parse_time(text)
    if d is None or t is None:
        return None
    return local_combine(d, t)


def parse_int(text: str) -> int | None:
    m = re.search(r"-?\d+", latin(text or ""))
    return int(m.group(0)) if m else None
