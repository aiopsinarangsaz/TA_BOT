"""Class list import: standard columns, messy files through the (scripted) model, Excel, and re-import."""
from __future__ import annotations

import io

import jdatetime
import openpyxl
import pytest
from sqlalchemy import func, select

from bot.db.models import Enrollment, Event, ImportBatch, Klass, Notification, Session, Student, User
from bot.ingest import classes_csv
from bot.services import importer

pytestmark = pytest.mark.asyncio

EXTRACT_KEY = "convert messy class lists"


def g(y: int, m: int, d: int):
    return jdatetime.date(y, m, d).togregorian()


async def save_and_apply(app, parsed: dict, filename: str, notify: bool = False) -> dict:
    async with app.unit(None, "import") as u:
        b = ImportBatch(filename=filename, method=parsed["method"],
                        rows=[classes_csv.jsonable(r) for r in parsed["rows"]], problems=parsed["problems"])
        u.s.add(b)
        await u.s.flush()
        return await importer.apply(u, b, notify)


async def test_structured_semicolon_file_with_slot_and_end_date(app):
    csv_text = "\n".join([
        "کد;عنوان دوره;نوع ثبت نام;روزهای برگزاری;سانس;تاریخ شروع;تاریخ پایان;استاد;پشتیبان;دانشجو;موبایل",
        "W-12;طراحی وب;نیمه خصوصی;سه‌شنبه، پنجشنبه;17:00 - 18:30;1405/09/01;1405/10/30;مریم کریمی;رضا نوری;مهسا امینی;۰۹۱۲۱۲۳۴۵۶۷",
        "W-13;طراحی وب پیشرفته;خصوصی;شنبه;۱۸:۰۰ تا ۱۹:۰۰;1405/09/03;;مریم کریمی;;;",
    ])
    parsed = await classes_csv.parse_file(csv_text.encode("utf-8"), "list.csv", app.llm)
    # only the incomplete row (W-13: no session count, no end date) is sent to the model
    assert parsed["method"] == "mixed"
    assert len(app.llm.calls) == 1 and "W-13" in app.llm.calls[0]["user"] and "W-12" not in app.llm.calls[0]["user"]
    w12 = next(r for r in parsed["rows"] if r["code"] == "W-12")
    assert w12["category"] == "semi" and w12["weekdays"] == [3, 5]
    assert w12["start_time"] == "17:00" and w12["duration_min"] == 90
    assert w12["start_date"] == g(1405, 9, 1) and w12["end_date"] == g(1405, 10, 30)
    assert w12["teacher"] == "مریم کریمی" and w12["mentor"] == "رضا نوری"
    assert w12["students"] == [{"name": "مهسا امینی", "phone": "09121234567"}]
    # the model found nothing more, so the row read from the columns is kept with its problem listed
    assert any("W-13" in p and "تعداد جلسات" in p for p in parsed["problems"])
    w13 = next(r for r in parsed["rows"] if r["code"] == "W-13")
    assert w13["category"] == "private" and w13["duration_min"] == 60

    stats = await save_and_apply(app, parsed, "list.csv")
    assert stats["created"] == 2 and stats["students"] == 1
    assert {x["name"] for x in stats["new_users"]} == {"مریم کریمی", "رضا نوری"}
    async with app.read() as s:
        k12 = (await s.execute(select(Klass).where(Klass.code == "W-12"))).scalar_one()
        n12 = (await s.execute(select(func.count(Session.id)).where(Session.class_id == k12.id))).scalar_one()
        k13 = (await s.execute(select(Klass).where(Klass.code == "W-13"))).scalar_one()
        n13 = (await s.execute(select(func.count(Session.id)).where(Session.class_id == k13.id))).scalar_one()
        teacher = (await s.execute(select(User).where(User.full_name == "مریم کریمی"))).scalar_one()
    # Tuesdays and Thursdays between 1405/09/01 and 1405/10/30 (inclusive)
    expected = 0
    d = g(1405, 9, 1)
    while d <= g(1405, 10, 30):
        expected += jdatetime.date.fromgregorian(date=d).weekday() in (3, 5)
        d = d.fromordinal(d.toordinal() + 1)
    assert n12 == expected and n12 > 10
    assert n13 == 0, "an incomplete class gets no invented timeline"
    assert teacher.roles == ["teacher"] and teacher.tg_id is None and teacher.invite_code


async def test_messy_file_goes_through_the_model_and_is_validated_again(app):
    text = ("لیست کلاسهای آذر\n"
            "پایتون ترم ۲ با آقای احمدی، یکشنبه‌ها ساعت ۵ عصر، ۱۲ جلسه از ۱۰ آذر، بچه‌ها: علی، سارا\n"
            "جمع کل: ۲ کلاس\n")
    app.llm.responses[EXTRACT_KEY] = {"classes": [
        {"code": None, "title": "پایتون ترم ۲", "category": "group", "teacher": "احمدی",
         "weekdays": ["یکشنبه"], "start_time": "17:00", "duration_min": None, "start_date": "1405/09/10",
         "sessions": 12, "students": [{"name": "علی"}, {"name": "سارا"}], "row_ref": "2", "confidence": 0.8},
        {"title": "", "weekdays": ["دوشنبه"], "row_ref": "3", "confidence": 0.2},
    ]}
    parsed = await classes_csv.parse_file(text.encode("utf-8"), "notes.csv", app.llm)
    assert parsed["method"] == "llm" and parsed["llm_error"] is None
    assert len(app.llm.calls) == 1 and "پایتون ترم ۲ با آقای احمدی" in app.llm.calls[0]["user"]
    py = next(r for r in parsed["rows"] if r["title"] == "پایتون ترم ۲")
    assert py["code"].startswith("AUTO-") and py["via_llm"] and py["confidence"] == 0.8
    assert py["weekdays"] == [1] and py["start_time"] == "17:00" and py["planned_sessions"] == 12
    assert py["start_date"] == g(1405, 9, 10)
    assert any("۹۰ دقیقه فرض شد" in p or "90" in p or "فرض شد" in p for p in py["problems"])
    assert any("عنوان ندارد" in p for p in parsed["problems"])

    stats = await save_and_apply(app, parsed, "notes.csv")
    assert stats["created"] == 1 and stats["skipped"] == 1 and stats["students"] == 2
    async with app.read() as s:
        k = (await s.execute(select(Klass).where(Klass.title == "پایتون ترم ۲"))).scalar_one()
        assert k.source == "llm" and k.duration_min == 90
        assert (await s.execute(select(func.count(Session.id)).where(Session.class_id == k.id))).scalar_one() == 12


async def test_messy_file_without_model_says_so(app):
    app.llm.enabled = False
    parsed = await classes_csv.parse_file("یک متن بدون ستون\nپایتون یکشنبه‌ها".encode("utf-8"), "x.csv", app.llm)
    assert parsed["rows"] == [] and "مدل زبانی هم در دسترس نیست" in parsed["llm_error"]
    assert app.llm.calls == []


async def test_model_failure_keeps_rows_read_from_columns(app):
    from bot.llm.router import LLMError

    def broken(messages):
        raise LLMError("provider returned 403")
    app.llm.responses[EXTRACT_KEY] = broken
    csv_text = "\n".join([
        "کد کلاس,عنوان,روزها,ساعت,تاریخ شروع,تعداد جلسات",
        "A-1,اسکرچ,شنبه,10:00,1405/09/05,8",
        "A-2,رباتیک,,,,",
    ])
    parsed = await classes_csv.parse_file(csv_text.encode("utf-8"), "x.csv", app.llm)
    assert parsed["method"] == "mixed" and "403" in parsed["llm_error"]
    assert {r["code"] for r in parsed["rows"]} == {"A-1", "A-2"}
    assert any("A-2" in p and "روزهای برگزاری" in p for p in parsed["problems"])


async def test_excel_with_title_rows_above_the_header(app):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["برنامه کلاس‌های ترم پاییز"])
    ws.append([])
    ws.append(["کد کلاس", "عنوان", "دسته بندی", "روزها", "ساعت", "مدت", "تاریخ شروع", "جلسات", "مدرس", "منتور"])
    ws.append(["AI-3", "هوش مصنوعی", "گروهی", "دوشنبه و چهارشنبه", "۴ عصر", 120, "1405/09/08", 16, "سارا رحیمی", "نیما"])
    buf = io.BytesIO()
    wb.save(buf)
    parsed = await classes_csv.parse_file(buf.getvalue(), "terms.xlsx", app.llm)
    assert parsed["method"] == "structured" and app.llm.calls == []
    (r,) = parsed["rows"]
    assert r["code"] == "AI-3" and r["weekdays"] == [2, 4] and r["start_time"] == "16:00"
    assert r["duration_min"] == 120 and r["planned_sessions"] == 16 and r["category"] == "group"


async def test_reimport_is_quiet_and_updates_only_what_changed(app):
    base = ["کد کلاس,عنوان,روزها,ساعت,تاریخ شروع,تعداد جلسات,مدرس,منتور,دانشجو",
            "R-1,ریاضی,شنبه,10:00,1405/09/05,8,استاد یکم,منتور یکم,دانشجو الف، دانشجو ب"]
    first = await classes_csv.parse_file("\n".join(base).encode("utf-8"), "a.csv", app.llm)
    s1 = await save_and_apply(app, first, "a.csv", notify=True)
    assert s1["created"] == 1 and s1["students"] == 2
    async with app.read() as s:
        notes_before = (await s.execute(select(func.count(Notification.id)))).scalar_one()
        enroll_events = (await s.execute(select(func.count(Event.id)).where(Event.type == "enrollment.created"))).scalar_one()

    again = await classes_csv.parse_file("\n".join(base).encode("utf-8"), "a.csv", app.llm)
    async with app.read() as s:
        diff = await classes_csv.diff_with_db(s, [classes_csv.jsonable(r) for r in again["rows"]])
    assert diff["same"] and not diff["new"] and not diff["changed"]
    s2 = await save_and_apply(app, again, "a.csv", notify=True)
    assert s2["unchanged"] == 1 and s2["students"] == 0 and s2["new_users"] == []
    async with app.read() as s:
        assert (await s.execute(select(func.count(Notification.id)))).scalar_one() == notes_before
        assert (await s.execute(select(func.count(Event.id)).where(
            Event.type == "enrollment.created"))).scalar_one() == enroll_events
        assert (await s.execute(select(func.count(Student.id)))).scalar_one() == 2
        assert (await s.execute(select(func.count(Enrollment.id)))).scalar_one() == 2

    changed = [base[0], base[1].replace("10:00", "11:30")]
    third = await classes_csv.parse_file("\n".join(changed).encode("utf-8"), "a.csv", app.llm)
    s3 = await save_and_apply(app, third, "a.csv", notify=False)
    assert s3["updated"] == 1
    async with app.read() as s:
        k = (await s.execute(select(Klass).where(Klass.code == "R-1"))).scalar_one()
        assert k.start_time == "11:30"
        ev = (await s.execute(select(Event).where(Event.type == "class.updated"))).scalar_one()
        assert "start_time" in ev.payload["changed"]


async def test_problems_name_the_row_number_of_the_file(app):
    csv_text = "\n".join(["عنوان دوره,کد,روزها,ساعت,تاریخ شروع,جلسات", "", "اسکرچ,S-1,شنبه,10:00,1405/09/05,8", "",
                          "رباتیک,S-2,یکشنبه,,1405/09/05,8"])
    app.llm.enabled = False
    parsed = await classes_csv.parse_file(csv_text.encode("utf-8"), "x.csv", app.llm)
    assert any(p.startswith("ردیف 5 (S-2)") for p in parsed["problems"]), parsed["problems"]
